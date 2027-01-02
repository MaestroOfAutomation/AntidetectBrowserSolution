import asyncio
import stat
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI, Request, Response
from nicegui.testing import user_simulation

from antidetect.ai.config_files import ConfigFiles
from antidetect.ai.structures import AiTask, Verdict
from antidetect.gui import run_webhook
from antidetect.gui.constants import (
    WEBHOOK_ADDRESS_ERROR,
    WEBHOOK_CHECK_TEXT,
    WEBHOOK_MOVED_ERROR,
    WEBHOOK_SILENCE_ERROR,
)
from antidetect.gui.run_webhook import RunWebhook, WebhookField
from antidetect.gui.state import GuiState
from antidetect.gui.structures import RunChange, RunChangeKind
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import serve, wait_until
from tests.test_gui_run_news import ask, end, make_run

SECRET = 'T0-secret-B1'


class Receiver:
    """Адрес человека: помнит сообщения и отвечает заданными кодами, потом 200."""

    def __init__(self):
        self.messages: list[dict] = []
        self.statuses: list[int] = []
        self.port: int = 0

    @property
    def address(self) -> str:
        """Адрес с секретом в пути, как у Slack."""
        return f'http://127.0.0.1:{self.port}/hook/{SECRET}'

    async def take(self, request: Request) -> Response:
        """Принять сообщение."""
        self.messages.append(await request.json())

        return Response(status_code=self.statuses.pop(0) if self.statuses else 200)


