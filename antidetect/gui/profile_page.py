import dataclasses
import time
from collections.abc import Awaitable, Callable, Iterator, Set
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from nicegui import ui
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.structures import AiRun, AiTask
from antidetect.browser import ChromeSetup
from antidetect.gui.check import CheckDialog
from antidetect.gui.constants import (
    DEVICE_PROBLEM_FIELDS,
    IDENTITY_CHANGED_IP_TEXT,
    IDENTITY_CHANGED_TEXT,
    IDENTITY_FIELDS,
    IDENTITY_REFUSED_PREFIX,
    LOCATION_PROBLEM_FIELDS,
    MORE_PROBLEM_FIELDS,
    PROXY_PASTE_PLACEHOLDER,
    RUN_BUTTON_ICON_BY_ACTION,
    RUN_BUTTON_TITLE_BY_ACTION,
    SETTING_TITLE_BY_NAME,
)
from antidetect.gui.fingerprint import FingerprintActions
from antidetect.gui.history import HistoryDialog
from antidetect.gui.language import say
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.live_screen import LiveScreen
from antidetect.gui.login_form import LoginForm
from antidetect.gui.login_lines import LoginCodes
from antidetect.gui.profile_cards import CardView, ProfileCards
from antidetect.gui.profile_events import EventList, EventWords
from antidetect.gui.profile_fields import ProfileFields
from antidetect.gui.profile_settings import SettingRows, SettingWords
from antidetect.gui.profile_windows import ProfileWindows
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.structures import FingerprintSummary, PlannedLaunch
from antidetect.gui.widgets import (
    Buttons,
    FolderOpener,
    PropertySheet,
    Toast,
)
from antidetect.launcher import BrowserSession
from antidetect.structures import (
    BrowserKind,
    HistoryEvent,
    Profile,
    SiteLogin,
    StickyState,
)


