import json
import subprocess
from functools import lru_cache
from pathlib import Path

from loguru import logger
from pydantic import JsonValue

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.constants import ABS_FEATURES_VERSION
from antidetect.structures import BrowserKind, Settings


class AbsFeatures:
    """
    Abilities of the installed abs that its version does not tell.
    """

    def __init__(self, settings: Settings):
        self.setup: ChromeSetup = ChromeSetup(settings)

    @staticmethod
    @lru_cache(maxsize=4)
    def _ask(abs_path: str, changed_at_ns: int) -> frozenset[str]:
        """
        Return what abs says about itself: '{"version": "160...", "features": ["passkey_store"]}'.
        """
        completed: subprocess.CompletedProcess[str] = subprocess.run(
            [abs_path, '--fingerprint-capabilities', '--version'],
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        capabilities: dict[str, JsonValue] = json.loads(completed.stdout)

        # Builds without any of them have no such key.
        return frozenset(capabilities.get('features', []))

    def list_names(self) -> frozenset[str]:
        """
        Return the names of the abilities, none for an older abs.
        """
        version: str = self.setup.find_browser_version(BrowserKind.ABS) or ''
        # Trap: chrome.exe of an older build opens a window on '--version'.
        if (AbsInstallation.parse_version(version) or ()) < ABS_FEATURES_VERSION:
            return frozenset()

        abs_path: str | None = self.setup.find_abs_path()
        if not abs_path:
            return frozenset()

        try:
            return self._ask(
                abs_path=abs_path,
                changed_at_ns=Path(abs_path).stat().st_mtime_ns,
            )

        except (OSError, ValueError, subprocess.SubprocessError) as error:
            # An older build answers with its version only: 'Chromium 160.0.8195.85'.
            logger.info('Features of abs not known', error=str(error)[:300])

            return frozenset()
