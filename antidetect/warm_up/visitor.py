from collections.abc import Callable

from patchright.async_api import BrowserContext, Page

from antidetect.warm_up.structures import Persona, WarmUpRun


class WarmUpError(RuntimeError):
    """
    Reason of a warm-up that cannot go on: 'No site opens: net::ERR_TUNNEL_CONNECTION_FAILED'.
    """


class Visitor:
    """
    Person of one warm-up, who searches, reads and watches in tabs of their own.
    """

    def __init__(
        self,
        context: BrowserContext,
        run: WarmUpRun,
        persona: Persona,
        on_change: Callable[[], None],
    ):
        self.context: BrowserContext = context
        self.run: WarmUpRun = run
        self.persona: Persona = persona
        self.on_change: Callable[[], None] = on_change
        self.pages: list[Page] = []

    async def work(self):
        """
        Visit places until the minutes of the plan are over.
        """
        raise NotImplementedError
