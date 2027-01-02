import asyncio
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from nicegui.testing.user_simulation import user_simulation

from antidetect.gui.constants import UNCHECKED_PLACE_NOTE
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profiles import FirstRun
from antidetect.gui.proxy_dialog import ProxyDialog
from antidetect.gui.proxy_field import ProxyActions, ProxyEditDialog, ProxyStateLine
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import SessionStateLine
from antidetect.gui.widgets import ConfirmDialog
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import show_editor

PROXY_TEXT = '203.0.113.7:1080:shop:secret'
SESSION_TEXT = 'customer-bob:secret@pr.oxylabs.io:7777'


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Состояние GUI, в котором проверка прокси не ходит в сеть."""

    async def check(state_line: ProxyStateLine):
        """Проверка, которая ничего не делает."""

    monkeypatch.setattr(ProxyStateLine, 'check', check)
    monkeypatch.setattr(ProxyActions, 'try_sessions', lambda actions, profile_ids, client: None)
    monkeypatch.setattr(SessionStateLine, 'try_session', check)

    return GuiState(ProfileManager(tmp_path))


@pytest.fixture
def editor(state: GuiState) -> ProfileEditor:
    """Панель профиля без страницы."""
    return ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)


@pytest.fixture
def questions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Заголовки вопросов, которые панель задала перед закрытием."""
    titles: list[str] = []
    monkeypatch.setattr(ConfirmDialog, 'show', lambda title, **fields: titles.append(title))

    return titles


def add_profiles(state: GuiState, proxy_ids: list[str | None], **fields) -> list[Profile]:
    """Сохранённые профили с этими прокси."""
    return [
        state.manager.store.save_profile(Profile(name=f'Shop {index}', proxy_id=proxy_id, **fields))
        for index, proxy_id in enumerate(proxy_ids)
    ]


def add_proxy(state: GuiState, text: str = PROXY_TEXT) -> str:
    """Сохранённый прокси."""
    store = state.manager.store

    return store.add_proxies(proxies=[store.parser.parse(text)], tags=[])[0].proxy_id


async def test_create_takes_typed_proxy(state: GuiState, editor: ProfileEditor):
    """Прокси и тег набраны без Enter, и сразу нажато «Create»: профиль получает оба, а не ходит со своего IP."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor.form.name = 'Shop'
        editor.tags_field.typed_text = 'warm'
        editor.proxy_field.paste_input.set_value(PROXY_TEXT)
        with user:
            await editor._create(is_started=False)
    profile = state.manager.store.find_profile('Shop')
    assert profile.proxy_id == add_proxy(state)
    assert profile.tags == ['warm']


@pytest.mark.parametrize(('text', 'is_sticky'), [(SESSION_TEXT, True), (PROXY_TEXT, False)])
async def test_typed_proxy_turns_session_on(state: GuiState, editor: ProfileEditor, text: str, is_sticky: bool):
    """Набран прокси, который принимает id сессии: «Keep one IP» включается сам, иначе IP менялся бы на каждый запрос."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor.form.name = 'Shop'
        editor.proxy_field.paste_input.set_value(text)
        with user:
            await editor._create(is_started=False)
    profile = state.manager.store.find_profile('Shop')
    assert profile.proxy_id
    assert profile.sticky_session is is_sticky


async def test_picked_proxy_turns_session_on(state: GuiState, editor: ProfileEditor):
    """Выбор из списка включает «Keep one IP», а выключенный человеком переключатель сам назад не включается."""
    proxy_id = add_proxy(state, SESSION_TEXT)
    profile = add_profiles(state=state, proxy_ids=[None])[0]
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.proxy_field.select.set_value(proxy_id)
        editor._refresh()
        assert state.manager.store.get_profile(profile.profile_id).sticky_session
        editor.form.sticky_session = False
        editor._refresh()
        editor.proxy_field.refresh()
        editor._refresh()
    saved = state.manager.store.get_profile(profile.profile_id)
    assert (saved.proxy_id, saved.sticky_session) == (proxy_id, False)


async def test_script_choice_stays_off(state: GuiState, editor: ProfileEditor):
    """Прокси профилю дал скрипт, пока панель открыта: переключатель остаётся таким, каким его оставил скрипт."""
    proxy_id = add_proxy(state, SESSION_TEXT)
    profile = add_profiles(state=state, proxy_ids=[None])[0]
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        state.manager.store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': proxy_id})
        editor._refresh()
        await asyncio.sleep(0.3)
        editor._refresh()
        assert editor.proxy_field.select.value == proxy_id
    assert not state.manager.store.get_profile(profile.profile_id).sticky_session


