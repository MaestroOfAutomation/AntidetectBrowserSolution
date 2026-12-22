import asyncio
import base64
import ipaddress
import struct
import sys

from loguru import logger

from antidetect.constants import (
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


class SocksRelay:
    """
    SOCKS5 server on 127.0.0.1 that tunnels every CONNECT through one upstream proxy.

    Chromium cannot log in to a SOCKS5 proxy, and Playwright answers HTTP proxy auth by pausing
    every request in the Fetch domain: the browser gets this relay without a password instead.
    """

    def __init__(self, upstream: Proxy, resolver: IPv4Resolver | None = None):
        self.upstream: Proxy = upstream
        self.resolver: IPv4Resolver | None = resolver
        self.server: asyncio.Server | None = None
        self.tunnels: set[asyncio.Task] = set()
        self.connect_timeout_s: float = 30.0
        self.udp_check_timeout_s: float = 10.0
        self.file_limit: int = 10240

    @property
    def server_url(self) -> str:
        """
        Return the address the browser connects to: socks5://127.0.0.1:53211.
        """
        port: int = self.server.sockets[0].getsockname()[1]

        return f'socks5://127.0.0.1:{port}'

    @staticmethod
    def _generate_address(host: str) -> bytes:
        """
        Generate a SOCKS5 address: '1.2.3.4' -> b'\\x01\\x01\\x02\\x03\\x04'.
        """
        try:
            ip_address = ipaddress.ip_address(host)

        except ValueError:
            encoded: bytes = host.encode('idna')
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
            return (await reader.readexactly(length)).decode('idna')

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

    async def check_udp(self) -> bool:
        """
        Check if the upstream SOCKS5 proxy opens a UDP relay (UDP ASSOCIATE), which abs needs
        to send WebRTC through it. Many proxies answer only CONNECT.
        """
        if self.upstream.scheme != 'socks5':
            return False

        writer: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(self.udp_check_timeout_s):
                reader, writer = await asyncio.open_connection(
                    self.upstream.host,
                    self.upstream.port,
                )
                await self._log_in_socks5(reader=reader, writer=writer)
                writer.write(
                    bytes([SOCKS_VERSION, SOCKS_COMMAND_UDP_ASSOCIATE, 0])
                    + self._generate_address('0.0.0.0')
                    + struct.pack('!H', 0),
                )
                _, reply = await reader.readexactly(2)

        except (OSError, EOFError, TimeoutError, RelayError) as error:
            logger.info(
                'SOCKS5 proxy opens no UDP relay',
                proxy=self.upstream.masked,
                error=str(error),
            )
            return False

        finally:
            if writer:
                writer.close()

        return reply == SOCKS_REPLY_SUCCEEDED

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
        target_host: str = host
        if self.resolver:
            target_host = await self.resolver.resolve(host)
        reader, writer = await asyncio.open_connection(
            self.upstream.host,
            self.upstream.port,
        )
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

    @staticmethod
    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """
        Copy bytes from one side to the other until either closes.
        """
        try:
            while chunk := await reader.read(65536):
                writer.write(chunk)
                await writer.drain()

        except (ConnectionError, asyncio.IncompleteReadError):
            return

        finally:
            writer.close()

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

        try:
            # 'asyncio.wait_for' of Python 3.11 loses a cancel that comes with the proxy answer.
            async with asyncio.timeout(self.connect_timeout_s):
                upstream_reader, upstream_writer = await self._open_upstream(
                    host=host,
                    port=port,
                )

        except (
            TimeoutError,
            OSError,
            RelayError,
            asyncio.IncompleteReadError,
        ) as error:
            logger.warning(
                'Relay failed to reach a host',
                host=host,
                port=port,
                proxy=self.upstream.masked,
                error=repr(error),
            )
            client_writer.write(self._generate_reply(SOCKS_REPLY_FAILURE))
            return

        try:
            client_writer.write(self._generate_reply(SOCKS_REPLY_SUCCEEDED))
            await client_writer.drain()
            await asyncio.gather(
                self._pipe(reader=client_reader, writer=upstream_writer),
                self._pipe(reader=upstream_reader, writer=client_writer),
            )

        except BaseException:
            # Data that the proxy does not take keeps a closed socket open.
            upstream_writer.transport.abort()
            raise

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
            ConnectionError,
            asyncio.IncompleteReadError,
            RelayError,
            # b'xn--zz'.decode('idna') of a SOCKS domain: UnicodeDecodeError, a ValueError.
            ValueError,
            asyncio.CancelledError,
        ):
            return

        finally:
            self.tunnels.discard(tunnel)
            client_writer.close()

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
        self.server = await asyncio.start_server(self._serve_client, '127.0.0.1', 0)

        return self.server_url

    async def stop(self):
        """
        Stop listening and close the open tunnels.
        """
        if not self.server:
            return

        self.server.close()
        # A tunnel to a site that does not answer lives for 'connect_timeout_s' after the browser.
        for tunnel in self.tunnels:
            tunnel.cancel()
        if self.tunnels:
            await asyncio.wait(self.tunnels)
        if self.resolver:
            await self.resolver.stop()
        try:
            await asyncio.wait_for(self.server.wait_closed(), 2.0)

        except TimeoutError:
            logger.warning('Relay tunnels did not close in time', proxy=self.upstream.masked)
