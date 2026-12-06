import json
import os
import sys
from pathlib import Path

import pytest

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup, FingerprintConfigError
from antidetect.constants import (
    ABS_MISSING_HINT,
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_TABLE,
    NO_SANDBOX_ENV,
)
from antidetect.device import DeviceCatalog
from antidetect.display import VirtualDisplay
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    LaunchPlan,
    Profile,
    Proxy,
    Settings,
    WebRtcPolicy,
)

BERLIN = GeoInfo(ip='203.0.113.10', country_code='DE', timezone='Europe/Berlin', latitude=52.52, longitude=13.4)
EXTENSIONS_FEATURE_SWITCH = '--disable-features=DisableDisableExtensionsExceptCommandLineSwitch'


def make_plan(
    tmp_path: Path,
    profile: Profile,
    browser_proxy: str | None = 'socks5://127.0.0.1:1080',
    settings: Settings | None = None,
    extension_paths: list[str] | None = None,
    headless: bool = False,
) -> LaunchPlan:
    """План запуска профиля за прокси с выходом в Берлине."""
    return ChromeSetup(settings or Settings()).generate_plan(
        profile=profile,
        user_data_dir=tmp_path,
        proxy=None,
        browser_proxy=browser_proxy,
        geo=BERLIN,
        headless=headless,
        cdp=False,
        extension_paths=extension_paths or [],
    )


def test_plan_follows_exit_ip(tmp_path: Path):
    """Часовой пояс, языки и геопозиция берутся у выходного IP прокси."""
    plan = make_plan(tmp_path, Profile(name='Shop'))
    assert plan.timezone == 'Europe/Berlin'
    assert plan.languages == ['de-DE', 'de', 'en-US', 'en']
    assert plan.geolocation == (52.52, 13.4)


def test_profile_settings_override_exit_ip(tmp_path: Path):
    """Часовой пояс и язык из профиля важнее выходного IP, а геопозицию можно выключить."""
    plan = make_plan(tmp_path, Profile(name='Shop', timezone='Asia/Tokyo', language='ja-JP', geolocation=False))
    assert plan.timezone == 'Asia/Tokyo'
    assert plan.languages[0] == 'ja-JP'
    assert plan.geolocation is None


@pytest.mark.parametrize(
    ('policy', 'browser_proxy', 'ip_handling_policy'),
    [
        (WebRtcPolicy.PROXY_ONLY, 'socks5://127.0.0.1:1080', 'disable_non_proxied_udp'),
        (WebRtcPolicy.PROXY_ONLY, None, 'default'),
        (WebRtcPolicy.REAL, 'socks5://127.0.0.1:1080', 'default'),
        (WebRtcPolicy.DISABLED, None, 'disable_non_proxied_udp'),
    ],
)
def test_webrtc_preference_by_policy(
    tmp_path: Path,
    policy: WebRtcPolicy,
    browser_proxy: str | None,
    ip_handling_policy: str,
):
    """WebRTC закрывается за прокси только когда прокси есть или когда WebRTC выключен: Chrome 158 берёт политику только из Preferences."""
    plan = make_plan(tmp_path, Profile(name='Shop', webrtc=policy), browser_proxy=browser_proxy)
    ChromeSetup(Settings()).write_preferences(plan)
    preferences = json.loads((tmp_path / 'Default' / 'Preferences').read_text(encoding='utf-8'))
    assert preferences['webrtc']['ip_handling_policy'] == ip_handling_policy


@pytest.mark.parametrize(
    ('browser', 'has_feature_switch'),
    [
        (BrowserKind.CHROME, True),
        (BrowserKind.CHROMIUM, False),
        (BrowserKind.ABS, False),
    ],
)
def test_extension_switches_by_browser(tmp_path: Path, browser: BrowserKind, has_feature_switch: bool):
    """Папку расширений грузит --disable-extensions-except, Google Chrome — ещё и с выключенной фичей."""
    plan = make_plan(
        tmp_path,
        Profile(name='Shop', browser=browser),
        extension_paths=['/ext/a', '/ext/b'],
    )
    args = ChromeSetup(Settings()).generate_args(plan)
    assert '--disable-extensions-except=/ext/a,/ext/b' in args
    assert (EXTENSIONS_FEATURE_SWITCH in args) is has_feature_switch


