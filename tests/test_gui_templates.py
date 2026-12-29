from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User, user_simulation

from antidetect.abs_install import AbsInstallation
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profile_import import ProfileImportDialog
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxies import ProxiesPage
from antidetect.gui.state import GuiState
from antidetect.gui.templates import SaveTemplateDialog, TemplateField
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.profile_templates import ProfileTemplates
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile
from tests.conftest import needs_posix, wait_until
from tests.test_gui_proxies import add_proxy


@pytest.fixture
def state(tmp_path: Path, host_mac: Callable, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Окно на Маке с ABS, где есть шаблон Germany."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: 'macos-arm64')
    state = GuiState(ProfileManager(tmp_path))
    state.manager.store.update_settings({'is_warm_up_known': True})
    templates = ProfileTemplates(state.manager.store)
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        tags=['shop'],
        start_urls=['https://shop.example/'],
        timezone='Europe/Berlin',
        lean=True,
    )
    templates.save(templates.generate_template(name='Germany', profile=profile))

    return state


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения окна."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'show_button', lambda text, **_: texts.append(text))
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: texts.append(text))

    return texts


def make_page(state: GuiState) -> ProfilesPage:
    """Страница профилей."""
    return ProfilesPage(
        state=state,
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=partial(print),
        open_logins=print,
    )


def pick_template(user: User, template_field: TemplateField, name: str):
    """Выбирает шаблон в списке формы."""
    with user:
        template_field.select.set_value(name)


@needs_posix
async def test_save_as_template(state: GuiState, toasts: list[str]):
    """Имя предлагается по профилю, кнопка честно говорит, что шаблон с таким именем заменится."""
    opened: list[str] = []
    dialog = SaveTemplateDialog(state=state, open_several=opened.append)
    profile = Profile(name='germany', browser=BrowserKind.CHROME, tags=['new'])
    async with user_simulation(lambda: dialog.show(profile)) as user:
        await user.open('/')
        await user.should_see('Google Chrome, tags: new')
        await user.should_see('Replace')
        user.find(kind=ui.input).clear().type('  France ')
        await user.should_not_see('Replace')
        user.find(kind=ui.button, content='Save').click()
        await wait_until(lambda: toasts, 'Шаблон не сохранён')
    assert toasts == ['The template France is saved.']
    assert [template.name for template in dialog.templates.list_templates()] == ['France', 'Germany']


@needs_posix
async def test_several_profiles_from_template(state: GuiState, toasts: list[str]):
    """
    Имя берётся у шаблона, номера идут с первого, у каждого профиля своё устройство. Прокси у них
    нет, и окно говорит об этом сразу.
    """
    page = make_page(state)
    state.manager.store.save_profile(Profile(name='Mine'))
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.several_dialog.show()
        await user.should_see('Each profile gets a device of its own.')
        pick_template(user, template_field=page.several_dialog.template_field, name='Germany')
        await user.should_see('ABS, Windows, tags: shop, 1 start page, Europe/Berlin')
        [count_input] = user.find(kind=ui.number).elements
        count_input.set_value(3)
        await user.should_see('Create 3 profiles')
        user.find('Create 3 profiles').click().click()
        await wait_until(lambda: toasts, 'Профили не созданы')
    profiles = [profile for profile in state.manager.store.list_profiles() if profile.name != 'Mine']
    assert [profile.name for profile in profiles] == ['Germany 1', 'Germany 2', 'Germany 3']
    assert {(profile.fingerprint_platform, profile.timezone, profile.lean) for profile in profiles} == {
        (FingerprintPlatform.WINDOWS, 'Europe/Berlin', True),
    }
    assert len({profile.seed for profile in profiles}) == 3
    assert toasts == ['3 profiles are added. They have no proxy yet.']


