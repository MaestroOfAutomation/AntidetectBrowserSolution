import asyncio
import hashlib
import json
import lzma
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Coroutine, Iterator
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from typing import BinaryIO
from urllib.parse import SplitResult, urlsplit
from urllib.request import getproxies, proxy_bypass

import aiohttp
from aiohttp_socks import ProxyConnector
from loguru import logger

from antidetect.constants import (
    ABS_APP_BINARY,
    ABS_APP_DIR,
    ABS_ARCHIVE_SUFFIX,
    ABS_BINARY_BY_PLATFORM,
    ABS_DOWNLOADS_DIR,
    ABS_DOWNLOADS_ENV,
    ABS_FRAMEWORK_PATH,
    ABS_HOME_ENV,
    ABS_INSTALL_PATH,
    ABS_LOCK_FILE,
    ABS_PARTIAL_PREFIX,
    ABS_RELEASES_URL,
    ABS_TAG_PREFIX,
    ABS_TARGET_BY_SYSTEM,
    APP_CONTROL_KEY,
    APP_CONTROL_VALUE,
    CHROME_FRAMEWORK_PATH,
    GITHUB_API_HEADERS,
    MODEL_LIBRARY_FILE,
    PACKAGE_NAME,
    SANDBOX_SIDS,
    WIDEVINE_DIR,
    WINDOWS_11_BUILD,
)
from antidetect.structures import AbsBuild, AbsProgress, AbsRelease, GoogleParts

if os.name == 'nt':
    import msvcrt
    import winreg
else:
    import fcntl


class AbsInstallError(Exception):
    """
    Download or install of abs that failed.
    """


class AbsFolderBusyError(AbsInstallError):
    """
    Folder of the builds that another program installs into now.
    """