@pytest.mark.parametrize(
    ('headless', 'has_test_type'),
    [
        (False, True),
        (True, False),
    ],
)
def test_test_type_only_with_window(tmp_path: Path, headless: bool, has_test_type: bool):
    """Окну нужен --test-type: без него Chrome показывает плашку о флаге AutomationControlled, у headless окна нет."""
    plan = make_plan(tmp_path, Profile(name='Shop'), headless=headless)
    assert ('--test-type' in ChromeSetup(Settings()).generate_args(plan)) is has_test_type


def test_lean_profile_shares_processes(tmp_path: Path):
    """Экономный профиль: общий процесс вкладок сайта, а без платёжного приложения Google — только на первом запуске."""
    lean = Profile(name='Shop', lean=True)
    first_args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, lean))
    assert '--process-per-site' in first_args
    assert '--disable-default-apps' in first_args
    (tmp_path / 'Local State').write_text('{}')
    later_args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, lean))
    assert '--process-per-site' in later_args
    assert '--disable-default-apps' not in later_args
    plain_args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop')))
    assert '--process-per-site' not in plain_args


def test_broken_preferences_replaced(tmp_path: Path):
    """Битый Preferences заменяется нашими настройками, как это делает и сам Chrome."""
    preferences_path = tmp_path / 'Default' / 'Preferences'
    preferences_path.parent.mkdir()
    preferences_path.write_text('{broken', encoding='utf-8')
    ChromeSetup(Settings()).write_preferences(make_plan(tmp_path, Profile(name='Shop')))
    preferences = json.loads(preferences_path.read_text(encoding='utf-8'))
    assert preferences['profile']['exit_type'] == 'Normal'


def test_store_extensions_not_disabled(tmp_path: Path):
    """Расширения из магазина в профиле работают: --disable-extensions от patchright убран."""
    plan = make_plan(tmp_path, Profile(name='Shop'))
    options = ChromeSetup(Settings()).generate_options(plan)
    assert '--disable-extensions' in options['ignore_default_args']


def test_timezone_through_env_except_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """На Linux и macOS пояс задаёт TZ, на Windows — эмуляция CDP."""
    setup = ChromeSetup(Settings())
    plan = make_plan(tmp_path, Profile(name='Shop'))
    monkeypatch.delenv('TZ', raising=False)
    monkeypatch.setattr(sys, 'platform', 'linux')
    # На Windows нет os.geteuid.
    monkeypatch.setattr(os, 'geteuid', lambda: 1000, raising=False)
    assert setup.generate_env(plan)['TZ'] == 'Europe/Berlin'
    assert 'timezone_id' not in setup.generate_options(plan)
    monkeypatch.setattr(sys, 'platform', 'win32')
    assert 'TZ' not in setup.generate_env(plan)
    assert setup.generate_options(plan)['timezone_id'] == 'Europe/Berlin'


def test_options_keep_sandbox_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """--no-sandbox не вырезается из аргументов, а песочницу выключает только переменная окружения."""
    setup = ChromeSetup(Settings())
    plan = make_plan(tmp_path, Profile(name='Shop'))
    options = setup.generate_options(plan)
    assert '--no-sandbox' not in options['ignore_default_args']
    assert options['channel'] == 'chrome'
    assert options['proxy'] == {'server': 'socks5://127.0.0.1:1080'}
    monkeypatch.setenv(NO_SANDBOX_ENV, '1')
    assert setup.generate_options(plan)['chromium_sandbox'] is False


