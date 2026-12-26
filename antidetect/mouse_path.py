"""
Way of the mouse between two places of a page as the hand of a profile goes it.
"""
import math
from bisect import bisect_right
from collections.abc import Callable
from itertools import pairwise
from typing import Any

from antidetect.hand import ProfileHand

Place = tuple[float, float]
PathPoint = tuple[float, float, float]


class PathPlanner:
    """
    Paths of the hand of a profile, none of them a recording of cursory as it is.
    """

    def __init__(
        self,
        os: str,
        hand: ProfileHand,
        rng: Callable[[], float],
    ):
        self.os: str = os
        self.hand: ProfileHand = hand
        self.rng: Callable[[], float] = rng
        self.speed_factor: float = hand.settings['mouse']['speed_factor']
        self.straight_bend: float = 0.15
        self.max_draws: int = 10

    def _draw(self, spread: float) -> float:
        """
        Draw a number around zero, at most two spreads away from it.
        """
        from myuri import gaussian

        drawn: float = gaussian(self.rng, 0.0, spread)

        return min(max(drawn, -2 * spread), 2 * spread)

    @staticmethod
    def _find_value(
        moment: float,
        moments: list[float],
        values: list[float],
    ) -> float:
        """
        Find the value at a moment on the line between its neighbours.
        """
        index: int = min(
            max(bisect_right(moments, moment), 1),
            len(moments) - 1,
        )
        length: float = moments[index] - moments[index - 1]
        share: float = (moment - moments[index - 1]) / length
        step: float = values[index] - values[index - 1]

        return values[index - 1] + min(share, 1.0) * step

    def _draw_swing(
        self,
        way: Place,
        speed_factor: float,
        bend: float,
        miss: float,
    ) -> list[PathPoint]:
        """
        Draw a swing of the hand as shares of its way, along it and aside, with the time in ms.
        """
        from myuri import Vector, plan_move

        # Source: cursory, 14 to 50 recordings for a move of 100-200 px. The same way from the login
        # to the password took one of them again at every eighth start.
        tilt: float = math.radians(25.0 * (2 * self.rng() - 1))
        side: float = 1.0 if self.rng() < 0.5 else -1.0
        way_x: float = way[0] * math.cos(tilt) - way[1] * math.sin(tilt)
        way_y: float = way[0] * math.sin(tilt) + way[1] * math.cos(tilt)
        # Trap: `plan_move` cuts a path at 0, the edge of a page.
        origin: float = 5000.0
        points: list[PathPoint] = plan_move(
            Vector(origin, origin),
            Vector(origin + way_x, origin + way_y),
            self.rng,
            os=self.os,
            move_speed=speed_factor,
            overshoot=False,
        )
        square: float = way_x ** 2 + way_y ** 2
        total_ms: float = points[-1][2]
        moments: list[float] = [0.0]
        alongs: list[float] = [0.0]
        asides: list[float] = [0.0]
        for point_x, point_y, at_ms in points:
            x: float = point_x - origin
            y: float = point_y - origin
            moments.append(at_ms / total_ms)
            alongs.append((x * way_x + y * way_y) / square)
            asides.append(side * (y * way_x - x * way_y) / square)

        haste: float = self._draw(0.1)
        jerk: float = self._draw(0.045)
        bow: float = self._draw(0.04)
        wave: float = self._draw(0.02)
        swing: list[PathPoint] = []
        for _, _, at_ms in points[:-1]:
            share: float = at_ms / total_ms
            angle: float = math.pi * share
            moment: float = share + haste * math.sin(angle)
            moment += jerk * math.sin(2 * angle)
            along: float = self._find_value(moment, moments, alongs)
            aside: float = self._find_value(moment, moments, asides)
            angle = math.pi * min(max(along, 0.0), 1.0)
            aside += bow * math.sin(angle) + wave * math.sin(2 * angle)
            along += miss * math.sin(math.pi * max(2 * share - 1.0, 0.0)) ** 2
            swing.append((along, bend * aside, at_ms))

        return [*swing, (1.0, 0.0, total_ms)]

    @staticmethod
    def _is_calm(swing: list[PathPoint], length: float) -> bool:
        """
        Check that a swing stays near its way.
        """
        # Source: cursory, every hundredth of its recordings for a move of 60 px makes a loop of
        # 170 px, and a menu that has opened under the mouse closes.
        aside_px: float = length * max(abs(aside) for _, aside, _ in swing)
        spare_px: float = length * max(
            max(along - 1.0, -along)
            for along, _, _ in swing
        )

        return (
            aside_px <= max(8.0, 0.3 * length)
            and spare_px <= max(8.0, 0.12 * length)
        )

    def _plan_swing(
        self,
        start: Place,
        end: Place,
        speed_factor: float,
        bend: float,
        miss: float = 0.0,
    ) -> list[PathPoint]:
        """
        Plan one swing of the hand between two places, `miss` is the share of it past the end.
        """
        length: float = math.dist(start, end)
        if length < 1.0:
            return [(*end, 0.0)]

        way_x: float = end[0] - start[0]
        way_y: float = end[1] - start[1]
        swing: list[PathPoint] = []
        for _ in range(self.max_draws):
            swing = self._draw_swing(
                way=(way_x, way_y),
                speed_factor=speed_factor,
                bend=bend,
                miss=miss,
            )
            if self._is_calm(swing=swing, length=length):
                break

        return [
            (
                start[0] + along * way_x - aside * way_y,
                start[1] + along * way_y + aside * way_x,
                at_ms,
            )
            for along, aside, at_ms in swing
        ]

    def _plan_two_swings(self, start: Place, end: Place) -> list[PathPoint]:
        """
        Plan a move that misses its end and comes back, with the overshoot settings of myuri.
        """
        overshoot: dict[str, Any] = self.hand.settings['overshoot']
        angle: float = 2 * math.pi * self.rng()
        radius: float = overshoot['radius'] * math.sqrt(self.rng())
        missed: Place = (
            end[0] + radius * math.cos(angle),
            end[1] + radius * math.sin(angle),
        )
        points: list[PathPoint] = self._plan_swing(
            start=start,
            end=missed,
            speed_factor=self.speed_factor,
            bend=self.hand.path_bend,
        )
        dwell: dict[str, float] = overshoot['dwell']
        spare_ms: float = max(dwell['max_ms'] - dwell['min_ms'], 0.0)
        back_ms: float = points[-1][2] + dwell['min_ms'] + spare_ms * self.rng()
        back: list[PathPoint] = self._plan_swing(
            start=missed,
            end=end,
            speed_factor=self.speed_factor * overshoot['correction_speed_factor'],
            bend=self.hand.path_bend,
        )

        return [*points, *((x, y, back_ms + at_ms) for x, y, at_ms in back)]

    def plan(self, start: Place, end: Place) -> list[PathPoint]:
        """
        Plan a move of the free hand, some of them go past their end.
        """
        is_long: bool = (
            math.dist(start, end) > self.hand.settings['overshoot']['threshold']
        )
        chance: float = self.rng() / self.hand.overshoot_share
        if is_long and chance < 1.0:
            return self._plan_two_swings(start=start, end=end)

        return self._plan_swing(
            start=start,
            end=end,
            speed_factor=self.speed_factor,
            bend=self.hand.path_bend,
            miss=0.04 + 0.06 * self.rng() if chance < 0.4 else 0.0,
        )

    def plan_straight(self, places: list[Place]) -> list[PathPoint]:
        """
        Plan a move through places with next to no bend.
        """
        points: list[PathPoint] = []
        start_ms: float = 0.0
        for start, end in pairwise(places):
            swing: list[PathPoint] = self._plan_swing(
                start=start,
                end=end,
                speed_factor=self.speed_factor,
                bend=self.straight_bend,
            )
            points.extend((x, y, start_ms + at_ms) for x, y, at_ms in swing)
            start_ms = points[-1][2]

        return points
