import re
import sys

import pytest

from antidetect.browser import FingerprintConfigError
from antidetect.constants import DEVICE_TABLE
from antidetect.profile_writer import (
    IdentityConflictError,
    ProfileNameError,
    ProfileWriter,
)
from antidetect.proxy import ProxyFormatError
from antidetect.store import DuplicateNameError, Store
from antidetect.structures import BrowserKind, Profile, ProfileFields, Settings


@pytest.fixture
def writer(store: Store) -> ProfileWriter:
    """Запись профилей в пустое хранилище."""
    return ProfileWriter(store)


@pytest.mark.parametrize(('fields', 'browser'), [
    ({}, BrowserKind.CHROMIUM),
    ({'os': None, 'device': None, 'fingerprint_config': {}}, BrowserKind.CHROMIUM),
    ({'os': 'windows'}, BrowserKind.ABS),
    ({'device': 'windows-rtx-3060'}, BrowserKind.ABS),
    ({'seed': 7}, BrowserKind.ABS),
    ({'fingerprint_config': {'device_memory': 16}}, BrowserKind.ABS),
    ({'browser': 'chrome', 'timezone': 'Europe/Paris'}, BrowserKind.CHROME),
])
def test_browser_of_new_profile(writer: ProfileWriter, fields: dict, browser: BrowserKind):
    """Личность без браузера означает abs, пустые значения личностью не считаются."""
    writer.store.save_settings(Settings(default_browser='chromium', is_browser_chosen=True))
    profile = writer.create_profile(name='shop', fields=ProfileFields(**fields))
    assert writer.store.get_profile('shop') == profile
    assert profile.browser is browser


@pytest.mark.parametrize(('fields', 'error'), [
    ({'browser': 'chrome', 'os': 'windows'}, IdentityConflictError),
    ({'device': 'windows-rtx-9999'}, IdentityConflictError),
    ({'device': 'windows-rtx-3060', 'os': 'linux'}, IdentityConflictError),
    ({'fingerprint_config': {'no_such_key': 1}}, FingerprintConfigError),
    ({'proxy': 'nonsense'}, ProxyFormatError),
])
def test_bad_fields_save_nothing(writer: ProfileWriter, fields: dict, error: type[Exception]):
    """Отказ до записи: ни нового профиля, ни нового прокси, ни половины правки."""
    saved = writer.store.save_profile(Profile(name='old', seed=7))
    given = ProfileFields(**{'proxy': '203.0.113.10:1080', 'notes': 'new'} | fields)
    with pytest.raises(error):
        writer.create_profile(name='shop', fields=given)
    with pytest.raises(error):
        writer.change_profile(profile=saved, fields=given)
    assert writer.store.list_profiles() == [saved]
    assert writer.store.list_proxies() == []


def test_taken_name_saves_nothing(writer: ProfileWriter):
    """Занятое имя: прокси не добавлен, старый профиль прежний."""
    saved = writer.store.save_profile(Profile(name='taken', seed=7))
    with pytest.raises(DuplicateNameError):
        writer.create_profile(name='taken', fields=ProfileFields(proxy='203.0.113.10:1080'))
    assert (writer.store.list_profiles(), writer.store.list_proxies()) == ([saved], [])


@pytest.mark.parametrize('name', ['', '  ', 'x' * 201])
def test_bad_name_refused(writer: ProfileWriter, name: str):
    """Пустая переменная вместо имени: ни безымянного профиля, ни прокси, ни копии."""
    saved = writer.store.save_profile(Profile(name='shop', seed=7))
    fields = ProfileFields(proxy='203.0.113.10:1080')
    with pytest.raises(ProfileNameError):
        writer.create_profile(name=name, fields=fields)
    with pytest.raises(ProfileNameError):
        writer.change_profile(profile=saved, fields=fields, name=name)
    with pytest.raises(ProfileNameError):
        writer.clone_profile(profile=saved, name=name)
    assert (writer.store.list_profiles(), writer.store.list_proxies()) == ([saved], [])


