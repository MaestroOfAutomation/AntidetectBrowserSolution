import asyncio
from types import SimpleNamespace

import pytest
from patchright._impl._errors import Error as PlaywrightError
from pyee.asyncio import AsyncIOEventEmitter

from antidetect import dialog as dialog_module
from antidetect.dialog import DialogGuard


class FakeDialog:
    """Диалог patchright: помнит, чем его закрыли."""

    def __init__(self, page: AsyncIOEventEmitter, dialog_type: str, is_closed: bool = False):
        self.page = page
        self.type = dialog_type
        self.is_closed = is_closed
        self.answers: list[str] = []

    def close(self, answer: str):
        self.answers.append(answer)
        if self.is_closed:
            raise PlaywrightError('No dialog is showing')

    async def accept(self):
        self.close('accept')

    async def dismiss(self):
        self.close('dismiss')


class FakeContext(AsyncIOEventEmitter):
    """Контекст patchright со слушателями и циклом событий."""

    def __init__(self):
        super().__init__()
        self._loop = asyncio.get_running_loop()
        self.page = AsyncIOEventEmitter()

    async def open_dialog(self, dialog_type: str = 'confirm', is_closed: bool = False) -> FakeDialog:
        """Показывает диалог и ждёт дольше, чем читает человек в тестах."""
        dialog = FakeDialog(self.page, dialog_type, is_closed)
        self.emit('dialog', dialog)
        self.page.emit('dialog', dialog)
        assert dialog.answers == []
        await asyncio.sleep(0.05)

        return dialog


@pytest.fixture(autouse=True)
def fast_reader(monkeypatch: pytest.MonkeyPatch):
    """Человек в тестах читает диалог 10 мс."""
    monkeypatch.setattr(dialog_module, 'DIALOG_ANSWER_MIN_S', 0.01)
    monkeypatch.setattr(dialog_module, 'DIALOG_ANSWER_MAX_S', 0.01)


def make_context(waits_for_person: bool = False, has_cdp: bool = False) -> FakeContext:
    context = FakeContext()
    DialogGuard(
        SimpleNamespace(_impl_obj=context),
        waits_for_person=waits_for_person,
        has_cdp=has_cdp,
    ).attach()

    return context


@pytest.mark.parametrize(('dialog_type', 'answer'), [
    ('alert', 'dismiss'),
    ('confirm', 'dismiss'),
    ('prompt', 'dismiss'),
    ('beforeunload', 'accept'),
])
async def test_dialog_without_person_answered(dialog_type: str, answer: str):
    """Диалог скрипта закрывается сам, но не сразу, а beforeunload выпускает страницу."""
    dialog = await make_context().open_dialog(dialog_type)
    assert dialog.answers == [answer]


async def test_dialog_left_to_person():
    """В профиле приложения с окном диалог остаётся открытым для человека."""
    dialog = await make_context(waits_for_person=True).open_dialog()
    assert dialog.answers == []


@pytest.mark.parametrize('owner', ['context', 'page'])
async def test_listener_of_script_wins(owner: str):
    """Слушатель скрипта на странице или на контексте отвечает сам, даже через once."""
    context = make_context()
    target = context if owner == 'context' else context.page
    target.once('dialog', lambda _: None)
    assert (await context.open_dialog()).answers == []
    assert (await context.open_dialog()).answers == ['dismiss']


async def test_dialog_answered_by_client_ignored():
    """Клиент порта CDP успел раньше: ошибки в журнале нет."""
    dialog = await make_context(has_cdp=True).open_dialog(is_closed=True)
    assert dialog.answers == ['dismiss']


async def test_answer_dropped_with_closed_dialog():
    """Диалог закрыл клиент порта CDP: поздний ответ Chrome отдал бы следующему диалогу страницы."""
    context = make_context(has_cdp=True)
    dialog = FakeDialog(context.page, 'confirm')
    context.emit('dialog', dialog)
    context.emit('dialogclosed', dialog)
    await asyncio.sleep(0.05)
    assert dialog.answers == []


async def test_closed_browser_gets_no_answer():
    """Браузер закрыли при открытом диалоге: отложенный ответ отменяется вместе с ним."""
    context = make_context()
    dialog = FakeDialog(context.page, 'confirm')
    context.emit('dialog', dialog)
    context.emit('close', context)
    await asyncio.sleep(0.05)
    assert dialog.answers == []
