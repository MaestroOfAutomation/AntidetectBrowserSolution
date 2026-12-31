import sys

import pytest

from antidetect.sleep_guard import SleepGuard
from tests.conftest import wait_until

WAITING_PROGRAM = (sys.executable, '-c', 'import sys; sys.stdin.read()')


def test_windows_hears_only_changes(monkeypatch: pytest.MonkeyPatch, sleep_requests: list[bool]):
    """Задача и прогрев работают вместе: Windows узнаёт о начале первого и о конце последнего."""
    monkeypatch.setattr(sys, 'platform', 'win32')
    guard = SleepGuard()
    for is_needed, reason in [(False, 'task'), (True, 'task'), (True, 'warm-up'), (True, 'task'), (False, 'task'), (False, 'warm-up')]:
        guard.keep(is_needed=is_needed, reason=reason)
    assert sleep_requests == [True, False]


async def test_program_lives_as_long_as_work(monkeypatch: pytest.MonkeyPatch):
    """Программа системы, которая не даёт уснуть, живёт до конца работы, а у системы без неё ничего не падает."""
    monkeypatch.setattr(sys, 'platform', 'linux')
    commands = {'linux': (('no-such-program', 'cat'), WAITING_PROGRAM)}
    monkeypatch.setattr('antidetect.sleep_guard.AWAKE_COMMANDS_BY_PLATFORM', commands)
    guard = SleepGuard()
    guard.keep(is_needed=True, reason='task')
    [program] = guard.programs
    assert program.poll() is None
    guard.keep(is_needed=False, reason='task')
    assert guard.programs == []
    await wait_until(lambda: program.poll() is not None, 'программа осталась')
