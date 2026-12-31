import errno
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    BROKEN_PROXY_URL,
    DELETED_PROXY_URL,
    DEVICE_BOUND_KEYS,
    DEVICE_TABLE,
)
from antidetect.device import DeviceCatalog
from antidetect.manager import ProfileManager
from antidetect.store import (
    DuplicateNameError,
    DuplicateProxyError,
    ProfileNotFoundError,
    ProxyNotFoundError,
    Store,
)
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    GuiTheme,
    Profile,
    ProfileFields,
    ProxyCheck,
    Settings,
    StartPageKind,
    StickyExit,
    utc_now,
)
from tests.conftest import add_browser_data, rewrite_as_2_10


def add_proxy(store: Store, url: str, tags: list[str] | None = None) -> str:
    """Добавляет прокси в пул и возвращает его id."""
    return store.add_proxies(proxies=[store.parser.parse(url)], tags=tags or [])[0].proxy_id


def open_store(path: Path) -> Store:
    """Открывает папку заново, как другая программа."""
    opened = Store(path)
    opened.load()

    return opened


def add_to_file(path: Path, fields: dict):
    """Дописывает поля в JSON-файл или в первую запись его списка, как это сделала бы другая версия."""
    saved = json.loads(path.read_text(encoding='utf-8'))
    (saved[0] if isinstance(saved, list) else saved).update(fields)
    path.write_text(json.dumps(saved), encoding='utf-8')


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


def test_profile_of_other_program_is_found(store: Store):
    """Другая программа создала профиль с прокси: его имя уже занято, а поиск находит его вместе с прокси."""
    other_store = open_store(store.data_path)
    proxy_id = add_proxy(other_store, 'socks5://203.0.113.5:1080')
    other_store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    with pytest.raises(DuplicateNameError):
        store.save_profile(Profile(name='shop'))
    assert store.parse_proxy(store.get_proxy(store.get_profile('Shop').proxy_id)).host == '203.0.113.5'


def test_unreadable_profile_skipped(store: Store, tmp_path):
    """profile.json, который не открыть, не мешает загрузить остальные: здесь это папка."""
    store.save_profile(Profile(name='Good'))
    (tmp_path / 'profiles' / 'broken' / 'profile.json').mkdir(parents=True)
    reloaded = Store(tmp_path)
    reloaded.load()
    assert [profile.name for profile in reloaded.list_profiles()] == ['Good']


