import asyncio
import gzip
import hashlib
import json
import os
import signal
import subprocess
import sys
import zipfile
from collections.abc import AsyncIterator, Coroutine
from pathlib import Path
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp_socks import ProxyConnectionError, ProxyConnector

from antidetect import tunnel, tunnel_engine
from antidetect.constants import ENGINE_VERSION, TUNNEL_GUARD_SCRIPT
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.launcher import Launcher
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.structures import BrowserKind, EngineFile, ExitFailure, Profile, Proxy, Settings
from antidetect.tunnel import Tunnel, TunnelError, TunnelMissingError, TunnelPool
from antidetect.tunnel_engine import EngineInstallError, TunnelEngine
from tests.conftest import start_empty_http_server, wait_until

FAKE_ENGINE = Path(__file__).with_name('fake_engine.py')
KEY = 's3cret'
# Приложение, которое открыло туннель и живёт, пока его не убьют.
APP_SCRIPT = f"""
import asyncio, sys
from antidetect.proxy import ProxyParser
from antidetect.tunnel import TunnelPool
from antidetect.tunnel_engine import TunnelEngine
TunnelEngine.problem = ''
TunnelEngine.generate_command = lambda self: [sys.executable, {str(FAKE_ENGINE)!r}]

async def main():
    tunnel = await TunnelPool.current().take(ProxyParser().parse('trojan://{KEY}@server.example:443'))
    print(tunnel.local.port, flush=True)
    await asyncio.sleep(60)

asyncio.run(main())
"""


def make_proxy(host: str = 'server.example') -> Proxy:
    """Ссылка на сервер, имя которого говорит подставному движку, как себя вести."""
    return ProxyParser().parse(f'trojan://{KEY}@{host}:443')


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.subprocess.Process]:
    """Подставной движок на месте Mihomo и процессы, которые запустил туннель."""
    started: list[asyncio.subprocess.Process] = []
    start_program = Tunnel._start_program

    async def start(self: Tunnel) -> asyncio.subprocess.Process:
        started.append(await start_program(self))

        return started[-1]

    monkeypatch.setattr(Tunnel, '_start_program', start)
    monkeypatch.setattr(TunnelEngine, 'problem', '')
    monkeypatch.setattr(TunnelEngine, 'generate_command', lambda _: [sys.executable, str(FAKE_ENGINE)])

    return started


@pytest.fixture
async def site() -> AsyncIterator[int]:
    """Порт сайта на этом компьютере."""
    server, port = await start_empty_http_server()
    yield port
    server.close()
    await TunnelPool.close_all()


def kill_engine(process: asyncio.subprocess.Process):
    """Убивает движок вместе с его сторожем, как это сделал бы человек или система."""
    if sys.platform == 'win32':
        process.kill()
    else:
        os.killpg(process.pid, signal.SIGKILL)


async def open_site(local: Proxy, port: int) -> int:
    """Открывает сайт через туннель и возвращает код ответа."""
    async with (
        aiohttp.ClientSession(connector=ProxyConnector.from_url(local.url, rdns=True)) as client,
        client.get(f'http://site.example:{port}/') as answer,
    ):
        return answer.status


async def test_site_opens_through_tunnel(engine: list, site: int):
    """Туннель слушает только этот компьютер и пускает только со своим паролем."""
    async with TunnelPool.current().reach(make_proxy()) as local:
        assert (local.scheme, local.host) == ('socks5', '127.0.0.1')
        assert await open_site(local=local, port=site) == 200
        with pytest.raises(Exception, match='authentication'):
            await open_site(local=local._replace(password='guess'), port=site)


@pytest.mark.skipif(sys.platform == 'win32', reason='uvloop does not run on Windows')
def test_site_opens_on_uvloop(engine: list):
    """Окно приложения живёт на uvloop, туннель работает и там."""
    from uvloop import run as run_loop

    async def check() -> int:
        server, port = await start_empty_http_server()
        try:
            async with TunnelPool.current().reach(make_proxy()) as local:
                return await open_site(local=local, port=port)

        finally:
            server.close()
            await TunnelPool.close_all()

    assert run_loop(check()) == 200


async def test_profiles_share_tunnel(engine: list, site: int):
    """Профили одной ссылки делят процесс, у другой ссылки процесс свой."""
    pool = TunnelPool.current()
    first, second, other = await asyncio.gather(
        pool.take(make_proxy()),
        pool.take(make_proxy()),
        pool.take(make_proxy('other.example')),
    )
    assert first is second
    assert first.local.port != other.local.port
    assert len(engine) == 2


