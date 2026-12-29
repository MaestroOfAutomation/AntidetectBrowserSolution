import asyncio
import os
import sys
from time import monotonic

import aiohttp

from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    ABS_ARCHIVE_BY_TARGET,
    ABS_ARCHIVE_SUFFIX,
    ABS_DOWNLOADS_ENV,
    ABS_DOWNLOADS_URL,
    ABS_FOLDER_HINT,
    ABS_NO_BUILD_HINT,
    ABS_OFFLINE_HINT,
    ABS_SUMS_FILE,
    ABS_TAG_PREFIX,
    ABS_VERSION,
    APP_CONTROL_WARNING,
    PACKAGE_NAME,
)
from antidetect.structures import (
    AbsArchive,
    AbsBuild,
    AbsProgress,
    AbsRelease,
    Settings,
)


class AbsFetcher:
    """
    Build of abs that a script asks for, downloaded once for the whole computer.
    """

    def __init__(self, settings: Settings, version: str | None = None):
        self.version: str = version or ABS_VERSION
        self.installation: AbsInstallation = AbsInstallation(
            own_path=settings.abs_path,
        )
        self.chrome_path: str | None = ChromeSetup(settings).find_chrome_path()
        base_url: str = os.environ.get(ABS_DOWNLOADS_ENV) or ABS_DOWNLOADS_URL
        self.folder_url: str = f'{base_url.rstrip("/")}/{ABS_TAG_PREFIX}{self.version}'
        self.timeout_s: float = 30.0
        self.progress_interval_s: float = 0.5
        self.progress_step: int = 25

    @staticmethod
    def _write(text: str):
        """
        Write to stderr, a program without a console on Windows has none.
        """
        if sys.stderr:
            sys.stderr.write(text)
            sys.stderr.flush()

    def _describe_progress(self, is_live: bool) -> str:
        """
        Describe the running stage: 'ABS 159.0.8154.113-6: Downloading 45 of 116 MB'.
        """
        progress: AbsProgress = self.installation.progress
        if not progress.stage:
            return ''

        line: str = f'ABS {self.version}: {progress.stage}'
        if not progress.total_bytes:
            return line

        total_mb: int = round(progress.total_bytes / 1_000_000)
        if is_live:
            return f'{line} {progress.done_bytes // 1_000_000} of {total_mb} MB'

        percent: int = progress.done_bytes * 100 // progress.total_bytes
        step: int = percent // self.progress_step * self.progress_step

        return f'{line} {total_mb} MB, {step}%'

    async def _progress_worker(self):
        """
        Show the stages of a download, in one line of a terminal or as some lines of a log.
        """
        is_live: bool = bool(sys.stderr) and sys.stderr.isatty()
        written: str = ''
        try:
            while True:
                line: str = self._describe_progress(is_live)
                if line and line != written:
                    # '\033[K' deletes the rest of the longer line before.
                    self._write(f'\r{line}\033[K' if is_live else f'{line}\n')
                    written = line
                await asyncio.sleep(self.progress_interval_s)

        finally:
            if is_live and written:
                self._write('\n')

    @staticmethod
    def _parse_sums(text: str) -> dict[str, str]:
        """
        Parse '4d5c72…  abs-159.0.8154.113-6-macos-arm64.tar.xz' lines into sums by name.
        """
        sum_by_name: dict[str, str] = {}
        for line in text.splitlines():
            sha256, _, name = line.partition('  ')
            sum_by_name[name] = sha256

        return sum_by_name

    async def _request_archive(self, asset_name: str) -> AbsArchive:
        """
        Request the SHA-256 and the size of an archive that the package does not know.
        """
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=self.timeout_s,
        )
        async with self.installation.open_session(
            url=self.folder_url,
            timeout=timeout,
            headers={'User-Agent': PACKAGE_NAME},
        ) as session:
            async with session.get(
                f'{self.folder_url}/{ABS_SUMS_FILE}',
            ) as response:
                if response.status == 404:
                    raise AbsInstallError(
                        f'There is no ABS {self.version} at {self.folder_url}',
                    )

                response.raise_for_status()
                sum_by_name: dict[str, str] = self._parse_sums(
                    await response.text(),
                )

            if asset_name not in sum_by_name:
                raise AbsInstallError(f'ABS {self.version} has no {asset_name}')

            async with session.head(
                f'{self.folder_url}/{asset_name}',
                allow_redirects=True,
            ) as response:
                response.raise_for_status()

                return AbsArchive(
                    size_bytes=response.content_length or 0,
                    sha256=sum_by_name[asset_name],
                )

    async def _find_release(self) -> AbsRelease:
        """
        Return what to download for this computer, without the API of GitHub and its limit.
        """
        target: str | None = self.installation.determine_target()
        if not target:
            raise AbsInstallError(ABS_NO_BUILD_HINT)

        if not self.folder_url.startswith(('https://', 'http://')):
            raise AbsInstallError(
                f'{ABS_DOWNLOADS_ENV} has to start with https://: {self.folder_url}',
            )

        asset_name: str = (
            f'{ABS_TAG_PREFIX}{self.version}-{target}{ABS_ARCHIVE_SUFFIX}'
        )
        archive: AbsArchive = ABS_ARCHIVE_BY_TARGET[target]
        if self.version != ABS_VERSION:
            try:
                archive = await self._request_archive(asset_name)

            except (aiohttp.ClientError, TimeoutError) as error:
                raise AbsInstallError(
                    self.installation.describe_failure(error),
                ) from error

        return AbsRelease(
            version=self.version,
            asset_name=asset_name,
            asset_url=f'{self.folder_url}/{asset_name}',
            size_bytes=archive.size_bytes,
            sha256=archive.sha256,
            page_url=self.folder_url,
        )

    async def _download(self) -> AbsBuild:
        """
        Download the build and explain a failure with the next step.
        """
        try:
            return await self.installation.get_release(
                release=await self._find_release(),
                chrome_path=self.chrome_path,
            )

        except AbsInstallError as error:
            if isinstance(error.__cause__, (aiohttp.ClientError, TimeoutError)):
                raise AbsInstallError(f'{error}. {ABS_OFFLINE_HINT}') from error

            raise

        except OSError as error:
            raise AbsInstallError(
                ABS_FOLDER_HINT.format(
                    path=self.installation.path,
                    error=error.strerror or error,
                ),
            ) from error

    async def get_build(self) -> AbsBuild:
        """
        Return the build from this computer or download it and show the progress.
        """
        build: AbsBuild | None = self.installation.find_build(self.version)
        if build:
            return build

        started_at: float = monotonic()
        progress_task: asyncio.Task[None] = asyncio.create_task(
            self._progress_worker(),
        )
        try:
            build = await self._download()

        finally:
            progress_task.cancel()
            await asyncio.wait({progress_task})
        passed_s: float = monotonic() - started_at
        self._write(f'ABS {self.version} is ready in {passed_s:.0f} s: {build.path}\n')
        if self.installation.is_app_control_on():
            self._write(f'{APP_CONTROL_WARNING}\n')

        return build
