from collections.abc import Callable
from functools import partial

from nicegui import Client, background_tasks, ui
from pydantic import SecretStr

from antidetect.extensions import ExtensionCatalog
from antidetect.gui.constants import (
    LOST_PROXIES_TEXT,
    MISSING_EXTENSIONS_TEXT,
    MOVE_CHECK_TEXT,
    MOVE_COLUMNS,
    MOVE_FINGERPRINT_TEXT,
    MOVE_NOTE_COLUMNS,
    MOVE_NOTHING_TEXT,
    REFRESH_INTERVAL_S,
    SOURCE_LOOK_BY_KIND,
)
from antidetect.gui.extensions import AddExtensionDialog
from antidetect.gui.import_run import ProfileImportRun
from antidetect.gui.language import say, say_columns, say_finished
from antidetect.gui.slots import IMPORT_NAME_SLOT, IMPORT_NOTE_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.moving.constants import (
    BETA_TEXT,
    OWN_IP_TEXT,
    SOURCE_INFO_BY_KIND,
)
from antidetect.moving.installed import ProgramFinder
from antidetect.moving.mover import SOURCE_BY_KIND, ProfileMover
from antidetect.moving.source import SourceError, SourceStoppedError
from antidetect.moving.structures import (
    SourceAccess,
    SourceExtension,
    SourceInfo,
    SourceKind,
)
from antidetect.structures import (
    Extension,
    ExtensionPlace,
    ListedProfile,
    ProfileList,
)


class SourceTiles:
    """
    Antidetect browsers that profiles come from, a click picks one.
    """

    def __init__(self, on_pick: Callable[[SourceKind], object]):
        self.on_pick: Callable[[SourceKind], object] = on_pick
        self.found_kinds: set[SourceKind] = ProgramFinder().find()

    @staticmethod
    def add_mark(kind: SourceKind):
        """
        Add the letters of a browser on its color.
        """
        letters, color = SOURCE_LOOK_BY_KIND[kind]
        mark: ui.label = ui.label(letters).classes('source-mark')
        mark.style(f'background: {color}').props('aria-hidden=true')

    def render(self):
        """
        Add the tiles to the current container, the browsers of this computer are the first.
        """
        kinds: list[SourceKind] = sorted(
            SOURCE_INFO_BY_KIND,
            key=lambda kind: kind not in self.found_kinds,
        )
        with ui.element('div').classes('source-tiles'):
            for kind in kinds:
                info: SourceInfo = SOURCE_INFO_BY_KIND[kind]
                tile: ui.element = ui.element('button').props('type=button')
                tile.classes('source-tile').on('click', partial(self.on_pick, kind))
                with tile:
                    self.add_mark(kind)
                    with ui.element('span').classes('source-words'):
                        with ui.element('span').classes('source-name'):
                            ui.label(info.title).classes('source-title')
                            if info.is_beta:
                                ui.label(say('Beta')).classes('tag')
                        if kind in self.found_kinds:
                            found_text: str = say('Found on this computer')
                            ui.label(found_text).classes('hint ok')
                        else:
                            ui.label(say(info.need)).classes('hint')


