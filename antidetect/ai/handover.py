import asyncio
from dataclasses import dataclass, field


@dataclass
class Handover:
    """
    Open page that a program outside has given to the person, with what they have to do there.
    """
    profile_name: str
    text: str
    is_back: asyncio.Event = field(default_factory=asyncio.Event)


class HandedOverError(Exception):
    """
    Page that the person has got while a program waited for its turn.
    """

    def __init__(self, handover: Handover):
        super().__init__(handover.text)
        self.handover: Handover = handover


class HandoverBook:
    """
    Profiles whose pages the person has now, no program touches them meanwhile.
    """

    def __init__(self):
        self.handover_by_profile: dict[str, Handover] = {}

    def ask(self, profile_id: str, profile_name: str, text: str):
        """
        Give the page of a profile to the person.
        """
        self.handover_by_profile[profile_id] = Handover(
            profile_name=profile_name,
            text=text,
        )

    def give_back(self, profile_id: str):
        """
        Let the programs go on with a profile.
        """
        handover: Handover | None = self.handover_by_profile.pop(
            profile_id,
            None,
        )
        if handover:
            handover.is_back.set()

    async def wait_back(
        self,
        profile_id: str,
        timeout_s: float,
    ) -> Handover | None:
        """
        Wait for the person and return what they still do when the time is over.
        """
        handover: Handover | None = self.handover_by_profile.get(profile_id)
        if not handover:
            return None

        try:
            async with asyncio.timeout(timeout_s):
                await handover.is_back.wait()

        except TimeoutError:
            return handover

        return None
