from starlette.types import ASGIApp, Message, Receive, Scope, Send

from antidetect.gui.api_constants import (
    API_PATH,
    BODY_SIZE_LIMIT,
    HISTORY_BODY_SIZE_LIMIT,
    HISTORY_PATH_END,
    LARGE_BODY_TEXT,
    MCP_PATH,
)
from antidetect.gui.api_errors import ApiError
from antidetect.gui.api_structures import ErrorCode


class LargeBodyError(Exception):
    """
    Body that is longer than the API takes.
    """


class LimitedRequest:
    """
    Request whose body is counted, its own answer is dropped once the body is too long.
    """

    def __init__(self, receive: Receive, send: Send, limit: int):
        self._receive: Receive = receive
        self._send: Send = send
        self.limit: int = limit
        self.size: int = 0

    @property
    def is_too_large(self) -> bool:
        """
        Check if more has come than the API takes.
        """
        return self.size > self.limit

    async def receive(self) -> Message:
        """
        Take a part of the body.
        """
        message: Message = await self._receive()
        self.size += len(message.get('body', b''))
        if self.is_too_large:
            raise LargeBodyError

        return message

    async def send(self, message: Message):
        """
        Send a part of the answer, FastAPI turns an error inside of a body into its own 400.
        """
        if not self.is_too_large:
            await self._send(message)


class BodyLimit:
    """
    ASGI middleware that refuses a request of the API with a body that would fill the memory.
    """

    def __init__(self, app: ASGIApp):
        self.app: ASGIApp = app

    @staticmethod
    def _determine_limit(path: str) -> int:
        """
        Return how many bytes a path takes, a browsing history goes to the disk.
        """
        if path.endswith(HISTORY_PATH_END):
            return HISTORY_BODY_SIZE_LIMIT

        return BODY_SIZE_LIMIT

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        """
        Serve a request until its body is too long.
        """
        if scope['type'] != 'http' or not scope['path'].startswith((API_PATH, MCP_PATH)):
            await self.app(scope, receive, send)
            return

        limit: int = self._determine_limit(scope['path'])
        refusal: ApiError = ApiError(
            code=ErrorCode.TOO_LARGE,
            detail=LARGE_BODY_TEXT.format(limit=limit // 1_000_000),
        )
        length: bytes = dict(scope['headers']).get(b'content-length', b'')
        if length.isdigit() and int(length) > limit:
            await refusal.generate_response()(scope, receive, send)
            return

        request: LimitedRequest = LimitedRequest(
            receive=receive,
            send=send,
            limit=limit,
        )
        try:
            await self.app(scope, request.receive, request.send)

        except LargeBodyError:
            pass

        if request.is_too_large:
            await refusal.generate_response()(scope, receive, send)
