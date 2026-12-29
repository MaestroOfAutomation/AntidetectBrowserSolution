import base64
import json
import lzma
import os
import re
import shutil
import stat
import struct
import sys
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import IO
from urllib.parse import quote

from pydantic import JsonValue

from antidetect.constants import (
    BROKEN_ARCHIVE_TEXT,
    CRX_MAGIC,
    CRX_SIGNATURE_CONTEXT,
    CRX_VERSION,
    DAMAGED_CRX_TEXT,
    EVERY_PAGE_PATTERN,
    JSON_PART_PATTERN,
    LEFT_OUT_FILE_NAMES,
    LINK_IN_ARCHIVE_TEXT,
    MANIFEST_FILE,
    NO_MANIFEST_TEXT,
    PAGE_PATTERN,
    UNSIGNED_CRX_TEXT,
    WEB_STORE_UPDATE_HOST,
    WORKER_LOADER_PATTERN,
)
from antidetect.rsa_key import RsaKey
from antidetect.structures import Extension

# A password: RuntimeError "File 'manifest.json' is encrypted, password required". The start of the
# file is cut off: ValueError 'negative seek value -10'.
ARCHIVE_ERRORS: tuple[type[Exception], ...] = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    RuntimeError,
    ValueError,
)


class ExtensionFormatError(ValueError):
    """
    File or folder that no browser loads as an extension.
    """


