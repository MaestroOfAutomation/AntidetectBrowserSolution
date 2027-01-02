import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import datetime
from functools import partial
from operator import attrgetter, itemgetter

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.ai.structures import AiRun, AiTask
from antidetect.browser import ChromeSetup
from antidetect.constants import TRASH_DAYS
from antidetect.gui.alike import AlikeDialog
from antidetect.gui.browser_dialog import BrowserDialog
from antidetect.gui.browser_field import BrowserField
from antidetect.gui.check import CheckDialog
from antidetect.gui.constants import (
    ALIKE_CHROME_TEXT,
    ALIKE_TEXT,
    BROWSER_TITLE_BY_KIND,
    DELETE_BUSY_TEXT,
    DELETE_MANY_BUSY_TEXT,
    DELETE_MANY_OPEN_TEXT,
    DELETE_MANY_PLANNED_TEXT,
    DELETE_ONE_TIME_TEXT,
    DELETE_OPEN_TEXT,
    DELETE_PLANNED_TEXT,
    DELETE_QUESTION_COUNT,
    FAILED_STARTS_TEXT,
    ONE_TIME_VANISH_TEXT,
    PLACE_BY_ACTION,
    ROW_CLICK_HANDLER,
    SEARCHED_CELLS,
    TRASH_MANY_TEXT,
    TRASH_ONE_TEXT,
    TUNNEL_WAITS_TEXT,
    WINDOW_NEEDED_TEXT,
)
from antidetect.gui.cookies import CookiesDialog
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.fingerprint import (
    FingerprintActions,
    FingerprintSummarizer,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.history import HistoryDialog
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.missed_warm_ups import MissedWarmUps
from antidetect.gui.moved_profiles import ExportDialog
from antidetect.gui.one_time import OneTimeProfile
from antidetect.gui.profile_cards import CardView, ProfileCards
from antidetect.gui.profile_import import ProfileImportDialog
from antidetect.gui.proxy_children import ChildActions
from antidetect.gui.proxy_dialog import ProxyDialog
from antidetect.gui.proxy_field import (
    ProxyActions,
    ProxyEditDialog,
    ProxyField,
)
from antidetect.gui.rows import RowGenerator
from antidetect.gui.shared_bookmarks import SharedBookmarksDialog
from antidetect.gui.slots import (
    DEVICE_SLOT,
    LAST_STARTED_SLOT,
    NOTES_SLOT,
    PROFILE_ACTIONS_SLOT,
    PROFILE_COLUMNS,
    PROFILE_LOCATION_SLOT,
    PROFILE_NAME_SLOT,
    RARE_PROFILE_COLUMNS,
    TABLE_PAGE_SIZE,
    TAGS_SLOT,
)
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import (
    SessionLine,
    SessionStateLine,
    StickyActions,
)
from antidetect.gui.structures import (
    ChildCounts,
    Deletion,
    FirstWay,
    PagePlace,
    PlannedLaunch,
    ProfileCard,
    ProfileForm,
    SummaryNote,
)
from antidetect.gui.table_page import TablePage
from antidetect.gui.tag_dialog import TagDialog
from antidetect.gui.tag_row import TagRow
from antidetect.gui.templates import SaveTemplateDialog, SeveralProfilesDialog
from antidetect.gui.trash import TrashDialog
from antidetect.gui.tunnel_setup import TunnelSetup
from antidetect.gui.visits import VisitsDialog
from antidetect.gui.wall import ViewButton, WallView
from antidetect.gui.warm_up_bar import WarmUpBar
from antidetect.gui.warm_up_dialog import WarmUpDialog
from antidetect.gui.warm_up_hint import WarmUpHint
from antidetect.gui.warm_up_journal import WarmUpJournal
from antidetect.gui.warm_up_schedules import WarmUpSchedules
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PageParts,
    PropertySheet,
    Toast,
)
from antidetect.login_vault import VAULT_ERRORS
from antidetect.manager import ProfileAlreadyRunningError
from antidetect.profile_table import ProfileTable
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import (
    AlikeProfiles,
    BrowserKind,
    Profile,
    StickyStatus,
)
from antidetect.warm_up.structures import WarmUpRun


