import asyncio
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from patchright._impl._driver import compute_driver_executable

from antidetect import cdp_filter
from antidetect.cdp_filter import CdpFilter
from antidetect.constants import (
    CDP_ANSWERED_METHODS,
    CDP_CLIENT_EVENTS,
    CDP_EARLY_BINDING_SCRIPT,
    CDP_PAGE_WORLD,
    CDP_REFUSED_METHODS,
)
from antidetect.driver import BUNDLE

SESSION = '91CD1C443C49461420391A118D76830D'
WORKER_SESSION = 'DE183D68A646862B0926F75CC2275ADF'
ROOT = 'C9DC8B83FBB35AC8DBA819F3122AC725'
CHILD = '81255C5B9E6B4D0DA7A5FA0F4AD1B1E2'
UTILITY = '__playwright_utility_world_page@1'


class FakeChrome:
    """Chrome по записанным ответам: мир с тем же именем в том же документе — тот же контекст."""

    def __init__(self):
        self.client: list[dict[str, Any]] = []
        self.browser: list[dict[str, Any]] = []
        self.answered: int = 0
        self.message_id: int = 0
        self.contexts: dict[tuple[str, str, int], int] = {}
        self.documents: dict[str, int] = {ROOT: 0}
        self.child_frames: list[dict[str, Any]] = []
        self.filter: CdpFilter = CdpFilter(
            send_to_client=lambda text: self.client.append(json.loads(text)),
            send_to_browser=lambda text: self.browser.append(json.loads(text)),
        )

    def generate_result(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == 'Page.getFrameTree':
            frame_tree = {'frame': {'id': ROOT, 'url': 'about:blank'}, 'childFrames': self.child_frames}
            return {'frameTree': frame_tree}

        if method == 'Page.createIsolatedWorld':
            key = (params['frameId'], params['worldName'], self.documents.get(params['frameId'], 0))
            return {'executionContextId': self.contexts.setdefault(key, len(self.contexts) + 4)}

        if method == 'Runtime.evaluate':
            return {'result': {'type': 'object', 'objectId': '8552507705991755397.1.1'}}

        return {}

    def answer(self):
        while self.answered < len(self.browser):
            command = self.browser[self.answered]
            self.answered += 1
            result = self.generate_result(command['method'], command.get('params', {}))
            self.filter.receive_from_browser(json.dumps(
                {'id': command['id'], 'result': result, 'sessionId': command.get('sessionId')},
            ))

    def attach(self, session_id: str = SESSION, target_type: str = 'page'):
        info = {'targetId': ROOT, 'type': target_type, 'title': '', 'url': '', 'attached': True}
        params = {'sessionId': session_id, 'targetInfo': info, 'waitingForDebugger': True}
        self.filter.receive_from_browser(json.dumps({'method': 'Target.attachedToTarget', 'params': params}))

    def send(self, method: str, params: dict[str, Any] | None = None, session_id: str = SESSION) -> int:
        """Команда клиента, вслед за ней Chrome отвечает на всё, что до него дошло."""
        self.message_id += 1
        self.filter.receive_from_client(json.dumps(
            {'id': self.message_id, 'method': method, 'params': params or {}, 'sessionId': session_id},
        ))
        self.answer()

        return self.message_id

    def emit(self, method: str, params: dict[str, Any], session_id: str = SESSION):
        self.filter.receive_from_browser(json.dumps({'method': method, 'params': params, 'sessionId': session_id}))
        self.answer()

    def navigate(self, frame_id: str = ROOT, navigation_type: str = 'Navigation'):
        self.documents[frame_id] = self.documents.get(frame_id, 0) + 1
        frame = {'id': frame_id, 'loaderId': '34F36A5788C04685D802DA54A64A3111', 'url': 'http://127.0.0.1/'}
        if frame_id != ROOT:
            frame['parentId'] = ROOT
        self.emit('Page.frameNavigated', {'frame': frame, 'type': navigation_type})

    def list_sent(self, method: str) -> list[dict[str, Any]]:
        """Параметры команд, которые дошли до Chrome."""
        return [message['params'] for message in self.browser if message['method'] == method]

    def list_events(self, method: str) -> list[dict[str, Any]]:
        """Параметры событий, которые получил клиент."""
        return [message['params'] for message in self.client if message.get('method') == method]

    def find_answer(self, message_id: int) -> dict[str, Any]:
        return next(message for message in self.client if message.get('id') == message_id)

    def list_worlds(self) -> list[tuple[str, str]]:
        """Имена и кадры контекстов, о которых клиент знает сейчас."""
        gone = {event['executionContextId'] for event in self.list_events('Runtime.executionContextDestroyed')}
        contexts = [event['context'] for event in self.list_events('Runtime.executionContextCreated')]

        return [
            (context['name'], context['auxData']['frameId'])
            for context in contexts
            if context['id'] not in gone
        ]


@pytest.fixture
def chrome() -> FakeChrome:
    """Клиент, подключённый к одной странице."""
    fake = FakeChrome()
    fake.attach()

    return fake


def test_runtime_enable_stays_off(chrome: FakeChrome):
    """Runtime.enable до Chrome не доходит, клиент получает контекст страницы и потом ответ."""
    message_id = chrome.send('Runtime.enable')
    assert chrome.list_sent('Runtime.enable') == []
    context = chrome.list_events('Runtime.executionContextCreated')[0]['context']
    assert context['auxData'] == {'isDefault': True, 'type': 'default', 'frameId': ROOT}
    assert context['name'] == ''
    assert chrome.client[-1] == {'id': message_id, 'result': {}, 'sessionId': SESSION}


def test_worlds_follow_navigation(chrome: FakeChrome):
    """В новом документе и в новом кадре у клиента снова мир страницы и свой мир, старые закрыты."""
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': '', 'worldName': UTILITY})
    chrome.send('Runtime.enable')
    assert sorted(chrome.list_worlds()) == [('', ROOT), (UTILITY, ROOT)]
    chrome.navigate()
    chrome.emit('Page.frameAttached', {'frameId': CHILD, 'parentFrameId': ROOT})
    chrome.navigate(frame_id=CHILD)
    assert sorted(chrome.list_worlds()) == [('', CHILD), ('', ROOT), (UTILITY, CHILD), (UTILITY, ROOT)]
    chrome.navigate()
    assert sorted(chrome.list_worlds()) == [('', ROOT), (UTILITY, ROOT)]


def test_late_world_of_old_document_dropped(chrome: FakeChrome):
    """Ответ о мире, пришедший после перехода, к новому документу не относится."""
    chrome.send('Runtime.enable')
    chrome.filter.receive_from_client(json.dumps({
        'id': 90, 'method': 'Page.createIsolatedWorld', 'params': {'frameId': ROOT, 'worldName': 'own'}, 'sessionId': SESSION,
    }))
    chrome.answered = len(chrome.browser)
    chrome.navigate()
    chrome.filter.receive_from_browser(json.dumps({'id': 90, 'result': {'executionContextId': 77}, 'sessionId': SESSION}))
    assert chrome.list_worlds() == [('', ROOT)]
    assert chrome.find_answer(90)['result'] == {'executionContextId': 77}


def test_world_reported_before_its_answer(chrome: FakeChrome):
    """Созданный клиентом мир приходит событием раньше ответа, как у Runtime."""
    chrome.send('Runtime.enable')
    message_id = chrome.send('Page.createIsolatedWorld', {'frameId': ROOT, 'worldName': 'own'})
    assert chrome.client[-1]['id'] == message_id
    assert chrome.client[-2]['params']['context']['name'] == 'own'


def test_binding_skips_page_and_survives_navigation(chrome: FakeChrome):
    """Привязка идёт в миры клиента по id: без id её получила бы страница."""
    chrome.send('Runtime.enable')
    chrome.send('Runtime.addBinding', {'name': '__playwright__binding__'})
    chrome.navigate()
    sent = chrome.list_sent('Runtime.addBinding')
    assert [params['name'] for params in sent] == ['__playwright__binding__'] * 2
    assert [params['executionContextId'] for params in sent] == list(chrome.contexts.values())
    chrome.send('Runtime.removeBinding', {'name': '__playwright__binding__'})
    chrome.navigate()
    assert len(chrome.list_sent('Runtime.addBinding')) == 2


def test_binding_has_place_in_new_document(chrome: FakeChrome):
    """Скрипт, который держит место привязки, уходит один раз и только в мир клиента."""
    for _ in range(2):
        chrome.send('Runtime.addBinding', {'name': '__playwright__binding__'})
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': 'window.a = 1'})
    early, own = chrome.list_sent('Page.addScriptToEvaluateOnNewDocument')
    assert early == {
        'source': f'({CDP_EARLY_BINDING_SCRIPT})("__playwright__binding__")',
        'worldName': CDP_PAGE_WORLD,
    }
    assert own['source'] == 'window.a = 1'


@pytest.mark.parametrize('client', [
    'const call = text => report(text);',
    'const first = report; const call = text => first(text);',
    'const first = report; report = text => first(text); const call = text => report(text);',
], ids=['Playwright и Puppeteer', 'Playwright 1.52', 'Patchright'])
def test_early_call_reaches_binding(client: str):
    """Вызов из первого скрипта документа доходит до привязки, которую Chrome добавил позже."""
    script = f"""
        ({CDP_EARLY_BINDING_SCRIPT})('report');
        {client}
        call('early');
        const calls = [];
        report = ((...payloads) => calls.push(payloads)).bind(null);
        queueMicrotask(() => {{ call('late'); console.log(JSON.stringify(calls)); }});
    """
    node, _ = compute_driver_executable()
    completed = subprocess.run([node, '--eval', script], capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(completed.stdout) == [['early'], ['late']]


def test_binding_of_named_world(chrome: FakeChrome):
    """Привязка с именем мира не попадает в мир страницы."""
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': '', 'worldName': UTILITY})
    chrome.send('Runtime.enable')
    chrome.send('Runtime.addBinding', {'name': 'own', 'executionContextName': UTILITY})
    chrome.navigate()
    expected = [context_id for (_, name, _), context_id in chrome.contexts.items() if name == UTILITY]
    assert [params['executionContextId'] for params in chrome.list_sent('Runtime.addBinding')] == expected


def test_init_script_leaves_page_world(chrome: FakeChrome):
    """Скрипт для новых документов получает мир клиента, мир с именем остаётся прежним."""
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': 'window.a = 1'})
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': '', 'worldName': UTILITY})
    sent = chrome.list_sent('Page.addScriptToEvaluateOnNewDocument')
    assert [params['worldName'] for params in sent] == [CDP_PAGE_WORLD, UTILITY]


@pytest.mark.parametrize('is_runtime_on', [True, False])
@pytest.mark.parametrize(('method', 'parameter'), [
    ('Runtime.evaluate', 'contextId'),
    ('Runtime.compileScript', 'executionContextId'),
    ('DOM.resolveNode', 'executionContextId'),
])
def test_script_without_context_leaves_page_world(
    chrome: FakeChrome, is_runtime_on: bool, method: str, parameter: str,
):
    """Команда без контекста работает в мире клиента, даже когда он не включал Runtime."""
    if is_runtime_on:
        chrome.send('Runtime.enable')
    chrome.send(method, {'expression': '1'})
    assert chrome.list_sent(method)[-1][parameter] == chrome.contexts[ROOT, CDP_PAGE_WORLD, 0]


@pytest.mark.parametrize(
    ('error_line', 'is_explained'),
    [
        ('ReferenceError: dataLayer is not defined', True),
        ('TypeError: window.grecaptcha.execute is not a function', True),
        ("TypeError: Cannot read properties of undefined (reading 'push')", True),
        ("TypeError: Cannot read properties of null (reading 'click')", False),
        ('Error: dataLayer is not defined yet', False),
    ],
)
def test_missing_page_variable_explained(chrome: FakeChrome, error_line: str, is_explained: bool):
    """Скрипт из 2.x не нашёл переменную страницы: ошибка сама говорит про ?raw=true, прочие не меняются."""
    stack = '    at eval (eval at evaluate (:291:30), <anonymous>:1:1)'
    details = {'text': 'Uncaught', 'exception': {'type': 'object', 'description': f'{error_line}\n{stack}'}}
    answer = {'id': 7, 'result': {'exceptionDetails': details}, 'sessionId': SESSION}
    chrome.filter.receive_from_browser(json.dumps(answer))
    shown = chrome.find_answer(7)['result']['exceptionDetails']
    first_line, last_line = shown['exception']['description'].split('\n')
    assert first_line.startswith(error_line)
    assert ('?raw=true' in first_line) is is_explained
    assert last_line == stack
    # Стек, который отрезает Puppeteer, от подсказки не меняется.
    assert len(shown['stackTrace']['callFrames']) == 1


def test_unique_context_id_goes_back(chrome: FakeChrome):
    """uniqueId придуман фильтром: Chrome получает обычный номер контекста."""
    chrome.send('Runtime.enable')
    context = chrome.list_events('Runtime.executionContextCreated')[0]['context']
    chrome.send('Runtime.evaluate', {'expression': '1', 'uniqueContextId': context['uniqueId']})
    assert chrome.list_sent('Runtime.evaluate') == [{'expression': '1', 'contextId': context['id']}]


def test_user_gesture_removed(chrome: FakeChrome):
    """userGesture включает странице navigator.userActivation без ввода."""
    params = {'functionDeclaration': '() => 1', 'objectId': '1.4.1', 'userGesture': True}
    chrome.send('Runtime.callFunctionOn', params)
    assert chrome.list_sent('Runtime.callFunctionOn') == [{'functionDeclaration': '() => 1', 'objectId': '1.4.1'}]


@pytest.mark.parametrize(('method', 'source_name', 'context'), [
    ('Runtime.evaluate', 'expression', {'contextId': 5}),
    ('Runtime.callFunctionOn', 'functionDeclaration', {'objectId': '1.5.1'}),
])
def test_screenshot_leaves_inputs_alone(chrome: FakeChrome, method: str, source_name: str, context: dict):
    """Скрипт скриншота Playwright не меняет style полей ввода."""
    source = '(function inPagePrepareForScreenshots(style, hideCaret) { if (hideCaret) { hide(); } })(null, true)'
    chrome.send(method, {source_name: source, **context})
    assert 'if (false) { hide(); }' in chrome.list_sent(method)[0][source_name]


def test_patchright_screenshot_leaves_inputs_alone(chrome: FakeChrome):
    """patchright передаёт скрипт скриншота аргументом: style полей ввода остаётся прежним и у него."""
    source = '(function inPagePrepareForScreenshots(style, hideCaret) { if (hideCaret) { hide(); } })(null, true)'
    arguments = [{'objectId': '1.5.2'}, {'value': False}, {'value': source}]
    chrome.send('Runtime.callFunctionOn', {
        'functionDeclaration': '(script, ...values) => script.evaluate(...values)',
        'objectId': '1.5.1',
        'arguments': arguments,
    })
    sent = chrome.list_sent('Runtime.callFunctionOn')[0]['arguments']
    assert sent == [*arguments[:2], {'value': source.replace('if (hideCaret)', 'if (false)')}]


@pytest.mark.parametrize('event_name', CDP_CLIENT_EVENTS)
@pytest.mark.parametrize('quote', ['"', "'", '\\"'])
def test_events_of_client_renamed(chrome: FakeChrome, event_name: str, quote: str):
    """События DOM слышит и страница: имя события Playwright в ней каждый раз другое, у всех скриптов клиента одно."""
    source = f'(element => element.dispatchEvent(new CustomEvent({quote}{event_name}{quote})))'
    chrome.send('Runtime.evaluate', {'expression': source, 'contextId': 5})
    chrome.send('Runtime.callFunctionOn', {'functionDeclaration': source, 'objectId': '1.5.1', 'arguments': [{'value': source}, {'value': 1}]})
    chrome.send('Page.addScriptToEvaluateOnNewDocument', {'source': source})
    renamed = chrome.list_sent('Runtime.evaluate')[0]['expression']
    new_name = renamed.split(quote)[1]
    assert '__playwright' not in new_name
    assert renamed == source.replace(event_name, new_name)
    assert chrome.list_sent('Page.addScriptToEvaluateOnNewDocument')[0]['source'] == renamed
    call = chrome.list_sent('Runtime.callFunctionOn')[0]
    assert call == {'functionDeclaration': renamed, 'objectId': '1.5.1', 'arguments': [{'value': renamed}, {'value': 1}]}


@pytest.mark.parametrize(('failures', 'asked', 'answer'), [
    (0, 1, {'result': {'data': 'iVBO'}}),
    (2, 3, {'result': {'data': 'iVBO'}}),
    (9, 5, {'error': {'code': -32000, 'message': 'Unable to capture screenshot'}}),
])
def test_screenshot_of_new_tab_asked_again(chrome: FakeChrome, failures: int, asked: int, answer: dict[str, Any]):
    """
    Puppeteer снимал только что открытую вкладку, и раз из четырёх Chrome отвечал «Unable to capture screenshot»:
    страница ещё не нарисована.
    """
    answers = [{'error': {'code': -32000, 'message': 'Unable to capture screenshot'}}] * failures
    answers += [{'result': {'data': 'iVBO'}}]
    params = {'format': 'png'}
    command = {'id': 7, 'method': 'Page.captureScreenshot', 'params': params, 'sessionId': SESSION}
    chrome.filter.receive_from_client(json.dumps(command))
    for index in range(asked):
        sent = chrome.browser[-1]
        chrome.filter.receive_from_browser(json.dumps(answers[index] | {'id': sent['id'], 'sessionId': SESSION}))
    assert chrome.list_sent('Page.captureScreenshot') == [params] * asked
    assert chrome.client[-1] == answer | {'id': 7, 'sessionId': SESSION}
    assert sum('id' in message for message in chrome.client) == 1


def test_covered_click_of_client_comes_in_order(chrome: FakeChrome):
    """Обычный Playwright через порт останавливает нажатие, под которое выехала шторка: mousedown страница слышит и тут."""
    source = (Path(compute_driver_executable()[1]).parent / BUNDLE).read_text(encoding='utf-8').replace('\\n', '\n')
    chrome.send('Runtime.evaluate', {'expression': source, 'contextId': 5})
    sent = chrome.list_sent('Runtime.evaluate')[0]['expression']
    assert sent.count('if (event.type !== "pointerdown") event.preventDefault();') == 1
    assert 'event.preventDefault();\n        event.stopPropagation();' not in sent


def test_client_sends_no_named_event(chrome: FakeChrome):
    """Канарейка: скрипты установленного patchright уходят в страницу без событий с именем Playwright."""
    source = (Path(compute_driver_executable()[1]).parent / BUNDLE).read_text(encoding='utf-8')
    chrome.send('Runtime.evaluate', {'expression': source, 'contextId': 5})
    pattern = r"""new CustomEvent\(\\?["']__playwright"""
    assert re.search(pattern, source)
    assert not re.search(pattern, chrome.list_sent('Runtime.evaluate')[0]['expression'])


@pytest.mark.parametrize(('description', 'frames'), [
    (
        'TypeError: mine\n    at inner (pptr:evaluate;file%3A%2F%2Fa.mjs:1:35)\n    at Array.map (<anonymous>)\n    at a.js:3:7',
        [('inner', 'pptr:evaluate;file%3A%2F%2Fa.mjs', 0, 34), ('Array.map', '<anonymous>', 0, 0), ('', 'a.js', 2, 6)],
    ),
    ('Error: no stack', []),
])
def test_error_of_script_has_stack(chrome: FakeChrome, description: str, frames: list[tuple]):
    """Без Runtime.enable Chrome не шлёт стек отдельно, и Puppeteer оставлял его строки в тексте ошибки."""
    exception = {'type': 'object', 'subtype': 'error', 'className': 'TypeError', 'description': description}
    details = {'exceptionId': 1, 'text': 'Uncaught', 'lineNumber': 0, 'columnNumber': 28, 'exception': exception}
    chrome.filter.receive_from_browser(json.dumps(
        {'id': 7, 'result': {'result': exception, 'exceptionDetails': details}, 'sessionId': SESSION},
    ))
    stack = chrome.find_answer(7)['result']['exceptionDetails']['stackTrace']['callFrames']
    assert [(frame['functionName'], frame['url'], frame['lineNumber'], frame['columnNumber']) for frame in stack] == frames


def test_thrown_text_has_no_stack(chrome: FakeChrome):
    """У throw 'text' нет описания с кадрами."""
    details = {'exceptionId': 1, 'text': 'Uncaught', 'exception': {'type': 'string', 'value': 'text'}}
    chrome.filter.receive_from_browser(json.dumps({'id': 7, 'result': {'exceptionDetails': details}, 'sessionId': SESSION}))
    assert chrome.find_answer(7)['result']['exceptionDetails']['stackTrace'] == {'callFrames': []}


@pytest.mark.parametrize('method', sorted(CDP_ANSWERED_METHODS))
def test_emulation_answered_without_chrome(chrome: FakeChrome, method: str):
    """Эмуляцию, которую клиенты включают сами, Chrome не получает."""
    message_id = chrome.send(method, {'enabled': True})
    assert chrome.browser == []
    assert chrome.find_answer(message_id)['result'] == {}


def test_grant_leaves_other_permissions(chrome: FakeChrome):
    """Browser.grantPermissions запретил бы сайту всё остальное, поэтому разрешения идут по одному."""
    message_id = chrome.send('Browser.grantPermissions', {
        'origin': 'https://example.com', 'permissions': ['geolocation', 'midiSysex'],
    })
    assert chrome.list_sent('Browser.grantPermissions') == []
    assert chrome.list_sent('Browser.setPermission') == [
        {'origin': 'https://example.com', 'permission': permission, 'setting': 'granted'}
        for permission in ({'name': 'geolocation'}, {'name': 'midi', 'sysex': True})
    ]
    assert [answer['id'] for answer in chrome.client if 'id' in answer] == [message_id]


@pytest.mark.parametrize('permissions', [[], ['geolocation', 'handTracking']])
def test_grant_without_own_name_passes(chrome: FakeChrome, permissions: list[str]):
    """Пустой список запрещает всё, а у части разрешений нет имени для Browser.setPermission."""
    chrome.send('Browser.grantPermissions', {'permissions': permissions})
    assert chrome.list_sent('Browser.grantPermissions') == [{'permissions': permissions}]
    assert chrome.list_sent('Browser.setPermission') == []


@pytest.mark.parametrize('method', sorted(CDP_REFUSED_METHODS))
def test_visible_command_refused(chrome: FakeChrome, method: str):
    """Заметную странице команду фильтр отклоняет и говорит, как подключиться без него."""
    message_id = chrome.send(method)
    assert chrome.browser == []
    assert '?raw=true' in chrome.find_answer(message_id)['error']['message']


@pytest.mark.parametrize(('params', 'expected'), [
    ({}, [{'type': 'browser', 'exclude': True}, {'type': 'tab', 'exclude': True}, {}]),
    ({'filter': [{'type': 'page', 'exclude': True}, {}]}, [{'type': 'page', 'exclude': True}, {}]),
])
def test_auto_attach_skips_service_workers(chrome: FakeChrome, params: dict, expected: list[dict]):
    """Service worker с DevTools не засыпает: в автоподключение он не попадает."""
    chrome.send('Target.setAutoAttach', {'autoAttach': True, **params})
    sent = chrome.list_sent('Target.setAutoAttach')[0]
    assert sent['filter'] == [{'type': 'service_worker', 'exclude': True}, *expected]


def test_console_entry_becomes_console_call(chrome: FakeChrome):
    """Запись консоли приходит клиенту как Runtime.consoleAPICalled, запись до мира страницы ждёт его."""
    entry = {'source': 'console-api', 'level': 'log', 'text': 'hello', 'url': 'http://127.0.0.1/a.js', 'line': 2, 'column': 29}
    chrome.send('Runtime.enable')
    chrome.documents[ROOT] = 1
    chrome.filter.receive_from_browser(json.dumps({
        'method': 'Page.frameNavigated',
        'params': {'frame': {'id': ROOT, 'loaderId': '1', 'url': ''}, 'type': 'Navigation'},
        'sessionId': SESSION,
    }))
    chrome.filter.receive_from_browser(json.dumps({
        'method': 'Console.messageAdded', 'params': {'message': entry}, 'sessionId': SESSION,
    }))
    assert chrome.list_events('Runtime.consoleAPICalled') == []
    chrome.answer()
    call = chrome.list_events('Runtime.consoleAPICalled')[0]
    assert call['args'] == [{'type': 'string', 'value': 'hello'}]
    assert call['executionContextId'] == chrome.contexts[ROOT, CDP_PAGE_WORLD, 1]
    assert call['stackTrace']['callFrames'][0]['lineNumber'] == 1
    assert chrome.list_events('Console.messageAdded') == []


def test_restored_page_gets_load(chrome: FakeChrome):
    """Для страницы из bfcache Chrome не шлёт load, и go_back ждал бы его до таймаута."""
    chrome.navigate(navigation_type='BackForwardCacheRestore')
    assert [event['name'] for event in chrome.list_events('Page.lifecycleEvent')] == ['DOMContentLoaded', 'load']


def test_worker_context_without_runtime(chrome: FakeChrome):
    """Контекст воркера клиент получает из id объекта, без Runtime.enable."""
    chrome.attach(session_id=WORKER_SESSION, target_type='worker')
    chrome.send('Runtime.enable', session_id=WORKER_SESSION)
    context = chrome.list_events('Runtime.executionContextCreated')[0]['context']
    assert (context['id'], context['auxData']['isDefault']) == (1, True)
    assert chrome.list_sent('Runtime.enable') == []


CHILD_TREE = {'frame': {'id': CHILD, 'parentId': ROOT, 'loaderId': 'child-1', 'url': 'http://127.0.0.1/frame'}}


def test_restored_page_names_its_frames(chrome: FakeChrome):
    """Страница из bfcache: Chrome называет только её, рамки клиенту называет фильтр, load страницы последний."""
    chrome.send('Runtime.enable')
    chrome.child_frames = [CHILD_TREE]
    chrome.client.clear()
    chrome.navigate(navigation_type='BackForwardCacheRestore')
    events = [
        (message['method'], message['params'].get('frameId') or message['params']['frame']['id'])
        for message in chrome.client
        if message['method'].startswith('Page.')
    ]
    assert events == [
        ('Page.frameNavigated', ROOT),
        ('Page.frameAttached', CHILD),
        ('Page.frameNavigated', CHILD),
        *[('Page.lifecycleEvent', CHILD)] * 2,
        *[('Page.lifecycleEvent', ROOT)] * 2,
    ]
    assert ('', CHILD) in chrome.list_worlds()


def test_new_frame_of_restored_page_named_once(chrome: FakeChrome):
    """Скрипт страницы успел добавить рамку до ответа: второй frameAttached роняет Playwright."""
    chrome.child_frames = [CHILD_TREE]
    frame = {'id': ROOT, 'loaderId': 'root-2', 'url': 'http://127.0.0.1/'}
    for method, params in (
        ('Page.frameNavigated', {'frame': frame, 'type': 'BackForwardCacheRestore'}),
        ('Page.frameAttached', {'frameId': CHILD, 'parentFrameId': ROOT}),
    ):
        chrome.filter.receive_from_browser(json.dumps({'method': method, 'params': params, 'sessionId': SESSION}))
    chrome.answer()
    assert len(chrome.list_events('Page.frameAttached')) == 1


@pytest.fixture
async def open_page(chrome: FakeChrome) -> FakeChrome:
    """Страница, рамки которой Chrome уже назвал клиенту."""
    chrome.send('Page.setLifecycleEventsEnabled', {'enabled': True})
    chrome.send('Target.setAutoAttach', {'autoAttach': True, 'waitForDebuggerOnStart': True, 'flatten': True})
    chrome.client.clear()

    return chrome


def attach_frame(chrome: FakeChrome, target_type: str = 'iframe'):
    target = {'targetId': CHILD, 'type': target_type, 'parentFrameId': ROOT, 'url': 'https://ads.example/'}
    chrome.emit('Target.attachedToTarget', {'sessionId': WORKER_SESSION, 'targetInfo': target})


async def test_foreign_frame_waits_for_its_page(open_page: FakeChrome):
    """Рамку чужого сайта из bfcache Chrome называет раньше страницы, и клиент терял её с рамками прошлой."""
    attach_frame(open_page)
    assert open_page.client == []
    open_page.navigate(navigation_type='BackForwardCacheRestore')
    assert [message['method'] for message in open_page.client] == [
        'Page.frameNavigated',
        'Page.frameAttached',
        'Target.attachedToTarget',
        'Page.lifecycleEvent',
        'Page.lifecycleEvent',
    ]


@pytest.mark.parametrize('kind', ['new frame', 'worker', 'first attach', 'no page events'])
async def test_other_target_named_at_once(chrome: FakeChrome, open_page: FakeChrome, kind: str):
    """Ждать нечего: рамка новая, это воркер, клиент только подключился или страница ему не нужна."""
    session = chrome.filter.session_by_id[SESSION]
    session.has_first_targets = kind != 'first attach'
    session.has_lifecycle = kind != 'no page events'
    if kind == 'new frame':
        chrome.emit('Page.frameAttached', {'frameId': CHILD, 'parentFrameId': ROOT})
    attach_frame(chrome, target_type='worker' if kind == 'worker' else 'iframe')
    assert chrome.client[-1]['method'] == 'Target.attachedToTarget'


async def test_waiting_frame_named_once(open_page: FakeChrome, monkeypatch: pytest.MonkeyPatch):
    """Пока рамка чужого сайта ждала, её вернули на свой: frameAttached уже был, второй роняет Playwright."""
    monkeypatch.setattr(cdp_filter, 'CDP_TARGET_LIMIT_S', 0.05)
    attach_frame(open_page)
    open_page.emit('Page.frameAttached', {'frameId': CHILD, 'parentFrameId': ROOT})
    await asyncio.sleep(0.1)
    assert [message['method'] for message in open_page.client] == ['Page.frameAttached', 'Target.attachedToTarget']


async def test_foreign_frame_waits_no_longer_than_limit(open_page: FakeChrome, monkeypatch: pytest.MonkeyPatch):
    """Страница не пришла: клиент всё равно узнаёт о рамке."""
    monkeypatch.setattr(cdp_filter, 'CDP_TARGET_LIMIT_S', 0.05)
    attach_frame(open_page)
    await asyncio.sleep(0.1)
    assert len(open_page.list_events('Target.attachedToTarget')) == 1


async def test_gone_frame_is_never_named(open_page: FakeChrome, monkeypatch: pytest.MonkeyPatch):
    """Рамка исчезла, пока ждала: клиент не слышит ни о её начале, ни о конце."""
    monkeypatch.setattr(cdp_filter, 'CDP_TARGET_LIMIT_S', 0.05)
    attach_frame(open_page)
    open_page.emit('Target.detachedFromTarget', {'sessionId': WORKER_SESSION, 'targetId': CHILD})
    await asyncio.sleep(0.1)
    assert open_page.client == []


async def test_dialog_answered_at_human_pace(chrome: FakeChrome, monkeypatch: pytest.MonkeyPatch):
    """Ответ клиента на confirm() ждёт столько, сколько человек читает."""
    monkeypatch.setattr(cdp_filter, 'DIALOG_ANSWER_MIN_S', 0.05)
    monkeypatch.setattr(cdp_filter, 'DIALOG_ANSWER_MAX_S', 0.05)
    chrome.emit('Page.javascriptDialogOpening', {'message': 'sure?', 'type': 'confirm'})
    chrome.send('Page.handleJavaScriptDialog', {'accept': True})
    assert chrome.browser == []
    await asyncio.sleep(0.1)
    assert chrome.list_sent('Page.handleJavaScriptDialog') == [{'accept': True}]


@pytest.mark.parametrize(('url', 'reason', 'method'), [
    ('https://shop.example/favicon.ico', 'Aborted', 'Fetch.continueRequest'),
    ('https://shop.example/favicon.ico', 'Failed', 'Fetch.failRequest'),
    ('https://shop.example/tracker.js', 'Aborted', 'Fetch.failRequest'),
])
def test_icon_of_site_is_loaded(chrome: FakeChrome, url: str, reason: str, method: str):
    """Playwright с route сам обрывает /favicon.ico словом Aborted, и сайт не видел запроса значка."""
    chrome.emit('Fetch.requestPaused', {'requestId': 'interception-job-1.0', 'request': {'url': url}})
    message_id = chrome.send('Fetch.failRequest', {'requestId': 'interception-job-1.0', 'errorReason': reason})
    assert [message['method'] for message in chrome.browser] == [method]
    assert chrome.find_answer(message_id)['result'] == {}


@pytest.mark.parametrize('command', [
    {'id': 1, 'method': 'Page.printToPDF', 'params': {'format': 'png'}, 'sessionId': SESSION},
    {'id': 2, 'method': 'Browser.getVersion'},
    {'id': 3, 'method': 'Runtime.addBinding', 'params': {}, 'sessionId': SESSION},
    {'id': 4, 'method': 'Runtime.enable', 'params': {}, 'sessionId': 'closed'},
    {'id': 5, 'method': 'Page.createIsolatedWorld', 'params': None, 'sessionId': SESSION},
    {'id': 6, 'method': 'Runtime.callFunctionOn', 'params': {'functionDeclaration': 'f', 'arguments': [5]}, 'sessionId': SESSION},
    {'id': 7, 'method': 'Runtime.evaluate', 'params': {'expression': '1', 'uniqueContextId': 'abc'}, 'sessionId': SESSION},
])
def test_other_commands_pass(chrome: FakeChrome, command: dict[str, Any]):
    """Остальное идёт в Chrome как есть, и об ошибке в команде тоже говорит он."""
    chrome.filter.receive_from_client(json.dumps(command))
    assert chrome.browser == [command]


@pytest.fixture
async def new_page(chrome: FakeChrome) -> FakeChrome:
    """Страница, которая только что перешла на новый документ и ещё ничего не показала."""
    chrome.send('Page.setLifecycleEventsEnabled', {'enabled': True})
    chrome.navigate()

    return chrome


def report_paint(chrome: FakeChrome, name: str, frame_id: str = ROOT):
    chrome.emit('Page.lifecycleEvent', {'frameId': frame_id, 'loaderId': '34F36A57', 'name': name, 'timestamp': 1.0})


async def test_input_waits_for_content(new_page: FakeChrome):
    """Chrome выбрасывает клавиши и клики до первого текста страницы: они ждут его и уходят по порядку, движения мыши идут сразу."""
    for event_type in ('mouseMoved', 'mousePressed', 'mouseMoved'):
        new_page.send('Input.dispatchMouseEvent', {'type': event_type, 'x': 1, 'y': 1})
    new_page.send('Input.dispatchKeyEvent', {'type': 'keyDown', 'key': 'a'})
    report_paint(new_page, 'firstContentfulPaint', frame_id=CHILD)
    assert [params['type'] for params in new_page.list_sent('Input.dispatchMouseEvent')] == ['mouseMoved']
    assert not new_page.list_sent('Input.dispatchKeyEvent')
    report_paint(new_page, 'firstContentfulPaint')
    moves = [params['type'] for params in new_page.list_sent('Input.dispatchMouseEvent')]
    assert moves == ['mouseMoved', 'mousePressed', 'mouseMoved']
    assert [message['method'] for message in new_page.browser][-1] == 'Input.dispatchKeyEvent'
    new_page.send('Input.dispatchKeyEvent', {'type': 'keyUp', 'key': 'a'})
    assert len(new_page.list_sent('Input.dispatchKeyEvent')) == 2


@pytest.mark.parametrize('name', ['firstPaint', 'load', None])
async def test_input_waits_no_longer_than_limit(new_page: FakeChrome, monkeypatch: pytest.MonkeyPatch, name: str | None):
    """Страница без текста и картинок: ввод уходит через полсекунды после фона или load, а если она висит, через три."""
    monkeypatch.setattr(cdp_filter, 'CDP_CONTENT_LIMIT_S', 0.01)
    monkeypatch.setattr(cdp_filter, 'CDP_PAINT_LIMIT_S', 9.0 if name else 0.01)
    new_page.navigate()
    if name:
        report_paint(new_page, name)
    new_page.send('Input.insertText', {'text': 'a'})
    assert not new_page.list_sent('Input.insertText')
    await asyncio.sleep(0.05)
    assert new_page.list_sent('Input.insertText') == [{'text': 'a'}]


@pytest.mark.parametrize('page_kind', ['no lifecycle events', 'back/forward cache', 'painted', 'about:blank'])
async def test_input_goes_at_once(chrome: FakeChrome, page_kind: str):
    """Ждать нечего, если Chrome не сообщает клиенту об отрисовке, страница вернулась из кэша, уже отрисована или пуста."""
    chrome.send('Page.setLifecycleEventsEnabled', {'enabled': page_kind != 'no lifecycle events'})
    chrome.navigate(navigation_type='BackForwardCacheRestore' if page_kind == 'back/forward cache' else 'Navigation')
    if page_kind == 'painted':
        report_paint(chrome, 'firstContentfulPaint')
    if page_kind == 'about:blank':
        chrome.emit('Page.frameNavigated', {'frame': {'id': ROOT, 'loaderId': '1', 'url': 'about:blank'}, 'type': 'Navigation'})
    chrome.send('Input.insertText', {'text': 'a'})
    assert chrome.list_sent('Input.insertText') == [{'text': 'a'}]


@pytest.mark.parametrize(('params', 'force'), [
    ({'type': 'mousePressed', 'button': 'left'}, 0.5),
    ({'type': 'mouseMoved', 'buttons': 1}, 0.5),
    ({'type': 'mouseReleased', 'button': 'left'}, 0.5),
    ({'type': 'mousePressed', 'force': 0}, 0),
    ({'type': 'mousePressed', 'force': 0.8}, 0.8),
    ({'type': 'mousePressed', 'pointerType': 'pen'}, None),
    ({'type': 'mouseWheel', 'deltaY': 100}, None),
])
def test_mouse_is_pressed_as_by_hand(chrome: FakeChrome, params: dict[str, Any], force: float | None):
    """
    Кнопка настоящей мыши даёт pressure 0.5, а нажатие чужого скрипта в Google Chrome ноль. Силу, которую скрипт
    назвал сам, фильтр не меняет.
    """
    chrome.send('Input.dispatchMouseEvent', {'x': 1, 'y': 1, **params})
    [sent] = chrome.list_sent('Input.dispatchMouseEvent')
    assert sent.get('force') == force


async def test_closed_tab_gets_no_input(new_page: FakeChrome, monkeypatch: pytest.MonkeyPatch):
    """Вкладку закрыли, пока ввод ждал отрисовки: команд в закрытую сессию Chrome не получает."""
    monkeypatch.setattr(cdp_filter, 'CDP_PAINT_LIMIT_S', 0.01)
    new_page.navigate()
    new_page.send('Input.insertText', {'text': 'a'})
    new_page.emit('Target.detachedFromTarget', {'sessionId': SESSION, 'targetId': ROOT})
    await asyncio.sleep(0.05)
    assert not new_page.list_sent('Input.insertText')
