import asyncio
import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from antidetect.browser import ChromeSetup
from antidetect.constants import CHECK_PROXY
from antidetect.launcher import BrowserSession, Launcher
from antidetect.manager import ProfileManager
from antidetect.metal_cache import MetalCache
from antidetect.relay import SocksRelay
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    FindingCode,
    FindingFix,
    FingerprintPlatform,
    GeoInfo,
    LaunchPlan,
    PageReport,
    PageValues,
    Profile,
    ProfileCheck,
    ProfileStatus,
    ProxyCheck,
    ProxyEntry,
    StickyExit,
    WebRtcPolicy,
    utc_now,
)
from tests.conftest import add_browser_data

PROXY_URL = 'socks5://user:secret@203.0.113.7:1080'
BERLIN = GeoInfo(ip='198.51.100.7', country_code='DE', city='Berlin', timezone='Europe/Berlin', latitude=52.5, longitude=13.4)
WARSAW = BERLIN.model_copy(update={'ip': '198.51.100.8', 'country_code': 'PL', 'city': 'Warsaw', 'timezone': 'Europe/Warsaw'})
WINDOWS = FingerprintPlatform.WINDOWS


@pytest.fixture
def manager(tmp_path: Path, host_mac: Callable) -> ProfileManager:
    """Менеджер на Маке с новой abs и с одним прокси в Берлине."""
    profile_manager = ProfileManager(tmp_path)
    profile_manager.store.proxy_by_id = {'proxy': ProxyEntry(proxy_id='proxy', url=PROXY_URL)}

    return profile_manager


@pytest.fixture(autouse=True)
def seen_proxies(monkeypatch: pytest.MonkeyPatch, manager: ProfileManager) -> list[str]:
    """Прокси отвечает из Берлина и не носит UDP, список запоминает, кого спросили."""
    hosts: list[str] = []

    async def check_proxy(proxy) -> ProxyCheck:
        hosts.append(proxy.host)

        return ProxyCheck(is_ok=True, geo=BERLIN)

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    monkeypatch.setattr(SocksRelay, 'check_udp', AsyncMock())

    return hosts


def make_report(plan: LaunchPlan, page: dict, worker: dict, hosts: list[str]) -> PageReport:
    """Ответ страницы, которая видит ровно то, что обещает план, кроме заданных значений."""
    fingerprint = ChromeSetup(plan.settings).generate_fingerprint(plan)
    values = {
        'user_agent': 'Chrome/159.0.0.0',
        'platform_version': fingerprint.get('platform_version', '27.3.0'),
        'gpu_renderer': fingerprint.get('gpu_renderer', 'ANGLE (Apple, ANGLE Metal Renderer: Apple M4 Pro, Unspecified Version)'),
        'hardware_concurrency': fingerprint.get('hardware_concurrency', 14),
        'device_memory': fingerprint.get('device_memory', 32),
        'timezone': plan.timezone or 'Europe/Berlin',
        'languages': plan.languages or ['en-US', 'en'],
    }

    return PageReport(
        page=PageValues.model_validate(values | worker | page),
        worker=PageValues.model_validate(values | worker),
        screen_width=plan.screen[0] if plan.screen else 1728,
        screen_height=plan.screen[1] if plan.screen else 1117,
        webrtc_hosts=['4f0c1f6e-aaaa.local', *hosts],
    )


async def run_check(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict,
    page: dict | None = None,
    worker: dict | None = None,
    hosts: list[str] | None = None,
    is_reset: bool = False,
) -> tuple[ProfileCheck, LaunchPlan]:
    """Проверяет профиль Shop без браузера: страница отвечает тем, что задал тест."""
    plans: list[LaunchPlan] = []

    async def open_copy(profile: Profile, geo: GeoInfo | None, extension_paths: list[str]):
        plan = ChromeSetup(manager.store.settings).generate_plan(
            profile=profile,
            user_data_dir=manager.store.data_path / 'copy',
            proxy=CHECK_PROXY,
            browser_proxy=CHECK_PROXY.server,
            geo=geo,
            headless=True,
            cdp=False,
            extension_paths=extension_paths,
        )
        plans.append(plan)
        shown_hosts = [geo.ip] if hosts is None and geo else hosts or []

        return plan, make_report(plan, page=page or {}, worker=worker or {}, hosts=shown_hosts)

    monkeypatch.setattr(manager.checker, '_open_copy', open_copy)
    fields = {'name': 'Shop', 'browser': BrowserKind.ABS, 'fingerprint_platform': WINDOWS, 'proxy_id': 'proxy'}
    profile = manager.store.save_profile(Profile.model_validate(fields | changes))
    if profile.last_started_at and not is_reset:
        add_browser_data(store=manager.store, profile=profile)

    return await manager.check_profile(profile.profile_id), plans[0]


