import asyncio
import errno
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from antidetect import abs_install
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.browser import ChromeSetup
from antidetect.gui.app import GuiServer
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import AbsBuild, AbsRelease, BrowserKind, Settings
from tests.conftest import WindowsVersion, needs_posix, needs_windows, start_server

VERSION = '158.0.8127.108'
FRAMEWORK = 'abs.app/Contents/Frameworks/abs Framework.framework'
# В python:3.13-slim и других тонких образах нет ps.
IS_PS_MISSING = sys.platform == 'win32' or not shutil.which('ps')


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AbsInstallation:
    """Установка abs во временную папку, как на Маке с Apple silicon."""
    if IS_PS_MISSING:
        monkeypatch.setattr(AbsInstallation, 'is_in_use', staticmethod(lambda _: False))
    monkeypatch.setattr(abs_install.sys, 'platform', 'darwin')
    monkeypatch.setattr(abs_install.platform, 'machine', lambda: 'arm64')
    monkeypatch.setattr(abs_install, 'ABS_INSTALL_PATH', tmp_path / 'abs')
    return AbsInstallation()


@pytest.fixture
def signed_apps(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Подпись codesign подменена: тест только видит, какие приложения подписаны."""
    signed: list[Path] = []
    monkeypatch.setattr(AbsInstallation, '_sign', staticmethod(signed.append))
    return signed


def add_file(archive: tarfile.TarFile, name: str, content: bytes = b'', mode: int = 0o644):
    info = tarfile.TarInfo(name)
    info.size = len(content)
    info.mode = mode
    archive.addfile(info, io.BytesIO(content))


def add_link(archive: tarfile.TarFile, name: str, target: str):
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    archive.addfile(info)


def make_archive(path: Path, version: str = VERSION) -> Path:
    """Архив как у релиза: верхняя папка abs-<версия>-macos-arm64 и abs.app на симлинках."""
    archive_path = path / f'abs-{version}-macos-arm64.tar.xz'
    top = f'abs-{version}-macos-arm64'
    with tarfile.open(archive_path, mode='w:xz') as archive:
        add_file(archive, f'{top}/abs.app/Contents/MacOS/abs', b'#!abs', mode=0o755)
        add_file(archive, f'{top}/{FRAMEWORK}/Versions/{version}/abs Framework', b'framework')
        add_file(archive, f'{top}/{FRAMEWORK}/Versions/{version}/Libraries/libEGL.dylib')
        add_link(archive, f'{top}/{FRAMEWORK}/Versions/Current', version)
        add_link(archive, f'{top}/{FRAMEWORK}/abs Framework', 'Versions/Current/abs Framework')
        add_file(archive, f'{top}/BUILD_INFO', b'version=158')
    return archive_path


def make_chrome(path: Path, version: str) -> str:
    """Google Chrome с Widevine и библиотекой модели внутри фреймворка."""
    app = path / 'Google Chrome.app'
    binary = app / 'Contents/MacOS/Google Chrome'
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b'chrome')
    framework = app / 'Contents/Frameworks/Google Chrome Framework.framework'
    libraries = framework / 'Versions' / version / 'Libraries'
    (libraries / 'WidevineCdm').mkdir(parents=True)
    (libraries / 'WidevineCdm/manifest.json').write_text(json.dumps({'version': '4.10.2934.0'}))
    (libraries / 'liboptimization_guide_internal.dylib').write_bytes(b'model')
    (framework / 'Versions/Current').symlink_to(version)
    return str(binary)


def make_build(path: Path, version: str) -> AbsBuild:
    """Скачанная сборка abs: папка версии с бинарником внутри abs.app."""
    binary = path / version / 'abs.app/Contents/MacOS/abs'
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b'abs')
    return AbsBuild(version=version, path=path / version, binary_path=binary)


def refuse_rename(monkeypatch: pytest.MonkeyPatch, name: str):
    """Windows не переименовывает папку, в которой другая программа держит файл."""
    rename = Path.rename

    def refuse(path: Path, target: Path) -> Path:
        if path.name == name:
            raise PermissionError(errno.EACCES, 'Access is denied', str(path))

        return rename(path, target)

    monkeypatch.setattr(Path, 'rename', refuse)


def list_names(path: Path) -> list[str]:
    """Что лежит в папке сборок, без файла блокировки: он остаётся навсегда."""
    return sorted(child.name for child in path.iterdir() if child.name != '.install.lock')


def make_abs_release(version: str) -> AbsRelease:
    """Релиз abs для этого компьютера, как его разбирает установка."""
    return AbsRelease(
        version=version,
        asset_name=f'abs-{version}-macos-arm64.tar.xz',
        asset_url='https://github.com/o/r/releases/download/abs/x.tar.xz',
        size_bytes=7,
        sha256='ab12',
        page_url='https://github.com/o/r/releases/tag/abs',
    )


def make_state(path: Path) -> GuiState:
    """Состояние GUI над пустой папкой данных."""
    data_path = path / 'data'
    data_path.mkdir()
    return GuiState(ProfileManager(data_path))


def make_release(version: str, assets: list[str], draft: bool = False, prerelease: bool = False):
    return {
        'tag_name': version,
        'draft': draft,
        'prerelease': prerelease,
        'html_url': f'https://github.com/o/r/releases/tag/{version}',
        'assets': [
            {
                'name': name,
                'size': 150_000_000,
                'browser_download_url': f'https://github.com/o/r/releases/download/{version}/{name}',
                'digest': 'sha256:ab12',
            }
            for name in assets
        ],
    }


@pytest.mark.parametrize(
    ('version', 'parsed'),
    [
        ('158.0.8127.108', (158, 0, 8127, 108, 0)),
        ('158.0.8127.108-2', (158, 0, 8127, 108, 2)),
        ('158.0.8127', None),
        ('158.0.8127.108-beta', None),
        ('.downloads', None),
    ],
)
def test_abs_version_parse(version: str, parsed: tuple[int, ...] | None):
    """Версия abs — четыре числа Chromium и номер пересборки после дефиса."""
    assert AbsInstallation.parse_version(version) == parsed


def test_latest_release_skips_foreign(installation: AbsInstallation):
    """Берётся самый новый релиз abs со сборкой для этого компьютера: черновики, пре-релизы, релизы приложения и чужие платформы мимо."""
    raw_releases = [
        make_release('v2.1.0', ['antidetect-2.1.0.tar.gz']),
        make_release('abs-160.0.1.1', ['abs-160.0.1.1-macos-arm64.tar.xz'], draft=True),
        make_release('abs-159.0.1.1', ['abs-159.0.1.1-macos-arm64.tar.xz'], prerelease=True),
        make_release('abs-158.0.9000.1', ['abs-158.0.9000.1-windows-x64.tar.xz']),
        make_release('abs-158.0.8127.108-2', ['abs-158.0.8127.108-2-macos-arm64.tar.xz', 'SHA256SUMS']),
        make_release('abs-158.0.8127.108', ['abs-158.0.8127.108-macos-arm64.tar.xz']),
    ]
    release = installation._determine_latest_release(raw_releases=raw_releases, target='macos-arm64')
    assert release.version == '158.0.8127.108-2'
    assert release.asset_name == 'abs-158.0.8127.108-2-macos-arm64.tar.xz'
    assert release.sha256 == 'ab12'


# tarfile Python 3.11 на Windows делает ссылку на папку Versions/Current ссылкой на файл, а сборки abs есть только для macOS.
@pytest.mark.skipif(sys.platform == 'win32', reason='ABS builds exist for macOS only')
def test_archive_install_keeps_symlinks(installation: AbsInstallation, tmp_path: Path, signed_apps: list[Path]):
    """Архив распаковывается в папку версии: симлинки фреймворка и права на запуск целы, временных папок не остаётся."""
    build = installation.install_archive(
        archive_path=make_archive(tmp_path),
        version=VERSION,
        chrome_path=None,
    )
    assert build.path == tmp_path / 'abs' / VERSION
    assert os.access(build.binary_path, os.X_OK)
    framework = build.path / FRAMEWORK
    assert os.readlink(framework / 'Versions/Current') == VERSION
    assert (framework / 'abs Framework').read_bytes() == b'framework'
    assert list_names(installation.path) == [VERSION]
    assert installation.find_newest_build() == build
    assert signed_apps == []


def test_archive_install_adds_google_parts(installation: AbsInstallation, tmp_path: Path, signed_apps: list[Path]):
    """Widevine и библиотека модели той же major-версии Chrome копируются в abs, после чего abs подписывается заново."""
    build = installation.install_archive(
        archive_path=make_archive(tmp_path),
        version=VERSION,
        chrome_path=make_chrome(tmp_path, version='158.0.8127.120'),
    )
    parts = installation.determine_google_parts(build.path / 'abs.app')
    assert parts.widevine_version == '4.10.2934.0'
    assert parts.has_model_library
    assert [path.name for path in signed_apps] == ['abs.app']


def test_google_parts_other_major_skip_model(installation: AbsInstallation, tmp_path: Path, signed_apps: list[Path]):
    """Библиотеку модели другой major-версии Chrome abs не берёт: у неё свой API, Widevine берёт всё равно."""
    build = installation.install_archive(
        archive_path=make_archive(tmp_path),
        version=VERSION,
        chrome_path=make_chrome(tmp_path, version='159.0.7000.1'),
    )
    parts = installation.determine_google_parts(build.path / 'abs.app')
    assert parts.widevine_version == '4.10.2934.0'
    assert not parts.has_model_library


@pytest.fixture
def windows_installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AbsInstallation:
    """Установка abs во временную папку, как на ПК с Windows."""
    monkeypatch.setattr(abs_install.sys, 'platform', 'win32')
    monkeypatch.setattr(abs_install.sys, 'getwindowsversion', WindowsVersion, raising=False)
    monkeypatch.setattr(abs_install.platform, 'machine', lambda: 'AMD64')
    monkeypatch.setattr(abs_install, 'ABS_INSTALL_PATH', tmp_path / 'abs')

    return AbsInstallation()


@pytest.fixture
def opened_folders(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Права для песочницы подменены: icacls есть только на Windows."""
    opened: list[Path] = []
    monkeypatch.setattr(AbsInstallation, '_open_to_sandbox', staticmethod(opened.append))

    return opened


def make_windows_archive(path: Path) -> Path:
    """Архив для Windows: chrome.exe и его файлы в верхней папке."""
    top = f'abs-{VERSION}-windows-x64'
    archive_path = path / f'{top}.tar.xz'
    with tarfile.open(archive_path, mode='w:xz') as archive:
        add_file(archive, f'{top}/chrome.exe', b'abs')
        add_file(archive, f'{top}/{VERSION}.manifest')
        add_file(archive, f'{top}/locales/en-US.pak')

    return archive_path


def make_windows_chrome(path: Path, versions: tuple[str, ...]) -> str:
    """Google Chrome для Windows: папка на каждую версию, после обновления их две."""
    folder = path / 'Google/Chrome/Application'
    for version in versions:
        widevine = folder / version / 'WidevineCdm'
        widevine.mkdir(parents=True)
        (widevine / 'manifest.json').write_text(json.dumps({'version': f'4.{version}'}))
    (folder / 'chrome.exe').write_bytes(b'chrome')

    return str(folder / 'chrome.exe')


def test_windows_install_adds_widevine(
    windows_installation: AbsInstallation,
    tmp_path: Path,
    opened_folders: list[Path],
):
    """На Windows Widevine берётся из новейшей версии Chrome и ложится рядом с chrome.exe, папка открыта песочнице."""
    archive_path = make_windows_archive(tmp_path)
    build = windows_installation.install_archive(
        archive_path=archive_path,
        version=windows_installation.determine_archive_version(archive_path),
        chrome_path=make_windows_chrome(tmp_path, versions=('159.0.8154.99', '159.0.8154.110')),
    )
    assert build.binary_path == build.path / 'chrome.exe'
    assert (build.path / 'locales/en-US.pak').is_file()
    parts = windows_installation.determine_google_parts(windows_installation.determine_app_path(build.path))
    assert parts.widevine_version == '4.159.0.8154.110'
    assert len(opened_folders) == 1


def test_windows_install_without_chrome(
    windows_installation: AbsInstallation,
    tmp_path: Path,
    opened_folders: list[Path],
):
    """Без Google Chrome abs ставится без Widevine, права песочнице всё равно нужны."""
    build = windows_installation.install_archive(
        archive_path=make_windows_archive(tmp_path),
        version=VERSION,
        chrome_path=None,
    )
    parts = windows_installation.determine_google_parts(windows_installation.determine_app_path(build.path))
    assert parts.widevine_version is None
    assert len(opened_folders) == 1


def test_windows_own_abs_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Версию abs из папки в настройках говорит файл рядом с chrome.exe: Info.plist на Windows нет."""
    monkeypatch.setattr(abs_install.sys, 'platform', 'win32')
    monkeypatch.setattr(abs_install, 'ABS_INSTALL_PATH', tmp_path / 'abs')
    (tmp_path / 'own').mkdir()
    (tmp_path / 'own/chrome.exe').write_bytes(b'abs')
    setup = ChromeSetup(Settings(abs_path=str(tmp_path / 'own')))
    assert setup.find_browser_version(BrowserKind.ABS) is None
    (tmp_path / 'own/159.0.8154.113.manifest').touch()
    assert setup.find_browser_version(BrowserKind.ABS) == '159.0.8154.113'


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows keeps the file of a running program')
def test_windows_running_build(tmp_path: Path):
    """Файл работающей программы Windows не даёт открыть на запись: такую сборку не трогают."""
    binary_path = tmp_path / 'chrome.exe'
    shutil.copy2(Path(os.environ['SYSTEMROOT']) / 'System32/timeout.exe', binary_path)
    assert not AbsInstallation.is_in_use(tmp_path)
    with subprocess.Popen([binary_path, '/T', '30'], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as process:
        try:
            assert process.poll() is not None or AbsInstallation.is_in_use(tmp_path)
        finally:
            process.kill()
    assert not AbsInstallation.is_in_use(tmp_path / 'missing')


def make_linux_archive(path: Path) -> Path:
    """Архив для Linux: chrome и его файлы в верхней папке."""
    top = f'abs-{VERSION}-linux-x64'
    archive_path = path / f'{top}.tar.xz'
    with tarfile.open(archive_path, mode='w:xz') as archive:
        add_file(archive, f'{top}/chrome', b'abs', mode=0o755)
        add_file(archive, f'{top}/locales/en-US.pak')

    return archive_path


def test_linux_own_abs_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Версию abs из папки в настройках на Linux говорит BUILD_INFO рядом с chrome."""
    monkeypatch.setattr(abs_install.sys, 'platform', 'linux')
    monkeypatch.setattr(abs_install, 'ABS_INSTALL_PATH', tmp_path / 'abs')
    (tmp_path / 'own').mkdir()
    (tmp_path / 'own/chrome').write_bytes(b'abs')
    setup = ChromeSetup(Settings(abs_path=str(tmp_path / 'own/chrome')))
    assert setup.find_browser_version(BrowserKind.ABS) is None
    (tmp_path / 'own/BUILD_INFO').write_text('tag=159.0.8154.113\nsrc=fe76841642\n')
    assert setup.find_browser_version(BrowserKind.ABS) == '159.0.8154.113'
    assert setup._find_abs_version() == AbsInstallation.parse_version('159.0.8154.113')


@needs_posix
@pytest.mark.parametrize('version', ['4.10.3112.0', None])
def test_linux_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str | None):
    """На Linux google-chrome в PATH это ссылка на /opt/google/chrome: Widevine берётся оттуда и ложится рядом с chrome."""
    monkeypatch.setattr(abs_install.sys, 'platform', 'linux')
    monkeypatch.setattr(abs_install.platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(abs_install, 'ABS_INSTALL_PATH', tmp_path / 'abs')
    chrome_folder = tmp_path / 'opt/google/chrome'
    chrome_folder.mkdir(parents=True)
    (chrome_folder / 'google-chrome').write_text('#!/bin/sh')
    (tmp_path / 'google-chrome').symlink_to(chrome_folder / 'google-chrome')
    if version:
        (chrome_folder / 'WidevineCdm').mkdir()
        (chrome_folder / 'WidevineCdm/manifest.json').write_text(json.dumps({'version': version}))
    installation = AbsInstallation()
    archive_path = make_linux_archive(tmp_path)
    build = installation.install_archive(
        archive_path=archive_path,
        version=installation.determine_archive_version(archive_path),
        chrome_path=str(tmp_path / 'google-chrome'),
    )
    assert build.binary_path == build.path / 'chrome'
    assert os.access(build.binary_path, os.X_OK)
    parts = installation.determine_google_parts(installation.determine_app_path(build.path))
    assert parts.widevine_version == version


def test_old_builds_keep_previous(installation: AbsInstallation):
    """После установки остаются новая сборка и прошлая, которая ещё может работать в открытом профиле."""
    for version in ('158.0.8127.100', '158.0.8127.108', '158.0.8127.120'):
        binary = installation.path / version / 'abs.app/Contents/MacOS/abs'
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b'abs')
    installation.remove_old_builds('158.0.8127.120')
    assert [build.version for build in installation.find_builds()] == ['158.0.8127.120', '158.0.8127.108']


