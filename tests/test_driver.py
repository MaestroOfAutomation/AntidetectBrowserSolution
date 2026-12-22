import json
import os
import re
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import patchright._impl._transport as transport
import pytest
from patchright._impl._browser_context import BrowserContext as ContextImpl
from patchright._impl._driver import compute_driver_executable
from patchright._impl._page import Page as PageImpl

from antidetect.constants import DRIVER_PATCHED_MARKER, DRIVER_USED_FILE
from antidetect.driver import BUNDLE, PATCHES, BrowserContextRoute, DriverPatcher

INSTALLED_BUNDLE: Path = Path(compute_driver_executable()[1]).parent / BUNDLE


@pytest.fixture
def bundle_text() -> str:
    return INSTALLED_BUNDLE.read_text(encoding='utf-8')


@pytest.fixture
def original_patchright(monkeypatch: pytest.MonkeyPatch):
    """Возвращает драйвер и inject route patchright на место после теста."""
    monkeypatch.setattr(DriverPatcher, 'is_refused', False)
    monkeypatch.setattr(transport, 'compute_driver_executable', transport.compute_driver_executable)
    monkeypatch.setattr(ContextImpl, 'install_inject_route', ContextImpl.install_inject_route)
    monkeypatch.setattr(PageImpl, 'install_inject_route', PageImpl.install_inject_route)


def test_installed_driver_takes_every_patch(bundle_text: str):
    """Канарейка: каждая правка находит свой текст в драйвере установленного patchright столько раз, сколько ждёт."""
    patched = DriverPatcher.patch_bundle(bundle_text)
    assert patched is not None
    for patch in PATCHES:
        assert patched.count(patch.old) == 0
        assert patched.count(patch.new) >= patch.count


def grant_permissions(bundle_text: str, names: list[str]) -> list[list]:
    """Команды, которые драйвер после правки шлёт Chrome на grant_permissions, или текст его ошибки."""
    patched = DriverPatcher.patch_bundle(bundle_text)
    start = patched.index('async doGrantPermissions(origin, permissions) {')
    script = f"""
        const commands = [];
        const context = {{
          _browser: {{ _session: {{ send: async (...command) => commands.push(command) }} }},
          {patched[start:patched.index('async doClearPermissions()', start)]}
        }};
        context.doGrantPermissions('https://example.com', {json.dumps(names)})
          .then(() => console.log(JSON.stringify(commands)), error => console.log(JSON.stringify(error.message)));
    """
    node, _ = compute_driver_executable()

    return json.loads(subprocess.run([node, '--eval', script], capture_output=True, check=True, timeout=30).stdout)


def test_grant_leaves_other_permissions(bundle_text: str):
    """Своя команда драйвера запретила бы странице всё, чего нет в списке, поэтому разрешения идут по одному."""
    assert grant_permissions(bundle_text, ['geolocation', 'midi-sysex']) == [
        ['Browser.setPermission', {'origin': 'https://example.com', 'permission': permission, 'setting': 'granted'}]
        for permission in ({'name': 'geolocation'}, {'name': 'midi', 'sysex': True})
    ]


def test_grant_knows_every_permission(bundle_text: str):
    """У каждого разрешения, которое знает драйвер, есть имя для Browser.setPermission."""
    start = bundle_text.index('const webPermissionToProtocol')
    names = re.findall(r'\["([a-z-]+)", ', bundle_text[start:bundle_text.index(']);', start)])
    commands = grant_permissions(bundle_text, names)
    assert len(names) > 10
    assert len(commands) >= len(names)
    assert all(parameters['permission']['name'] for _, parameters in commands)


@pytest.mark.parametrize(('names', 'expected'), [
    ([], [['Browser.grantPermissions', {'origin': 'https://example.com', 'permissions': []}]]),
    (['no-such'], 'Unknown permission: no-such'),
])
def test_grant_of_nothing_and_of_unknown(bundle_text: str, names: list[str], expected: list | str):
    """Пустой список по-прежнему запрещает всё, незнакомое имя даёт прежнюю ошибку."""
    assert grant_permissions(bundle_text, names) == expected


