import re
import tempfile
from collections.abc import Iterable
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from zoneinfo import available_timezones

from loguru import logger

from antidetect.constants import (
    REPORT_EMAIL_PATTERN,
    REPORT_HOME_PATTERN,
    REPORT_IP_PATTERN,
    REPORT_PROXY_PATTERN,
    REPORT_ZONE_PATTERN,
)
from antidetect.doctor import Doctor
from antidetect.store import Store
from antidetect.structures import HealthFact, HealthState, Proxy


class ProblemReport:
    """
    Lines of antidetect doctor for a complaint, without names, addresses and folders of a person.
    """

    def __init__(self, store: Store, doctor: Doctor):
        self.store: Store = store
        self.doctor: Doctor = doctor
        self.shortest_part: int = 3

    def _hide(self, text: str, parts: Iterable[str | None], word: str) -> str:
        """
        Put a word in place of every part of a text: 'Shop DE does not start' -> '<profile> does…'.
        """
        # Trap: the home folder of a container is '/', a name of a profile can be '8'.
        known_parts: list[str] = sorted(
            {
                part
                for part in parts
                if part and len(part) >= self.shortest_part
            },
            key=len,
            reverse=True,
        )
        if not known_parts:
            return text

        # 'Ann' is no part of 'channel', a folder has no such borders: '/private/var' and '/var'.
        pattern: str = '|'.join(
            rf'(?:(?<!\w)|(?=\W)){re.escape(part)}(?:(?!\w)|(?<=\W))'
            for part in known_parts
        )

        return re.sub(pattern, lambda _: word, text, flags=re.IGNORECASE)

    @staticmethod
    def _hide_zone(found: re.Match[str]) -> str:
        """
        Return the word in place of a time zone, 'Contents/MacOS' stays.
        """
        return '<time zone>' if found[0] in available_timezones() else found[0]

    @staticmethod
    def _hide_ip(found: re.Match[str]) -> str:
        """
        Return the word in place of an IP, '127.0.0.1' and '12:30:45' stay.
        """
        try:
            address: IPv4Address | IPv6Address = ip_address(found[0])

        except ValueError:
            return found[0]

        return found[0] if address.is_loopback else '<IP>'

    def _hide_folders(self, text: str) -> str:
        """
        Put words in place of the folders of the person.
        """
        folders: list[tuple[str, str]] = [
            (str(self.store.data_path), '<data folder>'),
            (tempfile.gettempdir(), '<temporary folder>'),
            (str(Path.home()), '~'),
        ]
        for folder, word in folders:
            # Windows doubles them in an OSError: "Access is denied: 'C:\\\\Users\\\\bob\\\\a.txt'".
            doubled_folder: str = folder.replace('\\', '\\\\')
            text = self._hide(
                text=text,
                parts=[doubled_folder, folder],
                word=word,
            )

        return re.sub(REPORT_HOME_PATTERN, '~', text)

    def _hide_private(self, text: str) -> str:
        """
        Put words in place of everything that belongs to the person.
        """
        proxies: list[Proxy] = [
            self.store.parse_proxy(entry)
            for entry in self.store.list_proxies()
        ]
        text = re.sub(REPORT_PROXY_PATTERN, '<proxy>', text)
        text = self._hide_folders(text)
        text = re.sub(REPORT_EMAIL_PATTERN, '<email>', text)
        text = re.sub(REPORT_ZONE_PATTERN, self._hide_zone, text)
        text = self._hide(
            text=text,
            parts=[
                part
                for proxy in proxies
                for part in (proxy.host, proxy.username, proxy.password)
            ],
            word='<proxy>',
        )
        text = self._hide(
            text=text,
            parts=[profile.name for profile in self.store.list_profiles()],
            word='<profile>',
        )
        text = self._hide(text=text, parts=[Path.home().name], word='<user>')

        return re.sub(REPORT_IP_PATTERN, self._hide_ip, text)

    async def write(self) -> str:
        """
        Check this computer and return the lines about it.
        """
        try:
            await self.doctor.examine()

        except Exception as error:
            logger.exception('Report has an unknown error')
            self.doctor.facts.append(
                HealthFact(
                    state=HealthState.FAILED,
                    name='report',
                    text=f'{type(error).__name__}: {error}',
                ),
            )

        return self._hide_private('\n'.join(fact.line for fact in self.doctor.facts))
