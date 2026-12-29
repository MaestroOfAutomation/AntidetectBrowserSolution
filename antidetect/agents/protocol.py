from collections.abc import Awaitable, Callable
from http import HTTPStatus

from loguru import logger
from pydantic import JsonValue

from antidetect import __version__
from antidetect.agents.constants import (
    ABILITIES_KEY,
    HANDSHAKE_VERSIONS,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCP_VERSIONS,
    METHOD_NOT_FOUND,
    SERVER_INFO_KEY,
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    STATELESS_VERSIONS,
    TOOLS_TTL_MS,
    UNSUPPORTED_VERSION,
    VERSION_KEY,
)
from antidetect.agents.structures import ToolAnswer
from antidetect.agents.tools import AgentTools
from antidetect.constants import APP_TITLE

Message = dict[str, JsonValue]
Handler = Callable[[Message], Awaitable[Message]]


class McpError(Exception):
    """
    Refusal of a message with its number and the HTTP status that goes with it.
    """

    def __init__(
        self,
        code: int,
        text: str,
        details: JsonValue = None,
        status: HTTPStatus = HTTPStatus.BAD_REQUEST,
    ):
        super().__init__(text)
        self.code: int = code
        self.details: JsonValue = details
        self.status: HTTPStatus = status

    def generate_answer(self, message_id: JsonValue) -> Message:
        """
        Generate the answer with the refusal.
        """
        error: Message = {'code': self.code, 'message': str(self)}
        if self.details is not None:
            error['data'] = self.details

        return {'jsonrpc': '2.0', 'id': message_id, 'error': error}


class McpServer:
    """
    MCP server with the tools of the app for older and newer clients.
    """

    def __init__(self, tools: AgentTools):
        self.tools: AgentTools = tools
        self.server_info: Message = {
            'name': SERVER_NAME,
            'title': APP_TITLE,
            'version': __version__,
        }
        self.handler_by_method: dict[str, Handler] = {
            'initialize': self._initialize,
            'ping': self._ping,
            'server/discover': self._discover,
            'tools/list': self._list_tools,
            'tools/call': self._call_tool,
        }

    @staticmethod
    def find_version(message: Message) -> JsonValue:
        """
        Return the version that a newer client writes into each request, None for an older one.
        """
        parameters: JsonValue = message.get('params')
        meta: JsonValue = parameters.get('_meta') if isinstance(parameters, dict) else None

        return meta.get(VERSION_KEY) if isinstance(meta, dict) else None

    @staticmethod
    def is_request(message: JsonValue) -> bool:
        """
        Check if a message waits for an answer, a notification has no id.
        """
        return isinstance(message, dict) and 'method' in message and 'id' in message

    @staticmethod
    def is_stateless(message: Message) -> bool:
        """
        Check if a request comes from a newer client, which never says 'initialize'.
        """
        return (
            message['method'] == 'server/discover'
            or McpServer.find_version(message) is not None
        )

    async def _initialize(self, parameters: Message) -> Message:
        """
        Agree on the version with an older client.
        """
        version: JsonValue = parameters.get('protocolVersion')

        return {
            'protocolVersion': version if version in HANDSHAKE_VERSIONS else HANDSHAKE_VERSIONS[0],
            'capabilities': {'tools': {}},
            'serverInfo': self.server_info,
            'instructions': SERVER_INSTRUCTIONS,
        }

    async def _ping(self, parameters: Message) -> Message:
        """
        Answer that the server is there.
        """
        return {}

    async def _discover(self, parameters: Message) -> Message:
        """
        Return what the server can do to a newer client.
        """
        return {
            'supportedVersions': list(MCP_VERSIONS),
            'capabilities': {'tools': {}},
            'instructions': SERVER_INSTRUCTIONS,
        }

    async def _list_tools(self, parameters: Message) -> Message:
        """
        Return the tools, always in the same order.
        """
        return {'tools': self.tools.generate_schemas()}

    async def _call_tool(self, parameters: Message) -> Message:
        """
        Run a tool, what it refuses is an answer that the agent reads.
        """
        name: JsonValue = parameters.get('name')
        # Clients of tools without arguments send '"arguments": null' too.
        arguments: JsonValue = parameters.get('arguments')
        if arguments is None:
            arguments = {}
        if name not in self.tools.card_by_name:
            raise McpError(code=INVALID_PARAMS, text=f'Unknown tool: {name}')

        if not isinstance(arguments, dict):
            raise McpError(code=INVALID_PARAMS, text='arguments has to be an object')

        answer: ToolAnswer = await self.tools.call(
            name=name,
            raw_arguments=arguments,
        )

        return {'content': answer.content, 'isError': answer.is_error}

    def _check_stateless(self, message: Message):
        """
        Refuse a request of a newer client without its version or with an unknown one.
        """
        version: JsonValue = self.find_version(message)
        if version is None or ABILITIES_KEY not in message['params']['_meta']:
            raise McpError(
                code=INVALID_PARAMS,
                text=f'_meta needs {VERSION_KEY} and {ABILITIES_KEY}',
            )

        if version not in STATELESS_VERSIONS:
            raise McpError(
                code=UNSUPPORTED_VERSION,
                text='Unsupported protocol version',
                details={'supported': list(MCP_VERSIONS), 'requested': version},
            )

    async def _serve(self, message: Message) -> Message:
        """
        Return the result of a request.
        """
        # Clients send '"params": null' for a method without parameters too.
        parameters: JsonValue = message.get('params')
        if parameters is None:
            parameters = {}
        if not isinstance(parameters, dict):
            raise McpError(code=INVALID_REQUEST, text='params has to be an object')

        method: JsonValue = message['method']
        is_stateless: bool = self.is_stateless(message)
        if is_stateless:
            self._check_stateless(message)
        if method not in self.handler_by_method:
            raise McpError(
                code=METHOD_NOT_FOUND,
                text=f'Unknown method: {method}',
                status=HTTPStatus.NOT_FOUND if is_stateless else HTTPStatus.OK,
            )

        answer: Message = await self.handler_by_method[method](parameters)
        if not is_stateless:
            return answer

        if method != 'tools/call':
            answer |= {'ttlMs': TOOLS_TTL_MS, 'cacheScope': 'public'}

        return {
            'resultType': 'complete',
            **answer,
            '_meta': {SERVER_INFO_KEY: self.server_info},
        }

    async def answer(self, message: Message) -> tuple[Message, HTTPStatus]:
        """
        Answer a request and return the HTTP status that goes with it.
        """
        try:
            served: Message = await self._serve(message)

        except McpError as error:
            return error.generate_answer(message['id']), error.status

        except Exception:
            logger.exception('Failed to answer an agent', method=message['method'])
            refusal: McpError = McpError(
                code=INTERNAL_ERROR,
                text='The app has failed, its log tells why',
            )
            return refusal.generate_answer(message['id']), HTTPStatus.INTERNAL_SERVER_ERROR

        return {'jsonrpc': '2.0', 'id': message['id'], 'result': served}, HTTPStatus.OK
