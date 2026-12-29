import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui.testing.user_simulation import user_simulation

from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profiles import FirstRun
from antidetect.gui.proxy_dialog import ProxyDialog
from antidetect.gui.proxy_field import ProxyEditDialog
from antidetect.gui.rows import RowGenerator
from antidetect.gui.session_text import SessionText
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import (
    ExitReport,
    GeoInfo,
    Profile,
    ProfileStatus,
    ProxyCheck,
    ProxyEntry,
    utc_now,
)
from tests.provider_proxy import ProviderProxy

KNOWN_LINE = 'http://bob-country-us:secret@v2.proxyempire.io:5000'
TIMER_LINE = 'http://bob-country-us-ttl-30m:secret@v2.proxyempire.io:5000'
LIMITED_LINE = 'http://td-customer-bob:secret@abc.na.thordata.net:9999'
GIVEN_LINE = 'http://bob-session-mine1234:secret@proxy.example:8080'
PORTS_LINE = '203.0.113.7:10000-10099:bob:secret'
MODEM_LINE = 'http://bob:secret@modem.example:8080 http://modem.example/change?key=token'
STATIC_LINE = '203.0.113.7:8080:bob:secret'
TEMPLATE = '{user}-s-{session}'


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Состояние GUI с пустой папкой данных."""
    return GuiState(ProfileManager(tmp_path))


def add_proxy(state: GuiState, line: str, template: str | None = None) -> ProxyEntry:
    """Сохранённый прокси из вставленной строки."""
    store = state.manager.store
    entry = store.add_pasted(pasted=[store.parser.parse_line(line)], tags=[])[0]

    return store.update_proxy(proxy_id=entry.proxy_id, changes={'sticky_template': template})


def add_profiles(state: GuiState, entry: ProxyEntry, count: int, keep_one_ip: bool = True) -> list[Profile]:
    """Профили, которым прокси дали в окне."""
    store = state.manager.store
    profiles = [store.save_profile(Profile(name=store.generate_name('Shop'))) for _ in range(count)]
    state.families.assign(
        proxy_by_profile={profile.profile_id: entry.proxy_id for profile in profiles},
        keep_one_ip=keep_one_ip,
    )

    return [store.get_profile(profile.profile_id) for profile in profiles]


def save_exit(state: GuiState, profile: Profile, ip: str, ip_changes: bool | None = None):
    """Последняя проверка профиля."""
    geo = GeoInfo(ip=ip, country_code='DE', timezone='Europe/Berlin')
    state.manager.sticky.save_check(
        profile_id=profile.profile_id,
        proxy=state.manager.sticky.determine_login(profile).proxy,
        check=ProxyCheck(is_ok=True, geo=geo, ip_changes=ip_changes),
    )


@pytest.mark.parametrize(
    ('line', 'keep_one_ip', 'texts'),
    [
        (KNOWN_LINE, True, ['ProxyEmpire keeps the IP of this profile.'] * 2),
        (KNOWN_LINE, False, ['ProxyEmpire changes the IP by itself.'] * 2),
        (LIMITED_LINE, True, ['Thordata keeps the IP of this profile for up to 90 minutes.'] * 2),
        (TIMER_LINE, True, ['ProxyEmpire keeps the IP of this profile.'] * 2),
        (GIVEN_LINE, True, ['This profile keeps the IP that came with the address.', 'This profile has an IP of its own.']),
        (PORTS_LINE, True, ['Port 10000 belongs to this profile.', 'Port 10001 belongs to this profile.']),
        (MODEM_LINE, True, ['The link of this proxy changes the IP for all its profiles.'] * 2),
        (STATIC_LINE, True, ['', '']),
    ],
)
def test_panel_says_whose_ip(state: GuiState, line: str, keep_one_ip: bool, texts: list[str]):
    """Панель говорит один факт про IP профиля, про обычный прокси молчит."""
    profiles = add_profiles(state, add_proxy(state, line), count=2, keep_one_ip=keep_one_ip)
    shown = [SessionText(state).describe_profile(profile, is_refused=False).text for profile in profiles]
    assert shown == texts


def test_panel_warns_about_changing_ip(state: GuiState):
    """IP меняется: у неизвестного прокси сказано, что сделать, у известного — что сессия не держит."""
    texts = SessionText(state)
    unknown = add_profiles(state, add_proxy(state, STATIC_LINE), count=1)[0]
    save_exit(state, unknown, '203.0.113.1', ip_changes=True)
    notice = texts.describe_profile(state.manager.store.get_profile(unknown.profile_id), is_refused=False)
    assert notice.is_warning
    assert notice.text.startswith('The IP changes with each request. Switch on sticky sessions')
    known = add_profiles(state, add_proxy(state, KNOWN_LINE), count=1)[0]
    save_exit(state, known, '203.0.113.2', ip_changes=True)
    notice = texts.describe_profile(state.manager.store.get_profile(known.profile_id), is_refused=False)
    assert notice.text.startswith('The IP still changes.')


def test_panel_names_profile_with_same_ip(state: GuiState):
    """Провайдер дал двум профилям один адрес: назван второй профиль и предложен новый IP."""
    profiles = add_profiles(state, add_proxy(state, KNOWN_LINE), count=2)
    for profile in profiles:
        save_exit(state, profile, '203.0.113.1')
    notice = SessionText(state).describe_profile(state.manager.store.get_profile('Shop 1'), is_refused=False)
    assert (notice.text, notice.is_warning, notice.has_new_ip) == ('Shop 2 has the same IP.', True, True)


@pytest.mark.parametrize(
    ('line', 'template', 'count', 'kept_count', 'text'),
    [
        (KNOWN_LINE, None, 0, 0, 'ProxyEmpire · own IP for each profile'),
        (KNOWN_LINE, None, 3, 3, 'ProxyEmpire · own IP for each profile'),
        (KNOWN_LINE, None, 3, 2, 'ProxyEmpire · 2 of 3 profiles keep one IP'),
        (KNOWN_LINE, None, 3, 1, 'ProxyEmpire · 1 of 3 profiles keeps one IP'),
        (STATIC_LINE, TEMPLATE, 2, 2, 'Own IP for each profile'),
        (PORTS_LINE, None, 3, 3, 'Own IP for each profile · 97 of 100 ports free'),
        (MODEM_LINE, None, 2, 2, 'One IP for all profiles · the link changes it'),
        (GIVEN_LINE, None, 1, 1, ''),
        (GIVEN_LINE, None, 3, 3, 'Own IP for each profile'),
        (STATIC_LINE, None, 3, 3, ''),
    ],
)
def test_row_counts_profiles_with_own_ip(
    state: GuiState,
    line: str,
    template: str | None,
    count: int,
    kept_count: int,
    text: str,
):
    """Строка прокси не обещает свой IP каждому, когда у части профилей переключатель выключен."""
    entry = add_proxy(state, line, template=template)
    profiles = add_profiles(state, entry, count=count)
    for profile in profiles[kept_count:]:
        state.manager.store.update_profile(profile_id=profile.profile_id, changes={'sticky_session': False})
    profiles = state.families.list_profiles(entry.proxy_id)
    assert SessionText(state).describe_row(entry=entry, profiles=profiles).text == text


def test_row_with_same_ip_promises_nothing(state: GuiState):
    """У двух профилей один адрес: строка прокси говорит только об этом, а не «own IP for each profile»."""
    entry = add_proxy(state, KNOWN_LINE)
    for profile in add_profiles(state, entry, count=2):
        save_exit(state, profile, '203.0.113.1')
    row = RowGenerator(state).generate_proxy_row(
        entry=entry,
        profiles=state.families.list_profiles(entry.proxy_id),
        children=state.families.list_children(entry.proxy_id),
    )
    assert [reason['text'] for reason in row['reasons']] == ['ProxyEmpire', '1 with the same IP']


async def test_panel_shows_ip_of_session(state: GuiState):
    """Панель показывает адрес выхода профиля: в списке прокси у сессий его нет."""
    profile = add_profiles(state, add_proxy(state, KNOWN_LINE), count=1)[0]
    save_exit(state, profile, '203.0.113.7')
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(lambda: editor.show(profile.profile_id)) as user:
        await user.open('/')
        assert editor.proxy_field.state_line.label.text == 'DE 203.0.113.7 · checked just now'


@pytest.mark.parametrize(
    ('line', 'is_switch_shown'),
    [(KNOWN_LINE, True), (GIVEN_LINE, False), (PORTS_LINE, False), (STATIC_LINE, False)],
)
async def test_switch_shown_with_choice(state: GuiState, line: str, is_switch_shown: bool):
    """Переключатель есть только там, где его можно и включить, и выключить."""
    profile = add_profiles(state, add_proxy(state, line), count=1)[0]
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(lambda: editor.show(profile.profile_id)) as user:
        await user.open('/')
        assert editor.sticky_field.switch.visible is is_switch_shown


@pytest.mark.parametrize('has_new_login', [False, True])
async def test_panel_lets_pages_go_on(state: GuiState, monkeypatch: pytest.MonkeyPatch, has_new_login: bool):
    """Страницы стоят из-за нового IP: в панели одна кнопка, продолжить с ним или перейти на уже взятый другой."""
    profile = add_profiles(state, add_proxy(state, KNOWN_LINE), count=1)[0]
    proxy = state.manager.sticky.determine_login(profile).proxy
    report = ExitReport(
        ip='198.51.100.9', country_code='DE', timezone='Europe/Berlin', checked_at=utc_now(), state='changed',
        text='The exit IP changed.', pages_stopped=True,
    )
    watcher = SimpleNamespace(report=report, plan=SimpleNamespace(proxy=proxy, headless=False))
    state.manager.sticky.watcher_by_id[profile.profile_id] = watcher
    runtime = state.manager.determine_state(profile.profile_id)
    runtime.status = ProfileStatus.RUNNING
    runtime.session = SimpleNamespace(
        profile=profile, plan=watcher.plan, closed=asyncio.Event(), started_at=utc_now(), cdp_url=None, display=None,
    )
    accepted: list[str] = []

    async def accept(profile_id: str):
        """Страницы идут дальше."""
        accepted.append(profile_id)
        watcher.report = report.model_copy(update={'pages_stopped': False})

    monkeypatch.setattr(state.manager, 'accept_exit', accept)
    if has_new_login:
        state.manager.store.update_profile(profile_id=profile.profile_id, changes={'sticky_key': 'b' * 32})
        save_exit(state, state.manager.store.get_profile(profile.profile_id), '203.0.113.8')
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(lambda: editor.show(profile.profile_id)) as user:
        await user.open('/')
        field = editor.sticky_field
        assert (field.accept_button.visible, field.restart_button.visible) == (not has_new_login, has_new_login)
        if not has_new_login:
            user.find('Go on with the new IP').click()
            await user.should_not_see('Go on with the new IP')
    assert accepted == ([] if has_new_login else [profile.profile_id])


@pytest.mark.parametrize('was_on', [True, False])
async def test_dialog_keeps_switch_that_is_off(state: GuiState, was_on: bool):
    """Профили уже на этом прокси, и «Keep one IP» у них выключен: вопрос начинается с выключенного."""
    entry = add_proxy(state, KNOWN_LINE)
    profiles = add_profiles(state, entry, count=2, keep_one_ip=was_on)
    dialog = ProxyDialog(state=state, profiles=profiles)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        assert dialog.preview.keep_one_ip is was_on
        dialog.form.proxy_id = add_proxy(state, LIMITED_LINE).proxy_id
        dialog._show_choice()
        assert dialog.preview.keep_one_ip


async def test_template_of_known_proxy_keeps_choice(state: GuiState):
    """Шаблон задан прокси известного провайдера: выключенный человеком переключатель не включается."""
    entry = add_proxy(state, KNOWN_LINE)
    profile = add_profiles(state, entry, count=1, keep_one_ip=False)[0]
    dialog = ProxyEditDialog(state)
    async with user_simulation(lambda: dialog.show(entry.proxy_id)) as user:
        await user.open('/')
        dialog.form.sticky_template = '{user}-sid-{session}-ttl-30m'
        dialog._save()
    assert not state.manager.store.get_profile(profile.profile_id).sticky_session


async def test_first_run_shows_ip_of_browser(state: GuiState, provider: ProviderProxy):
    """Форма первого профиля показывает тот же IP, с которым выйдет браузер."""
    add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    first_run = FirstRun(
        state=state,
        starter=ProfileStarter(state),
        open_proxies=lambda: None,
        open_import=lambda: None,
    )
    started: list[str] = []

    async def start(profile_id: str):
        """Запуск без браузера."""
        started.append(profile_id)

    first_run.starter.start = start
    async with user_simulation(first_run.render) as user:
        await user.open('/')
        first_run.proxy_field.paste_input.set_value(f'http://bob:secret@127.0.0.1:{provider.port}')
        first_run.proxy_field._add_pasted()
        await first_run.proxy_field.state_line.try_session()
        shown_exit = first_run.profile.sticky_exit
        await first_run._create()
    profile = state.manager.store.get_profile(started[0])
    login = state.manager.sticky.determine_login(profile)
    assert profile.sticky_exit == shown_exit
    assert await state.manager.locator.get_exit_ip(login.proxy) == shown_exit.geo.ip


async def test_refused_session_is_told_once(state: GuiState, provider: ProviderProxy):
    """Провайдер отверг логин с id: панель выключает переключатель и говорит, с чем профиль выходит теперь."""
    provider.username_pattern = '^bob$'
    entry = add_proxy(state, f'http://bob:secret@127.0.0.1:{provider.port}', template=TEMPLATE)
    profile = state.manager.store.save_profile(Profile(name='Shop'))
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(lambda: editor.show(profile.profile_id)) as user:
        await user.open('/')
        editor.proxy_field.select.set_value(entry.proxy_id)
        await editor.proxy_field.state_line.try_session()
        editor._refresh()
        text = editor.sticky_field.line.label.text
        assert 'refused the login with a session id' in text
        assert 'secret' not in text
        assert not editor.form.sticky_session
    assert not state.manager.store.get_profile(profile.profile_id).sticky_session


@pytest.mark.parametrize('was_started', [False, True])
def test_start_keeps_changing_ip(state: GuiState, was_started: bool):
    """Проверка прокси увидела, что IP меняется: запуск до неё и запуск после, который спрашивает адрес раз, слов не стирают."""
    entry = add_proxy(state, STATIC_LINE)
    profile = add_profiles(state, entry, count=1)[0]
    store = state.manager.store
    if was_started:
        save_exit(state, profile, ip='198.51.100.6')
    geo = GeoInfo(ip='198.51.100.7', country_code='DE', timezone='Europe/Berlin')
    check = ProxyCheck(is_ok=True, geo=geo, ip_changes=True)
    store.save_proxy_check(proxy_id=entry.proxy_id, check=check)
    for ip in ('', '198.51.100.8'):
        if ip:
            save_exit(state, profile, ip=ip)
        profile = store.get_profile(profile.profile_id)
        notice = SessionText(state).describe_profile(profile, is_refused=False)
        assert notice.text.startswith('The IP changes with each request.')
    assert store.get_proxy(entry.proxy_id).check.ip_changes
    assert profile.sticky_exit.ip_changes
