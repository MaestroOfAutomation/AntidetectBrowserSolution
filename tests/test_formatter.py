from datetime import timedelta

import pytest

from antidetect.gui.formatter import Formatter
from antidetect.structures import utc_now


@pytest.mark.parametrize(
    ('elapsed', 'text'),
    [
        (timedelta(seconds=20), 'just started'),
        (timedelta(minutes=5), 'for 5 min'),
        (timedelta(hours=2, minutes=10), 'for 2 h 10 min'),
        (timedelta(days=3, hours=4), 'for 3 d 4 h'),
    ],
)
def test_uptime_by_elapsed_time(elapsed: timedelta, text: str):
    """Сколько работает браузер — в строке профиля: минуты, часы, дни."""
    assert Formatter.uptime(utc_now() - elapsed) == text