@pytest.fixture
async def receiver() -> AsyncIterator[Receiver]:
    """Свой сервер на 127.0.0.1."""
    receiver = Receiver()
    site = FastAPI()
    site.add_api_route('/hook/{token}', receiver.take, methods=['POST'])
    async with serve(site) as port:
        receiver.port = port
        yield receiver


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение с одной задачей, в тексте которой есть сайт и пароль."""
    state = GuiState(ProfileManager(tmp_path / 'data'))
    for number in (1, 2, 3):
        state.manager.store.save_profile(Profile(profile_id=f'p{number}', name=f'Shop {number}'))
    state.ai.save_task(AiTask(
        task_id='t1',
        name='Check prices',
        prompt='Log in at https://shop.example with hunter2',
        profile_ids=['p1', 'p2', 'p3'],
    ))

    return state


async def run_workers(webhook: RunWebhook) -> list[asyncio.Task]:
    """Запустить слежку и отправку, как это делает приложение."""
    webhook.look_interval_s = 0.01
    webhook.pauses_s = (0.0, 0.0)
    workers = [
        asyncio.create_task(webhook.look_worker()),
        asyncio.create_task(webhook.send_worker()),
    ]
    await asyncio.sleep(0.05)

    return workers


async def stop_workers(workers: list[asyncio.Task]):
    """Остановить обе работы."""
    for worker in workers:
        worker.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


async def test_question_and_end_arrive(state: GuiState, receiver: Receiver):
    """Уходят профиль, задача и состояние, а вопрос, результат и сайт остаются здесь."""
    state.manager.store.update_settings({'webhook_url': receiver.address})
    run = make_run(state, 1)
    workers = await run_workers(RunWebhook(state))
    ask(run, 'The code from shop.example?')
    await wait_until(lambda: len(receiver.messages) == 1, 'Вопрос не пришёл')
    end(run, Verdict.SUCCESS, price='779 EUR')
    await wait_until(lambda: len(receiver.messages) == 2, 'Конец не пришёл')
    await stop_workers(workers)
    assert receiver.messages == [
        {
            'event': 'question',
            'task': 'Check prices',
            'profiles': [{'name': 'Shop 1', 'state': 'asking'}],
            'text': 'Shop 1, Check prices: Needs you',
        },
        {
            'event': 'ended',
            'task': 'Check prices',
            'profiles': [{'name': 'Shop 1', 'state': 'success'}],
            'text': 'Shop 1, Check prices: Success',
        },
    ]


async def test_nothing_without_address(state: GuiState, receiver: Receiver):
    """Адреса нет: ничего не копится и не уходит задним числом, когда его впишут."""
    run = make_run(state, 1)
    workers = await run_workers(RunWebhook(state))
    end(run, Verdict.FAILED)
    await asyncio.sleep(0.1)
    state.manager.store.update_settings({'webhook_url': receiver.address})
    await asyncio.sleep(0.1)
    await stop_workers(workers)
    assert receiver.messages == []


def test_words_of_other_changes(state: GuiState):
    """Запуск в нескольких профилях, пауза и сорванный план одним сообщением каждый."""
    webhook = RunWebhook(state)
    runs = [make_run(state, number) for number in (1, 2)]
    paused = webhook._generate_message(RunChange(kind=RunChangeKind.PAUSED, runs=runs))
    assert (paused.event, paused.text) == ('paused', 'Check prices: 2 runs wait for you')
    end(runs[0], Verdict.SUCCESS)
    end(runs[1], Verdict.FAILED)
    ended = webhook._generate_message(RunChange(kind=RunChangeKind.ENDED, runs=runs))
    assert ended.text == 'Check prices: 1 success · 1 failed'
    assert [profile.state for profile in ended.profiles] == ['success', 'failed']
    missed = webhook._generate_message(
        RunChange(kind=RunChangeKind.MISSED, runs=[], task=state.ai.task_by_id['t1']),
    )
    assert (missed.event, missed.text) == ('not_started', 'Check prices: Did not start')


def test_task_without_name_keeps_its_text(state: GuiState):
    """У задачи нет имени: её текст с сайтом и паролем в сообщение не идёт."""
    state.ai.task_by_id['t1'].name = ''
    run = make_run(state, 1)
    end(run, Verdict.SUCCESS)
    message = RunWebhook(state)._generate_message(RunChange(kind=RunChangeKind.ENDED, runs=[run]))
    assert message.task == ''
    assert message.text == 'Shop 1, AI task: Success'
    assert 'shop.example' not in message.model_dump_json()


@pytest.mark.parametrize(('statuses', 'count'), [
    ([500, 429], 3),
    ([500, 500, 500], 3),
    ([404], 1),
    ([302], 1),
])
async def test_tries_of_message(
    state: GuiState,
    receiver: Receiver,
    logs: list[str],
    statuses: list[int],
    count: int,
):
    """Занятый адрес получает ещё две попытки, неверный ни одной, адреса в журнале нет."""
    state.manager.store.update_settings({'webhook_url': receiver.address})
    receiver.statuses = [*statuses]
    webhook = RunWebhook(state)
    webhook.pauses_s = (0.0, 0.0)
    message = webhook._generate_message(RunChange(kind=RunChangeKind.ENDED, runs=[make_run(state, 1)]))
    await webhook._send(message)
    assert len(receiver.messages) == count
    assert any('not sent' in line for line in logs) is (statuses[-1] != 429)
    assert not any(SECRET in line for line in logs)


async def test_dead_address_does_not_stop_runs(state: GuiState, receiver: Receiver, logs: list[str]):
    """Никто не слушает: прогон кончается как обычно, следующий адрес получает новое."""
    state.manager.store.update_settings({'webhook_url': f'http://127.0.0.1:1/{SECRET}'})
    runs = [make_run(state, 1), make_run(state, 2, batch_id='b2')]
    workers = await run_workers(RunWebhook(state))
    end(runs[0], Verdict.SUCCESS)
    await wait_until(lambda: any('not sent' in line for line in logs), 'Отказ не записан')
    state.manager.store.update_settings({'webhook_url': receiver.address})
    end(runs[1], Verdict.SUCCESS)
    await wait_until(lambda: receiver.messages, 'Новое сообщение не пришло')
    await stop_workers(workers)
    assert receiver.messages[0]['profiles'] == [{'name': 'Shop 2', 'state': 'success'}]
    assert not any(SECRET in line for line in logs)


@pytest.mark.parametrize('field_name', ['text', 'content'])
async def test_chat_gets_text_alone(
    state: GuiState,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
):
    """Slack ждёт поле text, Discord поле content, лишнее им не нужно."""
    monkeypatch.setitem(run_webhook.WEBHOOK_TEXT_FIELD_BY_HOST, '127.0.0.1', field_name)
    assert await RunWebhook(state).check(receiver.address) == ''
    assert receiver.messages == [{field_name: WEBHOOK_CHECK_TEXT}]


@pytest.mark.parametrize(('address', 'problem'), [
    ('hooks.slack.com/x', WEBHOOK_ADDRESS_ERROR),
    ('ftp://127.0.0.1/x', WEBHOOK_ADDRESS_ERROR),
    ('https://', WEBHOOK_ADDRESS_ERROR),
    ('http://[::1/x', WEBHOOK_ADDRESS_ERROR),
    ('http://127.0.0.1:99999/x', WEBHOOK_ADDRESS_ERROR),
    ('http://127.0.0.1:1/x', WEBHOOK_SILENCE_ERROR),
])
async def test_check_names_problem(state: GuiState, address: str, problem: str):
    """Проверка говорит, что не так, словами, без адреса."""
    assert await RunWebhook(state).check(address) == problem


@pytest.mark.parametrize('status', [301, 302, 307])
async def test_redirect_is_not_delivery(state: GuiState, receiver: Receiver, status: int):
    """Адрес только отсылает к другому: сообщение никто не получил, и проверка так и говорит."""
    receiver.statuses = [status]
    assert await RunWebhook(state).check(receiver.address) == WEBHOOK_MOVED_ERROR
    assert len(receiver.messages) == 1


async def test_check_survives_long_name(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """На имени сайта длиннее 63 букв Python роняет UnicodeError из кодека idna, а не ошибку aiohttp."""

    def refuse(*_: object, **__: object):
        raise UnicodeError('label too long')

    monkeypatch.setattr(run_webhook.aiohttp.ClientSession, 'post', refuse)
    assert await RunWebhook(state).check('https://hooks.example/x') == WEBHOOK_SILENCE_ERROR


async def test_answer_of_check_goes_with_address(state: GuiState, receiver: Receiver):
    """Адрес стёрли или меняют: «It works» от прежнего уходит, ссылки на Slack и Discord на месте."""
    field = WebhookField(state)
    async with user_simulation(root=field.render) as user:
        await user.open('/')
        user.find('Change').click()
        await user.should_see('Get the address in Slack')
        await user.should_see('Get the address in Discord')
        with user:
            field.address_input.set_value(receiver.address)
            await field._check()
            assert field.label.text == 'It works: a message has arrived.'
            field.address_input.set_value('')
        assert field.label.text == ''


async def test_old_messages_make_room(state: GuiState, logs: list[str]):
    """Адрес молчит, а новостей больше ста: старые выпадают, слежка не встаёт."""
    webhook = RunWebhook(state)
    webhook.messages = asyncio.Queue(maxsize=1)
    state.manager.store.update_settings({'webhook_url': f'http://127.0.0.1:1/{SECRET}'})
    runs = [make_run(state, number, batch_id=f'b{number}') for number in (1, 2)]
    webhook.look_interval_s = 0.01
    worker = asyncio.create_task(webhook.look_worker())
    await asyncio.sleep(0.05)
    for run in runs:
        end(run, Verdict.SUCCESS)
        await asyncio.sleep(0.05)
    await stop_workers([worker])
    assert webhook.messages.get_nowait().profiles[0].name == 'Shop 2'


async def test_address_is_secret(state: GuiState):
    """Адрес не уходит в файл для другого компьютера, в repr и чужим пользователям компьютера."""
    store = state.manager.store
    store.update_settings({'webhook_url': f'https://hooks.example/{SECRET}'})
    exported = await ConfigFiles(state.ai).export()
    assert SECRET not in exported.text
    assert SECRET not in repr(store.settings)
    if sys.platform != 'win32':
        assert stat.S_IMODE(store.settings_path.stat().st_mode) == 0o600


async def test_field_checks_address(state: GuiState, receiver: Receiver):
    """Поле сохраняет адрес, кнопка шлёт пробное сообщение и говорит, дошло ли оно."""
    field = WebhookField(state)
    async with user_simulation(root=field.render) as user:
        await user.open('/')
        assert not field.check_button.enabled
        with user:
            field.address_input.set_value(f' {receiver.address} ')
            await field._check()
        assert field.label.text == 'It works: a message has arrived.'
        receiver.statuses = [403]
        with user:
            await field._check()
        assert field.label.text == 'The address answered with the error 403.'
    assert state.manager.store.settings.webhook_url == receiver.address
    assert receiver.messages[0] == {
        'event': 'check',
        'task': '',
        'profiles': [],
        'text': WEBHOOK_CHECK_TEXT,
    }
