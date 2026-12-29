import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest

from antidetect.bookmark_text import BookmarkText
from antidetect.browser import ChromeProcess
from antidetect.constants import BOOKMARK_LIMIT
from antidetect.manager import ProfileManager
from antidetect.shared_bookmarks import BookmarkTree, SharedFolder
from antidetect.store import Store
from antidetect.structures import Profile, SharedBookmarks, SharedLink, utc_now

LINKS_TEXT = """
Mail https://mail.example/

Shops:
Amazon https://amazon.example/

Shops / Germany:
Otto https://otto.example/
"""
# Файл, который записал сам ABS 159 с одной закладкой человека.
CHROME_FILE = """{
   "checksum": "bdc5a1d850fc15eefd6b1fa236e2c12e",
   "roots": {
      "bookmark_bar": {
         "children": [ {
            "date_added": "13442980957123642",
            "date_last_used": "0",
            "guid": "b275ce15-9633-43b2-8c7b-fe15b21ac335",
            "id": "5",
            "meta_info": {
               "power_bookmark_meta": ""
            },
            "name": "Мои 😀",
            "type": "url",
            "url": "https://mine.example/"
         } ],
         "date_added": "13442980956316111",
         "date_last_used": "0",
         "date_modified": "13442980957123642",
         "guid": "0bc5d13f-2cba-5d74-951f-3f233fe6c908",
         "id": "1",
         "name": "Bookmarks Bar",
         "type": "folder"
      },
      "other": {
         "children": [  ],
         "date_added": "13442980956316111",
         "date_last_used": "0",
         "date_modified": "0",
         "guid": "82b081ec-3dd3-529c-8475-ab6c344590dd",
         "id": "2",
         "name": "Other Bookmarks",
         "type": "folder"
      },
      "synced": {
         "children": [  ],
         "date_added": "13442980956316111",
         "date_last_used": "0",
         "date_modified": "0",
         "guid": "4cf2e351-0e85-532b-bb37-df045d8f8d0f",
         "id": "3",
         "name": "Mobile Bookmarks",
         "type": "folder"
      }
   },
   "version": 1
}"""


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """
    Пустая папка данных.
    """
    store: Store = Store(tmp_path / 'home')
    store.load()

    return store


@pytest.fixture
def folder(store: Store) -> SharedFolder:
    """
    Общие закладки пустой папки данных.
    """
    return SharedFolder(store)


@pytest.fixture
def profile(store: Store) -> Profile:
    """
    Закрытый профиль с тегом.
    """
    return store.save_profile(Profile(name='Ann', tags=['shop']))


def generate_shared(text: str = LINKS_TEXT, tags: tuple[str, ...] = ()) -> SharedBookmarks:
    """
    Общие закладки из строк человека.
    """
    return SharedBookmarks(links=BookmarkText.parse(text), tags=list(tags))


def determine_file(store: Store, profile: Profile) -> Path:
    """
    Файл закладок профиля.
    """
    return store.determine_browser_path(profile) / 'Default' / 'Bookmarks'


