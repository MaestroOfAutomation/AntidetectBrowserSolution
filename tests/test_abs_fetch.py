"""Загрузка abs из кода: одна на компьютер, с проверкой суммы, продолжением после обрыва и понятными отказами."""
import asyncio
import hashlib
import re
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from antidetect import AsyncAntidetect, abs_fetch, abs_install
from antidetect.abs_fetch import AbsFetcher
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import ABS_ARCHIVE_BY_TARGET, ABS_TARGET_BY_SYSTEM, ABS_VERSION
from antidetect.device import HostDevice
from antidetect.library import IdentityArgumentError, LibraryLaunch
from antidetect.structures import AbsArchive, BrowserKind, Settings
from tests.conftest import start_server
from tests.test_abs_install import make_archive, make_build

REPO_PATH = Path(__file__).parents[1]
OLD_VERSION = '158.0.8127.108-2'


class FakeReleases:
    """
    Страница релизов: отдаёт архив, умеет обрывать ответ, забывать про Range и считает запросы.
    """

    def __init__(self, archive: bytes):
        self.archive: bytes = archive
        self.sums: str = ''
        self.cuts: int = 0
        self.has_ranges: bool = True
        self.requests: list[tuple[str, str]] = []
        self.pause: asyncio.Event | None = None

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """Отвечает на один запрос и закрывает соединение."""
        head = (await reader.readuntil(b'\r\n\r\n')).decode()
        method, path = head.split()[:2]
        found = re.search(r'range: bytes=(\d+)-', head, flags=re.IGNORECASE)
        self.requests.append((f'{method} {path.rpartition("/")[2]}', found[1] if found else ''))
        body = self.sums.encode() if path.endswith('SHA256SUMS') else self.archive
        status = '200 OK' if body else '404 Not Found'
        if found and self.has_ranges:
            body = body[int(found[1]):]
            status = '206 Partial Content'
        writer.write(f'HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode())
        if self.pause:
            await self.pause.wait()
        if method == 'GET' and path.endswith('.tar.xz') and self.cuts:
            self.cuts -= 1
            body = body[:len(body) // 2]
        if method == 'GET':
            writer.write(body)
        await writer.drain()
        writer.close()


@pytest.fixture
async def releases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeReleases]:
    """Страница релизов на этом компьютере, как будто он Мак с Apple silicon без Google Chrome."""
    archive_path = make_archive(tmp_path, version=ABS_VERSION)
    archive = archive_path.read_bytes()
    fake = FakeReleases(archive)
    server, port = await start_server(fake.answer)
    monkeypatch.setenv('ANTIDETECT_ABS_DOWNLOADS', f'http://127.0.0.1:{port}/download/')
    monkeypatch.setenv('ANTIDETECT_ABS_HOME', str(tmp_path / 'abs'))
    monkeypatch.setattr(abs_install.sys, 'platform', 'darwin')
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: 'macos-arm64')
    # На Linux нет программ, которыми Мак рассказывает о себе, а ответ запомнился бы до конца прогона.
    monkeypatch.setattr(HostDevice, 'has_gpu', lambda: True)
    monkeypatch.setattr(HostDevice, 'find_apple_chip', lambda: None)
    monkeypatch.setattr(HostDevice, 'find_mac_model', lambda: None)
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _: None)
    known = AbsArchive(size_bytes=len(archive), sha256=hashlib.sha256(archive).hexdigest())
    monkeypatch.setitem(ABS_ARCHIVE_BY_TARGET, 'macos-arm64', known)
    async with server:
        yield fake


@pytest.fixture
def make_fetcher() -> Callable[..., AbsFetcher]:
    """Загрузка без долгих пауз между попытками."""

    def make(version: str | None = None) -> AbsFetcher:
        fetcher = AbsFetcher(settings=Settings(), version=version)
        fetcher.installation.retry_pauses_s = (0.0, 0.0)
        fetcher.installation.busy_interval_s = 0.01

        return fetcher

    return make


