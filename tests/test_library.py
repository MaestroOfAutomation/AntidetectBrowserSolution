from pathlib import Path

import pytest

from antidetect.library import IdentityArgumentError, LibraryLaunch
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform, WebRtcPolicy


def test_saved_profile_created_and_updated_from_arguments(tmp_path: Path):
    """AsyncAntidetect(profile='work', proxy=...) создаёт профиль, кладёт прокси в пул и запоминает аргументы."""
    launch = LibraryLaunch(
        profile='work',
        proxy='1.2.3.4:8080:user:pass',
        timezone='Europe/Paris',
        webrtc='disabled',
        data_path=tmp_path,
    )
    target = launch.resolve_target()
    assert target.profile.name == 'work'
    assert target.profile.timezone == 'Europe/Paris'
    assert target.profile.webrtc is WebRtcPolicy.DISABLED
    assert target.proxy.url == 'http://user:pass@1.2.3.4:8080'
    assert target.user_data_dir == tmp_path / 'profiles' / target.profile.profile_id / 'browser'
    store = Store(tmp_path)
    store.load()
    assert store.get_profile('work').proxy_id == store.list_proxies()[0].proxy_id


def test_saved_profile_keeps_settings_without_arguments(tmp_path: Path):
    """Повторный вызов только с именем профиля берёт сохранённые прокси и настройки."""
    LibraryLaunch(profile='work', proxy='socks5://1.2.3.4:1080', language='fr-FR', data_path=tmp_path).resolve_target()
    target = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    assert target.proxy.url == 'socks5://1.2.3.4:1080'
    assert target.profile.language == 'fr-FR'


def test_throwaway_profile_lives_in_temp_folder():
    """Без имени профиль одноразовый: папка браузера временная и удаляется после закрытия."""
    launch = LibraryLaunch(proxy='socks5://1.2.3.4:1080', browser='chromium')
    target = launch.resolve_target()
    assert target.profile.browser is BrowserKind.CHROMIUM
    assert target.user_data_dir.exists()
    launch.cleanup()
    assert not target.user_data_dir.exists()


def test_throwaway_profile_uses_given_folder(tmp_path: Path):
    """С user_data_dir одноразовый профиль хранит данные браузера там, и они не удаляются."""
    launch = LibraryLaunch(user_data_dir=tmp_path / 'browser', start_urls=['https://example.com'])
    target = launch.resolve_target()
    assert target.user_data_dir == tmp_path / 'browser'
    assert launch.determine_urls() == ['https://example.com']
    launch.cleanup()


def test_new_profile_without_chrome_uses_chromium(tmp_path: Path, monkeypatch):
    """Без установленного Google Chrome новый профиль из кода открывается в Chromium."""
    monkeypatch.setattr('antidetect.browser.ChromeSetup.find_chrome_path', lambda self: None)
    saved = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    throwaway = LibraryLaunch(user_data_dir=tmp_path / 'browser').resolve_target()
    assert saved.profile.browser is BrowserKind.CHROMIUM
    assert throwaway.profile.browser is BrowserKind.CHROMIUM


def test_proxy_dict_of_playwright_accepted(tmp_path: Path):
    """Код с Playwright или Camoufox передаёт прокси словарём: профиль получает тот же прокси."""
    launch = LibraryLaunch(
        profile='work',
        proxy={'server': 'socks5://1.2.3.4:1080', 'username': 'user', 'password': 'pass'},
        data_path=tmp_path,
    )
    target = launch.resolve_target()
    assert target.proxy.url == 'socks5://user:pass@1.2.3.4:1080'


def test_window_argument_saved_to_profile(tmp_path: Path):
    """window=(ширина, высота) запоминается в профиле: следующий запуск без аргумента берёт тот же размер."""
    first_launch = LibraryLaunch(
        profile='work',
        window=(1366, 768),
        data_path=tmp_path,
    )
    first_launch.resolve_target()
    target = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    assert (target.profile.window_width, target.profile.window_height) == (1366, 768)


@pytest.mark.parametrize(
    ('arguments', 'platform', 'device'),
    [
        ({'os': 'windows'}, FingerprintPlatform.WINDOWS, None),
        ({'os': ['linux']}, FingerprintPlatform.LINUX, None),
        ({'device': 'windows-rtx-3060'}, FingerprintPlatform.WINDOWS, 'windows-rtx-3060'),
        ({'device': ['macbook-air-13-m1-8']}, FingerprintPlatform.MACOS, 'macbook-air-13-m1-8'),
        ({'seed': 42}, None, None),
    ],
)
def test_identity_arguments_choose_abs(arguments: dict, platform: FingerprintPlatform | None, device: str | None):
    """os, device и seed выбирают abs, список даёт один элемент, а устройство само задаёт свою ОС."""
    launch = LibraryLaunch(**arguments)
    target = launch.resolve_target()
    assert target.profile.browser is BrowserKind.ABS
    assert target.profile.fingerprint_platform is platform
    assert target.profile.device == device
    launch.cleanup()


def test_seed_argument_pins_identity():
    """seed= задаёт сид профиля, без него каждый одноразовый запуск получает новый."""
    pinned = LibraryLaunch(seed=1234)
    first = LibraryLaunch(os='windows')
    second = LibraryLaunch(os='windows')
    assert pinned.resolve_target().profile.seed == 1234
    assert first.resolve_target().profile.seed != second.resolve_target().profile.seed
    for launch in (pinned, first, second):
        launch.cleanup()


def test_lean_argument_saved():
    """lean= включает экономию памяти в профиле."""
    launch = LibraryLaunch(lean=True)
    assert launch.resolve_target().profile.lean
    launch.cleanup()


@pytest.mark.parametrize(
    'arguments',
    [
        {'os': 'windows', 'fingerprint_platform': 'linux'},
        {'os': 'linux', 'device': 'windows-rtx-3060'},
        {'device': 'no-such-device'},
        {'browser': 'chrome', 'os': 'windows'},
    ],
)
def test_contradicting_identity_arguments_refused(arguments: dict):
    """Противоречивые аргументы личности дают понятную ошибку до запуска."""
    with pytest.raises(IdentityArgumentError):
        LibraryLaunch(**arguments)
