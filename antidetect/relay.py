import asyncio
import base64
import contextlib
import ipaddress
import math
import os
import socket
import struct
import sys
from collections.abc import Awaitable, Callable
from fnmatch import fnmatch
from time import monotonic

from aiohappyeyeballs import AddrInfoType, start_connection
from loguru import logger

from antidetect.constants import (
    CHECK_PROXY,
    HTTPS_PORT,
    REROUTE_S_BY_HOST,
    SOCKS_ADDRESS_DOMAIN,
    SOCKS_ADDRESS_IPV4,
    SOCKS_ADDRESS_IPV6,
    SOCKS_COMMAND_CONNECT,
    SOCKS_COMMAND_UDP_ASSOCIATE,
    SOCKS_METHOD_NO_AUTH,
    SOCKS_METHOD_PASSWORD,
    SOCKS_METHOD_REFUSED,
    SOCKS_REPLY_COMMAND_NOT_SUPPORTED,
    SOCKS_REPLY_FAILURE,
    SOCKS_REPLY_SUCCEEDED,
    SOCKS_VERSION,
    STUN_BINDING_REQUEST,
    STUN_COOKIE,
    STUN_MAPPED_ADDRESS,
    STUN_SERVERS,
    TLS_HANDSHAKE,
    TLS_RECORD_TYPES,
)
from antidetect.resolver import IPv4Resolver
from antidetect.structures import Proxy

if sys.platform != 'win32':
    import resource

StreamPair = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class RelayError(ConnectionError):
    """
    Upstream proxy refused or broke the connection.
    """


class RelayProtocol(asyncio.StreamReaderProtocol):
    """
    Connection of the relay to the browser or to the proxy.
    """

    def connection_made(self, transport: asyncio.Transport):
        """
        Keep the transport until its connection ends.
        """
        self.relay_transport: asyncio.Transport = transport
        super().connection_made(transport)

    def connection_lost(self, error: Exception | None):
        """
        End the streams of the connection and close its socket.
        """
        super().connection_lost(error)
        # Workaround: on Windows asyncio shuts the socket down after this call. When the other side
        # has reset it, that raises 'ConnectionResetError: [WinError 10054]': the socket stays open,
        # and 'wait_closed' of the server waits for it for ever.
        if sys.platform == 'win32':
            connection: socket.socket = self.relay_transport._sock
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
            connection.close()


class TunnelQueue:
    """
    Queue of new tunnels for a home connection that answers only a few of them at once.
    """

    def __init__(self):
        self.size: int = 8
        self.min_size: int = 4
        self.max_size: int = 32
        self.max_delay_s: float = 0.5
        self.slow_answer_s: float = 1.0
        self.best_answer_s: float = math.inf
        self.places: asyncio.Semaphore = asyncio.Semaphore(self.size)

    def take_answer(self, answer_s: float):
        """
        Free the place of a tunnel, one more after a fast answer and none after a slow one.
        """
        # A home of ProxyEmpire that answers 2 tunnels fast can still be slow with 10.
        is_full: bool = self.places.locked()
        self.best_answer_s = min(self.best_answer_s, answer_s)
        is_fast: bool = answer_s <= self.best_answer_s + self.max_delay_s
        # A site on another continent answers after 0.7 s through a good home too.
        is_slow: bool = not is_fast and answer_s > self.slow_answer_s
        if is_slow and self.size > self.min_size:
            self.size -= 1
            return

        self.places.release()
        # Chrome opens at most 32 connections through one proxy.
        if is_full and is_fast and self.size < self.max_size:
            self.size += 1
            self.places.release()


class TunnelPlace:
    """
    Place of a tunnel in the queue until the first bytes of its site.
    """

    def __init__(self, queue: TunnelQueue):
        self.queue: TunnelQueue = queue
        self.opened_at: float = 0.0
        self.is_free: bool = False

    def leave(self):
        """
        Free the place of a tunnel without an answer.
        """
        if self.is_free:
            return

        self.is_free = True
        self.queue.places.release()

    def take_answer(self):
        """
        Free the place with the first bytes of the site.
        """
        if self.is_free:
            return

        self.is_free = True
        self.queue.take_answer(monotonic() - self.opened_at)


