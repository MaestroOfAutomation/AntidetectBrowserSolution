import json
import os
import sys
from pathlib import Path

import pytest

from antidetect.browser import ChromeSetup
from antidetect.constants import NO_SANDBOX_ENV
from antidetect.display import VirtualDisplay
from antidetect.structures import BrowserKind, GeoInfo, LaunchPlan, Profile, Settings, WebRtcPolicy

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
    first = setup.determine_window(profile=profile, user_data_dir=tmp_path, headless=False)
    assert first == setup.determine_window(profile=profile, user_data_dir=tmp_path, headless=False)
    (tmp_path / 'Local State').write_text('{}', encoding='utf-8')
    assert setup.determine_window(profile=profile, user_data_dir=tmp_path, headless=False) is None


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
