import contextlib
import errno
import hashlib
import json
import os
import platform
import plistlib
import re
import socket
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import patchright
import pytest

from antidetect.abs_install import AbsInstallation
from antidetect.browser import (
    ChromeProcess,
    ChromeSetup,
    FingerprintConfigError,
    OpenInContainerError,
    OpenInProgramError,
    OpenOnComputerError,
)
from antidetect.constants import (
    ABS_MISSING_HINT,
    ABS_NO_BUILD_HINT,
    CHROME_PATHS_BY_PLATFORM,
    DEVICE_BASES_BY_PLATFORM,
    DEVICE_TABLE,
    DISPLAY_NUMBERS,
    DRIVER_FEATURE,
    LANGUAGE_BY_COUNTRY,
    MEDIA_NAMES_BY_FORM,
    NEW_LANGUAGE_BY_COUNTRY,
    NO_SANDBOX_ENV,
    PROFILE_COLORS,
    START_LANGUAGES,
)
from antidetect.cookies import CC_ENCRYPT, CookieConverter
from antidetect.device import DeviceCatalog, HostDevice
from antidetect.display import ClientHintsReader, DisplayPicker, VirtualDisplay, VirtualDisplayError
from antidetect.driver import DriverPatcher
from antidetect.geo import GeoLocator
from antidetect.profile_color import ProfileColors
from antidetect.store import Store
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    ClientHints,
    FingerprintPlatform,
    GeoInfo,
    HeadlessDisplay,
    LaunchPlan,
    Profile,
    Proxy,
    Settings,
    WebRtcPolicy,
)
from antidetect.windows import WindowsIdentity
from tests.conftest import WindowsVersion, run_program

BERLIN = GeoInfo(ip='203.0.113.10', country_code='DE', timezone='Europe/Berlin', latitude=52.52, longitude=13.4)
EXTENSIONS_FEATURE = 'DisableDisableExtensionsExceptCommandLineSwitch'
UPTIME_FEATURE = 'BreakoutBoxPreferCaptureTimestampInVideoFrames'
# conftest прячет версию Chrome этого компьютера от остальных тестов.
FIND_CHROME_VERSION = ChromeSetup._find_chrome_version
CHROME_INFO = plistlib.dumps({'CFBundleShortVersionString': '159.0.8154.110'}).decode()


def make_plan(
    tmp_path: Path,
    profile: Profile,
    browser_proxy: str | None = 'socks5://127.0.0.1:1080',
    settings: Settings | None = None,
    extension_paths: list[str] | None = None,
    headless: bool = False,
    geo: GeoInfo | None = BERLIN,
) -> LaunchPlan:
    """План запуска профиля за прокси с выходом в Берлине."""
    return ChromeSetup(settings or Settings()).generate_plan(
        profile=profile,
        user_data_dir=tmp_path,
        proxy=None,
        browser_proxy=browser_proxy,
        geo=geo,
        headless=headless,
        cdp=False,
        extension_paths=extension_paths or [],
    )


def write_browser_files(tmp_path: Path, *file_names: str):
    """Файлы, которые браузер оставляет в папке профиля."""
    for file_name in file_names:
        path = tmp_path / file_name
        path.parent.mkdir(exist_ok=True)
        path.write_text('{}', encoding='utf-8')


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
    ('country', 'display_language', 'languages'),
    [
        ('JP', 'ja-JP', 'ja,en-US,en'),
        ('CZ', 'cs-CZ', 'cs-CZ,cs'),
        ('SE', 'sv-SE', 'sv-SE,sv,en-US,en'),
        ('AT', 'de-AT', 'de-DE,de,en-US,en'),
        ('ES', 'es-ES', 'es-ES,es'),
        ('MX', 'es-MX', 'es-419,es'),
        ('AU', 'en-AU', 'en-GB,en-US,en'),
        ('PH', 'en-PH', 'en-US,en'),
        ('US', 'en-US', 'en-US,en'),
        ('HK', 'zh-HK', 'zh-TW,zh,en-US,en'),
        ('EC', 'es-EC', 'es-419,es'),
        ('MA', 'ar-MA', 'ar,en-US,en'),
        ('KE', 'en-KE', 'en-GB,en-US,en'),
        # Клавиатура Анголы португальская, а не бразильская.
        ('AO', 'pt-PT', 'pt-PT,pt,en-US,en'),
        # Армянского и грузинского в Chrome нет. На грузинском компьютере он ставится английским.
        ('AM', 'ru-AM', 'ru-RU,ru,en-US,en'),
        ('GE', 'ka-GE', 'en-US,en'),
        ('AL', 'en-US', 'en-US,en'),
        ('', 'en-US', 'en-US,en'),
    ],
)
def test_languages_of_new_chrome(
    tmp_path: Path,
    host_mac: Callable,
    country: str,
    display_language: str,
    languages: str,
):
    """Сайт видит список, с которым Chrome 159 сам ставится в этой стране, а голоса и клавиатура остаются у её компьютера."""
    geo = BERLIN.model_copy(update={'country_code': country})
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS), geo=geo)
    assert ','.join(plan.languages) == languages
    assert ChromeSetup(Settings()).generate_fingerprint(plan)['locale'] == display_language


@pytest.mark.parametrize(
    ('country', 'fields', 'languages'),
    [
        ('CZ', {'device_table': 4}, 'cs-CZ,cs,en-US,en'),
        ('MY', {'device_table': 4}, 'ms-MY,ms,en-US,en'),
        ('EC', {'device_table': 4}, 'en-US,en'),
        ('CZ', {'language': 'ja-JP'}, 'ja-JP,ja,en-US,en'),
    ],
)
def test_kept_languages(tmp_path: Path, host_mac: Callable, country: str, fields: dict, languages: str):
    """У профиля со входами и у языка, который задал человек, список прежний."""
    geo = BERLIN.model_copy(update={'country_code': country})
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS, **fields), geo=geo)
    assert ','.join(plan.languages) == languages


@pytest.mark.parametrize(
    ('platform', 'table', 'display_language', 'languages'),
    [
        (FingerprintPlatform.MACOS, DEVICE_TABLE, 'en-US', 'en-US,en'),
        (FingerprintPlatform.MACOS, 5, 'en-CA', 'en-GB,en-US,en'),
        (FingerprintPlatform.WINDOWS, DEVICE_TABLE, 'en-CA', 'en-GB,en-US,en'),
    ],
)
def test_english_of_canada(tmp_path: Path, host_mac: Callable, platform: FingerprintPlatform, table: int, display_language: str, languages: str):
    """На Маке с канадским английским Chrome 160 американский, на Windows британский. Профили со входами не меняются."""
    host_mac(abs_version='160.0.8195.45-1')
    geo = BERLIN.model_copy(update={'country_code': 'CA'})
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform, device_table=table)
    plan = make_plan(tmp_path, profile, geo=geo)
    assert ','.join(plan.languages) == languages
    assert ChromeSetup(Settings()).generate_fingerprint(plan)['locale'] == display_language


def test_each_country_has_chrome_list():
    """У языка каждой страны есть список Chrome, кроме грузинского."""
    languages = {*(LANGUAGE_BY_COUNTRY | NEW_LANGUAGE_BY_COUNTRY).values()}
    assert {language for language in languages if not {language, language[:2]} & START_LANGUAGES.keys()} == {'ka-GE'}


@pytest.mark.parametrize(
    ('system', 'browser', 'languages'),
    [
        ('darwin', BrowserKind.CHROME, 'cs-CZ,cs,en-US,en'),
        ('darwin', BrowserKind.ABS, 'cs-CZ,cs'),
        ('linux', BrowserKind.CHROME, 'cs-CZ,cs'),
        ('win32', BrowserKind.CHROMIUM, 'cs-CZ,cs'),
    ],
)
def test_english_of_chrome_on_mac(monkeypatch: pytest.MonkeyPatch, system: str, browser: BrowserKind, languages: str):
    """Chrome на Маке говорит на языке системы: Intl отвечает en-US, и в списке он тоже есть."""
    monkeypatch.setattr(sys, 'platform', system)
    profile = Profile(name='Shop', browser=browser)
    assert ','.join(GeoLocator.determine_languages(profile=profile, country_code='CZ')) == languages


def test_old_abs_keeps_languages(tmp_path: Path, host_mac: Callable):
    """Старый abs опускает таблицу нового профиля: второй запуск не меняет языки первого."""
    host_mac(abs_version='159.0.8154.59-7')
    profile = Profile(name='Shop', browser=BrowserKind.ABS)
    geo = BERLIN.model_copy(update={'country_code': 'CZ'})
    first = make_plan(tmp_path, profile, geo=geo)
    table = ChromeSetup(Settings()).determine_device_table(profile)
    second = make_plan(tmp_path, profile.model_copy(update={'device_table': table}), geo=geo)
    assert first.languages == second.languages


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
    ('own', 'color', 'saved_color', 'has_store_theme', 'written'),
    [
        ('new', 'teal', None, False, -14841206),
        ('changed', 'teal', 'orange', False, -14841206),
        ('without color', 'none', 'orange', False, None),
        ('theme of a person', 'teal', '#123456', False, 'saved'),
        ('theme of the store', 'teal', None, True, None),
    ],
)
def test_frame_has_name_and_color(
    tmp_path: Path,
    own: str,
    color: str,
    saved_color: str | None,
    has_store_theme: bool,
    written: int | str | None,
):
    """Имя и цвет профиля в рамке окна: страницам они не видны. Тема, которую человек выбрал в самом браузере, остаётся его."""
    saved: int | None = None
    if saved_color:
        saved = ProfileColors.parse_chrome_color(PROFILE_COLORS.get(saved_color, saved_color))
    preferences_path = tmp_path / 'Default' / 'Preferences'
    preferences_path.parent.mkdir(parents=True)
    preferences_path.write_text(json.dumps({
        'browser': {'theme': {'user_color2': saved} if saved else {}},
        'extensions': {'theme': {'id': 'aghfnjkcakhmadgdomlmlhhaocbkloab'} if has_store_theme else {}},
        'profile': {'name': 'Person 1', 'using_default_name': True},
    }), encoding='utf-8')
    profile = Profile(name='Shop', color=color)
    ChromeSetup(Settings()).write_preferences(make_plan(tmp_path, profile))
    preferences = json.loads(preferences_path.read_text(encoding='utf-8'))
    assert preferences['browser']['theme'].get('user_color2') == (saved if written == 'saved' else written)
    assert (preferences['profile']['name'], preferences['profile']['using_default_name']) == ('Shop', False)


def list_extension_args(plan: LaunchPlan) -> list[str]:
    """Ключи запуска, которые грузят папки расширений."""
    names = ('--load-extension', '--disable-extensions-except', '--noerrdialogs')

    return [arg for arg in ChromeSetup(Settings()).generate_args(plan) if arg.startswith(names)]


@pytest.mark.parametrize(
    ('browser', 'switch', 'has_feature_switch'),
    [
        (BrowserKind.CHROME, '--disable-extensions-except', True),
        (BrowserKind.CHROMIUM, '--load-extension', False),
        (BrowserKind.ABS, '--load-extension', False),
    ],
)
def test_extension_switches_by_browser(tmp_path: Path, browser: BrowserKind, switch: str, has_feature_switch: bool):
    """Google Chrome берёт папки расширений ключом, который выключает остальные расширения, и только без своей фичи. Окно об ошибке расширения остановило бы запуск."""
    plan = make_plan(
        tmp_path,
        Profile(name='Shop', browser=browser),
        extension_paths=['/ext/a', '/ext/b'],
    )
    assert list_extension_args(plan) == [f'{switch}=/ext/a,/ext/b', '--noerrdialogs']
    switches = [arg for arg in ChromeSetup(Settings()).generate_args(plan) if arg.startswith('--disable-features=')]
    assert len(switches) == 1
    assert (EXTENSIONS_FEATURE in switches[0]) is has_feature_switch


@pytest.mark.parametrize(
    ('browser', 'folder', 'switch_folder'),
    [
        (BrowserKind.CHROME, '/ext/a,b', None),
        (BrowserKind.CHROMIUM, '/ext/a,b', '/ext/c'),
        (BrowserKind.ABS, '/ext/a,b', '/ext/c'),
    ],
)
def test_comma_keeps_extension_out_of_switch(tmp_path: Path, browser: BrowserKind, folder: str, switch_folder: str | None):
    """Папку с запятой в пути Chrome читает как две. Её загрузит DevTools, а у Google Chrome — и остальные: его ключ выключил бы их."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), extension_paths=[folder, '/ext/c'])
    expected = [f'--load-extension={switch_folder}', '--noerrdialogs'] if switch_folder else []
    assert list_extension_args(plan) == expected


@pytest.mark.parametrize(
    ('file_name', 'record', 'has_switch'),
    [
        ('Preferences', {'location': 1, 'creation_flags': 9}, False),
        ('Secure Preferences', {'location': 4, 'creation_flags': 1}, False),
        ('Secure Preferences', {'location': 4, 'creation_flags': (1 << 15) | 1}, True),
        ('Secure Preferences', {'location': 1, 'was_installed_by_default': True}, True),
        ('Preferences', {'location': 5}, True),
    ],
)
def test_person_extensions_keep_working(tmp_path: Path, file_name: str, record: dict, has_switch: bool):
    """В профиле есть расширения из Chrome Web Store или «Load unpacked»: ключ Google Chrome выключил бы их, поэтому папки грузит DevTools. Его прошлые расширения и поставленные самим Chrome не в счёт."""
    write_browser_files(tmp_path, 'Last Version', 'Default/Preferences')
    preferences = {'extensions': {'settings': {'mdhk': record}}}
    (tmp_path / 'Default' / file_name).write_text(json.dumps(preferences), encoding='utf-8')
    plan = make_plan(tmp_path, Profile(name='Shop'), extension_paths=['/ext/a'])
    assert bool(list_extension_args(plan)) is has_switch


def test_old_chrome_takes_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """В Google Chrome до 149 DevTools не грузит расширения, остаётся только ключ."""
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: (148, 0, 7778, 96))
    plan = make_plan(tmp_path, Profile(name='Shop'), extension_paths=['/ext/a,b', '/ext/c'])
    assert list_extension_args(plan) == ['--disable-extensions-except=/ext/c', '--noerrdialogs']


def test_missing_extensions_reported(tmp_path: Path):
    """В плане остаются только загруженные папки, а о незагруженной сказано, почему и что делать."""
    plan = make_plan(tmp_path, Profile(name='Shop'), extension_paths=[str(tmp_path / 'own'), str(tmp_path / 'broken')])
    listed = {'extensions': [{'name': 'Own', 'path': str(tmp_path / 'other' / '..' / 'own'), 'enabled': True}]}
    missing_paths = ChromeSetup.list_missing_extensions(plan=plan, listed=listed)
    assert missing_paths == [str(tmp_path / 'broken')]
    assert ChromeSetup.drop_extensions(plan=plan, failed_paths=missing_paths).extension_paths == [str(tmp_path / 'own')]
    error_text = 'CDPSession.send: Protocol error (Extensions.loadUnpacked): Manifest file is missing or unreadable'
    assert ChromeSetup.generate_extension_warnings({missing_paths[0]: error_text}) == [
        'The extension broken did not load, fix its folder or delete it. Chrome says: Manifest file is missing or unreadable',
    ]


def test_odd_folder_name_goes_into_json():
    """Имя папки на Linux не в UTF-8: предупреждение остаётся текстом, иначе API на список профилей отвечает 500."""
    error_text = 'CDPSession.send: Protocol error (Extensions.loadUnpacked): File path cannot be resolved.'
    [warning] = ChromeSetup.generate_extension_warnings({'/ext/caf\udce9-wallet': error_text})
    assert warning.startswith('The extension caf?-wallet did not load')


@pytest.mark.parametrize(
    ('browser', 'headless', 'has_test_type'),
    [
        (BrowserKind.CHROMIUM, False, True),
        (BrowserKind.CHROMIUM, True, False),
        (BrowserKind.CHROME, False, False),
        (BrowserKind.CHROME, True, False),
    ],
)
def test_test_type_only_with_window(tmp_path: Path, browser: BrowserKind, headless: bool, has_test_type: bool):
    """Окну Chromium нужен --test-type: без него там плашка о флаге AutomationControlled. У Google Chrome он отнимает 19 голосов Google, поэтому там плашка закрывается вместе с первой вкладкой."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), headless=headless)
    assert ('--test-type' in ChromeSetup(Settings()).generate_args(plan)) is has_test_type


def test_lean_profile_shares_processes(tmp_path: Path):
    """Экономный профиль: общий процесс вкладок сайта, а без платёжного приложения Google — только на первом запуске."""
    lean = Profile(name='Shop', lean=True)
    first_args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, lean))
    assert '--process-per-site' in first_args
    assert '--disable-default-apps' in first_args
    write_browser_files(tmp_path, 'Last Version', 'Default/Preferences')
    later_args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, lean))
    assert '--process-per-site' in later_args
    assert '--disable-default-apps' not in later_args
    plain_args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop')))
    assert '--process-per-site' not in plain_args


def test_driver_feature_known():
    """Chrome берёт только последний --enable-features: фича из ключа patchright должна быть и в нашем."""
    package_path = Path(patchright.__file__).parent / 'driver' / 'package'
    bundle = (package_path / 'lib' / 'coreBundle.js').read_text(encoding='utf-8')
    driver_features = set(re.findall(r'"--enable-features=([^"]+)",', bundle))
    assert driver_features == {DRIVER_FEATURE}


def find_features(args: list[str], switch: str) -> list[str]:
    """Имена функций из ключа Chrome. Ключ один: Chrome читает только последний."""
    values = [arg.removeprefix(switch) for arg in args if arg.startswith(switch)]
    assert len(values) <= 1

    return [feature.split(':')[0] for value in values for feature in value.split(',')]


