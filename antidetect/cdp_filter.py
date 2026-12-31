"""
Filter between a CDP client and Chrome: a page does not see that Playwright or Puppeteer drives it.

A page notices these commands, and every client sends them on its own:

- Runtime.enable makes Chrome read every object the page logs: `console.debug(error)` runs a getter
  that the page put on Error.prototype, `console.table(rows)` takes 10 ms instead of 0.02 ms, and a
  logged object is never collected;
- a script, a binding or an evaluate without a context id runs in the world of the page;
- Emulation.setFocusEmulationEnabled, setEmulatedMedia and setDeviceMetricsOverride change what the
  page measures;
- Network.setCacheDisabled comes with a route: Chrome then adds 'Pragma: no-cache' to each request;
- Fetch.failRequest with 'Aborted' is what a route of Playwright does with /favicon.ico;
- Target.setAutoAttach attaches to service workers, and an attached one never stops when idle;
- a key or a click comes before the page shows anything. In a window Chrome drops it;
- a press of the mouse without 'force' has PointerEvent.pressure 0, the one of a person 0.5.

The client gets an isolated world as the world of the page: it shares the DOM with the page and no
JavaScript objects. Without Runtime.enable Chrome still runs Page.createIsolatedWorld,
Runtime.evaluate with a context id, Runtime.addBinding with a context id and Runtime.bindingCalled,
so the filter makes the worlds of each document itself and reports them the way Runtime does.
"""
import asyncio
import json
import random
import re
import secrets
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, NamedTuple

from antidetect.constants import (
    CDP_ANSWERED_METHODS,
    CDP_CLIENT_EVENTS,
    CDP_CONTENT_LIMIT_EVENTS,
    CDP_CONTENT_LIMIT_S,
    CDP_CONTEXT_PARAMETER_BY_METHOD,
    CDP_DEFAULT_TARGET_FILTER,
    CDP_DESCRIPTOR_BY_PERMISSION,
    CDP_DOCUMENT_TARGET_TYPES,
    CDP_EARLY_BINDING_SCRIPT,
    CDP_HIDE_CARET,
    CDP_INPUT_METHODS,
    CDP_MISSING_NAME_HINT,
    CDP_MISSING_NAME_PATTERN,
    CDP_MOUSE_FORCE,
    CDP_MOUSE_FORCE_TYPES,
    CDP_NO_SCREENSHOT_TEXT,
    CDP_PAGE_WORLD,
    CDP_PAINT_LIMIT_S,
    CDP_REFUSED_METHODS,
    CDP_RESTORED_LIFECYCLE,
    CDP_SERVICE_WORKER_FILTER,
    CDP_TARGET_LIMIT_S,
    DIALOG_ANSWER_MAX_S,
    DIALOG_ANSWER_MIN_S,
    STOPPED_PRESS,
    STOPPED_PRESS_IN_ORDER,
)

CdpMessage = dict[str, Any]
AnswerHandler = Callable[[CdpMessage], None]


class CdpContext(NamedTuple):
    """
    Execution context that the client can know.
    """
    frame_id: str
    world_name: str

    @property
    def client_name(self) -> str:
        """
        Return the name in the reports to the client: Chrome gives the world of the page ''.
        """
        return '' if self.world_name == CDP_PAGE_WORLD else self.world_name


class CdpBinding(NamedTuple):
    """
    Binding of the client, in every world without a world name.
    """
    name: str
    world_name: str | None


@dataclass
class CdpSession:
    """
    State of one CDP session.
    """
    session_id: str | None
    target_type: str
    root_frame_id: str
    is_runtime_on: bool = False
    is_console_on: bool = False
    dialog_answer_at: float = 0.0
    script_worlds: set[str] = field(default_factory=lambda: {CDP_PAGE_WORLD})
    bindings: set[CdpBinding] = field(default_factory=set)
    context_by_id: dict[int, CdpContext] = field(default_factory=dict)
    parent_by_frame: dict[str, str] = field(default_factory=dict)
    document_by_frame: Counter[str] = field(default_factory=Counter)
    waiting_entries: list[CdpMessage] = field(default_factory=list)
    has_lifecycle: bool = False
    paint_timer: asyncio.TimerHandle | None = None
    held_inputs: list[CdpMessage] = field(default_factory=list)
    icon_request_ids: set[str] = field(default_factory=set)
    has_first_targets: bool = False
    waiting_targets: dict[str, CdpMessage] = field(default_factory=dict)

    @property
    def has_documents(self) -> bool:
        """
        Check whether the target has a DOM.
        """
        return self.target_type in CDP_DOCUMENT_TARGET_TYPES

    def find_page_context(self) -> int | None:
        """
        Return the context that stands in for the page in the root frame.
        """
        page_context: CdpContext = CdpContext(
            frame_id=self.root_frame_id,
            world_name=CDP_PAGE_WORLD,
        )
        for context_id, context in self.context_by_id.items():
            if context == page_context:
                return context_id

        return None

    def list_frames(self, frame_id: str) -> set[str]:
        """
        Return a frame and every frame inside it.
        """
        frame_ids: set[str] = {frame_id}
        # Chrome reports a parent before its children.
        for child_id, parent_id in self.parent_by_frame.items():
            if parent_id in frame_ids:
                frame_ids.add(child_id)

        return frame_ids


