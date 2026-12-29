import pickle
import shutil
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from antidetect.legacy import LegacyConverter
from antidetect.legacy.unpickler import LegacyUnpickler
from antidetect.store import ProxyNotFoundError, Store
from antidetect.structures import Profile

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'


@dataclass
class ScreenFingerprint:
    width: int
    height: int


@dataclass
class NavigatorFingerprint:
    userAgent: str
    platform: str


@dataclass
class Fingerprint:
    screen: ScreenFingerprint
    navigator: NavigatorFingerprint


@dataclass
class LegacyProxy:
    server: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None


@dataclass
class LegacyProfile:
    fingerprint: Fingerprint
    proxy: LegacyProxy | None = None
    page_urls: list = field(default_factory=list)


def write_legacy_pickle(path: Path, profiles: dict):
    """Пишет profiles.pkl так, как его писала версия 1.x, и убирает её модули из sys.modules."""
    modules = {
        'profile_manager': types.ModuleType('profile_manager'),
        'profile_manager.structures': types.ModuleType('profile_manager.structures'),
        'browserforge': types.ModuleType('browserforge'),
        'browserforge.fingerprints': types.ModuleType('browserforge.fingerprints'),
        'browserforge.fingerprints.generator': types.ModuleType('browserforge.fingerprints.generator'),
    }
    placement = {
        'profile_manager.structures': {'Proxy': LegacyProxy, 'Profile': LegacyProfile},
        'browserforge.fingerprints.generator': {
            'ScreenFingerprint': ScreenFingerprint,
            'NavigatorFingerprint': NavigatorFingerprint,
            'Fingerprint': Fingerprint,
        },
    }
    originals = {cls: (cls.__module__, cls.__qualname__) for classes in placement.values() for cls in classes.values()}
    for module_name, classes in placement.items():
        for class_name, cls in classes.items():
            cls.__module__ = module_name
            cls.__qualname__ = class_name
            setattr(modules[module_name], class_name, cls)
    sys.modules.update(modules)
    try:
        path.write_bytes(pickle.dumps(profiles))
    finally:
        for module_name in modules:
            sys.modules.pop(module_name)
        for cls, (module_name, qualname) in originals.items():
            cls.__module__ = module_name
            cls.__qualname__ = qualname


def make_fingerprint() -> Fingerprint:
    """Отпечаток browserforge, который подставляла версия 1.x."""
    return Fingerprint(ScreenFingerprint(1920, 1080), NavigatorFingerprint(USER_AGENT, 'Win32'))


@pytest.fixture
def legacy_path(tmp_path) -> Path:
    """Папка user_data версии 1.x с двумя профилями, у одного прокси и вкладки."""
    (tmp_path / 'work' / 'Default').mkdir(parents=True)
    write_legacy_pickle(
        tmp_path / 'profiles.pkl',
        {
            'work': LegacyProfile(
                make_fingerprint(),
                LegacyProxy('socks5://10.0.0.1', 1080, 'user', 'secret'),
                ['https://mail.example/', 'https://shop.example/'],
            ),
            'shop': LegacyProfile(make_fingerprint()),
        },
    )

    return tmp_path


def convert(path: Path) -> tuple[Store, list[Profile]]:
    """Загружает хранилище и запускает конвертер, как это делает старт приложения."""
    store = Store(path)
    store.load()

    return store, LegacyConverter(store).convert()


def test_convert_keeps_proxy_tabs_and_browser_data(legacy_path: Path):
    """Профиль 1.x становится профилем 2.0 с прокси в пуле, вкладками и старой папкой браузера."""
    store, converted = convert(legacy_path)
    assert sorted(profile.name for profile in converted) == ['shop', 'work']
    work = store.get_profile('work')
    assert work.tags == ['1.x']
    assert work.tabs == ['https://mail.example/', 'https://shop.example/']
    assert work.data_dir == str(legacy_path / 'work')
    assert work.legacy.user_agent == USER_AGENT
    assert work.legacy.screen_width == 1920
    proxy = store.get_proxy(work.proxy_id)
    assert proxy.url == 'socks5://user:secret@10.0.0.1:1080'
    assert proxy.tags == ['1.x']
    shop = store.get_profile('shop')
    assert shop.proxy_id is None
    assert shop.data_dir is None
    assert store.settings.legacy_converted == 2