@pytest.mark.parametrize('browser', [BrowserKind.CHROME, BrowserKind.ABS])
@pytest.mark.parametrize(
    ('version', 'has_ipv6_fallback', 'has_privacy_control', 'has_fenced_frames'),
    [
        ('151.0.7900.1', False, False, True),
        ('156.0.8078.4', True, False, True),
        ('157.0.8102.0', True, True, False),
        ('159.0.8154.113', True, True, False),
        ('160.0.8165.0', True, True, False),
        ('160.0.8169.0', False, True, False),
        ('160.0.8170.0', False, True, True),
        ('160.0.8195.99', False, True, True),
        ('161.0.8201.99', False, True, True),
        ('161.0.8202.0', False, False, True),
    ],
)
def test_field_trials_by_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    browser: BrowserKind,
    version: str,
    has_ipv6_fallback: bool,
    has_privacy_control: bool,
    has_fenced_frames: bool,
):
    """abs не получает seed Google никогда, Google Chrome — до второго запуска: что исследования меняют у живых Chrome, ставят ключи."""
    host_mac(abs_version=f'{version}-1')
    numbers = tuple(int(number) for number in version.split('.'))
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: numbers)
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop', browser=browser)))
    enabled = find_features(args, '--enable-features=')
    assert (DRIVER_FEATURE in enabled) is bool(enabled)
    assert ('GlobalPrivacyControlApi' in enabled) is has_privacy_control
    assert ('IPv6FallbackBasedOnRTT' in enabled) is has_ipv6_fallback
    assert ('FencedFrames' not in find_features(args, '--disable-features=')) is has_fenced_frames


@pytest.mark.parametrize('browser', [BrowserKind.CHROME, BrowserKind.ABS])
@pytest.mark.parametrize(
    ('system', 'version', 'is_off'),
    [
        ('linux', (160, 0, 8195, 99), True),
        ('linux', (161, 0, 8212, 5), True),
        ('linux', (161, 0, 8213, 0), False),
        ('darwin', (160, 0, 8195, 99), False),
        ('win32', (160, 0, 8195, 99), False),
    ],
)
def test_rust_encoder_off_on_linux(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    browser: BrowserKind,
    system: str,
    version: tuple[int, ...],
    is_off: bool,
):
    """Google аварийно выключил кодировщик H.264 на Rust у всех на Linux x64, а в коде Chrome 160 он включён."""
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: version)
    monkeypatch.setattr(ChromeSetup, '_find_abs_version', lambda _: version)
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser))
    monkeypatch.setattr(sys, 'platform', system)
    # На Windows нет os.geteuid.
    monkeypatch.setattr(os, 'geteuid', lambda: 1000, raising=False)
    disabled = find_features(ChromeSetup(Settings()).generate_args(plan), '--disable-features=')
    assert ('RustOpenH264Encoding' in disabled) is is_off


@pytest.mark.parametrize(
    ('platform', 'browser', 'is_off'),
    [
        ('win32', BrowserKind.CHROMIUM, True),
        ('win32', BrowserKind.CHROME, False),
        ('darwin', BrowserKind.CHROMIUM, False),
        ('linux', BrowserKind.CHROMIUM, False),
    ],
)
@pytest.mark.parametrize('extension_paths', [[], ['/ext/own']])
def test_network_sandbox_off_in_chromium(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    browser: BrowserKind,
    is_off: bool,
    extension_paths: list[str],
):
    """Песочница сетевой службы на Windows не читает папку Playwright, служба стартует второй раз, и первая страница Chromium падает с ERR_ABORTED. Ключ при этом один на все выключенные функции."""
    monkeypatch.setattr(sys, 'platform', platform)
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), extension_paths=extension_paths)
    disabled = find_features(ChromeSetup(Settings()).generate_args(plan), '--disable-features=')
    assert ('NetworkServiceSandbox' in disabled) is is_off
    assert UPTIME_FEATURE in disabled


@pytest.mark.parametrize('is_native', [True, False])
def test_driver_learns_who_saves_files(tmp_path: Path, is_native: bool):
    """Метку для драйвера ставит только запуск, который её просит: библиотека обещает page.expect_download()."""
    plan = make_plan(tmp_path, Profile(name='Shop'))
    env = ChromeSetup(Settings()).generate_env(plan._replace(native_downloads=is_native))
    assert env.get('ANTIDETECT_NATIVE_DOWNLOADS') == ('1' if is_native else None)


@pytest.mark.parametrize(('saved', 'asks_for_files', 'expected'), [
    ({}, True, None),
    ({}, False, {'automatic_downloads': 1}),
    ({'automatic_downloads': 1, 'cookies': 4}, True, {'cookies': 4}),
    # Человек сам запретил сайтам скачивать несколько файлов подряд.
    ({'automatic_downloads': 2}, False, {'automatic_downloads': 2}),
    ({'automatic_downloads': 2}, True, {'automatic_downloads': 2}),
])
def test_several_files_without_person(tmp_path: Path, saved: dict, asks_for_files: bool, expected: dict | None):
    """
    Кнопка отдаёт пять файлов: Chrome скачивает первый и спрашивает про остальные. Где отвечать некому, они идут
    без вопроса, а в окне человека вопрос возвращается.
    """
    preferences_path = tmp_path / 'Default' / 'Preferences'
    preferences_path.parent.mkdir()
    if saved:
        preferences_path.write_text(json.dumps({'profile': {'default_content_setting_values': saved}}))
    plan = make_plan(tmp_path, Profile(name='Shop'))._replace(asks_for_files=asks_for_files)
    ChromeSetup(Settings()).write_preferences(plan)
    preferences = json.loads(preferences_path.read_text(encoding='utf-8'))
    assert preferences['profile'].get('default_content_setting_values') == expected


def has_field_trial_switches(folder: Path, browser: BrowserKind) -> bool:
    """Есть ли среди ключей запуска исследования Google: либо все, либо ни одного."""
    args = ChromeSetup(Settings()).generate_args(make_plan(folder, Profile(name='Shop', browser=browser)))
    has_enabled = bool(find_features(args, '--enable-features='))
    assert ('FencedFrames' in find_features(args, '--disable-features=')) is has_enabled

    return has_enabled


@pytest.mark.parametrize(
    ('browser', 'seed_age_days', 'has_switches'),
    [
        (BrowserKind.CHROME, 0, False),
        (BrowserKind.CHROME, 30.9, False),
        (BrowserKind.CHROME, 31.1, True),
        # Профиль перевели с Google Chrome на abs: чужой seed abs выбрасывает.
        (BrowserKind.ABS, 0, True),
    ],
)
def test_field_trials_until_own_seed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    browser: BrowserKind,
    seed_age_days: float,
    has_switches: bool,
):
    """Google Chrome со своим seed знает исследования сам, а seed старше 30 дней после обновления не берёт."""
    host_mac(abs_version='159.0.8154.113-1')
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: (159, 0, 8154, 110))
    fetched_at = datetime.now(UTC) - timedelta(days=seed_age_days)
    fetched_us = (fetched_at - datetime(1601, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)
    (tmp_path / 'Local State').write_text(json.dumps({'variations_last_fetch_time': str(fetched_us)}))
    assert has_field_trial_switches(folder=tmp_path, browser=browser) is has_switches


@pytest.mark.parametrize('browser', list(BrowserKind))
@pytest.mark.parametrize('has_seed', [False, True])
def test_country_of_exit_ip(tmp_path: Path, host_mac: Callable, browser: BrowserKind, has_seed: bool):
    """Chrome на старте называет Google страну: без ключа это регион компьютера, а со своим seed — страна прошлого прокси."""
    if has_seed:
        (tmp_path / 'Local State').write_text('{"variations_country": "fr", "variations_last_fetch_time": "13442379828708539"}')
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop', browser=browser)))
    countries = [arg for arg in args if arg.startswith('--variations-override-country=')]
    assert countries == ['--variations-override-country=DE']


@pytest.mark.parametrize(
    ('language', 'browser_proxy', 'country'),
    [
        ('de-AT', 'socks5://127.0.0.1:1080', 'AT'),
        ('zh-Hant-TW', 'socks5://127.0.0.1:1080', 'TW'),
        ('de', 'socks5://127.0.0.1:1080', 'US'),
        (None, 'socks5://127.0.0.1:1080', 'US'),
        # Без прокси сайт и Google и так видят IP этого компьютера.
        ('de-AT', None, None),
    ],
)
@pytest.mark.parametrize('country_code', [None, ''])
def test_country_without_location(
    tmp_path: Path,
    language: str | None,
    browser_proxy: str | None,
    country: str | None,
    country_code: str | None,
):
    """Страна прокси неизвестна: Google слышит страну из языка профиля или US, но никогда не страну компьютера."""
    geo = None if country_code is None else BERLIN.model_copy(update={'country_code': country_code})
    profile = Profile(name='Shop', language=language)
    plan = make_plan(tmp_path, profile, browser_proxy=browser_proxy, geo=geo)
    assert plan.exit_country == country
    has_switch = any('--variations-override-country' in arg for arg in ChromeSetup(Settings()).generate_args(plan))
    assert has_switch is (country is not None)


@pytest.mark.parametrize(
    'local_state',
    [
        b'',
        b'{"variations_last_fetch',
        b'\xff\xfe\x00',
        b'null',
        b'[]',
        b'{}',
        b'{"variations_last_fetch_time": null}',
        b'{"variations_last_fetch_time": "yesterday"}',
        b'{"variations_last_fetch_time": "0"}',
        None,
    ],
)
def test_field_trials_with_bad_local_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    local_state: bytes | None,
):
    """Local State повреждён, без даты или не читается: запуск идёт, исследования ставят ключи."""
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', lambda _: (159, 0, 8154, 110))
    local_state_path = tmp_path / 'Local State'
    if local_state is None:
        # Папка вместо файла даёт на Windows тот же PermissionError, что и файл, занятый другим процессом.
        local_state_path.mkdir()
    else:
        local_state_path.write_bytes(local_state)
    assert has_field_trial_switches(folder=tmp_path, browser=BrowserKind.CHROME)


@pytest.mark.parametrize(
    ('browser', 'own_keys'),
    [(BrowserKind.CHROMIUM, {}), (BrowserKind.ABS, {'seed': 'off'})],
)
def test_no_field_trials_in_chromium(tmp_path: Path, host_mac: Callable, browser: BrowserKind, own_keys: dict):
    """Настоящий Chromium seed не получает никогда, а abs без зерна — обычный Chromium."""
    profile = Profile(name='Shop', browser=browser, fingerprint_config=own_keys)
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile))
    assert not find_features(args, '--enable-features=')
    assert 'FencedFrames' not in find_features(args, '--disable-features=')


@pytest.mark.parametrize('browser', list(BrowserKind))
@pytest.mark.parametrize('headless', [True, False])
def test_paint_holding_without_window(tmp_path: Path, host_mac: Callable, browser: BrowserKind, headless: bool):
    """Без окна Chrome выключает PaintHolding: first-paint приходит раньше текста, в окне — вместе с ним."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), headless=headless)
    options = ChromeSetup(Settings()).generate_options(plan)
    assert ('PaintHolding' in find_features(options['args'], '--enable-features=')) is headless
    assert 'PaintHolding' not in find_features(options['args'], '--disable-features=')
    assert ChromeSetup(Settings()).determine_default_disable_features() in options['ignore_default_args']


@pytest.mark.parametrize('browser', list(BrowserKind))
@pytest.mark.parametrize('headless', [True, False])
def test_sound_is_off_only_on_request(tmp_path: Path, host_mac: Callable, browser: BrowserKind, headless: bool):
    """Прогрев смотрит видео без звука. patchright вырезает '--mute-audio' дословно, а '--mute-audio=1' доходит до Chrome."""
    setup = ChromeSetup(Settings())
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), headless=headless)
    assert not [argument for argument in setup.generate_options(plan)['args'] if 'mute' in argument]
    options = setup.generate_options(plan._replace(muted=True))
    assert '--mute-audio=1' in options['args']
    assert '--mute-audio=1' not in options['ignore_default_args']


@pytest.mark.parametrize('browser', list(BrowserKind))
@pytest.mark.parametrize('headless', [True, False])
def test_early_input_without_window(tmp_path: Path, host_mac: Callable, browser: BrowserKind, headless: bool):
    """До первой отрисовки Chrome выбрасывает клавиши и клики. В окне так и надо: там их шлёт человек."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), headless=headless)
    options = ChromeSetup(Settings()).generate_options(plan)
    assert ('--allow-pre-commit-input' in options['args']) is headless


@pytest.mark.parametrize(
    ('platform', 'files', 'version'),
    [
        ('linux', {'chrome': '#!/bin/sh\necho "Google Chrome 159.0.8154.110 "\n'}, (159, 0, 8154, 110)),
        ('linux', {'chrome': '#!/bin/sh\nexit 1\n'}, None),
        ('linux', {}, None),
        ('darwin', {'chrome': '', '../Info.plist': CHROME_INFO}, (159, 0, 8154, 110)),
        ('darwin', {'chrome': ''}, None),
        ('win32', {'chrome': '', '159.0.8154.99/chrome.dll': '', '159.0.8154.110/chrome.dll': ''}, (159, 0, 8154, 110)),
        ('win32', {'chrome': ''}, None),
        ('win32', {}, None),
    ],
)
def test_chrome_version_found(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    files: dict[str, str],
    version: tuple[int, ...] | None,
):
    """Версию говорит сам Chrome, на macOS — его Info.plist, на Windows — папка рядом с chrome.exe: на --version он открыл бы окно."""
    if platform != 'win32' and os.name == 'nt':
        pytest.skip('Скрипт вместо Chrome запускается не на Windows')

    application_path = tmp_path / 'Application'
    for name, text in files.items():
        file_path = application_path / name
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(text)
        file_path.chmod(0o755)
    monkeypatch.setattr(sys, 'platform', platform)
    setup = ChromeSetup(Settings(chrome_path=str(application_path / 'chrome')))
    assert FIND_CHROME_VERSION(setup) == version
    monkeypatch.setattr(ChromeSetup, '_find_chrome_version', FIND_CHROME_VERSION)
    version_text = '.'.join(map(str, version)) if version else None
    assert setup.find_browser_version(BrowserKind.CHROME) == version_text


