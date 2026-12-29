import csv
import io
from datetime import datetime

from antidetect.ai.result_files import FORMULA_PATTERN
from antidetect.store import Store
from antidetect.structures import GeoInfo, Profile, ProxyEntry


class ProfileTable:
    """
    CSV table of all profiles without passwords, cookies and links of proxies.
    """

    def __init__(self, store: Store):
        self.store: Store = store

    @staticmethod
    def _escape(cell: str) -> str:
        """
        Keep a text from being a formula: '=1+1' -> "'=1+1".
        """
        return f"'{cell}" if FORMULA_PATTERN.match(cell) else cell

    @staticmethod
    def _generate_time(moment: datetime | None) -> str:
        """
        Generate the local time that a spreadsheet takes for a date: '2026-12-29 02:04'.
        """
        return f'{moment.astimezone():%Y-%m-%d %H:%M}' if moment else ''

    def _generate_row(self, profile: Profile) -> dict[str, str]:
        """
        Generate the cells of a profile by their titles.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(profile.proxy_id)
        geo: GeoInfo | None = entry.check.geo if entry and entry.check else None
        cell_by_title: dict[str, str] = {
            'Name': profile.name,
            'Tags': ', '.join(profile.tags),
            'Proxy': self.store.parse_proxy(entry).masked if entry else '',
            'Exit IP': geo.ip if geo else '',
            'Country': geo.country_code if geo else '',
            'Browser': profile.browser.value,
            'Start pages': '\n'.join(profile.start_urls),
            'Notes': profile.notes,
            'Created': self._generate_time(profile.created_at),
            'Last start': self._generate_time(profile.last_started_at),
        }

        return {
            title: self._escape(cell)
            for title, cell in cell_by_title.items()
        }

    def write(self) -> str:
        """
        Write a line for each profile from the oldest to the newest.
        """
        rows: list[dict[str, str]] = [
            self._generate_row(profile)
            for profile in self.store.list_profiles()
            if not profile.throwaway
        ]
        table: io.StringIO = io.StringIO(newline='')
        writer: csv.DictWriter = csv.DictWriter(
            table,
            fieldnames=list(rows[0]) if rows else ['Name'],
        )
        writer.writeheader()
        writer.writerows(rows)

        return table.getvalue()
