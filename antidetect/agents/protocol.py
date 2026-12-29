import asyncio
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from time import monotonic

from loguru import logger
from pydantic import JsonValue

from antidetect import __version__
from antidetect.agents.constants import (
    ABILITIES_KEY,
    CLIENT_INFO_KEY,
    HANDSHAKE_VERSIONS,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    MCP_VERSIONS,
    METHOD_NOT_FOUND,
    PROMPT_CARDS,
    SERVER_ABOUT_TEXT,
    SERVER_INFO_KEY,
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    STATELESS_VERSIONS,
    TOOLS_TTL_MS,
    UNSUPPORTED_VERSION,
    VERSION_KEY,
)
from antidetect.agents.structures import PromptCard, ToolAnswer
from antidetect.agents.tools import AgentTools
from antidetect.constants import APP_TITLE
from antidetect.gui.constants import REPOSITORY_URL

Message = dict[str, JsonValue]
Handler = Callable[[Message], Awaitable[Message]]
Notify = Callable[[Message], None]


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
            'description': SERVER_ABOUT_TEXT,
            'websiteUrl': REPOSITORY_URL,
        }
        self.abilities: Message = {'tools': {}, 'prompts': {}}
        self.prompt_by_name: dict[str, PromptCard] = {
            card.name: card
            for card in PROMPT_CARDS
        }
        self.progress_interval_s: float = 5.0
        self.handler_by_method: dict[str, Handler] = {
            'initialize': self._initialize,
            'ping': self._ping,
            'server/discover': self._discover,
            'tools/list': self._list_tools,
            'tools/call': self._call_tool,
            'prompts/list': self._list_prompts,
            'prompts/get': self._get_prompt,
        }

    @staticmethod
    def find_version(message: Message) -> JsonValue:
        """
        Return the version that a newer client writes into each request, None for an older one.
        """
        meta: JsonValue = message['params'].get('_meta')

        return meta.get(VERSION_KEY) if isinstance(meta, dict) else None

    @staticmethod
    def find_client_name(message: Message) -> str:
        """
        Return how a client calls itself: 'Claude Code'.
        """
        client: JsonValue = message['params'].get('clientInfo')
        meta: JsonValue = message['params'].get('_meta')
        if not client and isinstance(meta, dict):
            client = meta.get(CLIENT_INFO_KEY)
        if not isinstance(client, dict):
            return ''

        return str(client.get('title') or client.get('name') or '')

    @staticmethod
    def parse_message(raw_message: JsonValue) -> Message:
        """
        Return a message in the form of JSON-RPC, or refuse it.
        """
        problem: str = ''
        if not isinstance(raw_message, dict):
            problem = 'A message has to be an object'
        elif not isinstance(raw_message.get('method', ''), str):
            problem = 'method has to be a text'
        elif not isinstance(raw_message.get('id', 0), (str, int)):
            problem = 'id has to be a text or a number'
        elif not isinstance(raw_message.get('params'), (dict, type(None))):
            problem = 'params has to be an object'
        if problem:
            raise McpError(code=INVALID_REQUEST, text=problem)

        # Clients send '"params": null' for a method without parameters too.
        return raw_message | {'params': raw_message.get('params') or {}}

    @staticmethod
    def is_request(message: Message) -> bool:
        """
        Check if a message waits for an answer, a notification has no id.
        """
        return 'method' in message and 'id' in message

    @staticmethod
    def find_cancelled_id(message: Message) -> JsonValue:
        """
        Return the id of the request that a message cancels.
        """
        if message.get('method') != 'notifications/cancelled':
            return None

        request_id: JsonValue = message['params'].get('requestId')

        return request_id if isinstance(request_id, (str, int)) else None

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
            'capabilities': self.abilities,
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
            'capabilities': self.abilities,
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
        if not isinstance(name, str) or name not in self.tools.card_by_name:
            names: str = ', '.join(self.tools.card_by_name)
            raise McpError(
                code=INVALID_PARAMS,
                text=f'Unknown tool: {name}. There are {names}',
            )

        if not isinstance(arguments, dict):
            raise McpError(code=INVALID_PARAMS, text='arguments has to be an object')

        answer: ToolAnswer = await self.tools.call(
            name=name,
            raw_arguments=arguments,
        )

        served: Message = {'content': answer.content, 'isError': answer.is_error}
        if answer.structured is not None:
            served['structuredContent'] = answer.structured

        return served

    async def _list_prompts(self, parameters: Message) -> Message:
        """
        Return the ready requests.
        """
        return {
            'prompts': [
                {
                    'name': card.name,
                    'title': card.title,
                    'description': card.description,
                    'arguments': [
                        {
                            'name': argument.name,
                            'description': argument.description,
                            'required': argument.is_required,
                        }
                        for argument in card.arguments
                    ],
                }
                for card in PROMPT_CARDS
            ],
        }

    async def _get_prompt(self, parameters: Message) -> Message:
        """
        Return a ready request with the words of the person.
        """
        name: JsonValue = parameters.get('name')
        card: PromptCard | None = self.prompt_by_name.get(str(name))
        if not card:
            raise McpError(code=INVALID_PARAMS, text=f'Unknown prompt: {name}')

        words: JsonValue = parameters.get('arguments')
        if not isinstance(words, dict):
            words = {}
        for argument in card.arguments:
            if argument.is_required and not words.get(argument.name):
                raise McpError(
                    code=INVALID_PARAMS,
                    text=f'{argument.name} is missing: {argument.description}',
                )

        text: str = card.text.format(**{
            argument.name: words.get(argument.name, '')
            for argument in card.arguments
        })

        return {
            'description': card.description,
            'messages': [{'role': 'user', 'content': {'type': 'text', 'text': text}}],
        }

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

    @staticmethod
    def find_progress_token(message: Message) -> JsonValue:
        """
        Return the token of a client that wants to hear how a tool goes on.
        """
        if message['method'] != 'tools/call':
            return None

        meta: JsonValue = message['params'].get('_meta')

        return meta.get('progressToken') if isinstance(meta, dict) else None

    async def _report_progress(
        self,
        token: JsonValue,
        name: str,
        notify: Notify,
    ):
        """
        Say every few seconds that a tool still works.
        """
        started_at: float = monotonic()
        while True:
            # Claude Code gives up on a server over HTTP that is silent for 5 minutes.
            await asyncio.sleep(self.progress_interval_s)
            duration_s: float = monotonic() - started_at
            notify({
                'jsonrpc': '2.0',
                'method': 'notifications/progress',
                'params': {
                    'progressToken': token,
                    'progress': round(duration_s, 3),
                    'message': f'{name}: {duration_s:.0f} s',
                },
            })

    async def _handle(
        self,
        message: Message,
        parameters: Message,
        notify: Notify | None,
    ) -> Message:
        """
        Run the method of a request, with news about it for a client that wants them.
        """
        handler: Handler = self.handler_by_method[message['method']]
        token: JsonValue = self.find_progress_token(message)
        if token is None or not notify:
            return await handler(parameters)

        reporter: asyncio.Task[None] = asyncio.create_task(
            self._report_progress(
                token=token,
                name=str(parameters.get('name')),
                notify=notify,
            ),
        )
        try:
            return await handler(parameters)

        finally:
            reporter.cancel()

    async def _serve(self, message: Message, notify: Notify | None) -> Message:
        """
        Return the result of a request.
        """
        parameters: Message = message['params']
        method: JsonValue = message['method']
        is_stateless: bool = self.is_stateless(message)
        self.tools.agent_name = (
            self.find_client_name(message)
            or self.tools.agent_name
        )
        if is_stateless:
            self._check_stateless(message)
        if method not in self.handler_by_method:
            raise McpError(
                code=METHOD_NOT_FOUND,
                text=f'Unknown method: {method}',
                status=HTTPStatus.NOT_FOUND if is_stateless else HTTPStatus.OK,
            )

        answer: Message = await self._handle(
            message=message,
            parameters=parameters,
            notify=notify,
        )
        if not is_stateless:
            return answer

        if method not in ('tools/call', 'prompts/get'):
            answer |= {'ttlMs': TOOLS_TTL_MS, 'cacheScope': 'public'}

        return {
            'resultType': 'complete',
            **answer,
            '_meta': {SERVER_INFO_KEY: self.server_info},
        }

    async def answer(
        self,
        message: Message,
        notify: Notify | None = None,
    ) -> tuple[Message, HTTPStatus]:
        """
        Answer a request and return the HTTP status that goes with it.
        """
        try:
            served: Message = await self._serve(message=message, notify=notify)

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