def write_file(store: Store, profile: Profile, text: str) -> Path:
    """
    Положить профилю файл закладок, как будто Chrome уже запускался.
    """
    path: Path = determine_file(store=store, profile=profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')

    return path


def describe(node: dict) -> str | dict[str, list]:
    """
    Закладка как название, папка как словарь с содержимым.
    """
    if node['type'] == 'url':
        return node['name']

    return {node['name']: [describe(child) for child in node['children']]}


def read_bar(path: Path) -> list[str | dict[str, list]]:
    """
    Панель закладок файла.
    """
    root: dict = json.loads(path.read_text(encoding='utf-8'))['roots']['bookmark_bar']

    return [describe(child) for child in root['children']]


SHARED_FOLDER = {'Shared': ['Mail', {'Shops': ['Amazon', {'Germany': ['Otto']}]}]}


@pytest.mark.parametrize(
    argnames=('line', 'title', 'url'),
    argvalues=[
        ('https://shop.example', 'shop.example', 'https://shop.example/'),
        ('www.shop.example/a?b=1', 'shop.example', 'https://www.shop.example/a?b=1'),
        ('Shop https://shop.example/a', 'Shop', 'https://shop.example/a'),
        ('Shop — https://shop.example?id=7', 'Shop', 'https://shop.example/?id=7'),
        ('Best shop: shop.example', 'Best shop', 'https://shop.example/'),
        ('Мой магазин\thttps://shop.example/', 'Мой магазин', 'https://shop.example/'),
        ('Flags chrome://flags/', 'Flags', 'chrome://flags/'),
    ],
)
def test_line_with_site(line: str, title: str, url: str):
    """
    Строку человек пишет как удобно: с названием, без него и без https.
    """
    assert BookmarkText.parse(line) == [SharedLink(title=title, url=url)]


@pytest.mark.parametrize(
    'line',
    ['Shops', 'Shops:', 'Node.js:', 'javascript:alert(1)'],
)
def test_line_without_site(line: str):
    """
    Папка с точкой в имени пишется с двоеточием, скрипты и файлы закладкой не становятся.
    """
    links: list[SharedLink] = BookmarkText.parse(f'{line}\nhttps://a.example/')
    assert [link.url for link in links] == ['https://a.example/']
    assert links[0].folder == line.strip(' :/')
    assert BookmarkText.find_unknown_lines(line) == {}


@pytest.mark.parametrize(
    'line',
    ['file:///etc/hosts', 'ebay https://ebay.example hello', 'https://', 'https://[::1/x'],
)
def test_link_not_understood(line: str):
    """
    Строка со ссылкой, которую не разобрать, названа и не становится папкой для следующих.
    """
    text: str = f'Shops\n{line}\nhttps://a.example/'
    [link] = BookmarkText.parse(text)
    assert (link.url, link.folder) == ('https://a.example/', 'Shops')
    assert BookmarkText.find_unknown_lines(text) == {2: line}


def test_text_saved_unchanged():
    """
    Открыл окно и сохранил без правок: закладки те же.
    """
    links: list[SharedLink] = BookmarkText.parse(f'Node.js:\nDocs a.example\n{LINKS_TEXT}')
    assert BookmarkText.parse(BookmarkText.generate(links)) == links


def test_browser_page_with_folders():
    """
    Chrome выгружает закладки страницей: папки остаются, а панель и закладки-скрипты нет.
    """
    page: str = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
        <TITLE>Bookmarks</TITLE><H1>Bookmarks</H1><DL><p>
        <DT><H3 PERSONAL_TOOLBAR_FOLDER="true">Bookmarks bar</H3><DL><p>
        <DT><A HREF="https://news.example/">News &amp; more</A>
        <DT><H3>Shops</H3><DL><p>
        <DT><H3>Germany</H3><DL><p><DT><A HREF="https://otto.example/">Otto</A></DL><p>
        <DT><A HREF="https://amazon.example/">Amazon</A></DL><p>
        <DT><A HREF="javascript:alert(1)">Script</A></DL><p></DL>"""
    links: list[SharedLink] = BookmarkText.parse_page(page.encode())
    assert [(link.title, link.folder) for link in links] == [
        ('News & more', ''),
        ('Otto', 'Shops / Germany'),
        ('Amazon', 'Shops'),
    ]


def test_new_profile_gets_folder(store: Store, folder: SharedFolder, profile: Profile):
    """
    Профиль, который ещё не запускали, получает целый файл с тремя корнями Chrome.
    """
    folder.save(generate_shared())
    folder.apply(profile)
    path: Path = determine_file(store=store, profile=profile)
    assert read_bar(path) == [SHARED_FOLDER]
    content: dict = json.loads(path.read_text(encoding='utf-8'))
    assert content['version'] == 1
    assert set(content['roots']) == {'bookmark_bar', 'other', 'synced'}


def test_own_bookmarks_stay(store: Store, folder: SharedFolder, profile: Profile):
    """
    Свои закладки, их номера и данные синхронизации не меняются.
    """
    text: str = CHROME_FILE.replace(
        '"version": 1',
        '"sync_metadata": "AAAA", "version": 1',
    )
    path: Path = write_file(store=store, profile=profile, text=text)
    mine: dict = json.loads(CHROME_FILE)['roots']['bookmark_bar']['children'][0]
    folder.save(generate_shared())
    folder.apply(profile)
    content: dict = json.loads(path.read_text(encoding='utf-8'))
    assert content['roots']['bookmark_bar']['children'][0] == mine
    assert content['sync_metadata'] == 'AAAA'
    assert read_bar(path) == ['Мои 😀', SHARED_FOLDER]


def test_same_bookmarks_do_not_rewrite(store: Store, folder: SharedFolder, profile: Profile):
    """
    Второй запуск без перемен файл не трогает.
    """
    folder.save(generate_shared())
    folder.apply(profile)
    path: Path = determine_file(store=store, profile=profile)
    # Chrome пишет ключи по алфавиту и с отступами, порядок в файле не повод его переписывать.
    content: dict = json.loads(path.read_text(encoding='utf-8'))
    text: str = json.dumps(content, sort_keys=True)
    path.write_text(text, encoding='utf-8')
    folder.apply(profile)
    assert path.read_text(encoding='utf-8') == text


def test_changed_list_keeps_added_ones(store: Store, folder: SharedFolder, profile: Profile):
    """
    То, что человек сам положил в общую папку, переживает новый список и его удаление.
    """
    folder.save(generate_shared())
    folder.apply(profile)
    path: Path = determine_file(store=store, profile=profile)
    content: dict = json.loads(path.read_text(encoding='utf-8'))
    shared_node: dict = content['roots']['bookmark_bar']['children'][0]
    shops: dict = shared_node['children'][1]
    shops['children'].append({
        'guid': '5a0f2f3e-7a55-4a4e-9d58-0a8a0a4f3a11',
        'id': '99',
        'name': 'My shop',
        'type': 'url',
        'url': 'https://my.example/',
    })
    # Папку человек перетащил в «Другие закладки».
    content['roots']['bookmark_bar']['children'] = []
    content['roots']['other']['children'] = [shared_node]
    path.write_text(json.dumps(content), encoding='utf-8')

    folder.save(generate_shared('Only https://only.example/'))
    folder.apply(profile)
    other: dict = json.loads(path.read_text(encoding='utf-8'))['roots']['other']
    assert describe(other) == {
        'Other bookmarks': [{'Shared': ['Only', {'Shops': ['My shop']}]}],
    }
    assert read_bar(path) == []

    folder.save(SharedBookmarks())
    folder.apply(profile)
    other = json.loads(path.read_text(encoding='utf-8'))['roots']['other']
    assert describe(other) == {
        'Other bookmarks': [{'Shared': [{'Shops': ['My shop']}]}],
    }


def test_moved_out_bookmark_belongs_to_person(
    store: Store,
    folder: SharedFolder,
    profile: Profile,
):
    """
    Закладку, которую вытащили из общей папки, новый список уже не удаляет.
    """
    folder.save(generate_shared())
    folder.apply(profile)
    path: Path = determine_file(store=store, profile=profile)
    content: dict = json.loads(path.read_text(encoding='utf-8'))
    children: list[dict] = content['roots']['bookmark_bar']['children']
    children.append(children[0]['children'].pop(0))
    path.write_text(json.dumps(content), encoding='utf-8')
    folder.apply(profile)
    assert read_bar(path) == [SHARED_FOLDER, 'Mail']

    folder.save(SharedBookmarks())
    folder.apply(profile)
    assert read_bar(path) == ['Mail']


@pytest.mark.parametrize(
    argnames=('tags', 'is_shown'),
    argvalues=[
        ((), True),
        (('shop', 'mail'), True),
        (('mail',), False),
    ],
)
def test_tags_choose_profiles(
    store: Store,
    folder: SharedFolder,
    profile: Profile,
    tags: tuple[str, ...],
    is_shown: bool,
):
    """
    Без тегов папка у всех, с тегами только у профилей с одним из них.
    """
    folder.save(generate_shared(tags=tags))
    folder.apply(profile)
    assert determine_file(store=store, profile=profile).exists() is is_shown


def test_tag_taken_away_removes_folder(store: Store, folder: SharedFolder, profile: Profile):
    """
    Профиль, который больше не подходит, теряет только общую папку.
    """
    path: Path = write_file(store=store, profile=profile, text=CHROME_FILE)
    folder.save(generate_shared())
    folder.apply(profile)
    folder.save(generate_shared(tags=('mail',)))
    folder.apply(profile)
    assert read_bar(path) == ['Мои 😀']


def test_ids_differ_between_profiles(store: Store, folder: SharedFolder, profile: Profile):
    """
    Номера закладок уходят в Google вместе с синхронизацией: у двух профилей общих быть не должно.
    """
    other: Profile = store.save_profile(Profile(name='Bob'))
    folder.save(generate_shared())
    ids_by_name: dict[str, set[str]] = {}
    for one in (profile, other):
        folder.apply(one)
        path: Path = determine_file(store=store, profile=one)
        tree: BookmarkTree = BookmarkTree(
            text=path.read_text(encoding='utf-8'),
            profile_id=one.profile_id,
        )
        ids_by_name[one.name] = {
            node['guid']
            for node in tree._walk(tree.roots[0]['children'][0])
        }
    assert not ids_by_name['Ann'] & ids_by_name['Bob']
    assert {UUID(guid).version for guid in ids_by_name['Ann']} == {4}


def test_encrypted_copy_goes(store: Store, folder: SharedFolder, profile: Profile):
    """
    Chrome 160 читает сначала шифрованную копию: старая спрятала бы новую папку.
    """
    path: Path = write_file(store=store, profile=profile, text=CHROME_FILE)
    encrypted_path: Path = path.with_name('EncryptedBookmarks2')
    encrypted_path.write_bytes(b'v10')
    folder.save(generate_shared())
    folder.apply(profile)
    assert not encrypted_path.exists()


@pytest.mark.parametrize(
    ('changed_after_s', 'is_kept'),
    [(5, False), (3600, True), (-3600, False)],
)
def test_newer_encrypted_file(
    store: Store,
    folder: SharedFolder,
    profile: Profile,
    changed_after_s: int,
    is_kept: bool,
):
    """
    Зашифрованный файл новее открытого на недели. Chrome 160 сам создал его сразу после старта: там
    то же самое, список пишем. Его меняли через час после старта, а открытый нет: там закладки,
    которых в открытом нет, не трогаем.
    """
    path: Path = write_file(store=store, profile=profile, text=CHROME_FILE)
    encrypted_path: Path = path.with_name('EncryptedBookmarks2')
    encrypted_path.write_bytes(b'v10')
    started_at: datetime = utc_now() - timedelta(days=1)
    started: Profile = profile.model_copy(
        update={'last_started_at': started_at},
    )
    old_time: float = started_at.timestamp() - 14 * 86_400
    changed_time: float = started_at.timestamp() + changed_after_s
    os.utime(path, (old_time, old_time))
    os.utime(encrypted_path, (changed_time, changed_time))
    folder.save(generate_shared())
    folder.apply(started)
    assert encrypted_path.exists() is is_kept
    assert (path.read_text(encoding='utf-8') == CHROME_FILE) is is_kept


def test_only_encrypted_file_is_left_alone(
    store: Store,
    folder: SharedFolder,
    profile: Profile,
):
    """
    Без открытого файла свои закладки только в шифрованном: новый файл их бы заслонил.
    """
    path: Path = determine_file(store=store, profile=profile)
    path.parent.mkdir(parents=True)
    encrypted_path: Path = path.with_name('EncryptedBookmarks2')
    encrypted_path.write_bytes(b'v10')
    folder.save(generate_shared())
    folder.apply(profile)
    assert not path.exists()
    assert encrypted_path.read_bytes() == b'v10'


@pytest.mark.parametrize(
    'text',
    [
        '',
        '{',
        '[]',
        '{"version": 1}',
        '{"version": 2, "roots": {}}',
        CHROME_FILE.replace('"version": 1', '"version": 2'),
        CHROME_FILE.replace('"synced"', '"mobile"'),
        CHROME_FILE.replace('"id": "5"', '"id": "x"'),
    ],
)
def test_unknown_file_is_left_alone(
    store: Store,
    folder: SharedFolder,
    profile: Profile,
    text: str,
):
    """
    Файл, который не разобрать, остаётся как есть, а профиль запускается.
    """
    path: Path = write_file(store=store, profile=profile, text=text)
    folder.save(generate_shared())
    folder.apply(profile)
    assert path.read_text(encoding='utf-8') == text


def test_open_profile_waits(
    store: Store,
    folder: SharedFolder,
    profile: Profile,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Chrome держит закладки в памяти и затёр бы файл: открытый профиль ждёт следующего запуска.
    """
    monkeypatch.setattr(ChromeProcess, 'is_running', lambda process: True)
    folder.save(generate_shared())
    folder.apply(profile)
    assert not determine_file(store=store, profile=profile).exists()


def test_long_list_does_not_break_start(store: Store, folder: SharedFolder, profile: Profile):
    """
    Список, который дописали в файл руками, не мешает запуску профиля.
    """
    lines: list[str] = [f'https://a{index}.example/' for index in range(BOOKMARK_LIMIT + 1)]
    folder.save(generate_shared('\n'.join(lines)))
    folder.apply(profile)
    assert not determine_file(store=store, profile=profile).exists()


def test_broken_list_is_set_aside(folder: SharedFolder):
    """
    Испорченный bookmarks.json откладывается в сторону, а не роняет окно.
    """
    folder.path.write_text('{"links": 5}', encoding='utf-8')
    assert folder.read() == SharedBookmarks()
    assert not folder.path.exists()


def test_checksum_is_that_of_chrome(profile: Profile):
    """
    Для того же дерева выходит та же контрольная сумма, что записал сам браузер.
    """
    tree: BookmarkTree = BookmarkTree(text=CHROME_FILE, profile_id=profile.profile_id)
    assert json.loads(tree.generate())['checksum'] == json.loads(CHROME_FILE)['checksum']


def test_manager_reads_same_file(tmp_path: Path):
    """
    Окно и запуск профиля читают один и тот же список.
    """
    manager: ProfileManager = ProfileManager(tmp_path / 'home')
    assert manager.shared_folder.path == manager.store.data_path / 'bookmarks.json'
