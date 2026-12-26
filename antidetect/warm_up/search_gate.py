from collections import deque
from time import monotonic


class SearchGate:
    """
    Count of the searches of all warm-ups behind one exit IP.
    """

    def __init__(self):
        self.max_searches: int = 30
        self.count_period_s: float = 60 * 60.0  # 1 hour
        self.closed_period_s: float = 60 * 60 * 6.0  # 6 hours
        self.searched_at: deque[float] = deque()
        self.closed_until_by_name: dict[str, float] = {}

    def is_closed(self, name: str) -> bool:
        """
        Check if a site has refused this IP some hours ago: 'Google', 'YouTube'.
        """
        return self.closed_until_by_name.get(name, 0.0) > monotonic()

    def close(self, name: str):
        """
        Leave a site alone for some hours, it takes this IP for a robot.
        """
        self.closed_until_by_name[name] = monotonic() + self.closed_period_s

    def has_place(self) -> bool:
        """
        Check if this IP may search once more within the hour.
        """
        counted_from: float = monotonic() - self.count_period_s
        while self.searched_at and self.searched_at[0] < counted_from:
            self.searched_at.popleft()

        return len(self.searched_at) < self.max_searches

    def add_search(self):
        """
        Count a search.
        """
        self.searched_at.append(monotonic())