class FirstRun:
    """
    Short form of the first profile, shown while there are none.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        open_proxies: Callable[[], None],
        open_import: Callable[[], None],
        open_agent_connection: Callable[[], None] | None = None,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.starter: ProfileStarter = starter
        self.ways: list[FirstWay] = [
            FirstWay(
                title=say('Bring your profiles'),
                text=say(
                    'From Dolphin, AdsPower, Octo and others, from Excel or your other computer.',
                ),
                icon='sym_o_move_to_inbox',
                open_way=open_import,
            ),
            FirstWay(
                title=say('Use with your AI agent'),
                text=say(
                    'Claude Code, Codex, Cursor and others: they open profiles and work in them.',
                ),
                icon='sym_o_cable',
                open_way=open_agent_connection,
            ),
            FirstWay(
                title=say('Paste a list of proxies'),
                text=say('Many accounts? Get a profile for each proxy at once.'),
                icon='sym_o_playlist_add',
                open_way=open_proxies,
            ),
        ]
        self.form: ProfileForm = ProfileForm(
            browser=state.determine_default_browser(),
        )
        self.cards: ProfileCards = ProfileCards(
            state=state,
            rows=RowGenerator(state),
            summarizer=FingerprintSummarizer(state.manager),
        )
        self.profile: Profile = self._draw_profile()
        self.proxy_field: ProxyField = ProxyField(state=state, form=self.form)
        self.proxy_field.state_line = SessionStateLine(
            state=state,
            get_profile=self._generate_profile,
            on_try=self.refresh,
            on_change=self._take_session,
        )
        self.session_line: SessionLine = SessionLine(
            state=state,
            state_line=self.proxy_field.state_line,
        )
        self.browser_field: BrowserField = BrowserField(
            state=state,
            form=self.form,
        )
        self.create_button: ui.button | None = None

    def _draw_profile(self) -> Profile:
        """
        Draw the seed of the first profile, its device stands in a card before the profile is there.
        """
        profile: Profile = Profile(name='')

        return profile.model_copy(update={'seed': self.store.draw_seed(profile)})

    def _generate_profile(self) -> Profile:
        """
        Generate the profile that the form describes now.
        """
        return self.profile.model_copy(
            update={
                'browser': self.form.browser,
                'proxy_id': self.form.proxy_id or None,
                'sticky_session': self.form.sticky_session,
                'replaces_session': self.form.replaces_session,
            },
        )

    def _take_session(self, profile_id: str, changes: dict[str, object]):
        """
        Take what a check found about the session of the profile.
        """
        if self.profile.profile_id != profile_id:
            return

        self.profile = self.profile.model_copy(update=changes)
        for name in ('sticky_session', 'replaces_session'):
            if name in changes:
                setattr(self.form, name, changes[name])
        self.session_line.show()

    def _show_cards(self):
        """
        Show what sites will see of the profile.
        """
        profile: Profile = self.store.complete_fingerprint(
            self._generate_profile(),
        )
        row: dict = self.cards.rows.generate_profile_row(
            profile=profile,
            new_profile_id=None,
        )
        launch: PlannedLaunch = self.cards.summarizer.plan_launch(profile)
        self.place_card.show(self.cards.generate_place(
            row=row,
            state_line=self.proxy_field.state_line,
        ))
        self.device_card.show(
            self.cards.generate_device(row=row, launch=launch),
        )
        self.clock_card.show(self.cards.generate_clock(launch))
        if self.proxy_field.typed_text:
            self.place_card.show(self.cards.generate_typed_place())
            self.clock_card.show(
                ProfileCard(
                    value=say('Not known yet'),
                    lines=[SummaryNote(say('Both follow the IP of the proxy'))],
                ),
            )

    def refresh(self):
        """
        Show the saved proxies, the browser and what sites will see after a change of them.
        """
        self.proxy_field.refresh()
        self.proxy_field.picker_line.set_visibility(
            bool(self.store.proxy_by_id),
        )
        self.session_line.show()
        self.browser_field.refresh()
        title: str = say('Create and start')
        if self.state.is_download_needed(self.form.browser):
            title = say(
                'Download {browser}, create and start',
                browser=BROWSER_TITLE_BY_KIND[self.form.browser],
            )
        self.create_button.set_text(title)
        self._show_cards()

    async def _create(self):
        """
        Create the first profile and start it.
        """
        if self.store.profile_by_id or not self.proxy_field.take_typed():
            return

        draft: Profile = self._generate_profile()
        profile: Profile = self.store.save_profile(
            draft.model_copy(
                update={'name': self.store.generate_name('Profile')},
            ),
        )
        self.profile = self._draw_profile()
        if profile.browser is not self.state.determine_default_browser():
            self.store.update_settings({
                'default_browser': profile.browser,
                'is_browser_chosen': True,
            })
        self.state.mark_changed()
        await self.starter.start(profile.profile_id)

    def _add_ways(self):
        """
        Add the other ways to begin, one that this window does not have is left out.
        """
        ui.label(say('Or begin another way')).classes('section-title')
        with ui.element('div').classes('first-ways'):
            for way in self.ways:
                if not way.open_way:
                    continue

                button: ui.element = ui.element('button').classes('first-way')
                button.props('type=button').on('click', way.open_way)
                with button:
                    ui.icon(way.icon)
                    ui.label(way.title).classes('name')
                    ui.label(way.text).classes('hint')

    def _add_form(self):
        """
        Add the browser, the proxy and the button that creates the profile.
        """
        with ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Browser')):
                self.browser_field.on_pick = self.refresh
                self.browser_field.render()
                self.browser_field.add_unsupported_hint()
            with PropertySheet.add_row(say('Proxy')):
                self.proxy_field.empty_text = (
                    say('Optional. Without a proxy sites see your own IP.')
                )
                self.proxy_field.render()
                self.session_line.render()
        self.create_button = Buttons.primary(
            say('Create and start'),
            on_click=self._create,
        )
        self.create_button.classes('self-start')

    def render(self):
        """
        Add the form to the current container.
        """
        box: ui.element = PageParts.add_empty(
            title=say('Create your first profile'),
            text=say(
                'Each profile is a separate browser: its own cookies, proxy and device.',
            ),
        )
        with box.classes('first-profile'):
            with ui.element('div').classes('first-columns'):
                with ui.element('div').classes('first-form'):
                    self._add_form()
                with ui.element('div'):
                    self._add_ways()
            ui.label(say('What sites see')).classes('section-title')
            with ui.element('div').classes('fact-cards'):
                self.place_card = CardView(say('Location'))
                self.device_card = CardView(say('Device and browser'))
                self.clock_card = CardView(say('Language and time'))
        self.proxy_field.paste_input.on_value_change(self._show_cards)
        self.refresh()


class ProfilesPage(TablePage):
    """
    Profiles table with search, filters, bulk actions and the editor.
    """

    def __init__(
        self,
        state: GuiState,
        open_proxies: Callable[[], None],
        connect_script: Callable[[str], None],
        open_run: Callable[[AiRun], None],
        open_logins: Callable[[str], None],
        open_agent_connection: Callable[[], None] | None = None,
        open_profiles: Callable[[], None] | None = None,
        check_proxies: Callable[[list[str]], Awaitable[None]] | None = None,
        check_quietly: Callable[[list[str]], Awaitable[object]] | None = None,
        open_new_task: Callable[[list[str]], None] | None = None,
    ):
        super().__init__(
            state=state,
            row_key='profile_id',
            noun='profile',
            rare_columns=RARE_PROFILE_COLUMNS,
        )
        self.check_quietly: Callable[[list[str]], Awaitable[object]] | None = (
            check_quietly
        )
        self.open_new_task: Callable[[list[str]], None] | None = open_new_task
        self.open_profiles: Callable[[], None] | None = open_profiles
        self.connect_script: Callable[[str], None] = connect_script
        self.open_run: Callable[[AiRun], None] = open_run
        self.open_logins: Callable[[str], None] = open_logins
        self.starter: ProfileStarter = ProfileStarter(
            state=state,
            show_failed=self.show_failed,
        )
        self.rows: RowGenerator = RowGenerator(state)
        self.fingerprint: FingerprintActions = FingerprintActions(state)
        self.sticky_actions: StickyActions = StickyActions(state)
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.child_actions: ChildActions = ChildActions(state)
        self.editor: ProfileEditor = ProfileEditor(
            state=state,
            starter=self.starter,
            on_created=self._show_created,
            run_action=self.run_action,
            open_run=open_run,
        )
        self.check_dialog: CheckDialog = CheckDialog(
            state=state,
            open_editor=self.editor.show,
        )
        self.history_dialog: HistoryDialog = HistoryDialog(state)
        self.trash_dialog: TrashDialog = TrashDialog(state)
        self.import_dialog: ProfileImportDialog = ProfileImportDialog(state)
        self.warm_up_hint: WarmUpHint = WarmUpHint(
            state=state,
            starter=self.starter,
        )
        self.several_dialog: SeveralProfilesDialog = SeveralProfilesDialog(
            state=state,
            on_created=self._show_created,
            open_proxies=self._open_proxy_dialog,
            check_proxies=check_proxies,
        )
        self.one_time: OneTimeProfile = OneTimeProfile(
            state=state,
            starter=self.starter,
            on_created=self._show_created,
        )
        self.bookmarks_dialog: SharedBookmarksDialog = SharedBookmarksDialog(
            state,
        )
        self.template_dialog: SaveTemplateDialog = SaveTemplateDialog(
            state=state,
            open_several=self.several_dialog.show,
        )
        self.missed_warm_ups: MissedWarmUps = MissedWarmUps(state)
        self.warm_up_schedules: WarmUpSchedules = WarmUpSchedules(
            state=state,
            open_wishes=self._open_wishes,
        )
        self.warm_up_bar: WarmUpBar = WarmUpBar(
            state=state,
            show_problems=self._show_problems,
        )
        self.first_run: FirstRun = FirstRun(
            state=state,
            starter=self.starter,
            open_proxies=open_proxies,
            open_import=self.import_dialog.show,
            open_agent_connection=open_agent_connection,
        )
        self.alike_dialog: AlikeDialog = AlikeDialog(
            state=state,
            actions=self.fingerprint,
        )
        self.wall: WallView = WallView(
            state=state,
            starter=self.starter,
            rows=self.rows,
            on_edit=self.editor.show,
            show_list=lambda: self.show_view('list'),
        )
        self.view: str = 'list'
        self.view_button: ViewButton = ViewButton(self.show_view)
        self.tag_row: TagRow = TagRow(self.refresh)
        self.failed_ids: list[str] = []
        self.alike_by_id: dict[str, AlikeProfiles] = {}
        self.run_by_profile_id: dict[str, AiRun] = {}
        self.last_run_by_profile_id: dict[str, AiRun] = {}
        self.code_owner_ids: set[str] = set()
        self.windowless_browsers: frozenset[BrowserKind] = frozenset()
        self.new_profile_id: str | None = None
        self.seen_download: str = ''
        self.seen_stopping_ids: list[str] = []
        self.seen_run_texts: dict[str, str] = {}
        self.header_tools: list[ui.element] = []
        self.seen_order: dict[str, int] = {}
        self.seen_filters: tuple[str, ...] = ()
        self.is_pointed: bool = False
        self.words_row: ui.element | None = None
        self.filter_box: ui.element | None = None
        self.first_run_box: ui.element | None = None
        self.alike_bar: ui.element | None = None
        self.alike_label: ui.label | None = None
        self.failed_bar: ui.element | None = None
        self.failed_label: ui.label | None = None
        self.devices_button: ui.button | None = None
        self.headless_item: ui.menu_item | None = None

    def _is_found(self, profile: Profile) -> bool:
        """
        Check a profile against the search.
        """
        if not self.search.strip():
            return True

        return self.is_text_found(self.rows.generate_profile_text(profile))

    def _needs_person(self, profile: Profile) -> bool:
        """
        Check if a profile has a problem or the AI in it asks something.
        """
        run: AiRun | None = self.run_by_profile_id.get(profile.profile_id)
        is_waiting: bool = bool(run) and run.needs_person

        return is_waiting or self.rows.is_problem(profile)

    def _is_in_filter(self, profile: Profile) -> bool:
        """
        Check a profile against the pressed filter.
        """
        if self.shown_filter == 'running':
            return self.state.manager.is_running(profile.profile_id)

        if self.shown_filter == 'problems':
            return self._needs_person(profile)

        if self.shown_filter == 'alike':
            return profile.profile_id in self.alike_by_id

        return self.shown_filter != 'failed' or profile.profile_id in self.failed_ids

    def _is_shown(self, profile: Profile) -> bool:
        """
        Check a profile against the filter, the tags and the search.
        """
        return (
            self.tag_row.is_fitting(profile)
            and self._is_in_filter(profile)
            and self._is_found(profile)
        )

    def can_start_headless(self, profile: Profile) -> bool:
        """
        Check if sites do not see that a profile runs without a window.
        """
        if profile.browser not in self.windowless_browsers:
            return False

        return (
            profile.browser is not BrowserKind.ABS
            or ChromeSetup.is_identity_enabled(profile)
        )

    def _generate_match_cells(self, profile: Profile, row: dict) -> dict:
        """
        Generate the note or the proxy that has a word of the search the row does not show.
        """
        shown_text: str = ' '.join(
            row[name]
            for name in SEARCHED_CELLS
            if row.get(name)
        )
        for word in self.search.split():
            if self.find_word(word, shown_text):
                continue

            for title, text in self.rows.list_hidden_texts(profile):
                found: re.Match[str] | None = self.find_word(word, text)
                if found:
                    excerpt: str = Formatter.excerpt(
                        text=text,
                        position=found.start(),
                    )
                    return {
                        'match': f'{title}: {excerpt}',
                        'match_title': f'{title}: {text}',
                        'match_class': (
                            'match-note'
                            if title == say('Note')
                            else ''
                        ),
                    }

        return {}

    def _find_alike(self, profile_id: str) -> AlikeProfiles | None:
        """
        Return who shows the device of a profile too, all profiles of Chrome show this computer.
        """
        alike: AlikeProfiles | None = self.alike_by_id.get(profile_id)
        is_known: bool = bool(alike and alike.is_real) and self.shown_filter != 'alike'

        return None if is_known else alike

    def _generate_row(self, profile: Profile) -> dict:
        """
        Generate the row of a profile with the reason why the search found it.
        """
        row: dict = self.rows.generate_profile_row(
            profile=profile,
            new_profile_id=self.new_profile_id,
            alike=self._find_alike(profile.profile_id),
            run=self.run_by_profile_id.get(profile.profile_id),
            last_run=self.last_run_by_profile_id.get(profile.profile_id),
        )
        row['has_code'] = profile.profile_id in self.code_owner_ids
        row['is_check_offered'] = (
            self.shown_filter == 'problems'
            and row.get('can_check_proxy', False)
        )
        row['can_start_headless'] = (
            self.can_start_headless(profile)
            and not row['is_busy']
            and not row['is_stopping']
        )

        return row | self._generate_match_cells(profile=profile, row=row)

    def _show_alike(self):
        """
        Show the filter of profiles with one device while other devices are left for them.
        """
        self.alike_by_id = {
            profile_id: alike
            for profile_id, alike in (
                self.state.manager.checker.alike.find_all().items()
            )
            if alike.free_count
        }
        self.filters.button_by_value['alike'].set_visibility(bool(self.alike_by_id))
        if self.shown_filter == 'alike' and not self.alike_by_id:
            self.shown_filter = 'all'
            self.filters.press('all')
        self.alike_bar.set_visibility(self.shown_filter == 'alike')
        is_chrome: bool = all(
            self.store.get_profile(profile_id).browser is not BrowserKind.ABS
            for profile_id in self.alike_by_id
        )
        sentences: list[str] = [say(ALIKE_TEXT)]
        if is_chrome:
            sentences.append(say(ALIKE_CHROME_TEXT))
        self.alike_label.set_text(Formatter.sentences(sentences))
        self.devices_button.set_visibility(not is_chrome)

    def _list_code_owners(self) -> set[str]:
        """
        Return the profiles that get a key in their row, none while the logins are closed.
        """
        try:
            return self.state.manager.logins.list_code_owners()

        except VAULT_ERRORS:
            return set()

    def _show_failed_bar(self):
        """
        Show how many profiles did not start while the page shows only them.
        """
        is_shown: bool = self.shown_filter == 'failed'
        self.failed_bar.set_visibility(is_shown)
        if is_shown:
            self.failed_label.set_text(
                say(FAILED_STARTS_TEXT, count=len(self.failed_ids)),
            )

    @staticmethod
    def _determine_rank(row: dict) -> int:
        """
        Return the place of a row among those that ask, the open ones and the closed ones.
        """
        return PLACE_BY_ACTION.get(row['action'], len(PLACE_BY_ACTION))

    def _sort_rows(self, rows: list[dict]) -> list[dict]:
        """
        Sort the rows, those under the pointer stay where they are until it leaves the table.
        """
        rows.sort(key=itemgetter('name_sort'))
        rows.sort(key=itemgetter('used_sort'), reverse=True)
        rows.sort(key=self._determine_rank)
        filters: tuple[str, ...] = (
            self.search,
            self.shown_filter,
            *self.tag_row.picked,
        )
        if self.is_pointed and filters == self.seen_filters:
            rows.sort(key=lambda row: self.seen_order.get(row['profile_id'], -1))
        self.seen_filters = filters
        self.seen_order = {row['profile_id']: index for index, row in enumerate(rows)}

        return rows

    def _show_wall(self, profiles: list[Profile]):
        """
        Show the running profiles that fit the search and the tags in place of the table.
        """
        self.table.set_visibility(False)
        self.alike_bar.set_visibility(False)
        self.failed_bar.set_visibility(False)
        self.filter_box.set_visibility(False)
        found: list[Profile] = list(filter(self._is_found, profiles))
        self.tag_row.show(
            profiles=profiles,
            found=list(filter(self.wall.is_on_wall, found)),
        )
        self.wall.show(
            profiles=list(filter(self.tag_row.is_fitting, found)),
            has_filter=bool(self.tag_row.picked or self.search.strip()),
        )

    def refresh(self):
        """
        Redraw the table, the counts and the tag filter, or the form of the first profile.
        """
        profiles: list[Profile] = self.store.list_profiles()
        self.windowless_browsers = self.state.list_windowless_browsers()
        self.run_by_profile_id = {
            run.profile_id: run
            for run in self.state.ai.list_working_runs()
        }
        self.last_run_by_profile_id = {
            run.profile_id: run
            for run in sorted(
                self.state.ai.run_by_id.values(),
                key=attrgetter('created_at'),
            )
            if run.verdict and run.entries
        }
        self.rows.browser_name_by_kind.clear()
        self.code_owner_ids = self._list_code_owners()
        self._show_alike()
        self._show_failed_bar()
        self.first_run_box.set_visibility(not profiles)
        self.table.set_visibility(bool(profiles))
        for tool in self.header_tools:
            tool.set_visibility(bool(profiles))
        self.one_time.refresh()
        if profiles and self.view == 'wall':
            self._show_wall(profiles)
            return

        self.wall.hide()
        found: list[Profile] = [
            profile
            for profile in profiles
            if self._is_in_filter(profile) and self._is_found(profile)
        ]
        self.tag_row.show(profiles=profiles, found=found)
        running_count: int = sum(
            self.state.manager.is_running(profile.profile_id)
            for profile in profiles
        )
        self.filters.show_counts({
            'all': len(profiles),
            'running': running_count,
            'problems': sum(map(self._needs_person, profiles)),
            'alike': len(self.alike_by_id),
        })
        self.show_rows(self._sort_rows([
            self._generate_row(profile)
            for profile in found
            if self.tag_row.is_fitting(profile)
        ]))
        if not profiles:
            self.first_run.refresh()

    def _take_pointer(self, is_over: bool):
        """
        Keep the order of the rows while the pointer is over them.
        """
        self.is_pointed = is_over
        if not is_over:
            self.refresh()

    def show_view(self, view: str):
        """
        Show the profiles as a list or as a wall of live pages.
        """
        self.view = view
        self.view_button.show(view)
        self.clear_selection()
        self.refresh()

    def _refresh_download(self):
        """
        Redraw the rows that wait for a browser or Mihomo when its download moves on.
        """
        tunnel: TunnelSetup = self.state.tunnel
        if not self.state.waiting_profile_ids and not tunnel.download:
            return

        download_text: str = Formatter.sentences([
            *map(
                self.state.generate_download_text,
                self.state.download_by_browser,
            ),
            tunnel.generate_progress_text() if tunnel.download else '',
        ])
        if download_text != self.seen_download:
            self.seen_download = download_text
            self.refresh()

    def _refresh_stopping(self):
        """
        Redraw the rows when a browser begins to close, a person or a script can close it too.
        """
        stopping_ids: list[str] = self.state.list_stopping_ids()
        if stopping_ids != self.seen_stopping_ids:
            self.seen_stopping_ids = stopping_ids
            self.refresh()

    def _refresh_runs(self):
        """
        Redraw the rows when the work of the AI, a warm-up or a schedule moves on in a profile.
        """
        run_texts: dict[str, str] = {
            run.run_id: self.rows.generate_run_text(run)
            for run in self.state.ai.list_working_runs()
        }
        for warm_up in self.state.warm_up.list_busy_runs():
            run_texts[warm_up.run_id] = (
                self.rows.warm_up_words.generate_text(warm_up)
            )
        for schedule in self.state.warm_up_planner.schedules:
            if schedule.next_at:
                run_texts[schedule.schedule_id] = Formatter.at(schedule.next_at)
        if run_texts != self.seen_run_texts:
            self.seen_run_texts = run_texts
            self.refresh()

    def _forget_created(self):
        """
        Stop to highlight the new profile.
        """
        self.new_profile_id = None

    def show_bulk_bar(self):
        """
        Show the bulk actions, the start without a window for profiles that can hide it.
        """
        super().show_bulk_bar()
        self.headless_item.set_visibility(any(
            self.can_start_headless(self.store.get_profile(profile_id))
            for profile_id in self.list_selected_ids()
        ))

    def clear_filters(self):
        """
        Show every profile again.
        """
        self.tag_row.set_picked([])
        super().clear_filters()

    def _show_problems(self):
        """
        Show only the profiles with a problem, a failed warm-up is one.
        """
        self.clear_filters()
        self.shown_filter = 'problems'
        self.filters.press('problems')
        self.refresh()

    def show_failed(self, profile_ids: list[str]):
        """
        Show only the profiles that did not start.
        """
        if self.open_profiles:
            self.open_profiles()
        self.editor.show_list()
        self.failed_ids = profile_ids
        self.view = 'list'
        self.view_button.show('list')
        self.clear_filters()
        self.shown_filter = 'failed'
        self.filters.press('failed')
        self.refresh()

    def read_place(self) -> PagePlace:
        """
        Return which profiles the page shows and the one in the open panel.
        """
        place: PagePlace = super().read_place()
        # Trap: a new page at '/?shown_filter=failed' has no list of the failed starts.
        if self.shown_filter == 'failed':
            place['shown_filter'] = 'all'

        return place | PagePlace(
            tags='\n'.join(self.tag_row.picked),
            profile_id=self.editor.opened_id,
            view=self.view if self.view != 'list' else '',
        )

    def open_place(self, place: PagePlace):
        """
        Show the profiles of a place and the panel that was open there.
        """
        self.tag_row.set_picked(place.get('tags', '').split('\n'))
        super().open_place(place)
        if place.get('view') == 'wall':
            self.show_view('wall')
        self.editor.open_again(place.get('profile_id', ''))

    def _show_created(self, profile_id: str):
        """
        Show the row of a new profile and highlight it once.
        """
        self.new_profile_id = profile_id
        profile: Profile = self.store.get_profile(profile_id)
        self.view = 'list'
        self.view_button.show('list')
        if not self._is_shown(profile):
            self.clear_filters()
        self.refresh()
        index: int = self.seen_order[profile_id]
        self.table.pagination = {
            **self.table.pagination,
            'sortBy': None,
            'descending': False,
            'page': index // TABLE_PAGE_SIZE + 1,
        }
        # Trap: the closed panel gives the focus back to 'New profile' after its transition.
        ui.run_javascript(
            'setTimeout(() => {'
            f' const name = document.querySelector(\'[data-profile="{profile_id}"]\');'
            ' name?.scrollIntoView({block: "center"}); name?.focus(); }, 300)',
        )
        # Trap: q-table draws the row again, and 'animation' of its CSS starts again.
        ui.timer(3.0, self._forget_created, once=True)

    def _clone_profile(self, profile_id: str):
        """
        Clone a profile without its browser data.
        """
        clone: Profile = self.state.families.clone_profile(profile_id)
        self.state.mark_changed()
        self._show_created(clone.profile_id)
        self.proxy_actions.try_sessions(
            profile_ids=[clone.profile_id],
            client=ui.context.client,
        )
        self.warm_up_hint.show([clone.profile_id])

    def _keep_profile(self, profile_id: str):
        """
        Turn a one-time profile into a usual one.
        """
        profile: Profile = self.store.update_profile(
            profile_id=profile_id,
            changes={'throwaway': False},
        )
        self.state.mark_changed()
        Toast.show(say('{profile} stays after you close it.', profile=profile.name))

    async def _delete_profile(self, profile_id: str) -> Deletion:
        """
        Stop a profile and move it into the trash.
        """
        try:
            trash_id: str | None = await self.state.manager.delete_profile(
                profile_id,
            )

        except ProfileAlreadyRunningError as error:
            return Deletion(refusal=say_finished(str(error)))

        except ProfileNotFoundError:
            return Deletion()

        return Deletion(trash_id=trash_id or '')

    async def _delete_profiles(self, profile_ids: list[str]):
        """
        Move profiles into the trash, one that is open in another program stays.
        """
        name: str = ''
        if len(profile_ids) == 1:
            name = self.store.get_profile(profile_ids[0]).name
        self.state.cancel_starts(profile_ids)
        deletions: list[Deletion] = await asyncio.gather(
            *map(self._delete_profile, profile_ids),
        )
        self.state.mark_changed()
        trash_ids: list[str] = [
            deletion.trash_id
            for deletion in deletions
            if deletion.trash_id
        ]
        if trash_ids:
            Toast.show_undo(
                text=(
                    say('{name} is in the trash.', name=name)
                    if name
                    else say('{count} profiles are in the trash.', count=len(trash_ids))
                ),
                on_undo=partial(self.trash_dialog.restore, trash_ids),
            )
        reasons: list[str] = [
            deletion.refusal
            for deletion in deletions
            if deletion.refusal
        ]
        if not reasons:
            return

        count_text: str = ''
        if len(reasons) > 1:
            count_text = say(
                '{refused_count} of {count} profiles were not deleted.',
                refused_count=len(reasons),
                count=len(profile_ids),
            )
        Toast.error(Formatter.sentences([count_text, Formatter.sentence(reasons[0])]))

    @staticmethod
    def _generate_tasks_text(text: str, tasks: list[AiTask]) -> str:
        """
        Generate a sentence with the titles of tasks, empty without a task.
        """
        if not tasks:
            return ''

        titles: list[str] = [
            say('“{title}”', title=Formatter.cut(text=task.title, limit=60))
            for task in tasks
        ]

        return say(text, names=Formatter.names(titles))

    def _generate_delete_text(
        self,
        profile_ids: list[str],
        is_question_due: bool,
    ) -> str:
        """
        Generate the question before a deletion with what it closes and stops, empty for none.
        """
        is_single: bool = len(profile_ids) == 1
        sentences: list[str] = []
        open_count: int = sum(map(self.state.manager.is_open, profile_ids))
        if open_count:
            sentences.append(
                say(DELETE_OPEN_TEXT)
                if is_single
                else say(DELETE_MANY_OPEN_TEXT, count=open_count),
            )
        busy_ids: set[str] = {
            run.task_id
            for run in self.state.ai.run_by_id.values()
            if run.profile_id in profile_ids and self.state.ai.is_busy(run)
        }
        sentences += [
            self._generate_tasks_text(
                text=DELETE_BUSY_TEXT if is_single else DELETE_MANY_BUSY_TEXT,
                tasks=[
                    task
                    for task in self.state.ai.list_tasks()
                    if task.task_id in busy_ids
                ],
            ),
            self._generate_tasks_text(
                text=(
                    DELETE_PLANNED_TEXT
                    if is_single
                    else DELETE_MANY_PLANNED_TEXT
                ),
                tasks=[
                    task
                    for task in self.state.ai.list_tasks()
                    if task.plan.week_days
                    and set(task.row_ids).intersection(profile_ids)
                ],
            ),
        ]
        one_time_names: list[str] = [
            profile.name
            for profile in self.store.list_profiles()
            if profile.throwaway and profile.profile_id in profile_ids
        ]
        is_question_due |= (
            bool(one_time_names)
            or len(profile_ids) >= DELETE_QUESTION_COUNT
        )
        if not any(sentences) and not is_question_due:
            return ''

        one_time_text: str = ONE_TIME_VANISH_TEXT
        if len(one_time_names) < len(profile_ids):
            one_time_text = DELETE_ONE_TIME_TEXT
            trash_text: str = TRASH_ONE_TEXT if is_single else TRASH_MANY_TEXT
            sentences.append(say(trash_text, days=TRASH_DAYS))
        if one_time_names:
            sentences.append(
                say(
                    one_time_text,
                    names=Formatter.names(one_time_names),
                    count=len(one_time_names),
                ),
            )

        return Formatter.sentences(sentences)

    async def confirm_delete(
        self,
        profile_ids: list[str],
        is_question_due: bool = False,
    ):
        """
        Move profiles into the trash, ask first about many or about what goes on in them.
        """
        text: str = self._generate_delete_text(
            profile_ids=profile_ids,
            is_question_due=is_question_due,
        )
        if not text:
            await self._delete_profiles(profile_ids)
            return

        title: str = say('Delete {count} profiles?', count=len(profile_ids))
        if len(profile_ids) == 1:
            title = say('Delete {name}?', name=self.store.get_profile(profile_ids[0]).name)
        ConfirmDialog.show(
            title=title,
            text=text,
            button_title=say('Delete'),
            on_confirm=partial(self._delete_profiles, profile_ids),
        )

    def _open_proxy_dialog(self, profile_ids: list[str]):
        """
        Ask which proxy profiles get.
        """
        ProxyDialog(
            state=self.state,
            profiles=[
                self.store.get_profile(profile_id)
                for profile_id in profile_ids
            ],
        ).show()

    def _show_warm_up(self, profile_id: str):
        """
        Show what a profile has done in its last warm-up.
        """
        run: WarmUpRun | None = self.state.find_warm_up(profile_id)
        if run:
            WarmUpJournal(
                state=self.state,
                starter=self.starter,
                run=run,
            ).show()

    def _open_wishes(self, profile_ids: list[str]):
        """
        Ask for the wishes for a warm-up.
        """
        WarmUpDialog(
            state=self.state,
            starter=self.starter,
            profiles=[
                self.store.get_profile(profile_id)
                for profile_id in profile_ids
            ],
        ).show()

    def open_warm_up(self, profile_ids: list[str]):
        """
        Ask for the wishes for a warm-up, or show the one that goes on.
        """
        if len(profile_ids) == 1 and self.state.warm_up.is_busy(profile_ids[0]):
            self._show_warm_up(profile_ids[0])
            return

        self._open_wishes(profile_ids)

    async def _check_proxy(self, profile: Profile):
        """
        Check the exit IP of a profile again, a proxy that works takes its old error away.
        """
        profile_id: str = profile.profile_id
        if self.state.tunnel.is_missing(profile.proxy_id):
            Toast.show(say(TUNNEL_WAITS_TEXT))
            return

        if self.rows.has_own_exit(profile):
            await self.child_actions.check(profile_id)
        else:
            await self.proxy_actions.check(profile.proxy_id)
        self._forget_answered([profile])

    def _forget_answered(self, profiles: list[Profile]):
        """
        Take the old error away from the profiles whose proxy works again.
        """
        for profile in profiles:
            if (
                profile.profile_id in self.store.profile_by_id
                and not self.rows.is_proxy_dead(profile)
            ):
                self.state.forget_problem(profile.profile_id)
        self.state.mark_changed()

    async def _check_proxies(self, profile_ids: list[str]):
        """
        Check the exit IP of every profile once and report them together.
        """
        profiles: list[Profile] = [
            profile
            for profile in map(self.store.get_profile, profile_ids)
            if profile.proxy_id in self.store.proxy_by_id
        ]
        if not profiles:
            Toast.show(say('These profiles have no proxy.'))
            return

        profiles = [
            profile
            for profile in profiles
            if profile.profile_id not in self.state.checking_profile_ids
            and profile.proxy_id not in self.state.checking_proxy_ids
        ]
        own_ids: list[str] = [
            profile.profile_id
            for profile in profiles
            if self.rows.has_own_exit(profile)
        ]
        shared_ids: list[str] = list(dict.fromkeys(
            profile.proxy_id
            for profile in profiles
            if profile.profile_id not in own_ids
        ))
        await asyncio.gather(
            self.check_quietly(shared_ids),
            *map(self.child_actions.check, own_ids),
        )
        self._forget_answered(profiles)
        checked: list[Profile] = [
            profile
            for profile in profiles
            if profile.profile_id in self.store.profile_by_id
            and profile.proxy_id in self.store.proxy_by_id
        ]
        if not checked:
            return

        counts: ChildCounts = self.rows.count_checked(checked)
        Toast.show(
            say(
                'Checked {count} profiles: {states}.',
                count=len(checked),
                states=self.rows.describe_counts(counts),
            ),
        )

    def _fix_proxy(self, profile: Profile):
        """
        Show the address of a dead proxy, the profile starts once it is right.
        """
        ProxyEditDialog(
            state=self.state,
            start=partial(self.starter.start, profile.profile_id),
        ).show(profile.proxy_id)

    def _open_browser_dialog(self):
        """
        Ask which browser the selected profiles get.
        """
        BrowserDialog(
            state=self.state,
            profiles=[
                self.store.get_profile(profile_id)
                for profile_id in self.list_selected_ids()
            ],
        ).show()

    async def _renew_ip(self, profile: Profile):
        """
        Give a profile another exit IP and say when it applies.
        """
        actions: StickyActions = self.sticky_actions
        status: StickyStatus | None = await actions.take_new_ip(profile)
        if status:
            Toast.show(f'{profile.name}: {actions.describe_new_ip(status)}')
        self._forget_answered([profile])

    def _open_tag_dialog(self):
        """
        Ask which tags the selected profiles get and lose.
        """
        profiles: list[Profile] = [
            self.store.get_profile(profile_id)
            for profile_id in self.list_selected_ids()
        ]
        TagDialog(state=self.state, profiles=profiles).show()

    async def _start_selected(self):
        """
        Start the selected profiles.
        """
        await self.starter.start_many(self.list_selected_ids())

    async def _start_headless(self, profile_ids: list[str]):
        """
        Start profiles without a window, those that sites would notice stay closed.
        """
        profiles: list[Profile] = list(filter(
            self.can_start_headless,
            map(self.store.get_profile, profile_ids),
        ))
        if len(profiles) < len(profile_ids):
            Toast.show(
                say(WINDOW_NEEDED_TEXT, count=len(profile_ids) - len(profiles)),
            )
        await self.starter.start_many(
            profile_ids=[profile.profile_id for profile in profiles],
            headless=True,
        )

    async def _stop_selected(self):
        """
        Stop the selected profiles.
        """
        await self.starter.stop_many(self.list_selected_ids())

    def _show_run(self, profile_id: str):
        """
        Show the run of the AI that works in a profile or was the last one there.
        """
        run: AiRun | None = (
            self.run_by_profile_id.get(profile_id)
            or self.last_run_by_profile_id.get(profile_id)
        )
        if run:
            self.open_run(run)

    async def run_action(self, event_name: str, profile_id: str):
        """
        Do what a table row or the palette asks for a profile.
        """
        if profile_id not in self.store.profile_by_id:
            self.refresh()
            return

        if event_name == 'start':
            await self.starter.start(profile_id)
        elif event_name == 'start_headless':
            await self._start_headless([profile_id])
        elif event_name == 'stop':
            await self.starter.stop(profile_id)
        elif event_name == 'restart':
            await self.starter.restart(profile_id)
        elif event_name == 'open_run':
            self._show_run(profile_id)
        elif event_name == 'give_back':
            await self.state.ai.drivers.give_back(profile_id)
        elif event_name == 'edit':
            self.editor.show(profile_id)
        elif event_name == 'check':
            await self.check_dialog.show(profile_id)
        elif event_name == 'history':
            self.history_dialog.show(profile_id)
        elif event_name == 'proxy':
            self._open_proxy_dialog([profile_id])
        elif event_name == 'check_proxy':
            await self._check_proxy(self.store.get_profile(profile_id))
        elif event_name == 'fix_proxy':
            self._fix_proxy(self.store.get_profile(profile_id))
        elif event_name == 'ai_task':
            self.open_new_task([profile_id])
        elif event_name == 'download_tunnel':
            await self.starter.start_with_tunnel(profile_id)
        elif event_name == 'connect':
            self.connect_script(profile_id)
        elif event_name == 'cookies':
            await CookiesDialog(
                state=self.state,
                starter=self.starter,
                profile=self.store.get_profile(profile_id),
            ).show()
        elif event_name == 'logins':
            self.open_logins(profile_id)
        elif event_name == 'visits':
            VisitsDialog(
                state=self.state,
                starter=self.starter,
                profile=self.store.get_profile(profile_id),
            ).show()
        elif event_name == 'export':
            ExportDialog(state=self.state, profile_ids=[profile_id]).show()
        elif event_name == 'warm_up':
            self.open_warm_up([profile_id])
        elif event_name == 'warm_up_journal':
            self._show_warm_up(profile_id)
        elif event_name == 'renew_ip':
            await self._renew_ip(self.store.get_profile(profile_id))
        elif event_name == 'fingerprint':
            self.fingerprint.show_renew([profile_id])
        elif event_name == 'reset':
            self.fingerprint.show_reset([profile_id])
        elif event_name == 'clone':
            self._clone_profile(profile_id)
        elif event_name == 'keep':
            self._keep_profile(profile_id)
        elif event_name == 'template':
            self.template_dialog.show(self.store.get_profile(profile_id))
        elif event_name == 'delete':
            await self.confirm_delete([profile_id])

    async def _handle_row_event(
        self, event_name: str, event: GenericEventArguments,
    ):
        """
        Route a click in a table row.
        """
        await self.run_action(
            event_name=event_name,
            profile_id=event.args['profile_id'],
        )

    def _set_note(self, profile_id: str, text: str):
        """
        Save the note of a profile that is still there.
        """
        if profile_id in self.store.profile_by_id:
            self.store.update_profile(
                profile_id=profile_id,
                changes={'notes': text},
            )
            self.state.mark_changed()
            self.refresh()

    def _take_note(self, event: GenericEventArguments):
        """
        Save the note that a person has changed in the table, the notice takes it back.
        """
        profile_id: str = event.args['profile_id']
        profile: Profile | None = self.store.profile_by_id.get(profile_id)
        if not profile:
            return

        old_text: str = profile.notes
        self._set_note(profile_id=profile_id, text=event.args['text'])
        Toast.show_undo(
            text=say('The note of {name} is saved.', name=profile.name),
            on_undo=partial(self._set_note, profile_id, old_text),
        )

    def save_table(self):
        """
        Give a table of all profiles to the browser of the user, Excel needs the mark of UTF-8.
        """
        ui.download.content(
            ProfileTable(self.store).write().encode('utf-8-sig'),
            filename=f'profiles-{datetime.now():%Y-%m-%d}.csv',
            media_type='text/csv',
        )

    def _add_new_menu(self):
        """
        Add the menu beside the main button, several profiles at once and those of other browsers.
        """
        with ui.menu():
            ui.menu_item(
                say('Several new profiles…'),
                on_click=lambda: self.several_dialog.show(),
            )
            ui.menu_item(
                say('Import profiles…'),
                on_click=self.import_dialog.show,
            )

    def _add_header(self):
        """
        Add the title, the search and the main button.
        """
        with PageParts.add_header(say('Profiles')):
            ui.element('div').classes('space')
            self.add_search(say('Search name, tag, IP, country'))
            self.one_time.render()
            with ui.element('div').classes('split-button') as new_box:
                PageParts.add_main_button(
                    title=say('New profile'),
                    hint=say('New profile, shortcut N'),
                    on_click=lambda: self.editor.show(None),
                )
                with Buttons.icon(
                    icon='expand_more',
                    label=say('Several or from another browser'),
                ):
                    self._add_new_menu()
            with Buttons.icon(icon='more_vert', label=say('More')), ui.menu():
                ui.menu_item(
                    say('Shared bookmarks…'),
                    on_click=self.bookmarks_dialog.show,
                )
                schedules_item: ui.menu_item = ui.menu_item(
                    say('Planned warm-ups…'),
                    on_click=self.warm_up_schedules.show,
                )
                table_item: ui.menu_item = ui.menu_item(
                    say('Save the list as CSV'),
                    on_click=self.save_table,
                )
                ui.separator()
                ui.menu_item(say('Trash'), on_click=self.trash_dialog.show)
        self.header_tools = [
            self.search_input,
            new_box,
            table_item,
            schedules_item,
        ]

    def _add_words(self):
        """
        Add the row of words that filter the table, with the button of the other view.
        """
        with ui.element('div').classes('page-words') as self.words_row:
            with ui.element('div') as self.filter_box:
                self.add_filters({
                    'all': say('All'),
                    'running': say('profiles|Open'),
                    'problems': say('Needs you'),
                    'alike': say('Same device'),
                })
            self.tag_row.render()
            with ui.element('div').classes('words-end'):
                self.wall.add_arrange_button()
                self.view_button.render(self.view)
        self.header_tools.append(self.words_row)

    def _add_alike_bar(self):
        """
        Add what the filter of profiles with one device means and the button that parts them.
        """
        with ui.element('div').classes('page-notice') as self.alike_bar:
            self.alike_label = ui.label()
            self.devices_button = Buttons.link(
                say('New devices…'),
                on_click=lambda: self.alike_dialog.show(self.alike_by_id),
            )

    def _add_failed_bar(self):
        """
        Add what the list of failed starts means and the way back to every profile.
        """
        with ui.element('div').classes('page-notice') as self.failed_bar:
            self.failed_label = ui.label()
            Buttons.link(
                say('Clear search and filters'),
                on_click=self.clear_filters,
            )

    def _export_selected(self):
        """
        Ask for the password of a file with the selected profiles.
        """
        profile_ids: list[str] = self.list_selected_ids()
        if profile_ids:
            ExportDialog(state=self.state, profile_ids=profile_ids).show()

    def _add_bulk_bar(self):
        """
        Add the bar of actions on selected profiles.
        """
        more_place: ui.element = self.add_bulk_bar([
            (say('Start'), self._start_selected),
            (say('AI task…'), lambda: self.open_new_task(self.list_selected_ids())),
            (say('Proxy…'), lambda: self._open_proxy_dialog(self.list_selected_ids())),
            (say('Tag…'), self._open_tag_dialog),
        ])
        with more_place, Buttons.icon(icon='more_vert', label=say('More')), ui.menu():
            ui.menu_item(say('Stop'), on_click=self._stop_selected)
            self.headless_item = ui.menu_item(
                say('Start without a window'),
                on_click=lambda: self._start_headless(self.list_selected_ids()),
            )
            ui.menu_item(
                say('Check proxies'),
                on_click=lambda: self._check_proxies(self.list_selected_ids()),
            )
            ui.menu_item(say('Browser…'), on_click=self._open_browser_dialog)
            ui.menu_item(
                say('Warm up…'),
                on_click=lambda: self.open_warm_up(self.list_selected_ids()),
            )
            ui.menu_item(
                say('Export with logins…'),
                on_click=self._export_selected,
            )
            ui.menu_item(
                say('New fingerprint…'),
                on_click=lambda: self.fingerprint.show_renew(
                    self.list_selected_ids(),
                ),
            )
            ui.menu_item(
                say('Reset browser data…'),
                on_click=lambda: self.fingerprint.show_reset(
                    self.list_selected_ids(),
                ),
            )
            ui.menu_item(
                say('Delete'),
                on_click=lambda: self.confirm_delete(self.list_selected_ids()),
            ).classes('bad')

    def _dismiss_legacy_notice(self, notice: ui.element):
        """
        Hide the 1.x notice for good.
        """
        self.store.update_settings({'legacy_converted': 0})
        notice.delete()

    def _add_legacy_notice(self):
        """
        Add the notice about profiles converted from 1.x until it is dismissed.
        """
        converted: int = self.store.settings.legacy_converted
        if not converted:
            return

        with ui.element('div').classes('page-notice') as notice:
            ui.label(
                say(
                    '{count} profiles were converted from version 1.x with their cookies, '
                    'logins and tabs. Their proxies are on the Proxies page.',
                    count=converted,
                ),
            )
            Buttons.link(
                say('Got it'),
                on_click=lambda: self._dismiss_legacy_notice(notice),
            )

    def render(self):
        """
        Add the page to the current container.
        """
        self.editor.render()
        self._add_legacy_notice()
        self._add_header()
        self._add_words()
        self._add_alike_bar()
        self._add_failed_bar()
        self.warm_up_bar.render()
        self.missed_warm_ups.render()
        with ui.element('div').classes('page-body') as self.first_run_box:
            self.first_run.render()
        self.add_table(
            columns=PROFILE_COLUMNS,
            slot_by_column={
                'name': PROFILE_NAME_SLOT,
                'tags': TAGS_SLOT,
                'location': PROFILE_LOCATION_SLOT,
                'notes': NOTES_SLOT,
                'device': DEVICE_SLOT,
                'last_started': LAST_STARTED_SLOT,
                'actions': PROFILE_ACTIONS_SLOT,
            },
        )
        self.table.classes('opens-rows')
        # Workaround: Quasar keeps a title sorted for ever, its third click brings no order back.
        self.table.props(remove='binary-state-sort')
        self.table.on('mouseenter', lambda: self._take_pointer(is_over=True), args=[])
        self.table.on('mouseleave', lambda: self._take_pointer(is_over=False), args=[])
        self._add_bulk_bar()
        row_events: tuple[str, ...] = (
            'start',
            'start_headless',
            'stop',
            'restart',
            'open_run',
            'give_back',
            'edit',
            'check',
            'history',
            'proxy',
            'check_proxy',
            'download_tunnel',
            'connect',
            'cookies',
            'logins',
            'visits',
            'export',
            'warm_up',
            'warm_up_journal',
            'renew_ip',
            'fix_proxy',
            'fingerprint',
            'reset',
            'clone',
            'keep',
            'template',
            'delete',
        )
        for event_name in row_events:
            self.table.on(
                event_name,
                partial(self._handle_row_event, event_name),
            )
        self.table.on(
            'rowClick',
            partial(self._handle_row_event, 'edit'),
            js_handler=ROW_CLICK_HANDLER,
        )
        self.table.on('tag', lambda event: self.tag_row.pick(event.args))
        ui.on('profile_note', self._take_note)
        self.wall.render()
        self.start_refresh()
        ui.timer(0.5, self._refresh_download)
        ui.timer(0.25, self._refresh_stopping)
        ui.timer(0.5, self._refresh_runs)
