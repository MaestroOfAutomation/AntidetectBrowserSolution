import json
from pathlib import Path

import pytest

from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    LineFormat,
    NumberChoice,
    RentedNumber,
    RunEntry,
    RunStatus,
    ValueKind,
    ValueSource,
    Verdict,
)
from antidetect.ai.value_book import ValueBook
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile
from tests.conftest import wait_until

PAIRS = LineFormat(':', 2)
SOURCE_BY_NAME = {
    'email': ValueSource(kind=ValueKind.LIST, list_name='emails', part=1, line_format=PAIRS),
    'mail password': ValueSource(kind=ValueKind.LIST, list_name='emails', part=2, line_format=PAIRS),
    'pw': ValueSource(kind=ValueKind.PASSWORD),
    'address': ValueSource(kind=ValueKind.MADE, wish='A home in London'),
}
PROMPT = 'Sign up with {email}, {mail password}, {pw} and {address} in {city}'


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AiService:
    """Служба с нейросетью, двумя профилями и списком почт. Прогоны берут значения, браузер не открывают."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    for name in ('ann', 'bob'):
        service.manager.store.save_profile(Profile(profile_id=name, name=name))
    service.save_source(AiSource(source_id='s1', name='Venice', url='https://ai.example/v1', key='k', model='cheap'))
    service.lists.save('emails', ['ann@mail.example:pw1', 'bob@mail.example:pw2'])

    async def run_job(run: AiRun, **options):
        await service._prepare_values(run=run, model=None)
        run.status = RunStatus.DONE

    monkeypatch.setattr(service, '_run_job', run_job)
    monkeypatch.setattr('antidetect.ai.service.ChromeSetup.check_browser', lambda setup, browser: None)

    return service


def save_task(service: AiService, **changes) -> AiTask:
    """Задача в двух профилях, у которой значения из всех мест."""
    fields = {
        'task_id': 't1',
        'prompt': PROMPT,
        'profile_ids': ['ann', 'bob'],
        'source_id': 's1',
        'model': 'cheap',
        'source_by_name': SOURCE_BY_NAME,
        'text_by_name_by_profile': {'ann': {'city': 'London'}, 'bob': {'city': 'Leeds'}},
    }
    service.save_task(AiTask(**(fields | changes)))

    return service.task_by_id['t1']


def fail(service: AiService, name: str = 'ann', has_steps: bool = True, **changes) -> AiRun:
    """Прогон взял строку, пароль и адрес, начал работу и не справился."""
    task = service.task_by_id['t1']
    fields = {
        'run_id': f'{name}-1',
        'task_id': 't1',
        'batch_id': 'b1',
        'profile_id': name,
        'profile_name': name,
        'row_id': name,
        'model': 'cheap',
        'source_id': 's1',
        'source_by_name': task.source_by_name,
        'text_by_name': {
            'city': task.get_typed_text(row_id=name, name='city'),
            'email': f'{name}@mail.example',
            'mail password': 'pw1',
            'pw': 'Kq7-made',
            'address': '1 Old Road',
        },
        'line_by_list': {'emails': f'{name}@mail.example:pw1'},
        'secret_names': ['pw'],
        'status': RunStatus.FAILED,
        'verdict': Verdict.FAILED,
        'entries': [RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    }
    run = AiRun(**(fields | changes))
    if has_steps:
        run.entries.append(RunEntry(kind=EntryKind.STEP, text='open shop.example'))
    service._save_run(run)
    service.lists.save('emails', ['bob@mail.example:pw2'])

    return run


async def end(service: AiService, run: AiRun):
    """Дождаться конца прогона."""
    await wait_until(lambda: not service.is_busy(run), message='The run still works')


async def test_next_try_keeps_all_values(service: AiService):
    """Та же почта, её пароль, придуманный пароль и адрес: строка списка второй раз не уходит, модель не спрошена."""
    save_task(service)
    run = fail(service)
    next_run = service.try_again(run)
    await end(service, next_run)
    assert next_run.text_by_name == run.text_by_name
    assert next_run.line_by_list == run.line_by_list
    assert next_run.secret_names == ['pw']
    assert service.lists.read('emails') == ['bob@mail.example:pw2']
    assert (next_run.profile_id, next_run.batch_id) == ('ann', 'b1')
    # Первое действие не удалось: почту прежней попытки сайт уже мог узнать, в список она не вернётся.
    next_run.status = RunStatus.RUNNING
    service._fail(run=next_run, status=RunStatus.FAILED, text='The proxy does not work')
    assert next_run.text_by_name == run.text_by_name
    assert service.lists.read('emails') == ['bob@mail.example:pw2']


async def test_line_that_went_back_is_taken_again(service: AiService):
    """Прежняя попытка ничего не сделала и вернула строку: новая берёт строку из списка, и без дела тоже возвращает."""
    save_task(service, prompt='Log in with {email}')
    run = fail(service, has_steps=False, line_by_list={}, text_by_name={})
    service.lists.save('emails', ['ann@mail.example:pw1', 'bob@mail.example:pw2'])
    next_run = service.try_again(run)
    await end(service, next_run)
    assert next_run.text_by_name == {'email': 'ann@mail.example'}
    assert service.lists.read('emails') == ['bob@mail.example:pw2']
    next_run.status = RunStatus.RUNNING
    service._fail(run=next_run, status=RunStatus.FAILED, text='The proxy does not work')
    assert service.lists.read('emails') == ['ann@mail.example:pw1', 'bob@mail.example:pw2']


@pytest.mark.parametrize(('changes', 'texts', 'lines'), [
    # Опечатка в почте: строка та же, город записан и в задачу.
    (
        {'email': 'anna@mail.example', 'city': 'York'},
        {'email': 'anna@mail.example', 'mail password': 'pw1', 'city': 'York'},
        ['bob@mail.example:pw2'],
    ),
    # Поле почты пустое: нужна следующая строка, и пароль приходит вместе с ней.
    (
        {'email': ''},
        {'email': 'bob@mail.example', 'mail password': 'pw2', 'city': 'London'},
        [],
    ),
    ({'pw': 'My-own-1'}, {'pw': 'My-own-1', 'email': 'ann@mail.example'}, ['bob@mail.example:pw2']),
])
async def test_changed_values(service: AiService, changes: dict, texts: dict, lines: list[str]):
    """Человек поправил значения на месте: остальные прежние, пароль и после правки скрыт от модели."""
    save_task(service)
    next_run = service.try_again(fail(service), text_by_name=changes)
    await end(service, next_run)
    assert next_run.text_by_name.items() >= texts.items()
    assert next_run.text_by_name['address'] == '1 Old Road'
    assert ValueBook({}, secret_names=next_run.secret_names).is_secret('pw')
    assert service.lists.read('emails') == lines
    typed_city = service.task_by_id['t1'].get_typed_text(row_id='ann', name='city')
    assert typed_city == texts.get('city', 'London')


async def test_next_try_takes_place_of_run(service: AiService):
    """Пачка, задача слева и итог показывают новую попытку на прежнем месте, прежняя остаётся в истории."""
    save_task(service)
    first, second = fail(service), fail(service, name='bob')
    next_run = service.try_again(first)
    await end(service, next_run)
    next_run.verdict = Verdict.SUCCESS
    assert service.list_batches('t1') == [[next_run, second]]
    assert service.group_last_runs()['t1'] == [second, next_run]
    assert service.list_tries(next_run) == [first, next_run]
    assert not service.can_try_again(first)
    with pytest.raises(AiUnavailableError, match='another try already'):
        service.try_again(first)
    # Попытку удалили: на её месте снова прежняя.
    service._forget_run(next_run)
    assert service.list_batches('t1') == [[first, second]]


async def test_last_try_keeps_waiting_rows(service: AiService):
    """Пробный прогон не удался: остальные ждут новую попытку, а не прежнюю."""
    save_task(service)
    run = fail(service, waiting_row_ids=['bob'])
    next_run = service.try_again(run)
    await end(service, next_run)
    assert service.list_waiting_rows(next_run) == ['bob']
    assert service.list_waiting_rows(run) == []


@pytest.mark.parametrize(('has_message', 'text_by_name'), [
    (True, {'mobile': '+447700900123'}),
    # Номер без SMS отдан обратно, он уже чужой.
    (False, {}),
])
async def test_paid_number_is_kept(service: AiService, has_message: bool, text_by_name: dict):
    """Оплаченный номер остаётся, а новый без вопроса не покупается и в одном профиле."""
    choice = NumberChoice(product='other', country='england', operator='virtual1', prefix='+44')
    save_task(
        service,
        prompt='Sign up with {mobile}, then type {code}',
        number=choice,
        source_by_name={'mobile': ValueSource(kind=ValueKind.NUMBER), 'code': ValueSource(kind=ValueKind.CODE)},
    )
    with service.manager.store.lock_settings() as settings:
        service.manager.store.save_settings(settings.model_copy(update={'five_sim_key': 'good'}))
    number = RentedNumber(
        order_id=1, phone='+447700900123', product='other', country='england', price=0.07,
        is_open=False, has_message=has_message,
    )
    run = fail(service, numbers=[number], text_by_name={'mobile': number.phone}, number=choice)
    next_run = service.try_again(run)
    await end(service, next_run)
    assert next_run.text_by_name == text_by_name
    assert next_run.numbers == []
    phone = service._generate_phone_line(run=next_run, sms=service.generate_sms_client(), book=ValueBook(text_by_name))
    assert (phone.asks_always, phone.has_text) == (True, has_message)


async def test_task_was_changed_meanwhile(service: AiService):
    """Человек поправил текст и город задачи и нажал «Try again»: прогон идёт по новому тексту с прежней почтой."""
    save_task(service)
    run = fail(service)
    save_task(
        service,
        prompt='Log in with {email} in {city}',
        text_by_name_by_profile={'ann': {'city': 'York'}},
        is_headless=True,
    )
    next_run = service.try_again(run)
    await end(service, next_run)
    assert next_run.entries[0].text == 'Log in with {email} in {city}'
    assert next_run.text_by_name == {'email': 'ann@mail.example', 'city': 'York'}
    assert next_run.is_headless


async def test_run_of_script_stays_as_asked(service: AiService):
    """Прогон скрипта повторяется со своими значениями, форма задачи в окне не меняется."""
    task = save_task(service, prompt='Look at {city}', source_by_name={})
    run = fail(
        service, is_from_script=True, source_by_name={'city': ValueSource()}, text_by_name={'city': 'Bath'},
        line_by_list={},
    )
    save_task(service, prompt='Another text', source_by_name={})
    next_run = service.try_again(run, text_by_name={'city': 'Hull'})
    await end(service, next_run)
    assert (next_run.entries[0].text, next_run.text_by_name) == ('Look at {city}', {'city': 'Hull'})
    assert task.get_typed_text(row_id='ann', name='city') == 'London'
    assert service.task_by_id['t1'].prompt == 'Another text'


@pytest.mark.parametrize(('changes', 'reason'), [
    ({'prompt': 'Write to {seller}', 'source_by_name': {}}, '{seller} has no value$'),
    (
        {'prompt': 'Use {coupon}', 'source_by_name': {'coupon': ValueSource(kind=ValueKind.LIST, list_name='none')}},
        'the list none has 0 fitting lines',
    ),
    ({'source_id': 'deleted'}, 'Choose an AI'),
])
async def test_next_try_cannot_start(service: AiService, changes: dict, reason: str):
    """Чего-то не хватает: попытка не начинается, на месте остаётся прежний прогон."""
    save_task(service)
    run = fail(service)
    save_task(service, **changes)
    with pytest.raises(AiUnavailableError, match=reason):
        service.try_again(run)
    assert service.list_batches('t1') == [[run]]


async def test_profile_of_run_is_deleted(service: AiService):
    """Профиля больше нет: в пачке начинается только то, что может, об остальном сказано."""
    save_task(service)
    runs = [fail(service), fail(service, name='bob')]
    service.manager.store.delete_profile('ann')
    assert not service.can_try_again(runs[0])
    [problem] = service.try_all_again(runs)
    assert problem.startswith('ann: The profile ann is deleted')
    [[_, next_run]] = service.list_batches('t1')
    assert next_run.first_run_id == 'bob-1'
    await end(service, next_run)


async def test_line_put_back_by_hand(service: AiService):
    """Человек вернул строку кнопкой: у прежних попыток её тоже больше нет, следующая возьмёт её из списка."""
    save_task(service, prompt='Log in with {email}')
    run = fail(service)
    next_run = service.try_again(run)
    await end(service, next_run)
    service.put_lines_back(next_run)
    assert service.lists.read('emails')[0] == 'ann@mail.example:pw1'
    assert (run.line_by_list, next_run.line_by_list) == ({}, {})
    last_run = service.try_again(next_run)
    await end(service, last_run)
    assert last_run.line_by_list == {'emails': 'ann@mail.example:pw1'}
    assert service.lists.read('emails') == ['bob@mail.example:pw2']


def test_runs_of_6_3_stand_alone(service: AiService):
    """Прогон без новых полей читается и стоит на своём месте."""
    save_task(service)
    run = fail(service)
    path = service.get_run_folder(run) / 'run.json'
    raw_run = json.loads(path.read_text(encoding='utf-8'))
    del raw_run['first_run_id'], raw_run['kept_names']
    path.write_text(json.dumps(raw_run), encoding='utf-8')
    loaded = AiService(service.manager)
    assert [[other.run_id for other in runs] for runs in loaded.list_batches('t1')] == [['ann-1']]