async def test_idle_tunnel_ends(engine: list, site: int):
    """Туннель без профилей заканчивается через паузу, занятый живёт."""
    pool = TunnelPool.current()
    idle, busy = [await pool.take(make_proxy(host)) for host in ('server.example', 'other.example')]
    for held in (idle, busy):
        held.idle_s = 0.01
    await idle.release()
    await wait_until(lambda: engine[0].returncode is not None, 'the idle tunnel still runs')
    assert await open_site(local=busy.local, port=site) == 200


async def test_reopened_profile_keeps_tunnel(engine: list, site: int):
    """Профиль закрыли и сразу открыли: туннель тот же."""
    pool = TunnelPool.current()
    first = await pool.take(make_proxy())
    first.idle_s = 0.05
    await first.release()
    second = await pool.take(make_proxy())
    await asyncio.sleep(0.2)
    assert second is first
    assert await open_site(local=second.local, port=site) == 200


async def test_fallen_tunnel_opens_nothing(engine: list, site: int, monkeypatch: pytest.MonkeyPatch):
    """Движок убит и не поднимается: сайт не открывается, прямого пути нет."""
    held = await TunnelPool.current().take(make_proxy())
    monkeypatch.setattr(Tunnel, '_start_program', AsyncMock(side_effect=OSError('no program')))
    kill_engine(engine[0])
    await wait_until(lambda: not held.ready.is_set(), 'the tunnel has not noticed the end of its program')
    with pytest.raises((ProxyConnectionError, aiohttp.ClientError, OSError)):
        await open_site(local=held.local, port=site)


async def test_fallen_tunnel_comes_back(engine: list, site: int):
    """Упавший движок поднимается на том же порту: открытый браузер идёт дальше."""
    held = await TunnelPool.current().take(make_proxy())
    kill_engine(engine[0])
    await wait_until(lambda: len(engine) == 2 and held.ready.is_set(), 'the tunnel is not back')
    assert await open_site(local=held.local, port=site) == 200


@pytest.mark.parametrize(
    ('host', 'reason', 'start_count'),
    [('dies.example', 'Mihomo does not take this link', 1), ('busy.example', 'Mihomo does not start', 3)],
)
async def test_tunnel_says_why_it_fails(engine: list, site: int, host: str, reason: str, start_count: int):
    """Непонятная движку ссылка говорит об этом, занятый порт меняется на другой."""
    with pytest.raises(TunnelError, match=reason):
        await TunnelPool.current().take(make_proxy(host))
    assert len(engine) == start_count
    assert not TunnelPool.current().tunnel_by_link


async def test_silent_server_has_reason(engine: list, site: int):
    """Туннель есть, а сервер молчит: проверка прокси говорит человеку причину из журнала движка."""
    check = await GeoLocator().check_proxy(make_proxy('silent.example'))
    assert not check.is_ok
    assert 'the server does not answer' in check.error
    assert KEY not in check.error


@pytest.mark.parametrize(('problem', 'reason'), [
    ("[UDP] dial server (match Match/) 127.0.0.1:37563 --> stun.example:443 error: can't resolve ip: couldn't find ip", ''),
    (
        "[TCP] dial server (match Match/) 127.0.0.1:6083 --> site.example:80 error: gone.example:443 connect error: dns "
        "resolve failed: couldn't find ip",
        'the address of the server is not found',
    ),
])
def test_unknown_site_is_no_fault_of_server(problem: str, reason: str):
    """Туннель сам не ищет адреса сайтов: имя сайта в пакете UDP не значит, что пропал сервер."""
    running = Tunnel(proxy=make_proxy(), on_idle=lambda _: None)
    running._take_line(f'time="2026-12-29T04:09:22Z" level=warning msg="{problem}"')
    assert running.reason == reason


def test_nothing_goes_past_server():
    """Пакет UDP, который сервер не несёт, Mihomo пропускает мимо правила и шлёт сам: его ловит второе."""
    settings = json.loads(Tunnel(proxy=make_proxy(), on_idle=lambda _: None)._generate_settings())
    assert settings['rules'] == ['MATCH,server', 'MATCH,REJECT']


