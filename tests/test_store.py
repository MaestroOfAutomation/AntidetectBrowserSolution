import json

import pytest

from antidetect.constants import DEVICE_BOUND_KEYS, DEVICE_TABLE
from antidetect.manager import ProfileManager
from antidetect.store import (
    DuplicateNameError,
    DuplicateProxyError,
    ProfileNotFoundError,
    Store,
)
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    Profile,
    ProxyCheck,
)


def add_proxy(store: Store, url: str, tags: list[str] | None = None) -> str:
    """Добавляет прокси в пул и возвращает его id."""
    return store.add_proxies(proxies=[store.parser.parse(url)], tags=tags or [])[0].proxy_id


def test_profile_found_by_id_or_name_case_insensitive(store: Store):
    """Профиль находится по id и по имени без учёта регистра."""
    profile = store.save_profile(Profile(name='Work'))
    assert store.get_profile(profile.profile_id).name == 'Work'
    assert store.get_profile('work').profile_id == profile.profile_id
    with pytest.raises(ProfileNotFoundError):
        store.get_profile('missing')


def test_save_profile_rejects_duplicate_name(store: Store):
    """Второй профиль с тем же именем не сохраняется."""
    store.save_profile(Profile(name='Work'))
    with pytest.raises(DuplicateNameError):
        store.save_profile(Profile(name='WORK'))


def test_profiles_and_proxies_survive_reload(store: Store, tmp_path):
    """После перезапуска профили, пул прокси и проверки на месте."""
    proxy_id = add_proxy(store, 'socks5://u:p@1.2.3.4:1080', tags=['mobile'])
    store.save_profile(Profile(name='Shop', proxy_id=proxy_id, tags=['shop']))
    reloaded = Store(tmp_path)
    reloaded.load()
    assert reloaded.get_profile('shop').proxy_id == proxy_id
    assert reloaded.get_proxy(proxy_id).tags == ['mobile']


def test_broken_profile_file_skipped(store: Store, tmp_path):
    """Битый profile.json не мешает загрузить остальные."""
    store.save_profile(Profile(name='Good'))
    broken_path = tmp_path / 'profiles' / 'broken' / 'profile.json'
    broken_path.parent.mkdir(parents=True)
    broken_path.write_text('{not json', encoding='utf-8')
    reloaded = Store(tmp_path)
    reloaded.load()
    assert [profile.name for profile in reloaded.list_profiles()] == ['Good']


def test_add_proxies_keeps_one_entry_per_address(store: Store):
    """Тот же прокси, вставленный дважды и в другом формате, остаётся одной записью."""
    first_id = add_proxy(store, 'http://u:p@1.2.3.4:8080')
    second_id = add_proxy(store, '1.2.3.4:8080:u:p')
    assert first_id == second_id
    assert len(store.list_proxies()) == 1


def test_add_proxies_dedupes_one_paste(store: Store):
    """Один прокси дважды в одной вставке — одна запись, обе строки получают её."""
    entries = store.add_proxies(
        proxies=[store.parser.parse('http://u:p@1.2.3.4:8080'), store.parser.parse('1.2.3.4:8080:u:p')],
        tags=[],
    )
    assert entries[0].proxy_id == entries[1].proxy_id
    assert len(store.list_proxies()) == 1


def test_delete_proxies_detaches_profiles(store: Store):
    """Удалённый прокси снимается с профилей: они выходят напрямую."""
    proxy_id = add_proxy(store, 'socks5://1.2.3.4:1080')
    profile = store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    store.delete_proxies([proxy_id])
    assert store.get_profile(profile.profile_id).proxy_id is None
    assert store.list_proxies() == []


def test_failed_check_keeps_last_location(store: Store):
    """Неудачная проверка сохраняет ошибку, но не стирает последнее известное место."""
    proxy_id = add_proxy(store, 'socks5://1.2.3.4:1080')
    geo = GeoInfo(ip='1.2.3.4', country_code='DE', timezone='Europe/Berlin')
    store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=True, geo=geo, latency_ms=80))
    store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=False, error='timeout'))
    check = store.get_proxy(proxy_id).check
    assert not check.is_ok
    assert check.error == 'timeout'
    assert check.geo.timezone == 'Europe/Berlin'


def test_new_proxy_address_drops_check(store: Store):
    """Новый адрес прокси без проверки старого: иначе при сбое старта профиль взял бы чужое место."""
    proxy_id = add_proxy(store, 'socks5://u:p@1.2.3.4:1080')
    geo = GeoInfo(ip='1.2.3.4', country_code='DE', timezone='Europe/Berlin')
    store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=True, geo=geo, latency_ms=80))
    store.update_proxy(proxy_id=proxy_id, changes={'label': 'DE'})
    assert store.get_proxy(proxy_id).check.geo == geo
    store.update_proxy(proxy_id=proxy_id, changes={'url': 'socks5://u:p@5.6.7.8:1080'})
    assert store.get_proxy(proxy_id).check is None


def test_proxy_edit_rejects_duplicate(store: Store):
    """Правка в адрес другой сохранённой прокси не делает двух записей одного прокси."""
    first_id = add_proxy(store, 'socks5://u:p@1.2.3.4:1080')
    second_id = add_proxy(store, 'socks5://u:p@5.6.7.8:1080')
    with pytest.raises(DuplicateProxyError, match=r'u:\*\*\*@1\.2\.3\.4'):
        store.update_proxy(proxy_id=second_id, changes={'url': 'socks5://u:p@1.2.3.4:1080'})
    assert store.get_proxy(first_id).url != store.get_proxy(second_id).url


