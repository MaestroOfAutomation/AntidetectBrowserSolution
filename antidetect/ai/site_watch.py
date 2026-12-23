import asyncio
from collections.abc import Callable
from time import monotonic
from urllib.parse import urlsplit

from patchright.async_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
    Request,
    Response,
)

from antidetect.ai.constants import LOADING_TYPES


class SiteWatch:
    """
    Requests of a browser: what its pages load and what a site has not answered after a press.
    """

    def __init__(self, context: BrowserContext, is_own: Callable[[Page], bool]):
        self.context: BrowserContext = context
        self.is_own: Callable[[Page], bool] = is_own
        self.started_at_by_request: dict[Request, float] = {}
        self.sent_requests: set[Request] = set()
        self.has_sent: bool = False
        self.pressed_host: str = ''
        self.pressed_at: float = 0.0
        self.sends_until: float = 0.0
        self.answered_at: float = 0.0
        self.max_request_s: float = 5.0
        self.max_send_s: float = 5.0
        self.max_chain_s: float = 30.0
        self.max_answer_s: float = 15.0
        self.max_silence_s: float = 60.0
        self.draw_pause_s: float = 0.4
        self.poll_s: float = 0.1

    def _is_of_task(self, request: Request) -> bool:
        """
        Check if a request comes from a tab of the task and not from one of the person.
        """
        try:
            return self.is_own(request.frame.page)

        except PlaywrightError:
            # Playwright tells about the first request of a new tab before its frame.
            return True

    @staticmethod
    def _is_page(request: Request) -> bool:
        """
        Check if a request opens the page itself and not a frame in it.
        """
        try:
            return request.frame.parent_frame is None

        except PlaywrightError:
            # Playwright tells about the first request of a new tab before its frame.
            return True

    def _is_send(self, request: Request) -> bool:
        """
        Check if a request carries the last press to its site.
        """
        if monotonic() > self.sends_until:
            return False

        if request.is_navigation_request():
            return self._is_page(request)

        # A counter of visits is another site, it can stay without an answer for minutes.
        host: str = urlsplit(request.url).hostname or ''
        is_own: bool = host.split('.')[-2:] == self.pressed_host.split('.')[-2:]

        return is_own and request.method != 'GET'

    def _add(self, request: Request):
        """
        Remember a request that can change the page.
        """
        if request.resource_type not in LOADING_TYPES:
            return

        if not self._is_of_task(request):
            return

        self.started_at_by_request[request] = monotonic()
        if self._is_send(request):
            self.sent_requests.add(request)
            self.has_sent = self.has_sent or request.method != 'GET'

    def _receive(self, response: Response):
        """
        Mark a request as answered at its first bytes.
        """
        if response.request not in self.sent_requests:
            return

        self.sent_requests.remove(response.request)
        self.answered_at = monotonic()
        # A site checks a form with one request and sends it with the next one.
        if self.answered_at - self.pressed_at < self.max_chain_s:
            self.sends_until = max(self.sends_until, self.answered_at + 1.0)

    def _drop(self, request: Request):
        """
        Forget a request that has ended.
        """
        self.started_at_by_request.pop(request, None)
        self.sent_requests.discard(request)

    def attach(self):
        """
        Listen to the requests of the browser.
        """
        self.context.on('request', self._add)
        self.context.on('response', self._receive)
        self.context.on('requestfinished', self._drop)
        self.context.on('requestfailed', self._drop)

    def detach(self):
        """
        Stop to listen.
        """
        self.context.remove_listener('request', self._add)
        self.context.remove_listener('response', self._receive)
        self.context.remove_listener('requestfinished', self._drop)
        self.context.remove_listener('requestfailed', self._drop)

    def start_press(self, host: str):
        """
        Take the requests of the next seconds for what a press sends to its site.
        """
        self.pressed_host = host
        self.pressed_at = monotonic()
        self.sends_until = self.pressed_at + self.max_send_s
        self.has_sent = False

    def _is_waiting(self, limit_s: float) -> bool:
        """
        Check if a press has had no answer for less than a time.
        """
        return any(
            monotonic() - self.started_at_by_request[request] < limit_s
            for request in self.sent_requests
        )

    def is_sending(self) -> bool:
        """
        Check if it is worth to wait for the answer to a press.
        """
        return self._is_waiting(self.max_answer_s)

    def is_unanswered(self) -> bool:
        """
        Check if a press can still come through.
        """
        return self._is_waiting(self.max_silence_s)

    def is_drawing(self) -> bool:
        """
        Check if an answer has just come and the page still draws it.
        """
        return monotonic() - self.answered_at < self.draw_pause_s

    def is_loading(self) -> bool:
        """
        Check if a page waits for its server, a request of a chat stays open for minutes.
        """
        return self.is_sending() or self.is_drawing() or any(
            monotonic() - started_at < self.max_request_s
            for started_at in self.started_at_by_request.values()
        )

    async def wait_answer(self):
        """
        Wait until a page shows what its site has answered to the last press.
        """
        while self.is_sending() or self.is_drawing():
            await asyncio.sleep(self.poll_s)
