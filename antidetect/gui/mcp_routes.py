import base64
import binascii
from functools import partial
from http import HTTPStatus

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import JsonValue

from antidetect.agents.app_client import AppClient
from antidetect.agents.constants import (
    HEADER_MISMATCH,
    INVALID_REQUEST,
    MCP_VERSIONS,
    PARSE_ERROR,
    SILENT_VERSION,
)
from antidetect.agents.protocol import McpError, McpServer, Message
from antidetect.agents.tools import AgentTools
from antidetect.gui.api_constants import API_METHODS, MCP_PATH


class McpRoutes:
    """
    MCP over HTTP at /mcp without sessions, each message gets a JSON answer.
    """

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
        if message['method'] == 'tools/call':
            value_by_header['Mcp-Name'] = message['params'].get('name')
        for header, value in value_by_header.items():
            if self._decode_header(request.headers.get(header, '')) != value:
                raise McpError(
                    code=HEADER_MISMATCH,
                    text=f'The header {header} does not say what the message says',
                )

    async def _answer(
        self,
        server: McpServer,
        request: Request,
        message: JsonValue,
    ) -> tuple[Message | None, HTTPStatus]:
        """
        Answer a message, nothing to one that is no request.
        """
        if not isinstance(message, dict):
            refusal: McpError = McpError(
                code=INVALID_REQUEST,
                text='A message has to be an object',
            )
            return refusal.generate_answer(None), refusal.status

        if not server.is_request(message):
            return None, HTTPStatus.ACCEPTED

        try:
            self._check_headers(request=request, message=message)

        except McpError as error:
            return error.generate_answer(message['id']), error.status

        return await server.answer(message)

    async def serve(self, request: Request) -> Response:
        """
        Serve a message of an agent.
        """
        if request.method != 'POST':
            return Response(
                status_code=HTTPStatus.METHOD_NOT_ALLOWED,
                headers={'Allow': 'POST'},
            )

        try:
            body: JsonValue = await request.json()

        except (RecursionError, ValueError):
            refusal: McpError = McpError(code=PARSE_ERROR, text='The body is not JSON')
            return JSONResponse(
                content=refusal.generate_answer(None),
                status_code=refusal.status,
            )

        server: McpServer = McpServer(
            AgentTools(generate_client=partial(self._generate_client, request)),
        )
        version: str = request.headers.get('mcp-protocol-version', SILENT_VERSION)
        if isinstance(body, list) and body and version == SILENT_VERSION:
            answers: list[Message] = [
                answer
                for message in body
                if (answer := (await self._answer(
                    server=server,
                    request=request,
                    message=message,
                ))[0])
            ]
            if not answers:
                return Response(status_code=HTTPStatus.ACCEPTED)

            return JSONResponse(content=answers)

        answer, status = await self._answer(
            server=server,
            request=request,
            message=body,
        )
        if not answer:
            return Response(status_code=status)

        return JSONResponse(content=answer, status_code=status)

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
