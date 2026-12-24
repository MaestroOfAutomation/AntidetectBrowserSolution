"""
Mouse of the computer that a profile shows.
"""
from typing import Any

from antidetect.constants import WHEEL_SETTINGS_BY_OS


class ProfileMouse:
    """
    Mouse of a profile with the wheel of its system.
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