def test_convert_runs_once_and_leaves_pickle_untouched(legacy_path: Path):
    """Повторный старт ничего не добавляет, удалённый профиль не возвращается, profiles.pkl цел."""
    pickle_bytes = (legacy_path / 'profiles.pkl').read_bytes()
    store, _ = convert(legacy_path)
    store.delete_profile(store.get_profile('shop').profile_id)
    store, converted_again = convert(legacy_path)
    assert converted_again == []
    assert [profile.name for profile in store.list_profiles()] == ['work']
    assert (legacy_path / 'profiles.pkl').read_bytes() == pickle_bytes


@pytest.mark.parametrize('is_copied', [False, True])
def test_moved_folder_keeps_old_logins(legacy_path: Path, tmp_path_factory: pytest.TempPathFactory, is_copied: bool):
    """Папку данных перенесли или скопировали: профиль 1.x открывает свою папку браузера на новом месте, а не старый путь."""
    convert(legacy_path)
    moved_path = tmp_path_factory.mktemp('moved') / 'data'
    if is_copied:
        shutil.copytree(legacy_path, moved_path)
    else:
        shutil.move(legacy_path, moved_path)
    store, converted = convert(moved_path)
    assert converted == []
    assert store.determine_browser_path(store.get_profile('work')) == moved_path / 'work'


@pytest.mark.parametrize('content', ['', '\0' * 90, '{"profile_id_by_name": {"wo'], ids=['empty', 'zeros', 'cut'])
def test_damaged_list_of_converted(legacy_path: Path, content: str):
    """legacy.json сломан: приложение открывается, и профили 1.x в нём не двоятся."""
    profile_by_name = {profile.name: profile for profile in convert(legacy_path)[0].list_profiles()}
    (legacy_path / 'legacy.json').write_text(content, encoding='utf-8')
    profiles = convert(legacy_path)[0].list_profiles()
    assert len(profiles) == len(profile_by_name)
    assert {profile.name: profile for profile in profiles} == profile_by_name


def test_convert_renames_on_name_clash(legacy_path: Path):
    """Если профиль 2.0 с таким именем уже есть, профиль 1.x получает суффикс."""
    store = Store(legacy_path)
    store.load()
    store.save_profile(Profile(name='work'))
    LegacyConverter(store).convert()
    assert sorted(profile.name for profile in store.list_profiles()) == ['shop', 'work', 'work 2']


@pytest.mark.parametrize('saved_count', [0, 1, 2])
def test_killed_convert_goes_on(legacy_path: Path, monkeypatch: pytest.MonkeyPatch, saved_count: int):
    """Перенос убили посередине или прямо перед записью итога: следующий старт доделывает его без двойников."""
    save_profile = Store.save_profile
    write_atomic = Store.write_atomic
    saved_names = []

    def save_until_killed(store: Store, profile: Profile) -> Profile:
        if len(saved_names) == saved_count:
            raise KeyboardInterrupt

        saved_names.append(profile.name)

        return save_profile(store, profile)

    def write_until_killed(path: Path, text: str):
        if path.name == 'legacy.json':
            raise KeyboardInterrupt

        write_atomic(path=path, text=text)

    with monkeypatch.context() as patch:
        patch.setattr(Store, 'save_profile', save_until_killed)
        patch.setattr(Store, 'write_atomic', staticmethod(write_until_killed))
        with pytest.raises(KeyboardInterrupt):
            convert(legacy_path)
    store, _ = convert(legacy_path)
    assert sorted(profile.name for profile in store.list_profiles()) == ['shop', 'work']
    assert store.settings.legacy_converted == 2
    assert convert(legacy_path)[1] == []