class AbsInstallation:
    """
    Builds of abs in the abs folder of the app and their releases on GitHub.
    """

    def __init__(self, own_path: str | None = None):
        env_path: str | None = os.environ.get(ABS_HOME_ENV)
        self.path: Path = ABS_INSTALL_PATH
        if env_path:
            self.path = Path(env_path).expanduser()
        self.own_path: Path | None = None
        if own_path:
            self.own_path = Path(own_path).expanduser()
        self.progress: AbsProgress = AbsProgress()
        self.timeout_s: float = 10.0
        self.retry_pauses_s: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)
        self.busy_interval_s: float = 1.0

    @staticmethod
    def parse_version(version: str) -> tuple[int, ...] | None:
        """
        Parse '158.0.8127.108-2' -> (158, 0, 8127, 108, 2), None when it is not a version of abs.
        """
        chromium_version, _, build_number = version.partition('-')
        parts: list[str] = chromium_version.split('.')
        numbers: list[str] = [*parts, build_number or '0']
        if len(parts) != 4 or not all(number.isdigit() for number in numbers):
            return None

        return tuple(int(number) for number in numbers)

    @staticmethod
    def determine_machine() -> str:
        """
        Return the processor of this computer: 'arm64' on Apple silicon, also for Python on Rosetta.
        """
        machine: str = platform.machine()
        if sys.platform != 'darwin' or machine == 'arm64':
            return machine

        # Python built for Intel reports x86_64 on Apple silicon, where sysctl answers '1'.
        completed: subprocess.CompletedProcess = subprocess.run(
            ['/usr/sbin/sysctl', '-n', 'hw.optional.arm64'],
            capture_output=True,
            text=True,
            check=False,
        )

        return 'arm64' if completed.stdout.strip() == '1' else machine

    def determine_target(self) -> str | None:
        """
        Return the platform of abs archives for this computer, None when abs has no build for it.
        """
        if sys.platform == 'win32' and sys.getwindowsversion().build < WINDOWS_11_BUILD:
            return None

        return ABS_TARGET_BY_SYSTEM.get(
            (sys.platform, self.determine_machine()),
        )

    @staticmethod
    def find_app_control_state() -> int | None:
        """
        Find the state of Smart App Control, 1 when it blocks programs without a signature.
        """
        if os.name != 'nt':
            return None

        # 'VerifiedAndReputablePolicyState' is 0 for off, 1 for on, 2 for a trial without blocks:
        # https://learn.microsoft.com/windows/apps/develop/smart-app-control/test-your-app-with-smart-app-control
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                APP_CONTROL_KEY,
            ) as policy_key:
                return winreg.QueryValueEx(policy_key, APP_CONTROL_VALUE)[0]

        except OSError:
            # A Windows without Smart App Control has no 'VerifiedAndReputablePolicyState'.
            return None

    def is_app_control_on(self) -> bool:
        """
        Check if Windows can refuse to start abs, which has no signature.
        """
        return self.find_app_control_state() == 1

    @staticmethod
    def find_binary(path: Path) -> Path | None:
        """
        Return the abs binary of a path: the binary itself, abs.app or a folder with abs.app.
        """
        if path.is_file():
            return path

        binary: str | None = ABS_BINARY_BY_PLATFORM.get(sys.platform)
        if not binary:
            return None

        candidates: list[Path] = [path / binary]
        if sys.platform == 'darwin':
            candidates.append(path / ABS_APP_BINARY)
        for candidate in candidates:
            if candidate.is_file():
                return candidate

        return None

    @staticmethod
    def determine_app_path(build_path: Path) -> Path:
        """
        Return the abs.app of a build on macOS, the folder of its program on Windows and Linux.
        """
        return build_path / ABS_APP_DIR if sys.platform == 'darwin' else build_path

    def find_builds(self) -> list[AbsBuild]:
        """
        Return the unpacked builds, the newest first.
        """
        binary: str | None = ABS_BINARY_BY_PLATFORM.get(sys.platform)
        if not binary or not self.path.is_dir():
            return []

        builds: list[AbsBuild] = [
            AbsBuild(version=child.name, path=child, binary_path=child / binary)
            for child in self.path.iterdir()
            if self.parse_version(child.name) and (child / binary).is_file()
        ]

        return sorted(builds, key=lambda build: self.parse_version(build.version), reverse=True)

    def find_newest_build(self) -> AbsBuild | None:
        """
        Return the newest unpacked build, None before the first download.
        """
        builds: list[AbsBuild] = self.find_builds()

        return builds[0] if builds else None

    def _is_own(self, build: AbsBuild) -> bool:
        """
        Check if the settings name a build as the ABS to use.
        """
        return bool(self.own_path) and self.own_path.is_relative_to(build.path)

    def find_build(self, version: str) -> AbsBuild | None:
        """
        Return the unpacked build of a version.
        """
        return next(
            (build for build in self.find_builds() if build.version == version),
            None,
        )

    def find_own_build(self) -> AbsBuild | None:
        """
        Return the unpacked build that the path in the settings names.
        """
        return next(filter(self._is_own, self.find_builds()), None)

    def is_newer(self, release: AbsRelease) -> bool:
        """
        Check if a release is newer than the newest unpacked build or there is no build yet.
        """
        build: AbsBuild | None = self.find_newest_build()
        if not build:
            return True

        return self.parse_version(release.version) > self.parse_version(build.version)

    def determine_archive_version(self, archive_path: Path) -> str:
        """
        Return the version in the name of an archive: abs-158.0.8127.108-macos-arm64.tar.xz ->
        158.0.8127.108.
        """
        target: str | None = self.determine_target()
        if not target:
            raise AbsInstallError('ABS has no build for this computer yet')

        suffix: str = f'-{target}{ABS_ARCHIVE_SUFFIX}'
        name: str = archive_path.name
        version: str = name.removeprefix(ABS_TAG_PREFIX).removesuffix(suffix)
        if not name.startswith(ABS_TAG_PREFIX) or not name.endswith(suffix):
            raise AbsInstallError(f'{name} is not abs-<version>{suffix}')

        if not self.parse_version(version):
            raise AbsInstallError(f'{name} has no version of ABS in its name')

        return version

    def _start_stage(self, stage: str, total_bytes: int = 0):
        """
        Show a new stage of the running download or install.
        """
        self.progress.stage = stage
        self.progress.done_bytes = 0
        self.progress.total_bytes = total_bytes

    def _parse_release(self, raw_release: dict, target: str) -> AbsRelease | None:
        """
        Parse a GitHub release into its abs archive for a platform, None when it is not one.
        """
        tag: str = raw_release['tag_name']
        version: str = tag.removeprefix(ABS_TAG_PREFIX)
        if raw_release['draft'] or raw_release['prerelease']:
            return None

        if not tag.startswith(ABS_TAG_PREFIX) or not self.parse_version(version):
            return None

        suffix: str = f'-{target}{ABS_ARCHIVE_SUFFIX}'
        for asset in raw_release['assets']:
            if not asset['name'].endswith(suffix):
                continue

            # GitHub gives 'sha256:<hex>' for assets uploaded since June 2025, null before.
            digest: str | None = asset.get('digest')

            return AbsRelease(
                version=version,
                asset_name=asset['name'],
                asset_url=asset['browser_download_url'],
                size_bytes=asset['size'],
                sha256=digest.removeprefix('sha256:') if digest else None,
                page_url=raw_release['html_url'],
            )

        return None

    def _determine_latest_release(
        self,
        raw_releases: list[dict],
        target: str,
    ) -> AbsRelease | None:
        """
        Return the newest abs archive for a platform among GitHub releases.
        """
        releases: list[AbsRelease] = []
        for raw_release in raw_releases:
            release: AbsRelease | None = self._parse_release(
                raw_release=raw_release,
                target=target,
            )
            if release:
                releases.append(release)
        if not releases:
            return None

        return max(releases, key=lambda release: self.parse_version(release.version))

    @staticmethod
    def describe_failure(error: aiohttp.ClientError | TimeoutError) -> str:
        """
        Describe a failed request: 'GitHub is not reachable, check the internet'.
        """
        logger.warning('Request to GitHub failed', error=str(error))
        mirror_url: str | None = os.environ.get(ABS_DOWNLOADS_ENV)
        if mirror_url:
            return f'{urlsplit(mirror_url).hostname} did not give ABS: {error}'

        if not isinstance(error, aiohttp.ClientResponseError):
            return 'GitHub is not reachable, check the internet'

        # GitHub answers 60 questions an hour from one IP, then 403 'rate limit exceeded'.
        is_limited: bool = error.status in (403, 429)
        if is_limited:
            return 'GitHub takes no more questions from this IP now, wait an hour'

        return f'GitHub answered {error.status}'

    @staticmethod
    def find_system_proxy(url: str) -> str | None:
        """
        Return the proxy of this computer for an address, $HTTPS_PROXY or the one of the system.
        """
        address: SplitResult = urlsplit(url)
        if proxy_bypass(address.hostname):
            return None

        proxies: dict[str, str] = getproxies()

        return proxies.get(address.scheme) or proxies.get('all')

    def open_session(
        self,
        url: str,
        timeout: aiohttp.ClientTimeout,
        headers: dict[str, str],
    ) -> aiohttp.ClientSession:
        """
        Open an HTTP session that goes to an address as other programs of this computer do.
        """
        # Trap: 'trust_env=True' of aiohttp also sends the login for github.com from ~/.netrc.
        proxy: str | None = self.find_system_proxy(url)
        if not proxy or not proxy.startswith('socks'):
            return aiohttp.ClientSession(
                timeout=timeout,
                headers=headers,
                proxy=proxy,
            )

        connector: ProxyConnector = ProxyConnector.from_url(
            proxy.replace('socks5h://', 'socks5://'),
        )

        return aiohttp.ClientSession(
            timeout=timeout,
            headers=headers,
            connector=connector,
        )

    async def fetch_latest_release(self) -> AbsRelease | None:
        """
        Fetch the newest release of abs for this computer, None when GitHub has none for it.
        """
        target: str | None = self.determine_target()
        if not target:
            return None

        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(total=self.timeout_s)
        try:
            async with (
                self.open_session(
                    url=ABS_RELEASES_URL,
                    timeout=timeout,
                    headers=GITHUB_API_HEADERS,
                ) as session,
                session.get(ABS_RELEASES_URL) as response,
            ):
                response.raise_for_status()
                raw_releases: list[dict] = await response.json()

        except (aiohttp.ClientError, TimeoutError) as error:
            raise AbsInstallError(self.describe_failure(error)) from error

        return self._determine_latest_release(raw_releases=raw_releases, target=target)

    @staticmethod
    def _lock(lock_file: BinaryIO):
        """
        Lock a file until it is closed, raise when another program holds it.
        """
        if os.name == 'nt':
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @contextmanager
    def _hold_folder(self) -> Iterator[None]:
        """
        Keep the folder of the builds for one install at a time.
        """
        self.path.mkdir(parents=True, exist_ok=True)
        with open(self.path / ABS_LOCK_FILE, 'a+b') as lock_file:
            try:
                self._lock(lock_file)

            except (BlockingIOError, PermissionError) as error:
                raise AbsFolderBusyError(
                    'Another program installs ABS now: wait until it is ready',
                ) from error

            except OSError as error:
                # A network folder can have no locks: `flock()` fails with ENOTSUP there.
                logger.debug('No file locks in the folder of ABS', error=str(error))

            yield

    async def _fetch_rest(self, release: AbsRelease, part_path: Path):
        """
        Download the bytes of an archive that its part on the disk does not have yet.
        """
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=30.0,
            sock_read=60.0,
        )
        # GitHub refuses requests without a User-Agent.
        headers: dict[str, str] = {'User-Agent': PACKAGE_NAME}
        if self.progress.done_bytes:
            headers['Range'] = f'bytes={self.progress.done_bytes}-'
        async with (
            self.open_session(
                url=release.asset_url,
                timeout=timeout,
                headers=headers,
            ) as session,
            session.get(release.asset_url) as response,
        ):
            response.raise_for_status()
            is_rest: bool = response.status == HTTPStatus.PARTIAL_CONTENT
            if not is_rest:
                self.progress.done_bytes = 0
            with part_path.open('ab' if is_rest else 'wb') as part_file:
                async for chunk in response.content.iter_chunked(1024 * 1024):
                    part_file.write(chunk)
                    self.progress.done_bytes += len(chunk)

    @staticmethod
    def _calculate_sha256(path: Path) -> str:
        """
        Return the SHA-256 of a file.
        """
        with path.open('rb') as archive_file:
            return hashlib.file_digest(archive_file, 'sha256').hexdigest()

    async def _fetch_archive(self, release: AbsRelease, part_path: Path) -> str:
        """
        Download the archive of a release into a file, going on after a cut, and return its SHA-256.
        """
        for pause_s in (*self.retry_pauses_s, None):
            try:
                await self._fetch_rest(release=release, part_path=part_path)
                break

            except (aiohttp.ClientError, TimeoutError) as error:
                if pause_s is None or not self.progress.done_bytes:
                    raise AbsInstallError(
                        self.describe_failure(error),
                    ) from error

                logger.info(
                    'Download of ABS was cut, it goes on',
                    done_bytes=self.progress.done_bytes,
                    error=str(error),
                )
                await asyncio.sleep(pause_s)

        return await asyncio.to_thread(self._calculate_sha256, part_path)

    def _check_free_space(self, release: AbsRelease):
        """
        Raise when the disk has no room for the archive of a release and the unpacked abs.
        """
        # 'abs-159.0.8154.113-1-macos-arm64.tar.xz': 113 MB, unpacked 355 MB.
        needed_bytes: int = release.size_bytes * 5
        free_bytes: int = shutil.disk_usage(self.path).free
        if free_bytes < needed_bytes:
            raise AbsInstallError(
                f'ABS needs {needed_bytes / 1_000_000:.0f} MB of free disk space, '
                f'the disk has {free_bytes / 1_000_000:.0f} MB',
            )

    async def download(self, release: AbsRelease) -> Path:
        """
        Download the archive of a release into the downloads folder and check its SHA-256.
        """
        downloads_path: Path = self.path / ABS_DOWNLOADS_DIR
        shutil.rmtree(downloads_path, ignore_errors=True)
        downloads_path.mkdir(parents=True, exist_ok=True)
        self._check_free_space(release)
        archive_path: Path = downloads_path / release.asset_name
        part_path: Path = downloads_path / f'{release.asset_name}.part'
        self._start_stage(stage='Downloading', total_bytes=release.size_bytes)
        try:
            sha256: str = await self._fetch_archive(
                release=release,
                part_path=part_path,
            )
            if release.sha256 and sha256 != release.sha256:
                raise AbsInstallError(f'{release.asset_name} came damaged: its SHA-256 differs')

            part_path.replace(archive_path)

        finally:
            part_path.unlink(missing_ok=True)

        return archive_path

    @staticmethod
    def _determine_libraries_path(app_path: Path) -> Path:
        """
        Return the folder with the parts of Google Chrome, 'Libraries' of the abs framework on macOS
        and the app itself elsewhere.
        """
        if sys.platform != 'darwin':
            return app_path

        framework_path: Path = app_path / ABS_FRAMEWORK_PATH
        version: str = (framework_path / 'Versions/Current').readlink().name

        return framework_path / 'Versions' / version / 'Libraries'

    def determine_google_parts(self, app_path: Path) -> GoogleParts:
        """
        Return which parts of Google Chrome an app of abs has.
        """
        libraries_path: Path = self._determine_libraries_path(app_path)
        manifest_path: Path = libraries_path / WIDEVINE_DIR / 'manifest.json'
        widevine_version: str | None = None
        if manifest_path.is_file():
            widevine_version = json.loads(manifest_path.read_text(encoding='utf-8'))['version']

        return GoogleParts(
            widevine_version=widevine_version,
            has_model_library=(libraries_path / MODEL_LIBRARY_FILE).is_file(),
        )

    @staticmethod
    def _sign(app_path: Path):
        """
        Sign abs.app again after new files, its framework first, and check the signature.
        """
        commands: list[list[str]] = [
            ['codesign', '--force', '--sign', '-', str(app_path / ABS_FRAMEWORK_PATH)],
            ['codesign', '--force', '--sign', '-', str(app_path)],
            ['codesign', '--verify', '--deep', '--strict', str(app_path)],
        ]
        for command in commands:
            completed: subprocess.CompletedProcess = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode:
                raise AbsInstallError(f'codesign failed on ABS: {completed.stderr.strip()}')

    @staticmethod
    def _find_windows_widevine(chrome_path: str) -> Path | None:
        """
        Return the Widevine folder of the newest Google Chrome beside its chrome.exe on Windows.
        """
        # An update of Chrome adds a second folder: 'Application/159.0.8154.110/WidevineCdm'.
        paths: list[Path] = [
            path
            for path in Path(chrome_path).parent.iterdir()
            if re.fullmatch(r'\d+(\.\d+){3}', path.name)
            and (path / WIDEVINE_DIR / 'manifest.json').is_file()
        ]
        if not paths:
            return None

        newest_path: Path = max(
            paths,
            key=lambda path: tuple(int(number) for number in path.name.split('.')),
        )

        return newest_path / WIDEVINE_DIR

    @staticmethod
    def _find_linux_widevine(chrome_path: str) -> Path | None:
        """
        Return the Widevine folder of Google Chrome on Linux: '/usr/bin/google-chrome' ->
        '/opt/google/chrome/WidevineCdm'.
        """
        widevine_path: Path = Path(chrome_path).resolve().parent / WIDEVINE_DIR
        if not (widevine_path / 'manifest.json').is_file():
            return None

        return widevine_path

    def _add_widevine(
        self,
        app_path: Path,
        chrome_path: str,
    ) -> GoogleParts:
        """
        Copy Widevine of Google Chrome beside the program of abs on Windows and Linux.
        """
        widevine_path: Path | None = (
            self._find_windows_widevine(chrome_path)
            if sys.platform == 'win32'
            else self._find_linux_widevine(chrome_path)
        )
        if widevine_path:
            shutil.copytree(
                widevine_path,
                app_path / WIDEVINE_DIR,
                dirs_exist_ok=True,
            )

        return self.determine_google_parts(app_path)

    @staticmethod
    def _open_to_sandbox(app_path: Path):
        """
        Let the sandboxes of Chrome on Windows read the folder of abs, as its installer does.
        """
        rights: list[str] = [f'*{sid}:(OI)(CI)(RX)' for sid in SANDBOX_SIDS]
        completed: subprocess.CompletedProcess = subprocess.run(
            ['icacls', str(app_path), '/grant', *rights],
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        if completed.returncode:
            # A disk with FAT has no rights to give: abs runs from it, a site finds no PlayReady.
            logger.warning(
                'The sandbox got no rights on the folder of ABS',
                path=str(app_path),
                code=completed.returncode,
            )

    def add_google_parts(self, app_path: Path, chrome_path: str) -> GoogleParts:
        """
        Copy Widevine of Google Chrome into abs, on macOS also copy the on-device model library and
        sign abs.app.
        """
        if sys.platform != 'darwin':
            return self._add_widevine(
                app_path=app_path,
                chrome_path=chrome_path,
            )

        libraries_path: Path = self._determine_libraries_path(app_path)
        chrome_framework_path: Path = Path(chrome_path).parents[2] / CHROME_FRAMEWORK_PATH
        if not chrome_framework_path.is_dir():
            return self.determine_google_parts(app_path)

        chrome_libraries_path: Path = chrome_framework_path / 'Versions/Current/Libraries'
        chrome_version: str = (chrome_framework_path / 'Versions/Current').readlink().name
        widevine_path: Path = chrome_libraries_path / WIDEVINE_DIR
        model_path: Path = chrome_libraries_path / MODEL_LIBRARY_FILE
        abs_major: str = libraries_path.parent.name.split('.', maxsplit=1)[0]
        chrome_major: str = chrome_version.split('.', maxsplit=1)[0]
        is_added: bool = False
        if (widevine_path / 'manifest.json').is_file():
            shutil.copytree(
                widevine_path,
                libraries_path / WIDEVINE_DIR,
                symlinks=True,
                dirs_exist_ok=True,
            )
            is_added = True
        # The model library talks to the browser through an API of its own Chrome major.
        if chrome_major == abs_major and model_path.is_file():
            shutil.copy2(model_path, libraries_path / MODEL_LIBRARY_FILE)
            is_added = True
        if is_added:
            self._sign(app_path)

        return self.determine_google_parts(app_path)

    @staticmethod
    def _extract(archive_path: Path, partial_path: Path):
        """
        Unpack an archive into a folder.
        """
        try:
            with tarfile.open(archive_path, mode='r:xz') as archive:
                # Workaround: the data filter keeps relative symlinks, and abs.app is made of them.
                archive.extractall(partial_path, filter='data')

        except (tarfile.TarError, lzma.LZMAError, EOFError) as error:
            raise AbsInstallError(
                f'{archive_path.name} is not an archive of ABS: {error}',
            ) from error

    @staticmethod
    def _find_content(partial_path: Path) -> Path:
        """
        Return the folder of an unpacked archive that holds abs: its top folder or itself.
        """
        binary: str = ABS_BINARY_BY_PLATFORM[sys.platform]
        if (partial_path / binary).is_file():
            return partial_path

        for child in partial_path.iterdir():
            if (child / binary).is_file():
                return child

        raise AbsInstallError(f'The archive has no {binary}')

    @staticmethod
    def is_in_use(folder_path: Path) -> bool:
        """
        Check if a process runs from a folder, True without ps.
        """
        if sys.platform == 'win32':
            # Windows does not open a running 'chrome.exe' for writing.
            try:
                with open(folder_path / ABS_BINARY_BY_PLATFORM['win32'], 'r+b'):
                    return False

            except FileNotFoundError:
                return False

            except OSError:
                return True

        try:
            # Trap: without '-ww' ps of Linux cuts each line at the width in COLUMNS.
            completed: subprocess.CompletedProcess = subprocess.run(
                ['ps', '-A', '-ww', '-o', 'args='],
                capture_output=True,
                encoding='utf-8',
                errors='replace',
                check=False,
            )

        except OSError as error:
            # Trap: 'python:3.13-slim' and other slim images of Linux have no ps.
            logger.info(
                'Folder kept: ps does not say what runs from it',
                path=str(folder_path),
                error=str(error),
            )
            return True

        return f'{folder_path}/' in completed.stdout

    def _delete_build(self, build_path: Path):
        """
        Delete the whole folder of a build, or leave the whole folder.
        """
        # Trap: 'shutil.rmtree()' on Windows deletes 'chrome.exe' and stops at an open
        # 'locales/ru.pak', and nothing finds the rest of the folder. Windows does not rename a
        # folder with an open file.
        left_path: Path = self.path / f'{ABS_PARTIAL_PREFIX}{build_path.name}-old'
        build_path.rename(left_path)
        shutil.rmtree(left_path, ignore_errors=True)

    def _make_room(self, build_path: Path):
        """
        Delete the build that a new one of the same version replaces.
        """
        try:
            self._delete_build(build_path)

        except OSError as error:
            raise AbsInstallError(
                f'Another program uses files of ABS {build_path.name}: close it and try again',
            ) from error

    def remove_old_builds(self, version: str):
        """
        Delete the builds that nothing uses, except a version and the newest of the others.
        """
        other_builds: list[AbsBuild] = [
            build
            for build in self.find_builds()
            if build.version != version
        ]
        for build in other_builds[1:]:
            if self._is_own(build) or self.is_in_use(build.path):
                continue

            try:
                self._delete_build(build.path)

            except OSError as error:
                logger.warning('Old build of ABS not deleted', error=str(error))
                continue

    def _unpack_build(
        self,
        archive_path: Path,
        version: str,
        chrome_path: str | None,
    ) -> AbsBuild:
        """
        Unpack an archive of abs into the folder of its version and add the parts of Google Chrome.
        """
        if not ABS_BINARY_BY_PLATFORM.get(sys.platform):
            raise AbsInstallError('ABS has no build for this computer yet')

        partial_path: Path = self.path / f'{ABS_PARTIAL_PREFIX}{version}'
        build_path: Path = self.path / version
        if build_path.exists() and self.is_in_use(build_path):
            raise AbsInstallError(f'Profiles run from ABS {version}: stop them first')

        for left_path in self.path.glob(f'{ABS_PARTIAL_PREFIX}*'):
            shutil.rmtree(left_path, ignore_errors=True)
        partial_path.mkdir(parents=True)
        try:
            self._start_stage(stage='Unpacking')
            self._extract(archive_path=archive_path, partial_path=partial_path)
            content_path: Path = self._find_content(partial_path)
            app_path: Path = self.determine_app_path(content_path)
            if chrome_path:
                self._start_stage(stage='Adding Widevine from Google Chrome')
                self.add_google_parts(
                    app_path=app_path,
                    chrome_path=chrome_path,
                )
            if sys.platform == 'win32':
                self._open_to_sandbox(app_path)
            if build_path.exists():
                self._make_room(build_path)
            content_path.rename(build_path)

        finally:
            shutil.rmtree(partial_path, ignore_errors=True)
            self._start_stage(stage='')

        # Trap: a script with 'abs_version' would delete the build that another one starts.
        if self.find_newest_build().version == version:
            self.remove_old_builds(version)

        return AbsBuild(
            version=version,
            path=build_path,
            binary_path=build_path / ABS_BINARY_BY_PLATFORM[sys.platform],
        )

    def install_archive(
        self,
        archive_path: Path,
        version: str,
        chrome_path: str | None,
    ) -> AbsBuild:
        """
        Install a build from an archive on the disk.
        """
        with self._hold_folder():
            return self._unpack_build(
                archive_path=archive_path,
                version=version,
                chrome_path=chrome_path,
            )

    @staticmethod
    async def _finish(unpacking: Coroutine[None, None, AbsBuild]) -> AbsBuild:
        """
        Wait for the end of an install, also when the task that waits for it is cancelled.
        """
        # Trap: a cancelled 'asyncio.to_thread()' leaves its thread at work, and the next install
        # would delete the folder that it unpacks into.
        task: asyncio.Task[AbsBuild] = asyncio.create_task(unpacking)
        is_cancelled: bool = False
        while not task.done():
            try:
                # Unlike 'asyncio.shield()', 'asyncio.wait()' does not raise the error of an install
                # that nobody waits for.
                await asyncio.wait({task})

            except asyncio.CancelledError:
                is_cancelled = True

        if is_cancelled:
            raise asyncio.CancelledError

        return task.result()

    async def _install_release(
        self,
        release: AbsRelease,
        chrome_path: str | None,
    ) -> AbsBuild:
        """
        Download and unpack a release while the folder is kept, delete the downloaded archive.
        """
        archive_path: Path | None = None
        try:
            archive_path = await self.download(release)

            return await self._finish(
                asyncio.to_thread(
                    self._unpack_build,
                    archive_path=archive_path,
                    version=release.version,
                    chrome_path=chrome_path,
                ),
            )

        finally:
            self._start_stage(stage='')
            if archive_path:
                archive_path.unlink(missing_ok=True)

    async def install_release(
        self,
        release: AbsRelease,
        chrome_path: str | None,
    ) -> AbsBuild:
        """
        Download a release and unpack it, also over a build of the same version.
        """
        with self._hold_folder():
            return await self._install_release(
                release=release,
                chrome_path=chrome_path,
            )

    async def get_release(
        self,
        release: AbsRelease,
        chrome_path: str | None,
    ) -> AbsBuild:
        """
        Return the build of a release, download it unless another program does that now.
        """
        while True:
            try:
                with self._hold_folder():
                    build: AbsBuild | None = self.find_build(release.version)

                    return build or await self._install_release(
                        release=release,
                        chrome_path=chrome_path,
                    )

            except AbsFolderBusyError:
                self._start_stage(stage='Waiting for another program that downloads ABS')
                await asyncio.sleep(self.busy_interval_s)