def test_installed_driver_leaves_inject_route_inert(bundle_text: str):
    """Канарейка: драйвер не наполняет список скриптов для документов, поэтому route ничего в них не кладёт."""
    assert DriverPatcher.is_inject_route_inert(bundle_text)


def test_injected_scripts_keep_inject_route(bundle_text: str):
    """Драйвер, который начал класть скрипты в документы, оставляет inject route."""
    filled = bundle_text.replace(
        'this._evaluateOnNewDocumentScripts = [];',
        'this._evaluateOnNewDocumentScripts = [];\nthis._evaluateOnNewDocumentScripts.push(script);',
    )
    assert not DriverPatcher.is_inject_route_inert(filled)


def test_changed_driver_runs_unpatched(bundle_text: str):
    """Если текст правки не нашёлся, копии нет: работает драйвер patchright как есть."""
    assert DriverPatcher.patch_bundle(bundle_text.replace('userGesture: true', 'userGesture: !0')) is None


def test_copy_made_once(tmp_path: Path, bundle_text: str):
    """Копия драйвера лежит в папке данных с меткой, второй запуск берёт её без копирования."""
    patcher = DriverPatcher(tmp_path)
    node, cli = patcher.prepare()
    package = Path(cli).parent
    assert node == compute_driver_executable()[0]
    assert package.parent.name == DriverPatcher.determine_key()
    assert (package / DRIVER_PATCHED_MARKER).read_text(encoding='utf-8') == DriverPatcher.determine_key()
    assert (package / BUNDLE).read_text(encoding='utf-8') == DriverPatcher.patch_bundle(bundle_text)
    assert [path.name for path in package.parent.parent.iterdir()] == [package.parent.name]
    (package / BUNDLE).write_text('kept', encoding='utf-8')
    assert patcher.prepare() == (node, cli)
    assert (package / BUNDLE).read_text(encoding='utf-8') == 'kept'


@pytest.mark.usefixtures('original_patchright')
def test_install_points_patchright_at_copy(tmp_path: Path):
    """После install patchright запускает копию драйвера, а inject route контекста и страницы ничего не ставит."""
    DriverPatcher(tmp_path).install()
    node, cli = transport.compute_driver_executable()
    assert Path(cli).is_relative_to(tmp_path)
    assert ContextImpl.install_inject_route is BrowserContextRoute.skip
    assert PageImpl.install_inject_route is BrowserContextRoute.skip
    DriverPatcher(tmp_path / 'other').install()
    assert transport.compute_driver_executable()[1] == cli


def make_copy(path: Path, key: str, cli: str = 'cli') -> Path:
    (path / BUNDLE).parent.mkdir(parents=True)
    (path / BUNDLE).write_text('bundle', encoding='utf-8')
    (path / 'cli.js').write_text(cli, encoding='utf-8')
    (path / DRIVER_PATCHED_MARKER).write_text(key, encoding='utf-8')
    return path


def test_copy_of_another_process_kept(tmp_path: Path):
    """Готовую копию другого процесса не трогаем: он, может быть, уже из неё работает."""
    target = make_copy(tmp_path / 'package', 'key', cli='other')
    staging = make_copy(tmp_path / 'staging', 'key', cli='mine')
    DriverPatcher.publish(staging, target, 'key')
    assert (target / 'cli.js').read_text(encoding='utf-8') == 'other'


