"""
Mouse of the computer that a profile shows.
"""
import math
from collections.abc import Callable
from typing import Any, NamedTuple

from antidetect.constants import MAC_MOUSE_PLACES, WHEEL_SETTINGS_BY_OS
from antidetect.hand import ProfileHand
from antidetect.mouse_path import PathPlanner, PathPoint, Place
from antidetect.structures import PageScreen


class PageSide(NamedTuple):
    """
    Width or height of a page in CSS pixels, with the places of a mouse in one of them.
    """
    size: float
    places: float

    def determine_pixel(self, position: float) -> int:
        """
        Return the CSS pixel of a position, the last one of the page for a place out of it.
        """
        return math.floor(min(max(position, 0.0), self.size - 1))

    def snap(self, position: float) -> float:
        """
        Return the nearest place of the mouse on the page.
        """
        last: int = math.ceil(self.size * self.places - 0.001) - 1

        return min(max(round(position * self.places), 0), last) / self.places

    def pick(self, position: float, rng: Callable[[], float]) -> float:
        """
        Return a place in the CSS pixel of a position, the nearest one for a part of a pixel.
        """
        pixel: int = self.determine_pixel(position)
        first: int = math.ceil(pixel * self.places - 0.001)
        last: int = math.ceil((pixel + 1) * self.places - 0.001) - 1
        place: int = first + math.floor(rng() * (last - first + 1))
        if position % 1:
            place = min(max(round(position * self.places), first), last)

        return place / self.places


class ProfileMouse:
    """
    Mouse of a profile with the wheel and the places of its system.
    """

    def __init__(self, os: str, is_abs: bool):
        self.os: str = os
        self.is_abs: bool = is_abs

    def generate_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        """
        Return settings of myuri with the wheel of the system, a script can set its own.
        """
        # ABS on macOS gives a pixel the wheelDelta -3, as Chrome does for a touchpad.
        if self.is_abs and self.os == 'macos':
            return settings

        scroll: dict[str, Any] = settings.get('scroll', {})
        wheel: dict[str, Any] = scroll.get('wheel', {})

        return settings | {
            'scroll': {'device': 'mouse'} | scroll | {
                'wheel': WHEEL_SETTINGS_BY_OS[self.os] | wheel,
            },
        }

    def generate_move(
        self,
        start: tuple[float, float] | None,
        x: float,
        y: float,
        screen: PageScreen,
        rng: Callable[[], float],
        hand: ProfileHand,
        corners: list[Place] | None = None,
    ) -> list[tuple[str, float, float, float]]:
        """
        Generate the steps of a move into the CSS pixel of a point, none for a mouse that is there.
        """
        # Windows and X11 give whole pixels of the screen: `clientX` goes by 0.8 at 125 %.
        places: float = screen.pixel_ratio
        if self.os == 'macos':
            places = MAC_MOUSE_PLACES
        width: PageSide = PageSide(size=screen.width, places=places)
        height: PageSide = PageSide(size=screen.height, places=places)
        place: tuple[float, float] = start or (
            rng() * screen.width,
            rng() * screen.height,
        )
        pixel: tuple[int, int] = (
            width.determine_pixel(x),
            height.determine_pixel(y),
        )
        if start and pixel == (math.floor(start[0]), math.floor(start[1])):
            return []

        end: Place = (width.pick(x, rng=rng), height.pick(y, rng=rng))
        planner: PathPlanner = PathPlanner(os=self.os, hand=hand, rng=rng)
        points: list[PathPoint] = (
            planner.plan(start=place, end=end)
            if corners is None
            else planner.plan_straight([place, *corners, end])
        )
        steps: list[tuple[str, float, float, float]] = []
        for point_x, point_y, at_ms in points:
            previous: tuple[float, float] = place
            place = (width.snap(point_x), height.snap(point_y))
            # Chrome on macOS gives `pointermove` for a mouse that has not left its place too.
            if place != previous or self.os == 'macos':
                steps.append(('move', *place, at_ms))

        return steps