@pytest.mark.parametrize(('headless', 'cdp', 'real_focus', 'expected'), [
    (True, False, None, True),
    (False, False, None, False),
    (True, True, None, False),
    (True, False, False, False),
    (False, True, True, True),
])
def test_real_focus_turns_focus_emulation_off(
    tmp_path: Path, headless: bool, cdp: bool, real_focus: bool | None, expected: bool,
):
    """Без окна и порта CDP фокус настоящий по умолчанию, иначе остаётся эмуляция; real_focus задаёт его явно."""
    plan = ChromeSetup(Settings()).generate_plan(
        profile=Profile(name='Shop'),
        user_data_dir=tmp_path,
        proxy=None,
        browser_proxy=None,
        geo=BERLIN,
        headless=headless,
        cdp=cdp,
        extension_paths=[],
        real_focus=real_focus,
    )
    assert ChromeSetup(Settings()).generate_options(plan)['focus_control'] is expected


@pytest.mark.parametrize(
    ('message', 'is_missing'),
    [
        ("BrowserType.launch_persistent_context: Executable doesn't exist at /cache/chromium-1248/chrome", True),
        ('BrowserType.launch_persistent_context: Target page, context or browser has been closed', False),
    ],
)
def test_missing_chromium_recognized(message: str, is_missing: bool):
    """Ошибку patchright без скачанного Chromium видно по тексту, другие ошибки запуска — нет."""
    assert ChromeSetup.is_browser_missing(Exception(message)) is is_missing


def test_chromium_starts_with_its_channel(tmp_path: Path):
    """Chromium идёт с channel='chromium': без него headless запускает chrome-headless-shell, старый headless."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.CHROMIUM))
    assert ChromeSetup(Settings()).generate_options(plan)['channel'] == 'chromium'


def test_preferences_keep_unknown_keys(tmp_path: Path):
    """Языки и политика WebRTC пишутся в Preferences, чужие ключи Chrome остаются."""
    preferences_path = tmp_path / 'Default' / 'Preferences'
    preferences_path.parent.mkdir()
    preferences_path.write_text(json.dumps({'bookmark_bar': {'show_on_all_tabs': True}}), encoding='utf-8')
    ChromeSetup(Settings()).write_preferences(make_plan(tmp_path, Profile(name='Shop')))
    preferences = json.loads(preferences_path.read_text(encoding='utf-8'))
    assert preferences['bookmark_bar'] == {'show_on_all_tabs': True}
    assert preferences['intl']['accept_languages'] == 'de-DE,de,en-US,en'
    assert preferences['webrtc']['ip_handling_policy'] == 'disable_non_proxied_udp'
    assert preferences['profile']['exit_type'] == 'Normal'


def test_window_size_seeded_once(tmp_path: Path):
    """Размер окна выбирается по зерну при первом запуске, потом Chrome помнит его сам."""
    setup = ChromeSetup(Settings())
    profile = Profile(name='Shop', seed=7)
    first = setup.determine_window(profile=profile, user_data_dir=tmp_path, headless=False, screen=None)
    assert first == setup.determine_window(profile=profile, user_data_dir=tmp_path, headless=False, screen=None)
    (tmp_path / 'Local State').write_text('{}', encoding='utf-8')
    assert setup.determine_window(profile=profile, user_data_dir=tmp_path, headless=False, screen=None) is None


def test_abs_starts_with_identity_file(tmp_path: Path):
    """abs запускается своим бинарником с файлом идентичности, пояс и геопозиция не идут через CDP."""
    abs_path = tmp_path / 'abs'
    abs_path.touch()
    settings = Settings(abs_path=str(abs_path))
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS), settings=settings, extension_paths=['/ext/a'])
    setup = ChromeSetup(settings)
    options = setup.generate_options(plan)
    assert setup.check_browser(BrowserKind.ABS) is None
    assert options['executable_path'] == str(abs_path)
    assert 'channel' not in options
    assert 'geolocation' not in options
    assert f'--fingerprint-config={tmp_path / "fingerprint.json"}' in options['args']
    assert '--allow-legacy-extension-manifests' in options['args']


@pytest.mark.parametrize(
    ('fingerprint_config', 'has_test_type'),
    [
        ({}, False),
        ({'seed': None}, True),
        ({'seed': 'Off'}, True),
        ({'seed': 0}, True),
    ],
)
def test_abs_seed_drops_test_type(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fingerprint_config: dict,
    has_test_type: bool,
):
    """abs с зерном сам держит navigator.webdriver ложным: без --test-type у него остаются голоса Google, без зерна — как Chrome."""
    monkeypatch.delenv(NO_SANDBOX_ENV, raising=False)
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config=fingerprint_config)
    options = ChromeSetup(Settings()).generate_options(make_plan(tmp_path, profile))
    assert ('--test-type' in options['args']) is has_test_type
    assert ('--disable-blink-features=AutomationControlled' in options['ignore_default_args']) is not has_test_type


def test_abs_without_sandbox_keeps_test_type(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Без песочницы patchright передаёт --no-sandbox, плашку о нём прячет только --test-type."""
    monkeypatch.setenv(NO_SANDBOX_ENV, '1')
    profile = Profile(name='Shop', browser=BrowserKind.ABS)
    assert '--test-type' in ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile))


