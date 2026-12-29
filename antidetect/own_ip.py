from antidetect.constants import (
    LOST_PROXY_TEXT,
    OLD_PROXY_LOST_TEXT,
    OWN_IP_FORBIDDEN_TEXT,
    OWN_IP_THROWAWAY_TEXT,
)
from antidetect.store import Store
from antidetect.structures import GeoInfo, Profile


class LostProxyError(RuntimeError):
    """
    Profile without the proxy that sites know it by, nobody has allowed the IP of the computer.
    """


class OwnIpForbiddenError(RuntimeError):
    """
    Profile without a proxy while Settings open none with the IP of the computer.
    """


class OwnIpGuard:
    """
    Rules about browsers that show sites the IP of the computer.
    """

    def __init__(self, store: Store):
        self.store: Store = store

    def is_forbidden(self, profile: Profile) -> bool:
        """
        Check if Settings keep a profile without a proxy closed.
        """
        return (
            self.store.settings.never_own_ip
            and not profile.proxy_id
            and not profile.allows_own_ip
        )

    def is_refusal_over(self, profile: Profile, error: str) -> bool:
        """
        Check if an error says that Settings keep a profile closed, and they do not any more.
        """
        is_refusal: bool = error == OWN_IP_THROWAWAY_TEXT or error.endswith(
            OWN_IP_FORBIDDEN_TEXT.removeprefix('{profile}'),
        )

        return is_refusal and not self.is_forbidden(profile)

    def raise_if_forbidden(self, profile: Profile):
        """
        Raise when Settings keep a profile without a proxy closed.
        """
        if not self.is_forbidden(profile):
            return

        text: str = OWN_IP_FORBIDDEN_TEXT
        if profile.throwaway:
            text = OWN_IP_THROWAWAY_TEXT
        raise OwnIpForbiddenError(text.format(profile=profile.name))

    def find_known_geo(self, profile: Profile) -> GeoInfo | None:
        """
        Find the exit that sites know a profile by, None when they have not seen it yet.
        """
        if not profile.sticky_exit or not self.store.has_browser_data(profile):
            return None

        return profile.sticky_exit.geo

    def has_lost_proxy(self, profile: Profile) -> bool:
        """
        Check if a profile had a proxy, here or in another browser, and has none now.
        """
        if profile.proxy_id or profile.allows_own_ip:
            return False

        return profile.needs_proxy or bool(self.find_known_geo(profile))

    def check(self, profile: Profile, allow_own_ip: bool):
        """
        Raise when a start would show sites the IP of the computer and nobody has allowed that.
        """
        self.raise_if_forbidden(profile)
        if allow_own_ip or not self.has_lost_proxy(profile):
            return

        known_geo: GeoInfo | None = self.find_known_geo(profile)
        if not known_geo:
            raise LostProxyError(
                OLD_PROXY_LOST_TEXT.format(profile=profile.name),
            )

        raise LostProxyError(
            LOST_PROXY_TEXT.format(
                profile=profile.name,
                place=known_geo.place,
            ),
        )