def test_closed_profile_folder_skipped(store: Store, tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Папку одного профиля создал root, и другому пользователю она закрыта: приложение открывается с остальными профилями."""
    closed = store.save_profile(Profile(name='Closed'))
    store.save_profile(Profile(name='Good'))
    read_status = Path.stat

    def refuse(path: Path, **options: bool) -> os.stat_result:
        if closed.profile_id in path.parts:
            raise PermissionError(13, 'Permission denied', str(path))

        return read_status(path, **options)

    monkeypatch.setattr(Path, 'stat', refuse)
    reloaded = Store(tmp_path)
    reloaded.load()
    assert [profile.name for profile in reloaded.list_profiles()] == ['Good']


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


def test_file_is_on_disk_before_it_replaces_old(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """
    Содержимое уходит на диск раньше, чем файл встаёт на место старого.

    Без этого NTFS и XFS после отключения питания оставляют под именем profile.json одни нули, и профиля нет в списке.
    """
    steps = []
    monkeypatch.setattr('antidetect.store.os.fsync', lambda descriptor: steps.append(os.fstat(descriptor).st_size))
    monkeypatch.setattr('antidetect.store.os.replace', lambda source, target: steps.append(target.name))
    Store.write_atomic(path=tmp_path / 'profile.json', text='{}')
    assert steps == [2, 'profile.json']


def test_files_with_mark_of_utf8_load(store: Store, tmp_path):
    """Файлы пересохранили PowerShell 5.1 или старым Блокнотом с меткой UTF-8: профиль, прокси и настройки на месте."""
    proxy_id = add_proxy(store, 'socks5://u:p@1.2.3.4:1080')
    store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    store.save_settings(store.settings.model_copy(update={'gui_port': 9000}))
    for path in (tmp_path / 'proxies.json', tmp_path / 'settings.json', *tmp_path.glob('profiles/*/profile.json')):
        path.write_text(path.read_text(encoding='utf-8'), encoding='utf-8-sig')
    reloaded = open_store(tmp_path)
    assert reloaded.get_profile('Shop').proxy_id == proxy_id
    assert reloaded.get_proxy(proxy_id).url == 'socks5://u:p@1.2.3.4:1080'
    assert reloaded.settings.gui_port == 9000


def test_profile_deleted_elsewhere_stays_deleted(store: Store, tmp_path):
    """Профиль удалила другая программа: сохранение вкладок не заводит его заново, а битый файл пишется опять."""
    profile = store.save_profile(Profile(name='Shop', notes='warm'))
    profile_file = store.determine_profile_path(profile) / 'profile.json'
    profile_file.write_text('{not json', encoding='utf-8')
    store.update_profile(profile_id=profile.profile_id, changes={'tabs': ['https://a.example']})
    assert open_store(tmp_path).get_profile('Shop').notes == 'warm'
    open_store(tmp_path).delete_profile(profile.profile_id)
    with pytest.raises(ProfileNotFoundError, match='No profile Shop: another program deleted it'):
        store.update_profile(profile_id=profile.profile_id, changes={'tabs': []})
    assert not profile_file.parent.exists()
    assert store.list_profiles() == []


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


def test_deleted_proxy_never_means_direct(store: Store):
    """Профиль удалённого прокси помнит о нём: он не запустится, а не выйдет с настоящего IP."""
    proxy_id = add_proxy(store, 'socks5://1.2.3.4:1080')
    profile = store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    store.delete_proxies([proxy_id])
    assert store.list_proxies() == []
    with pytest.raises(ProxyNotFoundError):
        store.get_proxy(store.get_profile(profile.profile_id).proxy_id)


def test_stores_of_one_folder_keep_all_proxies(tmp_path):
    """GUI и скрипт пишут в одну папку: прокси, добавленный одним, не стирает прокси другого."""
    gui_store = Store(tmp_path)
    gui_store.load()
    script_store = Store(tmp_path)
    script_store.load()
    gui_id = add_proxy(gui_store, 'socks5://203.0.113.5:1080')
    script_id = add_proxy(script_store, 'socks5://203.0.113.6:1080')
    gui_store.save_proxy_check(proxy_id=gui_id, check=ProxyCheck(is_ok=False, error='timed out'))
    reloaded = Store(tmp_path)
    reloaded.load()
    assert set(reloaded.proxy_by_id) == {gui_id, script_id}


def test_update_keeps_changes_of_another_store(store: Store, tmp_path):
    """Приложение сохраняет вкладки и старт, а прокси, сид и устройство, которые сменил скрипт, остаются."""
    profile = store.save_profile(Profile(name='Shop', seed=1, device_table=3))
    script_store = Store(tmp_path)
    script_store.load()
    script_changes = {'proxy_id': 'abc', 'proxy_port': 10001, 'seed': 2, 'device': 'host', 'device_table': 4}
    script_store.update_profile(profile_id=profile.profile_id, changes=script_changes)
    store.mark_started(profile_id=profile.profile_id, device_table=3, headless=False, has_proxy=True)
    store.update_profile(profile_id=profile.profile_id, changes={'tabs': ['https://a.example']})
    reloaded = Store(tmp_path)
    reloaded.load()
    saved = reloaded.get_profile('Shop')
    assert saved == store.get_profile('Shop')
    assert saved.model_dump(include=script_changes.keys()) == script_changes
    assert saved.tabs == ['https://a.example']
    assert saved.last_started_at


def test_settings_keep_changes_of_another_store(store: Store, tmp_path):
    """Два приложения с одной папкой: каждое пишет только свою настройку, чужая остаётся и видна обоим."""
    other = Store(tmp_path)
    other.load()
    other.update_settings({'ai_rules': 'Never subscribe'})
    store.update_settings({'theme': GuiTheme.DARK})
    assert (store.settings.ai_rules, store.settings.theme) == ('Never subscribe', GuiTheme.DARK)
    reloaded = Store(tmp_path)
    reloaded.load()
    assert reloaded.settings == store.settings


@pytest.mark.parametrize(
    ('file_names', 'has_run'),
    [
        (['Local State'], False),
        (['Local State', 'Default/Preferences'], False),
        (['Local State', 'Default/Preferences', 'Last Version'], True),
    ],
)
def test_imported_cookies_are_no_start(store: Store, file_names: list[str], has_run: bool):
    """Cookies, вставленные до первого запуска, приносят Local State, сорвавшийся запуск ещё и Preferences: сайты такой профиль не видели."""
    profile = store.save_profile(Profile(name='Shop'))
    for file_name in file_names:
        file_path = store.determine_browser_path(profile) / file_name
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.touch()
    assert store.has_browser_data(profile) is has_run


@pytest.mark.parametrize(
    ('file_names', 'has_data'),
    [
        ([], False),
        (['Local State'], False),
        (['Local State', 'Default/Cookies'], True),
        (['Local State', 'Default/Network/Cookies'], True),
        (['Default/History'], True),
        (['Last Version'], True),
    ],
)
def test_import_can_be_deleted(store: Store, file_names: list[str], has_data: bool):
    """Сброс данных доступен и до первого запуска, если в профиль уже вставили cookies или историю: ошибочный импорт можно убрать."""
    profile = store.save_profile(Profile(name='Shop'))
    for file_name in file_names:
        file_path = store.determine_browser_path(profile) / file_name
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.touch()
    assert store.has_saved_data(profile) is has_data


def test_old_fingerprint_comes_back(store: Store, monkeypatch: pytest.MonkeyPatch):
    """Профиль помнит отпечаток, который видели сайты: замена до запуска его не вытесняет, возврат даёт прежние поля."""
    profile = store.save_profile(Profile(
        name='Shop',
        seed=7,
        device='host',
        device_table=1,
        fingerprint_config={'gpu_vendor': 'Apple'},
        last_started_at=utc_now(),
    ))
    add_browser_data(store=store, profile=profile)
    for seed in (8, 9):
        store.renew_fingerprint(profile_id=profile.profile_id, seed=seed)
    assert store.bring_fingerprint_back(profile.profile_id) == profile
    store.renew_fingerprint(profile_id=profile.profile_id, seed=8)
    # Часы Windows до Python 3.13 идут шагом 15,6 мс: без сдвига замена и запуск получают одно время.
    monkeypatch.setattr('antidetect.store.utc_now', lambda: utc_now() + timedelta(seconds=1))
    store.mark_started(profile_id=profile.profile_id, device_table=DEVICE_TABLE, headless=False, has_proxy=True)
    assert store.renew_fingerprint(profile_id=profile.profile_id, seed=9).old_fingerprint.seed == 8


def test_own_values_come_back_before_start(store: Store):
    """Профиль ни разу не открывали, а экран в нём свой: возврат отдаёт его и после двух замен подряд, даже если сайты не видели."""
    own_screen = {'screen_width': 2560, 'screen_height': 1440}
    profile = store.save_profile(Profile(name='Shop', seed=7, fingerprint_config=own_screen | {'fonts': 'all'}))
    for seed in (8, 9):
        renewed = store.renew_fingerprint(profile_id=profile.profile_id, seed=seed)
        assert renewed.fingerprint_config == {'fonts': 'all'}
    assert store.bring_fingerprint_back(profile.profile_id) == profile


def test_seen_fingerprint_outlives_own_values(store: Store):
    """Сайты видели прежний отпечаток, потом человек задал экран и передумал: возвращается то, что видели сайты."""
    profile = store.save_profile(Profile(name='Shop', seed=7, last_started_at=utc_now()))
    add_browser_data(store=store, profile=profile)
    store.renew_fingerprint(profile_id=profile.profile_id, seed=8)
    store.update_profile(profile_id=profile.profile_id, changes={'fingerprint_config': {'battery': '0.82,charging'}})
    assert store.renew_fingerprint(profile_id=profile.profile_id, seed=9).old_fingerprint.seed == 7


def test_device_of_interrupted_start_is_unseen(store: Store):
    """Первый старт прервали до страницы: возвращать после нового отпечатка нечего."""
    profile = store.save_profile(Profile(name='Shop', seed=7))
    add_browser_data(store=store, profile=profile)
    assert store.renew_fingerprint(profile_id=profile.profile_id, seed=8).old_fingerprint is None


@pytest.mark.parametrize(
    ('changes', 'was_headless', 'old_seed'),
    [
        ({}, True, None),
        ({'last_started_at': '2027-01-01T00:00:00Z'}, False, None),
        ({'seed': 8, 'device': None}, True, 7),
        ({'seed': 8, 'device': None, 'last_started_at': '2027-01-01T00:00:00Z'}, False, 7),
    ],
)
def test_start_in_2_10_is_noticed(
    store: Store,
    tmp_path: Path,
    changes: dict,
    was_headless: bool,
    old_seed: int | None,
):
    """2.10 запустила профиль или дала ему новый отпечаток: старт был с окном, а прежний отпечаток можно вернуть."""
    profile = store.save_profile(Profile(name='Shop', seed=7, device='windows-rtx-3060'))
    add_browser_data(store=store, profile=profile)
    store.mark_started(profile_id=profile.profile_id, device_table=DEVICE_TABLE, headless=True, has_proxy=False)
    rewrite_as_2_10(tmp_path)
    add_to_file(tmp_path / 'profiles' / profile.profile_id / 'profile.json', changes)
    returned = open_store(tmp_path)
    saved = returned.update_profile(profile_id=profile.profile_id, changes={'notes': 'from 3.x'})
    assert saved.last_started_headless is was_headless
    assert (saved.old_fingerprint and saved.old_fingerprint.seed) == old_seed
    if old_seed:
        old = returned.bring_fingerprint_back(profile.profile_id)
        assert (old.seed, old.device, old.device_table) == (7, 'windows-rtx-3060', DEVICE_TABLE)


@pytest.mark.parametrize('has_proxy', [True, False])
def test_start_remembers_what_sites_saw(store: Store, has_proxy: bool):
    """Запуск без прокси забывает прежний выход: сайты видели уже другой адрес, и второй раз об этом не спрашивают."""
    exit_before = StickyExit(login_id='', geo=GeoInfo(ip='198.51.100.1', country_code='DE', timezone='Europe/Berlin'))
    profile = store.save_profile(Profile(name='Shop', sticky_exit=exit_before))
    saved = store.mark_started(profile_id=profile.profile_id, device_table=DEVICE_TABLE, headless=True, has_proxy=has_proxy)
    assert (saved.last_started_headless, saved.sticky_exit) == (True, exit_before if has_proxy else None)


@pytest.mark.parametrize('headless', [True, False])
def test_first_start_settles_screen(store: Store, headless: bool):
    """Экран выбирает первый запуск, второй другим способом его не меняет. Новый отпечаток выбирает заново."""
    profile = store.save_profile(Profile(name='Shop', seed=7))
    add_browser_data(store=store, profile=profile)
    for is_headless in (headless, not headless):
        store.mark_started(profile_id=profile.profile_id, device_table=DEVICE_TABLE, headless=is_headless, has_proxy=False)
        assert store.get_profile('Shop').claims_screen is headless
    renewed = store.renew_fingerprint(profile_id=profile.profile_id, seed=8)
    assert renewed.claims_screen is None
    assert store.bring_fingerprint_back(profile.profile_id).claims_screen is headless


@pytest.mark.parametrize('was_headless', [True, False])
@pytest.mark.parametrize('is_seen', [True, False])
def test_profile_of_4_2_keeps_last_screen(store: Store, tmp_path: Path, was_headless: bool, is_seen: bool):
    """До 5.0 экран зависел от способа запуска: профиль остаётся с тем, что сайты видели последним."""
    profile = store.save_profile(Profile(name='Shop', last_started_headless=was_headless, last_started_at=utc_now()))
    if is_seen:
        add_browser_data(store=store, profile=profile)
    path = tmp_path / 'profiles' / profile.profile_id / 'profile.json'
    fields = json.loads(path.read_text(encoding='utf-8'))
    del fields['claims_screen']
    path.write_text(json.dumps(fields), encoding='utf-8')
    assert open_store(tmp_path).get_profile('Shop').claims_screen is (was_headless if is_seen else None)


def test_old_profile_without_browser_stays_on_chrome(tmp_path, abs_state):
    """Профиль 2.x без поля browser остаётся на Google Chrome и после правки, хотя новым достаётся abs."""
    abs_state(has_abs=True)
    profile_path = tmp_path / 'profiles' / '0a1b2c3d' / 'profile.json'
    profile_path.parent.mkdir(parents=True)
    profile_path.write_text('{"profile_id": "0a1b2c3d", "name": "Old"}')
    manager = ProfileManager(tmp_path)
    old = manager.store.get_profile('Old')
    changed = manager.writer.change_profile(profile=old, fields=ProfileFields(tags=['shop'], notes='warm'))
    assert (old.browser, changed.browser) == (BrowserKind.CHROME, BrowserKind.CHROME)
    assert '"browser":"chrome"' in profile_path.read_text().replace(' ', '')
    assert manager.writer.create_profile(name='New', fields=ProfileFields()).browser is BrowserKind.ABS


def test_update_of_old_file_keeps_session_key(store: Store, tmp_path):
    """В файле 2.10.0 нет ключа сессии: сохраняется тот, с которым профиль уже загружен."""
    profile_file = tmp_path / 'profiles' / 'abc' / 'profile.json'
    profile_file.parent.mkdir()
    profile_file.write_text('{"profile_id": "abc", "name": "Old"}', encoding='utf-8')
    store.load()
    loaded = store.get_profile('Old')
    updated = store.update_profile(profile_id='abc', changes={'notes': 'new'})
    assert (updated.sticky_key, updated.device_table) == (loaded.sticky_key, 1)


@pytest.mark.parametrize(('refusals', 'is_saved'), [(3, True), (100, False)])
def test_file_open_elsewhere_replaced_later(
    store: Store,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    refusals: int,
    is_saved: bool,
):
    """Windows не заменяет файл, который кто-то читает: запись ждёт, а через секунду отдаёт ошибку."""
    answers = [PermissionError(13, 'Access is denied')] * refusals
    replace = os.replace

    def refuse(source, target):
        if answers:
            raise answers.pop()
        replace(source, target)

    path = tmp_path / 'settings.json'
    path.write_text('old', encoding='utf-8')
    monkeypatch.setattr('antidetect.store.os.replace', refuse)
    monkeypatch.setattr('antidetect.store.time.sleep', lambda _: None)
    monkeypatch.setattr('antidetect.store.sys.platform', 'win32')
    if is_saved:
        store.write_atomic(path=path, text='new')
    else:
        with pytest.raises(PermissionError):
            store.write_atomic(path=path, text='new')
    assert path.read_text(encoding='utf-8') == ('new' if is_saved else 'old')
    assert not list(tmp_path.glob('.tmp-*'))


def test_deletion_waits_for_lock(store: Store, tmp_path: Path):
    """Другой процесс пишет в папку профиля под замком: удаление ждёт, и папка потом не вернётся."""
    profile = store.save_profile(Profile(name='Shop'))
    profile_file = store.determine_profile_path(profile) / 'profile.json'
    with ThreadPoolExecutor() as executor:
        with open_store(tmp_path).lock_profiles():
            deletion = executor.submit(store.delete_profile, profile.profile_id)
            with pytest.raises(TimeoutError):
                deletion.result(timeout=0.2)
            assert profile_file.exists()
        deletion.result(timeout=10)
    assert not profile_file.parent.exists()


@pytest.mark.skipif(os.name == 'nt', reason='flock есть на macOS и Linux')
def test_folder_without_locks_works(store: Store, monkeypatch: pytest.MonkeyPatch):
    """Сетевая папка без flock: профили и прокси сохраняются без замка."""

    def refuse(*_):
        raise OSError(45, 'Operation not supported')

    monkeypatch.setattr('antidetect.store.fcntl.flock', refuse)
    profile = store.save_profile(Profile(name='Shop'))
    proxy_id = add_proxy(store, 'socks5://203.0.113.5:1080')
    assert store.update_profile(profile.profile_id, {'proxy_id': proxy_id}).proxy_id == proxy_id


def test_second_app_knows_about_first(tmp_path: Path):
    """Папка занята, пока жив процесс первого приложения. Он умер, и следующее приложение снова первое."""
    script = (
        'import sys, time\nfrom pathlib import Path\nfrom antidetect.store import Store\n'
        'store = Store(Path(sys.argv[1]))\nprint(store.is_first_app(), flush=True)\ntime.sleep(60)'
    )
    first = subprocess.Popen([sys.executable, '-c', script, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    store = Store(tmp_path)
    try:
        assert first.stdout.readline().strip() == 'True'
        assert not store.is_first_app()
    finally:
        first.kill()
        first.communicate()
    # Windows отдаёт замок убитого процесса не сразу.
    for _ in range(100):
        if store.is_first_app():
            break
        time.sleep(0.1)
    assert store.is_first_app()
    assert not Store(tmp_path).is_first_app()


def test_windows_lock_waits_longer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """LK_LOCK сам сдаётся через 10 секунд: приложение ждёт дальше, а другую ошибку диска не прячет."""
    busy = OSError(errno.EDEADLK, 'Resource deadlock avoided')
    locking = Mock(side_effect=[busy, busy, None, PermissionError(errno.EACCES, 'Permission denied')])
    monkeypatch.setattr('antidetect.store.msvcrt', SimpleNamespace(LK_LOCK=1, locking=locking), raising=False)
    with open(tmp_path / 'profiles.lock', 'a+b') as lock_file:
        Store._lock_windows(lock_file)
        assert locking.call_count == 3
        with pytest.raises(PermissionError):
            Store._lock_windows(lock_file)


@pytest.mark.parametrize(
    ('url', 'saved_url', 'last_port'),
    [
        ('http://bob:10-20@203.0.113.7:10000-10099', 'http://bob:10-20@203.0.113.7:10000', 10099),
        ('socks5://[2001:db8::1]:1000-1009', 'socks5://[2001:db8::1]:1000', 1009),
        ('http://bob:10-20@203.0.113.7:10000', 'http://bob:10-20@203.0.113.7:10000', None),
    ],
)
def test_port_range_saved_with_first_port(
    store: Store,
    tmp_path,
    url: str,
    saved_url: str,
    last_port: int | None,
):
    """В файле адрес с одним портом: версия 2.10.0 с диапазоном в адресе не открывает ни одной страницы."""
    proxy_id = add_proxy(store, url)
    raw_entry = json.loads((tmp_path / 'proxies.json').read_text(encoding='utf-8'))[0]
    assert (raw_entry['url'], raw_entry.get('last_port')) == (saved_url, last_port)
    reloaded = Store(tmp_path)
    reloaded.load()
    assert reloaded.get_proxy(proxy_id).url == url


def test_port_range_in_address_loads(tmp_path):
    """Файл с диапазоном прямо в адресе читается как есть."""
    raw_entry = {'proxy_id': 'abc', 'url': 'http://203.0.113.7:10000-10099'}
    (tmp_path / 'proxies.json').write_text(json.dumps([raw_entry]), encoding='utf-8')
    old_store = Store(tmp_path)
    old_store.load()
    assert old_store.parse_proxy(old_store.get_proxy('abc')).ports == range(10000, 10100)


def test_start_of_2_10_keeps_new_fields(store: Store, tmp_path):
    """2.10 стирает поля 3.0 из файлов: 3.0 возвращает их, а то, что сменила 2.10, не трогает."""
    proxy_id = add_proxy(store, 'http://bob:pw@203.0.113.7:10000-10099')
    store.update_proxy(proxy_id=proxy_id, changes={'sticky_template': '{user}-{session}', 'given_port': 10005})
    last_exit = StickyExit(login_id='abc')
    profile = store.save_profile(
        Profile(
            name='Shop',
            proxy_id=proxy_id,
            proxy_port=10005,
            sticky_session=True,
            sticky_exit=last_exit,
        ),
    )
    store.save_settings(store.settings.model_copy(update={'is_browser_chosen': True, 'theme': GuiTheme.DARK}))
    saved_entry = store.get_proxy(proxy_id)
    rewrite_as_2_10(tmp_path)
    add_to_file(tmp_path / 'profiles' / profile.profile_id / 'profile.json', {'notes': 'from 2.10'})
    add_to_file(tmp_path / 'proxies.json', {'label': 'from 2.10'})
    returned = open_store(tmp_path)
    assert returned.get_profile('Shop') == profile.model_copy(update={'notes': 'from 2.10'})
    assert returned.get_proxy(proxy_id) == saved_entry.model_copy(update={'label': 'from 2.10'})
    assert returned.settings == store.settings
    # Открытый GUI перечитывает прокси перед каждой правкой: диапазон не теряется и там.
    assert store.update_proxy(proxy_id=proxy_id, changes={'label': 'x'}).url == saved_entry.url


def test_times_survive_2_10_on_coarse_clock(store: Store, tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Часы Windows до Python 3.13 идут шагом 15,6 мс: время, равное «сейчас», возвращается после 2.10 прежним."""
    now = utc_now()

    class StoppedClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return now

    with monkeypatch.context() as patch:
        patch.setattr('antidetect.structures.datetime', StoppedClock)
        geo = GeoInfo(ip='198.51.100.7', country_code='PL', timezone='Europe/Warsaw')
        profile = store.save_profile(Profile(name='Shop', sticky_exit=StickyExit(login_id='abc', geo=geo)))
        add_browser_data(store, profile)
        store.mark_started(profile_id=profile.profile_id, device_table=DEVICE_TABLE, headless=False, has_proxy=True)
        profile = store.renew_fingerprint(profile_id=profile.profile_id, seed=7)
    rewrite_as_2_10(tmp_path)
    returned = open_store(tmp_path).get_profile('Shop')
    assert (returned.old_fingerprint.replaced_at, returned.sticky_exit.geo.checked_at) == (now, now)
    assert returned == profile


def test_throwaway_used_in_2_10_stays(store: Store, tmp_path):
    """
    Одноразовый профиль остался после падения 3.0, и его записала 2.10, где он выглядит обычным: юзер мог
    войти там на сайт. 3.0 больше не считает его и его прокси одноразовыми и не удаляет.
    """
    pasted = store.parser.parse_lines('203.0.113.10:1080')[0]
    [entry] = store.add_pasted(pasted=pasted, tags=[], is_throwaway=True)
    fields = {'throwaway': True, 'sticky_session': True, 'proxy_id': entry.proxy_id}
    store.save_profile(Profile(name='once', **fields))
    assert open_store(tmp_path).get_profile('once').throwaway
    rewrite_as_2_10(tmp_path)
    returned = open_store(tmp_path)
    returned.delete_throwaway_proxies()
    kept = returned.get_profile('once')
    assert (kept.throwaway, kept.sticky_session) == (False, True)
    assert [entry.throwaway for entry in returned.list_proxies()] == [False]


def test_port_of_profile_from_2_10_stays_taken(store: Store, tmp_path):
    """2.10 стёрла порт из profile.json: другому профилю этот порт не достаётся."""
    proxy_id = add_proxy(store, 'http://203.0.113.7:10000-10001')
    store.save_profile(Profile(name='Shop', proxy_id=proxy_id, proxy_port=10000))
    rewrite_as_2_10(tmp_path)
    with open_store(tmp_path).lock_ports(proxy_id) as free_ports:
        assert free_ports.draw(spent_ports=set()) == 10001


def test_new_address_in_2_10_forgets_range(store: Store, tmp_path):
    """В 2.10 прокси дали другой адрес: последний порт прежнего диапазона к нему не относится."""
    proxy_id = add_proxy(store, 'http://203.0.113.7:10000-10099')
    rewrite_as_2_10(tmp_path)
    add_to_file(tmp_path / 'proxies.json', {'url': 'http://203.0.113.8:8080'})
    assert open_store(tmp_path).get_proxy(proxy_id).url == 'http://203.0.113.8:8080'


@pytest.mark.parametrize('field_name', ['stops_on_new_ip', 'stops_pages_on_new_ip'])
def test_gone_switch_of_pages_loads(tmp_path: Path, field_name: str):
    """Остановка страниц при новом IP включена в файле прежней версии: он читается молча, остальное на месте и пишется дальше."""
    (tmp_path / 'settings.json').write_text(f'{{"restore_tabs": false, "{field_name}": true}}', encoding='utf-8')
    store = open_store(tmp_path)
    assert (store.settings.restore_tabs, store.broken_paths) == (False, set())
    store.update_settings({'never_own_ip': True})
    settings = open_store(tmp_path).settings
    assert (settings.restore_tabs, settings.never_own_ip) == (False, True)


def test_start_page_setting_is_optional(tmp_path):
    """settings.json из 3.0.1 без настройки нового окна читается: окно открывает страницу профиля."""
    (tmp_path / 'settings.json').write_text('{"restore_tabs": false}', encoding='utf-8')
    settings = open_store(tmp_path).settings
    assert (settings.restore_tabs, settings.start_page, settings.start_urls) == (False, StartPageKind.PROFILE, [])


def test_start_page_setting_survives_2_10(store: Store, tmp_path):
    """2.10 стирает незнакомую настройку нового окна, после возврата она на месте."""
    settings = Settings(start_page=StartPageKind.ADDRESSES, start_urls=['shop.example'])
    store.save_settings(settings)
    rewrite_as_2_10(tmp_path)
    assert open_store(tmp_path).settings == settings


def test_defaults_need_no_extra_files(store: Store, tmp_path):
    """Пока новых функций не включали, лишних файлов рядом нет, а вернули как было — в файле пусто."""
    proxy_id = add_proxy(store, 'http://203.0.113.7:10000')
    profile = store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    store.save_settings(store.settings)
    assert not list(tmp_path.rglob('*-extra.json'))
    store.update_profile(profile_id=profile.profile_id, changes={'sticky_session': True})
    assert len(list(tmp_path.rglob('*-extra.json'))) == 1
    store.update_profile(profile_id=profile.profile_id, changes={'sticky_session': False})
    assert [path.read_text(encoding='utf-8') for path in tmp_path.rglob('*-extra.json')] == ['{}']


def test_fields_of_newer_version_survive(store: Store, tmp_path):
    """Поля, которые запишет 3.1, остаются в файлах после правок 3.0, во вложенных записях тоже."""
    proxy_id = add_proxy(store, 'http://203.0.113.7:10000-10099')
    store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=True))
    profile = store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    store.save_settings(store.settings)
    profile_file = tmp_path / 'profiles' / profile.profile_id / 'profile.json'
    paths = [profile_file, tmp_path / 'proxies.json', tmp_path / 'settings.json']
    for path in paths:
        add_to_file(path, {'color': 'red'})
    saved_check = json.loads(paths[1].read_text(encoding='utf-8'))[0]['check']
    add_to_file(paths[1], {'check': saved_check | {'speed': 5}})
    older = open_store(tmp_path)
    older.mark_started(profile_id=profile.profile_id, device_table=DEVICE_TABLE, headless=False, has_proxy=True)
    older.update_proxy(proxy_id=proxy_id, changes={'label': 'x'})
    older.save_settings(older.settings.model_copy(update={'restore_tabs': False}))
    records = [json.loads(path.read_text(encoding='utf-8')) for path in paths]
    assert [record[0]['color'] if isinstance(record, list) else record['color'] for record in records] == ['red'] * 3
    assert records[1][0]['check']['speed'] == 5
    assert (records[1][0]['label'], records[2]['restore_tabs']) == ('x', False)


