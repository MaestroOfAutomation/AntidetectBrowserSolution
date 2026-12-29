"""Пароли, которые человек сохраняет в ABS: какие браузеры их отдают и что с ними бывает."""
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.abs_features import AbsFeatures
from antidetect.login_vault import LockedVaultError, LoginVault
from antidetect.logins import LoginBook
from antidetect.manager import ProfileManager
from antidetect.saved_passwords import SavedPasswordDesk
from antidetect.store import Store
from antidetect.structures import BrowserKind, Profile

EVENT = {'url': 'https://shop.example/login', 'username': 'ann', 'password': 'Kq7-violet'}


class StubDevtools:
    """Подключение к браузеру: помнит команды и отдаёт события."""

    def __init__(self, error: str):
        self.error = error
        self.commands: list[tuple[str, dict]] = []
        self.handler_by_event: dict[str, Callable] = {}
        self.is_detached = False

    def on(self, event: str, handler: Callable):
        """Запоминает, кто слушает событие."""
        self.handler_by_event[event] = handler

    async def send(self, method: str, parameters: dict):
        """Выполняет команду."""
        if self.error:
            raise PlaywrightError(self.error)

        self.commands.append((method, parameters))

    async def detach(self):
        """Отключается."""
        self.is_detached = True


class StubSession:
    """Открытый браузер профиля."""

    def __init__(self, profile: Profile, error: str = ''):
        self.profile = profile
        self.connections: list[StubDevtools] = []
        self.error = error
        self.context = SimpleNamespace(browser=self)

    async def new_browser_cdp_session(self) -> StubDevtools:
        """Подключается к браузеру."""
        self.connections.append(StubDevtools(self.error))

        return self.connections[-1]

    def save_password(self):
        """Человек нажимает «Сохранить»."""
        self.connections[-1].handler_by_event['Browser.passwordSaved'](EVENT)


@pytest.fixture(autouse=True)
def new_abs(monkeypatch: pytest.MonkeyPatch):
    """ABS, которая сообщает о сохранённых паролях."""
    monkeypatch.setattr(AbsFeatures, 'list_names', lambda self: frozenset({'saved_passwords'}))


def make_desk(store: Store, **changes) -> tuple[SavedPasswordDesk, StubSession]:
    """Приложение и открытый профиль shop."""
    profile = Profile(**({'profile_id': 'shop', 'name': 'shop', 'browser': BrowserKind.ABS} | changes))
    store.save_profile(profile)

    return SavedPasswordDesk(LoginBook(store)), StubSession(profile)


async def test_saved_password_comes_to_logins(store: Store, logs: list[str]):
    """Человек сохранил пароль в браузере: запись есть, а пароля нет ни в журнале, ни в тексте записи."""
    desk, session = make_desk(store)
    await desk.attach(session)
    await desk.attach(session)
    [devtools] = session.connections
    assert devtools.commands == [('Browser.setSavedPasswordEvents', {'enabled': True})]
    session.save_password()
    [login] = desk.book.list_logins()
    assert (login.site, login.login, login.password, login.profile_ids) == ('shop.example', 'ann', 'Kq7-violet', ['shop'])
    assert 'Kq7-violet' not in ''.join([*logs, repr(login)])


@pytest.mark.parametrize(('changes', 'setting', 'features'), [
    ({'browser': BrowserKind.CHROME}, True, {'saved_passwords'}),
    ({'throwaway': True}, True, {'saved_passwords'}),
    ({}, False, {'saved_passwords'}),
    ({}, True, set()),
])
async def test_where_passwords_stay(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict,
    setting: bool,
    features: set[str],
):
    """Другой браузер, одноразовый профиль, выключенный переключатель и прежняя ABS паролей не отдают."""
    monkeypatch.setattr(AbsFeatures, 'list_names', lambda self: frozenset(features))
    store.update_settings({'takes_saved_passwords': setting})
    desk, session = make_desk(store, **changes)
    await desk.attach(session)
    assert not session.connections


async def test_closed_browser_starts_anyway(store: Store, logs: list[str]):
    """Браузер не ответил: профиль работает дальше, а пароли остаются в нём."""
    desk, session = make_desk(store)
    session.error = 'Target closed'
    await desk.attach(session)
    assert session not in desk.devtools_by_session
    assert 'Passwords of a browser stay in it' in ''.join(logs)


async def test_closed_logins_lose_nothing(store: Store, monkeypatch: pytest.MonkeyPatch, logs: list[str]):
    """Хранилище заперто: пароль остаётся в браузере, в журнале причина без самого пароля."""
    desk, session = make_desk(store)
    await desk.attach(session)

    def refuse(self: LoginVault):
        raise LockedVaultError('The key of the logins is not on this computer.')

    monkeypatch.setattr(LoginVault, 'change', refuse)
    session.save_password()
    text = ''.join(logs)
    assert 'Password stays only in the browser' in text
    assert 'Kq7-violet' not in text


async def test_switch_works_in_open_profiles(tmp_path):
    """Переключатель действует сразу, открытый профиль перезапускать не нужно."""
    manager = ProfileManager(tmp_path)
    _, session = make_desk(manager.store)
    manager.determine_state('shop').session = session
    await manager.turn_saved_passwords(takes_passwords=True)
    await manager.turn_saved_passwords(takes_passwords=False)
    assert [devtools.is_detached for devtools in session.connections] == [True]
    assert not manager.store.settings.takes_saved_passwords
    await manager.turn_saved_passwords(takes_passwords=True)
    assert len(session.connections) == 2