@pytest.mark.skipif(os.name == 'nt', reason='Скрипт вместо Chrome запускается не на Windows')
def test_chrome_asked_once_for_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Список профилей спрашивает версию при каждой перерисовке, а Chrome на Linux запускается ради неё целиком. Обновление меняет папку браузера."""
    chrome_path, asked_path = tmp_path / 'Application' / 'chrome', tmp_path / 'asked'
    chrome_path.parent.mkdir()
    chrome_path.write_text(f'#!/bin/sh\necho x >> "{asked_path}"\necho "Google Chrome 159.0.8154.110 "\n')
    chrome_path.chmod(0o755)
    monkeypatch.setattr(sys, 'platform', 'linux')
    setup = ChromeSetup(Settings(chrome_path=str(chrome_path)))
    assert FIND_CHROME_VERSION(setup) == FIND_CHROME_VERSION(setup) == (159, 0, 8154, 110)
    assert asked_path.read_text().count('x') == 1
    os.utime(chrome_path.parent, ns=(1, 1))
    assert FIND_CHROME_VERSION(setup) == (159, 0, 8154, 110)
    assert asked_path.read_text().count('x') == 2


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


@pytest.mark.parametrize(
    ('system', 'geo', 'language'),
    [
        ('linux', BERLIN, 'de-DE'),
        ('linux', None, 'fr_CH'),
        ('darwin', BERLIN, 'fr_CH'),
        ('win32', BERLIN, 'fr_CH'),
    ],
)
def test_language_through_env_on_linux(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    geo: GeoInfo | None,
    language: str,
):
    """Chrome на Linux не слушает --lang, и Intl отвечал бы языком компьютера. Без языка профиля остаётся язык системы."""
    monkeypatch.setenv('LANGUAGE', 'fr_CH')
    plan = make_plan(tmp_path, Profile(name='Shop'), geo=geo)
    monkeypatch.setattr(sys, 'platform', system)
    assert ChromeSetup(Settings()).generate_env(plan)['LANGUAGE'] == language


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


def test_media_follow_system(tmp_path: Path):
    """Тему, анимацию и контраст страница берёт у системы: сам patchright сообщает светлую тему."""
    options = ChromeSetup(Settings()).generate_options(make_plan(tmp_path, Profile(name='Shop')))
    names = ('color_scheme', 'reduced_motion', 'forced_colors', 'contrast')
    assert [options[name] for name in names] == ['null'] * 4


@pytest.mark.parametrize(('headless', 'is_virtual', 'cdp', 'real_focus', 'expected'), [
    (True, False, False, None, True),
    (False, False, False, None, False),
    (False, True, False, None, True),
    (True, False, True, None, False),
    (False, True, True, None, False),
    (True, False, False, False, False),
    (False, False, True, True, True),
])
def test_real_focus_turns_focus_emulation_off(
    tmp_path: Path, headless: bool, is_virtual: bool, cdp: bool, real_focus: bool | None, expected: bool,
):
    """Без окна или на своём Xvfb, но без порта CDP, фокус настоящий, если real_focus не задаёт его явно."""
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
        is_virtual=is_virtual,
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


@pytest.mark.parametrize(
    ('system', 'browser', 'platform', 'is_revealing'),
    [
        ('linux', BrowserKind.ABS, FingerprintPlatform.WINDOWS, True),
        ('linux', BrowserKind.ABS, FingerprintPlatform.MACOS, True),
        ('linux', BrowserKind.ABS, FingerprintPlatform.LINUX, False),
        ('linux', BrowserKind.CHROME, None, False),
        ('darwin', BrowserKind.ABS, FingerprintPlatform.WINDOWS, False),
        ('win32', BrowserKind.ABS, FingerprintPlatform.LINUX, False),
    ],
)
def test_widevine_names_no_other_system(
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    browser: BrowserKind,
    platform: FingerprintPlatform | None,
    is_revealing: bool,
):
    """Widevine на Linux открыто пишет странице «Linux»: профилю другой системы сайты с ним не работают."""
    profile = Profile(name='Shop', browser=browser, fingerprint_seed=5, fingerprint_platform=platform)
    monkeypatch.setattr(sys, 'platform', system)
    assert ChromeSetup(Settings()).is_widevine_revealing(profile) is is_revealing


@pytest.mark.parametrize(
    ('is_revealing', 'abs_version', 'web_preferences'),
    [
        (True, '159.0.8154.113-7', {'encrypted_media_enabled': False}),
        (False, '159.0.8154.113-6', None),
        (False, '160.0.8195.45-1', None),
    ],
)
def test_revealing_widevine_is_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    is_revealing: bool,
    abs_version: str,
    web_preferences: dict | None,
):
    """Защищённое видео выключено там, где Widevine выдаёт систему, и только там."""
    host_mac(abs_version=abs_version)
    monkeypatch.setattr(ChromeSetup, 'is_widevine_revealing', lambda self, profile: is_revealing)
    ChromeSetup(Settings()).write_preferences(make_plan(tmp_path, Profile(name='Shop')))
    preferences = json.loads((tmp_path / 'Default' / 'Preferences').read_text(encoding='utf-8'))
    assert preferences.get('webkit', {}).get('webprefs') == web_preferences


def test_new_abs_gets_protected_video_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_mac: Callable):
    """Новая сборка abs скрывает Widevine сама: выключенное для старой сборки включается, иначе на Маке видео не пойдёт."""
    monkeypatch.setattr(ChromeSetup, 'is_widevine_revealing', lambda self, profile: True)
    plan = make_plan(tmp_path, Profile(name='Shop'))
    enabled = []
    for abs_version in ('159.0.8154.113-6', '160.0.8195.45-1'):
        host_mac(abs_version=abs_version)
        ChromeSetup(Settings()).write_preferences(plan)
        preferences = json.loads((tmp_path / 'Default' / 'Preferences').read_text(encoding='utf-8'))
        enabled.append(preferences['webkit']['webprefs']['encrypted_media_enabled'])
    assert enabled == [False, True]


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


@pytest.mark.parametrize(
    ('browser', 'saved', 'extensions'),
    [
        (BrowserKind.ABS, None, {'block_external_extensions': True}),
        (BrowserKind.ABS, {}, None),
        (BrowserKind.ABS, {'extensions': {'alerts': {'initialized': True}}}, {'alerts': {'initialized': True}}),
        (BrowserKind.CHROME, None, None),
        (BrowserKind.CHROMIUM, None, None),
    ],
)
def test_new_abs_profile_blocks_extensions_of_programs(
    tmp_path: Path,
    browser: BrowserKind,
    saved: dict | None,
    extensions: dict | None,
):
    """
    Расширения, которые программы прописали для Google Chrome, не попадают в новый профиль abs. В уже
    запускавшемся Chromium удалил бы и то, что человек включил сам.
    """
    preferences_path = tmp_path / 'Default' / 'Preferences'
    if saved is not None:
        preferences_path.parent.mkdir()
        preferences_path.write_text(json.dumps(saved), encoding='utf-8')
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser))
    for _ in range(2):
        ChromeSetup(Settings()).write_preferences(plan)
        assert json.loads(preferences_path.read_text(encoding='utf-8')).get('extensions') == extensions


@pytest.mark.parametrize(
    ('browser', 'version', 'saved', 'expected'),
    [
        (BrowserKind.ABS, (160, 0, 8195, 91), None, False),
        (BrowserKind.ABS, (160, 0, 8195, 91), {}, False),
        (BrowserKind.ABS, (160, 0, 8195, 91), {'extensions': {'pinned_by_default': True}}, True),
        (BrowserKind.ABS, (159, 0, 8154, 113, 6), {}, None),
        (BrowserKind.CHROME, (160, 0, 8195, 91), {}, None),
    ],
)
def test_new_extensions_stay_off_toolbar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    browser: BrowserKind,
    version: tuple[int, ...],
    saved: dict | None,
    expected: bool | None,
):
    """Chrome 160 сам закрепляет новые расширения на панели. В ABS их там нет, пока человек не включит это сам."""
    monkeypatch.setattr(ChromeSetup, '_find_abs_version', lambda _: version)
    preferences_path = tmp_path / 'Default' / 'Preferences'
    if saved is not None:
        preferences_path.parent.mkdir()
        preferences_path.write_text(json.dumps(saved), encoding='utf-8')
    ChromeSetup(Settings()).write_preferences(make_plan(tmp_path, Profile(name='Shop', browser=browser)))
    preferences = json.loads(preferences_path.read_text(encoding='utf-8'))
    assert preferences.get('extensions', {}).get('pinned_by_default') is expected


def test_server_closes_files_in_preferences(tmp_path: Path):
    """Сервер для чужих закрывает file: и страницы браузера списком в профиле, обычный запуск его снимает."""
    path = tmp_path / 'Default' / 'Preferences'
    path.parent.mkdir()
    path.write_text(json.dumps({'policy': {'other': 1}}))
    plan = make_plan(tmp_path, Profile(name='Shop'))
    ChromeSetup(Settings()).write_preferences(plan._replace(hides_files=True))
    policy = json.loads(path.read_text())['policy']
    own_hosts = {'127.0.0.1', 'localhost', '[::1]', '0.0.0.0', '[::]', '[::ffff:7f00:1]', '[::ffff:0:0]'}
    assert {'file://*', 'chrome://*', 'devtools://*'} | own_hosts <= set(policy['url_blocklist'])
    assert policy['url_allowlist'] == ['chrome://newtab', 'chrome://new-tab-page', 'chrome://top-chrome']
    ChromeSetup(Settings()).write_preferences(plan)
    assert json.loads(path.read_text())['policy'] == {'other': 1}


def write_placement(plan: LaunchPlan, saved: dict | None = None) -> dict | None:
    """Место окна в Preferences после подготовки запуска, saved оставил прошлый запуск."""
    preferences_path = plan.user_data_dir / 'Default' / 'Preferences'
    if saved:
        preferences_path.parent.mkdir(exist_ok=True)
        preferences_path.write_text(json.dumps({'browser': {'window_placement': saved}}), encoding='utf-8')
    ChromeSetup(Settings()).write_preferences(plan)

    return json.loads(preferences_path.read_text(encoding='utf-8'))['browser'].get('window_placement')


@pytest.mark.parametrize('browser', list(BrowserKind))
@pytest.mark.parametrize('headless', [True, False])
def test_first_window_size(tmp_path: Path, browser: BrowserKind, headless: bool):
    """Ключ --window-size растягивает и popup страницы, поэтому окно берёт размер из Preferences."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser, window_width=1200, window_height=800), headless=headless)
    placement = write_placement(plan)
    assert ('--window-size=1200,800' in ChromeSetup(Settings()).generate_args(plan)) is headless
    if headless:
        assert placement is None
    else:
        assert (placement['right'] - placement['left'], placement['bottom'] - placement['top']) == (1200, 800)


@pytest.mark.parametrize(
    ('platform', 'display', 'macos', 'origin'),
    [
        ('win32', '', (27, 3, 0), (10, 10)),
        ('linux', '', (27, 3, 0), (10, 10)),
        ('darwin', '2560x1440', (27, 3, 0), (22, 52)),
        ('darwin', '1512x982', (27, 3, 0), (22, 55)),
        ('darwin', '1512x982', (15, 6, 0), (22, 60)),
    ],
)
def test_first_window_place(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    platform: str,
    display: str,
    macos: tuple[int, int, int],
    origin: tuple[int, int],
):
    """Первое окно стоит там, где его открывает сам Chrome: 10 точек от угла, на Маке 22 под строкой меню."""
    host_mac(macos=macos, display=display)
    plan = make_plan(tmp_path, Profile(name='Shop', window_width=1200, window_height=800))
    monkeypatch.setattr(sys, 'platform', platform)
    placement = write_placement(plan)
    assert (placement['left'], placement['top']) == origin


@pytest.mark.parametrize(('platform', 'left'), [(FingerprintPlatform.WINDOWS, 18), (FingerprintPlatform.LINUX, 10)])
def test_first_window_place_on_linux(tmp_path: Path, linux_server: None, platform: FingerprintPlatform, left: int):
    """abs вычитает из места окна Windows невидимую рамку 8 px: сайт видел бы screenX 2, а у Chrome на Windows там 10."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=5, fingerprint_platform=platform, window_width=900, window_height=600)
    placement = write_placement(make_plan(tmp_path, profile))
    assert (placement['left'], placement['top']) == (left, 10)


@pytest.mark.parametrize('platform', [FingerprintPlatform.WINDOWS, FingerprintPlatform.LINUX])
def test_first_window_place_of_other_system(tmp_path: Path, host_mac: Callable, platform: FingerprintPlatform):
    """На Маке место 10, 10 занято строкой меню: окно Windows и Linux у каждого профиля стоит по-своему."""
    host_mac(display='1512x982')
    places: set[tuple[int, int]] = set()
    for seed in range(20):
        profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=seed, fingerprint_platform=platform, window_width=900, window_height=600)
        plan = make_plan(tmp_path, profile)
        left, top = ChromeSetup(Settings()).determine_window_origin(plan)
        assert (left, top) == ChromeSetup(Settings()).determine_window_origin(plan)
        assert 10 <= left <= min(plan.screen[0], 1512) - 900
        assert 33 <= top <= min(plan.screen[1], 982) - 600
        places.add((left, top))
    assert len(places) > 15


@pytest.mark.parametrize('browser', list(BrowserKind))
@pytest.mark.parametrize(('right', 'maximized'), [(940, False), (1240, True)])
def test_window_gets_size_of_profile_back(tmp_path: Path, browser: BrowserKind, right: int, maximized: bool):
    """Окно, которое человек сузил или развернул, открывается на том же месте в размере профиля, и popup страницы не растёт вместе с ним."""
    saved = {'left': 40, 'top': 60, 'right': right, 'bottom': 860, 'maximized': maximized}
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser, window_width=1200, window_height=800))
    placement = write_placement(plan, saved=saved)
    assert placement.items() >= {'left': 40, 'top': 60, 'right': 1240, 'bottom': 860, 'maximized': False}.items()
    assert not [arg for arg in ChromeSetup(Settings()).generate_args(plan) if arg.startswith('--window-size')]


@pytest.mark.parametrize(
    ('browser', 'work_area'),
    [
        (BrowserKind.CHROME, {'work_area_top': 10, 'work_area_bottom': 1060}),
        (BrowserKind.CHROMIUM, {'work_area_top': 10, 'work_area_bottom': 1060}),
        (BrowserKind.ABS, {'work_area_top': 0, 'work_area_bottom': 1032}),
    ],
)
def test_saved_window_fits_display(tmp_path: Path, browser: BrowserKind, work_area: dict[str, int]):
    """Chrome вписывает окно в экран, только если прошлая рабочая область другая: без этого окно 1680×1050 каждый раз уходит под панель задач. abs вписывает своё окно сам."""
    window = {'left': 10, 'top': 10, 'right': 1690, 'bottom': 1060, 'maximized': True}
    saved_area = {'work_area_left': 0, 'work_area_top': 0, 'work_area_right': 1920, 'work_area_bottom': 1032}
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser))._replace(window=None)
    placement = write_placement(plan, saved=window | saved_area)
    assert placement.items() >= (window | work_area).items()


@pytest.mark.parametrize(
    ('file_names', 'is_first_start'),
    [
        ([], True),
        (['Local State'], True),
        (['Local State', 'Default/Preferences'], True),
        (['Local State', 'Default/Preferences', 'Last Version'], False),
    ],
)
def test_window_size_seeded_once(tmp_path: Path, file_names: list[str], is_first_start: bool):
    """Размер окна берётся по зерну при первом запуске, потом Chrome помнит его сам. Импорт cookies кладёт Local State, сорвавшийся запуск ещё и Preferences: браузер там не работал."""
    write_browser_files(tmp_path, *file_names)
    profile = Profile(name='Shop', seed=7)
    plan = make_plan(tmp_path, profile)
    assert plan.is_first_start is is_first_start
    assert bool(plan.window) is is_first_start
    assert plan.window == make_plan(tmp_path, profile).window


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


@pytest.mark.parametrize('has_sandbox', [True, False])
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
    has_sandbox: bool,
    fingerprint_config: dict,
    has_test_type: bool,
):
    """abs с зерном сам держит navigator.webdriver ложным: без --test-type у него остаются голоса Google, и в Docker без песочницы тоже. Без зерна — как Chromium."""
    monkeypatch.setattr(ChromeSetup, 'is_sandbox_allowed', staticmethod(lambda: has_sandbox))
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config=fingerprint_config)
    options = ChromeSetup(Settings()).generate_options(make_plan(tmp_path, profile))
    assert ('--test-type' in options['args']) is has_test_type
    assert ('--disable-blink-features=AutomationControlled' in options['ignore_default_args']) is not has_test_type


def test_abs_missing_binary_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Неверный путь к abs, нескачанный abs и система без его сборки — разные понятные подсказки."""
    missing_path = tmp_path / 'missing'
    setup = ChromeSetup(Settings(abs_path=str(missing_path)))
    assert setup.check_browser(BrowserKind.ABS) == f'No ABS at {missing_path}: fix its path in Settings'
    monkeypatch.setattr('antidetect.abs_install.ABS_INSTALL_PATH', tmp_path / 'abs')
    monkeypatch.setattr('antidetect.browser.ABS_PATHS_BY_PLATFORM', {})
    for target, hint in {'macos-arm64': ABS_MISSING_HINT, None: ABS_NO_BUILD_HINT}.items():
        monkeypatch.setattr(AbsInstallation, 'determine_target', lambda self, target=target: target)
        assert ChromeSetup(Settings()).check_browser(BrowserKind.ABS) == hint


def test_abs_identity_follows_exit_ip(tmp_path: Path):
    """Идентичность abs: зерно профиля, пояс, языки, геопозиция и IP WebRTC от выхода прокси, свои ключи важнее."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=42)
    setup = ChromeSetup(Settings())
    setup.write_fingerprint(make_plan(tmp_path, profile))
    assert json.loads((tmp_path / 'fingerprint.json').read_text(encoding='utf-8')) == {
        'seed': 42,
        'disable_spoofing': 'audio',
        'timezone': 'Europe/Berlin',
        'locale': 'de-DE',
        'geolocation': '52.52,13.4',
        'webrtc_ip': '203.0.113.10',
    }
    own_profile = profile.model_copy(update={'fingerprint_config': {'webrtc_ip': None, 'hardware_concurrency': 8}})
    fingerprint = setup.generate_fingerprint(make_plan(tmp_path, own_profile))
    assert fingerprint['webrtc_ip'] is None
    assert fingerprint['hardware_concurrency'] == 8


@pytest.mark.parametrize(
    ('fields', 'geo', 'geolocation'),
    [
        ({}, BERLIN, '52.52,13.4'),
        ({}, None, None),
        ({'geolocation': False}, BERLIN, 'real'),
        ({'geolocation': False}, None, 'real'),
        ({'geolocation': False, 'fingerprint_config': {'geolocation': '48.85,2.35'}}, BERLIN, '48.85,2.35'),
    ],
)
def test_abs_location_without_place(tmp_path: Path, fields: dict, geo: GeoInfo | None, geolocation: str | None):
    """Без прокси ключа нет, и abs сама отвечает странице отказом, а с выключенным местом прокси спрашивает компьютер."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, **fields)
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile, geo=geo))
    assert fingerprint.get('geolocation') == geolocation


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
    assert not setup.is_proxy_native(BrowserKind.ABS, proxy._replace(port=10080))
    relayed = plan._replace(browser_proxy='socks5://127.0.0.1:5000', proxied_udp=False)
    assert 'ABS_SOCKS5_PROXY' not in setup.generate_env(relayed)
    assert setup.is_webrtc_restricted(relayed)


@pytest.mark.parametrize('proxied_quic', [True, False])
def test_quic_goes_through_checked_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proxied_quic: bool):
    """abs узнаёт прокси с проверенным UDP из окружения, без логина. Чужая переменная до браузера не доходит."""
    monkeypatch.setenv('ABS_QUIC_PROXY', 'socks5://198.51.100.9:1080')
    proxy = Proxy(scheme='socks5', host='2001:db8::7', port=1080, username='alice', password='s3cret')
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS), browser_proxy=proxy.server)
    env = ChromeSetup(Settings()).generate_env(plan._replace(proxy=proxy, proxied_quic=proxied_quic))
    assert env.get('ABS_QUIC_PROXY') == ('socks5://[2001:db8::7]:1080' if proxied_quic else None)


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


@pytest.mark.parametrize(
    ('version', 'policy', 'ip_handling_policy', 'webrtc_ip'),
    [
        ('159.0.8154.113-5', WebRtcPolicy.PROXY_ONLY, 'disable_non_proxied_udp', '203.0.113.10'),
        ('159.0.8154.113-6', WebRtcPolicy.PROXY_ONLY, 'default', None),
        ('159.0.8154.113-6', WebRtcPolicy.DISABLED, 'disable_non_proxied_udp', None),
    ],
)
def test_webrtc_of_abs_by_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    version: str,
    policy: WebRtcPolicy,
    ip_handling_policy: str,
    webrtc_ip: str | None,
):
    """Новая сборка abs за прокси собирает кандидатов без запрета и не выдаёт IP выхода за ответ сервера STUN, старая живёт как раньше."""
    build = AbsBuild(version=version, path=Path('/abs'), binary_path=Path('/abs/abs'))
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda self: build)
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS, webrtc=policy))
    setup = ChromeSetup(Settings())
    setup.write_preferences(plan)
    preferences = json.loads((tmp_path / 'Default' / 'Preferences').read_text(encoding='utf-8'))
    assert preferences['webrtc']['ip_handling_policy'] == ip_handling_policy
    assert setup.generate_fingerprint(plan).get('webrtc_ip') == webrtc_ip
    assert plan.exit_ip == '203.0.113.10'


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
    screens = {(display.width, display.height) for base in DEVICE_BASES_BY_PLATFORM[FingerprintPlatform.WINDOWS] for display in base.displays}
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


