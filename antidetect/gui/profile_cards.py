import json
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from nicegui import ui

from antidetect.browser import ChromeSetup
from antidetect.gui.constants import (
    LANGUAGE_NAME_TEMPLATE,
    NO_PROXY_FORBIDDEN_TEXT,
    OWN_DEVICE_TEXT,
    SAME_COMPUTER_TEXT,
    UNCHECKED_PLACE_NOTE,
)
from antidetect.gui.fingerprint import FingerprintSummarizer
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import LANGUAGE, say
from antidetect.gui.rows import RowGenerator
from antidetect.gui.session_text import SessionText
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import SessionStateLine
from antidetect.gui.structures import (
    ExitNotice,
    PlannedLaunch,
    ProfileCard,
    SummaryNote,
)
from antidetect.store import Store
from antidetect.structures import LaunchPlan, Profile, ProxyCheck, ProxyEntry


class ProfileCards:
    """
    Words of the three cards about the place, the device, the language and the time of a profile.
    """

    def __init__(
        self,
        state: GuiState,
        rows: RowGenerator,
        summarizer: FingerprintSummarizer,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.rows: RowGenerator = rows
        self.summarizer: FingerprintSummarizer = summarizer
        self.texts: SessionText = SessionText(state)
        self.formatter: Formatter = Formatter()

    def _generate_address(self, entry: ProxyEntry) -> str:
        """
        Generate the label of a proxy or its address: 'gate.example.com:7000'.
        """
        return entry.label or Formatter.host_port(self.store.parse_proxy(entry))

    def _generate_check_lines(
        self,
        row: dict,
        entry: ProxyEntry,
        state_line: SessionStateLine,
    ) -> list[SummaryNote]:
        """
        Generate the exit IP, how long it stays and the last check of a proxy.
        """
        check: ProxyCheck | None = state_line.find_check(entry)
        address: str = self._generate_address(entry)
        if row['place_text_class'] in {'bad', 'warn'}:
            ago: str = self.formatter.ago(check.checked_at) if check else ''

            return [SummaryNote(' · '.join(filter(None, (address, ago))))]

        lines: list[SummaryNote] = [SummaryNote(row['place_note'] or address)]
        notice: ExitNotice = self.texts.describe_profile(
            profile=state_line.get_profile(),
            is_refused=state_line.is_refused,
        )
        if notice.text:
            lines.append(SummaryNote(
                text=notice.text,
                tone='warn' if notice.is_warning else 'hint',
            ))
        if check:
            lines.append(SummaryNote(self.formatter.describe_check(check)))
        else:
            lines.append(SummaryNote(say(UNCHECKED_PLACE_NOTE)))

        return lines

    @staticmethod
    def generate_typed_place() -> ProfileCard:
        """
        Generate the place behind a typed proxy that is not saved yet.
        """
        return ProfileCard(
            value=say('Not checked'),
            lines=[SummaryNote(say(UNCHECKED_PLACE_NOTE))],
        )

    def generate_place(
        self,
        row: dict,
        state_line: SessionStateLine,
    ) -> ProfileCard:
        """
        Generate where sites see a profile, or why its proxy does not work.
        """
        profile: Profile = state_line.get_profile()
        if self.state.manager.own_ip.is_forbidden(profile):
            return ProfileCard(
                value=say('No proxy'),
                lines=[SummaryNote(say(NO_PROXY_FORBIDDEN_TEXT))],
                tone='bad',
            )

        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        lines: list[SummaryNote] = [SummaryNote(row['location_title'])]
        if entry:
            lines = self._generate_check_lines(
                row=row,
                entry=entry,
                state_line=state_line,
            )
        tone: str = row['place_text_class']

        return ProfileCard(
            value=row['place_text'],
            lines=lines,
            tone=tone if tone in {'bad', 'warn'} else '',
        )

    def _generate_browser_line(
        self,
        profile: Profile,
        is_missing: bool,
    ) -> SummaryNote:
        """
        Generate the browser of a profile: 'Browser: ABS 160', red when a saved one misses it.
        """
        name: str = (
            self.rows.generate_browser_note(profile)
            or self.rows.generate_browser_name(profile.browser)
        )
        is_saved: bool = profile.profile_id in self.store.profile_by_id

        return SummaryNote(
            text=say('{title}: {details}', title=say('Browser'), details=name),
            tone='bad' if is_missing and is_saved else 'hint',
        )

    def _generate_hardware_lines(
        self,
        launch: PlannedLaunch,
    ) -> list[SummaryNote]:
        """
        Generate the hardware and the screen: 'RTX 3060, 8 cores, 16 GB memory'.
        """
        plan: LaunchPlan = launch.plan
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        lines: list[SummaryNote] = []
        if setup.is_identity_enabled(plan.profile):
            cores, memory_gb = self.summarizer.determine_hardware(
                setup.generate_fingerprint(plan),
            )
            hardware: str = say(
                '{count} cores, {memory_gb} GB memory',
                count=cores,
                memory_gb=memory_gb,
            )
            gpu_name: str = Formatter.gpu(
                setup.describe_device(plan.profile).gpu_name,
            )
            lines.append(SummaryNote(', '.join(filter(None, (gpu_name, hardware)))))
        if plan.screen:
            width, height = plan.screen
            lines.append(SummaryNote(say('Screen {size}', size=f'{width} × {height}')))
        if not setup.determine_device_platform(plan.profile):
            lines.append(SummaryNote(say(SAME_COMPUTER_TEXT)))

        return lines

    def generate_device(self, row: dict, launch: PlannedLaunch) -> ProfileCard:
        """
        Generate the device that sites see with the browser of a profile.
        """
        profile: Profile = launch.plan.profile
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        is_missing: bool = self.rows.is_browser_missing(profile.browser)
        browser_line: SummaryNote = self._generate_browser_line(
            profile=profile,
            is_missing=is_missing,
        )
        if (
            is_missing
            and setup.is_identity_enabled(profile)
            and not setup.determine_device_platform(profile)
        ):
            return ProfileCard(
                value=say('Not known yet'),
                lines=[SummaryNote(say(OWN_DEVICE_TEXT)), browser_line],
            )

        return ProfileCard(
            value=row['device_text'],
            lines=[*self._generate_hardware_lines(launch), browser_line],
        )

    @staticmethod
    def _generate_choice_text(launch: PlannedLaunch) -> str:
        """
        Generate who has chosen the language and the time zone: 'Both follow the IP of the proxy'.
        """
        profile: Profile = launch.plan.profile
        names: list[str] = [
            title
            for title, value in (
                (say('Language'), profile.language),
                (say('Time zone'), profile.timezone),
            )
            if value
        ]
        if names:
            return say(
                'Chosen by you: {names}',
                names=Formatter.join(map(Formatter.lower_start, names)),
            )

        return say('Both follow the IP of the proxy') if launch.plan.proxy else ''

    def generate_clock(self, launch: PlannedLaunch) -> ProfileCard:
        """
        Generate the language and the time that sites see.
        """
        plan: LaunchPlan = launch.plan
        choice_text: str = self._generate_choice_text(launch)
        if not plan.languages and not plan.timezone:
            is_unknown: bool = bool(plan.proxy) or not launch.has_place
            value: str = say('Not known yet') if is_unknown else say('As on this computer')

            return ProfileCard(
                value=value,
                lines=[SummaryNote(choice_text)] if choice_text else [],
            )

        clock_text: str = ''
        if plan.timezone:
            clock_text = f'{datetime.now(ZoneInfo(plan.timezone)):%H:%M}'
        texts: tuple[str, ...] = (', '.join(plan.languages), plan.timezone or '', choice_text)

        return ProfileCard(
            value=clock_text,
            lines=[SummaryNote(text) for text in texts if text],
            language=plan.languages[0] if plan.languages else '',
        )


class CardView:
    """
    Card on the page of a profile with its links, it is drawn again only after a change.
    """

    def __init__(self, title: str):
        self.card: ProfileCard | None = None
        with ui.element('section').classes('fact-card') as self.box:
            ui.label(title).classes('hint')
            self.value_box: ui.element = ui.element('div').classes('card-value')
            self.lines_box: ui.element = ui.element('div').classes('card-lines')
            self.tools_box: ui.element = ui.element('div').classes('card-tools')
            self.links_box: ui.element = ui.element('div').classes('card-links')

    def add_link(self, title: str, on_click: Callable[[], object]) -> ui.button:
        """
        Add a link at the foot of the card.
        """
        with self.links_box:
            button: ui.button = ui.button(title, on_click=on_click, color=None)
        button.props('flat no-caps').classes('btn-link')

        return button

    def show(self, card: ProfileCard):
        """
        Show the value and the lines of a card.
        """
        if card == self.card:
            return

        self.card = card
        self.box.classes(
            add='bad' if card.tone == 'bad' else '',
            remove='' if card.tone == 'bad' else 'bad',
        )
        self.value_box.classes(replace=f'card-value {card.tone}'.strip())
        self.value_box.clear()
        with self.value_box:
            if card.language:
                name_element: ui.element = ui.element('span')
                name_element.add_slot(
                    'default',
                    LANGUAGE_NAME_TEMPLATE
                    .replace('[window]', json.dumps(LANGUAGE.catalog.code))
                    .replace('[shown]', json.dumps(card.language)),
                )
            if card.value:
                ui.label(card.value)
        self.lines_box.clear()
        with self.lines_box:
            for line in card.lines:
                tone: str = line.tone if line.tone != 'hint' else ''
                ui.label(line.text).classes(f'card-line {tone}'.strip())
