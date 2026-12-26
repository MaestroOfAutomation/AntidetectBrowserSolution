"""Прогрев из командной строки и из Python: своя служба в той же папке данных, браузеры подставные."""
import signal
import sys
import threading
from collections.abc import Iterator
from functools import partial
from pathlib import Path

import pytest

from antidetect.browser import ChromeSetup
from antidetect.library import LoopThread
from antidetect.profiles import Profiles
from antidetect.store import ProfileNotFoundError
from antidetect.structures import BrowserKind, SiteCookie
from antidetect.warm_up.service import ProfileBusyError
from antidetect.warm_up.structures import Deed, DeedKind, WarmUpStatus
from antidetect.warm_up.visitor import WarmUpError
from tests.test_cli import run_cli
from tests.warm_up_browser import BERLIN, WarmUpStand


@pytest.fixture
def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WarmUpStand:
    """Подставные браузеры, каждый прогрев кончается сразу после своих дел."""
    stand = WarmUpStand(tmp_path, monkeypatch)
    stand.ending.set()

    return stand


def test_command_tells_what_profiles_do(stand: WarmUpStand, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Каждое дело своей строкой с именем профиля, в конце итог. Настройки доходят до прогрева."""
    stand.cookies = [SiteCookie(name=name, value='x', domain='shop.example') for name in ('old', 'SID', 'PREF')]
    stand.deeds += [Deed(kind=DeedKind.SITE, text=name, problem='no time left') for name in ('a.example', 'b.example')]
    stand.add_profile('shop-1')
    output = run_cli(
        monkeypatch, tmp_path, 'warm-up', 'shop-1', '--minutes', '5', '--headless', '--no-videos',
        '--search', 'camping with a dog', '--site', 'https://shop.example/sale', '--site', 'kicker.example',
    )
    assert output.splitlines() == [
        'shop-1: Searched how to cook salmon',
        'shop-1: Read chefkoch.de',
        'shop-1: Skipped shop.example: asks for a captcha',
        'shop-1: Watched How to tie a tie',
        'shop-1: Skipped a.example, b.example: no time left',
        'shop-1: Done: 1 search, 1 site, 1 video, 2 new cookies',
    ]
    assert stand.launches[0]['headless'] is True
    plan = stand.visitors[0].run.plan
    assert (plan.minutes, plan.videos, plan.searches, plan.sites) == (
        5, False, ['camping with a dog'], ['shop.example', 'kicker.example'],
    )


def test_command_skips_refused_profile(stand: WarmUpStand, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Один из профилей потерял прокси, у другого нет браузера: остальные прогреты, код ошибки 1."""

    def check_browser(_setup: ChromeSetup, browser: BrowserKind) -> str | None:
        return 'Google Chrome is not installed' if browser is BrowserKind.CHROME else None

    monkeypatch.setattr(ChromeSetup, 'check_browser', check_browser)
    stand.add_profile('lost', geo=BERLIN, browser=BrowserKind.ABS)
    stand.add_profile('chrome', browser=BrowserKind.CHROME)
    stand.add_profile('good', browser=BrowserKind.ABS)
    with pytest.raises(SystemExit, match='1'):
        run_cli(monkeypatch, tmp_path, 'warm-up', 'lost', 'chrome', 'good')
    errors = [line for line in capsys.readouterr().err.splitlines() if line.startswith('error: ')]
    assert errors == [
        'error: lost has no proxy now, and sites know it from DE Berlin: give it a proxy or allow a new exit',
        'error: chrome: Google Chrome is not installed',
    ]
    assert [launch['name'] for launch in stand.launches] == ['good']


def test_command_reports_failure(stand: WarmUpStand, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Прогрев не удался: причина в stderr, код ошибки 1."""
    stand.error = WarmUpError('Nothing opens: net::ERR_TUNNEL_CONNECTION_FAILED')
    stand.add_profile('shop-1')
    with pytest.raises(SystemExit, match='1'):
        run_cli(monkeypatch, tmp_path, 'warm-up', 'shop-1')
    assert 'error: shop-1: Nothing opens: net::ERR_TUNNEL_CONNECTION_FAILED' in capsys.readouterr().err.splitlines()


@pytest.fixture
def interrupt_key() -> Iterator[None]:
    """Ctrl+C работает, даже если тесты запущены в фоне: оболочка отключает его у фонового процесса."""
    handler = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, handler)


@pytest.mark.usefixtures('interrupt_key')
@pytest.mark.parametrize('signal_name', [
    'SIGINT',
    pytest.param('SIGTERM', marks=pytest.mark.skipif(sys.platform == 'win32', reason='Windows has no SIGTERM of another program')),
])
def test_interrupted_command_closes_browsers(
    stand: WarmUpStand,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_name: str,
):
    """Ctrl+C и docker stop посреди прогрева: открытый браузер закрыт, ждавший профиль не открылся, код как у других команд."""
    stand.ending.clear()
    for name in ('shop-1', 'shop-2'):
        stand.add_profile(name)
    monkeypatch.setattr(stand, 'on_work', partial(signal.raise_signal, signal.Signals[signal_name]))
    with pytest.raises(SystemExit, match='130'):
        run_cli(monkeypatch, tmp_path, 'warm-up', 'shop-1', 'shop-2', '--parallel', '1')
    assert [launch['name'] for launch in stand.launches] == ['shop-1']
    assert [session.context.is_closed for session in stand.session_by_profile.values()] == [True]


@pytest.mark.parametrize(('argv', 'text'), [
    (['--minutes', '0'], 'error: minutes: Input should be greater than or equal to 1'),
    (['--parallel', '0'], 'error: parallel: Input should be greater than or equal to 1'),
    (['--site', 'file:///etc/passwd'], 'error: sites: "file:///etc/passwd" is not a site. Write one like shop.example.'),
])
def test_command_explains_wrong_option(stand: WarmUpStand, tmp_path: Path, monkeypatch, capsys, argv: list[str], text: str):
    """Неверное число или адрес: одна строка вместо отчёта pydantic, ни один браузер не открылся."""
    stand.add_profile('shop-1')
    with pytest.raises(SystemExit, match='1'):
        run_cli(monkeypatch, tmp_path, 'warm-up', 'shop-1', *argv)
    assert capsys.readouterr().err.splitlines() == [text]
    assert stand.launches == []


def test_script_gets_warm_ups(stand: WarmUpStand, tmp_path: Path):
    """Python ждёт конца и отдаёт прогревы в порядке имён, браузеры закрыты."""
    for name in ('shop-1', 'shop-2'):
        stand.add_profile(name)
    runs = Profiles(tmp_path).warm_up('shop-2', 'shop-1', minutes=5, headless=True)
    assert [(run.profile_name, run.status, run.search_count) for run in runs] == [
        ('shop-2', WarmUpStatus.DONE, 1),
        ('shop-1', WarmUpStatus.DONE, 1),
    ]
    assert all(session.context.is_closed for session in stand.session_by_profile.values())


def test_script_starts_all_or_nothing(stand: WarmUpStand, tmp_path: Path):
    """Опечатка в имени или в настройке и занятый профиль: исключение, ни одного браузера не осталось."""
    stand.add_profile('shop-1')
    profiles = Profiles(tmp_path)
    with pytest.raises(ProfileNotFoundError, match='shop-9'):
        profiles.warm_up('shop-1', 'shop-9')
    with pytest.raises(ValueError, match='minuts'):
        profiles.warm_up('shop-1', minuts=5)
    with pytest.raises(ProfileBusyError, match='shop-1 is warming up already'):
        profiles.warm_up('shop-1', 'shop-1')
    assert all(session.context.is_closed for session in stand.session_by_profile.values())


def test_interrupted_script_closes_browsers(stand: WarmUpStand, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Ctrl+C прерывает только ожидание, браузер прогрева за ним закрывается."""
    stand.ending.clear()
    stand.add_profile('shop-1')
    working, run = threading.Event(), LoopThread.run
    monkeypatch.setattr(stand, 'on_work', working.set)

    def interrupt(loop_thread: LoopThread, coroutine) -> object:
        if coroutine.__name__ != 'run':
            return run(loop_thread, coroutine)

        threading.Thread(target=run, args=(loop_thread, coroutine), daemon=True).start()
        assert working.wait(5.0)
        raise KeyboardInterrupt

    monkeypatch.setattr(LoopThread, 'run', interrupt)
    with pytest.raises(KeyboardInterrupt):
        Profiles(tmp_path).warm_up('shop-1')
    [session] = stand.session_by_profile.values()
    assert session.context.is_closed