MAC_KEYS = {
    'gpu_renderer', 'hardware_concurrency', 'device_memory', 'platform_version', 'dock_height', 'battery', 'media_devices',
}
MAC_DISPLAY_KEYS = {
    'screen_width', 'screen_height', 'menu_bar_height', 'force_device_scale_factor', 'screen_refresh_rate',
}


@pytest.mark.parametrize(
    ('changes', 'abs_version', 'abs_path'),
    [
        ({}, '159.0.8154.59-7', None),
        ({}, '159.0.8154.113-1', '/custom/abs'),
        ({'device_table': 3}, '159.0.8154.113-1', None),
        ({'device': 'host'}, '159.0.8154.113-1', None),
    ],
)
@pytest.mark.parametrize('platform', [None, FingerprintPlatform.MACOS])
def test_abs_keeps_real_mac(
    tmp_path: Path,
    host_mac: Callable,
    changes: dict,
    abs_version: str,
    abs_path: str | None,
    platform: FingerprintPlatform | None,
):
    """Старый abs, свой путь к abs, старый профиль и устройство host показывают настоящий Мак, как раньше."""
    host_mac(abs_version=abs_version)
    fields = {'device': 'imac-24-m1-8', 'fingerprint_platform': platform} | changes
    profile = Profile(name='Shop', browser=BrowserKind.ABS, **fields)
    settings = Settings(abs_path=abs_path)
    plan = make_plan(tmp_path, profile, settings=settings, headless=True)
    setup = ChromeSetup(settings)
    assert plan.screen is None
    assert not (MAC_KEYS | MAC_DISPLAY_KEYS) & setup.generate_fingerprint(plan).keys()


@pytest.mark.parametrize('platform', [None, FingerprintPlatform.MACOS])
@pytest.mark.parametrize('headless', [True, False])
def test_abs_claims_other_mac(tmp_path: Path, host_mac: Callable, platform: FingerprintPlatform | None, headless: bool):
    """Новый профиль macOS на Маке показывает другой Мак. Экран чужой только без окна: окно стоит на настоящем."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=5, fingerprint_platform=platform)
    plan = make_plan(tmp_path, profile, headless=headless)
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(plan)
    assert fingerprint.keys() >= MAC_KEYS
    assert bool(MAC_DISPLAY_KEYS & fingerprint.keys()) is headless
    assert (plan.screen is not None) is headless
    if headless:
        assert fingerprint.keys() >= MAC_DISPLAY_KEYS
        assert plan.screen == (fingerprint['screen_width'], fingerprint['screen_height'])


@pytest.mark.parametrize('headless', [True, False])
def test_mac_keeps_screen_of_first_start(tmp_path: Path, host_mac: Callable, headless: bool):
    """Сайты видели профиль без окна: в окне у него тот же экран другого Мака, а не монитор компьютера."""
    host_mac(display='2560x1440', is_built_in=False)
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=5, claims_screen=True)
    first = make_plan(tmp_path, profile.model_copy(update={'claims_screen': None}), headless=True)
    plan = make_plan(tmp_path, profile, headless=headless)
    setup = ChromeSetup(Settings())
    assert setup.generate_fingerprint(plan) == setup.generate_fingerprint(first)
    assert (plan.screen, plan.window) == (first.screen, first.window)


@pytest.mark.parametrize(
    ('display', 'is_built_in', 'expected'),
    [
        ('2560x1440', False, {'menu_bar_height': 30, 'force_device_scale_factor': 1.0, 'color_depth': 24, 'hdr': False}),
        ('1728x1117', True, {'menu_bar_height': 33, 'force_device_scale_factor': 2.0, 'color_depth': 30, 'hdr': True}),
    ],
)
def test_mac_keeps_screen_of_computer(
    tmp_path: Path,
    host_mac: Callable,
    display: str,
    is_built_in: bool,
    expected: dict,
):
    """Сайты видели профиль в окне на настоящем мониторе: без окна личность называет этот же монитор."""
    host_mac(display=display, is_built_in=is_built_in)
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=5, claims_screen=False)
    setup = ChromeSetup(Settings())
    window_plan = make_plan(tmp_path, profile, headless=False)
    assert window_plan.screen is None
    assert not MAC_DISPLAY_KEYS & setup.generate_fingerprint(window_plan).keys()
    fingerprint = setup.generate_fingerprint(make_plan(tmp_path, profile, headless=True))
    assert f'{fingerprint["screen_width"]}x{fingerprint["screen_height"]}' == display
    assert {key: fingerprint[key] for key in expected} == expected
    assert ('screen_label' in fingerprint) is is_built_in


def test_mac_screen_without_display(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host_mac: Callable):
    """По ssh macOS не называет мониторов: профиль показывает экран своего Мака, а не 800x600."""
    monkeypatch.setattr(HostDevice, 'find_host_display', lambda: None)
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=5, claims_screen=False)
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile, headless=True))
    claimed_plan = make_plan(tmp_path, profile.model_copy(update={'claims_screen': True}), headless=True)
    assert fingerprint == ChromeSetup(Settings()).generate_fingerprint(claimed_plan)
    assert fingerprint['screen_width'] > 1000


@pytest.mark.parametrize('platform', [None, FingerprintPlatform.LINUX])
@pytest.mark.parametrize('headless', [True, False])
def test_abs_claims_other_linux(tmp_path: Path, linux_server: None, platform: FingerprintPlatform | None, headless: bool):
    """На сервере с Linux профиль показывает ПК из каталога и его экран, а не контейнер без видеокарты."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=5, fingerprint_platform=platform)
    setup = ChromeSetup(Settings())
    plan = make_plan(tmp_path, profile, headless=headless)
    fingerprint = setup.generate_fingerprint(plan)
    device = DeviceCatalog().determine_device(profile=profile, platform=FingerprintPlatform.LINUX)
    assert fingerprint['gpu_renderer'] == device.gpu_renderer
    assert fingerprint['hardware_concurrency'] == device.hardware_concurrency
    assert plan.screen == (device.screen_width, device.screen_height)
    assert setup.has_canvas_noise(profile)


@pytest.mark.parametrize('headless', [True, False])
def test_windows_scale_on_linux(tmp_path: Path, linux_server: None, headless: bool):
    """У ноутбука с Windows экран 1536 px и масштаб 1.25, а у Xvfb масштаб 1: в окне сайт видел бы пару, которой не бывает."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=7, fingerprint_platform=FingerprintPlatform.WINDOWS)
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile, headless=headless))
    device = DeviceCatalog().determine_device(profile=profile, platform=FingerprintPlatform.WINDOWS)
    assert device.screen_scale == 1.25
    assert fingerprint['force_device_scale_factor'] == device.screen_scale


@pytest.mark.parametrize(('device_table', 'panel_height'), [
    (6, 40),
    # Экран прежнего профиля сайты знают без панели.
    (5, None),
])
def test_linux_has_panel_of_mint(tmp_path: Path, host_mac: Callable, device_table: int, panel_height: int | None):
    """Свободен весь экран бывает только у Chrome на Wayland, а у него каждое окно стоит в 0, 0. Окно не заходит на панель."""
    host_mac(abs_version='160.0.8195.45-1')
    setup = ChromeSetup(Settings())
    for seed in range(1, 100):
        profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=seed, fingerprint_platform=FingerprintPlatform.LINUX, device_table=device_table)
        plan = make_plan(tmp_path, profile)
        assert setup.generate_fingerprint(plan).get('taskbar_height') == panel_height
        assert plan.window[1] <= plan.screen[1] - 40


@pytest.mark.parametrize(('device_table', 'seed', 'window'), [
    (4, 265, (1536, 864)),
    (5, 273, (1280, 800)),
    (5, 619, (1280, 720)),
    (6, 265, (1280, 800)),
])
def test_old_linux_profile_keeps_window(tmp_path: Path, host_mac: Callable, device_table: int, seed: int, window: tuple):
    """На экране 1600x900 панель Mint убирает из выбора самое высокое окно. У прежних профилей размер окна остаётся."""
    host_mac(abs_version='160.0.8195.45-1')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=seed, fingerprint_platform=FingerprintPlatform.LINUX, device_table=device_table)
    plan = make_plan(tmp_path, profile)
    assert (plan.screen, plan.window) == ((1600, 900), window)


@pytest.mark.parametrize('headless', [True, False])
def test_macbook_scale_on_linux(tmp_path: Path, linux_server: None, headless: bool):
    """У экрана MacBook масштаб 2, другого не бывает: в окне на Xvfb сайт видел бы 1."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=1, fingerprint_platform=FingerprintPlatform.MACOS)
    setup = ChromeSetup(Settings())
    plan = make_plan(tmp_path, profile, headless=headless)
    device = DeviceCatalog().determine_device(profile=profile, platform=FingerprintPlatform.MACOS)
    assert device.has_panel
    assert setup.generate_fingerprint(plan)['force_device_scale_factor'] == 2.0
    assert setup.determine_virtual_screen(plan) == f'{device.screen_width * 2}x{device.screen_height * 2}x24'


def test_abs_shows_this_linux(tmp_path: Path, linux_server: None):
    """С устройством host профиль на Linux показывает этот компьютер: ключей устройства в личности нет."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, device='host')
    setup = ChromeSetup(Settings())
    fingerprint = setup.generate_fingerprint(make_plan(tmp_path, profile))
    assert not {'gpu_renderer', 'hardware_concurrency', 'device_memory', 'screen_width'} & fingerprint.keys()
    assert setup.generate_device_title(profile) == 'This computer'
    assert setup.has_canvas_noise(profile)


def test_own_keys_win_over_other_mac(tmp_path: Path, host_mac: Callable):
    """Ключи личности из профиля сильнее ключей чужого Мака."""
    own_keys = {'hardware_concurrency': 10, 'dock_height': 0, 'screen_width': 1728, 'screen_height': 1117}
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config=own_keys)
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile))
    assert {key: fingerprint[key] for key in own_keys} == own_keys


def test_chosen_mac_works_on_unknown_chip(tmp_path: Path, host_mac: Callable):
    """Выбранная модель действует и на чипе, которого нет в таблице, а Auto там — настоящий Мак."""
    host_mac(chip='Apple M9', cores=20)
    setup = ChromeSetup(Settings())
    profile = Profile(name='Shop', browser=BrowserKind.ABS)
    assert not setup.is_other_mac(profile)
    chosen = profile.model_copy(update={'device': 'imac-24-m1-8'})
    assert 'Apple M1' in setup.generate_fingerprint(make_plan(tmp_path, chosen))['gpu_renderer']


@pytest.mark.parametrize(
    ('abs_version', 'fields', 'table'),
    [
        ('159.0.8154.59-7', {}, 3),
        ('159.0.8154.113-1', {}, 4),
        ('159.0.8154.113-6', {}, 5),
        # Срочная починка 113-6: новых ключей она не знает.
        ('159.0.8154.113-7', {}, 5),
        ('160.0.8195.45-1', {}, DEVICE_TABLE),
        ('160.0.8195.45-1', {'device_table': 5}, 5),
        ('159.0.8154.59-7', {'device_table': 1}, 1),
        ('159.0.8154.59-7', {'fingerprint_platform': FingerprintPlatform.WINDOWS}, 4),
        ('159.0.8154.59-7', {'browser': BrowserKind.CHROME}, DEVICE_TABLE),
        ('160.0.8195.45-1', {'device': 'host'}, DEVICE_TABLE),
    ],
)
def test_started_real_mac_stays_real(host_mac: Callable, abs_version: str, fields: dict, table: int):
    """Профиль, который старый abs показал настоящим Маком, остаётся им и после обновления abs."""
    host_mac(abs_version=abs_version)
    profile = Profile(**({'name': 'Shop', 'browser': BrowserKind.ABS} | fields))
    assert ChromeSetup(Settings()).determine_device_table(profile) == table


@pytest.mark.parametrize(('abs_version', 'table', 'old_revision', 'new_revision'), [
    ('159.0.8154.113-6', 4, None, 2),
    ('159.0.8154.113-7', 4, None, 2),
    ('160.0.8195.45-1', 4, None, 3),
    ('160.0.8195.45-1', 5, 2, 3),
])
def test_update_of_abs_keeps_pictures(
    tmp_path: Path,
    host_mac: Callable,
    abs_version: str,
    table: int,
    old_revision: int | None,
    new_revision: int,
):
    """Сайт узнаёт профиль по картинке canvas: новая сборка abs меняет её только вместе с новым отпечатком."""
    host_mac(abs_version=abs_version)
    store = Store(tmp_path / 'data')
    store.load()
    profile = store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, seed=7, device_table=table))
    browser_path = store.determine_browser_path(profile)
    browser_path.mkdir(parents=True)
    (browser_path / 'Last Version').touch()
    seen = store.mark_started(profile_id=profile.profile_id, device_table=table, headless=False, has_proxy=False)
    renewed = store.renew_fingerprint(profile_id=profile.profile_id, seed=8)
    brought_back = store.bring_fingerprint_back(profile.profile_id)
    revisions = [
        ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, shown)).get('revision')
        for shown in (seen, renewed, brought_back)
    ]
    assert revisions == [old_revision, new_revision, old_revision]


@pytest.mark.parametrize('platform', [None, FingerprintPlatform.WINDOWS, FingerprintPlatform.LINUX])
def test_started_profile_outlives_abs_159(tmp_path: Path, host_mac: Callable, platform: FingerprintPlatform | None):
    """Профиль, который уже видели на ABS 113-6, на ABS 160 отвечает так же. Новый и ни разу не открытый получают ревизию 3."""
    host_mac(abs_version='159.0.8154.113-6')
    store = Store(tmp_path / 'data')
    store.load()
    fields = {'browser': BrowserKind.ABS, 'fingerprint_platform': platform}
    started, unseen = (store.save_profile(Profile(name=name, seed=7, **fields)) for name in ('Shop', 'Later'))
    setup = ChromeSetup(Settings())
    shown = setup.generate_fingerprint(make_plan(tmp_path, started))
    started = store.mark_started(
        profile_id=started.profile_id,
        device_table=setup.determine_device_table(started),
        headless=False,
        has_proxy=False,
    )

    host_mac(abs_version='160.0.8195.99-1')
    setup = ChromeSetup(Settings())
    fingerprints = [
        setup.generate_fingerprint(make_plan(tmp_path, profile))
        for profile in (started, unseen, Profile(name='New', seed=8, **fields))
    ]
    # Номер Chrome для Linux меняется вместе с браузером.
    shown.pop('brand_version', None)
    assert fingerprints[0] == shown
    assert [fingerprint['revision'] for fingerprint in fingerprints] == [2, 3, 3]


def test_old_abs_gets_no_revision(tmp_path: Path, host_mac: Callable):
    """Старый abs рисует по-старому: ключ не пишется, и первый запуск это запоминает."""
    host_mac(abs_version='159.0.8154.113-5')
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS))
    assert 'revision' not in ChromeSetup(Settings()).generate_fingerprint(plan)


def test_abs_small_screen_takes_fitting_window(tmp_path: Path):
    """Свой экран 1366×768 оставляет из размеров окон только 1280×720, и так на каждом запуске."""
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        fingerprint_config={'screen_width': 1366, 'screen_height': 768},
    )
    write_browser_files(tmp_path, 'Last Version', 'Default/Preferences')
    assert make_plan(tmp_path, profile).window == (1280, 720)


@pytest.mark.parametrize(('version', 'color', 'own_keys', 'expected'), [
    ((160, 0, 8195, 85), 'teal', {}, {'profile_name': 'Shop 17', 'profile_color': '#1d8a8a'}),
    ((160, 0, 8195, 85), 'none', {}, {'profile_name': 'Shop 17'}),
    ((160, 0, 8195, 85), 'teal', {'profile_name': None}, {'profile_name': None, 'profile_color': '#1d8a8a'}),
    ((159, 0, 8154, 113, 6), 'teal', {}, {}),
])
def test_abs_shows_name_and_color(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    version: tuple[int, ...],
    color: str,
    own_keys: dict,
    expected: dict,
):
    """Имя и цвет профиля в окне ABS видит человек. Отпечаток, который показывает приложение, о них не говорит."""
    monkeypatch.setattr(ChromeSetup, '_find_abs_version', lambda _: version)
    profile = Profile(name='Shop 17', browser=BrowserKind.ABS, color=color, fingerprint_config=own_keys)
    plan = make_plan(tmp_path, profile)
    setup = ChromeSetup(Settings())
    setup.write_fingerprint(plan)
    written = json.loads((plan.user_data_dir / 'fingerprint.json').read_text(encoding='utf-8'))
    assert {key: value for key, value in written.items() if key.startswith('profile_')} == expected
    assert setup.generate_fingerprint(plan).keys() & {'profile_name', 'profile_color'} == own_keys.keys()


def test_fingerprint_config_keys_normalized():
    """Ключи конфига принимаются в любом виде ключа abs, неизвестный ключ — ошибка."""
    config = ChromeSetup.parse_fingerprint_config({'Fingerprint-Device-Memory': 8, 'webgl-extensions': ['-A']})
    assert config == {'device_memory': 8, 'webgl_extensions': ['-A']}
    with pytest.raises(FingerprintConfigError):
        ChromeSetup.parse_fingerprint_config({'user_agent': 'Mozilla/5.0'})


def test_bound_keys_only_when_asked(tmp_path: Path):
    """Входы привязываются к профилю, только если это включили: такие cookies не живут вне браузера."""
    config = ChromeSetup.parse_fingerprint_config({'Bound-Keys': True})
    bound = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config=config)
    default = Profile(name='Shop', browser=BrowserKind.ABS)
    setup = ChromeSetup(Settings())
    assert setup.generate_fingerprint(make_plan(tmp_path, bound))['bound_keys'] is True
    assert 'bound_keys' not in setup.generate_fingerprint(make_plan(tmp_path, default))


@pytest.mark.parametrize(
    ('config', 'message'),
    [
        ({'platform': 'windws'}, 'Unknown platform "windws", use windows, macos or linux'),
        ({'platform': False}, 'Unknown platform "False"'),
        ({'screen_scale': float('nan')}, 'ABS has no fingerprint key "screen_scale"'),
        ({'hardware_concurrency': float('nan')}, '"hardware_concurrency" is not valid JSON'),
        ({'media_devices': {'audioinput': ['\ud83d']}}, '"media_devices" is not valid JSON'),
        ({'fonts': {'Arial'}}, '"fonts" is not valid JSON'),
    ],
)
def test_keys_that_stop_abs_refused(config: dict, message: str):
    """С неизвестной ОС или с файлом не в JSON новый abs не запускается: такие ключи не сохраняются."""
    with pytest.raises(FingerprintConfigError, match=re.escape(message)):
        ChromeSetup.parse_fingerprint_config(config)


@pytest.mark.parametrize(
    ('config', 'reason'),
    [
        ({'platform': 'windws'}, 'unknown platform "windws", use windows, macos or linux'),
        ({'Fingerprint-Platform': 'windws', 'seed': 0}, 'unknown platform "windws"'),
        ({'device_memory': float('nan')}, '"device_memory" is not valid JSON'),
    ],
)
def test_keys_edited_by_hand_checked(config: dict, reason: str):
    """Ключ, который вписали прямо в profile.json, не даёт запустить abs любой версии, другим браузерам он не мешает."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config=config)
    with pytest.raises(FingerprintConfigError, match=re.escape(f'ABS did not take the identity of this profile: {reason}')):
        ChromeSetup.check_identity(profile)
    ChromeSetup.check_identity(profile.model_copy(update={'browser': BrowserKind.CHROME}))
    ChromeSetup.check_identity(profile.model_copy(update={'fingerprint_config': {'device_memory': 'much'}}))