def test_two_programs_convert_once(legacy_path: Path):
    """GUI и скрипт стартуют на папке 1.x вместе: переносит один, второй видит его профили."""
    stores = [Store(legacy_path), Store(legacy_path)]
    for store in stores:
        store.load()
    converted = [LegacyConverter(store).convert() for store in stores]
    assert [len(profiles) for profiles in converted] == [2, 0]
    assert len(stores[1].list_profiles()) == 2


class Planted:
    """Объект, который при распаковке pickle вызвал бы eval."""

    def __reduce__(self):
        return eval, ('1 + 1',)


def test_unpickler_refuses_foreign_globals(tmp_path: Path):
    """Подложенный profiles.pkl с eval не выполняется: распаковщик отказывается его читать."""
    planted_path = tmp_path / 'profiles.pkl'
    planted_path.write_bytes(pickle.dumps({'evil': Planted()}))
    with planted_path.open('rb') as planted_file, pytest.raises(pickle.UnpicklingError):
        LegacyUnpickler(planted_file).load()


@pytest.mark.parametrize('cut', [False, True])
def test_convert_skips_unreadable_pickle(legacy_path: Path, cut: bool):
    """Обрезанный или подложенный profiles.pkl не мешает старту: профилей 1.x просто нет."""
    pickle_path = legacy_path / 'profiles.pkl'
    if cut:
        pickle_path.write_bytes(pickle_path.read_bytes()[:100])
    else:
        pickle_path.write_bytes(pickle.dumps({'evil': Planted()}))
    store, converted = convert(legacy_path)
    assert converted == []
    assert store.list_profiles() == []


@pytest.mark.parametrize(('old', 'new'), [(b'work', b'w\xffrk'), (b'}\x94', b']\x94')], ids=['letter', 'dict'])
def test_convert_skips_spoiled_pickle(legacy_path: Path, old: bytes, new: bytes):
    """Диск испортил один байт в profiles.pkl: приложение открывается без профилей 1.x, файл не тронут."""
    pickle_path = legacy_path / 'profiles.pkl'
    spoiled = pickle_path.read_bytes().replace(old, new, 1)
    pickle_path.write_bytes(spoiled)
    assert convert(legacy_path)[1] == []
    assert pickle_path.read_bytes() == spoiled


@pytest.mark.parametrize(
    ('legacy_proxy', 'url', 'notes'),
    [
        (
            LegacyProxy('http://proxy.example', 8080, 'user', 'p@ss/w#rd?%41'),
            'http://user:p%40ss%2Fw%23rd%3F%2541@proxy.example:8080',
            '',
        ),
        (
            LegacyProxy('socks4://10.0.0.3', 1080, 'user', 'secret'),
            None,
            '1.x proxy socks4://10.0.0.3:1080 is not converted: '
            'Unsupported proxy type socks4: use http or socks5',
        ),
    ],
)
def test_convert_proxy_edge_cases(tmp_path: Path, legacy_proxy, url, notes):
    """Пароль с @ / # ? % доходит до пула как есть, с неподдерживаемым прокси профиль не выходит со своим IP."""
    write_legacy_pickle(
        tmp_path / 'profiles.pkl',
        {'work': LegacyProfile(make_fingerprint(), legacy_proxy)},
    )
    store, converted = convert(tmp_path)
    assert [profile.name for profile in converted] == ['work']
    work = store.get_profile('work')
    assert work.notes == notes
    if url is None:
        with pytest.raises(ProxyNotFoundError):
            store.get_proxy(work.proxy_id)
    else:
        proxy = store.get_proxy(work.proxy_id)
        assert proxy.url == url
        assert store.parse_proxy(proxy).password == 'p@ss/w#rd?%41'
