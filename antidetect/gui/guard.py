import secrets
from functools import partial
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, urlsplit

from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from antidetect.constants import LOCAL_HOSTS, TOKEN_COOKIE
from antidetect.gui.api_constants import NOT_LOCAL_TEXT, TOKEN_REQUIRED_TEXT
from antidetect.gui.api_errors import ApiError
from antidetect.gui.api_structures import ErrorCode


class AccessGuard:
    """
    ASGI middleware that lets in a token, or without one only requests addressed to localhost.

    It guards websockets too: the GUI talks over socket.io and the CDP relay is a websocket.
    Checking the Host header stops DNS rebinding: a page on evil.com resolving to 127.0.0.1.
    """

    def __init__(self, app: ASGIApp, token: str | None):
        self.app: ASGIApp = app
        self.token: str | None = token

    @staticmethod
    def parse_host(host_header: str) -> str:
        """
        Parse the host without the port: '[::1]:8188' -> '::1', 'localhost:8188' -> 'localhost'.
        """
        if host_header.startswith('['):
            return host_header[1:host_header.find(']')]

        if host_header.count(':') == 1:
            return host_header.rsplit(':', 1)[0]

        return host_header

    @staticmethod
    def is_local_page(headers: dict[str, str]) -> bool:
        """
        Check if a request comes from a page of this computer, a link or a client without a page.
        """
        if 'origin' in headers:
            host: str = urlsplit(headers['origin']).hostname or ''
            return host in LOCAL_HOSTS

        # A picture or a frame sends no Origin: by its load event a site learns that the app runs.
        is_foreign: bool = headers.get('sec-fetch-site') == 'cross-site'

        return not is_foreign or headers.get('sec-fetch-dest') == 'document'

    @staticmethod
    def extract_token(
        headers: dict[str, str],
        query: dict[str, list[str]],
    ) -> str:
        """
        Extract the token from the X-Token header, the token parameter or the cookie.
        """
        if headers.get('x-token'):
            return headers['x-token']

        if query.get('token'):
            return query['token'][0]

        try:
            cookie: SimpleCookie = SimpleCookie(headers.get('cookie', ''))

        except CookieError:
            return ''

        return cookie[TOKEN_COOKIE].value if TOKEN_COOKIE in cookie else ''

    def is_allowed(
        self,
        headers: dict[str, str],
        query: dict[str, list[str]],
    ) -> bool:
        """
        Check the token, or the host and the page of a request when there is no token.
        """
        if self.token:
            token: str = self.extract_token(headers=headers, query=query)
            return secrets.compare_digest(token.encode(), self.token.encode())

        is_local_host: bool = self.parse_host(headers.get('host', '')) in LOCAL_HOSTS

        return (
            is_local_host
            # A websocket has no CORS: any site could open ws://127.0.0.1:8188/cdp/<name>.
            and self.is_local_page(headers)
        )

    def _generate_denial(self, scope: Scope) -> Response:
        """
        Generate the answer to a request without access.
        """
        denial: ApiError = ApiError(
            code=ErrorCode.NOT_LOCAL,
            detail=NOT_LOCAL_TEXT,
        )
        if self.token:
            denial = ApiError(
                code=ErrorCode.TOKEN_REQUIRED,
                detail=TOKEN_REQUIRED_TEXT,
            )
        response: Response = denial.generate_response()
        is_program: bool = scope['type'] == 'websocket' or scope['path'].startswith('/api/')
        if is_program:
            return response

        return PlainTextResponse(denial.text, status_code=response.status_code)

    @staticmethod
    async def _send_with_cookie(message: Message, send: Send, cookie: bytes):
        """
        Send an answer message and add the token cookie to its start.
        """
        if message['type'] == 'http.response.start':
            headers: list[tuple[bytes, bytes]] = message.get('headers', [])
            message['headers'] = [*headers, (b'set-cookie', cookie)]
        await send(message)

    def with_token_cookie(self, send: Send) -> Send:
        """
        Wrap send so the answer sets the token cookie for the next requests of the browser.
        """
        cookie_text: str = (
            f'{TOKEN_COOKIE}={self.token}; Path=/; HttpOnly; SameSite=Strict'
        )

        return partial(
            self._send_with_cookie,
            send=send,
            cookie=cookie_text.encode('latin-1'),
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        """
        Serve a request with access and deny the others.
        """
        if scope['type'] not in ('http', 'websocket'):
            await self.app(scope, receive, send)
            return

        headers: dict[str, str] = {
            name.decode('latin-1').lower(): value.decode('latin-1')
            for name, value in scope['headers']
        }
        query: dict[str, list[str]] = parse_qs(scope.get('query_string', b'').decode('latin-1'))
        if not self.is_allowed(headers=headers, query=query):
            await self._generate_denial(scope)(scope, receive, send)
            return

        if self.token and scope['type'] == 'http' and query.get('token'):
            send = self.with_token_cookie(send)
        await self.app(scope, receive, send)