@pytest.mark.parametrize('name', ['Windows', 'win', 'macos', 'mac', 'LINUX', 'host', '', None])
def test_platform_names_of_abs_kept(name: str | None):
    """Имена ОС, которые abs понимает, проходят как есть."""
    assert ChromeSetup.parse_fingerprint_config({'platform': name}) == {'platform': name}


@pytest.mark.parametrize(
    ('system', 'browser', 'platform', 'abs_version', 'is_switched_off'),
    [
        ('win32', BrowserKind.ABS, FingerprintPlatform.LINUX, '159.0.8154.113-6', True),
        ('win32', BrowserKind.ABS, FingerprintPlatform.MACOS, '159.0.8154.113-7', True),
        ('win32', BrowserKind.ABS, FingerprintPlatform.LINUX, '160.0.8195.45-1', False),
        ('win32', BrowserKind.ABS, FingerprintPlatform.WINDOWS, '159.0.8154.113-6', False),
        ('win32', BrowserKind.CHROME, None, '159.0.8154.113-6', False),
        ('linux', BrowserKind.ABS, FingerprintPlatform.WINDOWS, '159.0.8154.113-6', False),
    ],
)
def test_playready_only_for_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    system: str,
    browser: BrowserKind,
    platform: FingerprintPlatform | None,
    abs_version: str,
    is_switched_off: bool,
):
    """PlayReady в Chrome есть только на Windows, а старый abs на Windows предлагает его и профилям Linux и macOS."""
    profile = Profile(name='Shop', browser=browser, fingerprint_seed=5, fingerprint_platform=platform)
    host_mac(abs_version=abs_version)
    plan = make_plan(tmp_path, profile)
    monkeypatch.setattr(sys, 'platform', system)
    features = ChromeSetup(Settings()).determine_disabled_features(plan, field_trials=[])
    assert ('HardwareSecureDecryption' in features) is is_switched_off


@pytest.mark.parametrize(
    ('system', 'browser', 'platform', 'is_switched_off'),
    [
        ('linux', BrowserKind.ABS, FingerprintPlatform.MACOS, True),
        ('linux', BrowserKind.ABS, FingerprintPlatform.WINDOWS, False),
        ('linux', BrowserKind.ABS, FingerprintPlatform.LINUX, False),
        ('linux', BrowserKind.CHROME, None, False),
        ('win32', BrowserKind.ABS, FingerprintPlatform.MACOS, False),
        ('darwin', BrowserKind.ABS, FingerprintPlatform.MACOS, False),
    ],
)
def test_hinting_off_for_macos_on_linux(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_mac: Callable,
    system: str,
    browser: BrowserKind,
    platform: FingerprintPlatform | None,
    is_switched_off: bool,
):
    """Chrome 160 на Linux подгоняет буквы к пикселям и при масштабе 2, а macOS этого не делает."""
    profile = Profile(name='Shop', browser=browser, fingerprint_seed=5, fingerprint_platform=platform)
    host_mac(abs_version='160.0.8195.45-1')
    plan = make_plan(tmp_path, profile)
    monkeypatch.setattr(sys, 'platform', system)
    features = ChromeSetup(Settings()).determine_disabled_features(plan, field_trials=[])
    assert ('SlightHintingWithSubpixelPositioning' in features) is is_switched_off


def test_default_disable_features_read_from_patchright():
    """Список --disable-features patchright читается из его бандла, MediaRouter в нём нет."""
    switch = ChromeSetup.determine_default_disable_features()
    assert switch.startswith('--disable-features=')
    assert 'MediaRouter' not in switch


@pytest.mark.parametrize(('screen', 'scale', 'expected'), [
    (None, None, '1920x1080x24'),
    ((3440, 1440), None, '3440x1440x24'),
    ((1536, 960), 1.25, '1920x1200x24'),
    ((1707, 1067), 1.5, '2560x1600x24'),
    # Поля «Extra» пишет человек: число текстом не должно ронять запуск.
    ((1536, 960), '1.25', '1536x960x24'),
])
def test_virtual_screen_is_claimed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, screen: tuple[int, int] | None, scale: float | str | None, expected: str,
):
    """Страница в полном экране узнаёт размер дисплея: он равен экрану, который заявляет abs, в точках устройства."""
    plan = make_plan(tmp_path, Profile(name='Shop'))._replace(screen=screen)
    fingerprint = {'force_device_scale_factor': scale} if scale else {}
    monkeypatch.setattr(ChromeSetup, 'generate_fingerprint', lambda *_: fingerprint)
    assert ChromeSetup(Settings()).determine_virtual_screen(plan) == expected


@pytest.mark.parametrize(('platform', 'env', 'headless', 'expected'), [
    ('linux', {}, False, 'virtual'),
    ('linux', {}, True, True),
    ('linux', {'DISPLAY': ':0'}, False, False),
    ('linux', {'WAYLAND_DISPLAY': 'wayland-0'}, False, False),
    ('linux', {'DISPLAY': ':0'}, 'virtual', 'virtual'),
    ('darwin', {}, False, False),
    ('win32', {}, False, False),
])
def test_window_without_display_is_virtual(
    monkeypatch: pytest.MonkeyPatch, platform: str, env: dict[str, str], headless: bool | str, expected: bool | str,
):
    """На сервере без дисплея окно открывается на своём Xvfb, а дисплей человека остаётся как есть."""
    for name in ('DISPLAY', 'WAYLAND_DISPLAY'):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, 'platform', platform)
    assert VirtualDisplay.determine_mode(headless) == expected


@pytest.mark.skipif(sys.platform == 'win32', reason='The stand-in for Xvfb is a shell script')
@pytest.mark.parametrize(('script', 'name'), [
    ('echo 300; exec sleep 30', ':300'),
    # На :300 уже работает чужой сервер: Xvfb отказывает, и профиль берёт другой номер.
    ('[ "$1" = :300 ] && exit 1; echo 400; exec sleep 30', ':400'),
    ('exit 1', None),
])
async def test_xvfb_picks_display(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, name: str | None):
    """Профиль берёт свободный дисплей от :100, а :0 и :1 оставляет рабочему столу и VNC."""
    assert min(DISPLAY_NUMBERS) == 100
    monkeypatch.setattr('antidetect.display.random.sample', lambda *_, **__: [300, 400])
    xvfb_path = tmp_path / 'Xvfb'
    xvfb_path.write_text(f'#!/bin/sh\n{script}\n')
    xvfb_path.chmod(0o755)
    monkeypatch.setattr(sys, 'platform', 'linux')
    monkeypatch.setattr('antidetect.display.shutil.which', lambda _: str(xvfb_path))
    display = VirtualDisplay('1920x1080x24')
    if name:
        assert await display.start() == name
        display.stop()
    else:
        with pytest.raises(VirtualDisplayError, match='Xvfb did not start'):
            await display.start()
    assert display.process is None


def test_chrome_found_in_local_app_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Chrome, поставленный без прав администратора, лежит в LOCALAPPDATA и тоже находится."""
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr('antidetect.browser.CHROME_PATHS_BY_PLATFORM', CHROME_PATHS_BY_PLATFORM)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'AppData'))
    # На Маке обратный слеш — обычный символ имени: путь Windows там — один файл в tmp_path.
    chrome_path = Path(f'{tmp_path / "AppData"}\\Google\\Chrome\\Application\\chrome.exe')
    chrome_path.parent.mkdir(parents=True, exist_ok=True)
    chrome_path.touch()
    assert ChromeSetup(Settings()).find_chrome_path() == str(chrome_path)


@pytest.mark.parametrize(
    ('settings', 'target', 'chrome_path', 'window_browser', 'script_browser'),
    [
        (Settings(), 'macos-arm64', '/opt/chrome', 'abs', 'chrome'),
        (Settings(), 'macos-arm64', None, 'abs', 'chromium'),
        (Settings(default_browser='abs'), 'macos-arm64', '/opt/chrome', 'abs', 'abs'),
        (Settings(is_browser_chosen=True), 'macos-arm64', '/opt/chrome', 'chrome', 'chrome'),
        (Settings(default_browser='chromium'), 'macos-arm64', '/opt/chrome', 'chromium', 'chromium'),
        (Settings(default_browser='chromium'), 'macos-arm64', None, 'abs', 'chromium'),
        (Settings(), None, '/opt/chrome', 'chrome', 'chrome'),
        (Settings(), None, None, 'chromium', 'chromium'),
        (Settings(default_browser='abs'), None, '/opt/chrome', 'chrome', 'chrome'),
        (Settings(default_browser='abs', abs_path='/opt/abs'), None, '/opt/chrome', 'abs', 'abs'),
    ],
)
def test_default_browser_without_abs(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    target: str | None,
    chrome_path: str | None,
    window_browser: str,
    script_browser: str,
):
    """abs не скачан: окно предлагает его и скачает само, скрипт получает то, что есть, выбор человека сильнее."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda self: target)
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda self: chrome_path)
    setup = ChromeSetup(settings)
    assert setup.determine_default_browser(can_download=True) == window_browser
    assert setup.determine_default_browser() == script_browser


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


@pytest.mark.parametrize(
    ('browser', 'browser_proxy', 'rule'),
    [
        (BrowserKind.CHROME, 'http://proxy.example:3128', 'MAP * ~NOTFOUND , EXCLUDE proxy.example'),
        (BrowserKind.CHROMIUM, 'socks5://[::1]:1080', 'MAP * ~NOTFOUND , EXCLUDE [::1]'),
        (BrowserKind.CHROME, None, None),
        (BrowserKind.ABS, 'socks5://127.0.0.1:1080', None),
    ],
)
def test_names_not_resolved_past_proxy(tmp_path: Path, browser: BrowserKind, browser_proxy: str | None, rule: str | None):
    """WebRTC в Chrome резолвит turn:ИМЯ мимо прокси: за прокси Chrome и Chromium имён не ищут, abs и так."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), browser_proxy=browser_proxy)
    args = ChromeSetup(Settings()).generate_args(plan)
    rules = [arg for arg in args if arg.startswith('--host-resolver-rules')]
    assert rules == ([f'--host-resolver-rules={rule}'] if rule else [])


@pytest.mark.parametrize(
    ('browser', 'browser_proxy', 'bypass'),
    [
        (BrowserKind.CHROME, 'http://proxy.example:3128', '127.0.0.1,0.0.0.0,[::],[::ffff:0:0]'),
        (BrowserKind.CHROMIUM, 'socks5://[2001:db8::1]:1080', '127.0.0.1,0.0.0.0,[::],[::ffff:0:0]'),
        (BrowserKind.CHROME, 'socks5://127.0.0.1:53211', None),
        (BrowserKind.ABS, 'socks5://proxy.example:1080', None),
    ],
)
def test_own_computer_asked_past_proxy(tmp_path: Path, browser: BrowserKind, browser_proxy: str, bypass: str | None):
    """
    Адрес 127.0.0.1 Chrome не отдаёт прокси, а правило резолвера сразу отвечает ошибкой, как закрытый порт. За
    ретранслятором правило пускает на 127.0.0.1, там отвечает он сам, а у abs правила нет.
    """
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), browser_proxy=browser_proxy)
    assert ChromeSetup(Settings()).generate_options(plan)['proxy'].get('bypass') == bypass


@pytest.mark.parametrize(
    ('platform', 'features'),
    [
        (FingerprintPlatform.WINDOWS, ['BarcodeDetector']),
        (FingerprintPlatform.LINUX, ['BarcodeDetector', 'PlatformAudioEncoder', 'WebBluetooth', 'WebShare']),
        (FingerprintPlatform.MACOS, []),
    ],
)
def test_mac_only_features_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: FingerprintPlatform, features: list[str]):
    """BarcodeDetector и другие API, которые Chrome даёт только на macOS, выключены у личности другой ОС."""
    monkeypatch.setattr('sys.platform', 'darwin')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform)
    plan = make_plan(tmp_path, profile, browser_proxy=None)
    switches = [arg for arg in ChromeSetup(Settings()).generate_args(plan) if arg.startswith('--disable-features')]
    assert switches == [f'--disable-features={",".join([UPTIME_FEATURE, *features])}']


def test_abs_audio_without_noise(tmp_path: Path):
    """Шум аудио выключен: страница ловит его по константе 0.5. Свой ключ профиля важнее."""
    setup = ChromeSetup(Settings())
    default_plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS))
    own = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config={'disable_spoofing': 'canvas'})
    assert setup.generate_fingerprint(default_plan)['disable_spoofing'] == 'audio'
    assert setup.generate_fingerprint(make_plan(tmp_path, own))['disable_spoofing'] == 'canvas'


OLD_ABS = '159.0.8154.59-7'
NEW_ABS = '159.0.8154.113-1'
GPU_AUDIO = 'OnDeviceModelGpuAudioInput'
CPU_AUDIO = 'OnDeviceModelCpuAudioInput'


@pytest.mark.parametrize('platform', [None, *FingerprintPlatform])
@pytest.mark.parametrize(
    ('own_keys', 'features'),
    [
        ({}, ['DnsOverHttpsUpgrade', 'NetworkTimeServiceQuerying', 'FencedFrames']),
        (
            {'disable_spoofing': 'canvas, Clock'},
            [UPTIME_FEATURE, 'DnsOverHttpsUpgrade', 'NetworkTimeServiceQuerying', 'FencedFrames'],
        ),
    ],
)
def test_native_identity_needs_no_switches(
    tmp_path: Path,
    host_mac: Callable,
    platform: FingerprintPlatform | None,
    own_keys: dict,
    features: list[str],
):
    """Новый abs сам прячет uptime, кеш шейдеров и API macOS: лишний свитч только отличал бы его от Chrome."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform, fingerprint_config=own_keys)
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile))
    assert [arg for arg in args if arg.startswith('--disable-features')] == [f'--disable-features={",".join(features)}']
    assert not any(arg.startswith(('--blink-settings', '--disable-metal', '--disable_accelerated')) for arg in args)


def test_no_empty_feature_switch(tmp_path: Path, host_mac: Callable):
    """Без прокси и исследований новому abs нечего включать и выключать, и пустых ключей нет."""
    host_mac(abs_version='162.0.8300.5-1')
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.LINUX,
        device='linux-uhd-620',
    )
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile, browser_proxy=None))
    assert not any(arg.startswith(('--disable-features', '--enable-features')) for arg in args)


@pytest.mark.parametrize(
    ('browser', 'own_keys'),
    [(BrowserKind.ABS, {'seed': 'off'}), (BrowserKind.CHROME, {}), (BrowserKind.CHROMIUM, {})],
)
def test_switches_stay_without_identity(tmp_path: Path, host_mac: Callable, browser: BrowserKind, own_keys: dict):
    """Без зерна новый abs — обычный Chromium: uptime и общий кеш шейдеров закрывают свитчи."""
    profile = Profile(name='Shop', browser=browser, fingerprint_config=own_keys)
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile, browser_proxy=None))
    assert f'--disable-features={UPTIME_FEATURE}' in args
    assert '--disable-metal-shader-cache' in args


@pytest.mark.parametrize(('platform', 'is_added'), [('win32', True), ('darwin', False)])
def test_chrome_keeps_rights_of_admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, is_added: bool):
    """От администратора Chrome на Windows перезапускает сам себя, и профиль не открывается: «Target page, context or browser has been closed»."""
    monkeypatch.setattr(sys, 'platform', platform)
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop')))
    assert ('--do-not-de-elevate' in args) is is_added


