"""
Hand of the person of a profile: how fast it types and moves, how long it presses and rests.
"""
import math
import random
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from antidetect.constants import (
    HAND_TRAITS,
    MAX_PRESS_MS,
    OVERSHOOT_SHARE,
    OWN_KEY_SPREAD,
    OWN_PAIR_SPREAD,
)
from antidetect.structures import HandPause, HandTrait


class ProfileHand:
    """
    Habits of the person of a profile, a little different at each start.
    """

    def __init__(
        self,
        seed: int,
        start_seed: int,
        os: str,
        settings: dict[str, Any],
    ):
        from myuri import (
            MyuriSettings,
            default_settings,
            profile_from_seed,
            resolve_settings,
        )

        average: MyuriSettings = default_settings()
        variation: float = resolve_settings(settings).variation
        self.seed: int = seed
        self.start_seed: int = start_seed
        self.strength: float = variation / average.variation
        self.path_bend: float = self._draw_factor('path_bend')
        self.press_rest: float = self._draw_factor('press_rest')
        self.press_hold: float = self._draw_factor('press_hold')
        self.key_hold: float = self._draw_factor('key_hold')
        self.pause: float = self._draw_factor('pause')
        self.overshoot_share: float = (
            OVERSHOOT_SHARE * self._draw_factor('overshoot')
        )
        own_overshoot: dict[str, Any] | None = settings.get('overshoot')
        if own_overshoot and own_overshoot.get('threshold') is not None:
            self.overshoot_share = 1.0
        habits: dict[str, Any] = asdict(
            profile_from_seed(
                seed,
                {'variation': variation},
                os,
            ),
        )
        habits['overshoot']['threshold'] = average.overshoot.threshold
        habits['mouse']['speed_factor'] = self._draw_factor('move_speed')
        habits['scroll']['speed_factor'] = self._draw_factor('scroll_speed')
        habits['typing']['wpm'] = (
            average.typing.wpm * self._draw_factor('typing_speed')
        )
        self.settings: dict[str, Any] = self._lay_over(
            habits=habits,
            settings=settings,
        )

    def _draw_factor(self, name: str) -> float:
        """
        Draw a habit of the person of the seed, with its drift at this start.
        """
        trait: HandTrait = HAND_TRAITS[name]
        person: random.Random = random.Random(f'{self.seed}-{name}')
        factor: float = 0.0
        while not trait.low <= factor <= trait.high:
            factor = trait.median * person.lognormvariate(0.0, trait.spread)
        start: random.Random = random.Random(f'{self.start_seed}-{name}-start')
        factor *= start.lognormvariate(0.0, trait.drift)

        return min(max(factor ** self.strength, trait.low), trait.high)

    @classmethod
    def _lay_over(
        cls,
        habits: dict[str, Any],
        settings: dict[str, Any],
    ) -> dict[str, Any]:
        """
        Lay the settings of a script over the habits, myuri skips a setting that is None.
        """
        merged: dict[str, Any] = dict(habits)
        for name, value in settings.items():
            if value is None:
                continue

            merged[name] = value
            if isinstance(value, dict) and isinstance(habits.get(name), dict):
                merged[name] = cls._lay_over(
                    habits=habits[name],
                    settings=value,
                )

        return merged

    def determine_key_hold(self, code: str) -> float:
        """
        Determine how much longer than the average person this one holds a key.
        """
        person: random.Random = random.Random(f'{self.seed}-{code}')
        own_hold: float = person.lognormvariate(0.0, OWN_KEY_SPREAD)

        return self.key_hold * own_hold ** self.strength

    def determine_key_gap(self, previous_key: str, key: str) -> float:
        """
        Determine how much longer than the average person this one takes from a key to the next.
        """
        pair: str = f'{previous_key}-{key}'.lower()
        person: random.Random = random.Random(f'{self.seed}-{pair}')
        own_gap: float = person.lognormvariate(
            -OWN_PAIR_SPREAD ** 2 / 2,
            OWN_PAIR_SPREAD,
        )

        return own_gap ** self.strength

    def determine_rest_ms(self, planned_ms: float) -> float:
        """
        Determine how long the person rests on a button for which myuri plans a rest.
        """
        # Source: SapiMouse, 58 ms are the middle of the rests of people, their logarithm has a
        # spread of 0.8. The rests of myuri have 41 ms and 1.34, no habit shows through that.
        rest_ms: float = 58.0 * (planned_ms / 41.0) ** 0.6

        return rest_ms * self.press_rest

    def determine_press_ms(self, planned_ms: float) -> float:
        """
        Determine how long the person holds a button that myuri holds for a planned time.
        """
        hold_ms: float = planned_ms * self.press_hold
        if hold_ms <= MAX_PRESS_MS:
            return hold_ms

        return max(2 * MAX_PRESS_MS - hold_ms, MAX_PRESS_MS / 3)

    @staticmethod
    def draw_height(
        y: float,
        top: float,
        height: float,
        side: float,
        rng: Callable[[], float],
    ) -> float:
        """
        Draw how high a press lands in a button, `side` goes from -1.0 to 1.0 along its width.
        """
        from myuri import gaussian

        middle: float = top + height / 2
        # `border-radius: 50%`: Chrome gives a press in the corner to what is behind the button.
        limit: float = 0.42 * height * math.sqrt(max(1.0 - side ** 2, 0.0))
        spread: float = min(0.12 * height, 9.0)
        offset: float = y - middle + gaussian(rng, 0.0, spread)

        return middle + min(max(offset, -limit), limit)

    @staticmethod
    def draw_near(
        middle: float,
        size: float,
        rng: Callable[[], float],
    ) -> int:
        """
        Draw a place near the middle of a side of an element.
        """
        from myuri import gaussian

        spread: float = min(0.04 * size, 4.0)
        offset: float = gaussian(rng, 0.0, spread)
        limit: float = 2 * spread

        return round(middle + min(max(offset, -limit), limit))

    def draw_pause_ms(
        self,
        pause: HandPause,
        rng: Callable[[], float],
    ) -> float:
        """
        Draw a pause between two actions, none for a script that has turned off those of typing.
        """
        from myuri import gaussian

        typing_pauses: dict[str, float] = self.settings['typing']['pauses']
        if not typing_pauses['rate']:
            return 0.0

        spread: float = math.exp(gaussian(rng, 0.0, pause.spread))
        pause_ms: float = pause.median_ms * self.pause * spread

        return typing_pauses['length'] * min(
            max(pause_ms, pause.low_ms),
            pause.high_ms,
        )
