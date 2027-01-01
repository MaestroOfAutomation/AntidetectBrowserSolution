import json
import pickle
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from antidetect.gui.app_window import AppWindow
from antidetect.gui.native_place import PlaceWatcher, follow_window
from antidetect.gui.structures import AppWindowPlace, ScreenArea

MAIN_SCREEN = ScreenArea(x=0, y=0, width=1512, height=982)
RIGHT_SCREEN = ScreenArea(x=1512, y=-200, width=1920, height=1080)


class FakeWindow:
    """Окно pywebview: его двигают руками, а события приходят по одному."""

    def __init__(self, places: list[tuple[int, int, int, int]]):
        self.places = places
        self.events = SimpleNamespace(
            minimized=[],
            maximized=[],
            restored=[],
            shown=MagicMock(),
            closed=MagicMock(),
        )
        self.events.closed.wait = self.wait

    @property
    def place(self) -> tuple[int, int, int, int]:
        return self.places[0]

    def wait(self, timeout: float) -> bool:
        """Прошла секунда: окно уже на следующем месте, а после последнего закрыто."""
        self.places.pop(0)

        return not self.places

    width = property(lambda self: self.place[0])
    height = property(lambda self: self.place[1])
    x = property(lambda self: self.place[2])
    y = property(lambda self: self.place[3])


class CallList(list):
    """Событие pywebview: обработчики добавляют через '+='."""

    def __iadd__(self, call: object) -> 'CallList':
        self.append(call)

        return self


def write_place(data_path: Path, **changes: int | bool) -> AppWindow:
    """Окно, которое в прошлый раз закрыли на этом месте."""
    place = {'width': 1000, 'height': 700, 'x': 100, 'y': 50, 'is_maximized': False}
    window = AppWindow(data_path)
    window.path.write_text(json.dumps(place | changes))

    return window


@pytest.mark.parametrize(('screens', 'changes', 'expected'), [
    ([MAIN_SCREEN], {}, (1000, 700, 100, 50)),
    ([MAIN_SCREEN, RIGHT_SCREEN], {'x': 1700, 'y': -100}, (1000, 700, 1700, -100)),
    ([MAIN_SCREEN], {'x': 1700, 'y': -100}, (1000, 700, 512, 24)),
    ([MAIN_SCREEN], {'x': -900, 'y': 900}, (1000, 700, 0, 282)),
    ([MAIN_SCREEN], {'width': 2000, 'height': 1400}, (1512, 958, 0, 24)),
])
def test_window_opens_on_screen_of_mac(
    screens: list[ScreenArea],
    changes: dict[str, int],
    expected: tuple[int, int, int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Окно открывается где было, а без второго монитора целиком на главном."""
    monkeypatch.setattr('sys.platform', 'darwin')
    monkeypatch.setattr(AppWindow, '_list_mac_screens', staticmethod(lambda: screens))
    window_args = write_place(tmp_path, **changes).generate_args()
    assert tuple(window_args[name] for name in ('width', 'height', 'x', 'y')) == expected
    frame = pickle.loads(pickle.dumps(window_args))['screen'].frame
    assert (frame.origin, frame.size) == ((0.0, 0.0), (1512.0, 982.0))


@pytest.mark.parametrize(('dpi', 'free', 'changes', 'expected'), [
    (96, (0, 0, 1920, 1032), {}, (1000, 700, 100, 50)),
    (144, (0, 0, 1920, 1032), {}, (1000, 688, 100, 0)),
    (96, (0, 0, 1920, 1032), {'x': 3000, 'y': 2000}, (1000, 700, 920, 332)),
    (96, (1920, 0, 3840, 1080), {'x': 2100, 'y': 60}, (1000, 700, 2100, 60)),
])
def test_window_opens_on_screen_of_windows(
    dpi: int,
    free: tuple[int, int, int, int],
    changes: dict[str, int],
    expected: tuple[int, int, int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Окно целиком на ближайшем мониторе без панели задач, при 150 % числа те же, что у pywebview."""
    user32 = MagicMock()
    user32.GetDpiForSystem.return_value = dpi

    def fill(monitor: object, info_link: object):
        info = info_link._obj
        info.free.left, info.free.top, info.free.right, info.free.bottom = free

    user32.GetMonitorInfoW.side_effect = fill
    user32.SetThreadDpiAwarenessContext.return_value = 7
    user32.MonitorFromRect.return_value = 5
    monkeypatch.setattr('sys.platform', 'win32')
    monkeypatch.setattr('ctypes.windll', SimpleNamespace(user32=user32), raising=False)
    window_args = write_place(tmp_path, is_maximized=True, **changes).generate_args()
    assert tuple(window_args[name] for name in ('width', 'height', 'x', 'y')) == expected
    assert window_args['maximized']
    contexts = [call.args[0].value for call in user32.SetThreadDpiAwarenessContext.call_args_list]
    assert contexts[1] == 7


@pytest.mark.parametrize('text', ['', '[]', '{"width": 1000}', '{"side": 1}', 'null'])
def test_broken_place_is_usual_window(text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Испорченный файл места не мешает открыть окно."""
    monkeypatch.setattr('sys.platform', 'darwin')
    window = AppWindow(tmp_path)
    window.path.write_text(text)
    assert window.generate_args() == {}


def watch(window: FakeWindow, path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, int | bool]:
    """Последнее место, которое записал процесс окна."""
    for name in ('minimized', 'maximized', 'restored'):
        setattr(window.events, name, CallList())
    monkeypatch.setattr('sys.platform', 'win32')
    PlaceWatcher(window=window, path=path).watch()

    return json.loads(path.read_text(encoding='utf-8'))


def test_place_is_saved_when_window_stands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Место пишется, когда окно отпустили: на ходу оно каждый раз другое."""
    start, moving, end = (1280, 860, 0, 0), (1280, 860, 40, 10), (1100, 700, 80, 20)
    path = tmp_path / 'window-place.json'
    assert watch(FakeWindow([start, moving, end, end]), path, monkeypatch) == {
        'width': 1100,
        'height': 700,
        'x': 80,
        'y': 20,
        'is_maximized': False,
    }
    assert watch(FakeWindow([start, moving]), path, monkeypatch)['x'] == 0


@pytest.mark.parametrize(('event_name', 'is_maximized'), [('minimized', False), ('maximized', True)])
def test_whole_screen_keeps_place_before(
    event_name: str,
    is_maximized: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Развёрнутое окно помнит, куда вернуться, а свёрнутое Windows уносит на -32000, и это не место."""
    start, away = (1000, 700, 60, 40), (160, 28, -32000, -32000)
    window = FakeWindow([start, away, away, away])
    wait = window.wait

    def wait_and_send(timeout: float) -> bool:
        is_closed = wait(timeout)
        if len(window.places) == 3:
            for call in getattr(window.events, event_name):
                call()

        return is_closed

    window.events.closed.wait = wait_and_send
    place = watch(window, tmp_path / 'window-place.json', monkeypatch)
    assert AppWindowPlace(**place) == AppWindowPlace(
        width=1000,
        height=700,
        x=60,
        y=40,
        is_maximized=is_maximized,
    )


def test_window_that_never_opens_saves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Окно не показалось: прежнее место в файле остаётся."""
    window = SimpleNamespace(events=SimpleNamespace(shown=Event()))
    monkeypatch.setattr(window.events.shown, 'wait', lambda timeout: False)
    monkeypatch.setitem(sys.modules, 'webview', SimpleNamespace(windows=[window]))
    path = tmp_path / 'window-place.json'
    follow_window(place_path=str(path), title_by_action={})
    assert not path.exists()
