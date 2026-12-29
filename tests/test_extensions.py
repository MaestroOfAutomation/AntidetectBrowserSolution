"""Распакованные расширения: что берётся из архива и папки, откуда постоянный id и что грузит каждый профиль."""

import base64
import errno
import json
import shutil
import stat
import struct
import zipfile
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest

from antidetect.browser import ChromeProcess
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionPackage,
    ExtensionReader,
)
from antidetect.extensions import (
    ExtensionCatalog,
    ExtensionInUseError,
    ExtensionNotFoundError,
)
from antidetect.library import AsyncAntidetect
from antidetect.profile_writer import ProfileWriter
from antidetect.profiles import Profiles
from antidetect.store import Store
from antidetect.structures import BrowserKind, Profile, ProfileFields
from tests.conftest import rewrite_as_2_10
from tests.crx_tools import KEY, make_crx, make_public_key

MANIFEST = {'manifest_version': 3, 'name': 'Sample Wallet', 'version': '1.2.0'}


def make_zip(files: dict[str, str], folder: str = '') -> bytes:
    """Архив с этими файлами."""
    content = BytesIO()
    with zipfile.ZipFile(content, 'w') as archive:
        for name, text in files.items():
            archive.writestr(f'{folder}{name}', text)

    return content.getvalue()


def make_folder(path: Path, manifest: dict | None = None) -> Path:
    """Папка расширения, которую человек положил сам."""
    path.mkdir(parents=True)
    (path / 'manifest.json').write_text(json.dumps(manifest or MANIFEST), encoding='utf-8')

    return path


