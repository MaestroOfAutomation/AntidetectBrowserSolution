from datetime import timedelta
from functools import partial

from nicegui import ui

from antidetect.browser import ChromeProcess
from antidetect.constants import BROWSER_SHORT_TITLE_BY_KIND
from antidetect.gui.constants import (
    HISTORY_CELL_BY_CODE,
    HISTORY_EMPTY_TEXT,
    HISTORY_HINT,
    HISTORY_NO_END_TITLE,
    HISTORY_TEXT_BY_EVENT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_columns, say_template
from antidetect.gui.slots import HISTORY_COLUMNS, HISTORY_ROW_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.widgets import Buttons
from antidetect.history import ProfileHistory
from antidetect.store import Store
from antidetect.structures import (
    HistoryChangeCode,
    HistoryEvent,
    HistoryEventKind,
    Profile,
)
from antidetect.warm_up.structures import DeedCounts


class HistoryWords:
    """
    Words about the events of a profile that are no starts.
    """

    @staticmethod
    def _describe_warm_up(event: HistoryEvent) -> str:
        """
        Describe a warm-up: '4 searches, 1 site, 143 new cookies'.
        """
        counts: DeedCounts = DeedCounts(
            searches=event.search_count,
            sites=event.site_count,
            videos=event.video_count,
        )

        return Formatter.deeds(counts=counts, cookie_count=event.cookie_count)

    @classmethod
    def describe(cls, event: HistoryEvent) -> str:
        """
        Describe an event: '120 cookies imported', empty for a start.
        """
        if event.event is HistoryEventKind.COOKIES_IMPORTED:
            return say(
                '{number} cookies imported',
                number=Formatter.number(event.cookie_count),
                count=event.cookie_count,
            )

        if event.event is HistoryEventKind.VISITS_IMPORTED:
            return say(
                '{visits} of another browser imported',
                visits=Formatter.visits(event.visit_count),
            )

        if event.event is HistoryEventKind.WARMED_UP:
            return say('Warmed up: {warm_up}', warm_up=cls._describe_warm_up(event))

        return say(HISTORY_TEXT_BY_EVENT.get(event.event, ''))


class HistoryDialog:
    """
    Table of the starts of a profile with what sites saw and what changed for them.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.history: ProfileHistory = state.manager.history
        self.formatter: Formatter = Formatter()
        self.refresh_interval_s: float = 1.0

    def _is_open(self, profile: Profile) -> bool:
        """
        Check if a profile has a browser in the app or in a script.
        """
        if self.state.manager.is_running(profile.profile_id):
            return True

        return ChromeProcess(
            self.store.determine_browser_path(profile),
        ).is_running()

    def _generate_exit_cells(self, event: HistoryEvent) -> dict:
        """
        Generate the place and the IP of an event, or why it has none.
        """
        if event.geo:
            return {
                'place': Formatter.city(event.geo.place),
                'ip': self.formatter.short_ip(event.geo.ip),
                'full_ip': event.geo.ip,
            }

        if event.has_proxy:
            return {
                'place': say('The proxy did not answer'),
                'place_class': 'bad',
            }

        return {'place': say('Your own IP')}

    def _generate_length_cells(
        self,
        event: HistoryEvent,
        is_open: bool,
    ) -> dict:
        """
        Generate how long the browser of a start was open.
        """
        if event.stopped_at:
            length: timedelta = event.stopped_at - event.at
            return {'length': self.formatter.duration(length)}

        if is_open:
            return {'length': say('Open now'), 'length_class': 'ok'}

        return {
            'length': say('Not known'),
            'length_class': 'muted',
            'length_title': say(HISTORY_NO_END_TITLE),
        }

    @staticmethod
    def _generate_change_cells(event: HistoryEvent) -> dict[str, list[str]]:
        """
        Generate the lines under the cells: {'exit_changes': ['before: DE Berlin']}.
        """
        cells: dict[str, list[str]] = {}
        for change in event.changes:
            text: str = say('another fingerprint')
            if change.code in {
                HistoryChangeCode.COUNTRY,
                HistoryChangeCode.OWN_IP,
            }:
                place: str = Formatter.city(change.before)
                text = say('before: {what}', what=place)
            elif change.before:
                text = say('before: {what}', what=Formatter.device(change.before))
            cells.setdefault(HISTORY_CELL_BY_CODE[change.code], []).append(text)
        if event.ip_changes:
            cells.setdefault('exit_changes', []).append(
                say('changes with each request'),
            )

        return cells

    def _generate_start_cells(self, event: HistoryEvent, is_open: bool) -> dict:
        """
        Generate the length, the device and the browser of a start.
        """
        browser: str = BROWSER_SHORT_TITLE_BY_KIND[event.browser]
        extensions: str = say('No extensions')
        if event.extension_names:
            extensions = say('Extensions: {items}', items=', '.join(event.extension_names))

        return self._generate_length_cells(event=event, is_open=is_open) | {
            'device': Formatter.device(event.device or ''),
            'browser': f'{browser} {event.browser_version}',
            'mode': say('No window') if event.headless else '',
            'extensions': extensions,
        }

    def _generate_row(self, event: HistoryEvent, is_open: bool) -> dict:
        """
        Generate the row of an event.
        """
        row: dict = {
            'key': event.at.isoformat(),
            'time': f'{event.at.astimezone():%H:%M}',
            'text': HistoryWords.describe(event),
        }
        if event.event is HistoryEventKind.STARTED:
            row |= self._generate_start_cells(event=event, is_open=is_open)
        if event.event in {
            HistoryEventKind.STARTED,
            HistoryEventKind.EXIT_CHANGED,
        }:
            row |= self._generate_exit_cells(event)
            row |= self._generate_change_cells(event)

        return row

    def _generate_rows(self, profile: Profile) -> list[dict]:
        """
        Generate the rows newest first, the first one of a day names it.
        """
        rows: list[dict] = []
        shown_day: str = ''
        is_open: bool = self._is_open(profile)
        for event in self.history.list_events(profile.profile_id):
            row: dict = self._generate_row(event=event, is_open=is_open)
            if event.event is HistoryEventKind.STARTED:
                is_open = False
            day: str = self.formatter.day(event.at)
            if day != shown_day:
                row['day'] = shown_day = day
            rows.append(row)

        return rows

    @staticmethod
    def _add_table() -> ui.table:
        """
        Add the table of the events.
        """
        table: ui.table = ui.table(
            columns=say_columns(HISTORY_COLUMNS),
            rows=[],
            row_key='key',
            pagination={'rowsPerPage': 0},
        )
        table.props('flat hide-bottom').classes('events')
        table.add_slot('body', say_template(HISTORY_ROW_SLOT))
        TableColumns('history').attach(table)

        return table

    def _show_rows(
        self,
        profile: Profile,
        card: ui.card,
        hint: ui.label,
        table: ui.table,
    ):
        """
        Show the events of a profile, a browser that starts or closes changes them.
        """
        rows: list[dict] = self._generate_rows(profile)
        if not rows or rows == table.rows:
            return

        card.classes('history')
        hint.set_text(say(HISTORY_HINT))
        hint.classes('hint')
        table.update_rows(rows)
        table.set_visibility(True)

    def show(self, profile_id: str):
        """
        Show the history of a profile.
        """
        profile: Profile = self.store.get_profile(profile_id)
        with ui.dialog() as dialog:
            card: ui.card = ui.card().props('flat').classes('dialog')
        with card:
            ui.label(say('History of {name}', name=profile.name)).classes('dialog-title')
            hint: ui.label = ui.label(say(HISTORY_EMPTY_TEXT))
            table: ui.table = self._add_table()
            table.set_visibility(False)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(dialog.close)
            show_rows: partial = partial(
                self._show_rows,
                profile=profile,
                card=card,
                hint=hint,
                table=table,
            )
            show_rows()
            ui.timer(self.refresh_interval_s, show_rows)
        dialog.on('hide', dialog.delete)
        dialog.open()
