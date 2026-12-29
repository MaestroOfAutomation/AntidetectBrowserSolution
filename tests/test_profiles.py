"""Profiles: сохранённые профили приложения из скрипта, без браузера."""
import json
from pathlib import Path

import pytest

from antidetect.profile_writer import IdentityConflictError
from antidetect.profiles import Profiles
from antidetect.store import ProfileNotFoundError
from antidetect.structures import FingerprintPlatform, Profile
from tests.conftest import add_browser_data
from tests.cookie_browser import SECRET, fake_launches, make_cookie
from tests.visit_browser import make_visit, read_pages, write_chrome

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
    created = profiles.save('shop-1', os='windows', proxy=PROXY, tags=['shop'], color='red')
    changed = profiles.save('shop-1', timezone='Europe/Paris')

    assert (created.fingerprint_platform, created.color) == (FingerprintPlatform.WINDOWS, 'red')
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


def test_deleted_profile_restored_by_script(profiles):
    """Скрипт видит удалённый профиль, возвращает его, а удаление навсегда следа не оставляет."""
    profile = profiles.save('shop-1', tags=['shop'])
    profiles.delete('shop-1')
    assert [deleted.name for deleted in profiles.list_deleted()] == ['shop-1']

    restored = profiles.restore('shop-1')
    assert (restored.profile, restored.changes) == (profile, [])
    profiles.delete('shop-1', forever=True)
    assert profiles.list_deleted() == list(profiles) == []


def test_cookies_from_any_source(profiles, tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Файл путём и строкой, текст, список и storage_state дают профилю одну и ту же cookie."""
    fake_launches(monkeypatch)
    cookie = {**make_cookie('sid'), 'sameSite': 'Lax'}
    path = tmp_path / 'shop-1.json'
    path.write_text(json.dumps([cookie]), encoding='utf-8')
    line = f'#HttpOnly_shop.example\tFALSE\t/\tTRUE\t0\tsid\t{SECRET}\t\t\tLax'
    for number, source in enumerate([path, str(path), json.dumps([cookie]), line, [cookie], {'cookies': [cookie], 'origins': []}]):
        profiles.save(f'shop-{number}')
        assert profiles.save_cookies(f'shop-{number}', source).saved == 1
        assert profiles.read_cookies(f'shop-{number}')['cookies'] == [cookie]


@pytest.mark.parametrize('is_text', [False, True])
async def test_history_file_from_script(profiles, tmp_path: Path, is_text: bool):
    """Файл другого браузера путём и строкой, в том числе там, где уже крутится цикл событий."""
    profile = profiles.save('shop-1')
    path = profiles.store.determine_browser_path(profile) / 'Default' / 'History'
    write_chrome(path, [])
    write_chrome(tmp_path / 'History', [make_visit('https://shop.example/', 'Shop'), make_visit('https://old.example/', days=95.0)])
    file_path = tmp_path / 'History'
    saved = profiles.import_browsing_history('shop-1', str(file_path) if is_text else file_path)
    assert (saved.saved, saved.old) == (1, 1)
    assert list(read_pages(path)) == ['https://shop.example/']


def test_cookies_move_with_nothing_in_them(profiles, monkeypatch: pytest.MonkeyPatch):
    """Скрипт переносит cookies пустого профиля: это ноль, а не ошибка, и браузер ради них не запускается."""
    browser = fake_launches(monkeypatch)
    profiles.save('shop-1')
    profiles.save('shop-2')
    assert profiles.save_cookies('shop-2', profiles.read_cookies('shop-1')).saved == 0
    assert not browser.launches


@pytest.mark.parametrize(('source', 'error', 'text'), [
    ('cokies.json', FileNotFoundError, 'cokies.json'),
    (f'sid={SECRET}; lang=en', ValueError, 'Cookie header'),
    ('', ValueError, 'empty text'),
    ({'name': 'sid', 'value': SECRET}, ValueError, 'no cookies in this JSON'),
])
def test_wrong_source_of_cookies(profiles, source: object, error: type[Exception], text: str):
    """Опечатка в пути это отказ с этим путём, а не разбор пути как текста."""
    profiles.save('shop-1')
    with pytest.raises(error, match=text):
        profiles.save_cookies('shop-1', source)


def test_cookies_of_wrong_site(profiles):
    """Не сайт: отказ с примером до того, как запустится браузер."""
    profiles.save('shop-1')
    with pytest.raises(ValueError, match=r'is not a site. Write one like shop.example.'):
        profiles.read_cookies('shop-1', site='my shop')