class ProfileMovePanel:
    """
    Screens of the import dialog that take the profiles of another antidetect browser.
    """

    def __init__(
        self,
        state: GuiState,
        dialog: ui.dialog,
        card: ui.card,
        kind: SourceKind,
        on_back: Callable[[], object],
        on_files: Callable[[], object],
    ):
        self.state: GuiState = state
        self.dialog: ui.dialog = dialog
        self.card: ui.card = card
        self.kind: SourceKind = kind
        self.info: SourceInfo = SOURCE_INFO_BY_KIND[kind]
        self.on_back: Callable[[], object] = on_back
        self.on_files: Callable[[], object] = on_files
        self.token: str = ''
        self.port: int | None = self.info.port
        self.takes_cookies: bool = True
        self.known_count: int = 0
        self.mover: ProfileMover | None = None
        self.run: ProfileImportRun | None = None
        self.port_sheet: ui.element | None = None
        self.port_toggle: ui.button | None = None
        self.find_button: ui.button | None = None
        self.move_button: ui.button | None = None
        self.status_label: ui.label | None = None
        self.problem_label: ui.label | None = None
        self.help_line: ui.element | None = None
        self.cookies_button: ui.button | None = None
        self.extensions_box: ui.element | None = None
        self.added_extensions: dict[SourceExtension, Extension] = {}
        self.client: Client = ui.context.client
        self.catalog: ExtensionCatalog = ExtensionCatalog(state.manager.store)
        self.progress_bar: ui.linear_progress | None = None
        self.table: ui.table | None = None

    @property
    def title(self) -> str:
        """
        Return the name of the browser.
        """
        return self.info.title

    def _add_title(self, title: str) -> ui.label:
        """
        Add the title of a screen beside the letters of the browser.
        """
        with ui.element('div').classes('source-header'):
            SourceTiles.add_mark(self.kind)
            title_label: ui.label = ui.label(title).classes('dialog-title')

        return title_label

    def _describe_wait(self) -> str:
        """
        Return why nothing happens for a while, '' while requests go.
        """
        wait_s: int = self.mover.source.wait_s
        if not wait_s:
            return ''

        return say(
            '{title} asks to wait {seconds} s',
            title=self.title,
            seconds=wait_s,
        )

    def _add_line_table(
        self,
        rows: list[dict[str, object]],
        columns: list[dict[str, str]],
        is_selectable: bool,
    ) -> ui.table:
        """
        Add a table of profiles, those with a note are above the others.
        """
        table: ui.table = ui.table(
            columns=columns,
            rows=sorted(rows, key=lambda row: not row['note']),
            row_key='line',
            selection='multiple' if is_selectable else None,
            pagination={'rowsPerPage': 0},
        )
        table.props('flat hide-bottom virtual-scroll').classes('events import')
        table.add_slot('body-cell-name', IMPORT_NAME_SLOT)
        table.add_slot('body-cell-note', IMPORT_NOTE_SLOT)
        TableColumns('import').attach(table)

        return table

    def _take_extension(self, wanted: SourceExtension, extension: Extension):
        """
        Load a new extension in the profiles that had it in the other browser.
        """
        place: ExtensionPlace = self.catalog.find_place(extension)
        profile_ids: list[str] = self.mover.missing_extensions[wanted]
        if not place.every_profile:
            self.catalog.place(
                extension=extension,
                place=place._replace(
                    profile_ids=(*place.profile_ids, *profile_ids),
                ),
            )
        self.state.mark_changed()
        self.added_extensions[wanted] = extension
        self._show_extensions()

    async def _open_extension(self, wanted: SourceExtension):
        """
        Ask for an extension that the app does not have, one without an id needs its link or file.
        """
        with self.client:
            dialog: AddExtensionDialog = AddExtensionDialog(
                state=self.state,
                on_added=partial(self._take_extension, wanted),
                one_title=say('The profiles that had it'),
            )
            if wanted.extension_id:
                await dialog.show_known(wanted.extension_id)
            else:
                dialog.show()

    def _add_extension(self, wanted: SourceExtension):
        """
        Add the row of an extension of the other browser.
        """
        added: Extension | None = self.added_extensions.get(wanted)
        title: str = wanted.title or wanted.extension_id
        with ui.element('div').classes('source-extension'):
            if added:
                ui.label(added.title).classes('path')
                count: int = len(self.catalog.list_users(added))
                users_text: str = say('It loads in {count} profiles.', count=count)
                ui.label(users_text).classes('hint ok')
                return

            if wanted.url:
                ui.link(title, wanted.url, new_tab=True).classes('path')
            else:
                ui.label(title).classes('path')
            add_button: ui.button = Buttons.default(
                say('Add'),
                on_click=partial(self._open_extension, wanted),
            )
            add_button.props['aria-label'] = say('Add {name}', name=title)

    def _show_extensions(self):
        """
        Show the extensions of the profiles that the app does not have.
        """
        missing: list[SourceExtension] = sorted(self.mover.missing_extensions)
        self.extensions_box.clear()
        with self.extensions_box:
            if len(self.added_extensions) < len(missing):
                ui.label(say(MISSING_EXTENSIONS_TEXT)).classes('hint')
            for wanted in missing:
                self._add_extension(wanted)

    def _take_files(self):
        """
        Go to the files in place of this browser.
        """
        self.close()
        self.on_files()

    def _show_help(self):
        """
        Show the way with files, and a link for a report when an answer has an unknown form.
        """
        self.help_line.clear()
        with self.help_line:
            ui.label(say('Does not work?')).classes('hint')
            Buttons.link(say('Take a file instead'), on_click=self._take_files)
            if self.mover and self.mover.report_url:
                ui.link(
                    say('Tell us on GitHub'),
                    self.mover.report_url,
                    new_tab=True,
                )

    def _add_help(self):
        """
        Add the line with the way out of an import that does not work.
        """
        self.help_line = ui.element('div').classes('sheet-line long')
        self._show_help()

    def _show_end(self):
        """
        Show how many profiles are here now, what some of them lost and which ones stay there.
        """
        run: ProfileImportRun = self.run
        self.dialog.props(remove='persistent')
        rows: list[dict[str, object]] = [
            {
                'line': left_out.line,
                'name': left_out.name,
                'note': say_finished(left_out.reason),
                'is_bad': True,
            }
            for left_out in self.mover.left_out
        ]
        rows += [
            {
                'line': added.line,
                'name': added.name,
                'note': '\n'.join(map(say_finished, added.warnings)),
                'is_bad': False,
            }
            for added in run.added
            if added.warnings
        ]
        self.card.clear()
        with self.card:
            title: str = say('{count} profiles are added.', count=len(run.added))
            self._add_title(title).props('role=status')
            if run.problem:
                ui.label(say_finished(run.problem)).classes('bad')
            if run.problem or self.mover.report_url:
                self._add_help()
            if self.mover.left_out:
                stay_text: str = say(
                    '{count} profiles stay in {title}',
                    count=len(self.mover.left_out),
                    title=self.title,
                )
                ui.label(stay_text)
            if rows:
                self._add_line_table(
                    rows=rows,
                    columns=say_columns(MOVE_NOTE_COLUMNS),
                    is_selectable=False,
                )
            if self.mover.missing_extensions:
                self.extensions_box = ui.element('div').classes('source-extensions')
                self._show_extensions()
            if run.added:
                ui.label(say(MOVE_CHECK_TEXT, title=self.title))
            with ui.element('div').classes('dialog-buttons'):
                if len(run.added) < run.total:
                    Buttons.default(
                        say('Import the rest…'),
                        on_click=self.show_access,
                    )
                Buttons.primary(say('Close'), on_click=self.dialog.close)

    def _show_progress(self):
        """
        Show how many profiles are added now.
        """
        run: ProfileImportRun = self.run
        if run.is_done:
            self._show_end()
            return

        done_count: int = len(run.added) + len(self.mover.left_out)
        progress_text: str = say(
            'Added {number} of {total}…',
            number=len(run.added),
            total=run.total,
        )
        self.status_label.set_text(progress_text)
        self.progress_bar.set_value(done_count / run.total)
        self.problem_label.set_text(self._describe_wait())

    def _stop(self):
        """
        Stop the import after the profiles that are added now.
        """
        self.run.is_stopped = True
        self.mover.source.stop()

    def _start(self, plan: ProfileList):
        """
        Start the import of the ticked profiles and show its progress.
        """
        lines: set[int] = {row['line'] for row in self.table.selected}
        chosen: ProfileList = plan._replace(
            profiles=[
                listed
                for listed in plan.profiles
                if listed.line in lines
            ],
        )
        self.run = ProfileImportRun(
            state=self.state,
            groups=self.mover.move(chosen.profiles),
            total=len(chosen.profiles),
        )
        self.dialog.props('persistent')
        self.card.clear()
        with self.card:
            self.status_label = self._add_title('')
            self.progress_bar = ui.linear_progress(show_value=False, size='4px')
            self.problem_label = ui.label().classes('hint')
            if self.takes_cookies:
                ui.label(
                    say('Cookies take a few seconds for each profile.'),
                ).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.default(say('Stop'), on_click=self._stop)
            ui.timer(REFRESH_INTERVAL_S, self._show_progress)
        self._show_progress()
        background_tasks.create(self.run.run())

    def _show_count(self):
        """
        Show the number of ticked profiles on the button.
        """
        count: int = len(self.table.selected)
        title: str = say('Import {count} profiles', count=count)
        if not count:
            has_good: bool = not all(row['is_bad'] for row in self.table.rows)
            is_done: bool = self.known_count > 0 and not has_good
            title = say('Nothing new to import') if is_done else say('Import')
        self.move_button.set_text(title)
        self.move_button.set_enabled(count > 0)

    def _show_nothing(self, plan: ProfileList):
        """
        Show that the browser has no profiles for the app.
        """
        text: str = say(MOVE_NOTHING_TEXT, title=self.title)
        if plan.left_out:
            text = say(
                'All {count} profiles are here already.',
                count=len(plan.left_out),
            )
        self.card.clear()
        with self.card:
            self._add_title(say('Nothing to import'))
            ui.label(text)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self.show_access)
                Buttons.primary(say('Close'), on_click=self.dialog.close)

    @staticmethod
    def _describe_proxy(listed: ListedProfile) -> str:
        """
        Return the proxy of a found profile, one that cannot come is not the same as none.
        """
        if listed.needs_proxy:
            return say('Its proxy does not come')

        return say_finished(listed.proxy) or say('No proxy')

    def _show_found(self, plan: ProfileList):
        """
        Show the profiles of the browser, a person ticks those that come.
        """
        if not plan.profiles:
            self._show_nothing(plan)
            return

        lost_count: int = sum(listed.needs_proxy for listed in plan.profiles)
        self.known_count = len(plan.left_out)
        self.card.clear()
        with self.card:
            self._add_title(say('{count} profiles found', count=len(plan.profiles)))
            if plan.left_out:
                known_text: str = say(
                    '{count} more are here already and stay as they are.',
                    count=len(plan.left_out),
                )
                ui.label(known_text).classes('hint')
            if lost_count:
                ui.label(say(LOST_PROXIES_TEXT, count=lost_count)).classes('warn')
            if self.mover.report_url:
                self._add_help()
            search_input: ui.input = ui.input(placeholder=say('Search'))
            search_input.props('outlined dense clearable debounce=200')
            search_input.props['aria-label'] = say('Search')
            self.table = self._add_line_table(
                rows=[
                    {
                        'line': listed.line,
                        'name': listed.name,
                        'tags': ', '.join(filter(None, listed.fields.tags)),
                        'proxy': self._describe_proxy(listed),
                        'note': '\n'.join(
                            say_finished(warning)
                            for warning in listed.warnings
                            if warning != OWN_IP_TEXT
                        ),
                        'is_bad': listed.needs_proxy,
                    }
                    for listed in plan.profiles
                ],
                columns=say_columns(MOVE_COLUMNS),
                is_selectable=True,
            )
            self.table.bind_filter_from(
                search_input,
                'value',
                backward=lambda text: text or '',
            )
            self.table.selected = [
                row
                for row in self.table.rows
                if not row['is_bad']
            ]
            self.table.on_select(self._show_count)
            ui.label(say(MOVE_FINGERPRINT_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self.show_access)
                self.move_button = Buttons.primary(
                    '',
                    on_click=partial(self._start, plan),
                )
        self._show_count()

    def _show_search(self):
        """
        Show that the browser is being read, or that it asks to wait.
        """
        if not self.find_button.enabled:
            self.status_label.set_text(
                self._describe_wait() or say('Reading the list of profiles…'),
            )

    async def _find(self):
        """
        Fetch the list of profiles with the token of a person.
        """
        if not self.find_button.enabled:
            return

        access: SourceAccess = SourceAccess(
            token=SecretStr(self.token),
            port=int(self.port) if self.port else None,
        )
        self.mover = ProfileMover(
            manager=self.state.manager,
            source=SOURCE_BY_KIND[self.kind](access),
        )
        self.mover.takes_cookies = self.takes_cookies
        self.problem_label.set_text('')
        self.cookies_button.set_visibility(False)
        self.find_button.disable()
        self._show_search()
        problem: str = ''
        plan: ProfileList | None = None
        try:
            plan = await self.mover.find_profiles()

        except SourceStoppedError:
            return

        except SourceError as error:
            problem = str(error)

        if self.dialog.is_deleted:
            return

        if plan:
            self._show_found(plan)
            return

        self.status_label.set_text('')
        self.problem_label.set_text(say_finished(problem))
        self.cookies_button.set_visibility(self.mover.has_cookie_problem)
        self._show_help()
        self.find_button.enable()
        if self.info.port:
            PropertySheet.open_sheet(
                button=self.port_toggle,
                sheet=self.port_sheet,
            )

    def close(self):
        """
        End the reading of the list, an import that has started goes on.
        """
        self.token = ''
        if self.mover and not self.run:
            self.mover.source.stop()

    async def _find_without_cookies(self):
        """
        Fetch the list of profiles again, they come without their cookies.
        """
        self.takes_cookies = False
        await self._find()

    def _go_back(self):
        """
        Return to the choice of the browser.
        """
        self.close()
        self.on_back()

    def _add_access_fields(self):
        """
        Add the fields for the token and for the port of the app.
        """
        if self.info.takes_token:
            title: str = say('Token') if self.info.needs_token else say('API key')
            with PropertySheet.add_row(title):
                token_input: ui.input = ui.input()
                token_input.props('type=password autocomplete=off')
                if self.info.needs_token:
                    token_input.props('autofocus')
                else:
                    token_input.props['placeholder'] = say('Only if it asks for one')
                token_input.bind_value(self, 'token')
                token_input.on('keydown.enter', self._find)
                PropertySheet.name_control(control=token_input, title=title)
        with PropertySheet.add_row(say('Cookies')):
            cookies_switch: ui.switch = ui.switch(
                say('Take them too: you stay signed in on sites'),
            )
            cookies_switch.bind_value(self, 'takes_cookies').props('dense')
            if self.info.note:
                ui.label(say(self.info.note)).classes('hint')
        if self.info.port:
            toggle_box: ui.element = ui.element('div')
            self.port_sheet = ui.element('div').classes('source-port')
            with toggle_box:
                self.port_toggle = PropertySheet.add_toggle(
                    title=say('Another port'),
                    sheet=self.port_sheet,
                )
            with self.port_sheet, PropertySheet.add_row(say('Port')):
                port_input: ui.number = ui.number(min=1, max=65535, format='%d')
                port_input.bind_value(self, 'port')
                PropertySheet.name_control(control=port_input, title=say('Port'))

    def show_access(self):
        """
        Show how to get the token and ask for it.
        """
        self.run = None
        self.card.clear()
        with self.card:
            self._add_title(say('Import from {title}', title=self.title))
            if self.info.is_beta:
                ui.label(say(BETA_TEXT, title=self.title)).classes('hint')
            with ui.element('ol').classes('source-steps'):
                for step in self.info.steps:
                    with ui.element('li'):
                        ui.label(say(step))
            with ui.element('div').classes('sheet'):
                self._add_access_fields()
            self.problem_label = ui.label().classes('bad').props('role=alert')
            self.cookies_button = Buttons.default(
                say('Continue without cookies'),
                on_click=self._find_without_cookies,
            )
            self.cookies_button.classes('self-start').set_visibility(False)
            self._add_help()
            with ui.element('div').classes('dialog-buttons'):
                self.status_label = ui.label().classes('hint')
                ui.element('div').classes('space')
                Buttons.quiet(say('Back'), on_click=self._go_back)
                self.find_button = Buttons.primary(
                    say('Find profiles'),
                    on_click=self._find,
                )
            ui.timer(REFRESH_INTERVAL_S, self._show_search)