def test_abs_missing_binary_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Неверный путь к abs в настройках и нескачанный abs — разные понятные подсказки, а не падение patchright."""
    missing_path = tmp_path / 'missing'
    setup = ChromeSetup(Settings(abs_path=str(missing_path)))
    assert setup.check_browser(BrowserKind.ABS) == f'No abs at {missing_path}: fix its path in Settings'
    monkeypatch.setattr('antidetect.abs_install.ABS_INSTALL_PATH', tmp_path / 'abs')
    monkeypatch.setattr('antidetect.browser.ABS_PATHS_BY_PLATFORM', {})
    assert ChromeSetup(Settings()).check_browser(BrowserKind.ABS) == ABS_MISSING_HINT


def test_abs_identity_follows_exit_ip(tmp_path: Path):
    """Идентичность abs: зерно профиля, пояс, языки, геопозиция и IP WebRTC от выхода прокси, свои ключи важнее."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=42)
    setup = ChromeSetup(Settings())
    setup.write_fingerprint(make_plan(tmp_path, profile))
    assert json.loads((tmp_path / 'fingerprint.json').read_text(encoding='utf-8')) == {
        'seed': 42,
        'timezone': 'Europe/Berlin',
        'locale': 'de-DE,de,en-US,en',
        'geolocation': '52.52,13.4',
        'webrtc_ip': '203.0.113.10',
    }
    own_profile = profile.model_copy(update={'fingerprint_config': {'webrtc_ip': None, 'hardware_concurrency': 8}})
    fingerprint = setup.generate_fingerprint(make_plan(tmp_path, own_profile))
    assert fingerprint['webrtc_ip'] is None
    assert fingerprint['hardware_concurrency'] == 8


