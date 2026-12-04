from loguru import logger

from antidetect.gui.constants import LOG_LINES_LIMIT
from antidetect.install import Installation
from antidetect.manager import ProfileEvent, ProfileManager
from antidetect.structures import ProfileStatus


class GuiState:
    """
    State shared by every open GUI tab.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.version: int = 0
        self.log_lines: list[str] = []
        self.log_count: int = 0
        self.checking_proxy_ids: set[str] = set()
        self.installation: Installation = Installation()
        self.latest_version: str | None = None
        manager.subscribe(self.on_profile_event)
        logger.add(
            self.write_log,
            level='INFO',
            format='{time:HH:mm:ss} {level:<7} {message} {extra}',
        )

    def mark_changed(self):
        """
        Make every open tab redraw its tables.
        """
        self.version += 1

    def on_profile_event(self, event: ProfileEvent):
        """
        Redraw tabs when a profile starts, stops or fails.
        """
        self.mark_changed()
        if event.message and event.status is ProfileStatus.FAILED:
            logger.warning(
                'Profile failed to start',
                profile_id=event.profile_id,
                error=event.message,
            )

    def write_log(self, message: str):
        """
        Keep a log line for the Logs page.
        """
        self.log_lines.append(message.rstrip())
        self.log_count += 1
        del self.log_lines[:-LOG_LINES_LIMIT]