def test_unknown_value_keeps_other_fields(store: Store, tmp_path):
    """Значение, которое знает только 3.1, не уносит с собой весь файл: прокси и настройки на месте."""
    proxy_id = add_proxy(store, 'http://203.0.113.7:10000')
    store.save_settings(store.settings.model_copy(update={'gui_port': 9000}))
    add_to_file(tmp_path / 'proxies.json', {'check': {'is_ok': False, 'failure': 'from the future'}})
    add_to_file(tmp_path / 'settings.json', {'theme': 'sepia'})
    older = open_store(tmp_path)
    assert older.get_proxy(proxy_id).url == 'http://203.0.113.7:10000'
    assert older.get_proxy(proxy_id).check is None
    assert (older.settings.gui_port, older.settings.theme) == (9000, GuiTheme.SYSTEM)
    assert not list(tmp_path.glob('*.broken-*'))


@pytest.mark.parametrize('url', ['http://:8080', 'http://2001:db8@:1', 'http://shop.example/list:80'])
def test_line_that_is_no_proxy_leads_nowhere(store: Store, tmp_path, url: str):
    """
    До 5.0 ':8080', '2001:db8::1' и 'shop.example/list:80' сохранялись как прокси.

    Такая запись видна в списке, никуда не ведёт и не мешает остальным, а её текст в файле цел: его можно исправить.
    """
    line_id = add_proxy(store, 'http://203.0.113.5:8080')
    add_to_file(tmp_path / 'proxies.json', {'url': url})
    reloaded = open_store(tmp_path)
    good_id = add_proxy(reloaded, 'http://203.0.113.6:8080')
    assert add_proxy(reloaded, 'http://203.0.113.6:8080') == good_id
    reloaded.update_proxy(proxy_id=line_id, changes={'label': 'old line'})
    line, good = open_store(tmp_path).list_proxies()
    assert (line.url, line.label, reloaded.parse_proxy(line).url) == (url, 'old line', BROKEN_PROXY_URL)
    assert reloaded.parse_proxy(good).url == 'http://203.0.113.6:8080'
    fixed = reloaded.update_proxy(proxy_id=line_id, changes={'url': 'http://203.0.113.7:8080'})
    assert reloaded.parse_proxy(fixed).host == '203.0.113.7'