@pytest.mark.parametrize('damage', ['marker', 'bundle', 'key'])
def test_broken_copy_replaced(tmp_path: Path, damage: str):
    """Копию без метки, без бандла или от других правок заменяет новая."""
    patcher = DriverPatcher(tmp_path)
    cli = Path(patcher.prepare()[1])
    package = cli.parent
    if damage == 'marker':
        (package / DRIVER_PATCHED_MARKER).unlink()
    elif damage == 'bundle':
        (package / BUNDLE).unlink()
    else:
        (package / DRIVER_PATCHED_MARKER).write_text('patchright-old', encoding='utf-8')
    assert not DriverPatcher.is_complete(package, DriverPatcher.determine_key())
    assert patcher.prepare()[1] == str(cli)
    assert DriverPatcher.is_complete(package, DriverPatcher.determine_key())


@pytest.mark.usefixtures('original_patchright')
def test_browsers_inside_driver_keep_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """С PLAYWRIGHT_BROWSERS_PATH=0 браузеры лежат рядом с драйвером: работает драйвер patchright."""
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', '0')
    original = transport.compute_driver_executable
    DriverPatcher(tmp_path).install()
    assert transport.compute_driver_executable is original
    assert not tmp_path.exists() or not any(tmp_path.iterdir())


def make_old_copy(root: Path, name: str, age_days: int | None) -> Path:
    """Копия другой версии, из которой драйвер стартовал age_days назад, с None копия версии до 3.0.2 без отметки."""
    package = make_copy(root / f'patchright-1.60.0-{name}' / 'package', key=name)
    if age_days is not None:
        used_path = package.parent / DRIVER_USED_FILE
        used_path.touch()
        used_at = time.time() - timedelta(days=age_days).total_seconds()
        os.utime(used_path, (used_at, used_at))

    return package


@pytest.mark.usefixtures('original_patchright')
def test_unused_copies_deleted(tmp_path: Path):
    """Копию, которую месяц никто не запускал, удаляем, а недавнюю, копию версии до 3.0.2 и чужую папку нет."""
    root = tmp_path / 'driver'
    for name, age_days in {'old': 31, 'recent': 29, 'unmarked': None}.items():
        make_old_copy(root, name=name, age_days=age_days)
    (root / 'mine').mkdir()
    DriverPatcher(root).install()
    left = ['mine', 'patchright-1.60.0-recent', 'patchright-1.60.0-unmarked', DriverPatcher.determine_key()]
    assert sorted(path.name for path in root.iterdir()) == left


@pytest.mark.skipif(sys.platform == 'win32', reason='на Windows работающий драйвер не ищем')
def test_copy_of_running_driver_stays(tmp_path: Path):
    """Браузер открыт дольше месяца: копия, из которой работает его драйвер, остаётся."""
    package = make_old_copy(tmp_path, name='old', age_days=40)
    argv = [sys.executable, '-c', 'input()', str(package / 'cli.js')]
    with subprocess.Popen(argv, stdin=subprocess.PIPE) as driver:
        DriverPatcher(tmp_path).delete_unused()
        is_kept = package.is_dir()
        driver.communicate(b'\n')
    assert is_kept
    DriverPatcher(tmp_path).delete_unused()
    assert not package.parent.exists()


@pytest.mark.usefixtures('original_patchright')
def test_deleted_copy_made_again(tmp_path: Path):
    """Копию удалили, пока приложение работало: следующий браузер запускается, а не падает с «Cannot find module»."""
    DriverPatcher(tmp_path).install()
    cli = Path(transport.compute_driver_executable()[1])
    used_path = cli.parents[1] / DRIVER_USED_FILE
    os.utime(used_path, (0, 0))
    cli.unlink()
    assert Path(transport.compute_driver_executable()[1]) == cli
    assert cli.is_file()
    assert used_path.stat().st_mtime


def test_read_only_copy_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Папка драйвера только для чтения: отметку не записать, а браузер запускается."""

    def refuse(_: Path):
        raise OSError(30, 'Read-only file system')

    monkeypatch.setattr(Path, 'touch', refuse)
    patcher = DriverPatcher(tmp_path)
    assert patcher.prepare()
    assert patcher.prepare()