@pytest.mark.parametrize(('asn', 'is_ok', 'codes'), [
    (24940, True, [FindingCode.DATA_CENTER_IP]),
    # Мёртвый прокси всё равно менять, второй совет о нём лишний.
    (24940, False, [FindingCode.PROXY_FAILED]),
    (3320, True, []),
    (None, True, []),
])
async def test_data_center_exit_is_named(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    asn: int | None,
    is_ok: bool,
    codes: list[FindingCode],
):
    """Выход из сети хостинга это находка с владельцем сети, про остальные сети проверка молчит."""
    geo = BERLIN.model_copy(update={'asn': asn, 'network': 'Example GmbH'})
    manager.store.proxy_by_id['proxy'].check = ProxyCheck(is_ok=True, geo=geo)

    async def check_proxy(_) -> ProxyCheck:
        return ProxyCheck(is_ok=is_ok, geo=geo if is_ok else None, error='' if is_ok else 'timeout')

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    check, _ = await run_check(manager, monkeypatch, changes={})
    assert [finding.code for finding in check.findings] == codes
    if codes == [FindingCode.DATA_CENTER_IP]:
        assert check.findings[0].fix is FindingFix.PROXY
        assert check.findings[0].text.startswith('It belongs to Example GmbH (AS24940). ')