def test_copied_folder_does_not_hide_profile(store: Store):
    """Папку профиля скопировали рядом руками, id в ней прежний: список показывает профиль, а не старую копию."""
    profile = store.save_profile(Profile(name='Shop'))
    folder = store.determine_profile_path(profile)
    shutil.copytree(folder, folder.with_name(f'{folder.name} copy'))
    store.update_profile(profile_id=profile.profile_id, changes={'name': 'Shop DE'})
    assert [shown.name for shown in open_store(store.data_path).list_profiles()] == ['Shop DE']


def test_deleted_proxy_has_entry_for_2_10(store: Store, tmp_path):
    """2.10 не открывается, если прокси профиля нет в файле: там запись с адресом, который не работает."""
    proxy_id = add_proxy(store, 'socks5://203.0.113.5:1080')
    profile = store.save_profile(Profile(name='Shop', proxy_id=proxy_id))
    store.delete_proxies([proxy_id])
    raw_entries = json.loads((tmp_path / 'proxies.json').read_text(encoding='utf-8'))
    assert [(raw_entry['proxy_id'], raw_entry['url']) for raw_entry in raw_entries] == [(proxy_id, DELETED_PROXY_URL)]
    rewrite = open_store(tmp_path)
    assert rewrite.list_proxies() == []
    rewrite.update_profile(profile_id=profile.profile_id, changes={'proxy_id': None})
    add_proxy(rewrite, 'socks5://203.0.113.6:1080')
    assert len(json.loads((tmp_path / 'proxies.json').read_text(encoding='utf-8'))) == 1


