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


@pytest.mark.parametrize(('worker', 'kind', 'name', 'code'), [
    ('sw.js', 'classic', r'sw\.[0-9a-f]{8}\.js', 'importScripts("./sw.js")'),
    ('/background/main.worker.js', 'module', r'background/main\.worker\.[0-9a-f]{8}\.js', 'import "./main.worker.js"'),
    # Имя с хешем дал сам автор.
    ('sw.0a1b2c3d.js', 'module', r'sw\.0a1b2c3d\.[0-9a-f]{8}\.js', 'import "./sw.0a1b2c3d.js"'),
    ('my worker#1.js', 'classic', r'my worker#1\.[0-9a-f]{8}\.js', 'importScripts("./my%20worker%231.js")'),
])
def test_new_version_gets_new_worker(catalog: ExtensionCatalog, worker: str, kind: str, name: str, code: str):
    """Chrome крутит старый код service worker под новой версией: у каждой версии другой адрес, а файл автора на месте."""
    fields = {'background': {'service_worker': worker, 'type': kind}}
    own_name = worker.lstrip('/')
    extension = catalog.add(package=open_worker(name=own_name, code='old()', **fields), is_shared=False)
    extension_id = extension.extension_id
    names = {read_worker(extension)}
    for version in ('1.3.0', '1.4.0'):
        package = open_worker(name=own_name, code=f'run({version})', version=version, **fields)
        extension = catalog.replace(package=package, old=extension)
        names.add(read_worker(extension))
        assert re.fullmatch(name, read_worker(extension))
        assert (extension.path / read_worker(extension)).read_text() == f'{code}\n'
        assert (extension.path / own_name).read_text() == f'run({version})'
        assert extension.extension_id == extension_id
        assert catalog.is_same(package=package, extension=extension)
        assert catalog.install(package=package, is_shared=False) == extension
    assert len(names) == 3


@pytest.mark.parametrize('worker', ['../../secret.js', '../wallet/../../secret.js', '{outside}/secret.js', 'lib/../../../secret.js'])
def test_worker_stays_in_folder(catalog: ExtensionCatalog, worker: str):
    """Манифест называет файл вне папки расширения: рядом с ним ничего не появляется, манифест прежний."""
    data_path = catalog.store.data_path
    data_path.mkdir(exist_ok=True)
    (data_path / 'secret.js').write_text('secret()', encoding='utf-8')
    worker = worker.format(outside=data_path)
    names = {path.name for path in data_path.iterdir()}
    package = open_worker(name='lib/sw.js', code='run()', background={'service_worker': worker})
    extension = catalog.add(package=package, is_shared=True)
    assert read_worker(extension) == worker
    assert names | {'extensions'} == {path.name for path in data_path.iterdir()} | {'extensions'}
    assert {path.name for path in extension.path.rglob('*.js')} == {'sw.js'}


@pytest.mark.parametrize('locale', ['../../secret', '{outside}/secret', 'en/../../../secret'])
def test_title_stays_in_folder(catalog: ExtensionCatalog, locale: str):
    """Язык в манифесте ведёт в чужую папку: имя расширения оттуда не читается."""
    folder = catalog.store.data_path / 'secret'
    folder.mkdir(parents=True)
    (folder / 'messages.json').write_text(json.dumps({'name': {'message': 'Secret'}}), encoding='utf-8')
    fields = {'name': '__MSG_name__', 'default_locale': locale.format(outside=catalog.store.data_path)}
    make_folder(catalog.store.extensions_path / 'stranger', MANIFEST | fields)
    assert 'stranger' in [extension.title for extension in catalog.list_extensions()]


