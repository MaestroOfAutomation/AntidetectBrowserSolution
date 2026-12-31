from collections.abc import Callable

from nicegui import ui

from antidetect.gui.constants import (
    FEW_PROXIES_TEXT,
    LEFT_PROXIES_TEXT,
    PROXY_LINES_PLACEHOLDER,
    USED_LINES_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.proxy_dialog import IpPreview
from antidetect.gui.state import GuiState
from antidetect.gui.structures import SeveralProfilesForm
from antidetect.gui.widgets import PropertySheet, Segments
from antidetect.proxy import ProxyFormatError, ProxyParser, ProxyPartError
from antidetect.proxy_family import ProxyFamilies
from antidetect.store import Store
from antidetect.structures import FamilyKind, PastedProxy, Proxy, ProxyEntry


class BadLines:
    """
    Lines of a pasted list that are not proxies, with the reasons.
    """

    @staticmethod
    def _describe(parser: ProxyParser, number: int, line: str) -> str:
        """
        Return which line is not a proxy and why: 'Line 3 is not a proxy: socks4://1.2.3.4:80. …'.
        """
        text: str = say(
            'Line {number} is not a proxy: {line}',
            number=number,
            line=line[:60],
        )
        try:
            parser.parse_line(line)

        except ProxyPartError as error:
            return Formatter.sentences([
                Formatter.sentence(text),
                Formatter.sentence(say_finished(str(error))),
            ])

        except ProxyFormatError:
            return text

    @classmethod
    def generate_text(
        cls,
        parser: ProxyParser,
        text: str,
        bad_lines: list[str],
    ) -> str:
        """
        Generate the first three bad lines of a pasted text and the number of the others.
        """
        text_lines: list[str] = [line.strip() for line in text.splitlines()]
        shown_lines: list[str] = [
            cls._describe(parser=parser, number=number, line=line)
            for number, line in enumerate(text_lines, start=1)
            if line in bad_lines
        ][:3]
        left_count: int = len(bad_lines) - len(shown_lines)
        if left_count:
            shown_lines.append(say('{count} more lines are not proxies.', count=left_count))

        return '\n'.join(shown_lines)


class ProxyListField:
    """
    Choice of proxies for many new profiles, with a field for a list of them.
    """

    def __init__(
        self,
        state: GuiState,
        form: SeveralProfilesForm,
        on_change: Callable[[], None],
    ):
        self.store: Store = state.manager.store
        self.families: ProxyFamilies = state.families
        self.form: SeveralProfilesForm = form
        self.on_change: Callable[[], None] = on_change
        self.preview: IpPreview = IpPreview(state)
        self.usual_count: int = 5
        self.count_limit: int = 500
        self.pasted: list[PastedProxy] = []
        self.entries: list[ProxyEntry] = []
        self.places: list[int] = []
        self.shared_indexes: list[int] = []
        self.saved_entries: list[ProxyEntry] = []
        self.list_box: ui.element | None = None
        self.count_label: ui.label | None = None
        self.bad_label: ui.label | None = None
        self.rest_box: ui.element | None = None
        self.rest_label: ui.label | None = None

    def _count_places(self, entry: ProxyEntry, is_used: bool) -> int:
        """
        Return how many new profiles get an IP of their own from a proxy.
        """
        kind: FamilyKind = self.families.determine_kind(entry)
        if kind is FamilyKind.PORTS:
            return self.families.count_free_exits(entry) or 0

        if kind is FamilyKind.SESSION:
            return self.count_limit

        return 0 if is_used else 1

    def _share(self, count: int) -> list[int]:
        """
        Return which pasted proxy each new profile gets, the last ones can stay without one.
        """
        left_counts: list[int] = list(self.places)
        indexes: list[int] = []
        while len(indexes) < count and any(left_counts):
            for index, left_count in enumerate(left_counts):
                if left_count:
                    left_counts[index] -= 1
                    indexes.append(index)
        if not self.form.is_shared or not self.shared_indexes:
            return indexes[:count]

        while len(indexes) < count:
            indexes += self.shared_indexes

        return indexes[:count]

    def _is_short(self, count: int) -> bool:
        """
        Check if a person has to say what the profiles beyond the list get.
        """
        own_count: int = sum(self.places)

        return own_count < count and bool(own_count or self.shared_indexes)

    def is_ready(self, count: int) -> bool:
        """
        Check that so many profiles know their proxies.
        """
        if not self.form.has_proxies:
            return True

        if self._is_short(count) and self.form.is_shared is False:
            return True

        return len(self._share(count)) == count

    def save(self, count: int) -> list[str]:
        """
        Save the pasted proxies and return the ids for the new profiles in turn.
        """
        if not self.form.has_proxies:
            return []

        self.saved_entries = self.store.add_pasted(pasted=self.pasted, tags=[])

        return [
            self.saved_entries[index].proxy_id
            for index in self._share(count)
        ]

    def _list_entries(self) -> list[ProxyEntry]:
        """
        Return the pasted proxies, a saved one with the ports that its profiles have taken.
        """
        entry_by_proxy: dict[Proxy, ProxyEntry] = {
            self.store.parse_proxy(entry): entry
            for entry in self.store.proxy_by_id.values()
        }

        return [
            entry_by_proxy.get(line.proxy)
            or ProxyEntry(url=line.proxy.url, rotate_url=line.rotate_url)
            for line in self.pasted
        ]

    def _offer_count(self):
        """
        Ask for a profile per proxy until a person writes another number.
        """
        if self.form.profile_count != self.form.offered_count:
            return

        offered_count: int = self.usual_count
        if self.form.has_proxies and len(self.entries) > 1:
            free_count: int = len(self.places) - self.places.count(0)
            offered_count = min(
                free_count or len(self.entries),
                self.count_limit,
            )
        elif self.form.has_proxies and self.entries:
            offered_count = min(max(self.places[0], 1), self.usual_count)
        self.form.profile_count = self.form.offered_count = offered_count

    def _generate_count_text(self, indexes: list[int]) -> str:
        """
        Generate how many proxies the list has and how many of them the profiles leave out.
        """
        if not self.entries:
            return ''

        sentences: list[str] = [
            say('Found {count} proxies.', count=len(self.entries)),
        ]
        used_count: int = sum(
            not self.places[index]
            for index in self.shared_indexes
        )
        if used_count:
            sentences.append(say(USED_LINES_TEXT, count=used_count))
        free_indexes: set[int] = {
            index
            for index, place_count in enumerate(self.places)
            if place_count
        }
        left_count: int = len(free_indexes.difference(indexes))
        if left_count and indexes:
            sentences.append(say(LEFT_PROXIES_TEXT, count=left_count))

        return Formatter.sentences(sentences)

    def show(self, count: int):
        """
        Show which proxies so many profiles get, a short list asks about the other profiles.
        """
        self.list_box.set_visibility(self.form.has_proxies)
        is_short: bool = self._is_short(count)
        self.rest_box.set_visibility(is_short)
        self.rest_label.set_text(
            say(FEW_PROXIES_TEXT, own_count=sum(self.places), count=count)
            if is_short
            else '',
        )
        indexes: list[int] = self._share(count)
        is_shown: bool = self.form.has_proxies and (
            not is_short or bool(self.form.is_shared)
        )
        self.preview.show(
            entries=self.entries,
            profile_count=count if is_shown else 0,
            left_count=count - len(indexes) if is_shown and self.entries else 0,
            owners=[],
            has_own_ips=not is_short and count > len(self.entries),
        )
        self.count_label.set_text(self._generate_count_text(indexes))

    def _take_text(self):
        """
        Read the pasted list and say which lines are not proxies.
        """
        text: str = self.form.proxy_text or ''
        parser: ProxyParser = self.store.parser
        lines, bad_lines = parser.parse_lines(text)
        self.pasted = list({line.proxy: line for line in lines}.values())
        self.entries = self._list_entries()
        used_ids: set[str | None] = {
            profile.proxy_id
            for profile in self.store.list_profiles()
        }
        self.places = [
            self._count_places(entry=entry, is_used=entry.proxy_id in used_ids)
            for entry in self.entries
        ]
        self.shared_indexes = [
            index
            for index, entry in enumerate(self.entries)
            if self.families.determine_kind(entry) is not FamilyKind.PORTS
        ]
        self.bad_label.set_text(
            BadLines.generate_text(
                parser=parser,
                text=text,
                bad_lines=bad_lines,
            ),
        )
        self._offer_count()
        self.on_change()

    def _pick_source(self, source: str):
        """
        Show the field for a list, or make the profiles without proxies.
        """
        self.form.has_proxies = source == 'list'
        self._offer_count()
        self.on_change()

    def _pick_rest(self, choice: str):
        """
        Take what the profiles beyond the list get.
        """
        self.form.is_shared = choice == 'shared'
        self.on_change()

    def render(self):
        """
        Add the choice, the field and the IPs of the profiles to the current sheet.
        """
        with PropertySheet.add_row(say('Proxy')):
            Segments(
                titles={
                    'none': say('No proxy'),
                    'list': say('Paste a list of proxies'),
                },
                on_pick=self._pick_source,
                label=say('Proxy'),
            ).render('none')
            with ui.element('div').classes('sub-control') as self.list_box:
                area: ui.textarea = ui.textarea(
                    placeholder=say(PROXY_LINES_PLACEHOLDER),
                )
                area.bind_value(self.form, 'proxy_text')
                area.props('rows=6').classes('mono w-full')
                PropertySheet.name_control(
                    control=area,
                    title=say('Proxies, one per line'),
                )
                area.on_value_change(self._take_text)
                self.count_label = ui.label().classes('hint').props('role=status')
                self.bad_label = ui.label().classes('hint bad whitespace-pre-line')
                with ui.element('div').classes('sub-control') as self.rest_box:
                    self.rest_label = ui.label().classes('text-line warn')
                    Segments(
                        titles={
                            'none': say('No proxy'),
                            'shared': say('The same proxies again'),
                        },
                        on_pick=self._pick_rest,
                        label=say('Proxy'),
                    ).render('')
        self.preview.render()