def make_old_folder(path: Path) -> dict[str, str]:
    """Папка данных 2.10 с профилем, прокси и настройками: тексты файлов по путям внутри папки."""
    old_store = open_store(path)
    old_store.save_profile(Profile(name='Shop', proxy_id=add_proxy(old_store, 'socks5://203.0.113.5:1080')))
    old_store.save_settings(old_store.settings)
    rewrite_as_2_10(path)
    (path / 'version.json').unlink()

    return {
        file_path.relative_to(path).as_posix(): file_path.read_text(encoding='utf-8')
        for file_path in path.rglob('*.json')
    }


def test_first_start_of_release_copies_files(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Перед первым стартом каждой новой версии файлы копируются один раз, перед возвратом на старую нет."""
    old_files = make_old_folder(tmp_path)
    (tmp_path / 'proxies.json').chmod(0o600)
    for version in ('3.0.0', '3.0.0', '3.0.2', '3.1.0', '3.0.5'):
        monkeypatch.setattr('antidetect.__version__', version)
        open_store(tmp_path)
    backup_path = tmp_path / 'backups' / 'before-3.0.0'
    copied = {
        file_path.relative_to(backup_path).as_posix(): file_path.read_text(encoding='utf-8')
        for file_path in backup_path.rglob('*.json')
    }
    assert copied == old_files
    # Пароли прокси в копии открыты не шире, чем в самом файле.
    assert (backup_path / 'proxies.json').stat().st_mode == (tmp_path / 'proxies.json').stat().st_mode
    assert str(tmp_path) in (backup_path / 'README.txt').read_text(encoding='utf-8')
    old_version_by_copy = {
        path.parent.name: re.search(r'"antidetect\[native]==(\S+)"', path.read_text(encoding='utf-8'))[1]
        for path in (tmp_path / 'backups').glob('*/README.txt')
    }
    assert old_version_by_copy == {'before-3.0.0': '2.10.0', 'before-3.0.2': '3.0.0', 'before-3.1.0': '3.0.2'}


def test_copy_has_tasks_without_their_runs(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """В копии перед обновлением есть задачи, списки и заметки о сайтах с прежними правами, а прогонов нет."""
    make_old_folder(tmp_path)
    kept_names = ['ai/lists/emails.txt', 'ai/sites.json', 'ai/t1/task.json']
    for name in (*kept_names, 'ai/t1/r1/run.json', 'ai/t1/r1/step-1.webp'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('kept', encoding='utf-8')
        path.chmod(0o600)
    monkeypatch.setattr('antidetect.__version__', '3.2.0')
    open_store(tmp_path)
    copy_path = tmp_path / 'backups' / 'before-3.2.0'
    copies = [path for path in copy_path.glob('ai/**/*') if path.is_file()]
    assert sorted(path.relative_to(copy_path).as_posix() for path in copies) == kept_names
    assert {path.stat().st_mode for path in copies} == {(tmp_path / 'ai/sites.json').stat().st_mode}


def test_update_is_new_until_user_knows(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Папку обновлённой версии первой открыла консоль: окно всё равно скажет о версии, и только один раз."""
    make_old_folder(tmp_path)
    monkeypatch.setattr('antidetect.__version__', '3.0.0')
    open_store(tmp_path)
    gui_store = open_store(tmp_path)
    assert gui_store.is_updated()
    gui_store.forget_update()
    assert not open_store(tmp_path).is_updated()
    monkeypatch.setattr('antidetect.__version__', '3.0.1')
    assert open_store(tmp_path).is_updated()


def test_version_before_update_is_known(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Обновление, о котором окно не сказало, считается вместе со следующим, а 2.10 и возврат на старую версию нет."""
    make_old_folder(tmp_path)
    old_versions: list[str | None] = []
    for version, is_announced in (('3.0.0', True), ('3.1.0', False), ('3.2.0', True), ('3.3.0', True), ('3.2.0', True)):
        monkeypatch.setattr('antidetect.__version__', version)
        data_store = open_store(tmp_path)
        if is_announced:
            data_store.forget_update()
        old_versions.append(data_store.find_old_version())
    assert old_versions == [None, '3.0.0', '3.0.0', '3.2.0', None]


@pytest.mark.parametrize('is_announced', [False, True])
def test_older_version_keeps_mark_of_newer(tmp_path, monkeypatch: pytest.MonkeyPatch, is_announced: bool):
    """Папку открывала версия новее: старая её называет, не говорит «Updated» и отметку не занижает."""
    monkeypatch.setattr('antidetect.__version__', '3.1.0')
    open_store(tmp_path).save_profile(Profile(name='Shop'))
    monkeypatch.setattr('antidetect.__version__', '3.2.0')
    newer = open_store(tmp_path)
    if is_announced:
        newer.forget_update()
    assert (newer.find_newer_version(), newer.is_updated()) == (None, not is_announced)
    monkeypatch.setattr('antidetect.__version__', '3.1.0')
    older = open_store(tmp_path)
    older.forget_update()
    assert (older.find_newer_version(), older.is_updated()) == ('3.2.0', False)
    monkeypatch.setattr('antidetect.__version__', '3.2.0')
    assert open_store(tmp_path).is_updated() is not is_announced


def test_new_folder_has_no_copy(tmp_path):
    """В новой папке копировать нечего, и о версии говорить нечего."""
    new_store = open_store(tmp_path)
    new_store.save_profile(Profile(name='Shop'))
    assert not new_store.is_updated()
    assert not open_store(tmp_path).is_updated()
    assert not (tmp_path / 'backups').exists()


def test_failed_copy_does_not_stop_start(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Диск полон: приложение открывается без копии, а следующий старт пробует снова."""
    make_old_folder(tmp_path)

    def refuse(*_):
        raise OSError(errno.ENOSPC, 'No space left on device')

    with monkeypatch.context() as patch:
        patch.setattr('antidetect.store.shutil.copy2', refuse)
        assert open_store(tmp_path).find_profile('Shop')
    assert not (tmp_path / 'version.json').exists()
    open_store(tmp_path)
    assert list((tmp_path / 'backups').rglob('profile.json'))


@pytest.mark.parametrize('file_name', ['proxies.json', 'settings.json'])
def test_broken_file_set_aside(tmp_path, file_name: str):
    """Пустой или битый файл не мешает запуску и остаётся рядом под другим именем."""
    (tmp_path / file_name).write_text('', encoding='utf-8')
    broken_store = Store(tmp_path)
    broken_store.load()
    assert broken_store.list_proxies() == []
    assert not (tmp_path / file_name).exists()
    assert len(list(tmp_path.glob(f'{file_name}.broken-*'))) == 1


@pytest.mark.parametrize(
    ('pattern', 'fields'),
    [
        ('proxies.json', {'label': 'Shop \ud83d', 'tags': ['berlin']}),
        ('proxies.json', {'tags': ['Shop \ud83d', 'berlin']}),
        ('profiles/*/profile.json', {'notes': 'Shop \ud83d'}),
        ('settings.json', {'abs_path': 'Shop \ud83d'}),
        ('settings-extra.json', {'start_urls': ['Shop \ud83d']}),
    ],
)
def test_half_of_emoji_in_file_is_replaced(store: Store, tmp_path: Path, pattern: str, fields: dict):
    """Половина эмодзи, записанная прежней версией, не давала окну открыться: теперь на её месте «?»."""
    store.save_settings(Settings(start_page=StartPageKind.ADDRESSES, start_urls=['shop.example']))
    store.save_profile(Profile(name='shop-1', proxy_id=add_proxy(store, 'http://1.2.3.4:8080')))
    add_to_file(next(tmp_path.glob(pattern)), fields)
    # Поля из settings-extra.json берутся, только когда settings.json записала 2.10.
    rewrite_as_2_10(tmp_path)
    opened = open_store(tmp_path)
    records = [opened.settings, *opened.list_proxies(), *opened.list_profiles()]
    assert '"Shop ?"' in ''.join(record.model_dump_json() for record in records)


def test_failed_check_keeps_last_location(store: Store):
    """Неудачная проверка сохраняет ошибку, но не стирает последнее известное место и слова, что IP меняется."""
    proxy_id = add_proxy(store, 'socks5://1.2.3.4:1080')
    geo = GeoInfo(ip='1.2.3.4', country_code='DE', timezone='Europe/Berlin')
    store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=True, geo=geo, latency_ms=80, ip_changes=True))
    store.save_proxy_check(proxy_id=proxy_id, check=ProxyCheck(is_ok=False, error='timeout'))
    check = store.get_proxy(proxy_id).check
    assert (check.is_ok, check.ip_changes) == (False, True)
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
    source = store.save_profile(
        Profile(
            name='Shop',
            proxy_id=proxy_id,
            tags=['shop'],
            tabs=['https://a.example'],
            lean=True,
        ),
    )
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
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: None)
    manager = ProfileManager(tmp_path)
    assert manager.store.settings.default_browser is BrowserKind.CHROMIUM


