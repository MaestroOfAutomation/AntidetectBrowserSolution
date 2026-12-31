import asyncio
from collections import Counter
from collections.abc import Callable

from antidetect.ai.structures import AiRun


class RunSlot:
    """
    Place of a run among those that work at once.
    """

    def __init__(self, queue: 'RunQueue', run: AiRun, limit: int, is_continued: bool):
        self.queue: RunQueue = queue
        self.run: AiRun = run
        self.limit: int = limit
        self.is_continued: bool = is_continued
        self.has_begun: bool = False
        self.is_held: bool = False
        self.place: asyncio.Future[None] | None = None

    @property
    def is_waiting(self) -> bool:
        """
        Check if the run waits for a place.
        """
        return self.place is not None and not self.place.done()

    async def acquire(self):
        """
        Wait for a place.
        """
        self.place = asyncio.get_running_loop().create_future()
        self.queue.give_places()
        await self.place

    def release(self):
        """
        Give the place to another run, a second time changes nothing.
        """
        self.is_held = False
        self.queue.give_places()

    def leave(self):
        """
        Give the place and the profile away for good.
        """
        self.is_held = False
        self.queue.forget(self)
        self.queue.give_places()


class RunQueue:
    """
    Queue of the runs of all starts, a few of them work at once.
    """

    def __init__(
        self,
        is_paused: Callable[[AiRun], bool],
        on_work: Callable[[bool], None] | None = None,
    ):
        self.is_paused: Callable[[AiRun], bool] = is_paused
        self.on_work: Callable[[bool], None] | None = on_work
        self.slots: list[RunSlot] = []
        self.given_count: int = 0
        self.last_given_by_batch: dict[str, int] = {}
        self.max_open_count: int = 20

    def join(self, run: AiRun, limit: int, is_continued: bool) -> RunSlot:
        """
        Add a run whose start allows this many at once.
        """
        slot: RunSlot = RunSlot(
            queue=self,
            run=run,
            limit=limit,
            is_continued=is_continued,
        )
        self.slots.append(slot)

        return slot

    def forget(self, slot: RunSlot):
        """
        Remove a run that has ended.
        """
        self.slots.remove(slot)
        batch_id: str = slot.run.batch_id
        if not any(other.run.batch_id == batch_id for other in self.slots):
            self.last_given_by_batch.pop(batch_id, None)

    def find_blocking_run(self, run: AiRun) -> AiRun | None:
        """
        Return the run that uses the profile of a waiting one.
        """
        for slot in self.slots:
            is_other: bool = slot.has_begun and slot.run is not run
            if is_other and slot.run.profile_id == run.profile_id:
                return slot.run

        return None

    def needs_answers(self) -> bool:
        """
        Check if new runs have free places and wait only for the answers of a person.
        """
        limit: int = max(
            (
                slot.limit
                for slot in self.slots
                if slot.is_waiting or slot.is_held
            ),
            default=0,
        )
        held_count: int = sum(slot.is_held for slot in self.slots)
        # A Chrome that waits for an answer takes about 0.7 GB of memory.
        asking_count: int = sum(
            slot.has_begun and not slot.is_held and bool(slot.run.browser)
            for slot in self.slots
        )

        return held_count < limit and held_count + asking_count >= max(
            self.max_open_count,
            limit,
        )

    def _find_next(self) -> RunSlot | None:
        """
        Return the run that gets a free place, one that has begun goes first.
        """
        waiting: list[RunSlot] = [
            slot
            for slot in self.slots
            if slot.is_waiting and not self.is_paused(slot.run)
        ]
        working: list[RunSlot] = [slot for slot in self.slots if slot.is_held]
        limits: list[int] = [slot.limit for slot in (*waiting, *working)]
        if len(working) >= max(limits, default=0):
            return None

        can_begin: bool = not self.needs_answers()
        count_by_batch: Counter[str] = Counter(
            slot.run.batch_id
            for slot in working
        )
        used_ids: set[str] = {
            slot.run.profile_id
            for slot in self.slots
            if slot.has_begun
        }
        fitting: list[RunSlot] = [
            slot
            for slot in waiting
            if count_by_batch[slot.run.batch_id] < slot.limit
            and (
                slot.has_begun
                or (can_begin and slot.run.profile_id not in used_ids)
            )
        ]

        return min(
            fitting,
            key=lambda slot: (
                not (slot.has_begun or slot.is_continued),
                count_by_batch[slot.run.batch_id],
                self.last_given_by_batch.get(slot.run.batch_id, 0),
            ),
            default=None,
        )

    def give_places(self):
        """
        Give the free places to the runs that wait and say if any run works.
        """
        while slot := self._find_next():
            self.given_count += 1
            self.last_given_by_batch[slot.run.batch_id] = self.given_count
            slot.has_begun = True
            slot.is_held = True
            slot.place.set_result(None)
        if self.on_work:
            self.on_work(any(slot.is_held for slot in self.slots))
