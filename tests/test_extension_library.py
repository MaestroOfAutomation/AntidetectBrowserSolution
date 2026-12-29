"""Общая библиотека расширений: расширение стоит один раз, а место говорит, в каких профилях оно грузится."""

import json
import re
from pathlib import Path

import pytest

from antidetect.browser import ChromeProcess
from antidetect.extension_files import ExtensionPackage, ExtensionReader
from antidetect.extension_rights import ExtensionRights
from antidetect.extensions import ExtensionCatalog
from antidetect.profile_writer import ProfileWriter
from antidetect.store import Store
from antidetect.structures import (
    Extension,
    ExtensionPlace,
    Profile,
    ProfileFields,
)
from tests.test_extensions import MANIFEST, make_folder, make_zip, open_wallet

EVERYWHERE = ExtensionPlace(every_profile=True)
SHOPS = ExtensionPlace(tags=('shop',))
NOWHERE = ExtensionPlace()


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Профили со всеми видами выбора: без своего, с тегом, со списком и с выключенными расширениями."""
    store = Store(tmp_path / 'data')
    make_folder(store.extensions_path / 'ads', MANIFEST | {'name': 'Ads'})
    for name, fields in {
        'usual': {},
        'tagged': {'tags': ['shop']},
        'exact': {'tags': ['shop'], 'extension_names': ['ads']},
        'off': {'extensions': False},
    }.items():
        store.save_profile(Profile(profile_id=name, name=name, **fields))

    return store


@pytest.fixture
def catalog(store: Store) -> ExtensionCatalog:
    """Расширения этой папки данных."""
    return ExtensionCatalog(store)


@pytest.fixture
def wallet(catalog: ExtensionCatalog) -> Extension:
    """Расширение, которое пока не грузит ни один профиль."""
    return catalog.add(package=open_wallet(), is_shared=False)


def open_worker(name: str, code: str, **fields: object) -> ExtensionPackage:
    """Архив расширения с кодом service worker."""
    return ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST | fields), name: code}))


def read_worker(extension: Extension) -> str:
    """Файл service worker, который назовёт браузеру манифест."""
    manifest = json.loads((extension.path / 'manifest.json').read_text(encoding='utf-8'))

    return manifest['background']['service_worker']


def list_loaded(store: Store, name: str = 'sample-wallet') -> list[str]:
    """Профили, которые загрузят расширение при старте, как их видит сам старт."""
    return [
        profile.name
        for profile in store.list_profiles()
        if profile.extensions and name in [Path(path).name for path in store.list_extension_paths(profile)]
    ]


@pytest.mark.parametrize(('place', 'expected'), [
    (EVERYWHERE, ['exact', 'tagged', 'usual']),
    (SHOPS, ['exact', 'tagged']),
    (ExtensionPlace(profile_ids=('usual', 'off')), ['off', 'usual']),
    (NOWHERE, []),
])
@pytest.mark.parametrize('before', [NOWHERE, EVERYWHERE, SHOPS])
def test_place_of_extension(
    store: Store,
    catalog: ExtensionCatalog,
    wallet: Extension,
    before: ExtensionPlace,
    place: ExtensionPlace,
    expected: list[str],
):
    """Расширение грузится ровно там, где сказано, откуда бы его ни переставили, а остальные расширения на месте."""
    ads_users = list_loaded(store, 'ads')
    catalog.place(extension=wallet, place=before)
    catalog.place(extension=wallet, place=place)
    [current] = [extension for extension in catalog.list_extensions() if extension.name == wallet.name]
    assert sorted(list_loaded(store)) == expected
    assert sorted(profile.name for profile in catalog.list_users(current)) == expected
    assert sorted(set(list_loaded(store, 'ads')) - {'off'}) == sorted(ads_users)
    assert current.extension_id == wallet.extension_id


def test_place_is_read_back(catalog: ExtensionCatalog, wallet: Extension):
    """Окно показывает то место, которое человек выбрал."""
    for place in (EVERYWHERE, SHOPS, ExtensionPlace(profile_ids=('usual',)), NOWHERE):
        catalog.place(extension=wallet, place=place)
        [current] = [extension for extension in catalog.list_extensions() if extension.name == wallet.name]
        assert catalog.find_place(current) == place


def test_place_changes_under_open_browser(catalog: ExtensionCatalog, wallet: Extension, monkeypatch: pytest.MonkeyPatch):
    """Профили открыты: папка не двигается, поэтому место меняется сразу, а не после закрытия всех браузеров."""
    catalog.place(extension=wallet, place=EVERYWHERE)
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: True)
    catalog.place(extension=wallet, place=NOWHERE)
    assert (wallet.path / 'manifest.json').exists()


def test_new_profiles_follow_place(store: Store, catalog: ExtensionCatalog, wallet: Extension):
    """Новый профиль и профиль с новым тегом берут расширение сами, без тега оно уходит."""
    catalog.place(extension=wallet, place=SHOPS)
    store.save_profile(Profile(profile_id='new', name='new', tags=['shop']))
    store.update_profile('usual', {'tags': ['shop']})
    assert {'new', 'usual'} <= set(list_loaded(store))
    store.update_profile('usual', {'tags': []})
    assert 'usual' not in list_loaded(store)


@pytest.mark.parametrize(('names', 'expected'), [
    (['sample-wallet', 'ads'], (['sample-wallet', 'ads'], True, [])),
    (['ads'], (None, True, None)),
    (['sample-wallet'], (['sample-wallet'], True, ['ads'])),
    ([], ([], False, ['ads'])),
])
def test_choice_follows_library(
    store: Store,
    catalog: ExtensionCatalog,
    wallet: Extension,
    names: list[str],
    expected: tuple[list[str] | None, bool, list[str] | None],
):
    """Свой выбор профиля помнит, чего он не грузит, и поэтому берёт то, что добавили для всех потом."""
    profile = store.get_profile('usual')
    choice = catalog.generate_choice(names=set(names), profile=profile, extensions=catalog.list_extensions())
    names_in_file, is_on, left_out = expected
    assert choice == {
        'extension_names': names_in_file and sorted(names_in_file),
        'extensions': is_on,
        'extensions_left_out': left_out,
    }
    store.update_profile('usual', choice)
    assert set(list_loaded(store)) == ({'usual'} if 'sample-wallet' in names else set())
    make_folder(store.extensions_path / 'mail', MANIFEST | {'name': 'Mail'})
    assert ('usual' in list_loaded(store, 'mail')) == is_on


def test_tag_leaves_with_its_extension(store: Store, catalog: ExtensionCatalog, wallet: Extension):
    """Расширение пришло с тегом, рядом выбрано ещё одно: тег сняли, и уходит только то, что пришло с ним."""
    catalog.place(extension=wallet, place=SHOPS)
    other = catalog.add(package=open_wallet(name='Other'), is_shared=False)
    profile = store.get_profile('tagged')
    choice = catalog.generate_choice(
        names={'ads', wallet.name, other.name},
        profile=profile,
        extensions=catalog.list_extensions(),
    )
    store.update_profile('tagged', choice)
    assert 'tagged' in list_loaded(store)
    store.update_profile('tagged', {'tags': []})
    assert [Path(path).name for path in store.list_extension_paths(store.get_profile('tagged'))] == ['ads', 'other']


def test_list_of_script_stays_exact(store: Store, catalog: ExtensionCatalog, wallet: Extension):
    """Скрипт просит ровно эти расширения: то, что потом поставили для тега или для всех файлом, в профиль не попадает."""
    writer = ProfileWriter(store)
    catalog.place(extension=wallet, place=ExtensionPlace(profile_ids=('usual',)))
    profile = store.get_profile('usual')
    assert profile.extensions_left_out == []
    changed = writer.change_profile(profile=profile, fields=ProfileFields(extension_names=[wallet.name]))
    assert (changed.extension_names, changed.extensions_left_out) == ([wallet.name], None)
    make_folder(store.extensions_path / 'mail', MANIFEST | {'name': 'Mail'})
    assert 'usual' not in list_loaded(store, 'mail')


def test_deleted_leaves_library(store: Store, catalog: ExtensionCatalog, wallet: Extension):
    """Удалённое уходит из выбора и из записей: новое расширение с тем же именем не берёт чужое место."""
    catalog.place(extension=wallet, place=ExtensionPlace(profile_ids=('usual', 'exact')))
    catalog.delete(wallet)
    assert [store.get_profile(name).extension_names for name in ('usual', 'exact', 'off')] == [None, None, None]
    assert not store.get_profile('off').extensions
    again = catalog.add(package=open_wallet(), is_shared=False)
    catalog.place(extension=again, place=EVERYWHERE)
    (again.path / 'manifest.json').unlink()
    (again.path / 'page.js').unlink()
    again.path.rmdir()
    third = catalog.add(package=open_wallet(), is_shared=False)
    assert (third.name, third.is_shared) == (wallet.name, False)


def test_off_profile_stays_off(store: Store, catalog: ExtensionCatalog, wallet: Extension):
    """Расширения профиля выключены, в его списке остались имена: удаление одного из них не включает остальные."""
    store.update_profile('off', {'extension_names': ['ads', wallet.name]})
    catalog.delete(wallet)
    profile = store.get_profile('off')
    assert (profile.extensions, profile.extension_names) == (False, ['ads'])


@pytest.mark.parametrize('text', ['', '[]', '{"sample-wallet": 1}'])
def test_damaged_records_are_empty(store: Store, catalog: ExtensionCatalog, wallet: Extension, text: str):
    """Файл записей испорчен: расширения грузятся по папкам, как раньше."""
    catalog.place(extension=wallet, place=EVERYWHERE)
    (store.data_path / 'extensions.json').write_text(text, encoding='utf-8')
    assert list_loaded(store) == []
    assert [extension.is_shared for extension in catalog.list_extensions()] == [True, False]


@pytest.mark.parametrize(('old', 'new', 'expected'), [
    (['storage'], ['storage', 'alarms'], []),
    (['storage'], ['storage', 'proxy', 'history'], ['proxy', 'history']),
    (['https://a.example/*'], ['https://a.example/*', 'https://*/*'], ['https://*/*']),
    (['<all_urls>'], ['https://*/*', 'https://a.example/*'], []),
    (['proxy', '<all_urls>'], ['storage'], []),
])
def test_new_rights(catalog: ExtensionCatalog, old: list[str], new: list[str], expected: list[str]):
    """Согласия ждёт только то, что даёт новую силу: безобидное право и страница из прежних его не просят."""
    versions = [
        open_wallet(permissions=permissions).manifest.generate_extension(path=Path('wallet'), is_shared=False)
        for permissions in (old, new)
    ]
    assert ExtensionRights().list_new(old=versions[0], new=versions[1]) == expected


@pytest.mark.parametrize(('fields', 'expected'), [
    ({}, False),
    ({'web_accessible_resources': []}, False),
    ({'manifest_version': 2, 'web_accessible_resources': ['icon.png']}, True),
    ({'web_accessible_resources': [{'resources': ['a.js'], 'matches': ['<all_urls>']}]}, True),
    ({'web_accessible_resources': [{'resources': ['a.js'], 'matches': ['*://*/*'], 'use_dynamic_url': True}]}, False),
    ({'web_accessible_resources': [{'resources': ['a.js'], 'matches': ['https://shop.example/*']}]}, False),
    ({'web_accessible_resources': [{'resources': [], 'matches': ['<all_urls>']}, 1, None]}, False),
    ({'web_accessible_resources': [{'resources': ['a.js'], 'extension_ids': ['*']}]}, False),
])
def test_visible_to_sites(fields: dict[str, object], expected: bool):
    """Любой сайт узнаёт о расширении по его файлу: только при постоянном адресе и доступе для всех сайтов."""
    extension = open_wallet(**fields).manifest.generate_extension(path=Path('wallet'), is_shared=False)
    assert extension.is_visible == expected


@pytest.mark.parametrize(('icons', 'expected'), [
    ({'16': 'a.png', '48': '/b.png', '128': 'c.png'}, 'b.png'),
    ({'16': 'a.png', '32': 'b.png'}, 'b.png'),
    ({'big': 'a.png', '48': 5}, ''),
    ({'48': '../../secret.png'}, ''),
    (['a.png'], ''),
    (None, ''),
])
def test_icon(icons: object, expected: str):
    """Значок для списка берётся из папки расширения и только из неё."""
    extension = open_wallet(icons=icons).manifest.generate_extension(path=Path('wallet'), is_shared=False)
    assert extension.icon == expected


@pytest.mark.parametrize(('worker', 'renewed'), [
    ('sw.js', r'sw\.renewed-[0-9a-f]{8}\.js'),
    ('/background/main.worker.js', r'background/main\.worker\.renewed-[0-9a-f]{8}\.js'),
])
def test_new_version_gets_new_worker(catalog: ExtensionCatalog, worker: str, renewed: str):
    """Chrome крутит старый код service worker под новой версией: у каждой новой версии другой адрес файла."""
    fields = {'background': {'service_worker': worker, 'type': 'module'}}
    file_name = worker.lstrip('/')
    old = catalog.add(package=open_worker(name=file_name, code='old()', **fields), is_shared=False)
    assert read_worker(old) == worker
    names: set[str] = set()
    for version in ('1.3.0', '1.4.0'):
        package = open_worker(name=file_name, code=f'run({version})', version=version, **fields)
        new = catalog.replace(package=package, old=old)
        names.add(read_worker(new))
        assert re.fullmatch(renewed, read_worker(new))
        assert (new.path / read_worker(new)).read_text() == f'run({version})'
        assert new.extension_id == old.extension_id
        assert catalog.is_same(package=package, extension=new)
        assert catalog.install(package=package, is_shared=False) == new
    assert len(names) == 2


@pytest.mark.parametrize('background', [None, {'scripts': ['a.js']}, {'service_worker': 5}, {'service_worker': 'gone.js'}])
def test_version_without_worker(catalog: ExtensionCatalog, background: object):
    """Обновление без service worker или с битым полем ставится как есть."""
    old = catalog.add(package=open_wallet(), is_shared=False)
    new = catalog.replace(package=open_wallet(version='1.3.0', background=background), old=old)
    assert new.version == '1.3.0'
    assert json.loads((new.path / 'manifest.json').read_text())['background'] == background