def test_chrome_installed_later_leaves_abs(tmp_path, monkeypatch: pytest.MonkeyPatch, abs_state: Callable[[bool], None]):
    """Google Chrome поставили после приложения, например ради Widevine: новые профили остаются на abs."""
    abs_state(has_abs=True)
    for chrome_path in (None, '/opt/chrome'):
        monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _, path=chrome_path: path)
        settings = ProfileManager(tmp_path).store.settings
        assert ChromeSetup(settings).determine_default_browser() is BrowserKind.ABS


@pytest.mark.parametrize(('abs_target', 'browser'), [('macos-arm64', BrowserKind.ABS), (None, BrowserKind.CHROME)])
@pytest.mark.parametrize('version', ['2.10', '3.0', None])
def test_chrome_installed_later_leaves_chromium(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    abs_target: str | None,
    browser: BrowserKind,
    version: str | None,
):
    """Chromium записало само приложение, пока Google Chrome не было. После его установки это не выбор человека."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: abs_target)
    if version:
        saved = {'default_browser': 'chromium', 'restore_tabs': True}
        saved |= {'is_browser_chosen': False} if version == '3.0' else {}
        (tmp_path / 'settings.json').write_text(json.dumps(saved), encoding='utf-8')
    for chrome_path in (None, '/opt/chrome'):
        monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _, path=chrome_path: path)
        setup = ChromeSetup(ProfileManager(tmp_path).store.settings)
    assert setup.determine_default_browser(can_download=True) is browser


def test_read_only_folder_opens(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Папка данных только для чтения или диск полон: отметка о Chromium не сохранится, а команды работают."""
    (tmp_path / 'settings.json').write_text('{"default_browser": "chromium"}', encoding='utf-8')
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _: None)
    monkeypatch.setattr(Store, 'save_settings', Mock(side_effect=PermissionError(13, 'Permission denied')))
    assert ProfileManager(tmp_path).store.settings.default_browser is BrowserKind.CHROMIUM


