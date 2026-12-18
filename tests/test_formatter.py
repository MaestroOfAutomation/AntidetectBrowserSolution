from datetime import timedelta

import pytest

from antidetect.gui.formatter import Formatter
from antidetect.structures import Proxy, utc_now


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


def test_proxy_parts_hide_password():
    """Для таблицы адрес делится на хост и логин без пароля."""
    proxy = Proxy(scheme='socks5', host='203.0.113.7', port=1080, username='alice', password='secret')
    assert Formatter.host_port(proxy) == '203.0.113.7:1080'
    assert Formatter.address(proxy) == 'socks5://alice@203.0.113.7:1080'