@pytest.mark.parametrize('platform', [None, FingerprintPlatform.WINDOWS, FingerprintPlatform.LINUX])
def test_native_identity_keeps_values_of_abs(tmp_path: Path, host_mac: Callable, platform: FingerprintPlatform | None):
    """Пределы WebGL по видеокарте, голоса и шум новый abs знает сам, ключи приложения их перебили бы."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform)
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile))
    assert not {'disable_spoofing', 'noise', 'voices', 'webgl_parameters', 'webgl_extensions'} & fingerprint.keys()


@pytest.mark.parametrize(
    ('platform', 'abs_version', 'own_keys', 'expected'),
    [
        (FingerprintPlatform.LINUX, '159.0.8154.113-2', {}, '159.0.8154.112'),
        (FingerprintPlatform.LINUX, '159.0.8154.113', {'brand_version': '159.0.8154.107'}, '159.0.8154.107'),
        (FingerprintPlatform.LINUX, '160.0.8195.45-1', {}, None),
        (FingerprintPlatform.WINDOWS, '159.0.8154.113-2', {}, None),
        (None, '159.0.8154.113-2', {}, None),
    ],
)
def test_chrome_version_of_linux(
    tmp_path: Path,
    host_mac: Callable,
    platform: FingerprintPlatform | None,
    abs_version: str,
    own_keys: dict,
    expected: str | None,
):
    """159.0.8154.113 для Linux Google не выпускала, профиль называет .112. Своя версия профиля важнее."""
    host_mac(abs_version=abs_version)
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform, fingerprint_config=own_keys)
    fingerprint = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile))
    assert fingerprint.get('brand_version') == expected


@pytest.mark.parametrize(
    ('identifier', 'version', 'is_native'),
    [
        ('io.github.maestroofautomation.abs', '159.0.8154.113', True),
        ('io.github.maestroofautomation.abs', '160.0.8200.10', True),
        ('io.github.maestroofautomation.abs', '159.0.8154.59', False),
        ('com.google.Chrome', '160.0.8200.10', False),
        (None, None, False),
    ],
)
def test_own_abs_version_from_its_app(tmp_path: Path, host_mac: Callable, identifier: str | None, version: str | None, is_native: bool):
    """Версию своей сборки говорит Info.plist её abs.app, без него она считается старой."""
    binary_path = tmp_path / 'abs.app' / 'Contents' / 'MacOS' / 'abs'
    binary_path.parent.mkdir(parents=True)
    binary_path.touch()
    if identifier:
        info = plistlib.dumps({'CFBundleIdentifier': identifier, 'CFBundleShortVersionString': version})
        (binary_path.parent.parent / 'Info.plist').write_bytes(info)
    setup = ChromeSetup(Settings(abs_path=str(tmp_path)))
    assert setup.is_identity_native(Profile(name='Shop', browser=BrowserKind.ABS)) is is_native


@pytest.mark.parametrize(
    ('abs_version', 'fields', 'has_noise'),
    [
        (NEW_ABS, {}, False),
        (NEW_ABS, {'device': 'imac-24-m1-8'}, False),
        (NEW_ABS, {'device': 'host'}, True),
        (NEW_ABS, {'device_table': 3}, True),
        (NEW_ABS, {'device': 'host', 'fingerprint_config': {'gpu_renderer': 'ANGLE (Apple, Apple M4, )'}}, False),
        (NEW_ABS, {'fingerprint_platform': FingerprintPlatform.WINDOWS}, True),
        (NEW_ABS, {'fingerprint_config': {'noise': True}}, True),
        (NEW_ABS, {'device': 'host', 'fingerprint_config': {'noise': 'off'}}, False),
        (NEW_ABS, {'device': 'host', 'fingerprint_config': {'disable_spoofing': 'Canvas'}}, False),
        (NEW_ABS, {'device': 'host', 'fingerprint_config': {'seed': 0}}, False),
        (NEW_ABS, {'browser': BrowserKind.CHROME}, False),
        (OLD_ABS, {}, True),
        (OLD_ABS, {'fingerprint_platform': FingerprintPlatform.LINUX}, True),
    ],
)
def test_canvas_noise_by_device(host_mac: Callable, abs_version: str, fields: dict, has_noise: bool):
    """Новый abs не шумит на холсте у профиля с моделью Мака, старый шумит у всех."""
    host_mac(abs_version=abs_version)
    profile = Profile(**({'name': 'Shop', 'browser': BrowserKind.ABS} | fields))
    assert ChromeSetup(Settings()).has_canvas_noise(profile) is has_noise


@pytest.mark.parametrize(
    ('abs_version', 'own_keys', 'names'),
    [(NEW_ABS, {}, []), (NEW_ABS, {'seed': 'off'}, ['Switcher']), (OLD_ABS, {}, ['Switcher'])],
)
def test_new_abs_ignores_proxy_of_extension(
    tmp_path: Path,
    host_mac: Callable,
    abs_version: str,
    own_keys: dict,
    names: list[str],
):
    """Расширение не уводит новый abs и его WebRTC с прокси профиля, предупреждать не о чем."""
    host_mac(abs_version=abs_version)
    (tmp_path / 'manifest.json').write_text(
        '{"name": "Switcher", "version": "1", "manifest_version": 3, "permissions": ["proxy", "privacy"]}',
    )
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config=own_keys)
    plan = make_plan(tmp_path, profile, extension_paths=[str(tmp_path)])
    assert ChromeSetup.list_extensions_with(plan=plan, permission='proxy') == names
    assert ChromeSetup.list_extensions_with(plan=plan, permission='privacy') == names


@pytest.mark.parametrize(
    ('permission', 'names'),
    [
        ('proxy', ['Switcher', 'Any VPN', 'nameless']),
        ('privacy', ['Badger']),
    ],
)
def test_extensions_found_by_permission(tmp_path: Path, permission: str, names: list[str]):
    """Расширения с опасным правом находятся в папке и среди установленных из магазина, и с комментарием в manifest.json тоже: Chrome их грузит. Право privacy по желанию просят менеджеры паролей, оно не считается."""
    common = '"version": "1", "manifest_version": 3'
    folder_path = tmp_path / 'switcher'
    folder_path.mkdir()
    (folder_path / 'manifest.json').write_text(f'{{"name": "Switcher", {common}, "permissions": ["proxy", "storage"]}} // draft')
    store_path = tmp_path / 'Default' / 'Extensions'
    for extension_id, manifest in {
        'anyvpn': f'{{"name": "__MSG_appName__", {common}, "default_locale": "en", "permissions": ["proxy"]}}',
        'nameless': f'{{"name": "__MSG_appName__", {common}, "permissions": ["proxy"]}}',
        'passwords': f'{{"name": "Passwords", {common}, "permissions": ["storage"], "optional_permissions": ["privacy"]}}',
        'badger': f'{{"name": "Badger", {common}, "permissions": ["privacy"]}}',
    }.items():
        version_path = store_path / extension_id / '1.0_0'
        version_path.mkdir(parents=True)
        (version_path / 'manifest.json').write_text(manifest)
    locale_path = store_path / 'anyvpn' / '1.0_0' / '_locales' / 'en'
    locale_path.mkdir(parents=True)
    (locale_path / 'messages.json').write_text('{"appName": {"message": "Any VPN"}}')
    plan = make_plan(tmp_path, Profile(name='Shop'), extension_paths=[str(folder_path)])
    assert ChromeSetup.list_extensions_with(plan=plan, permission=permission) == names


HINTS = ClientHints(
    version='159.0.8154.110',
    system='Windows-11-10.0.26100-SP0',
    user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36',
    metadata={'architecture': 'x86', 'platformVersion': '19.0.0'},
)


@pytest.fixture
def set_windowless(monkeypatch: pytest.MonkeyPatch) -> Callable:
    """Компьютер с браузером, который без окна может показать сайтам экран и подсказки обычного."""

    def set_state(
        system: str, version: str | None = '159.0.8154.110', is_patched: bool = True, client_hints: ClientHints | None = HINTS,
    ):
        monkeypatch.setattr(sys, 'platform', system)
        monkeypatch.setattr(platform, 'machine', lambda: 'arm64')
        monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda *_: version)
        monkeypatch.setattr(DriverPatcher, 'is_installed', lambda: is_patched)
        monkeypatch.setattr(ClientHintsReader, 'find', lambda _: client_hints)
        monkeypatch.setattr(DisplayPicker, '_determine_taskbar_height', lambda _: 48)
        monkeypatch.setattr(HostDevice, 'determine_macos_version', lambda: (27, 3, 0))
        # Вне Windows в sys нет этой функции.
        monkeypatch.setattr(sys, 'getwindowsversion', WindowsVersion, raising=False)
        # На Windows нет os.geteuid.
        monkeypatch.setattr(os, 'geteuid', lambda: 1000, raising=False)

    return set_state


@pytest.mark.parametrize('browser', [BrowserKind.CHROME, BrowserKind.CHROMIUM])
@pytest.mark.parametrize('system', ['win32', 'darwin', 'linux'])
def test_windowless_start_looks_usual(tmp_path: Path, set_windowless: Callable, browser: BrowserKind, system: str):
    """
    Ключ --headless пишет в User-Agent слово HeadlessChrome. На Linux Chrome обходится без него, на
    Маке и в Windows User-Agent и подсказки обычного Chrome идут через драйвер.
    """
    set_windowless(system)
    setup = ChromeSetup(Settings())
    plan = setup.add_headless_display(make_plan(tmp_path, Profile(name='Shop', browser=browser), headless=True))
    options = setup.generate_options(plan)
    is_linux = system == 'linux'
    assert options['headless'] is not is_linux
    assert sum(arg.startswith('--screen-info={') for arg in options['args']) == 1
    assert not any(arg.startswith('--window-size') for arg in options['args'])
    assert ('--ozone-platform=headless' in options['args']) is is_linux
    assert ('--no-startup-window' in options['args']) is is_linux
    assert (f'--user-agent={HINTS.user_agent}' in options['args']) is not is_linux
    assert options.get('user_agent') == (None if is_linux else HINTS.user_agent)
    assert options['env'].get('ANTIDETECT_CLIENT_HINTS') == (None if is_linux else json.dumps(HINTS.metadata))


@pytest.mark.parametrize(('system', 'state'), [
    ('linux', {'version': None}),
    ('linux', {'version': '135.0.7049.42'}),
    ('linux', {'is_patched': False}),
    ('darwin', {'client_hints': None}),
])
def test_windowless_start_of_old_browser(tmp_path: Path, set_windowless: Callable, system: str, state: dict):
    """Chrome до 136 с ключом --screen-info не запускается, а без правок драйвера или подсказок сайты увидели бы пустые значения: старт остаётся прежним, с прежним предупреждением."""
    set_windowless(system, **state)
    setup = ChromeSetup(Settings())
    plan = make_plan(tmp_path, Profile(name='Shop'), headless=True)
    assert setup.add_headless_display(plan) == plan
    assert setup.generate_options(plan)['headless']
    assert 'tells sites that it has no window' in setup.list_warnings(plan)[0]


def test_abs_keeps_own_headless(tmp_path: Path, set_windowless: Callable, host_mac: Callable):
    """abs сам показывает сайтам экран и подсказки обычного Chrome."""
    host_mac()
    set_windowless('darwin')
    plan = make_plan(tmp_path, Profile(name='Shop', browser=BrowserKind.ABS, seed=5), headless=True)
    assert ChromeSetup(Settings()).add_headless_display(plan) == plan


def test_window_with_display_of_computer(tmp_path: Path, set_windowless: Callable):
    """У окна есть настоящий экран."""
    set_windowless('win32')
    plan = make_plan(tmp_path, Profile(name='Shop'))
    assert ChromeSetup(Settings()).add_headless_display(plan) == plan


@pytest.mark.parametrize('system', ['win32', 'darwin', 'linux'])
def test_windowless_window_inside_display(tmp_path: Path, set_windowless: Callable, system: str):
    """Первый размер окна без своего размера в профиле всегда помещается на экран под панелями системы, потом размер помнит Chrome."""
    set_windowless(system)
    setup = ChromeSetup(Settings())
    for seed in range(60):
        plan = setup.add_headless_display(make_plan(tmp_path, Profile(name='Shop', seed=seed), headless=True))
        display = plan.headless_display
        assert plan.window[0] <= display.width
        assert plan.window[1] <= display.height - display.menu_bar_height - display.taskbar_height
    later = make_plan(tmp_path, Profile(name='Shop'), headless=True)._replace(is_first_start=False)
    assert setup.add_headless_display(later).window is None
    own = make_plan(tmp_path, Profile(name='Shop', window_width=1100, window_height=700), headless=True)
    assert setup.add_headless_display(own).window == (1100, 700)


@pytest.mark.parametrize(('system', 'origin'), [('win32', (10, 10)), ('linux', (10, 10)), ('darwin', (22, 52))])
def test_windowless_window_place(tmp_path: Path, set_windowless: Callable, system: str, origin: tuple[int, int]):
    """Размер и место лежат в настройках браузера, как у профиля с окном: с ключом --window-size и popup сайта открывался бы во весь размер."""
    set_windowless(system)
    profile = Profile(name='Shop', window_width=1200, window_height=800)
    plan = ChromeSetup(Settings()).add_headless_display(make_plan(tmp_path, profile, headless=True))
    placement = write_placement(plan._replace(headless_display=plan.headless_display._replace(menu_bar_height=30)))
    assert (placement['left'], placement['top']) == origin
    assert (placement['right'] - placement['left'], placement['bottom'] - placement['top']) == (1200, 800)


def test_display_in_physical_pixels():
    """--screen-info считает экран и панели в точках монитора, а не страницы."""
    display = HeadlessDisplay(width=1680, height=1050, scale=2.0, menu_bar_height=30, taskbar_height=80)
    assert ChromeSetup._generate_screen_info(display) == (
        '--screen-info={3360x2100 devicePixelRatio=2 workAreaTop=60 workAreaBottom=160}'
    )


@pytest.mark.parametrize(('system', 'version', 'browser', 'is_hidden'), [
    ('linux', '159.0.8154.110', BrowserKind.CHROME, True),
    ('linux', '156.0.8078.4', BrowserKind.CHROMIUM, True),
    ('linux', '135.0.7049.42', BrowserKind.CHROME, False),
    ('linux', None, BrowserKind.CHROME, False),
    ('darwin', '159.0.8154.110', BrowserKind.CHROME, False),
    ('win32', '159.0.8154.110', BrowserKind.CHROMIUM, False),
])
def test_missing_window_hidden(set_windowless: Callable, system: str, version: str | None, browser: BrowserKind, is_hidden: bool):
    """Без окна сайты не отличают от обычного только Chrome на Linux."""
    set_windowless(system, version=version)
    assert ChromeSetup(Settings()).is_headless_hidden(Profile(name='Shop', browser=browser)) is is_hidden


@pytest.mark.parametrize(('system', 'words'), [('linux', []), ('darwin', ['can still notice']), ('win32', ['can still notice'])])
def test_warning_after_hints(tmp_path: Path, set_windowless: Callable, system: str, words: list[str]):
    """На Маке и в Windows остаются редкие следы: запрос при уходе со страницы несёт пустые подсказки."""
    set_windowless(system)
    setup = ChromeSetup(Settings())
    plan = make_plan(tmp_path, Profile(name='Shop'), browser_proxy=None, headless=True)
    warnings = setup.list_warnings(setup.add_headless_display(plan))
    assert len(warnings) == len(words)
    assert all(word in warning for word, warning in zip(words, warnings, strict=True))


@pytest.mark.parametrize(('browser', 'headless', 'browser_proxy', 'words'), [
    (BrowserKind.CHROME, True, None, ['no window']),
    (BrowserKind.CHROMIUM, True, 'http://127.0.0.1:1', ['no window', 'Switcher can change the proxy', 'Switcher can let WebRTC past the proxy: sites may see the real IP. Take it out of the profile']),
    (BrowserKind.CHROME, False, None, []),
    (BrowserKind.ABS, True, None, []),
])
def test_warnings_name_what_sites_notice(
    tmp_path: Path, browser: BrowserKind, headless: bool, browser_proxy: str | None, words: list[str],
):
    """Chrome и Chromium без окна говорят об этом сайтам, abs нет, а расширение опасно только за прокси."""
    (tmp_path / 'manifest.json').write_text(
        '{"name": "Switcher", "version": "1", "manifest_version": 3, "permissions": ["proxy", "privacy"]}',
    )
    plan = make_plan(
        tmp_path,
        Profile(name='Shop', browser=browser),
        browser_proxy=browser_proxy,
        headless=headless,
        extension_paths=[str(tmp_path)],
    )
    warnings = ChromeSetup(Settings()).list_warnings(plan)
    assert len(warnings) == len(words)
    assert all(word in warning for word, warning in zip(words, warnings, strict=True))


def make_windows_fingerprint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, geo_language: str | None = None, **fields) -> dict:
    """Ключи личности Windows на Маке."""
    monkeypatch.setattr(sys, 'platform', 'darwin')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=FingerprintPlatform.WINDOWS, language=geo_language, **fields)

    return ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile))


@pytest.mark.parametrize(
    ('language', 'first', 'count'),
    [
        ('en-US', 'Microsoft David - English (United States)', 3),
        ('de-DE', 'Microsoft Hedda - German (Germany)', 6),
        ('de-AT', 'Microsoft Hedda - German (Germany)', 6),
        ('uk-UA', 'Microsoft David - English (United States)', 3),
    ],
)
def test_windows_voices_follow_language(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, first: str, count: int):
    """Голоса Windows есть на языке профиля и английские, голос по умолчанию стоит первым."""
    voices = make_windows_fingerprint(tmp_path, monkeypatch, geo_language=language, seed=5)['voices']
    assert voices[0]['name'] == first
    assert len(voices) == count
    assert [voice['default'] for voice in voices] == [True] + [False] * (count - 1)


@pytest.mark.parametrize(
    ('language', 'names'),
    [
        ('ru-RU', ['Irina', 'Mark', 'Zira', 'David', 'Pavel']),
        ('de-DE', ['Hedda', 'Katja', 'Stefan', 'David', 'Mark', 'Zira']),
        ('en-US', ['David', 'Mark', 'Zira']),
    ],
)
def test_windows_voices_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, names: list[str]):
    """Порядок как в Chrome на Windows: список по языку, голос по умолчанию меняется местом с первым."""
    voices = make_windows_fingerprint(tmp_path, monkeypatch, geo_language=language, seed=5)['voices']
    assert [voice['name'].split(' ')[1] for voice in voices] == names


@pytest.mark.parametrize(
    ('language', 'microphone', 'speakers'),
    [
        ('de-AT', 'Mikrofon (High Definition Audio-Gerät)', 'Lautsprecher (High Definition Audio-Gerät)'),
        ('ko-KR', '마이크(High Definition Audio 장치)', '스피커(High Definition Audio 장치)'),
        ('es-MX', 'Microphone (High Definition Audio Device)', 'Speakers (High Definition Audio Device)'),
        ('uk-UA', 'Microphone (High Definition Audio Device)', 'Speakers (High Definition Audio Device)'),
        ('en-GB', 'Microphone (High Definition Audio Device)', 'Speakers (High Definition Audio Device)'),
    ],
)
def test_windows_devices_named_in_language(
    tmp_path: Path,
    host_mac: Callable,
    language: str,
    microphone: str,
    speakers: str,
):
    """Windows называет микрофон и динамики на своём языке, языка без проверенных слов это не касается."""
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
        seed=find_audio_seed('Microphone (High Definition Audio Device)'),
        language=language,
    )
    names = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile))['media_devices']
    assert (names['audioinput'], names['audiooutput']) == ([microphone], [speakers])
    host_mac(abs_version=OLD_ABS)
    names = ChromeSetup(Settings()).generate_fingerprint(make_plan(tmp_path, profile))['media_devices']
    assert names['audioinput'] == ['Microphone (High Definition Audio Device)']


def find_audio_seed(microphone: str) -> int:
    """Зерно, которому выпадает микрофон с таким именем."""
    catalog = DeviceCatalog()
    for seed in range(1, 1000):
        profile = Profile(name='Shop', seed=seed, device='windows-rtx-3060')
        keys = catalog.generate_system_keys(profile=profile, platform=FingerprintPlatform.WINDOWS, headless=False)
        if keys['media_devices']['audioinput'] == [microphone]:
            return seed

    raise AssertionError(f'Нет зерна для {microphone}')


def test_every_audio_name_translated():
    """У каждого языка есть слова для всех имён из таблицы, имя Realtek не переводится."""
    identity = WindowsIdentity()
    for language in identity.tables['audio_names']:
        for names in MEDIA_NAMES_BY_FORM[FingerprintPlatform.WINDOWS].values():
            for microphone, speakers in names.audio:
                translated = identity.translate_media_names(
                    media_names={'audioinput': [microphone], 'audiooutput': [speakers], 'videoinput': ['Camera']},
                    language=language,
                )
                assert translated['videoinput'] == ['Camera']
                assert 'Speakers' not in translated['audiooutput'][0]
                assert 'Array' not in translated['audioinput'][0]
                assert 'Device' not in translated['audioinput'][0]
                assert ('Realtek(R) Audio)' in microphone) == ('Realtek(R) Audio)' in translated['audioinput'][0])


def test_windows_webgl_like_d3d11(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Пределы WebGL у личности Windows — как у ANGLE на D3D11, без расширений, которых там нет."""
    fingerprint = make_windows_fingerprint(tmp_path, monkeypatch, seed=5)
    assert 'MAX_VERTEX_UNIFORM_VECTORS=4095' in fingerprint['webgl_parameters'].split(',')
    assert '-WEBGL_render_shared_exponent' in fingerprint['webgl_extensions']