async def test_first_profile_keeps_one_ip(state: GuiState):
    """В форме первого профиля нет переключателя: прокси с сессиями включает его сам."""
    first_run = FirstRun(
        state=state,
        starter=ProfileStarter(state),
        open_proxies=lambda: None,
        open_import=lambda: None,
    )
    first_run.starter.start = AsyncMock()
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        first_run.proxy_field.paste_input.set_value(SESSION_TEXT)
        await first_run._create()
    assert [profile.sticky_session for profile in state.manager.store.list_profiles()] == [True]


async def test_first_screen_waits_for_check(state: GuiState):
    """Прокси вставлен или выбран, но не проверен: карточки не говорят «This computer», место станет известно после проверки."""
    first_run = FirstRun(
        state=state,
        starter=ProfileStarter(state),
        open_proxies=lambda: None,
        open_import=lambda: None,
    )
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        assert first_run.place_card.card.value == 'This computer'
        first_run.proxy_field.paste_input.set_value(SESSION_TEXT)
        for _ in range(2):
            assert first_run.place_card.card.value == 'Not checked'
            assert first_run.place_card.card.lines[-1].text == UNCHECKED_PLACE_NOTE
            assert first_run.clock_card.card.value == 'Not known yet'
            first_run.form.proxy_id = add_proxy(state)
            first_run.proxy_field.paste_input.set_value('')
            first_run.refresh()


async def test_new_template_turns_sessions_on(state: GuiState):
    """Шаблон сессии задан прокси, у которого уже есть профили: он сразу действует у всех, у каждого со своим id."""
    store = state.manager.store
    proxy_id = add_proxy(state)
    add_profiles(state=state, proxy_ids=[proxy_id, proxy_id])
    dialog = ProxyEditDialog(state)
    async with user_simulation(lambda: dialog.show(proxy_id)) as user:
        await user.open('/')
        dialog.form.sticky_template = '{user}-sid-{session}'
        dialog._save()
        profiles = store.list_profiles()
        assert all(profile.sticky_session for profile in profiles)
        assert len({state.manager.sticky.determine_login(profile).proxy for profile in profiles}) == 2
        store.update_profile(profile_id=profiles[0].profile_id, changes={'sticky_session': False})
        dialog.form.sticky_template = '{user}-sid-{session}-ttl-30m'
        dialog._save()
    assert not store.get_profile(profiles[0].profile_id).sticky_session