async def test_healthy_profile_has_no_findings(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Страница видит обещанное: находок нет, устройство и место в ответе."""
    check, plan = await run_check(manager, monkeypatch, changes={})
    assert check.findings == []
    assert (check.seen.screen_width, check.seen.screen_height) == plan.screen
    assert (check.seen.timezone, check.seen.webrtc_ips) == ('Europe/Berlin', ['198.51.100.7'])
    assert check.geo == BERLIN
    assert check.is_exit_checked


@pytest.mark.parametrize(
    ('changes', 'page', 'worker', 'hosts', 'code', 'fix', 'text'),
    [
        ({'timezone': 'Europe/Moscow'}, {}, {}, None, FindingCode.TIMEZONE_DIFFERS, FindingFix.TIMEZONE, 'Europe/Moscow'),
        ({'fingerprint_config': {'timezone': 'Asia/Tokyo'}}, {'timezone': 'Asia/Tokyo'}, {'timezone': 'Asia/Tokyo'}, None, FindingCode.TIMEZONE_DIFFERS, FindingFix.KEYS, 'Asia/Tokyo'),
        ({'webrtc': WebRtcPolicy.REAL}, {}, {}, [], FindingCode.WEBRTC_LEAK, FindingFix.WEBRTC, 'real IP'),
        ({'fingerprint_config': {'webrtc_ip': '198.51.100.99'}}, {}, {}, ['198.51.100.99'], FindingCode.WEBRTC_LEAK, FindingFix.KEYS, '198.51.100.99'),
        ({'fingerprint_config': {'device_memory': 'much'}}, {}, {'device_memory': 16}, None, FindingCode.KEY_REFUSED, FindingFix.KEYS, 'device_memory is much, a page sees 16'),
        ({}, {}, {'hardware_concurrency': 3}, None, FindingCode.KEY_REFUSED, None, 'hardware_concurrency'),
        ({}, {'user_agent': 'Other', 'hardware_concurrency': 3}, {}, None, FindingCode.PAGE_DIFFERS, None, 'User-Agent, cores'),
        ({'last_started_at': utc_now(), 'sticky_exit': StickyExit(login_id='old', geo=WARSAW)}, {}, {}, None, FindingCode.COUNTRY_CHANGED, FindingFix.PROXY, 'DE Berlin now, PL Warsaw before'),
    ],
)
async def test_problem_is_found(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict,
    page: dict,
    worker: dict,
    hosts: list[str] | None,
    code: FindingCode,
    fix: FindingFix | None,
    text: str,
):
    """Каждая поломка даёт одну находку, она называет значения и настройку, которая её чинит."""
    if 'device_memory' in changes.get('fingerprint_config', {}):
        monkeypatch.setattr(ChromeSetup, 'check_identity', lambda _: None)
    check, _ = await run_check(manager, monkeypatch, changes, page=page, worker=worker, hosts=hosts)
    assert [(finding.code, finding.fix) for finding in check.findings] == [(code, fix)]
    assert text in check.findings[0].text
    assert check.findings[0].advice


@pytest.mark.parametrize(('host', 'codes'), [
    ('[2001:db8::7]', []),
    ('[2001:db8::99]', [FindingCode.WEBRTC_LEAK]),
])
async def test_ipv6_exit_is_compared(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    codes: list[FindingCode],
):
    """Chrome даёт странице IPv6 в квадратных скобках: свой выход не утечка, чужой адрес утечка."""
    geo = BERLIN.model_copy(update={'ip': '2001:db8::7'})

    async def check_proxy(_) -> ProxyCheck:
        return ProxyCheck(is_ok=True, geo=geo)

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    check, _ = await run_check(manager, monkeypatch, changes={}, hosts=[host])
    assert [finding.code for finding in check.findings] == codes
    assert check.seen.webrtc_ips == [host.strip('[]')]


@pytest.mark.parametrize(('has_udp', 'udp_ip', 'webrtc_ips'), [
    (True, '198.51.100.7', ['198.51.100.7']),
    (True, None, ['198.51.100.7']),
    # С чужим IP у UDP профиль живёт как в сети без UDP.
    (True, '203.0.113.9', []),
    (False, None, []),
])
async def test_webrtc_through_proxy_with_udp(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    has_udp: bool,
    udp_ip: str | None,
    webrtc_ips: list[str],
):
    """У копии нет пути к прокси, и ответ сервера STUN она не увидит: есть ли в прокси UDP, проверка спрашивает у него самого."""

    async def check_udp(relay: SocksRelay):
        relay.has_udp = has_udp
        relay.udp_exit_ip = udp_ip

    monkeypatch.setattr(SocksRelay, 'check_udp', check_udp)
    check, _ = await run_check(manager, monkeypatch, changes={}, hosts=[])
    assert (check.findings, check.seen.webrtc_ips) == ([], webrtc_ips)


async def test_missing_proxy_is_named(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Без прокси сайты видят адрес человека: зелёного ответа нет, ссылка ведёт к выбору прокси."""
    check, _ = await run_check(manager, monkeypatch, changes={'proxy_id': None}, hosts=[])
    assert [(finding.code, finding.fix) for finding in check.findings] == [(FindingCode.NO_PROXY, FindingFix.PROXY)]
    assert (check.geo, check.seen.webrtc_ips) == (None, None)


@pytest.mark.parametrize('timezone', ['Europe/Paris', 'Europe/Berlin'])
async def test_same_clock_is_not_a_problem(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, timezone: str):
    """Другой город с тем же временем зимой и летом сайту ни о чём не говорит."""
    check, _ = await run_check(manager, monkeypatch, changes={'timezone': timezone})
    assert check.findings == []


async def test_extension_names_its_folder(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Страница и worker расходятся при распакованном расширении: его имя в тексте, лечение — выключить."""
    folder = manager.store.extensions_path / 'agent-switcher'
    folder.mkdir(parents=True)
    (folder / 'manifest.json').write_text('{"name": "Agent switcher"}', encoding='utf-8')
    check, plan = await run_check(manager, monkeypatch, changes={}, page={'hardware_concurrency': 3})
    assert [Path(path).name for path in plan.extension_paths] == ['agent-switcher']
    assert check.findings[0].fix is FindingFix.EXTENSIONS
    assert 'agent-switcher' in check.findings[0].text


async def test_odd_folder_name_goes_into_json(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Имя папки на Linux не в UTF-8: находка остаётся текстом, иначе API на проверку отвечает 500."""
    monkeypatch.setattr(manager.store, 'list_extension_paths', lambda _: ['/ext/caf\udce9-wallet'])
    check, _ = await run_check(manager, monkeypatch, changes={}, page={'hardware_concurrency': 3})
    assert ' caf?-wallet.' in check.findings[0].text
    assert check.model_dump_json()


async def test_proxy_extension_stays_out_of_copy(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Расширение, которое снимет прокси с Chrome, копия не загружает, а человек о нём узнаёт."""
    folder = manager.store.extensions_path / 'vpn'
    folder.mkdir(parents=True)
    manifest = {'name': 'Free VPN', 'version': '1.0', 'manifest_version': 3, 'permissions': ['proxy']}
    (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    check, plan = await run_check(manager, monkeypatch, changes={'browser': BrowserKind.CHROME})
    assert plan.extension_paths == []
    assert [finding.code for finding in check.findings] == [FindingCode.EXTENSION_PROXY]
    assert 'Free VPN' in check.findings[0].text
    assert check.findings[0].advice.startswith('Uncheck it in More settings of the profile')


@pytest.mark.parametrize(
    ('changes', 'permissions', 'codes'),
    [
        ({'browser': BrowserKind.CHROME}, ['privacy'], [FindingCode.EXTENSION_WEBRTC]),
        ({'browser': BrowserKind.ABS}, ['privacy'], []),
        ({'browser': BrowserKind.CHROME}, ['privacy', 'proxy'], [FindingCode.EXTENSION_PROXY]),
        ({'browser': BrowserKind.CHROME, 'webrtc': WebRtcPolicy.REAL}, ['privacy'], [FindingCode.WEBRTC_LEAK]),
        ({'browser': BrowserKind.CHROME, 'proxy_id': None}, ['privacy'], [FindingCode.NO_PROXY]),
    ],
)
async def test_webrtc_extension_is_named(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict,
    permissions: list[str],
    codes: list[FindingCode],
):
    """Расширение с правом privacy может пустить WebRTC мимо прокси. abs его не слушает, а без прокси говорить не о чем."""
    folder = manager.store.extensions_path / 'badger'
    folder.mkdir(parents=True)
    manifest = {'name': 'Badger', 'version': '1.0', 'manifest_version': 3, 'permissions': permissions}
    (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
    check, _ = await run_check(manager, monkeypatch, changes=changes, hosts=[] if 'proxy_id' in changes else None)
    assert [finding.code for finding in check.findings] == codes
    if codes == [FindingCode.EXTENSION_WEBRTC]:
        assert 'Badger' in check.findings[0].text


@pytest.mark.parametrize(
    ('error', 'last_geo', 'timezone'),
    [('refused', BERLIN, 'Europe/Berlin'), ('refused', None, None)],
)
async def test_dead_proxy_is_a_finding(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    error: str,
    last_geo: GeoInfo | None,
    timezone: str | None,
):
    """Прокси молчит: проверка идёт с последним известным местом, без него часы не показаны."""

    async def check_proxy(_) -> ProxyCheck:
        return ProxyCheck(is_ok=False, error=error)

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    if last_geo:
        manager.store.save_proxy_check(proxy_id='proxy', check=ProxyCheck(is_ok=True, geo=last_geo))
    check, _ = await run_check(manager, monkeypatch, changes={})
    assert [(finding.code, finding.fix) for finding in check.findings] == [(FindingCode.PROXY_FAILED, FindingFix.PROXY)]
    assert check.findings[0].text == 'Refused.'
    assert (check.geo, check.seen.timezone, check.is_exit_checked) == (last_geo, timezone, False)


async def test_silent_proxy_does_not_hold_check(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Прокси принял соединение и молчит: проверка ждёт его недолго."""

    async def check_proxy(_):
        await asyncio.sleep(60)

    monkeypatch.setattr(manager.locator, 'check_proxy', check_proxy)
    manager.checker.exit_timeout_s = 0.01
    check, _ = await run_check(manager, monkeypatch, changes={})
    assert check.findings[0].code is FindingCode.PROXY_FAILED


@pytest.mark.parametrize('running_name', ['Shop', 'Neighbour'])
async def test_used_proxy_is_left_alone(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    seen_proxies: list[str],
    running_name: str,
):
    """Открытый браузер на том же прокси: запроса через него нет, место берётся последнее известное."""
    manager.store.save_proxy_check(proxy_id='proxy', check=ProxyCheck(is_ok=True, geo=BERLIN))
    running = Profile(name=running_name, browser=BrowserKind.ABS, fingerprint_platform=WINDOWS, proxy_id='proxy')
    manager.store.save_profile(running)
    manager.determine_state(running.profile_id).status = ProfileStatus.RUNNING
    changes = {'profile_id': running.profile_id, 'seed': running.seed} if running_name == 'Shop' else {}
    check, _ = await run_check(manager, monkeypatch, changes=changes)
    assert seen_proxies == []
    assert (check.geo, check.is_exit_checked, check.findings) == (BERLIN, False, [])


async def test_country_of_deleted_data_is_no_problem(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Данные браузера удалили: сайты уже не знают, из какой страны профиль выходил раньше."""
    changes = {'last_started_at': utc_now(), 'sticky_exit': StickyExit(login_id='old', geo=WARSAW)}
    check, _ = await run_check(manager, monkeypatch, changes=changes, is_reset=True)
    assert check.findings == []


async def test_check_changes_nothing(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Проверка не меняет профиль и прокси: прошлая страна остаётся для сравнения."""
    changes = {'last_started_at': utc_now(), 'sticky_exit': StickyExit(login_id='old', geo=WARSAW)}
    await run_check(manager, monkeypatch, changes=changes)
    profile = manager.store.find_profile('Shop')
    assert profile.sticky_exit.geo == WARSAW
    assert manager.store.get_proxy('proxy').check is None
    check = await manager.check_profile(profile.profile_id)
    assert [finding.code for finding in check.findings] == [FindingCode.COUNTRY_CHANGED]


@pytest.mark.parametrize('failure', [OSError('disk'), asyncio.CancelledError(), None])
async def test_copy_is_deleted(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: BaseException | None):
    """Папка копии и её шейдеры удаляются после удачи, ошибки и отмены, сеть и порт отладки копии закрыты."""
    launches: list[dict] = []
    shader_paths: list[Path] = []
    closed: list[bool] = []
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(MetalCache, 'delete', lambda cache: shader_paths.append(cache.name_path.parent))

    async def launch(_, **options) -> BrowserSession:
        launches.append(options)
        (options['user_data_dir'] / 'Default').mkdir()
        if failure:
            raise failure

        return BrowserSession.__new__(BrowserSession)

    async def close(_, session: BrowserSession):
        closed.append(True)

    async def read_page(session: BrowserSession, has_proxy: bool):
        raise OSError('page')

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'close', close)
    monkeypatch.setattr(manager.checker, '_read_page', read_page)
    profile = manager.store.save_profile(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        proxy_id='proxy',
        cdp=True,
    ))
    with pytest.raises((OSError, asyncio.CancelledError)):
        await manager.check_profile(profile.profile_id)
    options = launches[0]
    assert not options['user_data_dir'].exists()
    assert shader_paths == [options['user_data_dir'].resolve()]
    assert options['proxy'] == CHECK_PROXY
    assert (options['headless'], options['cdp'], options['profile'].cdp) == (True, False, False)
    assert bool(closed) is (failure is None)


async def test_cancel_waits_for_browser_of_copy(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Проверку отменяют, пока закрывается браузер копии: он закрыт до конца, папки нет, отмена не потерялась."""
    closing = asyncio.Event()
    closed: list[bool] = []
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))

    async def launch(_, **options) -> BrowserSession:
        return BrowserSession.__new__(BrowserSession)

    async def close(_, session: BrowserSession):
        closing.set()
        await asyncio.sleep(0.1)
        closed.append(True)

    async def read_page(session: BrowserSession, has_proxy: bool):
        raise OSError('page')

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'close', close)
    monkeypatch.setattr(manager.checker, '_read_page', read_page)
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS))
    running_check = asyncio.create_task(manager.check_profile(profile.profile_id))
    await closing.wait()
    running_check.cancel()
    await asyncio.wait([running_check])
    assert running_check.cancelled()
    assert closed == [True]
    assert not list(tmp_path.glob('antidetect-check-*'))


@pytest.mark.parametrize(
    ('neighbour', 'is_exit_shared', 'found'),
    [
        ({'browser': BrowserKind.CHROME}, True, (FindingCode.REAL_DEVICE, FindingFix.FINGERPRINT)),
        ({'browser': BrowserKind.CHROME}, False, (FindingCode.REAL_DEVICE, FindingFix.FINGERPRINT)),
        ({'browser': BrowserKind.ABS, 'device': 'macbook-air-136-m4-16'}, True, None),
    ],
)
async def test_real_device_is_found(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    neighbour: dict,
    is_exit_shared: bool,
    found: tuple | None,
):
    """Профиль 2.x показывает настоящий Мак, как и сосед на Chrome: сайт сводит их и на разных IP."""
    manager.store.save_proxy_check(proxy_id='proxy', check=ProxyCheck(is_ok=True, geo=BERLIN))
    manager.store.save_profile(Profile.model_validate(
        {'name': 'Mail', 'proxy_id': 'proxy' if is_exit_shared else None} | neighbour,
    ))
    check, _ = await run_check(manager, monkeypatch, changes={'fingerprint_platform': None, 'device_table': 1})
    findings = [(finding.code, finding.fix) for finding in check.findings]
    assert findings == ([found] if found else [])


@pytest.mark.parametrize('is_used', [True, False])
@pytest.mark.parametrize(
    ('changes', 'text'),
    [
        ({'fingerprint_platform': None, 'device_table': 1}, 'leave it'),
        ({'device': 'windows-rtx-3060'}, 'matters less'),
    ],
)
async def test_used_profile_hears_about_login(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    is_used: bool,
    changes: dict,
    text: str,
):
    """Профиль уже запускали: находка предупреждает, что новое устройство вызовет проверку входа."""
    manager.store.save_proxy_check(proxy_id='proxy', check=ProxyCheck(is_ok=True, geo=BERLIN))
    neighbour = {'name': 'Mail', 'browser': BrowserKind.ABS, 'fingerprint_platform': WINDOWS, 'proxy_id': 'proxy'}
    manager.store.save_profile(Profile.model_validate(neighbour | changes))
    monkeypatch.setattr(Store, 'has_browser_data', lambda self, profile: is_used)
    check, _ = await run_check(manager, monkeypatch, changes=changes)
    assert (text in check.findings[0].text, 'login check' in check.findings[0].text) == (is_used, is_used)


@pytest.mark.parametrize(
    ('neighbour_proxy_id', 'fixes'),
    [('proxy', [FindingFix.PROXY]), (None, [])],
)
async def test_last_mac_needs_own_proxy(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    neighbour_proxy_id: str | None,
    fixes: list[FindingFix],
):
    """На M1 другого Мака больше нет: на одном IP совет — свой прокси, на разных находки нет вовсе."""
    host_mac(chip='Apple M1', model='MacBook Air 13', cores=8, memory_mb=16 * 1024)
    manager.store.save_proxy_check(proxy_id='proxy', check=ProxyCheck(is_ok=True, geo=BERLIN))
    manager.store.save_profile(Profile(name='Mail', browser=BrowserKind.ABS, proxy_id=neighbour_proxy_id))
    check, _ = await run_check(manager, monkeypatch, changes={'fingerprint_platform': None})
    assert [finding.fix for finding in check.findings] == fixes
    assert all('own proxy' in finding.text for finding in check.findings)
