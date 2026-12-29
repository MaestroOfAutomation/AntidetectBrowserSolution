import asyncio
import gzip
import hashlib
import os
import shutil
import sys
import zipfile
from pathlib import Path
from tempfile import mkdtemp

import aiohttp
from loguru import logger

from antidetect.abs_install import AbsInstallation
from antidetect.constants import (
    DATA_PATH_ENV,
    ENGINE_DIR,
    ENGINE_FILE_BY_SYSTEM,
    ENGINE_HOME_DIR,
    ENGINE_MISSING_TEXT,
    ENGINE_UNSUPPORTED_TEXT,
    ENGINE_URL,
    ENGINE_VERSION,
    HOME_DATA_DIR,
    PACKAGE_NAME,
)
from antidetect.structures import AbsProgress, EngineFile


class EngineInstallError(Exception):
    """
    Download of the tunnel program that failed.
    """


class TunnelEngine:
    """
    Mihomo, the separate program that carries the connections of server links, one pinned version.
    """

    def __init__(self):
        self.progress: AbsProgress = AbsProgress()

    @property
    def file(self) -> EngineFile | None:
        """
        Return the archive for this computer, None when there is no build for it.
        """
        return ENGINE_FILE_BY_SYSTEM.get(
            (sys.platform, AbsInstallation.determine_machine()),
        )

    @property
    def folder_path(self) -> Path:
        """
        Return the folder of the program, in a container '/data/tunnel' that outlives it.
        """
        home_path: Path = Path.home() / HOME_DATA_DIR
        data_path: Path = Path(os.environ.get(DATA_PATH_ENV) or home_path)

        return data_path.expanduser() / ENGINE_DIR

    @property
    def path(self) -> Path:
        """
        Return the file of the program: '~/.antidetect-browser-solution/tunnel/mihomo-1.19.36'.
        """
        suffix: str = '.exe' if sys.platform == 'win32' else ''

        return self.folder_path / f'mihomo-{ENGINE_VERSION}{suffix}'

    @property
    def is_installed(self) -> bool:
        """
        Check if the program is there.
        """
        return self.path.is_file()

    @property
    def problem(self) -> str:
        """
        Return what a person has to do before a link of a server works, empty when nothing.
        """
        if self.is_installed:
            return ''

        if not self.file:
            return ENGINE_UNSUPPORTED_TEXT

        return ENGINE_MISSING_TEXT.format(
            megabytes=round(self.file.size_bytes / 1_000_000),
        )

    def generate_command(self) -> list[str]:
        """
        Generate the command of the program that reads its settings from stdin.
        """
        home_path: Path = self.folder_path / ENGINE_HOME_DIR
        home_path.mkdir(parents=True, exist_ok=True)

        return [str(self.path), '-d', str(home_path), '-f', '-']

    async def _fetch(self, file: EngineFile, archive_path: Path):
        """
        Download the archive and check its SHA-256.
        """
        digest = hashlib.sha256()
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=30.0,
            sock_read=60.0,
        )
        url: str = ENGINE_URL.format(version=ENGINE_VERSION, name=file.name)
        try:
            async with (
                aiohttp.ClientSession(
                    timeout=timeout,
                    headers={'User-Agent': PACKAGE_NAME},
                ) as session,
                session.get(url) as response,
            ):
                response.raise_for_status()
                with archive_path.open('wb') as archive:
                    async for chunk in response.content.iter_chunked(1024 * 1024):
                        archive.write(chunk)
                        digest.update(chunk)
                        self.progress.done_bytes += len(chunk)

        except (aiohttp.ClientError, TimeoutError) as error:
            reason: str = AbsInstallation.describe_failure(error)
            raise EngineInstallError(reason) from error

        if digest.hexdigest() != file.sha256:
            raise EngineInstallError(
                f'{file.name} came damaged: its SHA-256 differs',
            )

    @staticmethod
    def _unpack(archive_path: Path, program_path: Path):
        """
        Unpack the one file of an archive and let this user run it.
        """
        with program_path.open('wb') as program:
            if archive_path.suffix == '.zip':
                with zipfile.ZipFile(archive_path) as archive:
                    with archive.open(archive.namelist()[0]) as packed:
                        shutil.copyfileobj(packed, program)
            else:
                with gzip.open(archive_path) as packed:
                    shutil.copyfileobj(packed, program)
        program_path.chmod(0o700)

    def _delete_old(self):
        """
        Delete the programs of older versions, Windows keeps one that runs.
        """
        for old_path in self.folder_path.glob('mihomo-*'):
            if old_path == self.path:
                continue

            try:
                old_path.unlink()

            except OSError as error:
                logger.debug('Old Mihomo stays', path=str(old_path), error=str(error))

    async def install(self):
        """
        Download the program from the releases of its authors, nothing when it is there already.
        """
        file: EngineFile | None = self.file
        if not file:
            raise EngineInstallError(ENGINE_UNSUPPORTED_TEXT)

        if self.is_installed:
            return

        self.progress.stage = 'Downloading'
        self.progress.done_bytes = 0
        self.progress.total_bytes = file.size_bytes
        try:
            self.folder_path.mkdir(parents=True, exist_ok=True)
            temp_path: Path = Path(mkdtemp(prefix='.partial-', dir=self.folder_path))
            try:
                archive_path: Path = temp_path / file.name
                await self._fetch(file=file, archive_path=archive_path)
                program_path: Path = temp_path / self.path.name
                await asyncio.to_thread(
                    self._unpack,
                    archive_path=archive_path,
                    program_path=program_path,
                )
                program_path.replace(self.path)

            finally:
                shutil.rmtree(temp_path, ignore_errors=True)

        except OSError as error:
            if not self.is_installed:
                raise EngineInstallError(f'Mihomo is not saved: {error}') from error

        self._delete_old()
        logger.info('Mihomo installed', version=ENGINE_VERSION, path=str(self.path))