@pytest.mark.parametrize(
    ('policy', 'browser_proxy', 'webrtc_ip'),
    [
        (WebRtcPolicy.PROXY_ONLY, 'socks5://127.0.0.1:1080', '203.0.113.10'),
        (WebRtcPolicy.PROXY_ONLY, None, None),
        (WebRtcPolicy.REAL, 'socks5://127.0.0.1:1080', None),
        (WebRtcPolicy.DISABLED, 'socks5://127.0.0.1:1080', None),
    ],
)
def test_webrtc_ip_only_through_proxy(tmp_path: Path, policy: WebRtcPolicy, browser_proxy: str | None, webrtc_ip: str | None):
    """IP выхода уходит в кандидата WebRTC, только когда WebRTC ходит через прокси."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS, webrtc=policy), browser_proxy=browser_proxy)
    assert plan.webrtc_ip == webrtc_ip


def test_abs_logs_in_to_socks5_by_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """abs с патчем прокси получает логин SOCKS5 и IP выхода в окружении, а не через ретранслятор."""
    setup = ChromeSetup(Settings())
    monkeypatch.setattr(setup, 'has_proxied_webrtc', lambda browser: browser is BrowserKind.ABS)
    proxy = Proxy(scheme='socks5', host='proxy.example', port=1080, username='a@b', password='p:s')
    plan = setup.generate_plan(
        profile=Profile(name='Shop', browser=BrowserKind.ABS),
        user_data_dir=tmp_path,
        proxy=proxy,
        browser_proxy=proxy.server,
        geo=BERLIN,
        headless=False,
        cdp=False,
        extension_paths=[],
        proxied_udp=True,
    )
    env = setup.generate_env(plan)
    assert env['ABS_SOCKS5_PROXY'] == 'socks5://a%40b:p%3As@proxy.example:1080'
    assert env['ABS_WEBRTC_IP'] == '203.0.113.10'
    assert not setup.is_webrtc_restricted(plan)
    assert setup.is_proxy_native(BrowserKind.ABS, proxy)
    assert not setup.is_proxy_native(BrowserKind.CHROME, proxy)
    assert not setup.is_proxy_native(BrowserKind.ABS, proxy._replace(scheme='http'))
    relayed = plan._replace(browser_proxy='socks5://127.0.0.1:5000', proxied_udp=False)
    assert 'ABS_SOCKS5_PROXY' not in setup.generate_env(relayed)
    assert setup.is_webrtc_restricted(relayed)


@pytest.mark.parametrize(
    ('version', 'expected'),
    [
        ('159.0.8154.59-2', False),
        ('159.0.8154.59-3', True),
        ('160.0.8200.1', True),
    ],
)
def test_proxied_webrtc_needs_new_abs(monkeypatch: pytest.MonkeyPatch, version: str, expected: bool):
    """SOCKS5 без ретранслятора и WebRTC через прокси только у сборки abs, где они есть."""
    build = AbsBuild(version=version, path=Path('/abs'), binary_path=Path('/abs/abs'))
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda self: build)
    assert ChromeSetup(Settings()).has_proxied_webrtc(BrowserKind.ABS) is expected
    assert not ChromeSetup(Settings(abs_path='/own/abs')).has_proxied_webrtc(BrowserKind.ABS)
    assert not ChromeSetup(Settings()).has_proxied_webrtc(BrowserKind.CHROME)


def test_writes_identity_file_only_for_abs(tmp_path: Path):
    """Файл идентичности пишется только для abs: Google Chrome и Chromium его не читают."""
    ChromeSetup(Settings()).write_fingerprint(make_plan(tmp_path, Profile(name='Shop')))
    assert not (tmp_path / 'fingerprint.json').exists()


@pytest.mark.parametrize('seed', [1, 2, 3, 4, 5, 6, 7, 8])
def test_abs_other_os_window_inside_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int):
    """Личность Windows на Маке получает экран из таблицы abs, а окно помещается в него над панелью задач."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=seed, fingerprint_platform=FingerprintPlatform.WINDOWS)
    plan = make_plan(tmp_path, profile)
    screens = {(preset.screen_width, preset.screen_height) for preset in DEVICE_PRESETS_BY_PLATFORM[FingerprintPlatform.WINDOWS]}
    assert plan.screen in screens
    assert plan.window[0] <= plan.screen[0]
    assert plan.window[1] <= plan.screen[1] - 48
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(plan)
    assert (fingerprint['platform'], fingerprint['screen_width'], fingerprint['screen_height']) == ('windows', *plan.screen)