class ExtensionManifest:
    """
    Parser of manifest.json and of the names in _locales.
    """

    def __init__(self, read_file: Callable[[str], bytes | None]):
        self.read_file: Callable[[str], bytes | None] = read_file
        self.fields: dict[str, JsonValue] = self._parse_file(MANIFEST_FILE)
        is_extension: bool = (
            self.fields.get('manifest_version') in (2, 3)
            and isinstance(self.fields.get('name'), str)
            and isinstance(self.fields.get('version'), str)
        )
        # The manifest.json of a site: {"name": "Shop", "start_url": "/", "icons": [...]}.
        if not is_extension:
            raise ExtensionFormatError(
                f'This is not a browser extension: its {MANIFEST_FILE} is of another kind.',
            )

        self.key: bytes | None = self._parse_key()

    @staticmethod
    def _drop_comment(json_part: re.Match[str]) -> str:
        """
        Return the lines of '/* a comment */' without its text, a string as it is.
        """
        text: str = json_part.group()

        return text if text.startswith('"') else '\n' * text.count('\n')

    def _parse_file(self, name: str) -> dict[str, JsonValue]:
        """
        Parse a JSON file of the extension with the '// comments' that Chrome takes.
        """
        content: bytes | None = self.read_file(name)
        if content is None:
            raise ExtensionFormatError(NO_MANIFEST_TEXT)

        try:
            text: str = re.sub(
                JSON_PART_PATTERN,
                self._drop_comment,
                content.decode('utf-8-sig'),
                flags=re.DOTALL,
            )
            fields: JsonValue = json.loads(text, strict=False)
            # Chrome refuses a manifest with half of an emoji: '\ud83d'.
            json.dumps(fields, ensure_ascii=False).encode()

        except json.JSONDecodeError as error:
            raise ExtensionFormatError(
                f'{name} is broken at line {error.lineno}.',
            ) from None

        except (RecursionError, ValueError):
            raise ExtensionFormatError(f'{name} is broken.') from None

        if not isinstance(fields, dict):
            raise ExtensionFormatError(f'{name} is broken.')

        return fields

    def _parse_key(self) -> bytes | None:
        """
        Parse the public key that gives the extension its id, None without one.
        """
        if 'key' not in self.fields:
            return None

        # '-----BEGIN PUBLIC KEY-----\nMIIB...\n-----END PUBLIC KEY-----', or 'MIIB...'.
        text: str = re.sub(r'-----[^-]*-----|\s', '', str(self.fields['key']))
        try:
            return base64.b64decode(text, validate=True) or None

        except ValueError:
            raise ExtensionFormatError(
                f'"key" in {MANIFEST_FILE} is broken: no browser loads this extension.',
            ) from None

    @staticmethod
    def parse_version(version: str) -> tuple[int, ...]:
        """
        Parse a version as Chrome compares it: '1.10' -> (1, 10, 0, 0).
        """
        numbers: list[int] = [
            int(digits)
            for digits in re.findall(r'\d+', version)
        ]

        return tuple([*numbers, 0, 0, 0, 0][:4])

    @staticmethod
    def generate_id(content: bytes) -> str:
        """
        Generate the id that Chrome gives to a key or a path: 'pmpfpnafgoajehacekmnpibboiphcaml'.
        """
        digest: str = sha256(content).hexdigest()[:32]

        return ''.join(chr(ord('a') + int(digit, 16)) for digit in digest)

    def _determine_id(self, path: Path) -> str:
        """
        Return the id of the extension in a folder.
        """
        if self.key:
            return self.generate_id(self.key)

        text: str = str(path.resolve())
        if sys.platform != 'win32':
            return self.generate_id(os.fsencode(text))

        # Chrome on Windows takes the bytes of 'C:\ext' in UTF-16.
        text = f'{text[0].upper()}{text[1:]}'

        return self.generate_id(
            text.encode('utf-16-le', errors='surrogatepass'),
        )

    def _find_message(self, language: str, key: str) -> str:
        """
        Find a text in _locales/en/messages.json, empty without it.
        """
        try:
            messages: dict[str, JsonValue] = self._parse_file(
                f'_locales/{language}/messages.json',
            )

        except ExtensionFormatError:
            return ''

        # {"appName": {"message": "Sample Wallet"}}, Chrome finds it by 'APPNAME' too.
        message_by_key: dict[str, JsonValue] = {
            name.lower(): message
            for name, message in messages.items()
        }
        message: JsonValue = message_by_key.get(key.lower())
        if not isinstance(message, dict):
            return ''

        return str(message.get('message', ''))

    def find_title(self) -> str:
        """
        Find the name of the extension: '__MSG_appName__' -> 'Sample Wallet', empty without one.
        """
        title: str = self.fields['name'].strip()
        translated: re.Match[str] | None = re.fullmatch(r'__MSG_(.+)__', title)
        if translated:
            title = ''
            default_language: str = str(self.fields.get('default_locale'))
            for language in ('en', default_language):
                if not title and re.fullmatch(r'\w+', language):
                    title = self._find_message(
                        language=language,
                        key=translated[1],
                    )

        title = ' '.join(title.split())

        return title if len(title) <= 80 else f'{title[:79]}…'

    def _list_texts(self, field_name: str) -> list[str]:
        """
        Return the texts of a list in the manifest.
        """
        texts: JsonValue = self.fields.get(field_name)

        return [
            text
            for text in (texts if isinstance(texts, list) else [])
            if isinstance(text, str)
        ]

    def _list_script_pages(self) -> list[str]:
        """
        Return the pages of the content scripts: 'https://*/*'.
        """
        scripts: JsonValue = self.fields.get('content_scripts')

        return [
            page
            for script in (scripts if isinstance(scripts, list) else [])
            if isinstance(script, dict) and isinstance(script.get('matches'), list)
            for page in script['matches']
            if isinstance(page, str)
        ]

    def _find_icon(self) -> str:
        """
        Find the file of the icon for the list: {"16": "a.png", "48": "/b.png"} -> 'b.png'.
        """
        icons: JsonValue = self.fields.get('icons')
        name_by_size: dict[int, str] = {
            int(size): name.lstrip('/')
            for size, name in (icons if isinstance(icons, dict) else {}).items()
            if size.isdecimal() and isinstance(name, str)
        }
        if not name_by_size:
            return ''

        size: int = min(
            (size for size in name_by_size if size >= 48),
            default=max(name_by_size),
        )
        path: PurePosixPath = PurePosixPath(name_by_size[size])

        return '' if '..' in path.parts else str(path)

    def _is_visible(self) -> bool:
        """
        Check if any site can ask for a file of the extension and find out that it is there.
        """
        raw_resources: JsonValue = self.fields.get('web_accessible_resources')
        resources: list[JsonValue] = (
            raw_resources
            if isinstance(raw_resources, list)
            else []
        )
        # Manifest V2 opens these files to every site: ["icon.png"].
        if any(isinstance(resource, str) for resource in resources):
            return True

        # V3: [{"resources": ["icon.png"], "matches": ["<all_urls>"], "use_dynamic_url": true}].
        # With the last field the address of a file is another one at every start.
        pages: list[JsonValue] = [
            page
            for resource in resources
            if isinstance(resource, dict)
            and resource.get('resources')
            and resource.get('use_dynamic_url') is not True
            and isinstance(resource.get('matches'), list)
            for page in resource['matches']
        ]

        return any(
            re.fullmatch(EVERY_PAGE_PATTERN, str(page))
            for page in pages
        )

    def _is_from_store(self) -> bool:
        """
        Check if the Chrome Web Store has given the files.
        """
        # 'https://clients2.google.com/service/update2/crx'.
        update_url: str = str(self.fields.get('update_url', ''))

        return bool(self.key) and f'//{WEB_STORE_UPDATE_HOST}/' in update_url

    @staticmethod
    def generate_name(path: Path) -> str:
        """
        Generate the name of an extension from its folder.
        """
        # A folder of Linux can have a name that is not UTF-8, JSON does not take it: 'caf\udce9'.
        return path.name.encode(errors='replace').decode()

    def generate_extension(self, path: Path, is_shared: bool) -> Extension:
        """
        Generate what the app shows about the extension in a folder.
        """
        # Bitwarden: "optional_permissions": ["nativeMessaging", "privacy"], it only turns the
        # passwords of Chrome off with it. Chrome drops an optional "proxy".
        permissions: list[str] = [
            *self._list_texts('permissions'),
            *self._list_texts('host_permissions'),
            *self._list_script_pages(),
        ]
        pages: list[str] = [
            permission
            for permission in permissions
            if re.match(PAGE_PATTERN, permission)
        ]

        return Extension(
            name=self.generate_name(path),
            title=self.find_title() or self.generate_name(path),
            extension_id=self._determine_id(path),
            path=path,
            is_shared=is_shared,
            version=self.fields['version'][:40],
            manifest_version=self.fields['manifest_version'],
            permissions=tuple(dict.fromkeys(
                permission
                for permission in permissions
                if permission not in pages
            )),
            pages=tuple(dict.fromkeys(pages)),
            icon=self._find_icon(),
            is_visible=self._is_visible(),
            is_from_store=self._is_from_store(),
        )