async def test_key_stays_out_of_arguments(engine: list, site: int, monkeypatch: pytest.MonkeyPatch):
    """Ключ ссылки и пароль туннеля идут через stdin: аргументы и окружение видны всем."""
    commands: list[tuple[tuple, dict]] = []
    create = asyncio.create_subprocess_exec

    def record(*arguments: str, **options: object) -> Coroutine:
        commands.append((arguments, options))

        return create(*arguments, **options)

    monkeypatch.setattr(tunnel.asyncio, 'create_subprocess_exec', record)
    async with TunnelPool.current().reach(make_proxy()) as local:
        [command] = commands
        assert KEY not in str(command)
        assert local.password not in str(command)


async def test_killed_app_leaves_no_engine():
    """Приложение убито без прощания: движок заканчивается сам."""
    app = subprocess.Popen([sys.executable, '-c', APP_SCRIPT], stdout=subprocess.PIPE, cwd=FAKE_ENGINE.parent.parent)
    try:
        port = int(await asyncio.to_thread(app.stdout.readline))
        _, writer = await asyncio.open_connection('127.0.0.1', port)
        writer.close()

    finally:
        app.kill()
        app.wait()
        app.stdout.close()
    for _ in range(200):
        try:
            _, writer = await asyncio.open_connection('127.0.0.1', port)

        except OSError:
            return

        writer.close()
        await asyncio.sleep(0.05)
    pytest.fail('the program of the tunnel outlives the app')


async def test_same_program_of_person_stays(engine: list, site: int):
    """У человека работает своя VPN-программа на том же движке: конец туннеля её не трогает."""
    program = subprocess.Popen([sys.executable, str(FAKE_ENGINE)], stdin=subprocess.PIPE)
    try:
        taken = await TunnelPool.current().take(make_proxy())
        assert await open_site(taken.local, port=site) == 200
        await taken.release()
        await TunnelPool.close_all()
        await asyncio.wait_for(engine[0].wait(), 10)
        assert program.poll() is None

    finally:
        program.stdin.close()
        program.kill()
        program.wait()