def test_old_build_that_stays_does_not_spoil_install(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Файл самой старой сборки держит антивирус: новая уже стоит, а старая цела, и её удалит следующее обновление."""
    for version in ('158.0.8127.90', '158.0.8127.100'):
        make_build(installation.path, version)
    refuse_rename(monkeypatch, name='158.0.8127.90')
    build = installation.install_archive(
        archive_path=make_archive(tmp_path),
        version=VERSION,
        chrome_path=None,
    )
    versions = [found.version for found in installation.find_builds()]
    assert versions == [build.version, '158.0.8127.100', '158.0.8127.90']


def test_same_build_with_open_file_stays(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Поверх сборки, файл которой открыт в другой программе, не поставить: она остаётся целой."""
    old_build = make_build(installation.path, VERSION)
    refuse_rename(monkeypatch, name=VERSION)
    with pytest.raises(AbsInstallError, match='close it and try again'):
        installation.install_archive(
            archive_path=make_archive(tmp_path),
            version=VERSION,
            chrome_path=None,
        )
    assert installation.find_builds() == [old_build]
    assert list_names(installation.path) == [VERSION]


@pytest.mark.parametrize('own_path', ['158.0.8127.90', '158.0.8127.90/abs.app'])
def test_own_build_is_kept(installation: AbsInstallation, own_path: str):
    """В настройках выбрана старая сборка из папки ABS: установка новой её не удаляет."""
    versions = ['158.0.8127.120', '158.0.8127.108', '158.0.8127.100', '158.0.8127.90']
    for version in versions:
        make_build(installation.path, version)
    AbsInstallation(own_path=str(installation.path / own_path)).remove_old_builds(versions[0])
    assert [build.version for build in installation.find_builds()] == [*versions[:2], versions[3]]


@pytest.fixture
def running_build(installation: AbsInstallation) -> Iterator[AbsBuild]:
    """Старая сборка, из которой сейчас работает браузер."""
    build = make_build(installation.path, '158.0.8127.100')
    # Скрипт кончается вместе с каналом: os.killpg на macOS отвечает на умерший процесс PermissionError.
    build.binary_path.write_text('#!/bin/sh\necho started\nread line\n')
    build.binary_path.chmod(0o755)
    with subprocess.Popen(
        [build.binary_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        # /bin/sh на macOS запускает вместо себя bash, и ps в этот миг не видит папку сборки.
        process.stdout.readline()
        yield build


@pytest.mark.skipif(IS_PS_MISSING, reason='ABS builds exist for macOS only')
def test_running_build_is_kept(installation: AbsInstallation, running_build: AbsBuild, tmp_path: Path):
    """Профиль открыт на сборке две версии назад: её не удаляют и не ставят поверх, пока он работает."""
    for version in ('158.0.8127.108', '158.0.8127.110', '158.0.8127.120'):
        make_build(installation.path, version)
    installation.remove_old_builds('158.0.8127.120')
    versions = [build.version for build in installation.find_builds()]
    assert versions == ['158.0.8127.120', '158.0.8127.110', running_build.version]
    with pytest.raises(AbsInstallError, match='stop them first'):
        installation.install_archive(
            archive_path=make_archive(tmp_path),
            version=running_build.version,
            chrome_path=None,
        )
    assert running_build.binary_path.exists()


def test_damaged_archive_fails_clean(installation: AbsInstallation, tmp_path: Path):
    """Битый архив — понятная ошибка, и в папке abs не остаётся недоделанной сборки."""
    archive_path = tmp_path / f'abs-{VERSION}-macos-arm64.tar.xz'
    archive_path.write_bytes(b'not xz')
    with pytest.raises(AbsInstallError):
        installation.install_archive(archive_path=archive_path, version=VERSION, chrome_path=None)
    assert list_names(installation.path) == []
    assert installation.progress.stage == ''


@pytest.mark.parametrize(
    ('name', 'version'),
    [
        ('abs-158.0.8127.108-macos-arm64.tar.xz', '158.0.8127.108'),
        ('abs-158.0.8127.108-2-macos-arm64.tar.xz', '158.0.8127.108-2'),
        ('abs-158.0.8127.108-windows-x64.tar.xz', None),
        ('abs-latest-macos-arm64.tar.xz', None),
    ],
)
def test_archive_version_from_name(installation: AbsInstallation, name: str, version: str | None):
    """Версия локального архива берётся из имени, архив другой платформы не ставится."""
    if version:
        assert installation.determine_archive_version(Path(name)) == version
        return
    with pytest.raises(AbsInstallError):
        installation.determine_archive_version(Path(name))


async def test_download_wrong_sha_fails(installation: AbsInstallation, monkeypatch: pytest.MonkeyPatch):
    """Скачанный архив с другим SHA-256, чем в релизе, удаляется, и установка падает."""
    async def fake_fetch(release: AbsRelease, part_path: Path) -> str:
        part_path.write_bytes(b'archive')
        return 'ff00'

    monkeypatch.setattr(installation, '_fetch_archive', fake_fetch)
    with pytest.raises(AbsInstallError):
        await installation.download(make_abs_release(VERSION))
    assert list((installation.path / '.downloads').iterdir()) == []


@pytest.mark.parametrize(
    'stop',
    [
        OSError(errno.ENOSPC, 'No space left on device'),
        AbsInstallError('The download failed'),
        asyncio.CancelledError(),
    ],
)
async def test_stopped_download_leaves_nothing(
    installation: AbsInstallation,
    monkeypatch: pytest.MonkeyPatch,
    stop: BaseException,
):
    """Диск кончился, связь оборвалась или загрузку остановили: недокачанный архив не занимает место."""
    async def fake_fetch(release: AbsRelease, part_path: Path) -> str:
        part_path.write_bytes(b'half')
        raise stop

    downloads_path = installation.path / '.downloads'
    downloads_path.mkdir(parents=True)
    (downloads_path / 'abs-158.0.1.1-macos-arm64.tar.xz.part').write_bytes(b'left by a killed app')
    monkeypatch.setattr(installation, '_fetch_archive', fake_fetch)
    with pytest.raises(type(stop)):
        await installation.download(make_abs_release(VERSION))
    assert list(downloads_path.iterdir()) == []


async def test_second_program_waits_for_install(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Окно качает abs, а рядом запускают antidetect abs install: чужая загрузка остаётся цела."""
    second = AbsInstallation()
    second.path = installation.path
    release = make_abs_release(VERSION)

    async def fake_fetch(release: AbsRelease, part_path: Path) -> str:
        part_path.write_bytes(b'half')
        with pytest.raises(AbsInstallError, match='Another program installs ABS now'):
            await second.install_release(release=release, chrome_path=None)
        with pytest.raises(AbsInstallError, match='Another program installs ABS now'):
            second.install_archive(archive_path=tmp_path / 'abs.tar.xz', version=VERSION, chrome_path=None)
        assert part_path.read_bytes() == b'half'
        part_path.write_bytes(make_archive(tmp_path).read_bytes())

        return release.sha256

    monkeypatch.setattr(installation, '_fetch_archive', fake_fetch)
    build = await installation.install_release(release=release, chrome_path=None)
    assert second.find_newest_build() == build


async def test_stopped_unpacking_keeps_folder_to_its_end(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Загрузку остановили, когда abs уже распаковывалась, и сразу начали снова: раньше обе портили одну папку, и не ставилась ни одна."""
    release = make_abs_release(VERSION)
    archive_path = make_archive(tmp_path)
    is_unpacking = threading.Event()
    can_go_on = threading.Event()
    extract = AbsInstallation._extract

    async def fake_fetch(release: AbsRelease, part_path: Path) -> str:
        shutil.copyfile(archive_path, part_path)

        return release.sha256

    def slow_extract(archive_path: Path, partial_path: Path):
        is_unpacking.set()
        can_go_on.wait(timeout=10)
        extract(archive_path=archive_path, partial_path=partial_path)

    monkeypatch.setattr(installation, '_fetch_archive', fake_fetch)
    monkeypatch.setattr(AbsInstallation, '_extract', staticmethod(slow_extract))
    download = asyncio.create_task(installation.install_release(release=release, chrome_path=None))
    await asyncio.to_thread(is_unpacking.wait, 10)
    for _ in range(2):
        download.cancel()
        await asyncio.sleep(0)
        with pytest.raises(AbsInstallError, match='Another program installs ABS now'):
            await installation.install_release(release=release, chrome_path=None)
    can_go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await download
    assert installation.find_newest_build().version == VERSION
    assert list_names(installation.path) == ['.downloads', VERSION]


async def test_stop_wins_over_failed_unpacking():
    """Человек нажал Stop, а распаковка после этого упала: загрузка остановлена, ошибки архива он не видит."""
    can_fail = asyncio.Event()

    async def fail():
        await can_fail.wait()
        raise AbsInstallError('This is no archive')

    installing = asyncio.create_task(AbsInstallation._finish(fail()))
    await asyncio.sleep(0)
    installing.cancel()
    await asyncio.sleep(0)
    can_fail.set()
    with pytest.raises(asyncio.CancelledError):
        await installing


@pytest.mark.parametrize(('status', 'reason'), [
    (None, 'GitHub is not reachable, check the internet'),
    (403, 'GitHub takes no more questions from this IP now, wait an hour'),
    (502, 'GitHub answered 502'),
])
async def test_github_failure_in_plain_words(
    installation: AbsInstallation,
    monkeypatch: pytest.MonkeyPatch,
    status: int | None,
    reason: str,
):
    """Нет интернета, кончились 60 вопросов в час с одного IP или GitHub сломан: сказано словами, а не ошибкой aiohttp."""
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        await reader.readuntil(b'\r\n\r\n')
        if status:
            writer.write(f'HTTP/1.1 {status} No\r\nContent-Length: 0\r\n\r\n'.encode())
        writer.close()

    server, port = await start_server(answer)
    release = make_abs_release(VERSION)._replace(asset_url=f'http://127.0.0.1:{port}/abs.tar.xz')
    monkeypatch.setattr(abs_install, 'ABS_RELEASES_URL', f'http://127.0.0.1:{port}/releases')
    async with server:
        with pytest.raises(AbsInstallError, match=f'^{reason}$'):
            await installation.fetch_latest_release()
        with pytest.raises(AbsInstallError, match=f'^{reason}$'):
            await installation.download(release)


async def test_download_needs_free_space(installation: AbsInstallation, monkeypatch: pytest.MonkeyPatch):
    """На диске нет места для архива и распакованной abs: загрузка не начинается и говорит, сколько нужно."""
    release = make_abs_release(VERSION)._replace(size_bytes=113_000_000)
    monkeypatch.setattr(abs_install.shutil, 'disk_usage', lambda _: SimpleNamespace(free=400_000_000))
    with pytest.raises(AbsInstallError, match='needs 565 MB of free disk space, the disk has 400 MB'):
        await installation.download(release)


def test_abs_path_order(installation: AbsInstallation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """abs ищется так: путь из настроек (бинарник, abs.app или папка с ним), потом скачанная сборка."""
    monkeypatch.setattr('antidetect.browser.ABS_PATHS_BY_PLATFORM', {})
    assert ChromeSetup(Settings()).find_abs_path() is None
    build = installation.install_archive(
        archive_path=make_archive(tmp_path),
        version=VERSION,
        chrome_path=None,
    )
    assert ChromeSetup(Settings()).find_abs_path() == str(build.binary_path)
    own_build = tmp_path / 'own'
    own_binary = own_build / 'abs.app/Contents/MacOS/abs'
    own_binary.parent.mkdir(parents=True)
    own_binary.write_bytes(b'abs')
    for settings_path in (own_build, own_build / 'abs.app', own_binary):
        assert ChromeSetup(Settings(abs_path=str(settings_path))).find_abs_path() == str(own_binary)


def test_target_apple_silicon_under_rosetta(monkeypatch: pytest.MonkeyPatch):
    """Python для Intel на Маке с Apple silicon видит x86_64, но abs нужен arm64: это говорит sysctl."""
    monkeypatch.setattr(abs_install.sys, 'platform', 'darwin')
    monkeypatch.setattr(abs_install.platform, 'machine', lambda: 'x86_64')
    monkeypatch.setattr(
        abs_install.subprocess,
        'run',
        lambda *args, **kwargs: subprocess.CompletedProcess(args=args, returncode=0, stdout='1\n'),
    )
    assert AbsInstallation().determine_target() == 'macos-arm64'


@pytest.mark.parametrize(('build', 'target'), [(19045, None), (22000, 'windows-x64'), (26200, 'windows-x64')])
def test_target_windows_11_only(monkeypatch: pytest.MonkeyPatch, build: int, target: str | None):
    """На Windows 10 сборку abs никто не проверял, поэтому приложение её там не предлагает."""
    monkeypatch.setattr(abs_install.sys, 'platform', 'win32')
    monkeypatch.setattr(abs_install.sys, 'getwindowsversion', lambda: WindowsVersion(build=build), raising=False)
    monkeypatch.setattr(abs_install.platform, 'machine', lambda: 'AMD64')
    assert AbsInstallation().determine_target() == target


@pytest.mark.parametrize(
    ('build_versions', 'released_version', 'installed_versions'),
    [
        (['158.0.8127.108'], '158.0.8127.120', ['158.0.8127.120']),
        (['159.0.8154.113-6'], '160.0.8195.99-1', ['160.0.8195.99-1']),
        (['158.0.8127.120'], '158.0.8127.120', []),
        ([], '158.0.8127.120', []),
    ],
)
async def test_abs_update_replaces_only_build(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    build_versions: list[str],
    released_version: str,
    installed_versions: list[str],
):
    """Проверка обновлений сама ставит новую сборку abs, только если abs уже скачан и релиз новее."""
    for version in build_versions:
        make_build(installation.path, version)
    release = make_abs_release(released_version)
    data_path = tmp_path / 'data'
    data_path.mkdir()
    server = GuiServer(ProfileManager(data_path))
    installed: list[str] = []

    async def fake_fetch() -> AbsRelease:
        return release

    async def fake_install(release: AbsRelease, chrome_path: str | None) -> AbsBuild:
        installed.append(release.version)
        return make_build(installation.path, release.version)

    monkeypatch.setattr(server.state.abs_installation, 'fetch_latest_release', fake_fetch)
    monkeypatch.setattr(server.state.abs_installation, 'install_release', fake_install)
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda setup: None)
    await server._update_abs()
    assert installed == installed_versions
    assert server.state.abs_update_version is None
    assert not server.state.is_abs_installing


async def test_abs_update_leaves_chosen_build(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Человек вернулся на прошлую сборку, указав её путь в настройках: обновление раньше ставило новую и стирало выбранную."""
    chosen = make_build(installation.path, '159.0.8154.113-6')
    make_build(installation.path, '160.0.8195.99-1')
    state = make_state(tmp_path)
    state.manager.store.save_settings(Settings(abs_path=str(chosen.binary_path)))
    server = GuiServer(state.manager)
    downloads: list[str] = []

    async def fake_fetch() -> AbsRelease:
        return make_abs_release('160.0.8195.99-2')

    async def fake_download(release: AbsRelease) -> Path:
        downloads.append(release.version)

        return make_archive(tmp_path, version=release.version)

    monkeypatch.setattr(server.state.abs_installation, 'fetch_latest_release', fake_fetch)
    monkeypatch.setattr(server.state.abs_installation, 'download', fake_download)
    await server._update_abs()
    assert chosen.binary_path.exists()
    assert downloads == []


@pytest.mark.parametrize(
    ('browser', 'system', 'abs_path', 'can_download'),
    [
        (BrowserKind.CHROMIUM, ('linux', 'x86_64'), None, True),
        (BrowserKind.ABS, ('darwin', 'arm64'), None, True),
        (BrowserKind.ABS, ('linux', 'x86_64'), None, True),
        (BrowserKind.ABS, ('linux', 'aarch64'), None, False),
        (BrowserKind.ABS, ('darwin', 'arm64'), '/Applications/abs.app', False),
        (BrowserKind.CHROME, ('darwin', 'arm64'), None, False),
    ],
)
def test_browser_download_only_where_possible(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    browser: BrowserKind,
    system: tuple[str, str],
    abs_path: str | None,
    can_download: bool,
):
    """Скачать можно Chromium и abs, если у abs есть сборка для компьютера и свой abs не указан; Google Chrome ставит сам человек."""
    monkeypatch.setattr(abs_install.sys, 'platform', system[0])
    monkeypatch.setattr(abs_install.platform, 'machine', lambda: system[1])
    state = make_state(tmp_path)
    state.manager.store.save_settings(Settings(abs_path=abs_path))
    assert state.can_download(browser) is can_download


@pytest.mark.parametrize('has_release', [True, False])
async def test_abs_download_asks_github_first(
    installation: AbsInstallation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    has_release: bool,
):
    """Скачать abs можно и до первой проверки обновлений: приложение само спросит GitHub, а без сборки скажет, что её нет."""
    state = make_state(tmp_path)
    release = make_abs_release('158.0.8127.120') if has_release else None
    installed: list[str] = []

    async def fake_fetch() -> AbsRelease | None:
        return release

    async def fake_install(release: AbsRelease, chrome_path: str | None) -> AbsBuild:
        installed.append(release.version)
        return make_build(installation.path, release.version)

    monkeypatch.setattr(state.abs_installation, 'fetch_latest_release', fake_fetch)
    monkeypatch.setattr(state.abs_installation, 'install_release', fake_install)
    monkeypatch.setattr(ChromeSetup, 'find_chrome_path', lambda setup: None)
    if not has_release:
        with pytest.raises(AbsInstallError):
            await state.install_latest_abs()
        assert installed == []
        return

    build = await state.install_latest_abs()
    assert build.version == '158.0.8127.120'
    assert installed == ['158.0.8127.120']
    assert not state.is_abs_installing


@needs_windows
@pytest.mark.parametrize('state', [0, 1, 2, None])
def test_app_control_state_is_read(monkeypatch: pytest.MonkeyPatch, state: int | None):
    """Состояние Smart App Control берётся из реестра, а Windows без этой защиты ошибки не даёт."""
    asked = []

    def read_value(key: object, name: str) -> tuple[int, int]:
        asked.append(name)
        if state is None:
            raise FileNotFoundError(2, 'No value')

        return state, 4

    monkeypatch.setattr(abs_install.winreg, 'QueryValueEx', read_value)
    assert AbsInstallation.find_app_control_state() == state
    assert AbsInstallation().is_app_control_on() is (state == 1)
    assert set(asked) == {'VerifiedAndReputablePolicyState'}


@needs_posix
def test_other_systems_have_no_app_control():
    """На Маке и Linux о Smart App Control не спрашивают."""
    assert not AbsInstallation().is_app_control_on()
