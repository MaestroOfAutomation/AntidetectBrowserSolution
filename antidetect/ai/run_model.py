from collections.abc import Callable
from time import monotonic

from antidetect.ai.model import ModelClient, ProviderError
from antidetect.ai.pause_book import PauseBook
from antidetect.ai.run_queue import RunSlot
from antidetect.ai.structures import AiRun, ModelReply, RunStatus, TroubleKind
from antidetect.structures import AiSource


class RunModel(ModelClient):
    """
    Model of a run whose questions wait while its AI answers nobody.
    """

    def __init__(
        self,
        run: AiRun,
        slot: RunSlot,
        pauses: PauseBook,
        get_source: Callable[[str, str], AiSource],
        on_change: Callable[[], None],
    ):
        super().__init__(url='', key='', model=run.model)
        self.run: AiRun = run
        self.slot: RunSlot = slot
        self.pauses: PauseBook = pauses
        self.get_source: Callable[[str, str], AiSource] = get_source
        self.on_change: Callable[[], None] = on_change
        self.paused_s: float = 0.0
        self.max_silent_count: int = 4

    def _take_source(self):
        """
        Take the address, the key and the model as the person has set them by now.
        """
        source: AiSource = self.get_source(
            self.run.source_id,
            self.run.source_name,
        )
        url: str = source.url.rstrip('/')
        if (url, self.run.model) != (self.url, self.model):
            self.can_see = True
            self.has_temperature = True
            self.is_thinking_forced = False
        self.url = url
        self.key = source.key
        self.model = self.run.model

    async def wait(self):
        """
        Give the place to another run while the AI of this one answers nobody.
        """
        if not self.pauses.find(self.run):
            return

        started_at: float = monotonic()
        status: RunStatus = self.run.status
        is_opening: bool = self.run.is_opening
        if status is RunStatus.RUNNING:
            self.run.status = RunStatus.WAITING
        self.run.is_opening = False
        self.on_change()
        self.slot.release()
        await self.slot.acquire()
        self.run.status = status
        self.run.is_opening = is_opening
        self.paused_s += monotonic() - started_at
        self.on_change()

    async def ask(
        self,
        prompt: str,
        text: str,
        picture: bytes | None = None,
        temperature: float | None = None,
    ) -> ModelReply:
        """
        Ask the model, the same question again after a pause of its AI.
        """
        silent_count: int = 0
        while True:
            await self.wait()
            try:
                self._take_source()
                reply: ModelReply = await super().ask(
                    prompt=prompt,
                    text=text,
                    picture=picture,
                    temperature=temperature,
                )

            except ProviderError as error:
                # Trap: a slow model answers the short question of a pause and never this one.
                silent_count += error.kind is TroubleKind.NETWORK
                if silent_count > self.max_silent_count:
                    raise

                self.run.cost_usd += error.cost_usd
                self.pauses.begin(run=self.run, error=error)
                continue

            self.pauses.forget_troubles(self.run)

            return reply
