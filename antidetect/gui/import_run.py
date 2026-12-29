from collections.abc import AsyncGenerator
from contextlib import aclosing

from loguru import logger

from antidetect.gui.formatter import Formatter
from antidetect.gui.state import GuiState
from antidetect.moving.source import SourceError
from antidetect.structures import AddedProfile


class ProfileImportRun:
    """
    Import that goes on when its window is closed.
    """

    def __init__(
        self,
        state: GuiState,
        groups: AsyncGenerator[list[AddedProfile], None],
        total: int,
    ):
        self.state: GuiState = state
        self.groups: AsyncGenerator[list[AddedProfile], None] = groups
        self.total: int = total
        self.added: list[AddedProfile] = []
        self.problem: str = ''
        self.is_stopped: bool = False
        self.is_done: bool = False

    async def run(self):
        """
        Add the profiles until the end or until a person stops it.
        """
        try:
            async with aclosing(self.groups):
                async for added_profiles in self.groups:
                    self.added.extend(added_profiles)
                    self.state.mark_changed()
                    if self.is_stopped:
                        break

        except SourceError as error:
            self.problem = str(error)

        except Exception as error:
            logger.exception('Profiles not imported', added=len(self.added))
            self.problem = Formatter.save_error(error)

        finally:
            self.is_done = True