def open_wallet(**fields: object) -> ExtensionPackage:
    """Архив Sample Wallet с другими полями манифеста."""
    return ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST | fields), 'page.js': 'run()'}))


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Пустая папка данных."""
    return Store(tmp_path / 'data')


@pytest.fixture
def catalog(store: Store) -> ExtensionCatalog:
    """Расширения этой папки данных."""
    return ExtensionCatalog(store)


def test_crx_keeps_id_of_store(catalog: ExtensionCatalog):
    """Id файла тот же, что у магазина: ключ автора найден среди подписей и записан в манифест."""
    package = ExtensionReader().read_archive(make_crx(make_zip({'manifest.json': json.dumps(MANIFEST)})))
    extension = catalog.add(package=package, is_shared=False)
    assert extension.extension_id == ExtensionManifest.generate_id(KEY)
    manifest = json.loads((extension.path / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest == {**MANIFEST, 'key': base64.b64encode(KEY).decode()}


@pytest.mark.parametrize(
    'content',
    [
        make_crx(b'PK', signature=b'\x00' * 96),
        make_crx(b'PK', signature=b'') + b'x',
        make_crx(b'PK') + b'x',
        make_crx(b'PK', key=make_public_key(modulus=(1 << 100_000) - 1), signature=b'\x01' * 12_500),
        make_crx(b'PK', key=b'\x04\x82'),
    ],
    ids=['zeros', 'no signature', 'changed files', 'huge key', 'no RSA key'],
)
def test_wrong_signature_is_refused(content: bytes):
    """Чужой код с ключом автора в заголовке не встаёт на место его расширения."""
    with pytest.raises(ExtensionFormatError, match='does not match its files|is damaged'):
        ExtensionReader().read_archive(content)


def test_signature_wins_over_manifest():
    """Чужой .crx с верной подписью вписал в manifest.json ключ кошелька: id остаётся у подписи."""
    wallet_key = base64.b64encode(make_public_key(modulus=12345678901)).decode()
    package = ExtensionReader().read_archive(make_crx(make_zip({'manifest.json': json.dumps(MANIFEST | {'key': wallet_key})})))
    assert (package.key, package.is_signed) == (KEY, True)


def test_zip_gets_id_that_stays(catalog: ExtensionCatalog, tmp_path: Path):
    """Без ключа id зависел бы от папки: пишем случайный ключ, и в другой папке id тот же."""
    extension = catalog.add(package=open_wallet(), is_shared=False)
    moved_path = tmp_path / 'other' / 'place'
    shutil.copytree(extension.path, moved_path)
    assert catalog._describe(moved_path).extension_id == extension.extension_id
    assert catalog.add(package=open_wallet(name='Other'), is_shared=False).extension_id != extension.extension_id


def test_own_key_stays(catalog: ExtensionCatalog):
    """Ключ в манифесте уже есть: файл не тронут, вместе с комментариями."""
    text = '// build 7\n' + json.dumps(MANIFEST | {'key': base64.b64encode(KEY).decode()})
    extension = catalog.add(package=ExtensionReader().read_archive(make_zip({'manifest.json': text})), is_shared=False)
    assert (extension.path / 'manifest.json').read_text(encoding='utf-8') == text
    assert extension.extension_id == ExtensionManifest.generate_id(KEY)


def test_shown_manifest_is_written(catalog: ExtensionCatalog):
    """На диске Мака и Windows MANIFEST.JSON из архива ложится в тот же файл: права на диске те, что показало приложение."""
    fields = MANIFEST | {'key': base64.b64encode(KEY).decode()}
    shown = json.dumps(fields | {'permissions': ['storage']})
    hidden = json.dumps(fields | {'permissions': ['proxy', 'debugger'], 'host_permissions': ['<all_urls>']})
    package = ExtensionReader().read_archive(make_zip({'manifest.json': shown, 'MANIFEST.JSON': hidden}))
    extension = catalog.install(package=package, is_shared=False)
    assert (extension.path / 'manifest.json').read_text(encoding='utf-8') == shown
    assert (extension.permissions, extension.pages) == (('storage',), ())


@pytest.mark.parametrize(('system', 'encoding'), [('darwin', 'utf-8'), ('win32', 'utf-16-le')])
def test_id_of_folder_without_key(store: Store, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch, system: str, encoding: str):
    """Папку человека не меняем: id от её пути, как считает Chrome каждой системы."""
    folder = make_folder(store.extensions_path / 'own')
    before = (folder / 'manifest.json').read_bytes()
    monkeypatch.setattr('antidetect.extension_files.sys.platform', system)
    [extension] = catalog.list_extensions()
    path = str(folder.resolve())
    expected = sha256(f'{path[0].upper()}{path[1:]}'.encode(encoding)).hexdigest()[:32]
    assert extension.extension_id == ''.join(chr(ord('a') + int(digit, 16)) for digit in expected)
    assert (folder / 'manifest.json').read_bytes() == before


@pytest.mark.parametrize(
    ('manifest', 'locales', 'title'),
    [
        ({'name': '  Sample   Wallet '}, {}, 'Sample Wallet'),
        ({'name': 'a' * 81}, {}, f'{"a" * 79}…'),
        ({'name': '__MSG_appName__', 'default_locale': 'de'}, {'de': 'Brieftasche', 'en': 'Wallet'}, 'Wallet'),
        ({'name': '__MSG_appName__', 'default_locale': 'de'}, {'de': 'Brieftasche'}, 'Brieftasche'),
        ({'name': '__MSG_appName__', 'default_locale': 'de'}, {'de': ''}, ''),
        ({'name': '__MSG_appName__', 'default_locale': '../..'}, {}, ''),
        ({'name': '__MSG_appName__'}, {}, ''),
    ],
)
def test_title(manifest: dict, locales: dict[str, str], title: str):
    """Имя берётся из перевода, регистр его ключа не важен. Нет перевода, нет и имени."""
    files = {'manifest.json': json.dumps(MANIFEST | manifest)}
    for language, message in locales.items():
        files[f'_locales/{language}/messages.json'] = json.dumps({'APPNAME': {'message': message}})
    assert ExtensionReader().read_archive(make_zip(files)).manifest.find_title() == title


@pytest.mark.parametrize('fields', [{'name': 'Half \ud83d'}, {'permissions': ['tab\udcffs']}], ids=['name', 'permission'])
def test_half_of_emoji_is_broken(fields: dict):
    """Половину пары в тексте Chrome не берёт: отказ сразу, а не ошибка кодировки при записи файлов."""
    archive = make_zip({'manifest.json': json.dumps(MANIFEST | fields)})
    with pytest.raises(ExtensionFormatError, match='manifest.json is broken.'):
        ExtensionReader().read_archive(archive)


def test_comments_of_chrome():
    """Chrome берёт в манифесте комментарии и перенос строки в тексте. Адрес внутри текста не комментарий."""
    text = '// top\n{"manifest_version": 3, /* two\nlines */ "name": "A //\nb", "version": "1", "homepage_url": "https://a.example"}'
    fields = ExtensionReader().read_archive(make_zip({'manifest.json': text})).manifest.fields
    assert (fields['name'], fields['homepage_url']) == ('A //\nb', 'https://a.example')


def test_abilities_of_extension(catalog: ExtensionCatalog):
    """Права и страницы отдельно, как бы их ни записали: в Manifest V2 страницы лежат среди прав. Необязательные не считаются: proxy таким Chrome не даёт, privacy просят менеджеры паролей."""
    fields = {
        'manifest_version': 2,
        'permissions': ['storage', 'https://shop.example/*', {'usbDevices': []}],
        'optional_permissions': ['proxy', 'privacy'],
        'content_scripts': [{'matches': ['<all_urls>', 'https://shop.example/*']}, 'odd', {'matches': 'odd'}],
    }
    extension = catalog.add(package=open_wallet(**fields), is_shared=False)
    assert extension.permissions == ('storage',)
    assert extension.pages == ('https://shop.example/*', '<all_urls>')
    assert extension.manifest_version == 2


def test_archive_of_repository(catalog: ExtensionCatalog):
    """Расширение лежит глубже, рядом мусор macOS и чужие файлы: взята только папка с манифестом."""
    files = {
        'readme.md': 'x',
        'dist/manifest.json': json.dumps(MANIFEST),
        'dist/js/page.js': 'run()',
        'dist/.DS_Store': 'x',
        '__MACOSX/dist/manifest.json': 'x',
    }
    extension = catalog.add(package=ExtensionReader().read_archive(make_zip(files, folder='wallet-main/')), is_shared=False)
    names = {path.relative_to(extension.path).as_posix() for path in extension.path.rglob('*') if path.is_file()}
    assert names == {'manifest.json', 'js/page.js'}
    assert (extension.path / 'js' / 'page.js').read_text(encoding='utf-8') == 'run()'


def make_link_zip() -> bytes:
    """Архив, где файл расширения это ссылка на чужой файл."""
    content = BytesIO()
    with zipfile.ZipFile(content, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(MANIFEST))
        link = zipfile.ZipInfo('key.txt')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, '/etc/passwd')

    return content.getvalue()


def make_damaged_zip() -> bytes:
    """Архив, где манифест испорчен внутри."""
    content = bytearray(make_zip({'manifest.json': json.dumps(MANIFEST)}))
    place = content.index(b'Sample')
    content[place:place + 6] = b'Broken'

    return bytes(content)


def make_damaged_lzma() -> bytes:
    """Архив 7-Zip со сжатием LZMA, манифест испорчен внутри."""
    archive = BytesIO()
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_LZMA) as wallet:
        wallet.writestr('manifest.json', json.dumps(MANIFEST | {'description': 'x' * 500}))
    content = bytearray(archive.getvalue())
    place = content.index(b'manifest.json') + 30
    content[place:place + 20] = b'\xff' * 20

    return bytes(content)


def make_zip_of_newer_version() -> bytes:
    """Архив, которому по его оглавлению нужен ещё не вышедший распаковщик."""
    content = bytearray(make_zip({'manifest.json': json.dumps(MANIFEST)}))
    content[content.index(b'PK\x01\x02') + 6] = 200

    return bytes(content)


@pytest.mark.parametrize(
    ('content', 'reason'),
    [
        (b'not an archive', 'This is not a .zip or .crx file.'),
        (make_zip({'readme.md': 'x'}), 'There is no manifest.json in it: take the folder or the archive'),
        (make_zip({'chrome/manifest.json': '{}', 'firefox/manifest.json': '{}'}), 'There are several extensions in it: chrome, firefox.'),
        (make_zip({'manifest.json': '{\n"name": "a"\n"version": "1"}'}), 'manifest.json is broken at line 3.'),
        (make_zip({'manifest.json': json.dumps(MANIFEST | {'key': 'not base64!'})}), '"key" in manifest.json is broken'),
        (make_zip({'manifest.json': json.dumps(MANIFEST | {'key': 7})}), '"key" in manifest.json is broken'),
        (make_zip({'manifest.json': '[1]'}), 'manifest.json is broken.'),
        (make_zip({'manifest.json': '[' * 200_000}), 'manifest.json is broken.'),
        # Так выглядит manifest.json обычного сайта.
        (make_zip({'manifest.json': '{"name": "Shop", "start_url": "/"}'}), 'This is not a browser extension: its manifest.json is of another kind.'),
        (make_zip({'manifest.json': '{}', '../../evil.txt': 'x'}), 'A file of the archive leaves its folder: ../../evil.txt.'),
        (make_zip({'manifest.json': '{}', '/etc/evil.txt': 'x'}), 'A file of the archive leaves its folder: /etc/evil.txt.'),
        (make_zip({'manifest.json': '{}', 'C:evil.txt': 'x'}), 'A file of the archive leaves its folder: C:evil.txt.'),
        (make_link_zip(), 'The archive has a link in place of a file: key.txt.'),
        (make_damaged_zip(), 'The archive is damaged or has a password.'),
        (make_damaged_lzma(), 'The archive is damaged or has a password.'),
        # Начало файла не докачалось.
        (make_zip({'manifest.json': json.dumps(MANIFEST)})[10:], 'The archive is damaged or has a password.'),
        (make_zip_of_newer_version(), 'This is not a .zip or .crx file.'),
        (make_crx(b'', version=2), 'This .crx has an old format that browsers no longer take.'),
        (make_crx(b'')[:40], 'This .crx is damaged'),
        (b'Cr24' + struct.pack('<II', 3, 40) + b'\xff' * 40, 'This .crx is damaged'),
        (b'Cr24', 'This .crx is damaged'),
        (make_crx(b'cut off'), 'This is not a .zip or .crx file.'),
    ],
    # Windows не берёт переменную длиннее 32767 знаков, а pytest пишет туда имя теста. В архиве стоит время его сборки:
    # с ним процессы pytest-xdist называют один тест по-разному, и прогон не начинается.
    ids=lambda value: value[:40] if isinstance(value, str) else f'{len(value)} bytes',
)
def test_bad_archive_refused(catalog: ExtensionCatalog, store: Store, content: bytes, reason: str):
    """Негодный или опасный файл: одна понятная фраза, на диске ничего."""
    with pytest.raises(ExtensionFormatError) as refusal:
        catalog.add(package=ExtensionReader().read_archive(content), is_shared=False)
    assert str(refusal.value).startswith(reason)
    assert not list(store.data_path.rglob('*'))


def test_too_big_archive_refused():
    """Архив-бомба остановлен по оглавлению, до распаковки."""
    content = make_zip({'manifest.json': json.dumps(MANIFEST)} | {f'{number}.js': '' for number in range(20_001)})
    with pytest.raises(ExtensionFormatError, match='over 300 MB or 20 000 files'):
        ExtensionReader().read_archive(content)


def test_folder_added_as_copy(catalog: ExtensionCatalog, tmp_path: Path):
    """Папка человека копируется без .git, сама остаётся как была. Ссылка внутри неё становится файлом."""
    folder = make_folder(tmp_path / 'my-extension')
    (folder / '.git').mkdir()
    (folder / '.git' / 'config').write_text('x', encoding='utf-8')
    (folder / 'icon.svg').symlink_to(folder / 'manifest.json')
    extension = catalog.add(package=ExtensionReader().read(folder), is_shared=True)
    assert extension.path.parent == catalog.store.extensions_path
    assert {path.name for path in extension.path.iterdir()} == {'icon.svg', 'manifest.json'}
    assert not (extension.path / 'icon.svg').is_symlink()
    assert 'key' not in json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('name', ['gone', 'empty', 'linked'])
def test_bad_folder_refused(tmp_path: Path, name: str):
    """Нет папки, нет манифеста или внутри ссылка наружу: ссылка отдала бы расширению чужой файл."""
    (tmp_path / 'empty').mkdir()
    (tmp_path / 'secret').write_text('x', encoding='utf-8')
    (make_folder(tmp_path / 'linked') / 'key.txt').symlink_to(tmp_path / 'secret')
    with pytest.raises(ExtensionFormatError, match='no folder|no manifest.json|is a link out of it: key.txt'):
        ExtensionReader().read(tmp_path / name)


@pytest.mark.parametrize(
    ('title', 'name'),
    [('Sample Wallet', 'sample-wallet'), ('../../<b>', 'b'), ('Кошелёк', 'extension'), ('A' * 90, 'a' * 40)],
)
def test_name_of_added(catalog: ExtensionCatalog, title: str, name: str):
    """Имя папки годится для адреса и любой системы, второе расширение с тем же именем получает номер."""
    assert catalog.add(package=open_wallet(name=title), is_shared=False).name == name
    assert catalog.add(package=open_wallet(name=title), is_shared=True).name == f'{name}-2'


@pytest.mark.parametrize('is_own', [False, True])
def test_new_version_keeps_id(catalog: ExtensionCatalog, store: Store, is_own: bool):
    """Новая версия без ключа узнана по имени и ложится на место старой: id, а с ним и данные в профилях, прежние."""
    if is_own:
        make_folder(store.extensions_path / 'wallet')
        [old] = catalog.list_extensions()
    else:
        old = catalog.add(package=open_wallet(), is_shared=False)
    package = open_wallet(version='1.3.0')
    assert catalog.find_twin(package) == old
    new = catalog.install(package=package, is_shared=False)
    assert (new.version, new.extension_id, new.path) == ('1.3.0', old.extension_id, old.path)
    assert (new.path / 'page.js').exists()
    assert [path.name for path in new.path.parent.iterdir()] == [new.name]


def test_other_key_is_other_extension(catalog: ExtensionCatalog):
    """То же имя, но другой ключ: это чужое расширение, оно не заменяет старое."""
    catalog.add(package=open_wallet(), is_shared=False)
    package = open_wallet(key=base64.b64encode(KEY).decode())
    assert catalog.find_twin(package) is None
    own = catalog.add(package=package, is_shared=False)
    assert catalog.find_twin(open_wallet(name='New name', key=base64.b64encode(KEY).decode())) == own


def test_failed_replace_keeps_old(catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Новая версия не встала на место: старая возвращается, рядом ничего не остаётся."""
    old = catalog.add(package=open_wallet(), is_shared=False)
    rename = Path.rename

    def refuse_new(path: Path, target: Path) -> Path:
        if target == old.path and not path.name.endswith('-old'):
            raise PermissionError('folder is busy')

        return rename(path, target)

    monkeypatch.setattr(Path, 'rename', refuse_new)
    with pytest.raises(PermissionError):
        catalog.replace(package=open_wallet(version='1.3.0'), old=old)
    assert catalog.list_extensions() == [old]
    assert [path.name for path in old.path.parent.iterdir()] == [old.name]


