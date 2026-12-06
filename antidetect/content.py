"""
Content scripts: JavaScript of the client that runs in every document of a page from its start, in
a world of its own, and sends data to Python.

add_init_script runs in the world of the page: the page sees its globals, and its calls show up in
the stacks of page hooks. expose_function puts a global function and its wrapper into the page
world. A content script runs in an isolated world, as the script of a browser extension does: it
shares the DOM with the page and no JavaScript objects, so the page sees neither the script nor its
send().

Page.addScriptToEvaluateOnNewDocument with a world name puts the script into each new document of
the page. The script queues what it sends until Python reaches its world: after each navigation
Page.createIsolatedWorld finds the world, Runtime.addBinding gives it the binding of send() and
Runtime.evaluate flushes the queue. The scripts of the client run without userGesture and Runtime
stays off.

Frames of other sites run in a process of their own, with a CDP session of their own: the script
runs in the page and in its frames of the same process.
"""
import asyncio
import inspect
import json
import secrets
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from loguru import logger
from patchright._impl._async_base import mapping as async_mapping
from patchright._impl._browser_context import BrowserContext as ContextImpl
from patchright._impl._cdp_session import CDPSession
from patchright._impl._errors import Error as PlaywrightError
from patchright._impl._page import Page as PageImpl
from patchright._impl._sync_base import mapping as sync_mapping

from antidetect.constants import CONTENT_SOURCE_TEMPLATE


class ContentMessage(NamedTuple):
    """
    What a content script passed to send().
    """
    # The page of patchright that sent it, of the sync or the async API.
    page: Any
    # The URL of the document that sent it: the page or one of its frames.
    url: str
    # The value of send(), through JSON.
    data: Any