class SocksRelay:
    """
    SOCKS5 server on 127.0.0.1 that tunnels every CONNECT through one upstream proxy.

    Chromium cannot log in to a SOCKS5 proxy, and Playwright answers HTTP proxy auth by pausing
    every request in the Fetch domain: the browser gets this relay without a password instead.
    """

    def __init__(
        self,
        upstream: Proxy,
        resolver: IPv4Resolver | None = None,
        keeps_ip: bool = False,
    ):
        self.upstream: Proxy = upstream
        self.resolver: IPv4Resolver | None = resolver
        self.queue: TunnelQueue | None = TunnelQueue() if keeps_ip else None
        self.answer_timeout_s: float = 3.0
        self.reroute_after_s: float | None = self.find_reroute_time(upstream.host)
        self.max_reopened: int = 2
        self.connect_timeout_s: float = 30.0
        self.accept_timeouts_s: tuple[float, ...] = (3.0, 3.0, 3.0)
        self.closed_check_s: float = 0.25
        self.allow_tunnel: Callable[[], Awaitable[bool]] | None = None
        self.on_doubt: Callable[[], None] | None = None
        self.server: asyncio.Server | None = None
        self.tunnels: set[asyncio.Task] = set()
        self.refuses_udp: bool = False
        self.udp_exit_ip: str | None = None
        self.stun_interval_s: float = 0.5
        self.stun_tries: int = 4
        self.file_limit: int = 10240

    @property
    def server_url(self) -> str:
        """
        Return the address the browser connects to: socks5://127.0.0.1:53211.
        """
        port: int = self.server.sockets[0].getsockname()[1]

        return f'socks5://127.0.0.1:{port}'

    @staticmethod
    def find_reroute_time(host: str) -> float | None:
        """
        Find the seconds after which a gateway takes another home for a tunnel that waits.
        """
        for pattern, reroute_s in REROUTE_S_BY_HOST.items():
            if fnmatch(host.lower(), pattern):
                return reroute_s

        return None

    @staticmethod
    def _generate_address(host: str) -> bytes:
        """
        Generate a SOCKS5 address: '1.2.3.4' -> b'\\x01\\x01\\x02\\x03\\x04'.
        """
        try:
            ip_address = ipaddress.ip_address(host)

        except ValueError:
            encoded: bytes = host.encode()
            return bytes([SOCKS_ADDRESS_DOMAIN, len(encoded)]) + encoded

        address_type: int = SOCKS_ADDRESS_IPV6
        if ip_address.version == 4:
            address_type = SOCKS_ADDRESS_IPV4

        return bytes([address_type]) + ip_address.packed

    @staticmethod
    def _generate_reply(code: int) -> bytes:
        """
        Generate a reply to the browser with an empty bound address.
        """
        return bytes([SOCKS_VERSION, code, 0, SOCKS_ADDRESS_IPV4]) + bytes(6)

    @staticmethod
    def _generate_connect_head(proxy: Proxy, target: str) -> bytes:
        """
        Generate the CONNECT request of an HTTP proxy.
        """
        lines: list[str] = [
            f'CONNECT {target} HTTP/1.1',
            f'Host: {target}',
        ]
        if proxy.has_auth:
            credentials: bytes = f'{proxy.username}:{proxy.password or ""}'.encode()
            token: str = base64.b64encode(credentials).decode()
            lines.append(f'Proxy-Authorization: Basic {token}')

        return ('\r\n'.join(lines) + '\r\n\r\n').encode()

    @staticmethod
    def _is_own_computer(host: str) -> bool:
        """
        Check if a host is this computer: '127.0.0.1', '0.0.0.0', 'app.localhost.'.
        """
        try:
            ip_address = ipaddress.ip_address(host)

        except ValueError:
            return f'.{host}'.removesuffix('.').endswith('.localhost')

        # Trap: Python 3.11.9 says that '::ffff:0:0' and '::ffff:127.0.0.1' are other computers.
        if ip_address.version == 6 and ip_address.ipv4_mapped:
            ip_address = ip_address.ipv4_mapped

        return ip_address.is_loopback or ip_address.is_unspecified

    @staticmethod
    def _is_public(host: str) -> bool:
        """
        Check if a host is an address of the internet: not '192.168.0.5', '0.0.0.0' or a name.
        """
        try:
            return ipaddress.ip_address(host).is_global

        except ValueError:
            return False

    @staticmethod
    async def read_address(
        reader: asyncio.StreamReader,
        address_type: int,
    ) -> str:
        """
        Read a SOCKS5 address of the given type.
        """
        if address_type == SOCKS_ADDRESS_IPV4:
            return str(ipaddress.IPv4Address(await reader.readexactly(4)))

        if address_type == SOCKS_ADDRESS_DOMAIN:
            length: int = (await reader.readexactly(1))[0]
            return (await reader.readexactly(length)).decode('ascii')

        if address_type == SOCKS_ADDRESS_IPV6:
            return str(ipaddress.IPv6Address(await reader.readexactly(16)))

        raise RelayError(f'Unknown SOCKS address type {address_type}')

    async def _log_in_socks5(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ):
        """
        Log in to the upstream SOCKS5 proxy with RFC 1929 credentials when it asks.
        """
        methods: bytes = bytes([SOCKS_METHOD_NO_AUTH, SOCKS_METHOD_PASSWORD])
        if not self.upstream.has_auth:
            methods = bytes([SOCKS_METHOD_NO_AUTH])
        writer.write(bytes([SOCKS_VERSION, len(methods)]) + methods)
        version, method = await reader.readexactly(2)
        if version != SOCKS_VERSION or method == SOCKS_METHOD_REFUSED:
            raise RelayError('Upstream SOCKS5 proxy accepts none of our auth methods')

        if method != SOCKS_METHOD_PASSWORD:
            return

        username: bytes = (self.upstream.username or '').encode()
        password: bytes = (self.upstream.password or '').encode()
        writer.write(
            b'\x01' + bytes([len(username)]) + username + bytes([len(password)]) + password,
        )
        _, status = await reader.readexactly(2)
        if status != 0:
            raise RelayError('Upstream SOCKS5 proxy rejected the username or password')

    async def _request_socks5_tunnel(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        port: int,
    ):
        """
        Ask the upstream SOCKS5 proxy for a tunnel to host:port.
        """
        await self._log_in_socks5(reader=reader, writer=writer)
        address: bytes = self._generate_address(host)
        writer.write(
            bytes([SOCKS_VERSION, SOCKS_COMMAND_CONNECT, 0]) + address + struct.pack('!H', port),
        )
        _, reply, _, address_type = await reader.readexactly(4)
        await self.read_address(reader=reader, address_type=address_type)
        await reader.readexactly(2)
        if reply != SOCKS_REPLY_SUCCEEDED:
            raise RelayError(
                f'Upstream SOCKS5 proxy answered {reply} for {host}:{port}',
            )

    @staticmethod
    async def _open_connection(
        host: str | None = None,
        port: int | None = None,
        connection: socket.socket | None = None,
    ) -> StreamPair:
        """
        Open the streams of a connection to an address or of an open socket.
        """
        loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
        reader: asyncio.StreamReader = asyncio.StreamReader()
        protocol: RelayProtocol = RelayProtocol(reader)
        transport, _ = await loop.create_connection(
            lambda: protocol,
            host=host,
            port=port,
            sock=connection,
        )

        return reader, asyncio.StreamWriter(transport, protocol, reader, loop)

    async def _connect_proxy(self) -> StreamPair:
        """
        Connect to the upstream proxy by the first address of its name that answers.
        """
        if self._generate_address(self.upstream.host)[0] != SOCKS_ADDRESS_DOMAIN:
            return await self._open_connection(
                host=self.upstream.host,
                port=self.upstream.port,
            )

        addresses: list[AddrInfoType] = await asyncio.get_running_loop().getaddrinfo(
            host=self.upstream.host,
            port=self.upstream.port,
            type=socket.SOCK_STREAM,
        )
        # Workaround: asyncio alone tries the next address when the system gives up on a silent one,
        # after 75 s on macOS. uvloop, the event loop of the app, takes no 'happy_eyeballs_delay'.
        connection: socket.socket = await start_connection(
            addr_infos=addresses,
            happy_eyeballs_delay=0.25,
        )

        return await self._open_connection(connection=connection)

    @staticmethod
    def _keep_alive(connection: socket.socket):
        """
        Ask the system to probe a silent connection after 45 s, as Chrome does with its own.
        """
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # Trap: Python on Windows before build 16299, such as Windows Server 2016, has no
        # 'TCP_KEEPIDLE' in its socket module. Those probes start after 2 hours.
        if sys.platform == 'darwin':
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPALIVE, 45)
        elif hasattr(socket, 'TCP_KEEPIDLE'):
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 45)

    async def _reach_proxy(self) -> StreamPair:
        """
        Connect to the upstream proxy and keep the connection alive while a site is silent.
        """
        reader, writer = await self._connect_proxy()
        # Without probes a router forgets a quiet tunnel, and neither side hears that it is gone.
        # A proxy that has closed the connection already: macOS answers EINVAL, the first read
        # tells why.
        with contextlib.suppress(OSError):
            self._keep_alive(writer.get_extra_info('socket'))

        return reader, writer

    async def _request_udp_relay(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> tuple[str, int]:
        """
        Ask the upstream SOCKS5 proxy for a UDP relay and return its address.
        """
        await self._log_in_socks5(reader=reader, writer=writer)
        writer.write(
            bytes([SOCKS_VERSION, SOCKS_COMMAND_UDP_ASSOCIATE, 0])
            + self._generate_address('0.0.0.0')
            + struct.pack('!H', 0),
        )
        try:
            _, reply, _, address_type = await reader.readexactly(4)

        except (EOFError, ConnectionError):
            self.refuses_udp = True
            raise

        if reply != SOCKS_REPLY_SUCCEEDED:
            self.refuses_udp = True
            raise RelayError(f'Upstream SOCKS5 proxy answered {reply} for a UDP relay')

        host: str = await self.read_address(reader=reader, address_type=address_type)
        port: int = struct.unpack('!H', await reader.readexactly(2))[0]
        # A proxy behind NAT answers with '0.0.0.0' or '192.168.0.5'. abs takes the address of the
        # proxy itself then.
        if not self._is_public(host):
            host = writer.get_extra_info('peername')[0]

        return host, port

    @classmethod
    def _generate_stun_questions(cls, transaction: bytes) -> list[bytes]:
        """
        Generate the datagrams for a UDP relay that ask the STUN servers.
        """
        question: bytes = (
            struct.pack('!HH', STUN_BINDING_REQUEST, 0) + STUN_COOKIE + transaction
        )

        return [
            bytes(3) + cls._generate_address(host) + struct.pack('!H', port) + question
            for host, port in STUN_SERVERS
        ]

    @staticmethod
    def _parse_stun_ip(datagram: bytes, transaction: bytes) -> str | None:
        """
        Parse the IP that a STUN server names, None for a datagram without one.
        """
        mask: bytes = STUN_COOKIE + transaction
        attributes: bytes = datagram.partition(mask)[2]
        while len(attributes) >= 4:
            name, length = struct.unpack('!HH', attributes[:4])
            if name == STUN_MAPPED_ADDRESS:
                # The family and the port, 4 bytes, stand before the address.
                masked_ip: bytes = attributes[8:4 + length]
                packed_ip: bytes = bytes(
                    byte ^ key
                    for byte, key in zip(masked_ip, mask, strict=False)
                )
                return str(ipaddress.ip_address(packed_ip))

            # Every attribute takes a multiple of 4 bytes.
            attributes = attributes[4 + length + -length % 4:]

        return None

    async def _request_stun_ip(self, host: str, port: int) -> str | None:
        """
        Ask STUN servers through a UDP relay which IP the question came from.
        """
        transaction: bytes = os.urandom(12)
        family: socket.AddressFamily = socket.AF_INET6 if ':' in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as udp_socket:
            udp_socket.settimeout(0.0)
            udp_socket.connect((host, port))
            for _ in range(self.stun_tries):
                for question in self._generate_stun_questions(transaction):
                    udp_socket.send(question)
                try:
                    async with asyncio.timeout(self.stun_interval_s):
                        answer: bytes = await asyncio.get_running_loop().sock_recv(
                            udp_socket,
                            2048,
                        )

                except TimeoutError:
                    continue

                exit_ip: str | None = self._parse_stun_ip(
                    datagram=answer,
                    transaction=transaction,
                )
                if exit_ip:
                    return exit_ip

        return None

    async def check_udp(self):
        """
        Check if the upstream SOCKS5 proxy opens a UDP relay and which IP sites see behind it.
        """
        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await self._reach_proxy()
            host, port = await self._request_udp_relay(
                reader=reader,
                writer=writer,
            )
            self.udp_exit_ip = await self._request_stun_ip(
                host=host,
                port=port,
            )

        except (OSError, EOFError, RelayError, ValueError) as error:
            # Many SOCKS5 proxies answer only CONNECT, some close the connection at another command.
            logger.info(
                'SOCKS5 proxy does not carry UDP',
                proxy=self.upstream.masked,
                refuses_udp=self.refuses_udp,
                error=str(error),
            )

        finally:
            if writer:
                writer.close()

    async def _request_http_tunnel(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        port: int,
    ):
        """
        Ask the upstream HTTP proxy for a tunnel to host:port.
        """
        target: str = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
        writer.write(
            self._generate_connect_head(proxy=self.upstream, target=target),
        )
        head: bytes = await reader.readuntil(b'\r\n\r\n')
        status_line: str = head.split(b'\r\n', 1)[0].decode(errors='replace')
        if ' 200' not in status_line:
            raise RelayError(
                f'Upstream HTTP proxy answered "{status_line}" for {target}',
            )

    async def _open_upstream(self, host: str, port: int) -> StreamPair:
        """
        Open a tunnel through the upstream proxy of any scheme.
        """
        # Windows calls a closed port closed only after 2 s. The browser of a copy ends before that,
        # and asyncio prints 'ConnectionResetError: [WinError 10054]' for each tunnel.
        if self.upstream == CHECK_PROXY:
            raise RelayError('A copy of a profile has no network')

        target_host: str = host
        if self.resolver:
            target_host = await self.resolver.resolve(host)
        reader, writer = await self._reach_proxy()
        try:
            if self.upstream.scheme == 'socks5':
                await self._request_socks5_tunnel(
                    reader=reader,
                    writer=writer,
                    host=target_host,
                    port=port,
                )
            else:
                await self._request_http_tunnel(
                    reader=reader,
                    writer=writer,
                    host=target_host,
                    port=port,
                )

        except BaseException:
            writer.close()
            if self.resolver:
                self.resolver.forget(host)
            raise

        return reader, writer

    def _drop_late_tunnel(self, opening: asyncio.Task[StreamPair]):
        """
        Close a tunnel that its gateway has accepted after another one took its place.
        """
        self.tunnels.discard(opening)
        if not opening.cancelled() and not opening.exception():
            _, writer = opening.result()
            writer.transport.abort()

    async def _reach_site(self, host: str, port: int) -> StreamPair:
        """
        Open a tunnel, another one beside it while a gateway with many homes accepts none.
        """
        timeouts_s: tuple[float, ...] = (self.connect_timeout_s,)
        # ProxyEmpire accepts a tunnel in 0.4 s. When its home is silent it asks again after 5 s and
        # takes another home after 10 s: together the timeouts are shorter.
        if self.queue and self.reroute_after_s:
            timeouts_s = self.accept_timeouts_s
        openings: list[asyncio.Task[StreamPair]] = []
        try:
            for timeout_s in timeouts_s:
                openings.append(
                    asyncio.create_task(self._open_upstream(host=host, port=port)),
                )
                accepted, _ = await asyncio.wait(
                    openings,
                    timeout=timeout_s,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if accepted:
                    opening: asyncio.Task[StreamPair] = accepted.pop()
                    openings.remove(opening)
                    return opening.result()

            raise TimeoutError(f'No tunnel to {host}:{port} in {sum(timeouts_s):g} s')

        except BaseException:
            for opening in openings:
                opening.cancel()
            raise

        finally:
            for opening in openings:
                self.tunnels.add(opening)
                opening.add_done_callback(self._drop_late_tunnel)

    @staticmethod
    async def _read_hello(client_reader: asyncio.StreamReader) -> bytes:
        """
        Read the whole TLS ClientHello of the browser, b'GET /' of a page without TLS.
        """
        head: bytes = await client_reader.readexactly(5)
        if head[0] != TLS_HANDSHAKE:
            return head

        # b'\x16\x03\x01\x07\x5e': the type, the version and the length.
        length: int = int.from_bytes(head[3:])

        return head + await client_reader.readexactly(length)

    def _determine_deadline(self, opened_at: float) -> float:
        """
        Return the time until which a tunnel can wait for its site, infinity without a limit.
        """
        is_far: bool = (
            not self.reroute_after_s
            or self.queue.best_answer_s > self.reroute_after_s / 2
        )

        return math.inf if is_far else opened_at + self.reroute_after_s

    async def _wait_answer(
        self,
        client_reader: asyncio.StreamReader,
        upstream_reader: asyncio.StreamReader,
        deadline: float,
    ) -> bytes:
        """
        Return the first bytes of a site, none when the site or the browser closed the tunnel.
        """
        while not client_reader.at_eof():
            wait_s: float = min(self.closed_check_s, deadline - monotonic())
            try:
                async with asyncio.timeout(wait_s):
                    return await upstream_reader.read(65536)

            except TimeoutError:
                if monotonic() >= deadline:
                    raise

        return b''

    def _check_answer(self, answer: bytes, host: str):
        """
        Raise for a text in place of TLS, a gateway without a home answers with it.
        """
        if answer and answer[0] in TLS_RECORD_TYPES:
            return

        if self.on_doubt:
            self.on_doubt()
        if answer:
            # Evomi says yes to a CONNECT, then sends 'HTTP/1.1 502 Bad Gateway' in place of TLS.
            raise RelayError(f'Upstream proxy answered {answer[:60]!r} for {host}')

    async def _exchange_hello(
        self,
        client: StreamPair,
        upstream: StreamPair,
        host: str,
        port: int,
        place: TunnelPlace,
    ) -> StreamPair:
        """
        Return the tunnel through which a site has answered the first bytes of the browser.
        """
        client_reader, client_writer = client
        upstream_reader, upstream_writer = upstream
        opened_at: float = place.opened_at
        try:
            hello: bytes = await self._read_hello(client_reader)
            if hello[0] != TLS_HANDSHAKE:
                upstream_writer.write(hello)
                return upstream

            for reopened in range(self.max_reopened + 1):
                upstream_writer.write(hello)
                try:
                    answer: bytes = await self._wait_answer(
                        client_reader=client_reader,
                        upstream_reader=upstream_reader,
                        deadline=self._determine_deadline(opened_at),
                    )
                    break

                except TimeoutError:
                    upstream_writer.transport.abort()
                    # A site that never answers: a gateway that waits longer moves the session.
                    if reopened == self.max_reopened:
                        raise

                    upstream_reader, upstream_writer = await self._reach_site(
                        host=host,
                        port=port,
                    )
                    opened_at = monotonic()

            self._check_answer(answer=answer, host=host)
            place.take_answer()
            client_writer.write(answer)
            await client_writer.drain()

        except BaseException:
            upstream_writer.transport.abort()
            raise

        return upstream_reader, upstream_writer

    @staticmethod
    async def _pipe(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        place: TunnelPlace | None = None,
    ):
        """
        Copy bytes from one side to the other until either closes.
        """
        try:
            while chunk := await reader.read(65536):
                if place:
                    place.take_answer()
                writer.write(chunk)
                await writer.drain()

        except (ConnectionError, asyncio.IncompleteReadError):
            return

        finally:
            writer.close()

    async def _tunnel(
        self,
        client: StreamPair,
        host: str,
        port: int,
        place: TunnelPlace | None = None,
    ):
        """
        Open a tunnel to a site and copy its bytes until either side closes.
        """
        client_reader, client_writer = client
        try:
            upstream_reader, upstream_writer = await self._reach_site(
                host=host,
                port=port,
            )

        except (
            TimeoutError,
            OSError,
            RelayError,
            asyncio.IncompleteReadError,
        ) as error:
            # The copy of a profile check has a dead proxy on purpose, Chrome still asks through it
            # for 'www.google.com:443' and 'accounts.google.com:443' at each start.
            level: str = 'DEBUG' if self.upstream == CHECK_PROXY else 'WARNING'
            logger.log(
                level,
                'Relay failed to reach a host',
                host=host,
                port=port,
                proxy=self.upstream.masked,
                error=repr(error),
            )
            client_writer.write(self._generate_reply(SOCKS_REPLY_FAILURE))
            if self.on_doubt:
                self.on_doubt()
            return

        if place:
            place.opened_at = monotonic()
        try:
            client_writer.write(self._generate_reply(SOCKS_REPLY_SUCCEEDED))
            await client_writer.drain()
            if place and port == HTTPS_PORT:
                upstream_reader, upstream_writer = await self._exchange_hello(
                    client=client,
                    upstream=(upstream_reader, upstream_writer),
                    host=host,
                    port=port,
                    place=place,
                )
            await asyncio.gather(
                self._pipe(reader=client_reader, writer=upstream_writer),
                self._pipe(
                    reader=upstream_reader,
                    writer=client_writer,
                    place=place,
                ),
            )

        except BaseException:
            # Data that the proxy does not take keeps a closed socket open.
            upstream_writer.transport.abort()
            raise

    async def _tunnel_queued(self, client: StreamPair, host: str, port: int):
        """
        Open a tunnel when few others wait for their sites, none for a browser that has left.
        """
        client_reader, client_writer = client
        await self.queue.places.acquire()
        place: TunnelPlace = TunnelPlace(self.queue)
        asyncio.get_running_loop().call_later(
            self.answer_timeout_s,
            place.leave,
        )
        try:
            if client_reader.at_eof() or client_writer.is_closing():
                return

            await self._tunnel(client=client, host=host, port=port, place=place)

        finally:
            place.leave()

    async def _handle_client(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ):
        """
        Answer the SOCKS5 greeting of the browser and tunnel its CONNECT.
        """
        _, method_count = await client_reader.readexactly(2)
        await client_reader.readexactly(method_count)
        client_writer.write(bytes([SOCKS_VERSION, SOCKS_METHOD_NO_AUTH]))
        _, command, _, address_type = await client_reader.readexactly(4)
        host: str = await self.read_address(
            reader=client_reader,
            address_type=address_type,
        )
        port: int = struct.unpack('!H', await client_reader.readexactly(2))[0]
        if command != SOCKS_COMMAND_CONNECT:
            client_writer.write(
                self._generate_reply(SOCKS_REPLY_COMMAND_NOT_SUPPORTED),
            )
            return

        if self._is_own_computer(host):
            # Chrome without a proxy fails 'http://127.0.0.1:54321' in 1-3 ms when nothing listens
            # there: a site would tell the proxy by the time of its answer.
            client_writer.write(self._generate_reply(SOCKS_REPLY_FAILURE))
            return

        if self.allow_tunnel and not await self.allow_tunnel():
            client_writer.write(self._generate_reply(SOCKS_REPLY_FAILURE))
            return

        client: StreamPair = (client_reader, client_writer)
        if not self.queue:
            await self._tunnel(client=client, host=host, port=port)
            return

        # A slow home connection opens about five tunnels in a second: one page shows several exit
        # IPs, as ProxyEmpire gives those that wait for 2 seconds to other homes.
        await self._tunnel_queued(client=client, host=host, port=port)

    async def _serve_client(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ):
        """
        Serve one browser connection and close it.
        """
        tunnel: asyncio.Task = asyncio.current_task()
        self.tunnels.add(tunnel)
        try:
            await self._handle_client(
                client_reader=client_reader,
                client_writer=client_writer,
            )

        except (
            OSError,
            asyncio.IncompleteReadError,
            RelayError,
            # b'\xff'.decode('ascii') of a SOCKS domain: UnicodeDecodeError, a ValueError.
            ValueError,
            asyncio.CancelledError,
        ):
            return

        finally:
            self.tunnels.discard(tunnel)
            client_writer.close()

    def _accept_client(self) -> RelayProtocol:
        """
        Create the relay side of a connection that the browser opens.
        """
        return RelayProtocol(asyncio.StreamReader(), self._serve_client)

    def close_tunnels(self):
        """
        Close the open tunnels, the browser can open new ones.
        """
        for tunnel in self.tunnels:
            tunnel.cancel()

    def _raise_file_limit(self):
        """
        Raise the number of files that this process can open, a tunnel takes two of them.
        """
        if sys.platform == 'win32':
            return

        soft_limit, hard_limit = resource.getrlimit(resource.RLIMIT_NOFILE)
        # macOS gives an app from Finder 256 files, one page with ads needs more. Without a free
        # one the name of the proxy does not resolve either: 'nodename nor servname provided'.
        if soft_limit < self.file_limit:
            resource.setrlimit(
                resource.RLIMIT_NOFILE,
                (min(self.file_limit, hard_limit), hard_limit),
            )

    async def start(self) -> str:
        """
        Start listening and return the address for the browser.
        """
        self._raise_file_limit()
        self.server = await asyncio.get_running_loop().create_server(
            self._accept_client,
            host='127.0.0.1',
            port=0,
        )

        return self.server_url

    async def stop(self):
        """
        Stop listening and close the open tunnels.
        """
        if not self.server:
            return

        self.server.close()
        # A tunnel to a site that does not answer lives for 'connect_timeout_s' after the browser.
        self.close_tunnels()
        if self.tunnels:
            await asyncio.wait(self.tunnels)
        if self.resolver:
            await self.resolver.stop()
        try:
            await asyncio.wait_for(self.server.wait_closed(), 2.0)

        except TimeoutError:
            logger.warning('Relay tunnels did not close in time', proxy=self.upstream.masked)