@pytest.mark.parametrize(
    ('seed', 'cores', 'gpu', 'screen'),
    [
        (11, 16, 'UHD Graphics 620', (1920, 1080)),
        (4242, 4, 'Radeon', (1920, 1080)),
        (266540198, 8, 'UHD Graphics 620', (1536, 864)),
    ],
)
def test_device_mix_same_as_abs(seed: int, cores: int, gpu: str, screen: tuple[int, int]):
    """Mix совпадает с abs: эти ядра, видеокарту и экран abs сам выбрал для личности Windows с таким зерном."""
    mix = DeviceCatalog._mix
    windows_gpus = ['RTX 3060', 'GTX 1650', 'UHD Graphics 620', 'Radeon']
    windows_screens = [(1920, 1080), (1920, 1080), (2560, 1440), (1536, 864), (1366, 768)]
    assert [4, 6, 8, 8, 12, 16][mix(seed, 1) % 6] == cores
    assert windows_gpus[mix(seed, 4) % 4] == gpu
    assert windows_screens[mix(seed, 5) % 5] == screen


def test_abs_other_os_gets_device_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Личность Windows без выбранного устройства получает устройство по зерну, выбранное — по имени, а свои ключи профиля сильнее."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    setup = ChromeSetup(Settings())
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=4242, fingerprint_platform=FingerprintPlatform.WINDOWS)
    auto = DeviceCatalog().determine_auto_device(platform=FingerprintPlatform.WINDOWS, seed=4242, table=DEVICE_TABLE)
    fingerprint = setup.generate_fingerprint(make_plan(tmp_path, profile))
    assert (fingerprint['gpu_renderer'], fingerprint['hardware_concurrency']) == (auto.gpu_renderer, auto.hardware_concurrency)
    chosen = profile.model_copy(update={'device': 'windows-rtx-3060', 'fingerprint_config': {'device_memory': 32}})
    fingerprint = setup.generate_fingerprint(make_plan(tmp_path, chosen))
    assert 'RTX 3060' in fingerprint['gpu_renderer']
    assert (fingerprint['device_memory'], fingerprint['screen_width'], fingerprint['screen_height']) == (32, 1920, 1080)


def test_abs_host_os_gets_no_device_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """ОС компьютера — настоящее железо: ни видеокарты, ни ядер, ни экрана в личности нет."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.MACOS, device='imac-24-m1-8')
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile))
    assert not {'gpu_renderer', 'hardware_concurrency', 'screen_width'} & fingerprint.keys()


def test_abs_small_screen_takes_fitting_window(tmp_path: Path):
    """Свой экран 1366×768 оставляет из размеров окон только 1280×720, и так на каждом запуске."""
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        fingerprint_config={'screen_width': 1366, 'screen_height': 768},
    )
    (tmp_path / 'Local State').write_text('{}', encoding='utf-8')
    assert make_plan(tmp_path, profile).window == (1280, 720)


def test_abs_host_os_keeps_real_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """ОС компьютера — не подмена: экран остаётся настоящим, окно выбирает сам Chrome."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.MACOS)
    (tmp_path / 'Local State').write_text('{}', encoding='utf-8')
    plan = make_plan(tmp_path, profile)
    assert plan.screen is None
    assert plan.window is None


def test_fingerprint_config_keys_normalized():
    """Ключи конфига принимаются в любом виде ключа abs, неизвестный ключ — ошибка."""
    config = ChromeSetup.parse_fingerprint_config({'Fingerprint-Device-Memory': 8, 'webgl-extensions': ['-A']})
    assert config == {'device_memory': 8, 'webgl_extensions': ['-A']}
    with pytest.raises(FingerprintConfigError):
        ChromeSetup.parse_fingerprint_config({'user_agent': 'Mozilla/5.0'})


def test_default_disable_features_read_from_patchright():
    """Список --disable-features patchright читается из его бандла, MediaRouter в нём нет."""
    switch = ChromeSetup.determine_default_disable_features()
    assert switch.startswith('--disable-features=')
    assert 'MediaRouter' not in switch


