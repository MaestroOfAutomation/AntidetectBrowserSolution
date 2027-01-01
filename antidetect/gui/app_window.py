import ctypes
import json
import sys
from ctypes import wintypes
from pathlib import Path

from antidetect.constants import WINDOW_PLACE_FILE
from antidetect.device import DisplayRect
from antidetect.gui.constants import NATIVE_WINDOW_SIZE
from antidetect.gui.native_place import MacFrame, MacPoint, MacScreen, MacSize
from antidetect.gui.structures import AppWindowPlace, ScreenArea


class MonitorInfo(ctypes.Structure):
    """
    MONITORINFO of GetMonitorInfoW on Windows.
    """
    _fields_ = [
        ('size', wintypes.DWORD),
        ('monitor', wintypes.RECT),
        ('free', wintypes.RECT),
        ('flags', wintypes.DWORD),
    ]


class AppWindow:
    """
    Place where the app window opens, the one that it had before.
    """

    def __init__(self, data_path: Path):
        self.path: Path = data_path / WINDOW_PLACE_FILE

    def _find_place(self) -> AppWindowPlace | None:
        """
        Find the last place, None at the first start and with a broken file.
        """
        try:
            return AppWindowPlace(**json.loads(self.path.read_text(encoding='utf-8')))

        except (OSError, TypeError, ValueError):
            return None

    @staticmethod
    def _list_mac_screens() -> list[ScreenArea]:
        """
        Return the screens of this Mac, the main one starts at 0, 0 and is the first.
        """
        core_graphics: ctypes.CDLL = ctypes.CDLL(
            '/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics',
        )
        core_graphics.CGDisplayBounds.restype = DisplayRect
        display_ids: ctypes.Array[ctypes.c_uint32] = (ctypes.c_uint32 * 16)()
        count: ctypes.c_uint32 = ctypes.c_uint32()
        core_graphics.CGGetActiveDisplayList(
            len(display_ids),
            display_ids,
            ctypes.byref(count),
        )
        rects: list[DisplayRect] = [
            core_graphics.CGDisplayBounds(display_id)
            for display_id in display_ids[:count.value]
        ]
        screens: list[ScreenArea] = [
            ScreenArea(
                x=int(rect.x),
                y=int(rect.y),
                width=int(rect.width),
                height=int(rect.height),
            )
            for rect in rects
        ]

        return sorted(
            screens,
            key=lambda screen: (screen.x, screen.y) != (0, 0),
        )

    def _generate_mac_args(self, place: AppWindowPlace) -> dict[str, object]:
        """
        Generate the place of the window on macOS, on the main screen when its own is away.
        """
        screens: list[ScreenArea] = self._list_mac_screens()
        if not screens:
            return {}

        screen: ScreenArea = max(
            screens,
            key=lambda screen: screen.measure_overlap(place),
        )
        # macOS API: CGDisplayBounds counts the menu bar too, 24 points of '1512x982'.
        fitted: AppWindowPlace = screen._replace(
            y=screen.y + 24,
            height=screen.height - 24,
        ).fit(place)
        main_size: MacSize = MacSize(
            width=float(screens[0].width),
            height=float(screens[0].height),
        )
        frame: MacFrame = MacFrame(origin=MacPoint(0.0, 0.0), size=main_size)

        return {
            'width': fitted.width,
            'height': fitted.height,
            'x': fitted.x,
            'y': fitted.y,
            'screen': MacScreen(frame),
        }

    @staticmethod
    def _find_windows_area(place: AppWindowPlace) -> ScreenArea:
        """
        Find the screen next to a window without its taskbar, in the units of pywebview.
        """
        user32: ctypes.CDLL = ctypes.windll.user32
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.MonitorFromRect.restype = ctypes.c_void_p
        # Trap: pywebview calls SetProcessDPIAware, this process does not. A screen of 1920x1080 at
        # 150 % has '1280x720' here and '1920x1080' there.
        old_context: int | None = user32.SetThreadDpiAwarenessContext(
            ctypes.c_void_p(-2),
        )
        try:
            scale: float = user32.GetDpiForSystem() / 96
            rect: wintypes.RECT = wintypes.RECT(
                int(place.x * scale),
                int(place.y * scale),
                int((place.x + place.width) * scale),
                int((place.y + place.height) * scale),
            )
            # Windows API: MONITOR_DEFAULTTONEAREST is 2.
            monitor: int = user32.MonitorFromRect(ctypes.byref(rect), 2)
            info: MonitorInfo = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
            user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info))

        finally:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old_context))
        free: wintypes.RECT = info.free

        return ScreenArea(
            x=int(free.left / scale),
            y=int(free.top / scale),
            width=int((free.right - free.left) / scale),
            height=int((free.bottom - free.top) / scale),
        )

    def _generate_windows_args(
        self,
        place: AppWindowPlace,
    ) -> dict[str, object]:
        """
        Generate the place of the window on Windows, on the nearest screen when its own is away.
        """
        area: ScreenArea = self._find_windows_area(place)
        fitted: AppWindowPlace = area.fit(place)

        return {
            'width': fitted.width,
            'height': fitted.height,
            'x': fitted.x,
            'y': fitted.y,
            'maximized': fitted.is_maximized,
        }

    @staticmethod
    def _generate_first_args() -> dict[str, object]:
        """
        Generate the place of the first window on Windows, maximized on a small screen.
        """
        # Workaround: pywebview leaves the place to Windows, and the window ends below the screen.
        # SM_CXFULLSCREEN and SM_CYFULLSCREEN of a screen of 1920x1080 at 150 % -> 1280 and 649.
        free_width: int = ctypes.windll.user32.GetSystemMetrics(16)
        free_height: int = ctypes.windll.user32.GetSystemMetrics(17)
        width, height = NATIVE_WINDOW_SIZE
        if free_width < width or free_height < height:
            return {'maximized': True}

        return {'x': (free_width - width) // 2, 'y': (free_height - height) // 2}

    def generate_args(self) -> dict[str, object]:
        """
        Generate the size and the place for pywebview, the whole window on a screen.
        """
        place: AppWindowPlace | None = self._find_place()
        if sys.platform == 'darwin':
            return self._generate_mac_args(place) if place else {}

        if sys.platform != 'win32':
            return {}

        return (
            self._generate_windows_args(place)
            if place
            else self._generate_first_args()
        )