async def test_first_start_downloads_once(releases: FakeReleases, make_fetcher: Callable, capsys):
    """Первый запуск качает сборку своей версии пакета, второй берёт её с диска и ничего не пишет."""
    build = await make_fetcher().get_build()
    assert build.version == ABS_VERSION
    assert build.binary_path.read_bytes() == b'#!abs'
    captured = capsys.readouterr()
    assert not captured.out
    assert f'ABS {ABS_VERSION} is ready' in captured.err
    assert await make_fetcher().get_build() == build
    assert releases.requests == [(f'GET abs-{ABS_VERSION}-macos-arm64.tar.xz', '')]
    assert not capsys.readouterr().err


@pytest.mark.parametrize('has_ranges', [True, False])
async def test_cut_download_goes_on(
    releases: FakeReleases,
    make_fetcher: Callable,
    has_ranges: bool,
):
    """Связь оборвалась на середине: загрузка продолжает с этого места, а сервер без Range отдаёт архив заново."""
    releases.cuts = 1
    releases.has_ranges = has_ranges
    build = await make_fetcher().get_build()
    assert build.version == ABS_VERSION
    offsets = [offset for _, offset in releases.requests]
    assert offsets == ['', str(len(releases.archive) // 2)]


async def test_line_that_always_cuts_gives_up(releases: FakeReleases, make_fetcher: Callable, tmp_path: Path):
    """Связь рвётся раз за разом: после нескольких попыток ошибка говорит, что делать, а на диске пусто."""
    releases.cuts = 100
    with pytest.raises(AbsInstallError, match='antidetect abs install <archive>'):
        await make_fetcher().get_build()
    assert len(releases.requests) == 3
    assert not list((tmp_path / 'abs' / '.downloads').iterdir())


async def test_no_network_fails_at_once(releases: FakeReleases, make_fetcher: Callable, monkeypatch: pytest.MonkeyPatch):
    """Сети нет: отказ сразу, без повторов, и он называет HTTPS_PROXY."""
    server, port = await start_server(releases.answer)
    server.close()
    monkeypatch.delenv('ANTIDETECT_ABS_DOWNLOADS')
    monkeypatch.setattr(abs_fetch, 'ABS_DOWNLOADS_URL', f'http://127.0.0.1:{port}')
    with pytest.raises(AbsInstallError, match='^GitHub is not reachable, check the internet. .* HTTPS_PROXY'):
        await make_fetcher().get_build()


async def test_mirror_without_scheme_is_named(releases: FakeReleases, make_fetcher: Callable, monkeypatch: pytest.MonkeyPatch):
    """Зеркало без https:// в адресе: отказ называет переменную, а не роняет скрипт с TypeError."""
    monkeypatch.setenv('ANTIDETECT_ABS_DOWNLOADS', 'files.example/abs')
    with pytest.raises(AbsInstallError, match='ANTIDETECT_ABS_DOWNLOADS has to start with https://: files.example/abs'):
        await make_fetcher().get_build()


async def test_damaged_archive_is_refused(releases: FakeReleases, make_fetcher: Callable, tmp_path: Path):
    """Сумма не сошлась: сборки нет, архив удалён, следующий запуск качает снова."""
    releases.archive = releases.archive[:-1] + b'x'
    with pytest.raises(AbsInstallError, match='its SHA-256 differs'):
        await make_fetcher().get_build()
    assert not AbsInstallation().find_builds()
    assert not list((tmp_path / 'abs' / '.downloads').iterdir())


async def test_two_scripts_share_one_download(releases: FakeReleases, make_fetcher: Callable, capsys):
    """Три скрипта стартуют разом: качает один, остальные ждут его и берут ту же сборку."""
    releases.pause = asyncio.Event()
    fetchers = [make_fetcher() for _ in range(3)]
    for fetcher in fetchers:
        fetcher.progress_interval_s = 0.01
    tasks = [asyncio.create_task(fetcher.get_build()) for fetcher in fetchers]
    await asyncio.sleep(0.1)
    releases.pause.set()
    builds = await asyncio.gather(*tasks)
    assert len(set(builds)) == 1
    assert len(releases.requests) == 1
    assert 'Waiting for another program that downloads ABS' in capsys.readouterr().err


async def test_next_script_downloads_after_stopped_one(releases: FakeReleases, make_fetcher: Callable):
    """Скрипт, который качал, упал: следующий в очереди качает сам."""
    releases.pause = asyncio.Event()
    first = asyncio.create_task(make_fetcher().get_build())
    await asyncio.sleep(0.05)
    second = asyncio.create_task(make_fetcher().get_build())
    await asyncio.sleep(0.05)
    first.cancel()
    releases.pause.set()
    assert (await second).version == ABS_VERSION
    assert first.cancelled()


async def test_full_disk_is_named(releases: FakeReleases, make_fetcher: Callable, monkeypatch: pytest.MonkeyPatch):
    """Нет места: загрузка не начинается."""
    monkeypatch.setattr(abs_install.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
    with pytest.raises(AbsInstallError, match='of free disk space'):
        await make_fetcher().get_build()
    assert not releases.requests


async def test_closed_folder_is_named(
    releases: FakeReleases,
    make_fetcher: Callable,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Папку сборок не создать: ошибка называет путь и переменную, которая его меняет."""
    (tmp_path / 'file').write_text('')
    monkeypatch.setenv('ANTIDETECT_ABS_HOME', str(tmp_path / 'file' / 'abs'))
    with pytest.raises(AbsInstallError, match='ANTIDETECT_ABS_HOME'):
        await make_fetcher().get_build()


async def test_given_version_takes_its_sum_from_release(
    releases: FakeReleases,
    make_fetcher: Callable,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Названная версия качается по SHA256SUMS своего релиза и не удаляет другие сборки."""
    monkeypatch.setattr(AbsInstallation, 'is_in_use', staticmethod(lambda _: False))
    for version in (ABS_VERSION, '157.0.1.1', '156.0.1.1'):
        make_build(tmp_path / 'abs', version)
    archive = make_archive(tmp_path, version=OLD_VERSION).read_bytes()
    releases.archive = archive
    releases.sums = f'{hashlib.sha256(archive).hexdigest()}  abs-{OLD_VERSION}-macos-arm64.tar.xz\n'
    build = await make_fetcher(OLD_VERSION).get_build()
    assert build.version == OLD_VERSION
    assert len(AbsInstallation().find_builds()) == 4
    settings = Settings(abs_path=str(build.path))
    assert ChromeSetup(settings).find_browser_version(BrowserKind.ABS) == OLD_VERSION


@pytest.mark.parametrize(('sums', 'reason'), [
    ('', f'There is no ABS {OLD_VERSION} at '),
    ('ab12  abs-other-linux-x64.tar.xz\n', f'ABS {OLD_VERSION} has no abs-{OLD_VERSION}-macos-arm64'),
])
async def test_unknown_version_is_named(releases: FakeReleases, make_fetcher: Callable, sums: str, reason: str):
    """Такой версии нет или у неё нет сборки для этой системы: так и сказано."""
    releases.sums = sums
    with pytest.raises(AbsInstallError, match=re.escape(reason)):
        await make_fetcher(OLD_VERSION).get_build()


async def test_script_gets_abs_by_itself(releases: FakeReleases, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Скрипт просит Windows на компьютере без ABS: она скачивается, и запуск идёт на ней."""
    launched: list[str] = []

    async def stop_launch(_: object, **options: object):
        launched.append(options['profile'].browser)
        raise ProcessLookupError

    monkeypatch.setattr('antidetect.library.Launcher.launch', stop_launch)
    script = AsyncAntidetect(os='windows', data_path=tmp_path / 'data')
    with pytest.raises(ProcessLookupError):
        await script.__aenter__()
    assert launched == [BrowserKind.ABS]
    assert script.settings.abs_path == str(tmp_path / 'abs' / ABS_VERSION)
    assert not (tmp_path / 'data').exists()


async def test_script_says_why_there_is_no_abs(releases: FakeReleases, tmp_path: Path):
    """Загрузка не удалась: скрипт получает ту же ошибку, что и без браузера."""
    releases.archive = b''
    script = AsyncAntidetect(browser='abs', data_path=tmp_path / 'data')
    with pytest.raises(BrowserUnavailableError):
        await script.__aenter__()
    assert script.temp_path is None


@pytest.mark.parametrize(('arguments', 'is_chrome_there', 'browser'), [
    ({}, True, BrowserKind.CHROME),
    ({}, False, BrowserKind.ABS),
    ({'browser': 'chromium'}, False, BrowserKind.CHROMIUM),
    ({'abs_version': OLD_VERSION}, True, BrowserKind.ABS),
])
def test_empty_computer_takes_abs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: dict,
    is_chrome_there: bool,
    browser: BrowserKind,
):
    """Браузера не назвали и на компьютере нет ни одного: скрипт берёт ABS. Google Chrome остаётся, если он есть."""
    monkeypatch.setattr(AbsInstallation, 'determine_target', lambda _: 'linux-x64')
    monkeypatch.setattr(ChromeSetup, 'is_chromium_ready', lambda _: False)
    if not is_chrome_there:
        monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda _: None)
    launch = LibraryLaunch(**arguments, user_data_dir=tmp_path, data_path=tmp_path)
    assert launch.resolve_target().profile.browser is browser


@pytest.mark.parametrize(('arguments', 'error'), [
    ({'abs_version': 'newest'}, ValueError),
    ({'abs_version': OLD_VERSION, 'browser': 'chrome'}, IdentityArgumentError),
])
def test_wrong_abs_version_is_refused(arguments: dict, error: type[Exception]):
    """Слово вместо версии и версия ABS для Chrome: отказ до запуска."""
    with pytest.raises(error):
        LibraryLaunch(**arguments)


@pytest.mark.parametrize(('variables', 'proxy'), [
    ({}, None),
    ({'HTTPS_PROXY': 'http://proxy.example:3128'}, 'http://proxy.example:3128'),
    ({'ALL_PROXY': 'socks5h://proxy.example:1080'}, 'socks5h://proxy.example:1080'),
    ({'HTTPS_PROXY': 'http://proxy.example:3128', 'NO_PROXY': 'github.com'}, None),
])
async def test_download_takes_proxy_of_company(
    monkeypatch: pytest.MonkeyPatch,
    variables: dict[str, str],
    proxy: str | None,
):
    """Прокси компании берётся из HTTPS_PROXY или ALL_PROXY, а NO_PROXY его отменяет."""
    for name in ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy', 'NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)
    # Без переменных urllib спрашивает настройки системы, у этого компьютера они свои.
    monkeypatch.setenv('HTTP_PROXY', 'http://unused.example:1')
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    installation = AbsInstallation()
    url = 'https://github.com/o/r/releases/download/abs/x.tar.xz'
    assert installation.find_system_proxy(url) == proxy
    async with installation.open_session(url=url, timeout=None, headers={}) as session:
        assert (session.connector.__class__.__name__ == 'ProxyConnector') is bool(proxy and 'socks' in proxy)


def test_archive_known_for_every_system():
    """Пакет знает сумму архива для каждой системы, под которую есть сборка."""
    assert set(ABS_TARGET_BY_SYSTEM.values()) <= set(ABS_ARCHIVE_BY_TARGET)


@pytest.mark.skipif(not (REPO_PATH / 'Dockerfile').is_file(), reason='an image has no Dockerfile')
@pytest.mark.parametrize('name', ['Dockerfile', 'server.Dockerfile'])
def test_image_has_same_abs(name: str):
    """Образы Docker ставят ту же сборку, что и пакет."""
    text = (REPO_PATH / name).read_text(encoding='utf-8')
    assert re.findall(r'^ARG ABS_VERSION=(\S+)$', text, flags=re.MULTILINE) == [ABS_VERSION]


def test_progress_in_log(make_fetcher: Callable):
    """В журнале ход загрузки идёт шагами по четверти, в терминале числом мегабайт."""
    fetcher = make_fetcher()
    fetcher.installation._start_stage(stage='Downloading', total_bytes=116_000_000)
    fetcher.installation.progress.done_bytes = 45_000_000
    assert fetcher._describe_progress(is_live=False) == f'ABS {ABS_VERSION}: Downloading 116 MB, 25%'
    assert fetcher._describe_progress(is_live=True) == f'ABS {ABS_VERSION}: Downloading 45 of 116 MB'
