import asyncio
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright._impl._driver import compute_driver_executable
from patchright._impl._errors import Error as PlaywrightError
from patchright._impl._page import Page as PageImpl

from antidetect.content import ContentMessage, ContentScript, add_content_script


class FakeSession:
    """CDP-сессия, которая записывает команды и отвечает как Chrome."""

    def __init__(self, failing: str | None = None):
        self.sent: list[tuple[str, dict | None]] = []
        self.handlers: dict[str, object] = {}
        self.failing = failing
        self.context_ids = iter(range(10, 100))

    def on(self, event: str, handler):
        self.handlers[event] = handler

    async def send(self, method: str, params: dict | None = None) -> dict:
        self.sent.append((method, params))
        if method == self.failing:
            raise PlaywrightError('Execution context was destroyed')
        if method == 'Page.getFrameTree':
            return {'frameTree': {
                'frame': {'id': 'top', 'url': 'https://a.test/'},
                'childFrames': [{'frame': {'id': 'child', 'url': 'https://a.test/f', 'urlFragment': '#x'}}],
            }}
        if method == 'Page.createIsolatedWorld':
            return {'executionContextId': next(self.context_ids)}
        return {}


def make_page(session: FakeSession) -> PageImpl:
    page = object.__new__(PageImpl)
    page._loop = asyncio.get_running_loop()
    page._browser_context = SimpleNamespace(new_cdp_session=AsyncMock(return_value=session))
    page.once = lambda event, handler: None
    return page


def make_script(on_message=None, is_async: bool = True) -> ContentScript:
    content = ContentScript('send(1)', on_message, is_async)
    content.mapping = SimpleNamespace(from_impl=lambda page: f'public {id(page)}')
    return content


def run_source(content: ContentScript, steps: str) -> list:
    """Запускает обёртку скрипта в node и возвращает то, что дошло до биндинга."""
    node = compute_driver_executable()[0]
    program = f"""
      const delivered = [];
      {content.source}
      {steps}
      console.log(JSON.stringify(delivered));
    """
    result = subprocess.run([node, '-e', program], capture_output=True, text=True, check=True, timeout=30)
    return [json.loads(item) for item in json.loads(result.stdout)]


def test_source_queues_until_binding():
    """send копит значения до биндинга, flush отдаёт их по порядку, дальше они идут сразу."""
    content = ContentScript("send({n: 1}); send('two'); globalThis.later = send;", None, is_async=True)
    steps = f"""
      later(undefined);
      globalThis[{json.dumps(content.binding)}] = data => delivered.push(data);
      later(3);
      globalThis[{content.flush}]();
      later(4);
    """
    assert run_source(content, steps) == [{'n': 1}, 'two', None, 3, 4]


def test_bad_value_keeps_channel_open():
    """Функция в send уходит как null, сбойный биндинг теряет одно значение: следующие доходят."""
    content = ContentScript('globalThis.later = send;', None, is_async=True)
    steps = f"""
      later(1); later(() => 0); later(Symbol('s')); later(2);
      let calls = 0;
      globalThis[{json.dumps(content.binding)}] = data => {{ if (++calls === 2) throw new Error('Invalid arguments'); delivered.push(data); }};
      globalThis[{content.flush}]();
      later(3);
    """
    assert run_source(content, steps) == [1, None, 2, 3]


def test_source_hides_nothing_on_page():
    """В мире скрипта нет ничего, кроме биндинга и flush: send и очередь живут в замыкании."""
    content = ContentScript('globalThis.seen = typeof send;', None, is_async=True)
    steps = 'delivered.push(JSON.stringify([globalThis.seen, typeof globalThis.send, typeof globalThis.queue]));'
    assert run_source(content, steps) == [['function', 'undefined', 'undefined']]


