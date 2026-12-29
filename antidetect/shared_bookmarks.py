import json
from collections.abc import Iterator
from hashlib import md5, sha256
from pathlib import Path
from time import time_ns
from uuid import UUID, uuid4

from loguru import logger
from pydantic import JsonValue, ValidationError

from antidetect.bookmark_text import BookmarkText
from antidetect.browser import ChromeProcess
from antidetect.constants import (
    BOOKMARK_LIMIT,
    BOOKMARK_ROOTS,
    BOOKMARKS_FILE,
    CHROME_EPOCH_OFFSET_US,
    ENCRYPTED_BOOKMARKS_FILE,
    PROFILE_BOOKMARKS_FILE,
)
from antidetect.store import Store
from antidetect.structures import FoundFolder, Profile, SharedBookmarks


class BookmarkFormatError(ValueError):
    """
    File of bookmarks that Chrome itself would not read.
    """


class BookmarkTree:
    """
    File 'Bookmarks' of one profile with the shared folder in it.
    """

    def __init__(self, text: str | None, profile_id: str):
        self.content: dict[str, JsonValue] = (
            self._generate_content() if text is None else self._parse(text)
        )
        self.roots: list[dict] = [
            self.content['roots'][name]
            for name, _, _ in BOOKMARK_ROOTS
        ]
        self.shared_ids: dict[str, None] = dict.fromkeys(
            self._generate_id(profile_id=profile_id, index=index)
            for index in range(BOOKMARK_LIMIT + 1)
        )
        self.last_node_id: int = max(
            int(node['id'])
            for node in self._walk_roots()
        )
        self.free_ids: Iterator[str] = iter(self.shared_ids)
        self.old_node_by_id: dict[str, dict] = {}

    @staticmethod
    def _generate_time() -> str:
        """
        Generate the time of now in microseconds since 1601: '13442980957123642'.
        """
        return str(time_ns() // 1000 + CHROME_EPOCH_OFFSET_US)

    @classmethod
    def _generate_content(cls) -> dict[str, JsonValue]:
        """
        Generate the file of a profile that Chrome has never started.
        """
        roots: dict[str, JsonValue] = {}
        for index, (name, title, guid) in enumerate(BOOKMARK_ROOTS):
            roots[name] = {
                'children': [],
                'date_added': cls._generate_time(),
                'date_last_used': '0',
                'date_modified': '0',
                'guid': guid,
                'id': str(index + 1),
                'name': title,
                'type': 'folder',
            }

        return {'roots': roots, 'version': 1}

    @staticmethod
    def _parse(text: str) -> dict[str, JsonValue]:
        """
        Parse the file, refuse one that Chrome does not load.
        """
        content: dict[str, JsonValue] = json.loads(text)
        roots: dict[str, dict] = content['roots']
        is_right: bool = content['version'] == 1 and all(
            isinstance(roots[name]['children'], list)
            for name, _, _ in BOOKMARK_ROOTS
        )
        if not is_right:
            raise BookmarkFormatError('Unknown format of bookmarks')

        return content

    @staticmethod
    def _generate_id(profile_id: str, index: int) -> str:
        """
        Generate the id of a shared bookmark in one profile, it looks like a random one.
        """
        # Chrome with a synced account sends the ids to Google: equal ones would link profiles.
        digest: bytes = sha256(f'{profile_id}/{index}'.encode()).digest()

        return str(UUID(bytes=digest[:16], version=4))

    @classmethod
    def _walk(cls, node: dict) -> Iterator[dict]:
        """
        Go through a bookmark and everything inside it, in the order of the file.
        """
        yield node
        for child in node.get('children', []):
            yield from cls._walk(child)

    def _walk_roots(self) -> Iterator[dict]:
        """
        Go through all bookmarks of the file.
        """
        for root in self.roots:
            yield from self._walk(root)

    def _find_folder(self) -> FoundFolder | None:
        """
        Find the shared folder, a person can have moved it.
        """
        folder_id: str = next(iter(self.shared_ids))
        for node in self._walk_roots():
            for index, child in enumerate(node.get('children', [])):
                if child.get('guid') == folder_id:
                    return FoundFolder(
                        siblings=node['children'],
                        index=index,
                        folder=child,
                    )

        return None

    def _collect_foreign(
        self,
        folder: dict,
        way: tuple[str, ...] = (),
    ) -> list[tuple[tuple[str, ...], dict]]:
        """
        Collect what a person has put into the shared folder, with the names of the folders.
        """
        foreign: list[tuple[tuple[str, ...], dict]] = []
        for child in folder['children']:
            if child.get('guid') not in self.shared_ids:
                foreign.append((way, child))
            elif child['type'] == 'folder':
                foreign += self._collect_foreign(
                    folder=child,
                    way=(*way, child['name']),
                )

        return foreign

    def _free_moved(self, nodes: list[dict]):
        """
        Give new ids to shared bookmarks that a person has moved into folders of their own.
        """
        for node in nodes:
            for inner_node in self._walk(node):
                if inner_node.get('guid') in self.shared_ids:
                    inner_node['guid'] = str(uuid4())

    def _generate_node(
        self,
        guid: str,
        title: str,
        url: str | None = None,
    ) -> dict[str, JsonValue]:
        """
        Generate a bookmark with the dates that it had, or a folder without a link.
        """
        old_node: dict[str, JsonValue] = self.old_node_by_id.get(guid, {})
        node: dict[str, JsonValue] = {
            'date_added': self._generate_time(),
            'date_last_used': '0',
            'guid': guid,
            'type': 'url' if url else 'folder',
        }
        if old_node.get('type') == node['type']:
            node |= old_node
        else:
            self.last_node_id += 1
            node['id'] = str(self.last_node_id)
        node['name'] = title
        if url:
            node['url'] = url
        else:
            node['children'] = []
            node.setdefault('date_modified', self._generate_time())

        return node

    @staticmethod
    def _find_child(folder: dict, title: str) -> dict | None:
        """
        Return the folder with this title inside another one.
        """
        for child in folder['children']:
            if child['type'] == 'folder' and child['name'] == title:
                return child

        return None

    def _open_way(
        self,
        folder: dict,
        way: tuple[str, ...],
        is_shared: bool,
    ) -> dict:
        """
        Return a folder inside another one by the names on the way to it, make the missing ones.
        """
        for title in way:
            child: dict | None = self._find_child(folder=folder, title=title)
            if not child:
                child = self._generate_node(
                    guid=next(self.free_ids) if is_shared else str(uuid4()),
                    title=title,
                )
                folder['children'].append(child)
            folder = child

        return folder

    def _generate_folder(self, shared: SharedBookmarks) -> dict[str, JsonValue]:
        """
        Generate the shared folder with its bookmarks.
        """
        folder: dict[str, JsonValue] = self._generate_node(
            guid=next(self.free_ids),
            title=shared.title,
        )
        for link in shared.links:
            parent: dict = self._open_way(
                folder=folder,
                way=BookmarkText.split_folder(link.folder),
                is_shared=True,
            )
            parent['children'].append(
                self._generate_node(
                    guid=next(self.free_ids),
                    title=link.title,
                    url=link.url,
                ),
            )

        return folder

    def update(self, shared: SharedBookmarks | None) -> bool:
        """
        Put the shared folder in or take it out, return whether the file has to change.
        """
        if shared and BookmarkText.is_too_long(shared.links):
            raise BookmarkFormatError('Too many shared bookmarks')

        old_text: str = json.dumps(self.content['roots'], sort_keys=True)
        found: FoundFolder | None = self._find_folder()
        foreign: list[tuple[tuple[str, ...], dict]] = []
        new_nodes: list[dict] = []
        if found:
            foreign = self._collect_foreign(found.folder)
            self.old_node_by_id = {
                node['guid']: node
                for node in self._walk(found.folder)
                if node.get('guid') in self.shared_ids
            }
            del found.siblings[found.index]
        self._free_moved([*self.roots, *(node for _, node in foreign)])
        if shared:
            new_nodes = [self._generate_folder(shared)]
        elif foreign:
            new_nodes = [
                self._generate_node(guid=str(uuid4()), title=found.folder['name']),
            ]
        for way, node in foreign:
            parent: dict = self._open_way(
                folder=new_nodes[0],
                way=way,
                is_shared=False,
            )
            parent['children'].append(node)
        if found:
            found.siblings[found.index:found.index] = new_nodes
        else:
            self.roots[0]['children'] += new_nodes

        return json.dumps(self.content['roots'], sort_keys=True) != old_text

    def _generate_checksum(self) -> str:
        """
        Generate the MD5 that Chrome writes beside the bookmarks.
        """
        digest = md5(usedforsecurity=False)
        for node in self._walk_roots():
            digest.update(node['id'].encode())
            digest.update(node['name'].encode('utf-16-le', errors='surrogatepass'))
            digest.update(node['type'].encode())
            digest.update(node.get('url', '').encode())

        return digest.hexdigest()

    def generate(self) -> str:
        """
        Generate the text of the file.
        """
        self.content['checksum'] = self._generate_checksum()
        self.content.pop('checksum_sha256', None)

        return json.dumps(
            self.content,
            ensure_ascii=False,
            indent=3,
            sort_keys=True,
        )


class SharedFolder:
    """
    Bookmarks that profiles share, in bookmarks.json of the data folder.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.path: Path = store.data_path / BOOKMARKS_FILE

    def read(self) -> SharedBookmarks:
        """
        Return the shared bookmarks, none before a person writes them.
        """
        try:
            return SharedBookmarks.model_validate_json(self.path.read_bytes())

        except FileNotFoundError:
            return SharedBookmarks()

        except ValidationError:
            self.store.set_aside(self.path)
            return SharedBookmarks()

    def save(self, shared: SharedBookmarks):
        """
        Save the shared bookmarks, profiles take them at their next start.
        """
        self.store.write_atomic(
            path=self.path,
            text=shared.model_dump_json(indent=2),
        )

    @staticmethod
    def is_shown(shared: SharedBookmarks, profile: Profile) -> bool:
        """
        Check if a profile gets the shared bookmarks.
        """
        if not shared.links:
            return False

        return not shared.tags or bool(set(shared.tags) & set(profile.tags))

    @staticmethod
    def _is_open_file_old(
        profile: Profile,
        path: Path,
        encrypted_path: Path,
    ) -> bool:
        """
        Check if the last browser has changed only the encrypted bookmarks.
        """
        if not profile.last_started_at or not encrypted_path.exists():
            return False

        # Chrome 160 writes a missing encrypted file seconds after its start and later changes both
        # at once. In its next stage, 'write_only_encrypted_read_prefer_encrypted', it changes the
        # encrypted one alone and deletes the open one only at the start after that.
        known_at: float = max(
            profile.last_started_at.timestamp(),
            path.stat().st_mtime,
        )

        return encrypted_path.stat().st_mtime - known_at > 60.0

    def _write(self, profile: Profile):
        """
        Put the shared bookmarks into the file of a profile, or take them out of it.
        """
        shared: SharedBookmarks = self.read()
        is_shown: bool = self.is_shown(shared=shared, profile=profile)
        browser_path: Path = self.store.determine_browser_path(profile)
        path: Path = browser_path / PROFILE_BOOKMARKS_FILE
        encrypted_path: Path = browser_path / ENCRYPTED_BOOKMARKS_FILE
        text: str | None = None
        is_text_lost: bool = encrypted_path.exists()
        if path.exists():
            text = path.read_text(encoding='utf-8')
            is_text_lost = self._is_open_file_old(
                profile=profile,
                path=path,
                encrypted_path=encrypted_path,
            )
        elif not is_shown:
            return

        tree: BookmarkTree = BookmarkTree(
            text=text,
            profile_id=profile.profile_id,
        )
        is_changed: bool = tree.update(shared if is_shown else None)
        if not is_changed or ChromeProcess(browser_path).is_running():
            return

        # Trap: a later Chrome keeps only the encrypted file, an open one would hide what is in it.
        if is_text_lost:
            logger.warning('Bookmarks are encrypted', profile=profile.name)
            return

        path.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_atomic(path=path, text=tree.generate())
        encrypted_path.unlink(missing_ok=True)

    def apply(self, profile: Profile):
        """
        Bring the bookmarks of a closed profile up to date, an unknown file stays as it is.
        """
        try:
            self._write(profile)

        except (
            AttributeError,
            KeyError,
            OSError,
            TypeError,
            ValueError,
        ) as error:
            logger.warning(
                'Shared bookmarks not written',
                profile=profile.name,
                error=f'{type(error).__name__}: {error}',
            )