class ContentScript:
    """
    One content script, in the pages of a context or in one page.
    """

    def __init__(self, script: str, on_message: Callable | None, is_async: bool):
        token: str = secrets.token_hex(8)
        self.world: str = f'w{token}'
        self.binding: str = f'b{token}'
        self.flush: str = json.dumps(f'f{token}')
        self.source: str = CONTENT_SOURCE_TEMPLATE.format(
            binding=json.dumps(self.binding),
            flush=self.flush,
            script=script,
        )
        self.on_message: Callable | None = on_message
        self.mapping: Any = async_mapping if is_async else sync_mapping
        self.pages: dict[PageImpl, asyncio.Task] = {}
        # Tasks started from events: kept until they end, so the loop does not drop them.
        self.tasks: set[asyncio.Task] = set()

    def ensure(self, page: PageImpl) -> asyncio.Task:
        """
        Start adding the script to a page once; the task ends when the page has it.
        """
        task: asyncio.Task | None = self.pages.get(page)
        if task is None or task.cancelled():
            task = page._loop.create_task(self.attach_page(page))
            self.pages[page] = task
            page.once('close', lambda _: self.pages.pop(page, None))

        return task

    async def wait(self, page: PageImpl):
        """
        Wait until a page has the script; a cancelled wait leaves the adding running.
        """
        await asyncio.shield(self.ensure(page))

    async def attach_context(self, context: ContextImpl):
        """
        Add the script to every page of a context, the pages opened later too.
        """
        context.on('page', self.ensure)
        await asyncio.gather(*(self.wait(page) for page in context.pages))

    async def attach_page(self, page: PageImpl):
        """
        Put the script into the documents of a page and connect the worlds it runs in.
        """
        urls: dict[int, str] = {}
        try:
            session: CDPSession = await page._browser_context.new_cdp_session(page)
            session.on('Runtime.bindingCalled', lambda event: self.receive(page, urls, event))
            session.on(
                'Page.frameNavigated',
                lambda event: self.spawn(page, self.connect(session, urls, event['frame'])),
            )
            await session.send('Page.enable')
            await session.send('Page.addScriptToEvaluateOnNewDocument', {
                'source': self.source,
                'worldName': self.world,
                'runImmediately': True,
            })
            tree: dict = await session.send('Page.getFrameTree')

        except PlaywrightError as error:
            logger.warning('Could not add a content script to a page', error=str(error))
            return

        await asyncio.gather(*(
            self.connect(session, urls, frame) for frame in self.walk(tree['frameTree'])
        ))

    @classmethod
    def walk(cls, tree: dict) -> Iterator[dict]:
        """
        Yield the frames of a frame tree of CDP.
        """
        yield tree['frame']
        for child in tree.get('childFrames', ()):
            yield from cls.walk(child)

    def spawn(self, page: PageImpl, coroutine: Any):
        """
        Run a coroutine started by an event, in the loop of the page.
        """
        task: asyncio.Task = page._loop.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def connect(self, session: CDPSession, urls: dict[int, str], frame: dict):
        """
        Give the world of the script in a document its binding and flush what it queued.
        """
        try:
            world: dict = await session.send('Page.createIsolatedWorld', {
                'frameId': frame['id'],
                'worldName': self.world,
            })
            context_id: int = world['executionContextId']
            urls[context_id] = frame.get('url', '') + frame.get('urlFragment', '')
            await session.send('Runtime.addBinding', {
                'name': self.binding,
                'executionContextId': context_id,
            })
            await session.send('Runtime.evaluate', {
                'expression': f'globalThis[{self.flush}]?.()',
                'contextId': context_id,
            })

        except PlaywrightError as error:
            # The document went away: the next one connects on its own navigation.
            logger.debug('Could not connect a content script', error=str(error))

    def receive(self, page: PageImpl, urls: dict[int, str], event: dict):
        """
        Hand a value of send() to on_message.
        """
        if event.get('name') != self.binding or self.on_message is None:
            return

        try:
            data: Any = json.loads(event.get('payload') or 'null')

        except ValueError:
            return

        message: ContentMessage = ContentMessage(
            page=self.mapping.from_impl(page),
            url=urls.get(event.get('executionContextId'), ''),
            data=data,
        )
        try:
            result: Any = self.on_message(message)

        except Exception as error:
            self.report(page, error)
            return

        if inspect.isawaitable(result):
            task: asyncio.Future = asyncio.ensure_future(result, loop=page._loop)
            self.tasks.add(task)
            task.add_done_callback(lambda done: self.finish(page, done))

    def finish(self, page: PageImpl, task: asyncio.Future):
        """
        Forget an async on_message that ended and report its error.
        """
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            self.report(page, task.exception())

    @staticmethod
    def report(page: PageImpl, error: BaseException):
        """
        Report an error of on_message the way asyncio reports an error of a callback.
        """
        page._loop.call_exception_handler({
            'message': 'on_message of a content script failed',
            'exception': error,
        })


def add_content_script(target: Any, script: str, on_message: Callable | None = None) -> Any:
    """
    Run script in every document of a page, or of every page of a context, from the start of the
    document, in a world the page cannot see. The script calls send(value): the value goes through
    JSON to on_message as a ContentMessage. on_message may be async in the async API.
    In the async API it returns an awaitable: the pages open now have the script once it is done.
    """
    impl: Any = getattr(target, '_impl_obj', None)
    if not isinstance(impl, (ContextImpl, PageImpl)):
        raise TypeError('add_content_script takes a page or a browser context of patchright')

    is_async: bool = inspect.iscoroutinefunction(type(target).close)
    content: ContentScript = ContentScript(script, on_message, is_async)
    if isinstance(impl, ContextImpl):
        hold_new_pages(target, content, is_async)
        coroutine: Any = content.attach_context(impl)
    else:
        coroutine = content.wait(impl)

    if is_async:
        return coroutine

    return target._sync(coroutine)


def hold_new_pages(context: Any, content: ContentScript, is_async: bool):
    """
    Let new_page of a context return a page that already has the script, so its first document runs
    the script from the start.
    """
    original: Callable = context.new_page
    if is_async:
        async def new_page(*args: Any, **kwargs: Any) -> Any:
            page: Any = await original(*args, **kwargs)
            await content.wait(page._impl_obj)
            return page

    else:
        def new_page(*args: Any, **kwargs: Any) -> Any:
            page: Any = original(*args, **kwargs)
            context._sync(content.wait(page._impl_obj))
            return page

    context.new_page = new_page