class ExtensionPackage:
    """
    Files of an extension that is not in the app yet.
    """

    def __init__(
        self,
        open_by_name: dict[str, Callable[[], IO[bytes]]],
        key: bytes | None = None,
    ):
        self.open_by_name: dict[str, Callable[[], IO[bytes]]] = open_by_name
        self.manifest: ExtensionManifest = ExtensionManifest(self.read_file)
        # Trap: a .crx of a stranger can have the key of a wallet in its 'manifest.json'.
        self.key: bytes | None = key or self.manifest.key
        self.is_signed: bool = key is not None

    def read_file(self, name: str) -> bytes | None:
        """
        Read a file of the extension, None without it.
        """
        open_file: Callable[[], IO[bytes]] | None = self.open_by_name.get(name)
        if not open_file:
            return None

        try:
            with open_file() as file:
                return file.read()

        except ARCHIVE_ERRORS:
            raise ExtensionFormatError(BROKEN_ARCHIVE_TEXT) from None

    def _extract_background(self) -> dict[str, JsonValue]:
        """
        Extract the background of the manifest, nothing from one of another form.
        """
        background: JsonValue = self.manifest.fields.get('background')

        return background if isinstance(background, dict) else {}

    def _generate_loader(self, worker: str) -> bytes:
        """
        Generate the code that runs a service worker: 'lib/sw.js' -> b'import "./sw.js"'.
        """
        address: str = json.dumps(f'./{quote(PurePosixPath(worker).name)}')
        is_module: bool = self._extract_background().get('type') == 'module'
        code: str = f'import {address}' if is_module else f'importScripts({address})'

        return f'{code}\n'.encode()

    def _find_worker(self) -> str | None:
        """
        Find the file with the service worker in the manifest: 'background/sw.js'.
        """
        worker: JsonValue = self._extract_background().get('service_worker')

        return worker.lstrip('/') if isinstance(worker, str) else None

    def _find_own_worker(self) -> str | None:
        """
        Find the service worker that the author wrote behind the loader of the app.
        """
        worker: str | None = self._find_worker()
        loader: re.Match[str] | None = re.fullmatch(
            WORKER_LOADER_PATTERN,
            worker or '',
        )
        if not loader:
            return worker

        # 'background.1f3a9c2b.js' can be the name that the author gave.
        own_worker: str = f'{loader["stem"]}{loader["suffix"]}'
        if self.read_file(worker) != self._generate_loader(own_worker):
            return worker

        return own_worker

    @property
    def has_loader(self) -> bool:
        """
        Check if the manifest names the loader of the app.
        """
        return self._find_worker() != self._find_own_worker()

    def list_names(self) -> set[str]:
        """
        Return the names of the files that a copy of the extension needs.
        """
        # Chrome writes '_metadata/generated_indexed_rulesets/_ruleset1' into the folder.
        return {
            name
            for name in self.open_by_name
            if not name.startswith('_metadata/')
        }

    def _list_own_names(self) -> set[str]:
        """
        Return the names of the files that came with the extension.
        """
        names: set[str] = self.list_names()
        if self.has_loader:
            names.discard(self._find_worker())

        return names

    def _generate_fields(self, worker: str | None) -> dict[str, JsonValue]:
        """
        Generate the manifest with another file of the service worker.
        """
        if not worker:
            return self.manifest.fields

        background: dict[str, JsonValue] = self._extract_background()

        return self.manifest.fields | {
            'background': background | {'service_worker': worker},
        }

    def _list_own_fields(self) -> dict[str, JsonValue]:
        """
        Return the manifest as its author wrote it, without the key of the id.
        """
        return self._generate_fields(self._find_own_worker()) | {'key': None}

    def _generate_digest(self) -> str:
        """
        Generate the letters that change with any file of the extension: '1f3a9c2b'.
        """
        fields_text: str = json.dumps(self._list_own_fields(), sort_keys=True)
        parts: list[bytes] = [fields_text.encode()]
        for name in sorted(self._list_own_names() - {MANIFEST_FILE}):
            parts.append(name.encode(errors='replace'))
            parts.append(sha256(self.read_file(name) or b'').digest())

        return sha256(b''.join(parts)).hexdigest()[:8]

    def is_same(self, other: 'ExtensionPackage') -> bool:
        """
        Check if another package has the same files, the key of its id aside.
        """
        names: set[str] = self._list_own_names()
        if names != other._list_own_names():
            return False

        if self._list_own_fields() != other._list_own_fields():
            return False

        return all(
            self.read_file(name) == other.read_file(name)
            for name in names - {MANIFEST_FILE}
        )

    def write_loader(self, folder: Path) -> dict[str, JsonValue]:
        """
        Write a file that runs the service worker and return the manifest that names it.
        """
        # Workaround: Chrome 159 and 160 run the first 'sw.js' of an unpacked extension for ever, a
        # new version changes nothing. A worker with another address runs at once, and
        # chrome.storage, IndexedDB and the permissions stay. A loader and not a copy: a module
        # that imports '../sw.js' would run the code of a copy twice.
        worker: str | None = self._find_own_worker()
        worker_path: Path = (folder / (worker or '')).resolve()
        # Trap: "service_worker": "../../proxies.js" names a file beside the extension.
        is_inside: bool = worker_path.is_relative_to(folder.resolve())
        if not worker or not is_inside or not worker_path.is_file():
            return self.manifest.fields

        path: PurePosixPath = PurePosixPath(worker)
        # Trap: a site reads 'manifest.json' of an extension with '"resources": ["*"]'. A random
        # name would link the profiles, the digest is the same on every computer.
        loader: str = str(
            path.with_name(f'{path.stem}.{self._generate_digest()}{path.suffix}'),
        )
        (folder / loader).write_bytes(self._generate_loader(worker))

        return self._generate_fields(loader)

    def write_to(self, folder: Path, key: bytes | None):
        """
        Write the files into a new folder and the key of the id into its manifest.
        """
        folder.mkdir(parents=True)
        # Trap: 'MANIFEST.JSON' of an archive is the same file on a disk of macOS and Windows. The
        # manifest that the app has read comes last and stays.
        names: list[str] = sorted(
            self.open_by_name,
            key=lambda name: name == MANIFEST_FILE,
        )
        for name in names:
            path: Path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with self.open_by_name[name]() as source, path.open('wb') as target:
                    shutil.copyfileobj(source, target)

            except ARCHIVE_ERRORS:
                raise ExtensionFormatError(BROKEN_ARCHIVE_TEXT) from None

        fields: dict[str, JsonValue] = self.write_loader(folder)
        if key and key != self.manifest.key:
            fields = fields | {'key': base64.b64encode(key).decode()}
        if fields != self.manifest.fields:
            (folder / MANIFEST_FILE).write_text(
                json.dumps(fields, ensure_ascii=False, indent=2),
                encoding='utf-8',
            )