def test_chromium_beside_chrome_is_picked(tmp_path, monkeypatch: pytest.MonkeyPatch, abs_state: Callable[[bool], None]):
    """Chromium, записанный 2.10 рядом с Google Chrome, выбрал человек."""
    abs_state(has_abs=True)
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _: '/opt/chrome')
    (tmp_path / 'settings.json').write_text('{"default_browser": "chromium"}', encoding='utf-8')
    setup = ChromeSetup(ProfileManager(tmp_path).store.settings)
    assert setup.determine_default_browser() is BrowserKind.CHROMIUM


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
    old_path = store.detach_browser_data(profile_id=profile.profile_id, changes={'seed': 42})
    assert not browser_path.exists()
    assert (old_path / 'Default').is_dir()
    assert old_path.parent == browser_path.parent
    detached = store.get_profile(profile.profile_id)
    assert (detached.tabs, detached.seed) == ([], 42)


def test_browser_data_returns_after_failed_save(store: Store, monkeypatch: pytest.MonkeyPatch):
    """Диск полон, profile.json не записать: папка браузера снова на месте, профиль прежний."""
    profile = store.save_profile(Profile(name='Shop', tabs=['https://a.example']))
    browser_path = store.determine_browser_path(profile)
    (browser_path / 'Default').mkdir(parents=True)

    def refuse(*_):
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr('antidetect.store.os.replace', refuse)
    with pytest.raises(OSError, match='No space'):
        store.detach_browser_data(profile_id=profile.profile_id, changes={'seed': 42})
    assert (browser_path / 'Default').is_dir()
    assert store.get_profile(profile.profile_id) == profile
    assert sorted(path.name for path in browser_path.parent.iterdir()) == ['browser', 'profile.json']


