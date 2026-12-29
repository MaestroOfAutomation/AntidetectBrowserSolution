import asyncio
import contextlib
import json
import os
import re
import secrets
import signal
import socket
import sys
from asyncio.subprocess import PIPE, STDOUT, Process
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from time import monotonic
from typing import ClassVar
from weakref import WeakKeyDictionary

from loguru import logger
from pydantic import JsonValue

from antidetect.constants import (
    SOCKS_METHOD_PASSWORD,
    SOCKS_VERSION,
    TUNNEL_DNS_SERVERS,
    TUNNEL_GUARD_SCRIPT,
    TUNNEL_LOG_PATTERN,
    TUNNEL_PORT_TAKEN_PATTERN,
    TUNNEL_PROBLEM_BY_PATTERN,
)
from antidetect.links import LinkParser
from antidetect.structures import Proxy
from antidetect.tunnel_engine import TunnelEngine

if sys.platform == 'win32':
    from antidetect.windows_job import ProcessJob


class TunnelError(ConnectionError):
    """
    Tunnel to a server that does not start.
    """


class TunnelMissingError(TunnelError):
    """
    Computer without the program of the tunnels.
    """


class Tunnel:
    """
    Program that carries connections to one server, a SOCKS5 proxy with a password for the app.
    """

    def __init__(self, proxy: Proxy, on_idle: Callable[['Tunnel'], None]):
        self.proxy: Proxy = proxy
        self.on_idle: Callable[[Tunnel], None] = on_idle
        self.local: Proxy = self._draw_local_end()
        self.holder_count: int = 0
        self.reason: str = ''
        self.reason_at: float = 0.0
        self.is_port_taken: bool = False
        self.ready: asyncio.Event = asyncio.Event()
        self.ended: asyncio.Event = asyncio.Event()
        self.worker: asyncio.Task[None] | None = None
        self.opening: asyncio.Task[None] | None = None
        self.idle_s: float = 10.0
        self.start_timeout_s: float = 20.0
        self.stop_timeout_s: float = 5.0
        self.attempts: int = 3

    @staticmethod
    def _draw_local_end() -> Proxy:
        """
        Draw a free port of this computer and a password for the tunnel.
        """
        with socket.socket() as free_socket:
            free_socket.bind(('127.0.0.1', 0))
            port: int = free_socket.getsockname()[1]

        return Proxy(
            scheme='socks5',
            host='127.0.0.1',
            port=port,
            username='tunnel',
            password=secrets.token_urlsafe(24),
        )

    def _generate_settings(self) -> str:
        """
        Generate the settings of Mihomo in one line.
        """
        parser: LinkParser = LinkParser(self.proxy.scheme)
        options: dict[str, JsonValue] = parser.parse(self.proxy.link).options
        settings: dict[str, JsonValue] = {
            'log-level': 'warning',
            'mode': 'rule',
            'ipv6': True,
            'allow-lan': False,
            'find-process-mode': 'off',
            'profile': {'store-selected': False, 'store-fake-ip': False},
            # Trap: Mihomo looks up the names of UDP packets by itself, 'tcp://1.1.1.1#server' asks
            # through the server. The DNS of the system gets the name of the server alone.
            'dns': {
                'enable': True,
                'ipv6': True,
                'enhanced-mode': 'redir-host',
                'use-hosts': False,
                'use-system-hosts': False,
                'nameserver': [f'tcp://{address}#server' for address in TUNNEL_DNS_SERVERS],
                'proxy-server-nameserver': ['system'],
            },
            'listeners': [
                {
                    'name': 'app',
                    'type': 'socks',
                    'listen': self.local.host,
                    'port': self.local.port,
                    'udp': True,
                    'users': [
                        {'username': self.local.username, 'password': self.local.password},
                    ],
                },
            ],
            'proxies': [options | {'name': 'server'}],
            # Trap: UDP that a server cannot carry skips its rule and goes out past the tunnel.
            'rules': ['MATCH,server', 'MATCH,REJECT'],
        }

        return json.dumps(settings)

    @staticmethod
    def _generate_environment() -> dict[str, str]:
        """
        Generate the environment of the program without the variables of the app.
        """
        # Trap: Windows opens no socket without 'SYSTEMROOT'.
        return {
            name: os.environ[name]
            for name in ('PATH', 'SYSTEMROOT', 'TEMP', 'TMP', 'TMPDIR')
            if name in os.environ
        }

    @staticmethod
    def _describe_problem(message: str) -> str:
        """
        Return the reason of a failure in the words of a person, empty for an unknown one.
        """
        problem: str = message.rpartition(' error: ')[2]
        for pattern, reason in TUNNEL_PROBLEM_BY_PATTERN.items():
            if re.search(pattern, problem, re.IGNORECASE):
                return reason

        return ''

    def _take_line(self, line: str):
        """
        Take a line of the program, the names of sites and the keys in it stay out of the log.
        """
        found: re.Match[str] | None = re.search(TUNNEL_LOG_PATTERN, line)
        if not found:
            return

        level, message = found.groups()
        self.is_port_taken = bool(re.search(TUNNEL_PORT_TAKEN_PATTERN, message))
        reason: str = self._describe_problem(message)
        if level == 'fatal':
            reason = 'Mihomo does not take this link'
        if reason:
            self.reason = reason
            self.reason_at = monotonic()

    async def _answers(self) -> bool:
        """
        Check if the program listens on the port of the tunnel and takes its password.
        """
        try:
            reader, writer = await asyncio.open_connection(
                host=self.local.host,
                port=self.local.port,
            )

        except OSError:
            return False

        username: bytes = self.local.username.encode()
        password: bytes = self.local.password.encode()
        try:
            async with asyncio.timeout(2.0):
                writer.write(bytes([SOCKS_VERSION, 1, SOCKS_METHOD_PASSWORD]))
                method: bytes = await reader.readexactly(2)
                if method != bytes([SOCKS_VERSION, SOCKS_METHOD_PASSWORD]):
                    return False

                writer.write(bytes([1, len(username)]) + username)
                writer.write(bytes([len(password)]) + password)

                return await reader.readexactly(2) == b'\x01\x00'

        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            return False

        finally:
            writer.close()

    async def _wait_ready(self):
        """
        Wait until the tunnel takes connections.
        """
        while not await self._answers():
            await asyncio.sleep(0.05)
        self.ready.set()

    async def _start_program(self) -> Process:
        """
        Start the program and give it the settings.
        """
        settings: str = self._generate_settings()
        command: list[str] = TunnelEngine().generate_command()
        if sys.platform != 'win32':
            command = ['/bin/sh', '-c', TUNNEL_GUARD_SCRIPT, 'tunnel', *command]
        process: Process = await asyncio.create_subprocess_exec(
            *command,
            stdin=PIPE,
            stdout=PIPE,
            stderr=STDOUT,
            env=self._generate_environment(),
            # Trap: Ctrl+C of a terminal goes to the whole group, and Chrome still loads its pages.
            start_new_session=True,
            limit=1024 * 1024,
        )
        if sys.platform == 'win32':
            try:
                ProcessJob.shared().add(process.pid)

            except OSError:
                process.kill()
                raise

        process.stdin.write(f'{settings}\n'.encode())
        with contextlib.suppress(ConnectionError):
            await process.stdin.drain()
        if sys.platform == 'win32':
            process.stdin.close()

        return process

    async def _stop_program(self, process: Process):
        """
        End the program, TUNNEL_GUARD_SCRIPT does it at the end of stdin.
        """
        if sys.platform == 'win32' and process.returncode is None:
            process.terminate()
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), self.stop_timeout_s)

        except TimeoutError:
            if sys.platform == 'win32':
                process.kill()
            else:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            await process.wait()

    async def _run_once(self):
        """
        Run the program until it ends or until its port turns out to be taken.
        """
        process: Process = await self._start_program()
        waiting: asyncio.Task[None] = asyncio.create_task(self._wait_ready())
        try:
            while line := await process.stdout.readline():
                self._take_line(line.decode(errors='replace'))
                if self.is_port_taken:
                    return

        finally:
            self.ready.clear()
            waiting.cancel()
            await self._stop_program(process)

    async def _run_worker(self):
        """
        Keep the program running, a fallen one starts again on the same port.
        """
        pause_s: float = 0.5
        while True:
            started_at: float = monotonic()
            try:
                await self._run_once()

            except (OSError, ValueError) as error:
                logger.warning('Tunnel broke', server=self.proxy.masked, error=str(error))
                self.reason = str(error)
            self.ended.set()
            lived_s: float = monotonic() - started_at
            logger.warning(
                'Tunnel ended, sites do not open until it is back',
                server=self.proxy.masked,
                lived_s=round(lived_s),
                reason=self.reason,
            )
            pause_s = 0.5 if lived_s > 30.0 else min(pause_s * 2, 10.0)
            await asyncio.sleep(pause_s)

    async def stop(self):
        """
        End the program and the attempts to start it again.
        """
        if not self.worker:
            return

        self.worker.cancel()
        await asyncio.wait([self.worker])
        self.worker = None

    async def start(self):
        """
        Start the tunnel and wait until it takes connections.
        """
        for _ in range(self.attempts):
            self.ended.clear()
            self.worker = asyncio.create_task(self._run_worker())
            states: list[asyncio.Task[bool]] = [
                asyncio.create_task(self.ready.wait()),
                asyncio.create_task(self.ended.wait()),
            ]
            try:
                await asyncio.wait(
                    states,
                    timeout=self.start_timeout_s,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if self.ready.is_set():
                    logger.info(
                        'Tunnel started',
                        server=self.proxy.masked,
                        port=self.local.port,
                    )
                    return

            except BaseException:
                await self.stop()
                raise

            finally:
                for state in states:
                    state.cancel()
            await self.stop()
            if not self.is_port_taken:
                break

            self.is_port_taken = False
            self.local = self._draw_local_end()

        raise TunnelError(self.reason or 'Mihomo does not start')

    async def close(self):
        """
        End the tunnel, one that is still starting too.
        """
        self.opening.cancel()
        await asyncio.wait([self.opening])
        await self.stop()

    async def release(self):
        """
        Give the tunnel back, after the last one it ends in a while.
        """
        self.holder_count -= 1
        if not self.holder_count:
            asyncio.get_running_loop().call_later(
                self.idle_s,
                self.on_idle,
                self,
            )


class TunnelPool:
    """
    Tunnels of the running event loop: one program for each server, shared by its profiles.
    """
    pool_by_loop: ClassVar[
        WeakKeyDictionary[asyncio.AbstractEventLoop, 'TunnelPool']
    ] = WeakKeyDictionary()

    def __init__(self):
        self.tunnel_by_link: dict[str, Tunnel] = {}
        self.closings: set[asyncio.Task[None]] = set()
        self.check_slots: asyncio.Semaphore = asyncio.Semaphore(8)
        self.idle_limit: int = 4

    @classmethod
    def current(cls) -> 'TunnelPool':
        """
        Return the tunnels of the running event loop.
        """
        return cls.pool_by_loop.setdefault(asyncio.get_running_loop(), cls())

    def find_reason(self, proxy: Proxy, since: float) -> str | None:
        """
        Return why connections to a server have failed since a time of monotonic().
        """
        tunnel: Tunnel | None = self.tunnel_by_link.get(proxy.link)
        if not tunnel or tunnel.reason_at < since:
            return None

        return tunnel.reason

    def _drop_idle(self, tunnel: Tunnel):
        """
        End a tunnel that nobody has taken again.
        """
        link: str = tunnel.proxy.link
        if tunnel.holder_count or self.tunnel_by_link.get(link) is not tunnel:
            return

        del self.tunnel_by_link[link]
        closing: asyncio.Task[None] = asyncio.create_task(tunnel.close())
        self.closings.add(closing)
        closing.add_done_callback(self.closings.discard)

    def _drop_oldest(self):
        """
        End the oldest of many tunnels that nobody has at the moment.
        """
        idle_tunnels: list[Tunnel] = [
            tunnel
            for tunnel in self.tunnel_by_link.values()
            if not tunnel.holder_count
        ]
        for tunnel in idle_tunnels[:-self.idle_limit]:
            self._drop_idle(tunnel)

    async def take(self, proxy: Proxy) -> Tunnel:
        """
        Return the running tunnel to a server, who takes it has to release it.
        """
        problem: str = TunnelEngine().problem
        if problem:
            raise TunnelMissingError(problem)

        tunnel: Tunnel | None = self.tunnel_by_link.get(proxy.link)
        if not tunnel:
            tunnel = Tunnel(proxy=proxy, on_idle=self._drop_idle)
            tunnel.opening = asyncio.create_task(tunnel.start())
            self.tunnel_by_link[proxy.link] = tunnel
        tunnel.holder_count += 1
        try:
            await asyncio.shield(tunnel.opening)

        except BaseException:
            await tunnel.release()
            is_failed: bool = tunnel.opening.done()
            if is_failed and self.tunnel_by_link.get(proxy.link) is tunnel:
                del self.tunnel_by_link[proxy.link]
            raise

        return tunnel

    @asynccontextmanager
    async def reach(self, proxy: Proxy) -> AsyncIterator[Proxy]:
        """
        Give the end of the tunnel on this computer for a link, any other proxy as it is.
        """
        if not proxy.link:
            yield proxy
            return

        async with self.check_slots:
            self._drop_oldest()
            tunnel: Tunnel = await self.take(proxy)
            try:
                yield tunnel.local

            finally:
                await tunnel.release()

    @classmethod
    async def close_all(cls):
        """
        End every tunnel of the running event loop.
        """
        loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
        pool: TunnelPool | None = cls.pool_by_loop.get(loop)
        if not pool:
            return

        tunnels: list[Tunnel] = list(pool.tunnel_by_link.values())
        pool.tunnel_by_link.clear()
        await asyncio.gather(
            *(tunnel.close() for tunnel in tunnels),
            *pool.closings,
        )