class ExtensionReader:
    """
    Reader of what a person gives: a .zip, a .crx of the Chrome Web Store or a folder.
    """

    def __init__(self):
        self.size_limit: int = 300 * 1024 * 1024
        self.file_limit: int = 20_000

    @staticmethod
    def read_file(folder: Path, name: str) -> bytes | None:
        """
        Read a file of an unpacked extension, None without it.
        """
        path: Path = folder / name

        return path.read_bytes() if path.is_file() else None

    def _check_size(self, sizes: list[int]):
        """
        Raise for files that are too big to be an extension.
        """
        if sum(sizes) > self.size_limit or len(sizes) > self.file_limit:
            raise ExtensionFormatError(
                'It is over 300 MB or 20 000 files: take the folder of the extension itself.',
            )

    @staticmethod
    def _parse_number(message: BytesIO) -> int:
        """
        Parse the next number of a protobuf message: b'\\x82\\xf1\\x04' -> 80002.
        """
        number: int = 0
        for shift in range(0, 64, 7):
            byte: int = message.read(1)[0]
            number |= (byte & 0x7F) << shift
            if byte < 0x80:
                break

        return number

    def parse_fields(self, content: bytes) -> dict[int, list[bytes]]:
        """
        Parse the fields of a protobuf message: b'\\x0a\\x02ab' -> {1: [b'ab']}.
        """
        contents_by_number: dict[int, list[bytes]] = defaultdict(list)
        message: BytesIO = BytesIO(content)
        while message.tell() < len(content):
            number, wire_type = divmod(self._parse_number(message), 8)
            size: int = self._parse_number(message)
            field_content: bytes = message.read(size)
            # The header of a .crx has only texts and messages: b'\x12' is field 2 of type 2.
            if wire_type != 2 or len(field_content) != size:
                raise ExtensionFormatError(DAMAGED_CRX_TEXT)

            contents_by_number[number].append(field_content)

        return contents_by_number

    def parse_crx_header(self, content: bytes) -> dict[int, list[bytes]]:
        """
        Parse the fields between b'Cr24\\x03...' and the archive.
        """
        version, size = struct.unpack('<II', content[4:12])
        if version != CRX_VERSION:
            raise ExtensionFormatError(
                'This .crx has an old format that browsers no longer take.',
            )

        return self.parse_fields(content[12:12 + size])

    @staticmethod
    def _is_signed(
        proof: dict[int, list[bytes]],
        signed_data: bytes,
        archive: bytes,
    ) -> bool:
        """
        Check the signature of a .crx, one with a key of elliptic curves counts as wrong.
        """
        digest: bytes = sha256(
            CRX_SIGNATURE_CONTEXT + struct.pack('<I', len(signed_data)) + signed_data + archive,
        ).digest()

        return RsaKey(proof[1][0]).is_signed(
            signature=proof[2][0],
            digest=digest,
        )

    def parse_crx(self, content: bytes) -> tuple[bytes, bytes]:
        """
        Parse b'Cr24\\x03...' into its archive and the key of its id, refuse a file of others.
        """
        try:
            header: dict[int, list[bytes]] = self.parse_crx_header(content)
            # The Chrome Web Store signs with its own key too: 2 and 3 are the keys with their
            # signatures, 10000 has the 16 bytes that the id comes from.
            proofs: list[dict[int, list[bytes]]] = [
                self.parse_fields(raw_proof)
                for raw_proof in [*header[2], *header[3]]
            ]
            signed_data: bytes = header[10000][0]
            digest: bytes = self.parse_fields(signed_data)[1][0]
            own_proofs: list[dict[int, list[bytes]]] = [
                proof
                for proof in proofs
                if sha256(proof[1][0]).digest()[:16] == digest
            ]
            archive_start: int = 12 + struct.unpack('<I', content[8:12])[0]
            archive: bytes = content[archive_start:]
            is_signed: bool = bool(own_proofs) and self._is_signed(
                proof=own_proofs[0],
                signed_data=signed_data,
                archive=archive,
            )

        except (struct.error, IndexError, OverflowError):
            raise ExtensionFormatError(DAMAGED_CRX_TEXT) from None

        if not is_signed:
            raise ExtensionFormatError(UNSIGNED_CRX_TEXT)

        return archive, own_proofs[0][1][0]

    @staticmethod
    def _parse_path(raw_name: str) -> PurePosixPath:
        """
        Parse the name of a file in an archive: 'wallet\\page.js' -> 'wallet/page.js'.
        """
        name: str = raw_name.replace('\\', '/')
        path: PurePosixPath = PurePosixPath(name)
        if path.is_absolute() or '..' in path.parts or ':' in name:
            raise ExtensionFormatError(
                f'A file of the archive leaves its folder: {name[:80]}. Do not use this archive.',
            )

        return path

    @staticmethod
    def _find_root(paths: list[PurePosixPath]) -> PurePosixPath:
        """
        Find the folder of the extension in an archive: 'wallet-1.2/manifest.json' -> 'wallet-1.2'.
        """
        folders: list[PurePosixPath] = [
            path.parent
            for path in paths
            if path.name == MANIFEST_FILE
        ]
        if not folders:
            raise ExtensionFormatError(NO_MANIFEST_TEXT)

        depth: int = min(len(folder.parts) for folder in folders)
        roots: list[PurePosixPath] = [
            folder
            for folder in folders
            if len(folder.parts) == depth
        ]
        if len(roots) > 1:
            names: str = ', '.join(str(root) for root in roots[:3])
            raise ExtensionFormatError(
                f'There are several extensions in it: {names}. Unpack it and take one folder.',
            )

        return roots[0]

    def read_archive(self, content: bytes) -> ExtensionPackage:
        """
        Read a .zip or a .crx.
        """
        key: bytes | None = None
        if content.startswith(CRX_MAGIC):
            # Chrome checks the signature of a .crx, but never the one of an unpacked folder.
            content, key = self.parse_crx(content)
        try:
            archive: zipfile.ZipFile = zipfile.ZipFile(BytesIO(content))

        except (zipfile.BadZipFile, NotImplementedError, ValueError):
            raise ExtensionFormatError('This is not a .zip or .crx file.') from None

        info_by_path: dict[PurePosixPath, zipfile.ZipInfo] = {}
        for info in archive.infolist():
            path: PurePosixPath = self._parse_path(info.filename)
            is_file: bool = (
                not info.is_dir()
                and LEFT_OUT_FILE_NAMES.isdisjoint(path.parts)
            )
            if is_file:
                info_by_path[path] = info
        root: PurePosixPath = self._find_root(list(info_by_path))
        sizes: list[int] = [info.file_size for info in info_by_path.values()]
        self._check_size(sizes)
        open_by_name: dict[str, Callable[[], IO[bytes]]] = {}
        for path, info in info_by_path.items():
            if not path.is_relative_to(root):
                continue

            if stat.S_ISLNK(info.external_attr >> 16):
                raise ExtensionFormatError(
                    LINK_IN_ARCHIVE_TEXT.format(name=path),
                )

            name: str = str(path.relative_to(root))
            open_by_name[name] = partial(archive.open, info)

        return ExtensionPackage(open_by_name=open_by_name, key=key)

    def read_folder(self, folder: Path) -> ExtensionPackage:
        """
        Read a folder with a manifest.json.
        """
        if not folder.is_dir():
            raise ExtensionFormatError(f'There is no folder {folder}.')

        if not (folder / MANIFEST_FILE).is_file():
            raise ExtensionFormatError(NO_MANIFEST_TEXT)

        root: Path = folder.resolve()
        path_by_name: dict[str, Path] = {}
        for path in root.rglob('*'):
            relative_path: Path = path.relative_to(root)
            is_left_out: bool = not LEFT_OUT_FILE_NAMES.isdisjoint(
                relative_path.parts,
            )
            if is_left_out or not path.is_file():
                continue

            if not path.resolve().is_relative_to(root):
                raise ExtensionFormatError(
                    f'A file of the folder is a link out of it: {relative_path}.',
                )

            path_by_name[relative_path.as_posix()] = path
        self._check_size([
            path.stat().st_size
            for path in path_by_name.values()
        ])

        return ExtensionPackage({
            name: partial(path.open, 'rb')
            for name, path in path_by_name.items()
        })

    def read(self, source: str | Path) -> ExtensionPackage:
        """
        Read a .zip, a .crx or a folder by its path.
        """
        path: Path = Path(source).expanduser()
        if not path.is_file():
            return self.read_folder(path)

        self._check_size([path.stat().st_size])

        return self.read_archive(path.read_bytes())
