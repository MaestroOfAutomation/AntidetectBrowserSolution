import json
from pathlib import Path
from urllib.parse import urlsplit

from loguru import logger
from pydantic import TypeAdapter

from antidetect.ai.structures import SiteNotes
from antidetect.store import Store
from antidetect.structures import generate_short_id


class SiteBook:
    """
    Experience of all tasks: notes about each site that they have worked on.
    """

    def __init__(self, path: Path):
        self.path: Path = path
        self.notes_by_host: dict[str, SiteNotes] = {}
        self.adapter: TypeAdapter[list[SiteNotes]] = TypeAdapter(
            list[SiteNotes],
        )
        self.is_broken: bool = False
        self._load()

    @staticmethod
    def determine_host(url: str) -> str:
        """
        Return the name of a site: 'https://www.shop.example/cart' -> 'shop.example'.
        """
        if not url.startswith(('http://', 'https://')):
            return ''

        # 'https://ann:Kq7@shop.example/' has the login of the person before the name.
        host: str = urlsplit(url).netloc.rpartition('@')[2]

        return host.casefold().removeprefix('www.')

    def _load(self):
        """
        Load the notes, a broken file is left out.
        """
        if not self.path.is_file():
            return

        try:
            saved_notes: list[SiteNotes] = self.adapter.validate_json(
                self.path.read_text(encoding='utf-8-sig'),
            )

        except (OSError, ValueError):
            logger.exception('Notes about sites not loaded', path=str(self.path))
            self.is_broken = True
            return

        self.notes_by_host = {notes.host: notes for notes in saved_notes}

    def _write(self):
        """
        Write the notes of all sites, a broken file becomes 'sites.json.broken-1a2b3c4d'.
        """
        if self.is_broken:
            self.path.rename(
                self.path.with_name(f'{self.path.name}.broken-{generate_short_id()}'),
            )
            self.is_broken = False
        raw_notes: list[dict] = [
            notes.model_dump(mode='json')
            for notes in self.notes_by_host.values()
        ]
        Store.write_atomic(
            path=self.path,
            text=json.dumps(raw_notes, ensure_ascii=False, indent=2),
        )

    def save(self, host: str, text: str):
        """
        Save the notes about a site, an empty text deletes them.
        """
        self.notes_by_host.pop(host, None)
        if text.strip():
            self.notes_by_host[host] = SiteNotes(host=host, text=text.strip())
        self._write()

    def take(self, notes: list[SiteNotes]):
        """
        Add the notes of another computer, of two about one site the later ones stay.
        """
        for new in notes:
            known: SiteNotes | None = self.notes_by_host.get(new.host)
            if not known or known.updated_at < new.updated_at:
                self.notes_by_host[new.host] = new
        self._write()

    def find_text(self, host: str) -> str:
        """
        Return the notes about a site, an empty text for an unknown one.
        """
        notes: SiteNotes | None = self.notes_by_host.get(host)

        return notes.text if notes else ''