async def test_create_stops_on_wrong_proxy(state: GuiState, editor: ProfileEditor):
    """Текст не похож на прокси: профиль не создаётся, причина остаётся под полем."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor.form.name = 'Shop'
        editor.proxy_field.paste_input.set_value('not a proxy')
        await editor._create(is_started=True)
        assert editor.proxy_field.paste_input.error
    assert not state.manager.store.list_profiles()


@pytest.mark.parametrize(
    ('text', 'question_count', 'has_proxy'),
    [
        ('', 0, False),
        (PROXY_TEXT, 0, True),
        ('not a proxy', 1, False),
    ],
)
async def test_close_with_typed_proxy(
    state: GuiState,
    editor: ProfileEditor,
    questions: list[str],
    text: str,
    question_count: int,
    has_proxy: bool,
):
    """Панель закрыли, не нажав Enter: прокси сохранён, а про неверный текст есть вопрос."""
    profile = add_profiles(state=state, proxy_ids=[None])[0]
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.proxy_field.paste_input.set_value(text)
        editor._close()
    assert len(questions) == question_count
    assert bool(state.manager.store.get_profile(profile.profile_id).proxy_id) is has_proxy


async def test_field_takes_rotation_link(state: GuiState, editor: ProfileEditor):
    """В поле профиля вставлена строка продавца со ссылкой смены IP: прокси сохранён вместе с ней, как на странице Proxies."""
    profile = add_profiles(state=state, proxy_ids=[None])[0]
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.proxy_field.paste_input.set_value(f'{PROXY_TEXT} https://modem.example/change?key=1')
        editor._close()
    store = state.manager.store
    entry = store.get_proxy(store.get_profile(profile.profile_id).proxy_id)
    assert entry.rotate_url == 'https://modem.example/change?key=1'


@pytest.mark.parametrize(('text', 'reason'), [
    ('bob:secret@203.0.113.7:80 bob:secret@203.0.113.8:80', 'These are several proxies.'),
    ('socks4://203.0.113.7:1080', 'Unsupported proxy type socks4'),
    ('203.0.113.7:99999', 'The port of a proxy is a number'),
    ('nonsense', 'This is not a proxy address.'),
])
async def test_field_says_what_is_wrong(state: GuiState, editor: ProfileEditor, text: str, reason: str):
    """Две строки в поле для одного прокси, чужой тип, неверный порт: под полем своя причина, ничего не сохранено."""
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        editor.proxy_field.paste_input.set_value(text)
        assert not editor.proxy_field.take_typed()
        assert editor.proxy_field.paste_input.error.startswith(reason)
    assert not state.manager.store.proxy_by_id


async def test_blur_keeps_half_typed_tag(state: GuiState, editor: ProfileEditor):
    """Запоздалый blur соседнего поля сохраняет форму, но недописанный тег не трогает."""
    profile = add_profiles(state=state, proxy_ids=[None])[0]
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.form.notes = 'typed'
        editor.tags_field.typed_text = 'wa'
        editor._save()
        saved = state.manager.store.get_profile(profile.profile_id)
        assert (saved.notes, saved.tags) == ('typed', [])
        editor._save_all()
    assert state.manager.store.get_profile(profile.profile_id).tags == ['wa']


@pytest.mark.parametrize('is_app_closed', [True, False])
async def test_typed_texts_survive_quit(state: GuiState, editor: ProfileEditor, is_app_closed: bool):
    """Тег и прокси набраны без Enter, и тут закрыли приложение или вкладку: они сохранены."""
    profile = add_profiles(state=state, proxy_ids=[None])[0]
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.tags_field.typed_text = 'warm'
        editor.proxy_field.paste_input.set_value(PROXY_TEXT)
        if is_app_closed:
            state.save_forms()
        else:
            user.client.delete()
    saved = state.manager.store.get_profile(profile.profile_id)
    assert (saved.tags, bool(saved.proxy_id)) == (['warm'], True)


@pytest.mark.parametrize(
    ('text', 'saved_url'),
    [
        ('socks5://203.0.113.9:1080', 'socks5://203.0.113.9:1080'),
        ('socks5://203.0.113', PROXY_TEXT),
    ],
)
async def test_typed_address_survives_quit(state: GuiState, text: str, saved_url: str):
    """Приложение закрыли при открытом окне прокси: тег и целый адрес сохранены, недописанный адрес не тронул прежний."""
    proxy_id = add_proxy(state, PROXY_TEXT)
    dialog = ProxyEditDialog(state)
    async with user_simulation(lambda: dialog.show(proxy_id)) as user:
        await user.open('/')
        dialog.tags_field.typed_text = 'mobile'
        dialog.form.text = text
        state.save_forms()
    entry = state.manager.store.get_proxy(proxy_id)
    assert (entry.tags, entry.url) == (['mobile'], state.manager.store.parser.parse(saved_url).url)


async def test_one_undo_after_new_fingerprint(state: GuiState, editor: ProfileEditor):
    """После нового отпечатка на панели одна кнопка Undo, после следующей правки — обе: они отменяют разное."""
    profile = add_profiles(state=state, proxy_ids=[None], browser='abs', seed=7)[0]
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor._renew_fingerprint()
        assert editor.save_status.undo_button.visible is False
        editor.form.notes = 'typed'
        editor._save()
        editor._refresh()
        assert editor.save_status.undo_button.visible is True


@pytest.mark.parametrize(
    ('has_proxies', 'common_id'),
    [
        ([True, True], 'proxy'),
        ([False, False], ''),
        ([True, False], None),
    ],
)
def test_dialog_opens_on_common_proxy(state: GuiState, has_proxies: list[bool], common_id: str | None):
    """В вопросе про несколько профилей выбран их общий прокси, а разные — ничего не выбрано, «No proxy» не подставлен."""
    proxy_id = add_proxy(state)
    profiles = add_profiles(state=state, proxy_ids=[proxy_id if has_proxy else None for has_proxy in has_proxies])
    dialog = ProxyDialog(state=state, profiles=profiles)
    assert dialog.form.proxy_id == (proxy_id if common_id == 'proxy' else common_id)


async def test_dialog_gives_typed_proxy(state: GuiState):
    """Прокси вставлен в вопросе для трёх профилей: кнопка включается, предупреждает об общем IP и отдаёт его всем."""
    profiles = add_profiles(state=state, proxy_ids=[add_proxy(state), None, None])
    dialog = ProxyDialog(state=state, profiles=profiles)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        assert not dialog.use_button.enabled
        dialog.proxy_field.paste_input.set_value('198.51.100.9:8080')
        assert dialog.use_button.enabled
        assert dialog.preview.label.text == 'All 3 profiles get the same IP.'
        dialog._use()
    proxy_ids = {profile.proxy_id for profile in state.manager.store.list_profiles()}
    assert len(proxy_ids) == 1
    assert state.manager.store.proxy_by_id[proxy_ids.pop()].url.endswith('198.51.100.9:8080')


@pytest.mark.parametrize('is_saved', [True, False])
@pytest.mark.parametrize(
    ('text', 'answer', 'is_enough'),
    [
        ('customer-bob:secret@pr.oxylabs.io:7777', 'Each profile gets its own IP.', True),
        ('203.0.113.7:10000-10009:bob:secret', 'Each profile gets its own IP.', True),
        ('203.0.113.7:10000-10001:bob:secret', 'No free port for 1 of 3 profiles.', False),
        ('203.0.113.7:8080:bob:secret', 'All 3 profiles get the same IP.', True),
    ],
)
async def test_dialog_says_who_gets_own_ip(state: GuiState, text: str, answer: str, is_enough: bool, is_saved: bool):
    """Вопрос о прокси для трёх профилей, выбранном или набранном, говорит, свой ли адрес у каждого, и не даёт раздать лишнего."""
    store = state.manager.store
    profiles = add_profiles(state=state, proxy_ids=[None, None, None])
    dialog = ProxyDialog(state=state, profiles=profiles)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        assert dialog.use_button.enabled
        if is_saved:
            dialog.form.proxy_id = add_proxy(state, text)
        else:
            dialog.proxy_field.paste_input.set_value(text)
        dialog._show_choice()
        assert dialog.preview.label.text.startswith(answer)
        assert dialog.use_button.enabled is is_enough
        dialog._use()
    given = [profile for profile in store.list_profiles() if profile.proxy_id]
    assert len(given) == (3 if is_enough else 0)
    logins = {state.manager.sticky.determine_login(profile).proxy for profile in given}
    assert len(logins) == (3 if answer.startswith('Each') else int(is_enough))


@pytest.mark.parametrize(
    ('profile_count', 'is_switch_on', 'is_kept'),
    [
        (3, True, True),
        (3, False, False),
        (1, True, True),
        (1, False, False),
    ],
)
async def test_dialog_asks_about_one_ip(state: GuiState, profile_count: int, is_switch_on: bool, is_kept: bool):
    """«Keep one IP» включён с самого начала, а выключенный честно говорит, что адреса меняет провайдер."""
    profiles = add_profiles(state=state, proxy_ids=[None] * profile_count)
    dialog = ProxyDialog(state=state, profiles=profiles)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        dialog.form.proxy_id = add_proxy(state, 'customer-bob:secret@pr.oxylabs.io:7777')
        dialog._show_choice()
        assert dialog.preview.switch_line.visible
        assert dialog.preview.row.visible
        dialog.preview.keep_one_ip = is_switch_on
        dialog.preview._refresh()
        assert ('changes the IPs by itself' in dialog.preview.label.text) is not is_switch_on
        dialog._use()
    assert all(profile.sticky_session is is_kept for profile in state.manager.store.list_profiles())


async def test_dialog_takes_proxy_away(state: GuiState):
    """«No proxy» для нескольких профилей убирает прокси у всех."""
    proxy_id = add_proxy(state)
    dialog = ProxyDialog(state=state, profiles=add_profiles(state=state, proxy_ids=[proxy_id, proxy_id]))
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        dialog.form.proxy_id = ''
        dialog._show_choice()
        assert dialog.use_button.text == 'Use for 2 profiles'
        dialog._use()
    assert not state.manager.store.group_profiles_by_proxy()


@pytest.mark.parametrize(
    ('has_proxies', 'text'),
    [
        ([True, False, True], '2 of them have another proxy now, it is replaced.'),
        ([True, False], '1 of them has another proxy now, it is replaced.'),
        ([True, True], 'All of them have another proxy now, it is replaced.'),
        ([False, False], ''),
        ([True], ''),
    ],
)
async def test_dialog_warns_about_replaced(state: GuiState, has_proxies: list[bool], text: str):
    """Прокси дают нескольким профилям: про тех, кто потеряет нынешний, сказано до клика."""
    old_id = add_proxy(state)
    profiles = add_profiles(state=state, proxy_ids=[old_id if has_proxy else None for has_proxy in has_proxies])
    dialog = ProxyDialog(state=state, profiles=profiles)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        dialog.form.proxy_id = add_proxy(state, '203.0.113.9:8080:bob:secret')
        dialog._show_choice()
        assert dialog.replaced_label.text == text
        dialog.form.proxy_id = ''
        dialog._show_choice()
        assert not dialog.replaced_label.text
