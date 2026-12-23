import asyncio
import contextlib
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta

from loguru import logger

from antidetect.ai.constants import PAUSE_TEXTS
from antidetect.ai.model import ProviderError
from antidetect.ai.structures import AiRun, TroubleKind
from antidetect.structures import utc_now


class SourcePause:
    """
    Stop of the runs of a model whose AI answers nobody now.
    """

    def __init__(self, run: AiRun, error: ProviderError):
        self.source_id: str = run.source_id
        self.source_name: str = run.source_name
        self.model: str = run.model
        self.kind: TroubleKind = error.kind
        self.reason: str = error.reason
        self.next_try_at: datetime | None = None
        self.is_trying: bool = False
        self.is_called: asyncio.Event = asyncio.Event()
        self.worker: asyncio.Task[None] | None = None

    @property
    def key(self) -> tuple[str, str]:
        """
        Return the AI with its model, each model has its own limits.
        """
        return self.source_id, self.model

    @property
    def text(self) -> str:
        """
        Return what the person reads: 'OpenRouter has no money left. Add money and press Go on.'.
        """
        return PAUSE_TEXTS[self.kind].format(name=self.source_name)

    @property
    def needs_person(self) -> bool:
        """
        Check if the runs stand until the person does something.
        """
        return self.next_try_at is None

    @property
    def left_s(self) -> float | None:
        """
        Return the time until the next try, None when only the person can end the pause.
        """
        if not self.next_try_at:
            return None

        return max((self.next_try_at - utc_now()).total_seconds(), 0.0)


class PauseBook:
    """
    Pauses of the AIs that have no money, a refused key, a limit or no connection now.
    """

    def __init__(
        self,
        try_model: Callable[[SourcePause], Awaitable[None]],
        on_change: Callable[[], None],
    ):
        self.try_model: Callable[[SourcePause], Awaitable[None]] = try_model
        self.on_change: Callable[[], None] = on_change
        self.pause_by_key: dict[tuple[str, str], SourcePause] = {}
        self.trouble_counts: Counter[tuple[str, str]] = Counter()
        self.first_pause_s: float = 15.0
        self.max_limit_s: float = 600.0
        self.max_silence_s: float = 60.0

    def find(self, run: AiRun) -> SourcePause | None:
        """
        Return the pause of the AI that a run asks.
        """
        return self.pause_by_key.get((run.source_id, run.model))

    def _plan_try(self, pause: SourcePause, error: ProviderError):
        """
        Write into a pause why it lasts and when the AI is asked again.
        """
        pause.kind = error.kind
        pause.reason = error.reason
        pause.next_try_at = None
        count: int = self.trouble_counts[pause.key]
        self.trouble_counts[pause.key] += 1
        if error.kind.is_passing:
            longest_s: float = self.max_silence_s
            # OpenRouter counts refused questions too: 'free-models-per-day'.
            if error.kind is TroubleKind.LIMIT:
                longest_s = self.max_limit_s
            growing_s: float = self.first_pause_s * 2 ** min(count, 10)
            pause.next_try_at = utc_now() + timedelta(
                seconds=max(min(growing_s, longest_s), error.pause_s),
            )
        logger.warning(
            'AI does not answer, its runs wait',
            source=pause.source_name,
            model=pause.model,
            kind=pause.kind.value,
            reason=pause.reason,
        )

    def _end(self, pause: SourcePause):
        """
        Let the runs of an AI go on.
        """
        del self.pause_by_key[pause.key]
        logger.info(
            'AI answers again',
            source=pause.source_name,
            model=pause.model,
        )
        self.on_change()

    async def _try_worker(self, pause: SourcePause):
        """
        Ask an AI again after each pause or at the word of the person, until it answers.
        """
        while True:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(pause.left_s):
                    await pause.is_called.wait()
            pause.is_called.clear()
            pause.is_trying = True
            self.on_change()
            try:
                await self.try_model(pause)

            except ProviderError as error:
                pause.is_trying = False
                self._plan_try(pause=pause, error=error)
                self.on_change()
                continue

            except Exception:
                # Trap: the runs of a worker that has died would stand for ever.
                logger.exception('AI answers with an error', source=pause.source_name)

            self._end(pause)
            return

    def begin(self, run: AiRun, error: ProviderError):
        """
        Stop the runs of a model until its AI answers again, once for all of them.
        """
        if self.find(run):
            return

        pause: SourcePause = SourcePause(run=run, error=error)
        self._plan_try(pause=pause, error=error)
        self.pause_by_key[pause.key] = pause
        pause.worker = asyncio.create_task(self._try_worker(pause))
        self.on_change()

    def forget_troubles(self, run: AiRun):
        """
        Begin with a short pause again after an answer to a run.
        """
        self.trouble_counts.pop((run.source_id, run.model), None)

    def retry(self, source_id: str):
        """
        Ask an AI again now, its runs go on when it answers.
        """
        for pause in self.pause_by_key.values():
            if pause.source_id == source_id:
                pause.is_called.set()

    def drop_unused(self, runs: Iterable[AiRun]):
        """
        Forget the pauses that no run waits for any more.
        """
        used_keys: set[tuple[str, str]] = {
            (run.source_id, run.model)
            for run in runs
        }
        for key in self.pause_by_key.keys() - used_keys:
            self.pause_by_key.pop(key).worker.cancel()