@pytest.mark.parametrize(('proxy', 'text'), [
    ('socks4://203.0.113.10:1080', 'Unsupported proxy type socks4: use http or socks5. Write socks5://'),
    ('203.0.113.10:99999', 'The port of a proxy is a number from 1 to 65535. Write socks5://'),
])
def test_bad_proxy_names_reason(writer: ProfileWriter, proxy: str, text: str):
    """Ответ называет, что не так с адресом, а не только верные формы."""
    with pytest.raises(ProxyFormatError, match=re.escape(f'This is not a proxy: {text}')):
        writer.create_profile(name='shop', fields=ProfileFields(proxy=proxy))


@pytest.mark.parametrize(('fields', 'platform', 'device', 'config'), [
    ({'device': 'linux-uhd-770-i7-12700'}, 'linux', 'linux-uhd-770-i7-12700', {'locale': 'de'}),
    ({'os': 'linux'}, 'linux', None, {'locale': 'de'}),
    ({'device': None}, 'windows', None, {'locale': 'de'}),
    ({'os': 'windows'}, 'windows', 'windows-rtx-3060', {'locale': 'de', 'device_memory': 16}),
    ({'seed': 8}, 'windows', 'windows-rtx-3060', {'locale': 'de', 'device_memory': 16}),
    ({'device': None, 'fingerprint_config': {'device_memory': 4}}, 'windows', None, {'device_memory': 4}),
    ({'fingerprint_config': {}}, 'windows', 'windows-rtx-3060', {}),
])
def test_new_device_drops_keys_of_old_one(
    writer: ProfileWriter, fields: dict, platform: str, device: str | None, config: dict,
):
    """Другое устройство или ОС уносит ключи прежнего железа, остальные ключи и то же устройство остаются."""
    saved = writer.store.save_profile(Profile(
        name='shop',
        browser=BrowserKind.ABS,
        fingerprint_platform='windows',
        device='windows-rtx-3060',
        device_table=1,
        seed=7,
        fingerprint_config={'locale': 'de', 'device_memory': 16},
    ))
    changed = writer.change_profile(profile=saved, fields=ProfileFields(**fields))
    assert (changed.fingerprint_platform, changed.device, changed.fingerprint_config) == (platform, device, config)
    is_device_same = device == 'windows-rtx-3060'
    assert changed.device_table == (1 if is_device_same else DEVICE_TABLE)


def test_new_seed_of_drawn_device_drops_its_keys(writer: ProfileWriter):
    """Устройство берётся из seed: новый seed уносит ключи прежнего железа и берёт новую таблицу."""
    saved = writer.store.save_profile(Profile(
        name='shop', browser=BrowserKind.ABS, seed=7, device_table=1, fingerprint_config={'device_memory': 16},
    ))
    changed = writer.change_profile(profile=saved, fields=ProfileFields(seed=8))
    assert (changed.seed, changed.fingerprint_config, changed.device_table) == (8, {}, DEVICE_TABLE)


def test_os_of_computer_keeps_device(writer: ProfileWriter, monkeypatch: pytest.MonkeyPatch):
    """ОС профиля не задана и это Linux: устройство Linux подходит, устройство Windows меняет ОС."""
    monkeypatch.setattr(sys, 'platform', 'linux')
    saved = writer.store.save_profile(Profile(name='shop', browser=BrowserKind.ABS, seed=7))
    linux = writer.change_profile(profile=saved, fields=ProfileFields(device='linux-uhd-770-i7-12700'))
    windows = writer.change_profile(profile=linux, fields=ProfileFields(device='windows-rtx-3060'))
    own = writer.change_profile(profile=windows, fields=ProfileFields(os=None))
    assert (linux.device, windows.fingerprint_platform, windows.device) == (
        'linux-uhd-770-i7-12700', 'windows', 'windows-rtx-3060',
    )
    assert (own.fingerprint_platform, own.device) == (None, None)