@pytest.mark.parametrize(('version', 'has_fonts'), [('159.0.8154.59-6', False), ('159.0.8154.59-7', True)])
def test_windows_fonts_only_for_abs_with_faces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str, has_fonts: bool):
    """Список шрифтов уходит только в abs, где есть его начертания (Abs UI Sans): старая сборка потеряла бы Segoe UI."""
    build = AbsBuild(version=version, path=tmp_path, binary_path=tmp_path / 'abs')
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: build)
    fingerprint = make_windows_fingerprint(tmp_path, monkeypatch, seed=5)
    assert ('font_aliases' in fingerprint) == has_fonts
    if has_fonts:
        assert fingerprint['font_aliases']['Marlett'] == 'Skia'


def test_office_fonts_differ_by_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Шрифты Office есть у части новых профилей и ни у одного старого, а Cascadia Code — только у Windows 11."""
    build = AbsBuild(version='159.0.8154.59-7', path=tmp_path, binary_path=tmp_path / 'abs')
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: build)
    new = [make_windows_fingerprint(tmp_path, monkeypatch, seed=seed) for seed in range(1, 41)]
    assert 0 < sum('Century Gothic' in fingerprint['font_aliases'] for fingerprint in new) < len(new)
    assert all(('Cascadia Code' in fingerprint['font_aliases']) == (fingerprint['platform_version'] != '10.0.0') for fingerprint in new)
    old = [make_windows_fingerprint(tmp_path, monkeypatch, seed=seed, device_table=3) for seed in range(1, 41)]
    assert not any('Century Gothic' in fingerprint['font_aliases'] for fingerprint in old)


@pytest.mark.parametrize(
    ('version', 'present', 'missing'),
    [
        ('10.0.0', set(), {'Sans Serif Collection', 'Cascadia Code', 'SimSun-ExtG'}),
        ('15.0.0', {'Sans Serif Collection', 'Cascadia Code'}, {'SimSun-ExtG'}),
        ('19.0.0', {'Sans Serif Collection', 'Cascadia Code', 'SimSun-ExtG'}, set()),
    ],
)
def test_windows_fonts_follow_version(version: str, present: set[str], missing: set[str]):
    """Тонкие начертания и Sitka есть в любой Windows, новые шрифты — с той версии, что их ставит, языковых пакетов нет."""
    profile = Profile(name='Shop', device='windows-rtx-3060', seed=5)
    fonts = WindowsIdentity().generate_fonts(profile=profile, version=version)
    names = {*fonts['fonts'], *fonts['font_aliases']}
    everywhere = {'Calibri Light', 'Corbel Light', 'Microsoft YaHei Light', 'Sitka Banner', 'Yu Gothic Medium'}
    language_packs = {'Meiryo', 'Batang', 'DengXian', 'PMingLiU', 'Noto Sans SC', 'Aldhabi'}
    assert everywhere | present <= names
    assert not names & (missing | language_packs)


def test_windows_fonts_have_own_faces():
    """У каждого семейства своё начертание, сайты считают разные. Franklin Gothic и есть Franklin Gothic Medium."""
    names_by_target: dict[str, list[str]] = {}
    for table, aliases in WindowsIdentity().tables.items():
        if table.startswith('font_') and table != 'font_families':
            for name, target in aliases.items():
                names_by_target.setdefault(target, []).append(name)

    shared = [names for names in names_by_target.values() if len(names) > 1]
    assert shared == [['Franklin Gothic', 'Franklin Gothic Medium']]


def test_own_identity_keys_win(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Голоса, шрифты и имена камер из ключей профиля важнее вытянутых."""
    own = {'voices': 'none', 'fonts': 'system', 'media_devices': 'real', 'webgl_parameters': 'MAX_SAMPLES=4'}
    fingerprint = make_windows_fingerprint(tmp_path, monkeypatch, seed=5, fingerprint_config=own)
    assert own.items() <= fingerprint.items()


@pytest.mark.parametrize(
    ('profile', 'tier'),
    [
        (Profile(name='Shop', browser=BrowserKind.ABS, device='windows-rtx-3060'), 4),
        (Profile(name='Shop', browser=BrowserKind.ABS, device='windows-iris-xe-i5-1135g7'), 3),
        (Profile(name='Shop', browser=BrowserKind.ABS), None),
        (Profile(name='Shop', browser=BrowserKind.CHROME), None),
    ],
)
def test_cpu_tier_follows_device(
    tmp_path: Path,
    host_mac: Callable,
    profile: Profile,
    tier: int | None,
):
    """navigator.cpuPerformance считается по процессору устройства, на своём железе его ставит сам Chrome."""
    host_mac(abs_version='159.0.8154.59-7')
    if profile.device:
        profile.fingerprint_platform = FingerprintPlatform.WINDOWS
    preferences_path = tmp_path / 'Default' / 'Preferences'
    preferences_path.parent.mkdir()
    preferences_path.write_text('{"cpu_performance_tier_override": 2}', encoding='utf-8')
    ChromeSetup(Settings()).write_preferences(make_plan(tmp_path, profile))
    preferences = json.loads(preferences_path.read_text(encoding='utf-8'))
    assert preferences.get('cpu_performance_tier_override') == tier


@pytest.mark.parametrize('browser', list(BrowserKind))
def test_host_traces_closed_in_every_browser(tmp_path: Path, host_mac: Callable, browser: BrowserKind):
    """Кадр камеры не несёт uptime компьютера, а кеш шейдеров macOS не общий для профилей."""
    host_mac(abs_version='159.0.8154.59-7')
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop', browser=browser)))
    assert any(arg.startswith('--disable-features=') and UPTIME_FEATURE in arg for arg in args)
    assert '--disable-metal-shader-cache' in args


@pytest.mark.parametrize(
    ('platform', 'behavior'),
    [
        (FingerprintPlatform.WINDOWS, ['--blink-settings=editingBehaviorType=1']),
        (FingerprintPlatform.LINUX, ['--blink-settings=editingBehaviorType=2']),
        (FingerprintPlatform.MACOS, []),
        (None, []),
    ],
)
def test_editing_follows_platform(
    tmp_path: Path,
    host_mac: Callable,
    platform: FingerprintPlatform | None,
    behavior: list[str],
):
    """Правый клик выделяет слово только на macOS: у личности Windows или Linux правка текста как на её ОС."""
    host_mac(abs_version='159.0.8154.59-7')
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform)
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile))
    assert [arg for arg in args if arg.startswith('--blink-settings')] == behavior


@pytest.mark.parametrize(
    ('memory_gb', 'platform', 'device', 'own_keys', 'has_class', 'audio'),
    [
        (8, FingerprintPlatform.MACOS, 'host', {}, True, []),
        (8, FingerprintPlatform.MACOS, 'host', {'device_memory': 16}, True, [GPU_AUDIO]),
        (8, FingerprintPlatform.MACOS, 'host', {'seed': 'off'}, False, []),
        (48, FingerprintPlatform.MACOS, 'host', {}, True, [GPU_AUDIO]),
        (48, FingerprintPlatform.MACOS, 'macbook-air-13-m1-8', {}, True, []),
        # У RTX 3060 12 ГБ видеопамяти, у ноутбучной 6, у RTX 4060 и RX 7600 по 8, у GTX 1650 4.
        (8, FingerprintPlatform.WINDOWS, 'windows-rtx-3060', {}, True, [GPU_AUDIO]),
        (8, FingerprintPlatform.WINDOWS, 'windows-rtx-3060', {'device_memory': 8}, True, [GPU_AUDIO]),
        (48, FingerprintPlatform.WINDOWS, 'windows-rtx-3060', {}, False, [CPU_AUDIO]),
        (48, FingerprintPlatform.WINDOWS, 'windows-rtx-4060-laptop-ryzen-7-7840hs', {}, False, [CPU_AUDIO]),
        (48, FingerprintPlatform.WINDOWS, 'windows-rtx-3060-laptop-ryzen-7-5800h', {}, False, []),
        (48, FingerprintPlatform.WINDOWS, 'windows-gtx-1650', {}, False, []),
        (8, FingerprintPlatform.WINDOWS, 'windows-gtx-1650', {'device_memory': 8}, False, []),
        # Встроенная видеокарта берёт память компьютера, с ней Chrome не измеряли.
        (8, FingerprintPlatform.WINDOWS, 'windows-arc-140v-ultra-7-258v', {}, True, []),
        (48, FingerprintPlatform.WINDOWS, 'windows-arc-140v-ultra-7-258v', {}, False, []),
        (8, FingerprintPlatform.LINUX, 'linux-radeon-rx-7600-ryzen-5-5600', {}, True, [GPU_AUDIO]),
        (48, FingerprintPlatform.LINUX, 'linux-radeon-rx-7600-ryzen-5-5600', {}, False, [CPU_AUDIO]),
        (8, FingerprintPlatform.LINUX, 'linux-uhd-620', {'device_memory': 'much'}, False, []),
    ],
)
def test_language_model_follows_device(
    tmp_path: Path,
    host_mac: Callable,
    memory_gb: int,
    platform: FingerprintPlatform,
    device: str | None,
    own_keys: dict,
    has_class: bool,
    audio: list[str],
):
    """LanguageModel.availability() отвечает за показанный компьютер, а звук берёт с видеокартой от 8 ГБ."""
    host_mac(chip='Apple M1', model='MacBook Air 13', cores=8, memory_mb=memory_gb * 1024)
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=platform,
        device=device,
        fingerprint_config=own_keys,
    )
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile))
    assert ('--optimization-guide-performance-class=5' in args) is has_class
    features = find_features(args, '--enable-features=')
    assert [feature for feature in features if feature in (GPU_AUDIO, CPU_AUDIO)] == audio


@pytest.mark.parametrize(
    ('browser', 'abs_version', 'audio'),
    [
        (BrowserKind.ABS, NEW_ABS, [CPU_AUDIO]),
        (BrowserKind.ABS, OLD_ABS, []),
        (BrowserKind.CHROME, NEW_ABS, []),
        (BrowserKind.CHROMIUM, NEW_ABS, []),
    ],
)
def test_audio_model_of_new_abs_only(
    tmp_path: Path,
    host_mac: Callable,
    browser: BrowserKind,
    abs_version: str,
    audio: list[str],
):
    """Звук языковой модели включает только новый abs: Chrome сам смотрит на видеокарту компьютера."""
    host_mac(abs_version=abs_version)
    profile = Profile(
        name='Shop',
        browser=browser,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
    )
    features = find_features(ChromeSetup(Settings()).generate_args(make_plan(tmp_path, profile)), '--enable-features=')
    assert [feature for feature in features if feature in (GPU_AUDIO, CPU_AUDIO)] == audio


@pytest.mark.parametrize('browser', list(BrowserKind))
def test_session_cookies_kept_between_starts(tmp_path: Path, browser: BrowserKind):
    """Chrome удаляет куки без срока жизни при старте, если не продолжает прошлый сеанс: вход на сайт пропадал бы."""
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop', browser=browser)))
    assert '--restore-last-session' in args


@pytest.mark.parametrize('browser', list(BrowserKind))
def test_start_opens_own_chrome_profile(tmp_path: Path, browser: BrowserKind):
    """Человек завёл в окне второй профиль Chrome: следующий запуск всё равно открывает Default, где куки и запрет WebRTC."""
    args = ChromeSetup(Settings()).generate_args(make_plan(tmp_path, Profile(name='Shop', browser=browser)))
    assert '--profile-directory=Default' in args


def test_menu_offers_no_other_chrome_profile(tmp_path: Path):
    """Гостевое окно и второй профиль Chrome не знают запрета WebRTC: сайт увидел бы там настоящий IP. Чужие ключи файла остаются."""
    state_path = tmp_path / 'Local State'
    key = {'encrypted_key': 'RFBBUEkB'}
    state_path.write_text(json.dumps({'os_crypt': key, 'profile': {'last_used': 'Default'}}), encoding='utf-8')
    ChromeSetup(Settings()).write_preferences(make_plan(tmp_path, Profile(name='Shop')))
    state = json.loads(state_path.read_text(encoding='utf-8'))
    assert state['os_crypt'] == key
    assert state['profile'] == {'last_used': 'Default', 'browser_guest_enabled': False, 'add_person_enabled': False}


@pytest.mark.parametrize('state', [None, '{"profile": {"last_us', '{"auth": {"schemes": "basic,digest,ntlm,negotiate"}}'])
def test_site_gets_no_name_of_computer(tmp_path: Path, state: str | None):
    """Сайт со входом NTLM одним запросом узнаёт имя компьютера, общее для всех профилей. Вход выключен с первого запуска, и браузер считается ещё не работавшим."""
    state_path = tmp_path / 'Local State'
    if state:
        state_path.write_text(state, encoding='utf-8')
    plan = make_plan(tmp_path, Profile(name='Shop'))
    ChromeSetup(Settings()).write_preferences(plan)
    assert json.loads(state_path.read_text(encoding='utf-8'))['auth'] == {'schemes': 'basic,digest'}
    assert make_plan(tmp_path, Profile(name='Shop')).is_first_start


def test_last_windows_forgotten_closed_tabs_kept(tmp_path: Path):
    """Окна прошлого сеанса Chrome сам не открывает, вкладки открывает приложение, а «Недавно закрытые» остаются."""
    kept_names = {'Tabs_13442360816869108', 'Apps_13442360816869108'}
    for folder in ('Sessions', 'Sessions_Encrypted'):
        sessions_path = tmp_path / 'Default' / folder
        sessions_path.mkdir(parents=True)
        for name in {*kept_names, 'Session_13442360816705340', 'Session_13442360813255506'}:
            (sessions_path / name).write_bytes(b'SNSS')
    ChromeSetup.forget_windows(make_plan(tmp_path, Profile(name='Shop')))
    for folder in ('Sessions', 'Sessions_Encrypted'):
        assert {path.name for path in (tmp_path / 'Default' / folder).iterdir()} == kept_names


@pytest.mark.parametrize(
    ('platform', 'file_name', 'is_needed'),
    [
        ('linux', None, True),
        ('win32', None, True),
        ('linux', 'Preferences', False),
        ('win32', 'Secure Preferences', False),
        ('darwin', None, False),
    ],
)
def test_startup_setting_once_for_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    file_name: str | None,
    is_needed: bool,
):
    """На Windows и Linux закрытое последнее окно стирает сеансовые куки, пока в Chrome не выбрано «Восстанавливать вкладки»."""
    (tmp_path / 'Default').mkdir()
    (tmp_path / 'Default' / 'Preferences').write_text('{"intl": {}}', encoding='utf-8')
    if file_name:
        (tmp_path / 'Default' / file_name).write_text('{"session": {"restore_on_startup": 1}}', encoding='utf-8')
    monkeypatch.setattr(sys, 'platform', platform)
    assert ChromeSetup.is_startup_setting_needed(tmp_path) is is_needed