def test_virtual_display_numbers_skip_taken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Номер дисплея с файлом блокировки X считается занятым."""
    taken = {'/tmp/.X100-lock'}
    monkeypatch.setattr('antidetect.display.Path.exists', lambda path: path.as_posix() in taken)
    assert not VirtualDisplay.is_free(100)
    assert VirtualDisplay.is_free(101)


def test_chrome_found_in_local_app_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Chrome, поставленный без прав администратора, лежит в LOCALAPPDATA и тоже находится."""
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'AppData'))
    # На Маке обратный слеш — обычный символ имени: путь Windows там — один файл в tmp_path.
    chrome_path = Path(f'{tmp_path / "AppData"}\\Google\\Chrome\\Application\\chrome.exe')
    chrome_path.parent.mkdir(parents=True, exist_ok=True)
    chrome_path.touch()
    assert ChromeSetup(Settings()).find_chrome_path() == str(chrome_path)


@pytest.mark.parametrize(
    ('platform', 'env', 'expected'),
    [
        ('darwin', {}, '{home}/Library/Caches/ms-playwright'),
        ('linux', {}, '{home}/.cache/ms-playwright'),
        ('linux', {'XDG_CACHE_HOME': '/xdg'}, '/xdg/ms-playwright'),
        ('win32', {'LOCALAPPDATA': '/local'}, '/local/ms-playwright'),
        ('linux', {'PLAYWRIGHT_BROWSERS_PATH': '/ms-playwright'}, '/ms-playwright'),
    ],
)
def test_browsers_path_like_driver(monkeypatch, platform: str, env: dict[str, str], expected: str):
    """Папка браузеров ищется там же, куда их кладёт драйвер patchright на каждой ОС."""
    for name in ('PLAYWRIGHT_BROWSERS_PATH', 'XDG_CACHE_HOME', 'LOCALAPPDATA'):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, 'platform', platform)
    assert ChromeSetup.determine_browsers_path() == Path(expected.format(home=Path.home()))


def test_chromium_ready_after_complete_download(monkeypatch, tmp_path: Path):
    """Chromium готов, только когда драйвер дописал INSTALLATION_COMPLETE: папка без него — оборванное скачивание."""
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', str(tmp_path))
    setup = ChromeSetup(Settings())
    chromium_path = tmp_path / f'chromium-{setup.determine_chromium_revision()}'
    chromium_path.mkdir()
    assert setup.check_browser(BrowserKind.CHROMIUM).startswith('Chromium is not downloaded')
    (chromium_path / 'INSTALLATION_COMPLETE').touch()
    assert setup.check_browser(BrowserKind.CHROMIUM) is None


def test_install_command_skips_headless_shell():
    """Скачивается только полный Chromium: chrome-headless-shell профилям не нужен."""
    command = ChromeSetup.generate_install_command()
    assert command[-3:] == ['install', '--no-shell', 'chromium']
    assert Path(command[0]).name in ('node', 'node.exe')


@pytest.mark.parametrize(('browser_proxy', 'removed'), [
    ('socks5://127.0.0.1:1080', '--host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"'),
    ('socks5://Proxy.Example.com:9000', '--host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE proxy.example.com"'),
    ('socks5://[::1]:1080', '--host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE [::1]"'),
    ('http://127.0.0.1:3128', None),
    (None, None),
])
def test_socks_proxy_raises_no_switch_bar(tmp_path: Path, browser_proxy: str | None, removed: str | None):
    """Ключ резолвера, который Playwright добавляет для SOCKS5, убран: Chrome не показывает плашку над страницей."""
    plan = make_plan(tmp_path, Profile(name='Shop'), browser_proxy=browser_proxy)
    ignored = ChromeSetup(Settings()).generate_options(plan)['ignore_default_args']
    rules = [arg for arg in ignored if arg.startswith('--host-resolver-rules')]
    assert rules == ([removed] if removed else [])