async def test_page_gets_script_and_worlds_connected():
    """Скрипт ставится в мир со своим именем, каждый фрейм получает биндинг и сброс очереди."""
    session = FakeSession()
    content = make_script()
    await content.attach_page(make_page(session))
    methods = [method for method, _ in session.sent]
    assert methods[:3] == ['Page.enable', 'Page.addScriptToEvaluateOnNewDocument', 'Page.getFrameTree']
    assert session.sent[1][1] == {'source': content.source, 'worldName': content.world, 'runImmediately': True}
    worlds = [params for method, params in session.sent if method == 'Page.createIsolatedWorld']
    assert worlds == [{'frameId': 'top', 'worldName': content.world}, {'frameId': 'child', 'worldName': content.world}]
    bindings = [params for method, params in session.sent if method == 'Runtime.addBinding']
    assert bindings == [{'name': content.binding, 'executionContextId': 10}, {'name': content.binding, 'executionContextId': 11}]
    flushes = [params for method, params in session.sent if method == 'Runtime.evaluate']
    assert flushes == [{'expression': f'globalThis[{content.flush}]?.()', 'contextId': context_id} for context_id in (10, 11)]
    assert 'Runtime.enable' not in methods
    assert all('userGesture' not in (params or {}) for _, params in session.sent)


async def test_navigation_connects_new_document():
    """После перехода новый документ получает биндинг и сброс очереди."""
    session = FakeSession()
    content = make_script()
    await content.attach_page(make_page(session))
    session.sent.clear()
    session.handlers['Page.frameNavigated']({'frame': {'id': 'top', 'url': 'https://b.test/'}})
    await asyncio.gather(*content.tasks)
    assert [method for method, _ in session.sent] == ['Page.createIsolatedWorld', 'Runtime.addBinding', 'Runtime.evaluate']


async def test_document_gone_before_connect_ignored():
    """Документ ушёл до привязки: ошибка не выходит наружу, следующий подключится при своём переходе."""
    session = FakeSession(failing='Runtime.addBinding')
    content = make_script()
    await content.attach_page(make_page(session))
    assert not any(method == 'Runtime.evaluate' for method, _ in session.sent)


async def test_message_reaches_handler_with_page_and_url():
    """Значение send приходит из JSON вместе со страницей и адресом документа; чужие биндинги не идут."""
    session = FakeSession()
    received = []
    content = make_script(received.append)
    page = make_page(session)
    await content.attach_page(page)
    receive = session.handlers['Runtime.bindingCalled']
    receive({'name': 'other', 'payload': '1', 'executionContextId': 10})
    receive({'name': content.binding, 'payload': '{"a": [1, 2]}', 'executionContextId': 11})
    receive({'name': content.binding, 'payload': 'not json', 'executionContextId': 10})
    assert received == [ContentMessage(page=f'public {id(page)}', url='https://a.test/f#x', data={'a': [1, 2]})]


async def test_handler_errors_reported_to_loop(monkeypatch: pytest.MonkeyPatch):
    """Ошибки обработчика, обычного и async, уходят в обработчик ошибок цикла и не рвут доставку."""
    session = FakeSession()
    reports = []
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, 'call_exception_handler', reports.append)

    async def broken_async(message):
        raise ValueError('async')

    def broken(message):
        if message.data == 1:
            raise ValueError('sync')
        return broken_async(message)

    content = make_script(broken)
    await content.attach_page(make_page(session))
    session.handlers['Runtime.bindingCalled']({'name': content.binding, 'payload': '1', 'executionContextId': 10})
    session.handlers['Runtime.bindingCalled']({'name': content.binding, 'payload': '2', 'executionContextId': 10})
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert [str(report['exception']) for report in reports] == ['sync', 'async']
    assert not content.tasks


async def test_cancelled_wait_leaves_adding_running():
    """Отмена ожидания (например, new_page под таймаутом) не отменяет установку: страница получает скрипт."""
    session = FakeSession()
    content = make_script()
    page = make_page(session)
    waiting = asyncio.ensure_future(content.wait(page))
    await asyncio.sleep(0)
    waiting.cancel()
    await content.wait(page)
    assert ('Page.addScriptToEvaluateOnNewDocument', session.sent[1][1]) in session.sent


def test_other_targets_refused():
    """add_content_script берёт только страницу или контекст patchright."""
    with pytest.raises(TypeError):
        add_content_script(SimpleNamespace(close=lambda: None), 'send(1)')
