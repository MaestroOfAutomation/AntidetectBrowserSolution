import asyncio
import hashlib
import json
import lzma
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import aiohttp

from antidetect.constants import (
    ABS_APP_BINARY,
    ABS_APP_DIR,
    ABS_ARCHIVE_SUFFIX,
    ABS_BINARY_BY_PLATFORM,
    ABS_DOWNLOADS_DIR,
    ABS_FRAMEWORK_PATH,
    ABS_INSTALL_PATH,
    ABS_PARTIAL_PREFIX,
    ABS_RELEASES_URL,
    ABS_TAG_PREFIX,
    ABS_TARGET_BY_SYSTEM,
    CHROME_FRAMEWORK_PATH,
    GITHUB_API_HEADERS,
    MODEL_LIBRARY_FILE,
    PACKAGE_NAME,
    WIDEVINE_DIR,
)
from antidetect.structures import AbsBuild, AbsProgress, AbsRelease, GoogleParts


class AbsInstallError(Exception):
    """
    Download or install of abs that failed.
    """


class AbsInstallation:
    """
    Builds of abs in the abs folder of the app and their releases on GitHub.
    """

    def __init__(self):
        self.path: Path = ABS_INSTALL_PATH
        self.progress: AbsProgress = AbsProgress()
        self.timeout_s: float = 10.0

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
    def _determine_machine() -> str:
        """
        Return the processor of this computer: 'arm64' on Apple silicon, also for Python on Rosetta.
        """
        machine: str = platform.machine()
        if sys.platform != 'darwin' or machine == 'arm64':
            return machine

        # Python built for Intel reports x86_64 on Apple silicon, where sysctl answers '1'.
        completed: subprocess.CompletedProcess = subprocess.run(
            ['sysctl', '-n', 'hw.optional.arm64'],
            capture_output=True,
            text=True,
            check=False,
        )

        return 'arm64' if completed.stdout.strip() == '1' else machine

    def determine_target(self) -> str | None:
        """
        Return the platform of abs archives for this computer, None when abs has no build for it.
        """
        return ABS_TARGET_BY_SYSTEM.get((sys.platform, self._determine_machine()))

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
            raise AbsInstallError('abs has no build for this computer yet')

        suffix: str = f'-{target}{ABS_ARCHIVE_SUFFIX}'
        name: str = archive_path.name
        version: str = name.removeprefix(ABS_TAG_PREFIX).removesuffix(suffix)
        if not name.startswith(ABS_TAG_PREFIX) or not name.endswith(suffix):
            raise AbsInstallError(f'{name} is not abs-<version>{suffix}')

        if not self.parse_version(version):
            raise AbsInstallError(f'{name} has no version of abs in its name')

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
                aiohttp.ClientSession(timeout=timeout, headers=GITHUB_API_HEADERS) as session,
                session.get(ABS_RELEASES_URL) as response,
            ):
                response.raise_for_status()
                raw_releases: list[dict] = await response.json()

        except (aiohttp.ClientError, TimeoutError) as error:
            raise AbsInstallError(f'GitHub did not answer: {error}') from error

        return self._determine_latest_release(raw_releases=raw_releases, target=target)

    async def _fetch_archive(self, release: AbsRelease, part_path: Path) -> str:
        """
        Download the archive of a release into a file and return its SHA-256.
        """
        digest = hashlib.sha256()
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=30.0,
            sock_read=60.0,
        )
        # GitHub refuses requests without a User-Agent.
        headers: dict[str, str] = {'User-Agent': PACKAGE_NAME}
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout, headers=headers) as session,
                session.get(release.asset_url) as response,
            ):
                response.raise_for_status()
                with part_path.open('wb') as part_file:
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        part_file.write(chunk)
                        digest.update(chunk)
                        self.progress.done_bytes += len(chunk)

        except (aiohttp.ClientError, TimeoutError) as error:
            raise AbsInstallError(
                f'The download of {release.asset_name} failed: {error}',
            ) from error

        return digest.hexdigest()

    async def download(self, release: AbsRelease) -> Path:
        """
        Download the archive of a release into the downloads folder and check its SHA-256.
        """
        downloads_path: Path = self.path / ABS_DOWNLOADS_DIR
        downloads_path.mkdir(parents=True, exist_ok=True)
        archive_path: Path = downloads_path / release.asset_name
        part_path: Path = downloads_path / f'{release.asset_name}.part'
        self._start_stage(stage='Downloading', total_bytes=release.size_bytes)
        sha256: str = await self._fetch_archive(release=release, part_path=part_path)
        if release.sha256 and sha256 != release.sha256:
            part_path.unlink()
            raise AbsInstallError(f'{release.asset_name} came damaged: its SHA-256 differs')

        part_path.replace(archive_path)

        return archive_path

    @staticmethod
    def _determine_libraries_path(app_path: Path) -> Path:
        """
        Return the Libraries folder of the current version of the abs framework.
        """
        framework_path: Path = app_path / ABS_FRAMEWORK_PATH
        version: str = (framework_path / 'Versions/Current').readlink().name

        return framework_path / 'Versions' / version / 'Libraries'

    def determine_google_parts(self, app_path: Path) -> GoogleParts:
        """
        Return which parts of Google Chrome an abs.app has.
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
                raise AbsInstallError(f'codesign failed on abs: {completed.stderr.strip()}')

    def add_google_parts(self, app_path: Path, chrome_path: str) -> GoogleParts:
        """
        Copy Widevine and the on-device model library of Google Chrome into abs.app and sign it.
        """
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
                f'{archive_path.name} is not an archive of abs: {error}',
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

    def remove_old_builds(self, version: str):
        """
        Delete the builds except a version and the newest of the others, which may still run.
        """
        other_builds: list[AbsBuild] = [
            build
            for build in self.find_builds()
            if build.version != version
        ]
        for build in other_builds[1:]:
            shutil.rmtree(build.path)

    def install_archive(
        self,
        archive_path: Path,
        version: str,
        chrome_path: str | None,
    ) -> AbsBuild:
        """
        Unpack an archive of abs into the folder of its version and add the parts of Google Chrome.
        """
        if not ABS_BINARY_BY_PLATFORM.get(sys.platform):
            raise AbsInstallError('abs has no build for this computer yet')

        partial_path: Path = self.path / f'{ABS_PARTIAL_PREFIX}{version}'
        build_path: Path = self.path / version
        shutil.rmtree(partial_path, ignore_errors=True)
        partial_path.mkdir(parents=True)
        try:
            self._start_stage(stage='Unpacking')
            self._extract(archive_path=archive_path, partial_path=partial_path)
            content_path: Path = self._find_content(partial_path)
            if sys.platform == 'darwin' and chrome_path:
                self._start_stage(stage='Adding Widevine from Google Chrome')
                self.add_google_parts(app_path=content_path / ABS_APP_DIR, chrome_path=chrome_path)
            shutil.rmtree(build_path, ignore_errors=True)
            content_path.rename(build_path)

        finally:
            shutil.rmtree(partial_path, ignore_errors=True)
            self._start_stage(stage='')

        self.remove_old_builds(version)

        return AbsBuild(
            version=version,
            path=build_path,
            binary_path=build_path / ABS_BINARY_BY_PLATFORM[sys.platform],
        )

    async def install_release(self, release: AbsRelease, chrome_path: str | None) -> AbsBuild:
        """
        Download a release, unpack it and delete the downloaded archive.
        """
        archive_path: Path | None = None
        try:
            archive_path = await self.download(release)

            return await asyncio.to_thread(
                self.install_archive,
                archive_path=archive_path,
                version=release.version,
                chrome_path=chrome_path,
            )

        finally:
            self._start_stage(stage='')
            if archive_path:
                archive_path.unlink(missing_ok=True)