class CdpFilter:
    """
    Changes the CDP messages of one client connection, in both directions.
    """

    def __init__(
        self,
        send_to_client: Callable[[str], None],
        send_to_browser: Callable[[str], None],
    ):
        self.send_to_client: Callable[[str], None] = send_to_client
        self.send_to_browser: Callable[[str], None] = send_to_browser
        self.session_by_id: dict[str | None, CdpSession] = {
            None: CdpSession(
                session_id=None,
                target_type='browser',
                root_frame_id='',
            ),
        }
        self.command_id: int = -1_000_000
        self.answer_handler_by_id: dict[int, AnswerHandler | None] = {}
        self.client_handler_by_id: dict[tuple[str, int], AnswerHandler] = {}
        self.hidden_name_by_event: dict[str, str] = {
            event_name: secrets.token_hex(8)
            for event_name in CDP_CLIENT_EVENTS
        }
        self.command_handler_by_method: dict[
            str,
            Callable[[CdpSession, CdpMessage], None],
        ] = {
            'Browser.grantPermissions': self._grant_permissions,
            'Console.disable': self._disable_console,
            'Console.enable': self._enable_console,
            'Fetch.failRequest': self._fail_request,
            'Page.addScriptToEvaluateOnNewDocument': self._add_script,
            'Page.captureScreenshot': self._capture_screenshot,
            'Page.createIsolatedWorld': self._create_world,
            'Page.handleJavaScriptDialog': self._answer_dialog,
            'Page.setLifecycleEventsEnabled': self._enable_lifecycle,
            'Runtime.addBinding': self._add_binding,
            'Runtime.disable': self._disable_runtime,
            'Runtime.enable': self._enable_runtime,
            'Runtime.removeBinding': self._remove_binding,
            'Target.autoAttachRelated': self._attach_targets,
            'Target.setAutoAttach': self._attach_targets,
            **dict.fromkeys(CDP_ANSWERED_METHODS, self._answer),
            **dict.fromkeys(CDP_REFUSED_METHODS, self._refuse),
            **dict.fromkeys(CDP_CONTEXT_PARAMETER_BY_METHOD, self._run_script),
            **dict.fromkeys(CDP_INPUT_METHODS, self._send_input),
        }
        self.event_handler_by_method: dict[
            str,
            Callable[[CdpSession, CdpMessage, str], None],
        ] = {
            'Console.messageAdded': self._receive_console_entry,
            'Fetch.requestPaused': self._receive_paused_request,
            'Page.frameAttached': self._receive_frame_attached,
            'Page.frameDetached': self._receive_frame_detached,
            'Page.frameNavigated': self._receive_frame_navigated,
            'Page.javascriptDialogOpening': self._receive_dialog,
            'Page.lifecycleEvent': self._receive_lifecycle,
            'Target.attachedToTarget': self._receive_attached,
            'Target.detachedFromTarget': self._receive_detached,
        }

    @staticmethod
    def _generate_message(session: CdpSession, **fields: Any) -> str:
        """
        Generate the JSON of a message of a session.
        """
        if session.session_id is not None:
            fields['sessionId'] = session.session_id

        return json.dumps(fields)

    @staticmethod
    def _parse_call_frame(stack_line: str) -> dict[str, Any]:
        """
        Parse 'inner (a.js:1:35)' -> {'functionName': 'inner', 'url': 'a.js', 'lineNumber': 0, ...}.
        """
        function_name, _, place = stack_line.removesuffix(')').rpartition(' (')
        url, *position = place.rsplit(':', maxsplit=2)
        line: int = 1
        column: int = 1
        # A builtin has no position: 'Array.map (<anonymous>)'.
        if len(position) == 2 and all(part.isdecimal() for part in position):
            line, column = map(int, position)

        return {
            'functionName': function_name,
            'scriptId': '0',
            'url': url,
            'lineNumber': line - 1,
            'columnNumber': column - 1,
        }

    def _add_stack(self, exception_details: dict[str, Any]):
        """
        Add the stack of an error, which Chrome reports apart only with Runtime.enable.
        """
        # Puppeteer cuts one line per frame off 'TypeError: x\n    at inner (a.js:1:35)'.
        description: str = exception_details.get('exception', {}).get('description', '')
        _, *stack_lines = description.split('\n    at ')
        exception_details['stackTrace'] = {
            'callFrames': [
                self._parse_call_frame(stack_line)
                for stack_line in stack_lines
            ],
        }

    def _answer(self, session: CdpSession, message: CdpMessage):
        """
        Answer a command that Chrome does not get.
        """
        self.send_to_client(
            self._generate_message(session, id=message['id'], result={}),
        )

    def _answer_error(
        self,
        session: CdpSession,
        message: CdpMessage,
        error: dict[str, Any],
    ):
        """
        Answer a command with an error of CDP.
        """
        self.send_to_client(
            self._generate_message(session, id=message['id'], error=error),
        )

    def _refuse(self, session: CdpSession, message: CdpMessage):
        """
        Refuse a command that a page can see.
        """
        text: str = (
            f'{message["method"]} is off in this connection, a page could notice it: '
            'add ?raw=true to the CDP address to use it'
        )
        self._answer_error(
            session=session,
            message=message,
            error={'code': -32000, 'message': text},
        )

    def _emit(self, session: CdpSession, method: str, params: dict[str, Any]):
        """
        Send an event to the client.
        """
        self.send_to_client(
            self._generate_message(session, method=method, params=params),
        )

    def _request(
        self,
        session: CdpSession,
        method: str,
        params: dict[str, Any],
        on_answer: AnswerHandler | None = None,
    ):
        """
        Send a command of the filter to Chrome.
        """
        self.command_id -= 1
        self.answer_handler_by_id[self.command_id] = on_answer
        self.send_to_browser(
            self._generate_message(
                session,
                id=self.command_id,
                method=method,
                params=params,
            ),
        )

    def _emit_console_call(
        self,
        session: CdpSession,
        context_id: int,
        entry: dict[str, Any],
    ):
        """
        Report a console entry the way Runtime does.
        """
        call_frame: dict[str, Any] = {
            'functionName': '',
            'scriptId': '0',
            'url': entry.get('url', ''),
            'lineNumber': entry.get('line', 1) - 1,
            'columnNumber': entry.get('column', 1) - 1,
        }
        self._emit(
            session=session,
            method='Runtime.consoleAPICalled',
            params={
                'type': entry['level'],
                'args': [{'type': 'string', 'value': entry['text']}],
                'executionContextId': context_id,
                'timestamp': time.time() * 1000,
                'stackTrace': {'callFrames': [call_frame]},
            },
        )

    def _bind(self, session: CdpSession, context_id: int, binding: CdpBinding):
        """
        Add a binding to a context when it is of its world.
        """
        client_name: str = session.context_by_id[context_id].client_name
        if binding.world_name not in (None, client_name):
            return

        self._request(
            session=session,
            method='Runtime.addBinding',
            params={'name': binding.name, 'executionContextId': context_id},
        )

    def _add_context(
        self,
        session: CdpSession,
        context_id: int,
        context: CdpContext,
    ):
        """
        Give a new context its bindings and report it to the client.
        """
        if context_id in session.context_by_id:
            return

        session.context_by_id[context_id] = context
        for binding in session.bindings:
            self._bind(session=session, context_id=context_id, binding=binding)
        if not session.is_runtime_on:
            return

        is_page_world: bool = context.world_name == CDP_PAGE_WORLD
        auxiliary: dict[str, Any] = {
            'isDefault': is_page_world,
            'type': 'default' if is_page_world else 'isolated',
        }
        if session.has_documents:
            auxiliary['frameId'] = context.frame_id
        self._emit(
            session=session,
            method='Runtime.executionContextCreated',
            params={
                'context': {
                    'id': context_id,
                    'origin': '',
                    'name': context.client_name,
                    'uniqueId': f'{session.session_id}.{context_id}',
                    'auxData': auxiliary,
                },
            },
        )
        if context_id != session.find_page_context():
            return

        for entry in session.waiting_entries:
            self._emit_console_call(
                session=session,
                context_id=context_id,
                entry=entry,
            )
        session.waiting_entries.clear()

    def _receive_world(
        self,
        session: CdpSession,
        context: CdpContext,
        document: int,
        answer: CdpMessage,
    ):
        """
        Keep a new world unless its document is gone.
        """
        if 'error' in answer:
            return

        if document != session.document_by_frame[context.frame_id]:
            return

        self._add_context(
            session=session,
            context_id=answer['result']['executionContextId'],
            context=context,
        )

    def _request_world(
        self,
        session: CdpSession,
        context: CdpContext,
        on_answer: AnswerHandler,
    ):
        """
        Request a world: Chrome returns the same context for the same name in a document.
        """
        self._request(
            session=session,
            method='Page.createIsolatedWorld',
            params={
                'frameId': context.frame_id,
                'worldName': context.world_name,
                # The protocol of Chrome spells the parameter this way.
                'grantUniveralAccess': True,
            },
            on_answer=on_answer,
        )

    def _request_contexts(
        self,
        session: CdpSession,
        contexts: list[CdpContext],
    ):
        """
        Request the worlds of the current documents.
        """
        for context in contexts:
            document: int = session.document_by_frame[context.frame_id]
            self._request_world(
                session=session,
                context=context,
                on_answer=partial(
                    self._receive_world,
                    session,
                    context,
                    document,
                ),
            )

    def _request_document(self, session: CdpSession, frame_id: str):
        """
        Request every world of a new document.
        """
        contexts: list[CdpContext] = [
            CdpContext(frame_id=frame_id, world_name=world_name)
            for world_name in sorted(session.script_worlds)
        ]
        self._request_contexts(session=session, contexts=contexts)

    def _drop_document(self, session: CdpSession, frame_id: str):
        """
        Forget the contexts of a document and of the frames inside it.
        """
        frame_ids: set[str] = session.list_frames(frame_id)
        for gone_id in frame_ids:
            session.document_by_frame[gone_id] += 1
            if gone_id != frame_id:
                session.parent_by_frame.pop(gone_id)
        for context_id, context in list(session.context_by_id.items()):
            if context.frame_id not in frame_ids:
                continue

            session.context_by_id.pop(context_id)
            if not session.is_runtime_on:
                continue

            self._emit(
                session=session,
                method='Runtime.executionContextDestroyed',
                params={
                    'executionContextId': context_id,
                    'executionContextUniqueId': f'{session.session_id}.{context_id}',
                },
            )

    def _receive_worker_context(
        self,
        session: CdpSession,
        message: CdpMessage,
        answer: CdpMessage,
    ):
        """
        Report the context of a worker, objectId '8552507705991755397.1.1' -> context 1.
        """
        if 'result' in answer:
            object_id: str = answer['result']['result']['objectId']
            context: CdpContext = CdpContext(
                frame_id=session.root_frame_id,
                world_name=CDP_PAGE_WORLD,
            )
            self._add_context(
                session=session,
                context_id=int(object_id.split('.')[1]),
                context=context,
            )
        self._answer(session, message)

    def _receive_frame_tree(
        self,
        session: CdpSession,
        message: CdpMessage,
        known_contexts: list[CdpContext],
        answer: CdpMessage,
    ):
        """
        Request the worlds of every frame and answer Runtime.enable after them.
        """
        frame_trees: list[dict[str, Any]] = []
        if 'result' in answer:
            frame_trees.append(answer['result']['frameTree'])
        while frame_trees:
            frame_tree: dict[str, Any] = frame_trees.pop(0)
            frame: dict[str, Any] = frame_tree['frame']
            if frame['id'] != session.root_frame_id:
                session.parent_by_frame[frame['id']] = frame['parentId']
            self._request_document(session=session, frame_id=frame['id'])
            frame_trees += frame_tree.get('childFrames', [])
        self._request_contexts(session=session, contexts=known_contexts)
        # Chrome answers the commands of a page in their order: this answer is the last one.
        self._request(
            session=session,
            method='Page.getFrameTree',
            params={},
            on_answer=lambda _: self._answer(session, message),
        )

    def _enable_runtime(self, session: CdpSession, message: CdpMessage):
        """
        Report the worlds and the console of a target without Runtime.enable.
        """
        if session.is_runtime_on:
            self._answer(session, message)
            return

        session.is_runtime_on = True
        self._request(session=session, method='Console.enable', params={})
        if not session.has_documents:
            self._request(
                session=session,
                method='Runtime.evaluate',
                params={
                    'expression': 'this',
                    'serializationOptions': {'serialization': 'idOnly'},
                },
                on_answer=partial(
                    self._receive_worker_context,
                    session,
                    message,
                ),
            )
            return

        known_contexts: list[CdpContext] = list(session.context_by_id.values())
        session.context_by_id.clear()
        self._request(session=session, method='Page.enable', params={})
        self._request(
            session=session,
            method='Page.getFrameTree',
            params={},
            on_answer=partial(
                self._receive_frame_tree,
                session,
                message,
                known_contexts,
            ),
        )

    def _disable_runtime(self, session: CdpSession, message: CdpMessage):
        """
        Stop the reports of worlds and console entries.
        """
        session.is_runtime_on = False
        if not session.is_console_on:
            self._request(session=session, method='Console.disable', params={})
        self._answer(session, message)

    def _grant_permissions(self, session: CdpSession, message: CdpMessage):
        """
        Grant permissions one by one, the other ones stay as Chrome has them.
        """
        params: dict[str, Any] = dict(message['params'])
        commands: list[dict[str, Any]] = [
            {
                **params,
                'permission': CDP_DESCRIPTOR_BY_PERMISSION[permission_type],
                'setting': 'granted',
            }
            for permission_type in params.pop('permissions')
        ]
        # Chrome denies everything for an empty list: the client asked for it.
        if not commands:
            self.send_to_browser(json.dumps(message))
            return

        for command in commands[:-1]:
            self._request(
                session=session,
                method='Browser.setPermission',
                params=command,
            )
        message.update(method='Browser.setPermission', params=commands[-1])
        self.send_to_browser(json.dumps(message))

    def _enable_console(self, session: CdpSession, message: CdpMessage):
        """
        Pass the entries of Console on from now.
        """
        session.is_console_on = True
        self.send_to_browser(json.dumps(message))

    def _disable_console(self, session: CdpSession, message: CdpMessage):
        """
        Stop passing the entries of Console on.
        """
        session.is_console_on = False
        self._answer(session, message)

    def _clean_script(self, source: str) -> str:
        """
        Return a script of the client without its traces in the page.
        """
        source = source.replace(CDP_HIDE_CARET, 'if (false)')
        source = source.replace(STOPPED_PRESS, STOPPED_PRESS_IN_ORDER)
        for event_name, hidden_name in self.hidden_name_by_event.items():
            source = source.replace(event_name, hidden_name)

        return source

    def _add_script(self, session: CdpSession, message: CdpMessage):
        """
        Move a script for new documents out of the world of the page.
        """
        message['params']['source'] = self._clean_script(message['params']['source'])
        world_name: str = message['params'].get('worldName') or CDP_PAGE_WORLD
        message['params']['worldName'] = world_name
        session.script_worlds.add(world_name)
        self.send_to_browser(json.dumps(message))

    def _create_world(self, session: CdpSession, message: CdpMessage):
        """
        Pass Page.createIsolatedWorld on and wait for its world.
        """
        context: CdpContext = CdpContext(
            frame_id=message['params']['frameId'],
            world_name=message['params'].get('worldName', ''),
        )
        self.client_handler_by_id[session.session_id, message['id']] = partial(
            self._receive_world,
            session,
            context,
            session.document_by_frame[context.frame_id],
        )
        self.send_to_browser(json.dumps(message))

    def _add_binding(self, session: CdpSession, message: CdpMessage):
        """
        Add a binding by context ids: without one Chrome gives it to the page too.
        """
        params: dict[str, Any] = message['params']
        if not session.has_documents or 'executionContextId' in params:
            self.send_to_browser(json.dumps(message))
            return

        binding: CdpBinding = CdpBinding(
            name=params['name'],
            world_name=params.get('executionContextName'),
        )
        if binding.world_name is None and binding not in session.bindings:
            self._request(
                session=session,
                method='Page.addScriptToEvaluateOnNewDocument',
                params={
                    'source': f'({CDP_EARLY_BINDING_SCRIPT})({json.dumps(binding.name)})',
                    'worldName': CDP_PAGE_WORLD,
                },
            )
        session.bindings.add(binding)
        for context_id in session.context_by_id:
            self._bind(session=session, context_id=context_id, binding=binding)
        self._answer(session, message)

    def _remove_binding(self, session: CdpSession, message: CdpMessage):
        """
        Keep a binding out of the next documents.
        """
        binding_name: str = message['params']['name']
        session.bindings = {
            binding
            for binding in session.bindings
            if binding.name != binding_name
        }
        self.send_to_browser(json.dumps(message))

    def _run_waiting_script(
        self,
        session: CdpSession,
        message: CdpMessage,
        answer: CdpMessage,
    ):
        """
        Send a script that waited for its world.
        """
        if 'error' in answer:
            self._answer_error(
                session=session,
                message=message,
                error=answer['error'],
            )
            return

        parameter: str = CDP_CONTEXT_PARAMETER_BY_METHOD[message['method']]
        message['params'][parameter] = answer['result']['executionContextId']
        self.send_to_browser(json.dumps(message))

    def _run_script(self, session: CdpSession, message: CdpMessage):
        """
        Run a script of the client outside the world of the page.
        """
        params: dict[str, Any] = message['params']
        # Chrome turns navigator.userActivation of the page on for a script with userGesture.
        params.pop('userGesture', None)
        for source_name in ('expression', 'functionDeclaration'):
            if source_name in params:
                params[source_name] = self._clean_script(params[source_name])
        # patchright passes the script as an argument of its helper: {'value': '(function inPage…'}.
        for argument in params.get('arguments', []):
            if isinstance(argument.get('value'), str):
                argument['value'] = self._clean_script(argument['value'])
        parameter: str = CDP_CONTEXT_PARAMETER_BY_METHOD[message['method']]
        unique_id: str | None = params.pop('uniqueContextId', None)
        if unique_id is not None:
            params[parameter] = int(unique_id.rpartition('.')[2])
        has_context: bool = parameter in params or 'objectId' in params
        if has_context or not session.has_documents:
            self.send_to_browser(json.dumps(message))
            return

        context_id: int | None = None
        if session.is_runtime_on:
            context_id = session.find_page_context()
        if context_id is not None:
            params[parameter] = context_id
            self.send_to_browser(json.dumps(message))
            return

        self._request_world(
            session=session,
            context=CdpContext(
                frame_id=session.root_frame_id,
                world_name=CDP_PAGE_WORLD,
            ),
            on_answer=partial(self._run_waiting_script, session, message),
        )

    def _capture_screenshot(
        self,
        session: CdpSession,
        message: CdpMessage,
        attempts: int = 5,
    ):
        """
        Take a screenshot, again when Chrome has not drawn the new page yet.
        """
        # With 'CDPScreenshotNewSurface' of Playwright Chrome 159 answers 'Unable to capture
        # screenshot' in one of four tabs that have just loaded. Playwright waits for two frames of
        # the page first, Puppeteer does not.
        self._request(
            session=session,
            method=message['method'],
            params=message['params'],
            on_answer=partial(
                self._receive_screenshot,
                session,
                message,
                attempts,
            ),
        )

    def _receive_screenshot(
        self,
        session: CdpSession,
        message: CdpMessage,
        attempts: int,
        answer: CdpMessage,
    ):
        """
        Give the client a screenshot, ask Chrome again for a failed one.
        """
        error_text: str = answer.get('error', {}).get('message', '')
        if error_text == CDP_NO_SCREENSHOT_TEXT and attempts > 1:
            self._capture_screenshot(
                session=session,
                message=message,
                attempts=attempts - 1,
            )
            return

        self.send_to_client(json.dumps(answer | {'id': message['id']}))

    @staticmethod
    def _finish_attach(session: CdpSession, _: CdpMessage):
        """
        Remember that the client knows the targets of the page: Chrome names them before its answer.
        """
        session.has_first_targets = True

    def _attach_targets(self, session: CdpSession, message: CdpMessage):
        """
        Leave service workers out of the automatic attach.
        """
        target_filter: list[dict[str, Any]] = message['params'].get(
            'filter',
            CDP_DEFAULT_TARGET_FILTER,
        )
        message['params']['filter'] = [CDP_SERVICE_WORKER_FILTER, *target_filter]
        self.client_handler_by_id[session.session_id, message['id']] = partial(
            self._finish_attach,
            session,
        )
        self.send_to_browser(json.dumps(message))

    def _enable_lifecycle(self, session: CdpSession, message: CdpMessage):
        """
        Remember whether Chrome reports the paints of a page.
        """
        session.has_lifecycle = message['params']['enabled']
        self.send_to_browser(json.dumps(message))

    def _receive_paused_request(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Remember the request for the icon of a site.
        """
        params: dict[str, Any] = event['params']
        if params['request']['url'].endswith('/favicon.ico'):
            session.icon_request_ids.add(params['requestId'])
        self.send_to_client(text)

    def _fail_request(self, session: CdpSession, message: CdpMessage):
        """
        Stop a request, except the one for the icon that Playwright stops without the script.
        """
        request_id: str = message['params']['requestId']
        is_icon: bool = request_id in session.icon_request_ids
        session.icon_request_ids.discard(request_id)
        if is_icon and message['params'].get('errorReason') == 'Aborted':
            message['method'] = 'Fetch.continueRequest'
            message['params'] = {'requestId': request_id}
        self.send_to_browser(json.dumps(message))

    @staticmethod
    def _add_force(message: CdpMessage):
        """
        Give a button of the mouse the force that Chrome itself takes for a real one.
        """
        params: dict[str, Any] = message['params']
        if (
            message['method'] == 'Input.dispatchMouseEvent'
            and params.get('type') in CDP_MOUSE_FORCE_TYPES
            and params.get('pointerType') != 'pen'
        ):
            # Chrome gives a move without a button PointerEvent.pressure 0 with any 'force'.
            params.setdefault('force', CDP_MOUSE_FORCE)

    def _send_input(self, session: CdpSession, message: CdpMessage):
        """
        Pass input on, or keep it until the page shows something.
        """
        self._add_force(message)
        # Chrome lets the moves of the mouse through before the first paint.
        is_move: bool = message['params'].get('type') == 'mouseMoved'
        if session.paint_timer is None or (is_move and not session.held_inputs):
            self.send_to_browser(json.dumps(message))
            return

        session.held_inputs.append(message)

    def _release_input(self, session: CdpSession):
        """
        Send the input that waited for the paint of a page.
        """
        if session.paint_timer:
            session.paint_timer.cancel()
        session.paint_timer = None
        for message in session.held_inputs:
            self.send_to_browser(json.dumps(message))
        session.held_inputs.clear()

    def _hold_input(self, session: CdpSession, limit_s: float):
        """
        Keep the input from now on, at most for limit_s.
        """
        if session.paint_timer:
            session.paint_timer.cancel()
        session.paint_timer = asyncio.get_running_loop().call_later(
            limit_s,
            self._release_input,
            session,
        )

    def _receive_document(self, session: CdpSession, event: CdpMessage):
        """
        Keep the input of a new document until its paint.
        """
        url: str = event['params']['frame']['url']
        is_restored: bool = event['params'].get('type') == 'BackForwardCacheRestore'
        if not session.has_lifecycle or is_restored or url.startswith('about:'):
            self._release_input(session)
            return

        self._hold_input(session=session, limit_s=CDP_PAINT_LIMIT_S)

    def _receive_lifecycle(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Pass an event of a document on and send the input that waited for its paint.
        """
        self.send_to_client(text)
        params: dict[str, Any] = event['params']
        if session.paint_timer is None or params['frameId'] != session.root_frame_id:
            return

        if params['name'] == 'firstContentfulPaint':
            self._release_input(session)
        elif params['name'] in CDP_CONTENT_LIMIT_EVENTS:
            self._hold_input(session=session, limit_s=CDP_CONTENT_LIMIT_S)

    def _answer_dialog(self, session: CdpSession, message: CdpMessage):
        """
        Answer a dialog no faster than a person: Playwright closes confirm() in 10 ms.
        """
        asyncio.get_running_loop().call_later(
            max(0.0, session.dialog_answer_at - time.monotonic()),
            self.send_to_browser,
            json.dumps(message),
        )

    def _receive_dialog(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Set the time a person needs to answer a dialog.
        """
        read_s: float = random.uniform(DIALOG_ANSWER_MIN_S, DIALOG_ANSWER_MAX_S)
        session.dialog_answer_at = time.monotonic() + read_s
        self.send_to_client(text)

    def _receive_console_entry(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Report a console entry, or keep it until the document has its world.
        """
        if session.is_console_on:
            self.send_to_client(text)
        if not session.is_runtime_on:
            return

        entry: dict[str, Any] = event['params']['message']
        context_id: int | None = session.find_page_context()
        if context_id is None:
            session.waiting_entries.append(entry)
            return

        self._emit_console_call(
            session=session,
            context_id=context_id,
            entry=entry,
        )

    def _receive_frame_attached(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Pass a new frame on and request its worlds.
        """
        frame_id: str = event['params']['frameId']
        session.parent_by_frame[frame_id] = event['params']['parentFrameId']
        self.send_to_client(text)
        if session.is_runtime_on:
            self._request_document(session=session, frame_id=frame_id)

    def _receive_frame_detached(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Drop the worlds of a frame that is gone.
        """
        frame_id: str = event['params']['frameId']
        self._drop_document(session=session, frame_id=frame_id)
        session.parent_by_frame.pop(frame_id, None)
        self.send_to_client(text)

    def _attach_frame(self, session: CdpSession, frame_id: str, parent_id: str):
        """
        Report a frame that Chrome does not name.
        """
        session.parent_by_frame[frame_id] = parent_id
        self._emit(
            session=session,
            method='Page.frameAttached',
            params={'frameId': frame_id, 'parentFrameId': parent_id},
        )

    def _release_target(self, session: CdpSession, session_id: str):
        """
        Report a frame of another site that waited for its page.
        """
        event: CdpMessage | None = session.waiting_targets.pop(session_id, None)
        if event is None:
            return

        target: dict[str, Any] = event['params']['targetInfo']
        parent_id: str = target['parentFrameId']
        known_ids: set[str] = {session.root_frame_id, *session.parent_by_frame}
        if parent_id in known_ids and target['targetId'] not in known_ids:
            self._attach_frame(
                session=session,
                frame_id=target['targetId'],
                parent_id=parent_id,
            )
        self.send_to_client(json.dumps(event))

    def _emit_load(self, session: CdpSession, frame: dict[str, Any]):
        """
        Report a document from the back/forward cache as loaded.
        """
        for lifecycle_name in CDP_RESTORED_LIFECYCLE:
            self._emit(
                session=session,
                method='Page.lifecycleEvent',
                params={
                    'frameId': frame['id'],
                    'loaderId': frame['loaderId'],
                    'name': lifecycle_name,
                    'timestamp': time.monotonic(),
                },
            )

    def _receive_restored_tree(
        self,
        session: CdpSession,
        page_frame: dict[str, Any],
        answer: CdpMessage,
    ):
        """
        Report the frames and the load of a page from the back/forward cache.
        """
        # Chrome names only the page then and sends no load event: a client saw no frames in it, and
        # go_back() of Playwright waited for the load until the timeout.
        frame_trees: list[dict[str, Any]] = []
        if 'result' in answer:
            frame_trees += answer['result']['frameTree'].get('childFrames', [])
        while frame_trees:
            frame_tree: dict[str, Any] = frame_trees.pop(0)
            frame: dict[str, Any] = frame_tree['frame']
            frame_trees += frame_tree.get('childFrames', [])
            # Trap: Playwright closes the connection on a second Page.frameAttached for a frame, and
            # the page can have added one since then.
            if frame['id'] in session.parent_by_frame:
                continue

            self._attach_frame(
                session=session,
                frame_id=frame['id'],
                parent_id=frame['parentId'],
            )
            self._emit(
                session=session,
                method='Page.frameNavigated',
                params={'frame': frame, 'type': 'Navigation'},
            )
            if session.is_runtime_on:
                self._request_document(session=session, frame_id=frame['id'])
            self._emit_load(session=session, frame=frame)
        for session_id in list(session.waiting_targets):
            self._release_target(session=session, session_id=session_id)
        self._emit_load(session=session, frame=page_frame)

    def _receive_frame_navigated(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Replace the worlds of a frame with the worlds of its new document.
        """
        frame: dict[str, Any] = event['params']['frame']
        if 'parentId' not in frame:
            session.root_frame_id = frame['id']
            self._receive_document(session=session, event=event)
        self._drop_document(session=session, frame_id=frame['id'])
        self.send_to_client(text)
        if session.is_runtime_on:
            self._request_document(session=session, frame_id=frame['id'])
        if event['params'].get('type') == 'BackForwardCacheRestore':
            self._request(
                session=session,
                method='Page.getFrameTree',
                params={},
                on_answer=partial(self._receive_restored_tree, session, frame),
            )

    @staticmethod
    def _explain_missing_name(exception_details: dict[str, Any]):
        """
        Add to the error of a script that wants a variable of the page how to get it.
        """
        error: dict[str, Any] = exception_details.get('exception', {})
        # CDP gives a thrown text or number a value and no description.
        if 'description' not in error:
            return

        error['description'] = re.sub(
            pattern=CDP_MISSING_NAME_PATTERN,
            repl=rf'\1 {CDP_MISSING_NAME_HINT}',
            string=error['description'],
            count=1,
            flags=re.MULTILINE,
        )

    def _receive_attached(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Add a new session, the id of a page is the id of its root frame.
        """
        session_id: str = event['params']['sessionId']
        target: dict[str, Any] = event['params']['targetInfo']
        self.session_by_id[session_id] = CdpSession(
            session_id=session_id,
            target_type=target['type'],
            root_frame_id=target['targetId'],
        )
        is_restored: bool = (
            target['type'] == 'iframe'
            and session.has_lifecycle
            and session.has_first_targets
            and target['targetId'] not in session.parent_by_frame
        )
        if not is_restored:
            self.send_to_client(text)
            return

        # A new frame has its Page.frameAttached first. Chrome names one from the back/forward cache
        # before its page: Playwright and Puppeteer then drop it with the frames of the old page.
        session.waiting_targets[session_id] = event
        asyncio.get_running_loop().call_later(
            CDP_TARGET_LIMIT_S,
            self._release_target,
            session,
            session_id,
        )

    def _receive_detached(
        self,
        session: CdpSession,
        event: CdpMessage,
        text: str,
    ):
        """
        Forget a closed session.
        """
        session_id: str = event['params']['sessionId']
        gone_session: CdpSession | None = self.session_by_id.pop(
            session_id,
            None,
        )
        if gone_session and gone_session.paint_timer:
            gone_session.paint_timer.cancel()
        if session.waiting_targets.pop(session_id, None) is None:
            self.send_to_client(text)

    def receive_from_client(self, text: str):
        """
        Pass a command of the client on, change it or answer it.
        """
        message: CdpMessage = json.loads(text)
        session: CdpSession | None = self.session_by_id.get(message.get('sessionId'))
        handler: Callable[[CdpSession, CdpMessage], None] | None = (
            self.command_handler_by_method.get(message.get('method'))
        )
        if session is None or handler is None:
            self.send_to_browser(text)
            return

        message.setdefault('params', {})
        try:
            handler(session, message)

        except (AttributeError, KeyError, TypeError, ValueError):
            # Chrome refuses a command without a required parameter or with '"arguments": null', and
            # names the parameter.
            self.send_to_browser(text)

    def receive_from_browser(self, text: str):
        """
        Pass an answer or an event of Chrome on, change it or keep it.
        """
        message: CdpMessage = json.loads(text)
        message_id: int | None = message.get('id')
        if message_id in self.answer_handler_by_id:
            answer_handler: AnswerHandler | None = (
                self.answer_handler_by_id.pop(message_id)
            )
            if answer_handler is not None:
                answer_handler(message)
            return

        session_id: str | None = message.get('sessionId')
        client_handler: AnswerHandler | None = self.client_handler_by_id.pop(
            (session_id, message_id),
            None,
        )
        if client_handler is not None:
            client_handler(message)
        exception_details: dict[str, Any] | None = message.get('result', {}).get(
            'exceptionDetails',
        )
        if exception_details:
            self._add_stack(exception_details)
            self._explain_missing_name(exception_details)
            text = json.dumps(message)
        session: CdpSession | None = self.session_by_id.get(session_id)
        handler: Callable[[CdpSession, CdpMessage, str], None] | None = (
            self.event_handler_by_method.get(message.get('method'))
        )
        if session is None or handler is None:
            self.send_to_client(text)
            return

        handler(session, message, text)
