import asyncio
import random
from time import monotonic


class Clock:
    """
    Time of a warm-up with the pauses of its person.
    """

    def __init__(self):
        self.ends_at: float = monotonic()

    @property
    def left_s(self) -> float:
        """
        Return the seconds until the end, 0 after it.
        """
        return max(0.0, self.ends_at - monotonic())

    def start(self, duration_s: float):
        """
        Set the end of the warm-up.
        """
        self.ends_at = monotonic() + duration_s

    async def pause(self, least_s: float, most_s: float):
        """
        Wait like a person, whose short pauses are more frequent than the long ones.
        """
        pause_s: float = random.triangular(
            least_s,
            most_s,
            least_s + (most_s - least_s) * 0.25,
        )
        await asyncio.sleep(min(pause_s, self.left_s))
