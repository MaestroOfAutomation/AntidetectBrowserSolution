import asyncio
import base64
import binascii
import json
import secrets
from collections.abc import AsyncIterator
from functools import partial
from http import HTTPStatus

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import JsonValue

from antidetect.agents.app_client import AppClient
from antidetect.agents.constants import (
    AGENT_HEADER,
    HEADER_MISMATCH,
    INVALID_REQUEST,
    MCP_VERSIONS,
    PARSE_ERROR,
    SESSION_HEADER,
    SILENT_VERSION,
)
from antidetect.agents.protocol import McpError, McpServer, Message
from antidetect.agents.tools import AgentTools
from antidetect.gui.api_constants import (
    API_METHODS,
    MCP_PATH,
    NO_STORE_HEADERS,
)

RequestKey = tuple[str, JsonValue]


class MessageResponse(JSONResponse):
    """
    JSON answer that repeats also half of an emoji: '\\ud83d'.
    """

    def render(self, content: Message | list[Message]) -> bytes:
        """
        Return the bytes of messages.
        """
        return json.dumps(content).encode()


class McpRoutes:
    """
    MCP over HTTP at /mcp, each message gets a JSON answer or events that end with one.
    """

    def __init__(self):
        self.task_by_request: dict[RequestKey, asyncio.Task[None]] = {}
        self.name_by_session: dict[str, str] = {}
        self.session_limit: int = 200

    @staticmethod
    def _generate_client(request: Request) -> AppClient:
        """
        Generate a client of this app with the access of the caller.
        """
        host, port = request.scope['server']
        if ':' in host:
            host = f'[{host}]'

        return AppClient(
            address=f'http://{host}:{port}',
            token=request.headers.get('x-token') or request.query_params.get('token', ''),
            host=request.headers['host'],
            agent_key=request.headers.get(AGENT_HEADER, ''),
        )

    @staticmethod
    def _decode_header(text: str) -> str:
        """
        Decode the header of a name that is not ASCII: '=?base64?0J/RgNC+?=' -> 'Про'.
        """
        if not text.startswith('=?base64?') or not text.endswith('?='):
            return text

        try:
            return base64.b64decode(text[9:-2], validate=True).decode()

        except (binascii.Error, UnicodeDecodeError):
            return text

    def _check_headers(self, request: Request, message: Message):
        """
        Refuse a message whose headers say something else than its body.
        """
        version: str | None = request.headers.get('mcp-protocol-version')
        if not McpServer.is_stateless(message):
            if version not in (None, *MCP_VERSIONS):
                raise McpError(
                    code=INVALID_REQUEST,
                    text=f'Unknown MCP-Protocol-Version. Known: {", ".join(MCP_VERSIONS)}',
                )

            return

        named_version: JsonValue = McpServer.find_version(message)
        if named_version is None:
            # The server says itself what the message lacks.
            return

        value_by_header: dict[str, JsonValue] = {
            'MCP-Protocol-Version': named_version,
            'Mcp-Method': message['method'],
        }
        if message['method'] in ('tools/call', 'prompts/get'):
            value_by_header['Mcp-Name'] = message['params'].get('name')
        for header, value in value_by_header.items():
            if self._decode_header(request.headers.get(header, '')) != value:
                raise McpError(
                    code=HEADER_MISMATCH,
                    text=f'The header {header} does not say what the message says',
                )

    def _cancel(self, request: Request, message: Message):
        """
        Stop a tool that a client with a handshake has cancelled.
        """
        task: asyncio.Task[None] | None = self.task_by_request.get((
            request.headers.get(SESSION_HEADER, ''),
            McpServer.find_cancelled_id(message),
        ))
        if task:
            task.cancel()

    async def _answer_part(
        self,
        server: McpServer,
        request: Request,
        raw_message: JsonValue,
    ) -> Message | None:
        """
        Answer a message out of several, nothing to one that is no request.
        """
        try:
            message: Message = server.parse_message(raw_message)
            if not server.is_request(message):
                return None

            self._check_headers(request=request, message=message)

        except McpError as error:
            return error.generate_answer(None)

        answer, _ = await server.answer(message)

        return answer

    @staticmethod
    async def _put_answer(
        server: McpServer,
        message: Message,
        parts: asyncio.Queue[Message | None],
    ):
        """
        Put the news about a tool and its answer in line, None at the end.
        """
        try:
            answer, _ = await server.answer(
                message=message,
                notify=parts.put_nowait,
            )
            parts.put_nowait(answer)

        finally:
            parts.put_nowait(None)

    async def _generate_events(
        self,
        server: McpServer,
        request: Request,
        message: Message,
    ) -> AsyncIterator[str]:
        """
        Generate the events of an answer, a client that closes them cancels its request.
        """
        parts: asyncio.Queue[Message | None] = asyncio.Queue()
        task: asyncio.Task[None] = asyncio.create_task(
            self._put_answer(server=server, message=message, parts=parts),
        )
        # A client of '2026-07-28' has no session, it closes the events to cancel.
        request_key: RequestKey = (
            request.headers.get(SESSION_HEADER, ''),
            message['id'],
        )
        self.task_by_request[request_key] = task
        try:
            while (part := await parts.get()) is not None:
                yield f'event: message\ndata: {json.dumps(part)}\n\n'

        finally:
            task.cancel()
            if self.task_by_request.get(request_key) is task:
                del self.task_by_request[request_key]

    def _open_session(self, server: McpServer) -> dict[str, str]:
        """
        Generate the header of a new session and remember who has opened it.
        """
        session_id: str = secrets.token_hex(16)
        self.name_by_session[session_id] = server.tools.agent_name
        if len(self.name_by_session) > self.session_limit:
            del self.name_by_session[next(iter(self.name_by_session))]

        return {SESSION_HEADER: session_id}

    async def _serve_message(
        self,
        server: McpServer,
        request: Request,
        raw_message: JsonValue,
    ) -> Response:
        """
        Serve one message with JSON, or with events for a client that wants news.
        """
        message_id: JsonValue = None
        try:
            message: Message = server.parse_message(raw_message)
            if not server.is_request(message):
                self._cancel(request=request, message=message)
                return Response(status_code=HTTPStatus.ACCEPTED)

            message_id = message['id']
            self._check_headers(request=request, message=message)

        except McpError as error:
            return MessageResponse(
                content=error.generate_answer(message_id),
                status_code=error.status,
            )

        takes_events: bool = 'text/event-stream' in request.headers.get('accept', '')
        if takes_events and server.find_progress_token(message) is not None:
            return StreamingResponse(
                self._generate_events(
                    server=server,
                    request=request,
                    message=message,
                ),
                media_type='text/event-stream',
                headers={'X-Accel-Buffering': 'no', **NO_STORE_HEADERS},
            )

        answer, status = await server.answer(message)
        headers: dict[str, str] = {}
        if message['method'] == 'initialize':
            headers = self._open_session(server)

        return MessageResponse(
            content=answer,
            status_code=status,
            headers=headers,
        )

    async def serve(self, request: Request) -> Response:
        """
        Serve the messages of an agent.
        """
        if request.method != 'POST':
            return Response(
                status_code=HTTPStatus.METHOD_NOT_ALLOWED,
                headers={'Allow': 'POST'},
            )

        # A page of http://localhost:3000 sends 'text/plain' without asking the app first.
        content_type: str = request.headers.get('content-type', '')
        if content_type.partition(';')[0].strip().lower() != 'application/json':
            return Response(status_code=HTTPStatus.UNSUPPORTED_MEDIA_TYPE)

        try:
            body: JsonValue = await request.json()

        except (RecursionError, ValueError):
            refusal: McpError = McpError(code=PARSE_ERROR, text='The body is not JSON')
            return MessageResponse(
                content=refusal.generate_answer(None),
                status_code=refusal.status,
            )

        tools: AgentTools = AgentTools(
            generate_client=partial(self._generate_client, request),
        )
        tools.agent_name = self.name_by_session.get(
            request.headers.get(SESSION_HEADER, ''),
            '',
        )
        server: McpServer = McpServer(tools)
        version: str = request.headers.get('mcp-protocol-version', SILENT_VERSION)
        if not isinstance(body, list) or not body or version != SILENT_VERSION:
            return await self._serve_message(
                server=server,
                request=request,
                raw_message=body,
            )

        answers: list[Message | None] = [
            await self._answer_part(
                server=server,
                request=request,
                raw_message=raw_message,
            )
            for raw_message in body
        ]
        if not any(answers):
            return Response(status_code=HTTPStatus.ACCEPTED)

        return MessageResponse(content=list(filter(None, answers)))

    def register(self, app: FastAPI):
        """
        Add the address to the app.
        """
        app.add_api_route(
            MCP_PATH,
            self.serve,
            methods=list(API_METHODS),
            include_in_schema=False,
        )
