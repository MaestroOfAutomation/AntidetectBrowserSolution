import asyncio
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from antidetect.ai.structures import AiRun, AiTask, EntryKind, RunEntry, RunStatus, Verdict
from antidetect.browser import ChromeSetup
from antidetect.gui.constants import THROWAWAY_NOTE
from antidetect.gui.formatter import Formatter
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import SessionStateLine
from antidetect.manager import ProfileEvent, ProfileManager
from antidetect.structures import (
    BrowserKind,
    ExitReport,
    GeoInfo,
    Profile,
    ProfileStatus,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    utc_now,
)
from tests.conftest import needs_posix

PROXY_URL = 'socks5://user:secret@203.0.113.7:1080'
TEMPLATE = '{user}-session-{session}'


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Состояние GUI над пустым хранилищем."""
    return GuiState(ProfileManager(tmp_path))


@pytest.fixture
def entry(state: GuiState) -> ProxyEntry:
    """Прокси, для логина которого известен шаблон сессии."""
    store = state.manager.store
    added = store.add_proxies(proxies=[store.parser.parse(PROXY_URL)], tags=[])[0]

    return store.update_proxy(proxy_id=added.proxy_id, changes={'sticky_template': TEMPLATE})


def make_geo(ip: str, country_code: str = 'DE') -> GeoInfo:
    """Выход прокси с заданным адресом."""
    return GeoInfo(ip=ip, country_code=country_code, city='Berlin', timezone='Europe/Berlin')


def add_sticky_profile(state: GuiState, entry: ProxyEntry, name: str, ip: str | None) -> Profile:
    """Профиль со своим IP, проверенным сейчас, или ещё без проверки."""
    sticky = state.manager.sticky
    profile = state.manager.store.save_profile(Profile(name=name, proxy_id=entry.proxy_id, sticky_session=True))
    if ip:
        sticky.save_check(
            profile_id=profile.profile_id,
            proxy=sticky.determine_login(profile).proxy,
            check=ProxyCheck(is_ok=True, geo=make_geo(ip)),
        )

    return state.manager.store.get_profile(profile.profile_id)


def open_browser(state: GuiState, profile: Profile, proxy: Proxy | None = None, abs_build: str | None = None):
    """Работающий браузер профиля."""
    runtime = state.manager.determine_state(profile.profile_id)
    runtime.status = ProfileStatus.RUNNING
    runtime.session = SimpleNamespace(
        profile=profile,
        plan=SimpleNamespace(proxy=proxy, headless=False, abs_build=abs_build),
        closed=asyncio.Event(),
        started_at=utc_now(),
        cdp_url=None,
        display=None,
    )


def test_deleted_proxy_makes_problem(state: GuiState):
    """Профиль с удалённым прокси виден в Problems до запуска."""
    profile = state.manager.store.save_profile(Profile(name='Shop', proxy_id='gone1234'))
    rows = RowGenerator(state)
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    assert rows.is_problem(profile)
    assert (row['location_text'], row['location_class']) == ('Deleted proxy', 'bad')


@pytest.mark.parametrize(
    ('fields', 'lines', 'action'),
    [
        ({'status': RunStatus.RUNNING}, ('AI task', 'Compare prices', 'go'), 'watch'),
        ({'status': RunStatus.ASKING}, ('Needs you', 'Which size?', 'asks'), 'answer'),
        ({'status': RunStatus.RUNNING, 'is_page_taken': True}, ('Waits for you', 'You took control', 'asks'), 'give_back'),
        ({'status': RunStatus.ASKING, 'is_page_taken': True}, ('Waits for you', 'You took control', 'asks'), 'give_back'),
    ],
)
def test_row_of_profile_where_ai_works(state: GuiState, fields: dict, lines: tuple[str, str, str], action: str):
    """В строке видно задание нейросети, её вопрос или забранная страница, и кнопка к этому, а не к закрытию браузера."""
    state.ai.save_task(AiTask(task_id='t1', name='Compare prices', prompt='Find the price'))
    profile = state.manager.store.save_profile(Profile(name='Shop'))
    open_browser(state, profile)
    run = AiRun(task_id='t1', profile_id=profile.profile_id, profile_name='Shop', model='m', **fields)
    run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which size?'))
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None, run=run)
    assert (row['state_text'], row['state_note'], row['state_look']) == lines
    assert (row['action'], row['state_event']) == (action, 'open_run')


def test_row_of_last_run(state: GuiState):
    """У закрытого профиля видно, чем кончилась последняя задача, а без неё сколько он был открыт."""
    state.ai.save_task(AiTask(task_id='t1', name='Compare prices', prompt='Find the price'))
    started_at = utc_now() - timedelta(minutes=30)
    profile = state.manager.store.save_profile(Profile(name='Shop', last_started_at=started_at))
    run = AiRun(task_id='t1', profile_id=profile.profile_id, profile_name='Shop', model='m', status=RunStatus.DONE, verdict=Verdict.SUCCESS)
    run.entries.append(RunEntry(kind=EntryKind.RESULT, text='749 €'))
    rows = RowGenerator(state)
    row = rows.generate_profile_row(profile=profile, new_profile_id=None, last_run=run)
    assert (row['state_text'], row['state_note'], row['action']) == ('30 min ago', 'Success · Compare prices', 'start')
    # Профиль открывали и после задачи: она уже не последнее, что в нём было.
    run.entries[-1].created_at = started_at - timedelta(minutes=1)
    assert 'state_note' not in rows.generate_profile_row(profile=profile, new_profile_id=None, last_run=run)


def test_row_of_new_profile(state: GuiState):
    """Профиль, который ещё не открывали, так и говорит, а не показывает пустое место."""
    row = RowGenerator(state).generate_profile_row(profile=Profile(name='Shop'), new_profile_id=None)
    assert (row['state_text'], row['state_look'], row['action']) == ('Never started', 'muted', 'start')


def test_failed_proxy_keeps_its_place(state: GuiState, entry: ProxyEntry):
    """Прокси, который не ответил, назван причиной, а его адрес и пароль в подсказку не попадают целиком."""
    store = state.manager.store
    store.save_proxy_check(proxy_id=entry.proxy_id, check=ProxyCheck(is_ok=False, error='Timed out'))
    profile = store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id))
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert RowGenerator(state).is_problem(profile)
    assert row['location_text'].startswith('Failed')
    assert 'secret' not in row['location_title'] + row['copy_note']


def test_sticky_profile_shows_its_own_ip(state: GuiState, entry: ProxyEntry):
    """Профиль со своим IP показывает IP своей сессии, а не проверки прокси, и упавшая проверка прокси ему не проблема."""
    store = state.manager.store
    store.save_proxy_check(proxy_id=entry.proxy_id, check=ProxyCheck(is_ok=False, error='Timed out'))
    profile = add_sticky_profile(state, entry, name='Shop', ip='198.51.100.7')
    rows = RowGenerator(state)
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['ip'], row['can_renew_ip']) == ('198.51.100.7', True)
    assert not rows.is_problem(profile)


@pytest.mark.parametrize(
    ('ips', 'location_text', 'ip', 'check_text'),
    [
        ([None], '', None, 'Not checked'),
        (['198.51.100.7'], '', '198.51.100.7', 'Works'),
        (['198.51.100.7', '198.51.100.8'], '2 IPs', '', 'Works'),
    ],
)
def test_sticky_proxy_is_not_unchecked(
    state: GuiState,
    entry: ProxyEntry,
    ips: list[str | None],
    location_text: str,
    ip: str | None,
    check_text: str,
):
    """Прокси, который живёт только в сессиях профилей, показывает их адреса, а «Not checked» говорит один раз."""
    profiles = [add_sticky_profile(state, entry, name=f'Shop {number}', ip=ip_text) for number, ip_text in enumerate(ips)]
    row = RowGenerator(state).generate_proxy_row(entry=entry, profiles=profiles, children=[])
    assert (row['location_text'], row.get('ip'), row['check_text']) == (location_text, ip, check_text)


def test_throwaway_row_says_that_it_vanishes(state: GuiState):
    """Одноразовый профиль предупреждает под именем, что исчезнет, а заметка остаётся заметкой."""
    profile = Profile(name='Throwaway 3f9a1c2e', throwaway=True, notes='VIP account')
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['state_text'], row['notes'], row['vanish_text']) == ('Never started', 'VIP account', THROWAWAY_NOTE)
    state.problem_by_profile[profile.profile_id] = 'The proxy does not answer'
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['state_note'], row['vanish_text']) == ('The proxy does not answer', THROWAWAY_NOTE)


def test_crashed_throwaway_row(state: GuiState):
    """После падения браузера в строке причина и срок, новый запуск убирает и то и другое."""
    profile = Profile(name='One-time 1', throwaway=True)
    rows = RowGenerator(state)
    state.on_profile_event(ProfileEvent(profile.profile_id, ProfileStatus.STOPPED, 'The browser has crashed'))
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['state_text'], row['state_note']) == ('The browser has crashed', 'Just now')
    assert row['vanish_text'] == 'Vanishes within 10 minutes'
    state.on_profile_event(ProfileEvent(profile.profile_id, ProfileStatus.STARTING, ''))
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['state_text'], row['vanish_text']) == ('Never started', THROWAWAY_NOTE)


def test_long_tags_are_counted(state: GuiState):
    """Восемь тегов не растягивают строку: видны три и число остальных."""
    profile = Profile(name='Shop', tags=[f'tag{number}' for number in range(8)])
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['shown_tags'], row['more_tags']) == (['tag0', 'tag1', 'tag2'], 5)


@pytest.mark.parametrize(
    ('url', 'short_host', 'port'),
    [
        ('http://a:b@gateway.eu-central.example.com:22225', 'gateway.eu-central.example.com', ':22225'),
        ('socks5://[2001:db8:85a3:8d3:1319:8a2e:370:7348]:1080', '[2001:db8:…:7348]', ':1080'),
        ('http://203.0.113.7:8080', '203.0.113.7', ':8080'),
    ],
)
def test_proxy_row_keeps_port(state: GuiState, url: str, short_host: str, port: str):
    """Порт стоит отдельно: длинный адрес сжимается, а порт виден всегда."""
    store = state.manager.store
    entry = store.add_proxies(proxies=[store.parser.parse(url)], tags=[])[0]
    row = RowGenerator(state).generate_proxy_row(entry=entry, profiles=[], children=[])
    assert (row['short_host'], row['port']) == (short_host, port)


def fail_check(state: GuiState, profile: Profile):
    """Последняя проверка выхода профиля не прошла."""
    state.manager.sticky.save_check(
        profile_id=profile.profile_id,
        proxy=state.manager.sticky.determine_login(profile).proxy,
        check=ProxyCheck(is_ok=False, error='Connection refused'),
    )


def test_place_stays_while_proxy_is_checked(state: GuiState):
    """Повторная проверка не прячет город и IP под обрезанным «Chec…», новый прокси говорит «Checking…»."""
    store = state.manager.store
    known, new = store.add_proxies(
        proxies=[store.parser.parse(f'203.0.113.{number}:8080') for number in (9, 10)], tags=[],
    )
    geo = GeoInfo(ip='198.51.100.7', country_code='BR', timezone='America/Sao_Paulo', city='São Paulo')
    known = store.save_proxy_check(known.proxy_id, ProxyCheck(is_ok=True, geo=geo))
    state.checking_proxy_ids.update({known.proxy_id, new.proxy_id})
    rows = [RowGenerator(state).generate_proxy_row(entry=entry, profiles=[], children=[]) for entry in (known, new)]
    assert [(row['checking'], row['location_text']) for row in rows] == [(True, ''), (True, 'Checking…')]
    assert (rows[0]['city'], rows[0]['ip']) == ('São Paulo', '198.51.100.7')


def test_failed_proxy_starts_with_reason(state: GuiState):
    """На странице Proxies «Failed» уже стоит в столбце Last check: место в строке отдано причине, иначе её обрезает."""
    store = state.manager.store
    entry = store.add_proxies(proxies=[store.parser.parse('203.0.113.9:8080:bob:pass')], tags=[])[0]
    entry = store.save_proxy_check(entry.proxy_id, ProxyCheck(is_ok=False, error='wrong login or password: 407 No'))
    row = RowGenerator(state).generate_proxy_row(entry=entry, profiles=[], children=[])
    assert row['location_text'] == 'Wrong login or password'
    assert row['check_text'].startswith('Failed')


@pytest.mark.parametrize('ip', ['198.51.100.7', None])
def test_failed_session_is_problem(state: GuiState, entry: ProxyEntry, ip: str | None):
    """Свой выход профиля не отвечает: это видно в таблице, в Problems и на панели, даже если раньше он работал."""
    profile = add_sticky_profile(state, entry, name='Shop', ip=ip)
    fail_check(state, profile)
    profile = state.manager.store.get_profile(profile.profile_id)
    rows = RowGenerator(state)
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    assert row['location_text'].startswith('Failed: ')
    assert rows.is_problem(profile)
    line = SessionStateLine(state=state, get_profile=lambda: profile, on_try=lambda: None, on_change=lambda profile_id, changes: None)
    check = line.find_check(entry)
    assert (check.is_ok, check.error) == (False, 'Connection refused')


def test_proxy_row_counts_its_profiles(state: GuiState, entry: ProxyEntry):
    """Закрытая строка родителя говорит, сколько профилей без связи и сколько с чужим адресом, а адреса считает без повторов."""
    ips = ['198.51.100.7', '198.51.100.8', '198.51.100.8', None, None]
    profiles = [add_sticky_profile(state, entry, name=f'Shop {number}', ip=ip) for number, ip in enumerate(ips)]
    fail_check(state, profiles[3])
    children = state.families.list_children(entry.proxy_id)
    rows = RowGenerator(state)
    row = rows.generate_proxy_row(entry=entry, profiles=state.families.list_profiles(entry.proxy_id), children=children)
    assert row['location_text'] == '2 IPs'
    assert [reason['text'] for reason in row['reasons']] == ['1 failed', '1 with the same IP']
    cells = rows.generate_children_cells(entry=entry, children=children, profile_count=5)
    assert cells['children_text'] == '5 profiles: 2 working, 1 failed, 1 with the same IP, 1 not checked'
    assert cells['renew_count'] == 2


@pytest.mark.parametrize(
    ('name', 'short_name'),
    [
        ('NVIDIA GeForce RTX 4060 Laptop GPU', 'RTX 4060'),
        ('NVIDIA GeForce GTX 1660 SUPER', 'GTX 1660 SUPER'),
        ('AMD Radeon(TM) 890M Graphics', 'Radeon 890M'),
        ('AMD Radeon (TM) Graphics', 'Radeon'),
        ('Mesa Intel(R) Iris(R) Xe Graphics (ADL GT2)', 'Iris Xe'),
        ('Intel(R) Arc(TM) 140V GPU (16GB)', 'Arc 140V'),
        ('Intel(R) UHD Graphics 770', 'Intel UHD 770'),
        ('Intel(R) Graphics', 'Intel Graphics'),
        ('Apple M4 Pro', 'Apple M4 Pro'),
        ('Graphics', 'Graphics'),
    ],
)
def test_short_name_of_graphics(name: str, short_name: str):
    """В строку входит короткое имя видеокарты, а не «NVIDIA GeForce … Laptop GPU»."""
    assert Formatter.gpu(name) == short_name


@needs_posix
@pytest.mark.parametrize(
    ('fields', 'abs_build', 'cells', 'title_end'),
    [
        ({'fingerprint_platform': 'windows', 'device': 'windows-rtx-3060'}, '', ('Windows desktop', 'RTX 3060'), ' · NVIDIA GeForce RTX 3060 · ABS 159'),
        ({'device': 'host'}, '', ('This Mac', 'Apple M4 Pro'), ' · Apple M4 Pro · ABS 159'),
        (
            {'device': 'host', 'fingerprint_config': {'gpu_renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)'}},
            '', ('This Mac', 'Apple M2'), ' · Apple M2 · ABS 159',
        ),
        # Чужую систему Chrome не покажет.
        ({'browser': BrowserKind.CHROME, 'fingerprint_platform': 'windows'}, '', ('This Mac', 'Chrome 160'), ' · Chrome 160'),
        ({'device': 'host'}, '158.0.8127.108-4', ('This Mac', 'ABS 158'), ' · ABS 158'),
        ({'device': 'host'}, 'no abs', ('This Mac', 'ABS · not installed'), ' · ABS · not installed'),
    ],
)
def test_row_shows_graphics(
    state: GuiState,
    host_mac: Callable,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict,
    abs_build: str,
    cells: tuple[str, str],
    title_end: str,
):
    """Под устройством стоит его видеокарта. Браузер там, где железо этого компьютера или браузер просит внимания."""
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: (160, 0, 8201, 77))
    monkeypatch.setattr(state, 'is_download_needed', lambda _: abs_build == 'no abs')
    if abs_build == 'no abs':
        monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda *_: None)
    profile = state.manager.store.save_profile(Profile.model_validate({'name': 'Shop', 'browser': BrowserKind.ABS} | fields))
    if abs_build.startswith('158'):
        open_browser(state, profile, abs_build=abs_build)
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert (row['device_text'], row['device_note']) == cells
    assert row['device_title'].endswith(title_end)


@pytest.mark.parametrize(('running', 'installed', 'title'), [
    ('159.0.8154.113-1', '159.0.8154.113-2', 'Runs on ABS 159.0.8154.113-1, 159.0.8154.113-2 is installed.'),
    ('159.0.8154.113-9', '159.0.8154.113-10', 'Runs on ABS 159.0.8154.113-9, 159.0.8154.113-10 is installed.'),
    ('159.0.8154.113-2', '159.0.8154.113-2', ''),
    # Своя сборка из настроек не говорит номер после дефиса.
    ('159.0.8154.113-1', '159.0.8154.113', ''),
    ('159.0.8154.113-1', None, ''),
    (None, '159.0.8154.113-2', ''),
])
def test_old_abs_offers_restart(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    running: str | None,
    installed: str | None,
    title: str,
):
    """Перезапуск ради новой сборки предлагают только открытому профилю, чья сборка старше установленной."""
    monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda self, browser: installed)
    profile = state.manager.store.save_profile(Profile(name='Shop'))
    rows = RowGenerator(state)
    open_browser(state, profile, abs_build=running)
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    assert row.get('state_title', '') == title
    assert row.get('state_event') == ('restart' if title else None)
    assert (row['state_note'] == 'Restart to update') is bool(title)
    assert not rows.is_problem(profile)


@pytest.mark.parametrize(('news', 'has_new_login', 'offer', 'row_class', 'is_problem'), [
    ({'state': 'changed'}, False, None, 'warn', False),
    ({'state': 'changed', 'needs_restart': True}, False, 'is_restart_offered', 'warn', True),
    ({'state': 'silent'}, False, 'is_renew_offered', 'bad', True),
    # Новый IP уже взят, а браузер ещё на старом: дальше помогает только перезапуск.
    ({'state': 'silent'}, True, 'is_restart_offered', 'bad', True),
])
def test_exit_news_offers_way_out(
    state: GuiState,
    entry: ProxyEntry,
    news: dict,
    has_new_login: bool,
    offer: str | None,
    row_class: str,
    is_problem: bool,
):
    """У IP, который сменился или пропал, в строке одна кнопка: взять другой или перезапустить."""
    profile = add_sticky_profile(state, entry, name='Shop', ip='198.51.100.7')
    proxy, _ = state.manager.determine_proxy(profile)
    open_browser(state, profile, proxy=proxy)
    report = ExitReport(
        ip='198.51.100.9', country_code='DE', timezone='Europe/Berlin', checked_at=utc_now(), text='News about the IP.', **news,
    )
    plan = SimpleNamespace(proxy=proxy)
    state.manager.sticky.watcher_by_id[profile.profile_id] = SimpleNamespace(report=report, plan=plan)
    if has_new_login:
        profile = state.manager.store.update_profile(profile_id=profile.profile_id, changes={'sticky_key': 'b' * 32})
    rows = RowGenerator(state)
    row = rows.generate_profile_row(profile=profile, new_profile_id=None)
    offers = ('is_restart_offered', 'is_renew_offered')
    assert next((name for name in offers if row.get(name)), None) == offer
    assert (row['reason'], row['reason_class'], rows.is_problem(profile)) == ('News about the IP.', row_class, is_problem)


@pytest.mark.parametrize(('url', 'changes', 'sticky', 'is_offered'), [
    (PROXY_URL, {'sticky_template': TEMPLATE}, True, True),
    (PROXY_URL, {'sticky_template': TEMPLATE}, False, False),
    ('http://bob-session-mine1234:secret@203.0.113.7:8080', {}, True, True),
    ('http://bob-session-mine1234:secret@203.0.113.7:8080', {}, False, True),
    (PROXY_URL, {'rotate_url': 'http://modem.example/change?key=token'}, False, True),
    (PROXY_URL, {}, False, False),
])
def test_new_ip_beside_kept_ip(state: GuiState, url: str, changes: dict, sticky: bool, is_offered: bool):
    """Кнопка у адреса есть у каждого профиля, который держит IP, и там, где id сессии пришёл во вставленном логине."""
    store = state.manager.store
    entry = store.add_proxies(proxies=[store.parser.parse(url)], tags=[])[0]
    store.update_proxy(proxy_id=entry.proxy_id, changes=changes)
    profile = store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id, sticky_session=sticky))
    row = RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)
    assert row['can_renew_ip'] is is_offered


def test_row_says_that_new_ip_waits(state: GuiState, entry: ProxyEntry):
    """Новый IP уже взят, а браузер ещё на старом: строка называет новый и предлагает перезапуск."""
    profile = add_sticky_profile(state, entry, name='Shop', ip='198.51.100.7')
    proxy, geo = state.manager.determine_proxy(profile)
    open_browser(state, profile, proxy=proxy)
    report = ExitReport(state='same', ip=geo.ip, country_code='DE', timezone=geo.timezone, checked_at=utc_now(), text='')
    state.manager.sticky.watcher_by_id[profile.profile_id] = SimpleNamespace(report=report, plan=SimpleNamespace(proxy=proxy))
    rows = RowGenerator(state)
    assert not rows.generate_profile_row(profile=profile, new_profile_id=None)['reason']
    profile = state.manager.store.update_profile(profile_id=profile.profile_id, changes={'sticky_key': 'b' * 32})
    state.manager.sticky.save_check(
        profile_id=profile.profile_id,
        proxy=state.manager.determine_proxy(profile)[0],
        check=ProxyCheck(is_ok=True, geo=make_geo('198.51.100.8')),
    )
    row = rows.generate_profile_row(
        profile=state.manager.store.get_profile(profile.profile_id),
        new_profile_id=None,
    )
    assert (row['ip'], row['reason']) == ('198.51.100.7', 'New IP 198.51.100.8 after a restart.')
    assert row['is_restart_offered']


@pytest.mark.parametrize('sticky', [False, True])
def test_open_profile_with_dead_proxy(state: GuiState, entry: ProxyEntry, sticky: bool):
    """Почему страницы не открываются, сказано только у открытого профиля и только про прокси, через который он идёт."""
    store = state.manager.store
    profile = store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id, sticky_session=sticky))
    proxy, _ = state.manager.determine_proxy(profile)
    failed = ProxyCheck(is_ok=False, error='Connection refused')
    rows = RowGenerator(state)

    def get_reason() -> str:
        saved = store.get_profile(profile.profile_id)

        return rows.generate_profile_row(profile=saved, new_profile_id=None)['reason']

    save_check = partial(state.manager.sticky.save_check, profile_id=profile.profile_id, proxy=proxy)
    save_check(check=failed)
    assert (get_reason(), rows.is_problem(profile)) == ('', True)
    open_browser(state, profile, proxy=proxy)
    assert get_reason().startswith('The proxy did not answer')
    save_check(check=ProxyCheck(is_ok=True, geo=make_geo('198.51.100.7')))
    assert get_reason() == ''
    save_check(check=failed)
    other = store.add_proxies(proxies=[store.parser.parse('203.0.113.9:1080')], tags=[])[0]
    store.save_proxy_check(proxy_id=other.proxy_id, check=failed)
    store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': other.proxy_id})
    assert get_reason() == ''


@pytest.mark.parametrize('sticky', [False, True])
def test_dead_proxy_is_repaired_in_row(state: GuiState, entry: ProxyEntry, sticky: bool):
    """У закрытого профиля с мёртвым прокси есть «Choose a proxy…», после удачной проверки кнопки уходят."""
    store = state.manager.store
    profile = store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id, sticky_session=sticky))
    proxy, _ = state.manager.determine_proxy(profile)
    rows = RowGenerator(state)

    def get_cells() -> tuple[bool, bool]:
        row = rows.generate_profile_row(profile=store.get_profile(profile.profile_id), new_profile_id=None)

        return row.get('is_repair_offered', False), row.get('can_check_proxy', False)

    assert get_cells() == (False, False)
    save_check = store.save_proxy_check
    if sticky:
        save_check = partial(state.manager.sticky.save_check, profile_id=profile.profile_id, proxy=proxy)
    else:
        save_check = partial(save_check, proxy_id=entry.proxy_id)
    save_check(check=ProxyCheck(is_ok=False, error='Connection refused'))
    assert get_cells() == (True, True)
    save_check(check=ProxyCheck(is_ok=True, geo=make_geo('198.51.100.7')))
    assert get_cells() == (False, False)


def test_deleted_proxy_is_not_checked(state: GuiState, entry: ProxyEntry):
    """Удалённый прокси проверить нельзя, можно только выбрать другой."""
    store = state.manager.store
    profile = store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id))
    store.delete_proxies([entry.proxy_id])
    row = RowGenerator(state).generate_profile_row(profile=store.get_profile(profile.profile_id), new_profile_id=None)
    assert (row['is_repair_offered'], row.get('can_check_proxy', False)) == (True, False)