def test_driver_leaves_signals_to_app(tmp_path: Path):
    """Ctrl+C: драйвер и приложение закрывали Chrome вдвоём, и второе закрытие убивало его до записи кук."""
    options = ChromeSetup(Settings()).generate_options(make_plan(tmp_path, Profile(name='Shop')))
    assert (options['handle_sigint'], options['handle_sigterm'], options['handle_sighup']) == (False, False, False)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
async def test_exit_waited_after_lock_is_gone(tmp_path: Path):
    """Chrome снимает SingletonLock раньше, чем дописывает куки: ждём сам процесс."""
    lock_path = tmp_path / 'SingletonLock'
    with run_program(f'--user-data-dir={tmp_path.resolve()}') as pid:
        os.symlink(f'{socket.gethostname()}-{pid}', lock_path)
        process = ChromeProcess(tmp_path)
        lock_path.unlink()
        process.exit_timeout_s = 0.1
        await process.wait_exit()
        assert process.is_running()
    await process.wait_exit()
    assert not process.is_running()


def leave_lock(browser_path: Path, pid: int) -> Path:
    """Замок, который поставил браузер этого компьютера."""
    browser_path.mkdir(parents=True, exist_ok=True)
    lock_path = browser_path / 'SingletonLock'
    os.symlink(f'{socket.gethostname()}-{pid}', lock_path)

    return lock_path


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_left_lock_with_process_of_other_browser(tmp_path: Path):
    """
    Браузер убили вместе с компьютером, и номер его процесса достался браузеру другого профиля.
    Chrome по такому замку ждал 20 секунд и убивал чужой браузер.
    """
    browser_path = tmp_path / 'p1'
    with run_program(f'--user-data-dir={tmp_path.resolve()}/p10') as pid:
        lock_path = leave_lock(browser_path, pid)
        process = ChromeProcess(browser_path)
        assert not process.is_running()
        process.take_over_lock('Shop')
        assert not os.path.lexists(lock_path)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_left_lock_of_dead_process(tmp_path: Path):
    """Процесса уже нет, но его номер может взять браузер, который запускают в эту же секунду: замок уходит сразу."""
    with run_program('--user-data-dir') as pid:
        pass
    lock_path = leave_lock(tmp_path / 'p1', pid)
    ChromeProcess(tmp_path / 'p1').take_over_lock('Shop')
    assert not os.path.lexists(lock_path)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_lock_of_running_browser_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт в другой программе. Путь с буквами вне ASCII, а у приложения из Finder нет языка."""
    monkeypatch.setenv('LC_ALL', 'C')
    browser_path = tmp_path / 'Профиль é 1'
    with run_program(f'--user-data-dir={browser_path.resolve()}') as pid:
        lock_path = leave_lock(browser_path, pid)
        process = ChromeProcess(browser_path)
        assert process.is_running()
        process.take_over_lock('Shop')
        assert os.path.lexists(lock_path)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_lock_stays_while_databases_are_open(tmp_path: Path):
    """Браузер запустили руками по другому пути к той же папке: его выдают открытые базы."""
    database_path = tmp_path / 'Default' / 'Extension State'
    database_path.mkdir(parents=True)
    (database_path / 'LOCK').touch()
    with run_program('--user-data-dir=~/link') as pid, open_databases(tmp_path):
        lock_path = leave_lock(tmp_path, pid)
        process = ChromeProcess(tmp_path)
        assert process.is_running()
        with pytest.raises(OpenInProgramError, match='Shop runs in another program'):
            process.take_over_lock('Shop')
        assert os.path.lexists(lock_path)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_lock_stays_with_hidden_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Система не показала командную строку: чей это процесс, неизвестно, и замок остаётся."""
    monkeypatch.setattr(ChromeProcess, '_read_command', Mock(side_effect=PermissionError(errno.EACCES, 'Permission denied')))
    lock_path = leave_lock(tmp_path, os.getpid())
    process = ChromeProcess(tmp_path)
    assert process.is_running()
    process.take_over_lock('Shop')
    assert os.path.lexists(lock_path)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_lock_taken_by_other_start_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Пока приложение разбирает старый замок, другая программа открыла этот профиль: её замок остаётся."""
    lock_path = leave_lock(tmp_path, 2 ** 22 + 7)

    def read_command(pid: int) -> str:
        lock_path.unlink()
        leave_lock(tmp_path, os.getpid())

        return ''

    process = ChromeProcess(tmp_path)
    monkeypatch.setattr(ChromeProcess, '_read_command', staticmethod(read_command))
    process.take_over_lock('Shop')
    assert os.readlink(lock_path).endswith(f'-{os.getpid()}')


@pytest.mark.parametrize(('exit_mark', 'has_crashed'), [
    ('{"user_experience_metrics.stability.exited_cleanly":false,"variations_crash_streak":0}', True),
    ('{"user_experience_metrics.stability.exited_cleanly":true,"variations_crash_streak":0}', False),
    ('{"variations_crash_streak":0}', False),
    ('[]', False),
    ('{"user_exp', False),
    (None, False),
])
def test_crash_mark_of_browser(tmp_path: Path, exit_mark: str | None, has_crashed: bool):
    """Chrome ставит false при запуске и true при выходе. Без понятной отметки браузер считается закрытым."""
    if exit_mark is not None:
        (tmp_path / 'Variations').write_text(exit_mark, encoding='utf-8')
    assert ChromeProcess(tmp_path).has_crashed() is has_crashed


@pytest.mark.skipif(sys.platform != 'win32', reason='Так файлы держит только Windows')
def test_windows_lock_of_running_browser(tmp_path: Path):
    """Профиль открыт в другой программе: Chrome держит lockfile, и удалить его нельзя. После Chrome файла нет."""
    lock_path = tmp_path / 'lockfile'
    with lock_path.open('w'), pytest.raises(OpenInProgramError, match='Shop runs in another program'):
        ChromeProcess(tmp_path).take_over_lock('Shop')
    assert lock_path.exists()
    ChromeProcess(tmp_path).take_over_lock('Shop')
    assert not lock_path.exists()
    ChromeProcess(tmp_path).take_over_lock('Shop')


@pytest.fixture
def container_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Приложение в новом контейнере, а в папке профиля остались старый замок Chrome и файлы его баз."""
    monkeypatch.setattr('antidetect.browser.CONTAINER_MARK_PATHS', (tmp_path,))
    database_path = tmp_path / 'Default' / 'Extension State'
    database_path.mkdir(parents=True)
    (database_path / 'LOCK').touch()
    lock_path = tmp_path / 'SingletonLock'
    os.symlink('fa5f29ff77cc-42', lock_path)
    os.utime(lock_path, (0, 0), follow_symlinks=False)

    return lock_path


@contextlib.contextmanager
def open_databases(browser_path: Path) -> Iterator[None]:
    """Живой Chrome другого контейнера: чужой процесс держит замок базы, как LevelDB."""
    code = 'import fcntl; lock = open(input(), "r+b"); fcntl.lockf(lock, fcntl.LOCK_EX); print(flush=True); input()'
    with subprocess.Popen(
        [sys.executable, '-c', code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as chrome:
        chrome.stdin.write(f'{browser_path}/Default/Extension State/LOCK\n')
        chrome.stdin.flush()
        chrome.stdout.readline()
        yield
        chrome.communicate('\n')


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_lock_of_removed_container_deleted(container_lock: Path):
    """docker rm -f с открытым профилем: у нового контейнера другое имя, и Chrome выходил с кодом 21."""
    process = ChromeProcess(container_lock.parent)
    assert not process.is_running()
    process.take_over_lock('Shop')
    assert not os.path.lexists(container_lock)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_folder_of_live_container_refused(container_lock: Path):
    """Два контейнера на одном томе: пока Chrome первого жив, второй браузер в его папке не откроется."""
    process = ChromeProcess(container_lock.parent)
    with open_databases(container_lock.parent):
        assert process.is_running()
        with pytest.raises(OpenInContainerError, match='docker stop fa5f29ff77cc'):
            process.take_over_lock('Shop')
    assert os.path.lexists(container_lock)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_starting_chrome_of_container_waited(container_lock: Path, monkeypatch: pytest.MonkeyPatch):
    """Chrome соседа только что поставил замок, а базы открывает до 1,6 с: по свежему замку судить рано."""
    os.utime(container_lock, follow_symlinks=False)
    waits_s: list[float] = []
    with contextlib.ExitStack() as stack:

        def open_later(wait_s: float):
            waits_s.append(wait_s)
            stack.enter_context(open_databases(container_lock.parent))

        monkeypatch.setattr('antidetect.browser.sleep', open_later)
        with pytest.raises(OpenInContainerError):
            ChromeProcess(container_lock.parent).take_over_lock('Shop')
    assert 8 < waits_s[0] <= 10
    assert os.path.lexists(container_lock)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_lock_of_other_computer_stays(container_lock: Path):
    """Папка с другого компьютера может быть открыта там."""
    container_lock.unlink()
    os.symlink('MacBook-Pro.local-42', container_lock)
    os.utime(container_lock, (0, 0), follow_symlinks=False)
    ChromeProcess(container_lock.parent).take_over_lock('Shop')
    assert os.path.lexists(container_lock)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_folder_open_under_other_name_refused(container_lock: Path, monkeypatch: pytest.MonkeyPatch):
    """Браузер жив на другом компьютере или у этого Мака сменилось имя: Chrome на macOS молча забрал бы замок."""
    monkeypatch.setattr('antidetect.browser.CONTAINER_MARK_PATHS', ())
    container_lock.unlink()
    os.symlink('MacBook-Pro.local-42', container_lock)
    process = ChromeProcess(container_lock.parent)
    with open_databases(container_lock.parent):
        assert process.is_running()
        with pytest.raises(OpenOnComputerError, match='The computer MacBook-Pro.local has this profile open'):
            process.take_over_lock('Shop')
    assert os.path.lexists(container_lock)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
@pytest.mark.parametrize('has_rights', [True, False])
def test_unknown_locks_refuse_nothing(container_lock: Path, monkeypatch: pytest.MonkeyPatch, has_rights: bool):
    """На сетевом диске Мака замков нет вовсе, а файлы чужого контейнера не открыть: профиль открывается, как и раньше."""
    container_lock.unlink()
    os.symlink('MacBook-Pro.local-42', container_lock)
    os.utime(container_lock, (0, 0), follow_symlinks=False)
    monkeypatch.setattr('fcntl.lockf', Mock(side_effect=OSError(errno.ENOTSUP, 'Operation not supported')))
    if not has_rights:
        monkeypatch.setattr(Path, 'open', Mock(side_effect=PermissionError(errno.EACCES, 'Permission denied')))
    process = ChromeProcess(container_lock.parent)
    assert not process.is_running()
    process.take_over_lock('Shop')
    assert os.path.lexists(container_lock)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_lock_of_mac_ignored_on_windows(container_lock: Path, monkeypatch: pytest.MonkeyPatch):
    """На Windows нет fcntl: замок, который Мак оставил на общем сетевом диске, запуску не мешает."""
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.delattr('antidetect.browser.fcntl')
    ChromeProcess(container_lock.parent).take_over_lock('Shop')
    assert os.path.lexists(container_lock)


@pytest.mark.skipif(sys.platform == 'win32', reason='SingletonLock Chrome ставит на macOS и Linux')
def test_container_lock_stays_on_host(container_lock: Path, monkeypatch: pytest.MonkeyPatch):
    """Обычный компьютер не видит замков баз контейнера с той же папкой: чужой замок он не трогает."""
    monkeypatch.setattr('antidetect.browser.CONTAINER_MARK_PATHS', ())
    ChromeProcess(container_lock.parent).take_over_lock('Shop')
    assert os.path.lexists(container_lock)


def test_plan_path_has_no_dots(tmp_path: Path):
    """abs не читает файл личности с «..» в пути и молча показывает настоящий компьютер."""
    plan = ChromeSetup(Settings()).generate_plan(
        profile=Profile(name='Shop', browser=BrowserKind.ABS),
        user_data_dir=tmp_path / 'scripts' / '..' / 'browser',
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=True,
        cdp=False,
        extension_paths=[],
    )
    assert plan.user_data_dir == tmp_path.resolve() / 'browser'


def encrypt_cookie(tag: str) -> bytes:
    """Зашифровать куку так, как её хранит Chrome: sha256 домена и значение."""
    value = hashlib.sha256(b'a.example').digest() + b'joe'

    return tag.encode() + CookieConverter._crypt(operation=CC_ENCRYPT, tag=tag, payload=value)


@pytest.mark.skipif(sys.platform != 'darwin', reason='Ключи по версиям Chrome различает только на macOS')
@pytest.mark.parametrize(('old_tag', 'new_tag'), [('v10', 'v11'), ('v11', 'v10'), ('v11', 'v11')])
def test_cookies_readable_after_browser_switch(tmp_path: Path, old_tag: str, new_tag: str):
    """Chrome 158+ и Chromium 156 шифруют куки разными ключами и стирают чужие: перед запуском ключ меняется."""
    unknown_value = b'v20' + bytes(16)
    with contextlib.closing(sqlite3.connect(tmp_path / 'Cookies')) as connection, connection:
        connection.execute('CREATE TABLE cookies (name TEXT, encrypted_value BLOB)')
        connection.executemany(
            'INSERT INTO cookies VALUES (?, ?)',
            [('sid', encrypt_cookie(old_tag)), ('other', unknown_value), ('empty', b'')],
        )
    CookieConverter(tmp_path).convert(new_tag)
    with contextlib.closing(sqlite3.connect(tmp_path / 'Cookies')) as connection:
        value_by_name = dict(connection.execute('SELECT name, encrypted_value FROM cookies'))
    assert value_by_name == {'sid': encrypt_cookie(new_tag), 'other': unknown_value, 'empty': b''}


def test_broken_cookie_file_keeps_start(tmp_path: Path):
    """Испорченная база кук не мешает запуску: с ней разберётся сам Chrome."""
    (tmp_path / 'Cookies').write_bytes(b'not a database' * 100)
    CookieConverter(tmp_path).convert('v11')
    assert (tmp_path / 'Cookies').read_bytes() == b'not a database' * 100


@pytest.mark.parametrize(
    ('version', 'tag'),
    [('157.0.8103.9', 'v10'), ('158.0.8127.108', 'v11'), ('159.0.8154.110', 'v11')],
)
def test_cookie_tag_follows_version(tmp_path: Path, version: str, tag: str):
    """С Chrome 158 у папки профиля свой ключ, версию Chrome и abs говорит Info.plist."""
    binary_path = tmp_path / 'Google Chrome.app' / 'Contents' / 'MacOS' / 'Google Chrome'
    binary_path.parent.mkdir(parents=True)
    binary_path.touch()
    info = plistlib.dumps({'CFBundleShortVersionString': version})
    (binary_path.parent.parent / 'Info.plist').write_bytes(info)
    setup = ChromeSetup(Settings(chrome_path=str(binary_path)))
    assert setup.determine_cookie_tag(BrowserKind.CHROME) == tag


@pytest.mark.parametrize(
    ('browser', 'browser_proxy', 'is_disabled'),
    [
        (BrowserKind.ABS, 'socks5://127.0.0.1:1080', True),
        (BrowserKind.ABS, None, False),
        (BrowserKind.CHROME, 'socks5://127.0.0.1:1080', False),
    ],
)
def test_dns_probes_stay_behind_proxy(
    tmp_path: Path,
    browser: BrowserKind,
    browser_proxy: str | None,
    is_disabled: bool,
):
    """abs за прокси сам соединялся с dns.google мимо прокси, Chrome держит от этого правило резолвера."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), browser_proxy=browser_proxy)
    features = ChromeSetup(Settings()).determine_disabled_features(plan, field_trials=[])
    assert ('DnsOverHttpsUpgrade' in features) is is_disabled


@pytest.mark.parametrize('browser', list(BrowserKind))
@pytest.mark.parametrize('browser_proxy', ['socks5://127.0.0.1:1080', None])
def test_time_query_is_off_behind_proxy(tmp_path: Path, browser: BrowserKind, browser_proxy: str | None):
    """Через секунду после старта Chrome спрашивает время и открывает заново все соединения, которые ещё ждут медленный прокси."""
    plan = make_plan(tmp_path, Profile(name='Shop', browser=browser), browser_proxy=browser_proxy)
    features = ChromeSetup(Settings()).determine_disabled_features(plan, field_trials=[])
    assert ('NetworkTimeServiceQuerying' in features) is bool(browser_proxy)


@pytest.mark.parametrize(
    ('system', 'platform', 'seed_off', 'is_warned'),
    [('win32', 'macos', False, True), ('win32', 'linux', False, True), ('win32', 'windows', False, False), ('win32', None, False, False), ('win32', 'macos', True, False), ('linux', 'macos', False, True), ('linux', 'windows', False, False), ('linux', None, False, False), ('darwin', 'windows', False, False)],
)
def test_warning_about_visible_system(tmp_path: Path, set_windowless: Callable, system: str, platform: str | None, seed_off: bool, is_warned: bool):
    """На Windows профиль macOS или Linux виден сайтам сразу, на Linux — профиль macOS: о нём предупреждаем."""
    set_windowless(system)
    profile = Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform, fingerprint_config={'seed': None} if seed_off else {})
    plan = make_plan(tmp_path, profile, browser_proxy=None)
    warnings = ChromeSetup(Settings()).list_warnings(plan)
    assert any('does not run on' in warning for warning in warnings) is is_warned