@needs_posix
async def test_new_profiles_get_proxy(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Кнопка сообщения спрашивает прокси сразу для всех новых профилей."""
    buttons: list[Callable[[], None]] = []
    monkeypatch.setattr(Toast, 'show_button', lambda text, button_title, on_click, timeout_ms: buttons.append(on_click))
    page = make_page(state)
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.several_dialog.show()
        [count_input] = user.find(kind=ui.number).elements
        count_input.set_value(3)
        user.find('Create 3 profiles').click()
        await wait_until(lambda: buttons, 'Профили не созданы')
        with user:
            buttons[0]()
        await user.should_see('Proxy for 3 profiles')


@needs_posix
async def test_typed_name_is_kept(state: GuiState):
    """Шаблон не меняет имя, которое человек уже написал."""
    dialog = make_page(state).several_dialog
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        user.find(kind=ui.input).clear().type('Mail')
        pick_template(user, template_field=dialog.template_field, name='Germany')
        await user.should_see('ABS, Windows', retries=5)
        assert dialog.form.name == 'Mail'


@needs_posix
async def test_deleted_template_comes_back(state: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Удалённый шаблон возвращается той же кнопкой «Undo», без шаблонов окно говорит, как его сделать."""
    undos: list[Callable[[], None]] = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append(on_undo))
    dialog = make_page(state).several_dialog
    async with user_simulation(partial(dialog.show, 'Germany')) as user:
        await user.open('/')
        with user:
            dialog.template_field._delete()
        await user.should_see('Save as a template…')
        assert dialog.template_field.templates.list_templates() == []
        with user:
            undos[0]()
        await user.should_see('ABS, Windows, tags: shop')
    assert [template.name for template in dialog.template_field.templates.list_templates()] == ['Germany']


@needs_posix
async def test_new_profile_takes_template(state: GuiState):
    """В панели нового профиля шаблон меняет настройки, а имя, заметки и прокси человека остаются."""
    entry = add_proxy(state, '203.0.113.7:8080')
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(lambda: editor.show(None)) as user:
        await user.open('/')
        editor.form.name = 'Anna'
        editor.form.notes = 'mine'
        editor.form.proxy_id = entry.proxy_id
        first_seed = editor.form.seed
        pick_template(user, template_field=editor.template_field, name='Germany')
        await wait_until(lambda: editor.form.seed != first_seed, 'Устройство для Windows не выбрано')
        pick_template(user, template_field=editor.template_field, name='')
        await wait_until(lambda: not editor.form.tags, 'Настройки шаблона не ушли')
        pick_template(user, template_field=editor.template_field, name='Germany')
        await wait_until(lambda: editor.form.tags, 'Настройки шаблона не пришли')
        with user:
            await editor._create(is_started=False)
    [profile] = state.manager.store.list_profiles()
    assert (profile.name, profile.notes, profile.proxy_id) == ('Anna', 'mine', entry.proxy_id)
    assert (profile.fingerprint_platform, profile.tags) == (FingerprintPlatform.WINDOWS, ['shop'])
    assert (profile.start_urls, profile.timezone, profile.lean) == (['https://shop.example/'], 'Europe/Berlin', True)


@needs_posix
async def test_no_template_row_without_templates(state: GuiState):
    """Пока шаблонов нет, в панели нового профиля нет и строки про них."""
    ProfileTemplates(state.manager.store).delete('Germany')
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(lambda: editor.show(None)) as user:
        await user.open('/')
        await user.should_see('Notes')
        await user.should_not_see('Template')


@needs_posix
async def test_proxies_make_profiles_from_template(state: GuiState):
    """Профили на выбранных прокси берут шаблон, строка с системой уходит: она есть в шаблоне."""
    entry = add_proxy(state, 'socks5://bob:secret@203.0.113.7:1080')
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.table.selected = page.table.rows
        with page.table:
            page._open_create_dialog()
        assert page.system_row.visible
        pick_template(user, template_field=page.template_field, name='Germany')
        await wait_until(lambda: not page.system_row.visible, 'Строка системы осталась')
        user.find('Create 1 profile').click()
        await user.should_see('Created 1 profile.')
    [profile] = state.families.list_profiles(entry.proxy_id)
    assert (profile.name, profile.tags, profile.lean) == ('Profile 1', ['shop'], True)
    assert profile.fingerprint_platform is FingerprintPlatform.WINDOWS


@needs_posix
async def test_import_offers_template(state: GuiState):
    """Шаблон выбирают там же, где видно, что добавится."""
    dialog = ProfileImportDialog(state)
    async with user_simulation(lambda: None) as user:
        await user.open('/')
        with user:
            dialog.show()
        user.find('Paste text…').click()
        user.find(kind=ui.textarea).type('name\nAnna\nBob\n')
        user.find('Next').click()
        await user.should_see('2 profiles will be added')
        pick_template(user, template_field=dialog.template_field, name='Germany')
        user.find(kind=ui.button, content='Import').click()
        await user.should_see('2 profiles are added.')
    assert {(profile.name, profile.timezone) for profile in state.manager.store.list_profiles()} == {
        ('Anna', 'Europe/Berlin'),
        ('Bob', 'Europe/Berlin'),
    }
