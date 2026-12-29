import secrets
from collections.abc import Callable
from functools import partial
from http.cookies import CookieError, SimpleCookie
from typing import ClassVar
from urllib.parse import parse_qs, quote, unquote, urlsplit

from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from antidetect.constants import LOCAL_HOSTS, TOKEN_COOKIE
from antidetect.gui.api_constants import (
    API_PATH,
    FOREIGN_LINK_TEXT,
    FRAME_DESTINATIONS,
    FRAME_TEXT,
    NOT_LOCAL_TEXT,
    PROGRAM_PATHS,
    TOKEN_REQUIRED_TEXT,
)
from antidetect.gui.api_errors import ApiError
from antidetect.gui.api_structures import ErrorCode


class AccessGuard:
    """
    ASGI middleware that lets in a token, or without one only requests addressed to localhost.

    It guards websockets too: the GUI talks over socket.io and the CDP relay is a websocket.
    Checking the Host header stops DNS rebinding: a page on evil.com resolving to 127.0.0.1.
    """
    takes_cookie: ClassVar[bool] = True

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
            try:
                host: str = urlsplit(headers['origin']).hostname or ''

            except ValueError:
                return False

            return host in LOCAL_HOSTS

        # A picture or a frame sends no Origin: by its load event a site learns that the app runs.
        # fetch() of an extension with access to all sites has 'Sec-Fetch-Site: none' and no Origin,
        # as an address that a person has typed.
        is_foreign: bool = headers.get('sec-fetch-site') in ('cross-site', 'none')

        return not is_foreign or headers.get('sec-fetch-dest') == 'document'

    @classmethod
    def extract_token(
        cls,
        headers: dict[str, str],
        query: dict[str, list[str]],
        path: str,
        method: str | None,
    ) -> str:
        """
        Extract the token from the X-Token header, the token parameter or the cookie.
        """
        if headers.get('x-token'):
            return headers['x-token']

        if query.get('token'):
            return query['token'][0]

        is_api_read: bool = path.startswith(API_PATH) and method == 'GET'
        is_program: bool = path.startswith(PROGRAM_PATHS) and not is_api_read
        if is_program or not cls.takes_cookie:
            # A cookie has no port: a browser sends it to ws://127.0.0.1:8188/cdp/<name> and with
            # POST /api/profiles/<name>/reset from a page of http://127.0.0.1:3000 too.
            return ''

        try:
            cookie: SimpleCookie = SimpleCookie(headers.get('cookie', ''))

        except CookieError:
            return ''

        return unquote(cookie[TOKEN_COOKIE].value) if TOKEN_COOKIE in cookie else ''

    def is_token(self, text: str) -> bool:
        """
        Check if a request has the token.
        """
        # The header of 'clé' comes as b'cl\xe9' from requests and as b'cl\xc3\xa9' from curl.
        header_text: str = self.token.encode().decode('latin-1')

        return any(
            secrets.compare_digest(text.encode(), token.encode())
            for token in (self.token, header_text)
        )

    def find_denial(
        self,
        headers: dict[str, str],
        query: dict[str, list[str]],
        path: str,
        method: str | None,
    ) -> ApiError | None:
        """
        Check the token, or the host and the page of a request when there is no token.
        """
        # Chrome sends 'Sec-Fetch-Dest: iframe' with the cookie of the token when a page of
        # http://127.0.0.1:3000 has the app in a frame.
        if headers.get('sec-fetch-dest') in FRAME_DESTINATIONS:
            return ApiError(code=ErrorCode.NOT_LOCAL, detail=FRAME_TEXT)

        if self.token:
            token: str = self.extract_token(
                headers=headers,
                query=query,
                path=path,
                method=method,
            )
            if self.is_token(token):
                return None

            return ApiError(
                code=ErrorCode.TOKEN_REQUIRED,
                detail=TOKEN_REQUIRED_TEXT,
            )

        is_local_host: bool = self.parse_host(headers.get('host', '')) in LOCAL_HOSTS
        # A websocket has no CORS: any site could open ws://127.0.0.1:8188/cdp/<name>.
        if not is_local_host or not self.is_local_page(headers):
            return ApiError(code=ErrorCode.NOT_LOCAL, detail=NOT_LOCAL_TEXT)

        # A link of a site has no Origin, and an address of the API can start a browser.
        is_foreign_link: bool = (
            'origin' not in headers
            and headers.get('sec-fetch-site') == 'cross-site'
        )
        if is_foreign_link and path.startswith(PROGRAM_PATHS):
            return ApiError(code=ErrorCode.NOT_LOCAL, detail=FOREIGN_LINK_TEXT)

        return None

    @staticmethod
    def _generate_answer(denial: ApiError, scope: Scope) -> Response:
        """
        Generate the answer to a request without access.
        """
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
            f'{TOKEN_COOKIE}={quote(self.token)}; Path=/; HttpOnly; SameSite=Strict'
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
        denial: ApiError | None = self.find_denial(
            headers=headers,
            query=query,
            path=scope['path'],
            method=scope.get('method'),
        )
        if denial:
            answer: Response = self._generate_answer(denial=denial, scope=scope)
            await answer(scope, receive, send)
            return

        # A subclass can let in a request without a token: the cookie is only for one that has it.
        is_token_given: bool = bool(self.token) and self.is_token(
            query.get('token', [''])[0],
        )
        if self.takes_cookie and is_token_given and scope['type'] == 'http':
            send = self.with_token_cookie(send)
        await self.app(scope, receive, send)


class ChangeMarker:
    """
    ASGI middleware that redraws the open tabs after a script has changed something over the API.
    """

    def __init__(self, app: ASGIApp, on_change: Callable[[], None]):
        self.app: ASGIApp = app
        self.on_change: Callable[[], None] = on_change

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        """
        Serve a request and mark the change that it could make.
        """
        await self.app(scope, receive, send)
        is_api: bool = scope['type'] == 'http' and scope['path'].startswith(API_PATH)
        if is_api and scope['method'] != 'GET':
            self.on_change()