def test_worker_name_tells_no_profile(catalog: ExtensionCatalog, tmp_path: Path):
    """Сайт может прочитать имя из manifest.json: у одной версии оно одно на всех компьютерах, а любой другой файл его меняет."""
    fields = {'background': {'service_worker': 'sw.js'}}
    other_catalog = ExtensionCatalog(Store(tmp_path / 'other'))
    name = read_worker(catalog.add(package=open_worker(name='sw.js', code='run()', **fields), is_shared=False))
    assert read_worker(other_catalog.add(package=open_worker(name='sw.js', code='run()', **fields), is_shared=True)) == name
    changed = ExtensionReader().read_archive(
        make_zip({'manifest.json': json.dumps(MANIFEST | fields), 'sw.js': 'run()', 'lib/util.js': 'new()'}),
    )
    assert read_worker(other_catalog.add(package=changed, is_shared=True)) != name


def test_copied_extension_keeps_worker(catalog: ExtensionCatalog):
    """Папку из приложения переносят на другой компьютер: это то же расширение, а новая версия грузит файл автора, а не прежнюю обёртку."""
    fields = {'background': {'service_worker': 'sw.js'}}
    old = catalog.add(package=open_worker(name='sw.js', code='run()', **fields), is_shared=False)
    copy = ExtensionReader().read_folder(old.path)
    assert catalog.is_same(package=open_worker(name='sw.js', code='run()', **fields), extension=old)
    assert catalog.install(package=copy, is_shared=False) == old
    again = catalog.add(package=copy, is_shared=False)
    assert read_worker(again) == read_worker(old)
    assert (again.path / read_worker(again)).read_text() == 'importScripts("./sw.js")\n'


@pytest.mark.parametrize(('has_key', 'is_open', 'expected'), [
    (True, False, r'sw\.[0-9a-f]{8}\.js'),
    # Папку без ключа положил человек: её файлы не меняются.
    (False, False, r'sw\.js'),
    (True, True, r'sw\.js'),
])
def test_old_extension_gets_new_worker(
    store: Store,
    catalog: ExtensionCatalog,
    monkeypatch: pytest.MonkeyPatch,
    has_key: bool,
    is_open: bool,
    expected: str,
):
    """5.4 заменила расширение на месте, и браузер держит старый код: первый старт в новом приложении даёт файлу другой адрес, id тот же."""
    fields = {'background': {'service_worker': 'sw.js'}} | ({'key': 'QUJD'} if has_key else {})
    path = make_folder(store.extensions_path / 'old', MANIFEST | {'name': 'Old'} | fields)
    (path / 'sw.js').write_text('run()')
    [old] = [extension for extension in catalog.list_extensions() if extension.name == 'old']
    if is_open:
        monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: True)
    for _ in range(2):
        catalog.renew_workers(store.get_profile('usual'))
        [new] = [extension for extension in catalog.list_extensions() if extension.name == 'old']
        assert new == old
        assert re.fullmatch(expected, read_worker(new))
    assert len(list(path.glob('sw*.js'))) == (1 if expected == r'sw\.js' else 2)


def test_locked_folder_does_not_stop_start(store: Store, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """В папку расширения нельзя писать: профиль всё равно стартует."""
    path = make_folder(store.extensions_path / 'old', MANIFEST | {'key': 'QUJD', 'background': {'service_worker': 'sw.js'}})
    (path / 'sw.js').write_text('run()')

    def refuse(*_args: object):
        raise PermissionError(13, 'Permission denied')

    monkeypatch.setattr(ExtensionPackage, 'write_loader', refuse)
    catalog.renew_workers(store.get_profile('usual'))
    assert json.loads((path / 'manifest.json').read_text())['background'] == {'service_worker': 'sw.js'}


@pytest.mark.parametrize('background', [None, {'scripts': ['a.js']}, {'service_worker': 5}, {'service_worker': 'gone.js'}])
def test_version_without_worker(catalog: ExtensionCatalog, background: object):
    """Обновление без service worker или с битым полем ставится как есть."""
    old = catalog.add(package=open_wallet(), is_shared=False)
    new = catalog.replace(package=open_wallet(version='1.3.0', background=background), old=old)
    assert new.version == '1.3.0'
    assert json.loads((new.path / 'manifest.json').read_text())['background'] == background
