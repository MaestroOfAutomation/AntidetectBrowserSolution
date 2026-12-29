import zlib
from collections import Counter
from collections.abc import Iterable

from antidetect.constants import NO_PROFILE_COLOR, PROFILE_COLORS
from antidetect.structures import Profile


class ProfileColors:
    """
    Colors that tell profiles apart in the app and in the frame of the browser.
    """

    def determine_name(self, profile: Profile) -> str:
        """
        Return the color of a profile, one of its id for a profile without it: 'teal'.
        """
        if profile.color == NO_PROFILE_COLOR or profile.color in PROFILE_COLORS:
            return profile.color

        names: list[str] = list(PROFILE_COLORS)

        return names[zlib.crc32(profile.profile_id.encode()) % len(names)]

    def determine_hex(self, profile: Profile) -> str:
        """
        Return the color of a profile for a style: '#1d8a8a', '' for a profile without a color.
        """
        name: str = self.determine_name(profile)

        return PROFILE_COLORS.get(name, '')

    @staticmethod
    def parse_chrome_color(color: str) -> int:
        """
        Parse a color the way Chrome keeps it, a signed number: '#1d8a8a' -> -14841206.
        """
        return (0xff000000 | int(color.removeprefix('#'), 16)) - 2 ** 32

    def draw(self, profiles: Iterable[Profile]) -> str:
        """
        Draw the color that the fewest profiles have.
        """
        count_by_name: Counter[str] = Counter(
            self.determine_name(profile)
            for profile in profiles
        )

        return min(PROFILE_COLORS, key=count_by_name.__getitem__)