def test_browser_data_detach_keeps_legacy_folder(store: Store, tmp_path):
    """Папка 1.x остаётся на диске как была: профиль только отвязывается от неё."""
    legacy_path = tmp_path / 'Old profile'
    (legacy_path / 'Default').mkdir(parents=True)
    profile = store.save_profile(Profile(name='Old', data_dir=str(legacy_path)))
    assert store.detach_browser_data(profile_id=profile.profile_id, changes={}) is None
    assert (legacy_path / 'Default').is_dir()
    detached = store.get_profile(profile.profile_id)
    assert detached.data_dir is None
    assert store.determine_browser_path(detached) != legacy_path


def test_new_profile_takes_free_device(store: Store, monkeypatch: pytest.MonkeyPatch):
    """Новый профиль берёт устройство, которого нет у других, а seed, заданный вручную, не меняется."""
    monkeypatch.setattr(DeviceCatalog, 'draw_seed', lambda _, profile, others: 100 + len(others))
    assert store.save_profile(Profile(name='First')).seed == 100
    second = store.save_profile(Profile(name='Second'))
    assert second.seed == 101
    assert store.save_profile(Profile(name='Own', seed=7)).seed == 7
    assert store.update_profile(profile_id=second.profile_id, changes={'notes': 'x'}).seed == 101


@pytest.mark.parametrize('platform', [FingerprintPlatform.MACOS, FingerprintPlatform.LINUX])
def test_new_fingerprint_shows_another_device(store: Store, host_mac: Callable, platform: FingerprintPlatform):
    """New fingerprint даёт профилю другое устройство, а не то же ещё раз."""
    profile = store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_platform=platform))
    device = store.catalog.determine_device(profile=profile, platform=platform)
    for _ in range(20):
        draft = profile.model_copy(update={'seed': store.draw_seed(profile)})
        drawn = store.catalog.determine_device(profile=draft, platform=platform)
        assert (drawn.gpu_renderer, drawn.hardware_concurrency) != (device.gpu_renderer, device.hardware_concurrency)


def test_throwaway_proxy_of_saved_profile_stays(store: Store):
    """
    Прокси одноразового профиля взял обычный профиль, в том числе из другого процесса: уборка его не
    трогает и снимает пометку, а ничей удаляет.
    """
    pasted = store.parser.parse_lines('203.0.113.10:1080\n203.0.113.11:1080\n203.0.113.12:1080')[0]
    entries = store.add_pasted(pasted=pasted, tags=[], is_throwaway=True)
    store.save_profile(Profile(name='once', throwaway=True, proxy_id=entries[0].proxy_id))
    other = Store(store.data_path)
    other.load()
    other.save_profile(Profile(name='shop', proxy_id=entries[1].proxy_id))
    store.delete_throwaway_proxies()
    left = {entry.proxy_id: entry.throwaway for entry in store.list_proxies()}
    assert left == {entries[0].proxy_id: True, entries[1].proxy_id: False}


def test_readded_proxy_outlives_throwaway(store: Store):
    """Адрес одноразового профиля добавил другой процесс: его запись уже обычная, хотя у нас в памяти старая."""
    pasted = store.parser.parse_lines('203.0.113.10:1080:bob:pw')[0]
    store.add_pasted(pasted=pasted, tags=[], is_throwaway=True)
    other = Store(store.data_path)
    other.load()
    other.add_pasted(pasted=pasted, tags=[])
    store.delete_throwaway_proxies()
    assert [entry.throwaway for entry in store.list_proxies()] == [False]
