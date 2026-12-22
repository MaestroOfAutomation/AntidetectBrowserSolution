"""Profiles: сохранённые профили приложения из скрипта, без браузера."""
from pathlib import Path

import pytest

from antidetect.profile_writer import IdentityConflictError
from antidetect.profiles import Profiles
from antidetect.store import ProfileNotFoundError
from antidetect.structures import FingerprintPlatform, Profile
from tests.conftest import add_browser_data

PROXY = 'socks5://user:pass@203.0.113.10:1080'


@pytest.fixture
def profiles(tmp_path: Path) -> Profiles:
    """Профили пустой временной папки."""
    return Profiles(data_path=tmp_path)


def add_cookies(profiles: Profiles, profile: Profile) -> Path:
    """Файл cookies в папке браузера, как после запуска."""
    cookies_path = add_browser_data(store=profiles.store, profile=profile) / 'Default' / 'Cookies'
    cookies_path.write_text('login')

    return cookies_path


def test_save_creates_then_changes_given_fields(profiles, tmp_path):
    """Повторный вызов меняет только названные поля, новый скрипт видит тот же профиль."""
    created = profiles.save('shop-1', os='windows', proxy=PROXY, tags=['shop'])
    changed = profiles.save('shop-1', timezone='Europe/Paris')

    assert created.fingerprint_platform is FingerprintPlatform.WINDOWS
    assert changed == created.model_copy(update={'timezone': 'Europe/Paris'})
    assert list(Profiles(data_path=tmp_path)) == [changed]


def test_save_unknown_field_refused(profiles):
    """Опечатка в имени поля — ошибка с этим именем, профиля нет."""
    with pytest.raises(ValueError, match='proxy_url'):
        profiles.save('shop-1', proxy_url=PROXY)

    assert not list(profiles)


def test_find_by_name_or_id(profiles):
    """Профиль находится по имени и по id, без профиля — None."""
    profile = profiles.save('shop-1')

    assert profiles.find('shop-1') == profiles.find(profile.profile_id) == profile
    assert profiles.find('shop-2') is None


def test_clone_shows_another_device(profiles):
    """Копия с теми же настройками и своим seed, без cookies."""
    source = profiles.save('shop-1', os='windows', tags=['shop'])
    add_cookies(profiles, source)
    clone = profiles.clone('shop-1', 'shop-2')

    assert (clone.name, clone.tags, clone.fingerprint_platform) == ('shop-2', source.tags, source.fingerprint_platform)
    assert clone.seed != source.seed
    assert not profiles.store.has_browser_data(clone)


def test_renew_fingerprint_keeps_cookies(profiles):
    """Новый seed, а cookies на месте."""
    profile = profiles.save('shop-1', os='windows')
    cookies_path = add_cookies(profiles, profile)

    assert profiles.renew_fingerprint('shop-1').seed != profile.seed
    assert cookies_path.exists()


def test_renew_fingerprint_needs_abs(profiles):
    """У Chrome нет своего отпечатка: ошибка вместо молчания."""
    profiles.save('shop-1', browser='chrome')
    with pytest.raises(IdentityConflictError):
        profiles.renew_fingerprint('shop-1')


@pytest.mark.parametrize('new_fingerprint', [False, True])
async def test_reset_inside_async_script(profiles, new_fingerprint: bool):
    """Сброс работает и там, где уже крутится цикл событий: cookies нет, seed по просьбе новый."""
    profile = profiles.save('shop-1', os='windows', tags=['shop'])
    add_cookies(profiles, profile)
    exit_change = profiles.reset('shop-1', new_fingerprint=new_fingerprint)
    reset_profile = profiles.find('shop-1')

    assert exit_change.profile_id == profile.profile_id
    assert not profiles.store.has_browser_data(reset_profile)
    assert reset_profile.tags == ['shop']
    assert (reset_profile.seed != profile.seed) is new_fingerprint


def test_history_belongs_to_one_profile(profiles):
    """Сброс из скрипта остаётся в истории профиля, а его копия начинает свою."""
    profiles.save('shop-1')
    profiles.reset('shop-1')
    profiles.clone('shop-1', 'shop-2')

    assert [event.event.value for event in profiles.history('shop-1')] == ['reset']
    assert profiles.history('shop-2') == []


def test_delete_removes_folder(profiles, tmp_path):
    """Удаление забирает папку профиля, второе удаление — ошибка."""
    profile = profiles.save('shop-1')
    profile_path = profiles.store.determine_profile_path(profile)
    profiles.delete('shop-1')

    assert not list(profiles)
    assert not profile_path.exists()
    with pytest.raises(ProfileNotFoundError):
        profiles.delete('shop-1')