def test_key_survives_two_failures(catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Не встала новая версия и не вернулась старая (папку держит антивирус): файлы с ключом id остаются на диске, без него данные в профилях не открыть."""
    old = catalog.add(package=open_wallet(), is_shared=False)
    manifest = (old.path / 'manifest.json').read_text(encoding='utf-8')
    rename = Path.rename

    def refuse_old_place(path: Path, target: Path) -> Path:
        if target == old.path:
            raise PermissionError('folder is busy')

        return rename(path, target)

    monkeypatch.setattr(Path, 'rename', refuse_old_place)
    with pytest.raises(PermissionError):
        catalog.replace(package=open_wallet(version='1.3.0'), old=old)
    [left] = old.path.parent.iterdir()
    assert (left / 'manifest.json').read_text(encoding='utf-8') == manifest


@pytest.mark.parametrize('is_crx', [False, True])
def test_same_files_change_nothing(store: Store, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch, is_crx: bool):
    """Скрипт добавляет тот же файл при каждом запуске, а профиль с ним открыт: менять нечего. Блокировщику рекламы Chrome дописывает в папку свои правила, это не новая версия."""

    def read() -> ExtensionPackage:
        archive = make_zip({'manifest.json': json.dumps(MANIFEST), 'page.js': 'run()'})

        return ExtensionReader().read_archive(make_crx(archive) if is_crx else archive)

    wallet = catalog.install(package=read(), is_shared=False)
    store.save_profile(Profile(name='Shop', extension_names=[wallet.name]))
    rules_path = wallet.path / '_metadata' / 'generated_indexed_rulesets'
    rules_path.mkdir(parents=True)
    (rules_path / '_ruleset1').write_bytes(b'rules')
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: True)
    assert catalog.is_same(package=read(), extension=wallet)
    assert catalog.install(package=read(), is_shared=False) == wallet
    assert (rules_path / '_ruleset1').exists()


@pytest.mark.parametrize(
    'files',
    [
        {'manifest.json': json.dumps(MANIFEST), 'page.js': 'run(2)'},
        {'manifest.json': json.dumps(MANIFEST), 'page.js': 'run()', 'new.js': ''},
        {'manifest.json': json.dumps(MANIFEST)},
        {'manifest.json': json.dumps(MANIFEST | {'permissions': ['tabs']}), 'page.js': 'run()'},
    ],
    ids=['content', 'more files', 'less files', 'manifest'],
)
def test_changed_files_replace(catalog: ExtensionCatalog, files: dict[str, str]):
    """Версия та же, а файлы другие: разработчик правит расширение, и в приложение встаёт правка."""
    first = catalog.install(package=ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST), 'page.js': 'run()'})), is_shared=False)
    second = catalog.install(package=ExtensionReader().read_archive(make_zip(files)), is_shared=False)
    assert (second.name, second.extension_id) == (first.name, first.extension_id)
    assert {path.name for path in second.path.iterdir()} == files.keys()
    assert not any((second.path / name).read_text() != text for name, text in files.items() if name != 'manifest.json')
    assert second.permissions == tuple(json.loads(files['manifest.json']).get('permissions', []))


def test_every_profile_is_asked_later(store: Store, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Расширение было для одного профиля, потом его просят для всех: id тот же, выбор профилей цел, а под открытым браузером папка не переезжает."""
    wallet = catalog.install(package=open_wallet(), is_shared=False)
    shop = store.save_profile(Profile(name='Shop', extension_names=[wallet.name]))
    usual = store.save_profile(Profile(name='Usual'))
    assert store.list_extension_paths(usual) == []
    with monkeypatch.context() as patch:
        patch.setattr(ChromeProcess, 'is_running', lambda process: True)
        with pytest.raises(ExtensionInUseError):
            catalog.install(package=open_wallet(), is_shared=True)
    shared = catalog.install(package=open_wallet(), is_shared=True)
    assert (shared.name, shared.extension_id, shared.is_shared) == (wallet.name, wallet.extension_id, True)
    expected = [str((store.extensions_path / wallet.name).resolve())]
    assert store.list_extension_paths(shop) == store.list_extension_paths(usual) == expected
    assert catalog.install(package=open_wallet(), is_shared=False) == shared


def test_scripts_add_one_copy(tmp_path: Path):
    """Несколько скриптов сразу добавляют один файл: в приложении одна копия, а не по копии с разными id."""
    source = tmp_path / 'wallet.zip'
    source.write_bytes(make_zip({'manifest.json': json.dumps(MANIFEST), 'page.js': 'run()' * 100_000}))
    with ThreadPoolExecutor(max_workers=6) as pool:
        added = list(pool.map(lambda _: Profiles(tmp_path / 'data').add_extension(source), range(6)))
    assert len(set(added)) == 1
    assert Profiles(tmp_path / 'data').list_extensions() == added[:1]


def test_broken_folder_is_listed(store: Store, catalog: ExtensionCatalog):
    """Папка с битым манифестом видна с причиной: Chrome её не загрузит, и без причины человек ищет вслепую."""
    folder = make_folder(store.extensions_path / 'old-helper')
    (folder / 'manifest.json').write_text('{\n"name": ', encoding='utf-8')
    [extension] = catalog.list_extensions()
    assert (extension.title, extension.problem) == ('old-helper', 'manifest.json is broken at line 2.')


@pytest.mark.parametrize(
    ('names', 'expected'),
    [
        (None, ['ads', 'mail']),
        ([], []),
        (['mail'], ['mail']),
        (['wallet', 'ads'], ['wallet', 'ads']),
        (['gone', 'ads'], ['gone', 'ads']),
    ],
)
def test_extensions_of_profile(store: Store, names: list[str] | None, expected: list[str]):
    """Без выбора грузится всё из общей папки, как раньше. Пропавшее остаётся в списке: старт скажет, что его нет."""
    for path in (store.extensions_path / 'mail', store.extensions_path / 'ads', store.picked_extensions_path / 'wallet'):
        make_folder(path)
    (store.extensions_path / 'notes').mkdir()
    make_folder(store.extensions_path / '.new-1a2b3c4d')
    profile = Profile(name='Shop', extension_names=names)
    assert [Path(path).name for path in store.list_extension_paths(profile)] == expected


def test_choice_survives_older_version(store: Store):
    """Копия профиля берёт выбор с собой, 2.10 его не теряет, а профиль 3.0.1 без поля грузит всё, как раньше."""
    make_folder(store.picked_extensions_path / 'wallet')
    profile = store.save_profile(Profile(name='Shop', extension_names=['wallet']))
    assert store.clone_profile(profile.profile_id).extension_names == ['wallet']
    rewrite_as_2_10(store.determine_profile_path(profile))
    reloaded = Store(store.data_path)
    reloaded.load()
    assert reloaded.find_profile('Shop').extension_names == ['wallet']
    assert Profile.model_validate({'name': 'Old', 'extensions': True}).extension_names is None


@pytest.mark.parametrize(
    ('fields', 'expected'),
    [
        ({'extension_names': ['wallet', 'ads', 'wallet']}, (['ads', 'wallet'], True)),
        ({'extension_names': []}, ([], False)),
        ({'extension_names': None}, (None, True)),
        ({'extension_names': ['wallet'], 'extensions': False}, (['wallet'], False)),
        ({'extensions': False}, (['ads'], False)),
        ({'notes': 'x'}, (['ads'], True)),
    ],
)
def test_choice_of_script(store: Store, fields: dict, expected: tuple[list[str] | None, bool]):
    """Список включает загрузку, пустой выключает: версия 3.0.1 знает только выключатель. Явный выключатель главнее."""
    for name in ('ads', 'wallet'):
        make_folder(store.extensions_path / name)
    profile = store.save_profile(Profile(name='Shop', extension_names=['ads']))
    changed = ProfileWriter(store).change_profile(profile=profile, fields=ProfileFields.model_validate(fields))
    assert (changed.extension_names, changed.extensions) == expected


@pytest.mark.parametrize(('names', 'expected_names'), [([], None), (['wallet'], ['wallet'])])
def test_old_switch_turned_on(store: Store, names: list[str], expected_names: list[str] | None):
    """Скрипт для API 3.0.1 знает только выключатель: после «ни одного» он снова грузит общие, а выбор по именам остаётся."""
    profile = store.save_profile(Profile(name='Shop', extension_names=names, extensions=False))
    changed = ProfileWriter(store).change_profile(profile=profile, fields=ProfileFields(extensions=True))
    assert (changed.extension_names, changed.extensions) == (expected_names, True)


def test_unknown_name_refused(store: Store):
    """Опечатка в имени: отказ с именами, которые есть, профиль не изменился и не создан."""
    make_folder(store.extensions_path / 'sample-wallet')
    fields = ProfileFields(extension_names=['sample-walet'])
    with pytest.raises(ExtensionNotFoundError, match='no extension "sample-walet". It has: sample-wallet'):
        ProfileWriter(store).create_profile(name='Shop', fields=fields)
    assert not store.list_profiles()


def test_same_files_wait_for_nobody(store: Store, catalog: ExtensionCatalog):
    """Сценарии, запущенные разом с тем же расширением, сравнивают его каждый сам, а не по очереди под замком."""
    wallet = catalog.install(package=open_wallet(), is_shared=False)
    with ThreadPoolExecutor() as pool, store.lock_extensions():
        again = pool.submit(catalog.install, package=open_wallet(), is_shared=False)
        assert again.result(timeout=5) == wallet


def test_folder_that_goes_is_not_same(catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Другой сценарий ставит новую версию, пока этот сравнивает файлы: файл пропал из-под рук, это не ошибка, а другая версия."""
    wallet = catalog.install(package=open_wallet(), is_shared=False)

    def lose_file(_reader: ExtensionReader, folder: Path):
        raise FileNotFoundError(errno.ENOENT, 'No such file or directory', str(folder / 'page.js'))

    monkeypatch.setattr(ExtensionReader, 'read_folder', lose_file)
    assert not catalog.is_same(package=open_wallet(), extension=wallet)


def test_deletion_waits_for_new_version(store: Store, catalog: ExtensionCatalog):
    """Сценарий ставит новую версию под замком: удаление ждёт его, а не вынимает папку у него из-под рук."""
    wallet = catalog.install(package=open_wallet(), is_shared=False)
    with ThreadPoolExecutor() as pool:
        with store.lock_extensions():
            deletion = pool.submit(catalog.delete, wallet)
            with pytest.raises(TimeoutError):
                deletion.result(timeout=0.2)
            assert wallet.path.exists()
        deletion.result(timeout=10)
    assert not wallet.path.exists()


def test_deleted_leaves_profiles(store: Store, catalog: ExtensionCatalog):
    """Удалённое расширение уходит из профилей, которые его выбрали: иначе каждый старт предупреждал бы о нём."""
    wallet = catalog.add(package=open_wallet(), is_shared=False)
    ads = catalog.add(package=open_wallet(name='Ads'), is_shared=True)
    both = store.save_profile(Profile(name='Both', extension_names=['sample-wallet', 'ads']))
    only = store.save_profile(Profile(name='Only', extension_names=['sample-wallet']))
    usual = store.save_profile(Profile(name='Usual'))
    assert {profile.name for profile in catalog.list_users(wallet)} == {'Both', 'Only'}
    assert {profile.name for profile in catalog.list_users(ads)} == {'Both', 'Usual'}
    catalog.delete(wallet)
    assert catalog.list_extensions() == [ads]
    profiles = [store.get_profile(profile.profile_id) for profile in (both, only, usual)]
    assert [(profile.extension_names, profile.extensions) for profile in profiles] == [(['ads'], True), ([], False), (None, True)]


def test_open_profile_keeps_extension(store: Store, catalog: ExtensionCatalog, monkeypatch: pytest.MonkeyPatch):
    """Профиль с расширением открыт, пусть и в другой программе: ни замены, ни удаления под работающим браузером."""
    wallet = catalog.add(package=open_wallet(), is_shared=True)
    store.save_profile(Profile(name='Shop DE'))
    store.save_profile(Profile(name='Shop FR', extensions=False))
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: True)
    for change in (lambda: catalog.install(package=open_wallet(version='1.3.0'), is_shared=False), lambda: catalog.delete(wallet)):
        with pytest.raises(ExtensionInUseError, match='^Close Shop DE first: Sample Wallet is loaded there.$'):
            change()
    assert catalog.list_extensions() == [wallet]


def test_linked_folder_stays(store: Store, catalog: ExtensionCatalog, tmp_path: Path):
    """Разработчик положил в extensions/ ссылку на свою папку: новая версия её не заменяет, удаляется только ссылка."""
    source = make_folder(tmp_path / 'work')
    store.extensions_path.mkdir(parents=True)
    (store.extensions_path / 'own').symlink_to(source)
    [own] = catalog.list_extensions()
    assert catalog.find_twin(open_wallet()) is None
    catalog.delete(own)
    assert not catalog.list_extensions()
    assert (source / 'manifest.json').exists()


def test_odd_folder_name_goes_into_json():
    """Имя папки на Linux не в UTF-8: у расширения есть имя и id, иначе список в окне и в API не открыть."""
    manifest = ExtensionReader().read_archive(make_zip({'manifest.json': json.dumps(MANIFEST | {'name': '__MSG_gone__'})})).manifest
    extension = manifest.generate_extension(path=Path('/ext/caf\udce9-wallet'), is_shared=True)
    assert (extension.name, extension.title, len(extension.extension_id)) == ('caf?-wallet', 'caf?-wallet', 32)


def test_picked_folder_wins(store: Store):
    """Человек положил в общую папку другое расширение с тем же именем: профиль грузит то, которое выбрал."""
    make_folder(store.picked_extensions_path / 'wallet')
    make_folder(store.extensions_path / 'wallet')
    profile = Profile(name='Shop', extension_names=['wallet'])
    assert store.list_extension_paths(profile) == [str((store.picked_extensions_path / 'wallet').resolve())]


def test_library_takes_extensions(tmp_path: Path):
    """Скрипт добавляет расширение и выбирает его для профиля и для профиля на один раз."""
    source = tmp_path / 'wallet.zip'
    source.write_bytes(make_zip({'manifest.json': json.dumps(MANIFEST)}))
    profiles = Profiles(tmp_path / 'data')
    added = profiles.add_extension(source)
    assert (added.name, added.is_shared) == ('sample-wallet', False)
    assert profiles.add_extension(source) == added
    assert profiles.list_extensions() == [added]
    options = {'browser': BrowserKind.CHROMIUM, 'data_path': tmp_path / 'data', 'extension_names': ['sample-wallet']}
    expected = [str((profiles.store.picked_extensions_path / 'sample-wallet').resolve())]
    assert AsyncAntidetect(profile='Shop', **options).resolve_target().extension_paths == expected
    assert AsyncAntidetect(profile='Shop', data_path=tmp_path / 'data').resolve_target().extension_paths == expected
    throwaway = AsyncAntidetect(**options)
    try:
        assert throwaway.resolve_target().extension_paths == expected
    finally:
        throwaway.cleanup()
    with pytest.raises(ExtensionNotFoundError):
        AsyncAntidetect(**options | {'extension_names': ['gone']}).resolve_target()