def test_clone_profile_copies_settings_not_identity(store: Store):
    """Копия берёт настройки и прокси, но получает своё имя, id и отпечаток."""
    proxy_id = add_proxy(store, 'socks5://1.2.3.4:1080')
    source = store.save_profile(Profile(name='Shop', proxy_id=proxy_id, tags=['shop'], tabs=['https://a.example'], lean=True))
    clone = store.clone_profile(source.profile_id)
    assert clone.name == 'Shop 2'
    assert clone.lean
    assert clone.proxy_id == proxy_id
    assert clone.tags == ['shop']
    assert clone.tabs == []
    assert clone.profile_id != source.profile_id
    assert clone.seed != source.seed


def test_browser_path_prefers_own_data_dir(store: Store, tmp_path):
    """Профиль 1.x продолжает жить в своей старой папке браузера."""
    legacy_dir = tmp_path / 'work'
    profile = store.save_profile(Profile(name='Work', data_dir=str(legacy_dir)))
    plain = store.save_profile(Profile(name='Plain'))
    assert store.determine_browser_path(profile) == legacy_dir
    assert store.determine_browser_path(plain) == tmp_path / 'profiles' / plain.profile_id / 'browser'


def test_profile_file_is_plain_json(store: Store, tmp_path):
    """Профиль лежит обычным JSON, который можно читать и править руками."""
    profile = store.save_profile(Profile(name='Work'))
    raw = json.loads((tmp_path / 'profiles' / profile.profile_id / 'profile.json').read_text(encoding='utf-8'))
    assert raw['name'] == 'Work'


def test_first_start_without_chrome_picks_chromium(tmp_path, monkeypatch):
    """На машине без Google Chrome (Linux arm64, Docker) новые профили по умолчанию открываются в Chromium."""
    monkeypatch.setattr('antidetect.browser.ChromeSetup.find_chrome_path', lambda self: None)
    manager = ProfileManager(tmp_path)
    assert manager.store.settings.default_browser is BrowserKind.CHROMIUM


def test_same_proxy_address_keeps_check(store: Store):
    """Тот же адрес в другом виде — та же прокси: проверка остаётся."""
    proxy_id = add_proxy(store, 'http://u:p@1.2.3.4:8080')
    store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=False, error='timeout'))
    store.update_proxy(proxy_id=proxy_id, changes={'url': '1.2.3.4:8080:u:p', 'tags': ['de']})
    assert store.get_proxy(proxy_id).check.error == 'timeout'


def test_new_fingerprint_resets_device_keeps_os(store: Store):
    """Новый отпечаток: новое зерно и Auto-устройство новой таблицы, ОС, окно и прокси остаются."""
    proxy_id = add_proxy(store, 'socks5://1.2.3.4:1080')
    profile = store.save_profile(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        proxy_id=proxy_id,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
        device_table=1,
        window_width=1280,
        window_height=800,
    ))
    renewed = store.renew_fingerprint(profile_id=profile.profile_id, seed=42)
    assert (renewed.seed, renewed.device, renewed.device_table) == (42, None, DEVICE_TABLE)
    assert renewed.fingerprint_platform is FingerprintPlatform.WINDOWS
    assert (renewed.proxy_id, renewed.window_width, renewed.window_height) == (proxy_id, 1280, 800)


@pytest.mark.parametrize('key', sorted(DEVICE_BOUND_KEYS))
def test_new_fingerprint_drops_device_bound_keys(store: Store, key: str):
    """Ключи старого устройства, его видеокарты и своё зерно уходят, прочие ключи остаются."""
    profile = store.save_profile(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_config={key: 'x', 'fonts': 'all'},
    ))
    renewed = store.renew_fingerprint(profile_id=profile.profile_id, seed=42)
    assert renewed.fingerprint_config == {'fonts': 'all'}


def test_browser_data_detach_moves_own_folder(store: Store, tmp_path):
    """Своя папка браузера отходит в сторону целиком, вкладки профиля забываются."""
    profile = store.save_profile(Profile(name='Shop', tabs=['https://a.example']))
    browser_path = store.determine_browser_path(profile)
    (browser_path / 'Default').mkdir(parents=True)
    old_path = store.detach_browser_data(profile.profile_id)
    assert not browser_path.exists()
    assert (old_path / 'Default').is_dir()
    assert old_path.parent == browser_path.parent
    assert store.get_profile(profile.profile_id).tabs == []


def test_browser_data_detach_keeps_legacy_folder(store: Store, tmp_path):
    """Папка 1.x остаётся на диске как была: профиль только отвязывается от неё."""
    legacy_path = tmp_path / 'Old profile'
    (legacy_path / 'Default').mkdir(parents=True)
    profile = store.save_profile(Profile(name='Old', data_dir=str(legacy_path)))
    assert store.detach_browser_data(profile.profile_id) is None
    assert (legacy_path / 'Default').is_dir()
    detached = store.get_profile(profile.profile_id)
    assert detached.data_dir is None
    assert store.determine_browser_path(detached) != legacy_path