@pytest.mark.skipif(sys.platform == 'win32', reason='сторож движка только в POSIX')
async def test_guard_ends_with_fallen_engine():
    """Движок упал сам: сторож кончается с ним и не останавливает потом чужую программу под тем же номером."""
    guarded = subprocess.Popen(
        ['/bin/sh', '-c', TUNNEL_GUARD_SCRIPT, 'tunnel', sys.executable, '-c', 'print(input())'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    guarded.stdin.write(b'ready\n')
    guarded.stdin.flush()
    assert await asyncio.to_thread(guarded.stdout.read) == b'ready\n'
    await asyncio.to_thread(guarded.wait)

    def is_group_gone() -> bool:
        try:
            os.killpg(guarded.pid, 0)

        except (ProcessLookupError, PermissionError):
            return True

        return False

    await wait_until(is_group_gone, 'сторож пережил движок')
    guarded.stdin.close()
    guarded.stdout.close()


async def test_launch_goes_through_tunnel(engine: list, site: int, monkeypatch: pytest.MonkeyPatch):
    """Браузер получает адрес у себя на компьютере, ключа в нём нет."""
    monkeypatch.setattr(Launcher, 'check_location', AsyncMock(return_value=None))
    route = await Launcher(Settings()).open_route(
        profile=Profile(name='shop', browser=BrowserKind.CHROMIUM),
        proxy=make_proxy(),
        last_geo=None,
        keeps_ip=False,
    )
    assert route.tunnel.holder_count == 1
    # Chromium не умеет SOCKS5 с паролем: между ним и туннелем стоит обычный релей.
    assert route.relay.upstream == route.tunnel.local
    assert KEY not in route.browser_proxy
    await route.relay.stop()


async def test_failed_launch_gives_tunnel_back(engine: list, site: int, monkeypatch: pytest.MonkeyPatch):
    """Старт сорвался на проверке места: туннель никем не занят и скоро закончится."""
    error = GeoLookupError('no answer', failure=ExitFailure.DOWN)
    monkeypatch.setattr(Launcher, 'check_location', AsyncMock(side_effect=error))
    with pytest.raises(GeoLookupError):
        await Launcher(Settings()).open_route(
            profile=Profile(name='shop', browser=BrowserKind.CHROMIUM),
            proxy=make_proxy(),
            last_geo=None,
            keeps_ip=False,
        )
    [held] = TunnelPool.current().tunnel_by_link.values()
    assert held.holder_count == 0


async def test_missing_engine_is_not_dead_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Без движка ссылка не проверена, а не мертва: «Delete failed» её не удалит."""
    monkeypatch.setenv('ANTIDETECT_HOME', str(tmp_path))
    manager = ProfileManager(tmp_path)
    [entry] = manager.store.add_proxies(proxies=[make_proxy()], tags=[])
    checked = await manager.check_proxy(entry.proxy_id)
    assert checked.check.failure is ExitFailure.NO_TUNNEL
    assert 'antidetect tunnel install' in checked.check.error
    assert manager.store.get_proxy(entry.proxy_id).check is None
    with pytest.raises(TunnelMissingError):
        await TunnelPool.current().take(make_proxy())
    with pytest.raises(GeoLookupError, match='needs Mihomo'):
        await Launcher(Settings()).open_route(profile=Profile(name='a'), proxy=make_proxy(), last_geo=None, keeps_ip=False)


@pytest.fixture
async def releases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict[str, bytes]]:
    """Страница релизов движка на этом компьютере: файл, который она отдаёт, и папка данных."""
    content: dict[str, bytes] = {}

    async def send(request: web.Request) -> web.Response:
        body = content.get(request.match_info['name'])

        return web.Response(status=200 if body else 404, body=body)

    app = web.Application()
    app.add_routes([web.get('/{name}', send)])
    runner = web.AppRunner(app)
    await runner.setup()
    listening = web.TCPSite(runner, '127.0.0.1', 0)
    await listening.start()
    port = runner.addresses[0][1]
    monkeypatch.setenv('ANTIDETECT_HOME', str(tmp_path))
    monkeypatch.setattr(tunnel_engine, 'ENGINE_URL', f'http://127.0.0.1:{port}/{{name}}')
    yield content
    await runner.cleanup()


def give_file(monkeypatch: pytest.MonkeyPatch, name: str, content: bytes, sha256: str | None = None):
    """Закрепляет в приложении файл движка для этого компьютера."""
    file = EngineFile(
        name=name,
        size_bytes=len(content),
        sha256=sha256 or hashlib.sha256(content).hexdigest(),
    )
    monkeypatch.setattr(TunnelEngine, 'file', file)


@pytest.mark.parametrize('suffix', ['.gz', '.zip'])
async def test_engine_installs(releases: dict[str, bytes], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str):
    """Файл скачан, сверен, распакован и заменил прежнюю версию, на диске не осталось ничего лишнего."""
    archive_path = tmp_path / f'mihomo{suffix}'
    if suffix == '.gz':
        archive_path.write_bytes(gzip.compress(b'program'))
    else:
        with zipfile.ZipFile(archive_path, 'w') as archive:
            archive.writestr('mihomo.exe', b'program')
    releases[archive_path.name] = archive_path.read_bytes()
    give_file(monkeypatch, name=archive_path.name, content=releases[archive_path.name])
    engine = TunnelEngine()
    engine.folder_path.mkdir()
    (engine.folder_path / 'mihomo-1.0.0').write_bytes(b'old')
    assert 'Download it on the Proxies page' in engine.problem
    await engine.install()
    assert not engine.problem
    assert [path.name for path in engine.folder_path.iterdir()] == [engine.path.name]
    assert ENGINE_VERSION in engine.path.name
    assert engine.path.read_bytes() == b'program'
    assert engine.progress.done_bytes == engine.progress.total_bytes


@pytest.mark.parametrize(
    ('sha256', 'is_there', 'reason'),
    [('0' * 64, True, 'came damaged'), (None, False, 'GitHub answered 404')],
)
async def test_wrong_download_leaves_nothing(
    releases: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
    sha256: str | None,
    is_there: bool,
    reason: str,
):
    """Чужой или пропавший файл не запускается и не остаётся на диске."""
    content = gzip.compress(b'other')
    if is_there:
        releases['mihomo.gz'] = content
    give_file(monkeypatch, name='mihomo.gz', content=content, sha256=sha256)
    engine = TunnelEngine()
    with pytest.raises(EngineInstallError, match=reason):
        await engine.install()
    assert not list(engine.folder_path.iterdir())


async def test_computer_without_build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Для чужого процессора сборки нет: загрузку не предлагают."""
    monkeypatch.setenv('ANTIDETECT_HOME', str(tmp_path))
    monkeypatch.setattr(TunnelEngine, 'file', None)
    assert 'do not work on this computer' in TunnelEngine().problem
    with pytest.raises(EngineInstallError, match='do not work on this computer'):
        await TunnelEngine().install()