class ProfilePage(ProfileFields):
    """
    Page of a saved profile with what sites see, its settings and what happened in it.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        run_action: Callable[[str, str], Awaitable[None]] | None,
        open_run: Callable[[AiRun], None] | None,
    ):
        super().__init__(state=state, starter=starter)
        self.run_action: Callable[[str, str], Awaitable[None]] | None = (
            run_action
        )
        self.open_run: Callable[[AiRun], None] | None = open_run
        self.actions: FingerprintActions = FingerprintActions(state)
        self.rows: RowGenerator = RowGenerator(state)
        self.cards: ProfileCards = ProfileCards(
            state=state,
            rows=self.rows,
            summarizer=self.summarizer,
        )
        self.words: SettingWords = SettingWords(state)
        self.codes: LoginCodes = LoginCodes()
        self.windows: ProfileWindows = ProfileWindows(state)
        self.history_dialog: HistoryDialog = HistoryDialog(state)
        self.check_dialog: CheckDialog = CheckDialog(
            state=state,
            open_editor=lambda _, names: self._open_problems(names),
        )
        self.events: EventList = EventList(
            words=EventWords(state=state, states=self.rows.states),
            open_run=self._open_run,
            open_history=self._show_history,
        )
        self.settings: SettingRows = SettingRows(on_open=self._fill_setting)
        self.screen: LiveScreen | None = None
        self.note_event: str = ''
        self.is_deleting: bool = False
        self.line_limit: int = 8
        self.shown_tags: list[str] | None = None
        self.shown_warnings: list[str] | None = None
        self.lines_box_by_name: dict[str, ui.element] = {}
        self.filled_by_name: dict[str, list[object]] = {}
        self.host: ui.element | None = None
        self.page_box: ui.element | None = None

    async def _run(self, event_name: str):
        """
        Save the last edits and do what the menu of the table does for the profile.
        """
        self._save_all()
        with self.host:
            await self.run_action(event_name, self.profile.profile_id)

    def _open_run(self, run_id: str):
        """
        Show a run of the AI on its own page.
        """
        run: AiRun | None = self.state.ai.run_by_id.get(run_id)
        if run:
            self.open_run(run)

    def _show_history(self):
        """
        Show every start of the profile.
        """
        with self.host:
            self.history_dialog.show(self.profile.profile_id)

    def _open_problems(self, names: Set[str]):
        """
        Open the dialog or the row with the fields that are not saved.
        """
        if names & DEVICE_PROBLEM_FIELDS:
            self.device_dialog.open()
        if names & LOCATION_PROBLEM_FIELDS:
            self.clock_dialog.open()
        if names & MORE_PROBLEM_FIELDS:
            self.settings.open_row('window' if 'window' in names else 'developers')

    def _open_refused_keys(self):
        """
        Open the row with the fingerprint keys when abs refused them at the last start.
        """
        problem: str = self.state.find_problem(self.profile.profile_id)
        if problem.startswith(IDENTITY_REFUSED_PREFIX):
            self.settings.open_row('developers')

    def _show_old_ip(self):
        """
        Offer a new IP under a new fingerprint while the profile still has the old one.
        """
        is_ip_old: bool = (
            (self.profile.sticky_key, self.profile.proxy_port) == self.old_login
            and self.profile.profile_id not in self.state.renewing_profile_ids
            and self.state.manager.sticky.describe(self.profile).state
            is StickyState.ACTIVE
        )
        self.identity_label.set_text(
            say(IDENTITY_CHANGED_IP_TEXT)
            if is_ip_old
            else say(IDENTITY_CHANGED_TEXT),
        )
        self.new_ip_button.set_visibility(is_ip_old)

    def _show_saved(self):
        """
        Show whether the profile is saved, what a restart changes and the undo of a fingerprint.
        """
        is_restart_needed: bool = self.state.manager.is_restart_needed(
            self.profile,
        )
        old_identity: dict[str, object] = {
            name: value
            for name, value in self.old_identity.items()
            if getattr(self.profile, name) != value
        }
        last_step: dict[str, object] = (
            self.autosave.steps[-1] if self.autosave.steps else {}
        )
        self.save_status.show(
            saved_text=say('Saved. Applies after a restart.')
            if is_restart_needed
            else say('Saved'),
            has_other_undo=bool(old_identity)
            and last_step.keys() <= IDENTITY_FIELDS,
        )
        self.restart_button.set_visibility(is_restart_needed)
        self.identity_bar.set_visibility(bool(old_identity))
        if old_identity:
            self._show_old_ip()

    def _find_window(self) -> BrowserSession | None:
        """
        Return the open browser of the profile when its window is on the screen of the person.
        """
        session: BrowserSession | None = self.state.manager.get_session(
            self.profile.profile_id,
        )
        is_shown: bool = (
            session is not None
            and self.state.is_local
            and self.windows.has_window(session)
        )

        return session if is_shown else None

    def _show_buttons(self, row: dict):
        """
        Show the buttons that fit the state of the browser, one of them is filled.
        """
        profile_id: str = self.profile.profile_id
        is_busy: bool = self.state.is_busy(profile_id)
        is_stopping: bool = self.state.is_stopping(profile_id)
        is_running: bool = (
            is_stopping or self.state.manager.is_running(profile_id)
        )
        run_title: str = say(RUN_BUTTON_TITLE_BY_ACTION.get(row['action'], ''))
        self.start_button.set_visibility(not is_busy and not is_running)
        self.stop_button.set_visibility(is_busy or is_running)
        stop_title: str = say('Cancel') if is_busy else say('Stop')
        self.stop_button.set_text(say('Stopping') if is_stopping else stop_title)
        self.stop_button.set_enabled(not is_stopping)
        self.window_button.set_visibility(
            is_running
            and not is_stopping
            and not run_title
            and self._find_window() is not None,
        )
        self.start_button.classes(
            add='btn-default' if run_title else 'btn-primary',
            remove='btn-primary' if run_title else 'btn-default',
        )
        self.run_button.set_visibility(bool(run_title))
        self.run_button.set_text(run_title)
        self.run_button.set_icon(RUN_BUTTON_ICON_BY_ACTION.get(row['action']))

    def _show_state_words(self, row: dict):
        """
        Show what goes on in the profile, a closed one without a problem has no words here.
        """
        look: str = row.get('state_look', '')
        is_shown: bool = bool(look) and look != 'muted'
        self.state_line.classes(replace=f'state-line {look}')
        self.state_box.set_visibility(is_shown)
        self.state_label.set_text(row['state_text'])
        note: str = row.get('state_note', '') if is_shown and look != 'bad' else ''
        self.note_event = row.get('state_event', '')
        self.note_label.set_text(note)
        self.note_label.set_visibility(bool(note) and not self.note_event)
        self.note_button.set_text(note)
        self.note_button.set_visibility(bool(note) and bool(self.note_event))

    def _show_header(self, row: dict):
        """
        Show the name, the color, the tags, the note and the state.
        """
        self.title_label.set_text(self.profile.name)
        self.color_mark.style(f'--profile-color: {row["color"]}')
        self.color_mark.set_visibility(bool(row['color']))
        self._show_state_words(row)
        self._show_buttons(row)
        reason: str = ''
        if row['place_text_class'] != 'bad':
            reason = self.formatter.start_error(
                self.state.find_problem(self.profile.profile_id),
            )
        self.reason_label.set_text(reason)
        self.reason_label.set_visibility(bool(reason))
        self.about_label.set_text(self.profile.notes or say('Add a note'))
        if self.profile.tags == self.shown_tags:
            return

        self.shown_tags = self.profile.tags
        self.tags_box.clear()
        with self.tags_box:
            for tag in self.profile.tags:
                ui.label(tag).classes('tag cut')
            if not self.profile.tags:
                ui.label(say('Add a tag'))

    def _show_place_tools(self, row: dict):
        """
        Show what helps the proxy of the profile now.
        """
        is_checking: bool = row['is_ip_busy'] or row['is_proxy_checked']
        is_bad: bool = row['place_text_class'] == 'bad'
        has_proxy: bool = self.profile.proxy_id in self.store.proxy_by_id
        self.paste_input.set_visibility(is_bad and not row.get('tunnel_title'))
        self.check_button.set_visibility(has_proxy and not is_checking)
        self.check_button.set_text(say('Check again') if is_bad else say('verb|Check'))
        self.checking_label.set_visibility(is_checking)
        self.renew_ip_button.set_visibility(
            row['can_renew_ip'] and not is_checking,
        )
        self.renew_ip_button.set_enabled(not is_checking)
        self.tunnel_button.set_visibility(bool(row.get('tunnel_title')))
        self.tunnel_button.set_text(row.get('tunnel_title', ''))
        self.move_button.set_visibility(bool(row.get('is_restart_offered')))

    def _show_screen(self):
        """
        Show the live page of an open profile, a closed one has no picture.
        """
        profile_id: str = self.profile.profile_id
        is_open: bool = (
            self.state.manager.is_running(profile_id)
            and not self.state.is_stopping(profile_id)
        )
        if is_open and not self.screen:
            self.screen = LiveScreen(state=self.state, is_alone=True)
            with self.screen_box:
                self.screen.render()
            self.screen.show(profile_id)
        elif not is_open and self.screen:
            self.screen.leave()
            self.screen = None
            self.screen_box.clear()
        self.screen_box.set_visibility(is_open)

    def _show_warnings(self, summary: FingerprintSummary):
        """
        Show what sites could notice, each sentence once.
        """
        warnings: list[str] = [
            note.text
            for note in summary.notes
            if note.tone != 'hint'
        ]
        warnings += [
            say('{title}: {details}', title=line.title, details=line.value)
            for line in summary.lines
            if line.tone == 'bad'
        ]
        if warnings == self.shown_warnings:
            return

        self.shown_warnings = warnings
        self.warnings_box.clear()
        with self.warnings_box:
            for warning in warnings:
                ui.label(warning).classes('hint warn')

    def _add_login_line(self, login: SiteLogin):
        """
        Add an account with the button that copies its 2FA code.
        """
        with ui.element('div').classes('login-line'):
            with ui.element('div').classes('login-name'):
                ui.label(login.site).classes('login-site cut')
                ui.label(login.login or say('No login')).classes('hint cut')
            if login.two_factor:
                self.codes.add(login)

    def _add_task_line(self, task: AiTask):
        """
        Add a task of the AI with its last outcome in the profile.
        """
        run: AiRun | None = self.words.find_run(task=task, profile=self.profile)
        with ui.element('div').classes('task-line'):
            if run:
                button: ui.element = ui.element('button').props('type=button')
                button.classes('text-button cut')
                button.on('click', partial(self._open_run, run.run_id))
                with button:
                    ui.label(task.title).classes('cut')
            else:
                ui.label(task.title).classes('cut')
            ui.label(
                self.words.describe_task(task=task, profile=self.profile),
            ).classes('hint cut')

    def _fill_setting(self, name: str):
        """
        Show what changes by itself in an open row.
        """
        profile: Profile = self.profile
        lines: list[object] = []
        if name == 'logins':
            lines = self.words.list_logins(profile)
        elif name == 'pages' and self.store.settings.restore_tabs:
            lines = list(profile.tabs)
        elif name == 'warm_up':
            lines = self.words.list_next_warm_ups(profile)
        elif name == 'tasks':
            lines = [
                (task, self.words.describe_task(task=task, profile=profile))
                for task in self.words.list_tasks(profile)
            ]
        if (
            name not in self.lines_box_by_name
            or lines == self.filled_by_name.get(name)
        ):
            return

        self.filled_by_name[name] = lines
        box: ui.element = self.lines_box_by_name[name]
        box.clear()
        with box:
            for line in lines[:self.line_limit]:
                if name == 'logins':
                    self._add_login_line(line)
                elif name == 'tasks':
                    self._add_task_line(line[0])
                else:
                    ui.label(line).classes('hint cut')
        box.set_visibility(bool(lines))

    def _show_facts(self, row: dict):
        """
        Show the cards, the rows of settings and what happened after a change or half a minute.
        """
        shown_key: tuple[object, ...] = (
            *dataclasses.astuple(self.form),
            self.state.version,
            int(time.time() // 30),
        )
        if shown_key == self.shown_key:
            return

        self.shown_key = shown_key
        self.rows.browser_name_by_kind.clear()
        self.device_sheet.set_visibility(self._refresh_fields())
        profile: Profile = self._generate_form_profile()
        launch: PlannedLaunch = self.summarizer.plan_launch(profile)
        self.place_card.show(self.cards.generate_place(
            row=row,
            state_line=self.proxy_field.state_line,
        ))
        self.device_card.show(
            self.cards.generate_device(row=row, launch=launch),
        )
        self.clock_card.show(self.cards.generate_clock(launch))
        summary: FingerprintSummary = self.summarizer.summarize(profile)
        self._show_warnings(summary)
        events: list[HistoryEvent] = self.state.manager.history.list_events(
            profile.profile_id,
        )
        self.settings.show(self.words.describe(profile=profile, events=events))
        self.events.show(profile=profile, events=events)
        if self.settings.opened_name:
            self._fill_setting(self.settings.opened_name)
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        self.headless_item.set_visibility(
            setup.is_headless_hidden(profile)
            and not self.state.manager.is_open(profile.profile_id),
        )
        self.renew_item.set_visibility(profile.browser is BrowserKind.ABS)
        self.reset_item.set_enabled(self.store.has_saved_data(profile))
        self.reset_button.set_enabled(self.store.has_saved_data(profile))
        self.keep_line.set_visibility(profile.throwaway)
        self.keep_label.set_text(row.get('vanish_text', ''))

    def _show_page(self):
        """
        Show the profile as it is now.
        """
        runs: list[AiRun] = [
            run
            for run in self.state.ai.list_working_runs()
            if run.profile_id == self.profile.profile_id
        ]
        row: dict = self.rows.generate_profile_row(
            profile=self._generate_form_profile(),
            new_profile_id=None,
            run=runs[0] if runs else None,
        )
        self._show_header(row)
        self._show_saved()
        self._show_place_tools(row)
        self._show_screen()
        self._show_facts(row)

    def _leave_page(self):
        """
        Delete the page of the profile, the list under it comes back.
        """
        if self.screen:
            self.screen.leave()
            self.screen = None
        for dialog in (
            self.place_dialog,
            self.device_dialog,
            self.clock_dialog,
        ):
            dialog.delete()
        page_box: ui.element = self.page_box
        self.page_box = None
        page_box.delete()

    async def _start(self):
        """
        Save the last edits and start the profile.
        """
        if not self._save_all():
            self.place_dialog.open()
            return

        with self.host:
            await self.starter.start(self.profile.profile_id)
        if self.page_box:
            self._open_refused_keys()

    async def _stop(self):
        """
        Close the browser of the profile, or cancel its start.
        """
        with self.host:
            await self.starter.stop(self.profile.profile_id)

    async def _restart(self):
        """
        Save the last edits and start the running profile again.
        """
        if not self._save_all():
            self.place_dialog.open()
            return

        with self.host:
            await self.starter.restart(self.profile.profile_id)
        if self.page_box:
            self._open_refused_keys()

    async def _show_window(self):
        """
        Bring the window of the browser over the others.
        """
        session: BrowserSession | None = self._find_window()
        if not session:
            return

        try:
            await self.windows.show(session)

        except (PlaywrightError, TimeoutError):
            Toast.error(
                say('The window of {name} does not answer.', name=self.profile.name),
            )

    async def _press_note(self):
        """
        Open what the line beside the state is about.
        """
        if self.note_event == 'restart':
            await self._restart()
        else:
            await self._run(self.note_event)

    async def _press_run(self):
        """
        Open the run that works in the profile, or give the page back to it.
        """
        runs: list[AiRun] = [
            run
            for run in self.state.ai.list_working_runs()
            if run.profile_id == self.profile.profile_id
        ]
        if runs and runs[0].is_page_taken:
            await self._run('give_back')
        elif runs:
            self._open_run(runs[0].run_id)

    async def _check(self):
        """
        Save the last edits and check what a page sees of the profile.
        """
        self._save()
        with self.host:
            await self.check_dialog.show(self.profile.profile_id)

    def _renew_fingerprint(self):
        """
        Ask before a new fingerprint, or take it at once for a profile without browser data.
        """
        self._save()
        if self.store.has_browser_data(self.profile):
            with self.host:
                self.actions.show_renew([self.profile.profile_id])
            return

        self._draw_fingerprint()
        self._save()

    def _undo_identity(self):
        """
        Bring every field of the fingerprint back to its value before the page opened.
        """
        self._save()
        self.autosave.restore(self.old_identity)
        self.old_identity = {}

    def _ask_reset(self):
        """
        Ask before deleting the browser data of the profile.
        """
        with self.host:
            self.actions.show_reset(
                profile_ids=[self.profile.profile_id],
                on_done=self.old_identity.clear,
            )

    def _take_pasted(self):
        """
        Give the profile the proxy that the person has pasted into its card.
        """
        text: str = (self.paste_input.value or '').strip()
        if not text:
            self.paste_input.error = None
            return

        self.proxy_field.paste_input.set_value(text)
        if self.proxy_field.take_typed():
            self.paste_input.set_value('')
            self.paste_input.error = None
            self._save()
            return

        self.paste_input.error = self.proxy_field.paste_input.error
        self.proxy_field.paste_input.set_value('')

    def _add_login(self):
        """
        Ask for a new account of the profile.
        """
        with self.host:
            LoginForm(
                state=self.state,
                profile=self.profile,
                on_saved=lambda _: self.state.mark_changed(),
            ).show()

    def _add_lines_box(self, name: str):
        """
        Add the place for the lines of a row that change by themselves.
        """
        self.lines_box_by_name[name] = ui.element('div').classes('setting-lines')

    def _add_links(self, links: list[tuple[str, Callable[[], object]]]):
        """
        Add links in a line.
        """
        with ui.element('div').classes('sheet-line long links'):
            for title, on_click in links:
                Buttons.link(title, on_click=on_click)

    def _add_account_rows(self):
        """
        Add the accounts, the first pages and the extensions.
        """
        with self.settings.add('logins', say(SETTING_TITLE_BY_NAME['logins'])):
            self._add_lines_box('logins')
            self._add_links([
                (say('Open the logins'), partial(self._run, 'logins')),
                (say('Add a login…'), self._add_login),
            ])
        with self.settings.add('pages', say(SETTING_TITLE_BY_NAME['pages'])):
            self._add_lines_box('pages')
            self._add_start_pages()
        with self.settings.add('extensions', say(SETTING_TITLE_BY_NAME['extensions'])):
            self._add_extension_field()

    def _add_work_rows(self):
        """
        Add the cookies, the warm-up and the tasks of the AI.
        """
        with self.settings.add('cookies', say(SETTING_TITLE_BY_NAME['cookies'])):
            self._add_links([
                (say('Cookies…'), partial(self._run, 'cookies')),
                (say('Import browsing history…'), partial(self._run, 'visits')),
            ])
            self.reset_button = Buttons.link(
                say('Reset browser data…'),
                on_click=self._ask_reset,
            )
            self.reset_button.classes('bad self-start')
        with self.settings.add('warm_up', say(SETTING_TITLE_BY_NAME['warm_up'])):
            self._add_lines_box('warm_up')
            self._add_links([
                (say('Warm up…'), partial(self._run, 'warm_up')),
            ])
        with self.settings.add('tasks', say(SETTING_TITLE_BY_NAME['tasks'])):
            self._add_lines_box('tasks')
            self._add_links([(say('AI task…'), partial(self._run, 'ai_task'))])

    def _add_profile_facts(self):
        """
        Add the id, the folder and the date of a saved profile.
        """
        data_path: Path = self.store.determine_browser_path(self.profile)
        with PropertySheet.add_row('Id'), ui.element('div').classes('sheet-line value-line'):
            ui.label(self.profile.profile_id).classes('mono')
            copy_button: ui.button = Buttons.link(say('Copy'))
            copy_button.props['data-copy'] = self.profile.profile_id
        with (
            PropertySheet.add_row(say('Data folder')),
            ui.element('div').classes('sheet-line value-line'),
        ):
            ui.label(str(data_path)).classes('mono path')
            if self.state.is_local:
                Buttons.link(
                    say('verb|Open'),
                    on_click=partial(FolderOpener.open_folder, data_path),
                )
        with PropertySheet.add_row(say('Created')):
            created: str = self.formatter.full_date(self.profile.created_at)
            if self.profile.legacy:
                created = say('{date}, converted from version 1.x', date=created)
            ui.label(created)

    def _add_system_rows(self):
        """
        Add the window, the memory and what scripts need.
        """
        with (
            self.settings.add('window', say(SETTING_TITLE_BY_NAME['window'])),
            ui.element('div').classes('sheet'),
        ):
            with PropertySheet.add_row(say('Window size')):
                self._add_window_fields(say('Fixed'))
            with PropertySheet.add_row(say('Memory')):
                self._add_memory_switch()
        with (
            self.settings.add('developers', say(SETTING_TITLE_BY_NAME['developers'])),
            ui.element('div').classes('sheet'),
        ):
            self._add_port_switch()
            self._add_links([
                (say('Connect a script…'), partial(self._run, 'connect')),
            ])
            self._add_fingerprint_rows()
            self._add_profile_facts()

    @contextmanager
    def _add_dialog(self, title: str) -> Iterator[ui.dialog]:
        """
        Add a dialog whose fields save themselves like those of the page.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog saves-itself'):
            ui.label(title).classes('dialog-title')
            with ui.element('div').classes('sheet'):
                yield dialog
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(dialog.close)
        dialog.on('hide', self._save_all)

    def _add_dialogs(self):
        """
        Add the dialogs of the cards.
        """
        with self._add_dialog(say('Location')) as self.place_dialog:
            with PropertySheet.add_row(say('Proxy')):
                self._add_proxy_field(on_restart=self._restart)
            self._add_place_rows()
        with self._add_dialog(say('Device and browser')) as self.device_dialog:
            self._add_browser_rows()
            self._add_device_rows()
        with self._add_dialog(say('Language and time')) as self.clock_dialog:
            self._add_clock_rows()

    def _add_cards(self):
        """
        Add the cards about what sites see with the links that change it.
        """
        with ui.element('div').classes('fact-cards'):
            self.place_card = CardView(say('Location'))
            self.device_card = CardView(say('Device and browser'))
            self.clock_card = CardView(say('Language and time'))
        with self.place_card.tools_box:
            self.paste_input = ui.input(placeholder=say('Paste another proxy'))
            self.paste_input.classes('mono w-full')
            PropertySheet.name_control(
                control=self.paste_input,
                title=say('Paste another proxy'),
            )
            self.paste_input.props['title'] = say(PROXY_PASTE_PLACEHOLDER)
            self.paste_input.on('keydown.enter', self._take_pasted)
            self.paste_input.on('blur', self._take_pasted)
        self.tunnel_button = self.place_card.add_link(
            title='',
            on_click=partial(self._run, 'download_tunnel'),
        )
        self.move_button = self.place_card.add_link(
            title=say('Restart'),
            on_click=self._restart,
        )
        self.place_card.add_link(
            title=say('Change proxy…'),
            on_click=self.place_dialog.open,
        )
        self.renew_ip_button = self.place_card.add_link(
            title=say('New IP'),
            on_click=partial(self._run, 'renew_ip'),
        )
        self.check_button = self.place_card.add_link(
            title=say('verb|Check'),
            on_click=partial(self._run, 'check_proxy'),
        )
        with self.place_card.links_box:
            self.checking_label = ui.label(say('Checking…')).classes('hint').props('role=status')
        self.device_card.add_link(
            title=say('Change device'),
            on_click=self.device_dialog.open,
        )
        self.clock_card.add_link(
            title=say('Change…'),
            on_click=self.clock_dialog.open,
        )

    def _add_notices(self):
        """
        Add what the person has to know: a failed start, old cookies, what sites could notice.
        """
        self.reason_label = ui.label().classes('bad profile-reason').props('role=status')
        with ui.element('div').classes('notice-bar') as self.identity_bar:
            self.identity_label = ui.label(say(IDENTITY_CHANGED_TEXT))
            Buttons.link(say('Undo'), on_click=self._undo_identity)
            self.new_ip_button = Buttons.link(
                say('New IP'),
                on_click=partial(self._run, 'renew_ip'),
            )
            Buttons.link(say('Reset browser data…'), on_click=self._ask_reset)
        self.identity_bar.set_visibility(False)
        with ui.element('div').classes('notice-bar') as self.keep_line:
            self.keep_label = ui.label()
            Buttons.link(
                say('Keep this profile with its cookies and logins'),
                on_click=partial(self._run, 'keep'),
            )

    def _add_menu(self):
        """
        Add what the person seldom does with a profile.
        """
        with Buttons.icon(icon='more_vert', label=say('More')), ui.menu():
            ui.menu_item(say('Check profile…'), on_click=self._check)
            self.headless_item = ui.menu_item(
                say('Start without a window'),
                on_click=partial(self._run, 'start_headless'),
            )
            self.renew_item = ui.menu_item(
                say('New fingerprint…'),
                on_click=self._renew_fingerprint,
            )
            self.reset_item = ui.menu_item(
                say('Reset browser data…'),
                on_click=self._ask_reset,
            )
            ui.separator()
            ui.menu_item(say('Clone'), on_click=self._clone)
            ui.menu_item(
                say('Save as a template…'),
                on_click=partial(self._run, 'template'),
            )
            ui.menu_item(
                say('Export with logins…'),
                on_click=partial(self._run, 'export'),
            )
            ui.separator()
            ui.menu_item(
                say('Delete'),
                on_click=self._delete,
            ).classes('bad')

    def _add_name(self):
        """
        Add the name, a click opens its field with the colors.
        """
        with ui.element('button').props('type=button').classes('profile-name') as button:
            button.props['title'] = say('Name')
            self.color_mark = ui.element('span').classes('profile-color')
            self.title_label = ui.label(self.profile.name).classes('page-title cut')
            with ui.menu().classes('form-menu') as menu, ui.element('div').classes('sheet'):
                with PropertySheet.add_row(say('Name')):
                    self._add_name_field()
                    self.name_input.props('autofocus').on('keydown.enter', menu.close)
                with PropertySheet.add_row(say('Color')):
                    self._add_color_field()
            menu.on('hide', self._save_all)

    def _add_state(self):
        """
        Add the word about what goes on in the profile with the line about it.
        """
        with (
            ui.element('div').classes('profile-state') as self.state_box,
            ui.element('div').classes('state-line') as self.state_line,
        ):
            ui.spinner(size='12px', color=None)
            ui.element('span').classes('dot')
            self.state_label = ui.label()
        self.note_label = ui.label().classes('state-note cut')
        self.note_button = Buttons.link('', on_click=self._press_note)
        self.note_button.classes('state-note')

    def _add_header(self):
        """
        Add the way back, the name, the state and the buttons of the browser.
        """
        with ui.element('div').classes('page-header profile-header'):
            Buttons.icon(
                icon='chevron_left',
                label=say('Back'),
                on_click=self._close,
            ).classes('page-back')
            self._add_name()
            self._add_state()
            ui.element('div').classes('space')
            self.stop_button = Buttons.default(say('Stop'), on_click=self._stop, icon='stop')
            self.stop_button.classes('btn-stopping').props['title'] = say('Stop')
            self.start_button = Buttons.primary(
                say('Start'),
                on_click=self._start,
                icon='play_arrow',
            )
            self.window_button = Buttons.primary(
                say('Show the window'),
                on_click=self._show_window,
                icon='open_in_new',
            )
            self.run_button = Buttons.primary('', on_click=self._press_run)
            for button in (
                self.start_button,
                self.stop_button,
                self.window_button,
            ):
                Buttons.disable_hidden(button)
            self._add_menu()

    def _add_about(self):
        """
        Add the tags and the note, a click opens their fields, and whether all is saved.
        """
        with ui.element('div').classes('profile-about'):
            with ui.element('button').props('type=button').classes('about-button') as button:
                button.props['title'] = say('Tags')
                self.tags_box = ui.element('span').classes('about-tags')
                ui.icon('sym_o_add')
                with ui.menu().classes('form-menu') as tags_menu:
                    self.tags_field.render()
                tags_menu.on('hide', self._save_all)
            with ui.element('button').props('type=button').classes('about-button') as button:
                button.props['title'] = say('Notes')
                self.about_label = ui.label().classes('cut')
                with ui.menu().classes('form-menu') as notes_menu:
                    self._add_notes_field()
                notes_menu.on('hide', self._save_all)
            ui.element('div').classes('space')
            self.save_status.render()
            self.restart_button = Buttons.link(say('Restart'), on_click=self._restart)
            Buttons.disable_hidden(self.restart_button)

    def _add_body(self):
        """
        Add the cards, the rows of settings and what happened.
        """
        with ui.element('div').classes('page-body profile-body'):
            self._add_notices()
            self._add_cards()
            self.warnings_box = ui.element('div').classes('profile-warnings')
            with ui.element('div').classes('profile-columns'):
                with ui.element('div').classes('profile-settings'):
                    self._add_account_rows()
                    self._add_work_rows()
                    self._add_system_rows()
                with ui.element('div').classes('profile-now'):
                    self.screen_box = ui.element('div').classes('now-screen')
                    self.events.render()

    def _add_page(self):
        """
        Add the page over the list of its tab.
        """
        self.is_deleting = False
        self.shown_tags = None
        self.shown_warnings = None
        self.lines_box_by_name = {}
        self.filled_by_name = {}
        self.settings = SettingRows(on_open=self._fill_setting)
        self.codes = LoginCodes()
        with self.host, ui.element('div').classes('profile-page') as self.page_box:
            self._add_dialogs()
            self._add_header()
            self._add_about()
            self._add_body()
            ui.timer(1.0, self.codes.refresh)
