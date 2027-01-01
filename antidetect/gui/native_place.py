import json
import sys
from pathlib import Path
from threading import Event
from typing import NamedTuple

from antidetect.gui.native_menu import set_menu_titles
from antidetect.store import Store


class MacPoint(NamedTuple):
    """
    NSPoint for the process of the app window.
    """
    x: float
    y: float


class MacSize(NamedTuple):
    """
    NSSize for the process of the app window.
    """
    width: float
    height: float


class MacFrame(NamedTuple):
    """
    NSRect for the process of the app window.
    """
    origin: MacPoint
    size: MacSize


class MacScreen(NamedTuple):
    """
    Screen from whose top left corner pywebview counts the place of a window.
    """
    frame: MacFrame


class PlaceWatcher:
    """
    Size and place of the app window, written in its own process for the next start.
    """

    def __init__(self, window: object, path: Path):
        self.window = window
        self.path: Path = path
        self.is_normal: bool = True
        self.is_maximized: bool = False
        self.saved: dict[str, int | bool] = {}
        self.look_interval_s: float = 1.0

    def _read_mac_place(self) -> dict[str, int]:
        """
        Return the place of the window from the top left corner of the main screen.
        """
        from AppKit import NSScreen

        # Trap: pywebview counts 'y' from the screen with the focus, not always the main one.
        frame = self.window.native.frame()
        main_height: float = NSScreen.screens()[0].frame().size.height

        return {
            'width': int(frame.size.width),
            'height': int(frame.size.height),
            'x': int(frame.origin.x),
            'y': int(main_height - frame.origin.y - frame.size.height),
        }

    def _read_place(self) -> dict[str, int]:
        """
        Return the size and the place of the window now.
        """
        if sys.platform == 'darwin':
            return self._read_mac_place()

        return {
            'width': self.window.width,
            'height': self.window.height,
            'x': self.window.x,
            'y': self.window.y,
        }

    def _take_minimized(self):
        """
        Stop reading the place, Windows moves a minimized window to -32000.
        """
        self.is_normal = False

    def _take_maximized(self):
        """
        Stop reading the place, on macOS the window has the full screen and opens without it.
        """
        self.is_normal = False
        self.is_maximized = sys.platform != 'darwin'

    def _take_restored(self):
        """
        Read the place again.
        """
        self.is_normal = True
        self.is_maximized = False

    def _save(self, place: dict[str, int]):
        """
        Write a place that differs from the one in the file.
        """
        record: dict[str, int | bool] = place | {'is_maximized': self.is_maximized}
        if record == self.saved:
            return

        Store.write_atomic(path=self.path, text=json.dumps(record))
        self.saved = record

    def watch(self):
        """
        Save the place once the window stands still, until it closes.
        """
        events = self.window.events
        events.minimized += self._take_minimized
        events.maximized += self._take_maximized
        events.restored += self._take_restored
        closed: Event = events.closed
        place: dict[str, int] = self._read_place()
        last: dict[str, int] = place
        while not closed.wait(self.look_interval_s):
            if self.is_normal:
                seen: dict[str, int] = self._read_place()
                place = seen if seen == last else place
                last = seen
            try:
                self._save(place)

            except OSError:
                continue


def follow_window(place_path: str, title_by_action: dict[str, str]):
    """
    Name the menu of the app window and remember its place, in the process of the window.
    """
    import webview

    if title_by_action:
        set_menu_titles(title_by_action)
    window: webview.Window = webview.windows[0]
    if window.events.shown.wait(timeout=60):
        PlaceWatcher(window=window, path=Path(place_path)).watch()
