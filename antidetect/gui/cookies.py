import asyncio
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from functools import partial

from loguru import logger
from nicegui import Client, background_tasks, ui
from nicegui.events import UploadEventArguments, ValueChangeEventArguments

from antidetect.constants import (
    BOUND_LOGINS_TEXT,
    LEFT_OUT_COOKIES_TEXT,
    STORAGE_LEFT_OUT_TEXT,
    UNREADABLE_IMPORT_TEXT,
)
from antidetect.cookie_files import (
    CookieFileParser,
    CookieFileWriter,
    CookieFormatError,
)
from antidetect.cookie_jar import (
    CookieJar,
    SiteFilter,
    UnreadableCookiesError,
)
from antidetect.gui.api_constants import MEDIA_TYPE_BY_COOKIE_FORMAT
from antidetect.gui.constants import (
    COOKIE_FILE_SIZE_ERROR,
    COOKIE_FILE_SIZE_LIMIT,
    COOKIE_FOLDER_ERROR,
    COOKIE_FORMAT_HINT_BY_NAME,
    COOKIE_FORMAT_TITLE_BY_NAME,
    COOKIE_PASTE_HANDLER,
    COOKIE_SITE_ERROR,
    COOKIES_HINT,
    COOKIES_PLACEHOLDER,
    COOKIES_READ_TEXT,
    COOKIES_SECRET_TEXT,
    DELETE_OLD_COOKIES_HINT,
    FILE_PICK_HANDLER,
    MOVED_LOGIN_TEXT,
    OLD_COOKIES_KEPT_TEXT,
    OLD_COOKIES_TEXT,
    OWN_IP_LOGIN_TEXT,
    RELOAD_TABS_TEXT,
    UNKNOWN_ERROR_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_titles
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import (
    Buttons,
    FileDrop,
    PropertySheet,
    Segments,
    Toast,
    TypedPicker,
)
from antidetect.launcher import LAUNCH_ERRORS
from antidetect.manager import ProfileAlreadyRunningError
from antidetect.store import ProfileNotFoundError
from antidetect.structures import (
    CookieFormat,
    ParsedCookies,
    Profile,
    ProfileCookies,
    SavedCookies,
    SiteCookie,
    SkippedCookie,
)

COOKIE_ERRORS: tuple[type[Exception], ...] = (
    *LAUNCH_ERRORS,
    ProfileAlreadyRunningError,
    UnreadableCookiesError,
)


class CookieTexts:
    """
    Words about the sites of cookies and about the cookies that a browser does not take.
    """

    def describe(self, cookies: list[SiteCookie]) -> str:
        """
        Return how many cookies of which sites there are: '211 cookies of 12 sites'.
        """
        sites: list[str] = list(SiteFilter.count_by_site(cookies))
        place: str = sites[0]
        if len(sites) > 1:
            place = say('{count} sites', count=len(sites))

        return say(
            '{cookies} of {place}',
            cookies=say('{count} cookies', count=len(cookies)),
            place=place,
        )

    @staticmethod
    def add_warning(text: str):
        """
        Add a sentence with the sign of a warning.
        """
        with ui.element('div').classes('dialog-warning'):
            ui.icon('sym_o_warning', size='18px').classes('warn')
            ui.label(text)

    @staticmethod
    def add_skipped(
        title: str,
        skipped: list[SkippedCookie],
        is_open: bool = False,
    ):
        """
        Add a list of cookies that opens by its title, one line for each reason.
        """
        names_by_reason: dict[str, list[str]] = {}
        for cookie in skipped:
            names_by_reason.setdefault(cookie.reason, []).append(
                say(
                    '{name} of {site}',
                    name=cookie.name,
                    site=cookie.domain.removeprefix('.'),
                ),
            )
        toggle_line: ui.element = ui.element('div').classes('sheet-line')
        with ui.element('div').classes('sheet') as lines:
            for reason, names in names_by_reason.items():
                text: str = say_finished(reason)
                ui.label(
                    say(
                        '{title}: {details}',
                        title=Formatter.upper_start(text),
                        details=Formatter.names(names),
                    ),
                ).classes('hint path')
        with toggle_line:
            PropertySheet.add_toggle(title=title, sheet=lines, is_open=is_open)


class CookieExport:
    """
    Cookies of a profile or of one site to copy or to save as a file.
    """

    def __init__(
        self,
        profile: Profile,
        read_cookies: ProfileCookies,
        dialog: ui.dialog,
    ):
        self.profile: Profile = profile
        self.read_cookies: ProfileCookies = read_cookies
        self.dialog: ui.dialog = dialog
        self.writer: CookieFileWriter = CookieFileWriter()
        self.texts: CookieTexts = CookieTexts()
        self.site: str = ''
        self.cookie_format: CookieFormat = CookieFormat.JSON
        self.problem_by_field: dict[str, str] = {}
        self.text: str = ''
        self.count_label: ui.label | None = None
        self.format_hint: ui.label | None = None
        self.notes: ui.element | None = None
        self.copy_button: ui.button | None = None
        self.download_button: ui.button | None = None

    def _generate_file_name(self) -> str:
        """
        Generate the name of the file: 'Shop DE' -> 'shop-de-cookies.json'.
        """
        profile_name: str = re.sub(
            r'[^\w.-]+',
            '-',
            self.profile.name.lower(),
        ).strip('-.')
        suffix: str = 'txt' if self.cookie_format is CookieFormat.NETSCAPE else 'json'

        return f'{profile_name or "profile"}-{self.site or "cookies"}.{suffix}'

    def _show_notes(self, chosen: ProfileCookies, left_out_count: int):
        """
        Show which cookies the file does not have and which logins do not move.
        """
        self.notes.clear()
        self.notes.set_visibility(bool(
            left_out_count
            or chosen.bound_sites
            or chosen.unreadable_count,
        ))
        with self.notes:
            if left_out_count:
                ui.label(say(LEFT_OUT_COOKIES_TEXT, count=left_out_count))
            if chosen.bound_sites:
                ui.label(
                    say(BOUND_LOGINS_TEXT, sites=', '.join(chosen.bound_sites)),
                )
            if chosen.unreadable_count:
                problem: str = CookieJar.describe_unreadable(
                    profile=self.profile,
                    count=chosen.unreadable_count,
                )
                ui.label(say_finished(problem))

    def _show(self):
        """
        Show the cookies of the picked site in the picked format.
        """
        chosen: ProfileCookies = self.read_cookies
        text: str = self.texts.describe(chosen.cookies)
        if self.site:
            chosen = SiteFilter({self.site}).narrow(chosen)
            text = say(
                '{cookies} of {place}',
                cookies=say('{count} cookies', count=len(chosen.cookies)),
                place=self.site,
            )
        left_out_count: int = self.writer.count_left_out(
            cookies=chosen.cookies,
            cookie_format=self.cookie_format,
        )
        self.count_label.set_text(text)
        self.format_hint.set_text(
            say(COOKIE_FORMAT_HINT_BY_NAME[self.cookie_format]),
        )
        self._show_notes(chosen=chosen, left_out_count=left_out_count)
        self.text = self.writer.write(
            cookies=chosen.cookies,
            cookie_format=self.cookie_format,
        )
        taken_count: int = len(chosen.cookies) - left_out_count
        self.copy_button.props['data-copy'] = self.text
        self.copy_button.props['data-copy-note'] = say(
            'Copied {cookies}',
            cookies=say('{count} cookies', count=taken_count),
        )
        is_ready: bool = bool(taken_count) and not self.problem_by_field
        for button in (self.copy_button, self.download_button):
            button.set_enabled(is_ready)
            button.update()

    def _pick_site(self, event: ValueChangeEventArguments):
        """
        Show the cookies of a site, or of all of them.
        """
        self.site = event.value or ''
        self._show()

    def _forget_text(self):
        """
        Keep the cookies of the last site from 'Copy' while another one is typed.
        """
        self.copy_button.props.pop('data-copy', None)
        self.copy_button.update()

    def _pick_format(self, cookie_format: str):
        """
        Show the cookies in another format.
        """
        self.cookie_format = CookieFormat(cookie_format)
        self._show()

    def _download(self):
        """
        Give the file to the browser of the user.
        """
        ui.download.content(
            self.text,
            filename=self._generate_file_name(),
            media_type=MEDIA_TYPE_BY_COOKIE_FORMAT.get(
                self.cookie_format,
                'application/json',
            ),
        )

    def _add_site_picker(self):
        """
        Add the picker of a site.
        """
        sites: list[str] = sorted(
            SiteFilter.count_by_site(self.read_cookies.cookies),
        )
        site_select: ui.select = ui.select(
            {'': say('All sites')} | {site: site for site in sites},
            value='',
            with_input=True,
            on_change=self._pick_site,
        )
        PropertySheet.name_control(control=site_select, title=say('Site'))
        TypedPicker(
            select=site_select,
            form=self,
            field_name='site',
            wrong_text=say(COOKIE_SITE_ERROR),
        )
        site_select.on('input', self._forget_text)
        site_select.on('focusout', self._show)

    def _add_empty(self):
        """
        Say that there is nothing to take out.
        """
        text: str = say('No cookies yet.')
        if self.read_cookies.unreadable_count:
            problem: str = CookieJar.describe_unreadable(
                profile=self.profile,
                count=self.read_cookies.unreadable_count,
            )
            text = say_finished(problem)
        ui.label(text)
        with ui.element('div').classes('dialog-buttons'):
            Buttons.primary(say('Close'), on_click=self.dialog.close)

    def render(self):
        """
        Add the choice, the notes and the buttons to the current container.
        """
        if not self.read_cookies.cookies:
            self._add_empty()
            return

        self.count_label = ui.label().props('role=status')
        with ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Site')):
                self._add_site_picker()
            with PropertySheet.add_row(say('Format')):
                Segments(
                    titles=say_titles(COOKIE_FORMAT_TITLE_BY_NAME),
                    on_pick=self._pick_format,
                    label=say('Format'),
                ).render(self.cookie_format)
                self.format_hint = ui.label().classes('hint')
        self.notes = ui.element('div').classes('sheet hint path')
        self.texts.add_warning(say(COOKIES_SECRET_TEXT))
        with ui.element('div').classes('dialog-buttons'):
            Buttons.quiet(say('Close'), on_click=self.dialog.close)
            self.copy_button = Buttons.default(say('Copy'))
            self.download_button = Buttons.primary(say('Download'), on_click=self._download)
        self._show()


class CookieImport:
    """
    Field for the cookies of another browser, then what they change in the profile.
    """

    def __init__(
        self,
        profile: Profile,
        read_cookies: ProfileCookies,
        dialog: ui.dialog,
        upload: ui.upload,
        on_save: Callable[[ParsedCookies, bool], Awaitable[None]],
        on_reset: Callable[[], None],
    ):
        self.profile: Profile = profile
        self.read_cookies: ProfileCookies = read_cookies
        self.dialog: ui.dialog = dialog
        self.upload: ui.upload = upload
        self.on_save: Callable[[ParsedCookies, bool], Awaitable[None]] = on_save
        self.on_reset: Callable[[], None] = on_reset
        self.texts: CookieTexts = CookieTexts()
        self.replace: bool = False
        self.box: ui.element | None = None
        self.area: ui.textarea | None = None

    def _add_old_cookies(self, parsed: ParsedCookies):
        """
        Say which sites the profile has cookies of already, with the switch that deletes them.
        """
        site_filter: SiteFilter = SiteFilter(
            {cookie.host for cookie in parsed.cookies},
        )
        old_cookies: list[SiteCookie] = [
            cookie
            for cookie in site_filter.list_cookies(self.read_cookies.cookies)
            if not cookie.partition_site
        ]
        if not old_cookies:
            return

        sites: list[str] = sorted(SiteFilter.count_by_site(old_cookies))
        ui.label(
            say(
                OLD_COOKIES_TEXT,
                profile=self.profile.name,
                sites=Formatter.names(sites),
            ),
        ).classes('path')
        with ui.element('div').classes('sheet'):
            replace_switch: ui.switch = ui.switch(
                say('Delete the old cookies of these sites first'),
            )
            replace_switch.bind_value(self, 'replace').props('dense')
            ui.label(say(DELETE_OLD_COOKIES_HINT)).classes('hint')

    def _add_place(self):
        """
        Say that sites see the login from another place, or from this computer.
        """
        if self.profile.proxy_id:
            ui.label(say(MOVED_LOGIN_TEXT)).classes('hint')
        else:
            self.texts.add_warning(
                say(OWN_IP_LOGIN_TEXT, profile=self.profile.name),
            )

    def _add_sites(self, parsed: ParsedCookies):
        """
        Add how many cookies of which sites the text has and which ones no browser takes.
        """
        title: str = say('None of these cookies can be saved.')
        if parsed.cookies:
            format_title: str = COOKIE_FORMAT_TITLE_BY_NAME[
                parsed.cookie_format
            ]
            title = f'{format_title}: {self.texts.describe(parsed.cookies)}'
        with ui.element('div').classes('sheet-line'):
            ui.label(title).classes('path').props('role=status')
            Buttons.link(say('Change'), on_click=self.on_reset)
        count_by_site: Counter[str] = SiteFilter.count_by_site(parsed.cookies)
        if len(count_by_site) > 1:
            parts: list[str] = [
                f'{site} {count}'
                for site, count in count_by_site.most_common(3)
            ]
            if len(count_by_site) > 3:
                parts.append(say('{count} more', count=len(count_by_site) - 3))
            ui.label(' · '.join(parts)).classes('hint path')
        if parsed.skipped:
            self.texts.add_skipped(
                title=say('Left out: {count}', count=len(parsed.skipped)),
                skipped=parsed.skipped,
                is_open=not parsed.cookies,
            )

    def _show_summary(self, parsed: ParsedCookies):
        """
        Show what an import changes in the profile.
        """
        self.replace = False
        self.box.clear()
        with self.box:
            self._add_sites(parsed)
            if parsed.cookies:
                self._add_old_cookies(parsed)
                if parsed.storage_count:
                    ui.label(say(STORAGE_LEFT_OUT_TEXT)).classes('hint')
                self._add_place()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                if parsed.cookies:
                    count: int = len(parsed.cookies)
                    Buttons.primary(
                        say(
                            'Import {cookies}',
                            cookies=say('{count} cookies', count=count),
                        ),
                        on_click=lambda: self.on_save(parsed, self.replace),
                    )

    def _take_text(self, event: ValueChangeEventArguments):
        """
        Show the cookies of a pasted text, or what is wrong with it.
        """
        text: str = event.value or ''
        self.area.error = None
        if not text.strip():
            return

        try:
            parsed: ParsedCookies = CookieFileParser().parse_text(text)

        except CookieFormatError as error:
            self.area.error = say_finished(str(error))
            return

        self._show_summary(parsed)

    def _show_field(self):
        """
        Show the empty field.
        """
        upload_id: str = str(self.upload.id)
        self.box.clear()
        with self.box:
            self.area = ui.textarea(placeholder=say(COOKIES_PLACEHOLDER))
            # Workaround: NiceGUI validates a field after each change and clears its error.
            self.area.without_auto_validation()
            self.area.props('rows=6 autofocus debounce=200').classes('mono w-full')
            PropertySheet.name_control(control=self.area, title=say('Cookies'))
            self.area.on_value_change(self._take_text)
            self.area.on(
                'paste',
                js_handler=COOKIE_PASTE_HANDLER.replace('UPLOAD_ID', upload_id),
            )
            ui.label(say(COOKIES_HINT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.default(say('Choose a file…')).on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', upload_id),
                )
                ui.element('div').classes('space')
                Buttons.quiet(say('Close'), on_click=self.dialog.close)

    def show_problem(self, problem: str):
        """
        Show the empty field with what is wrong with a file.
        """
        if self.area:
            self._show_field()
            self.area.error = say_finished(problem)

    async def take_file(self, content: bytes):
        """
        Show the cookies of a file, or what is wrong with it.
        """
        if not self.area:
            return

        try:
            parsed: ParsedCookies = await asyncio.to_thread(
                CookieFileParser().parse_file,
                content,
            )

        except CookieFormatError as error:
            self.show_problem(str(error))
            return

        self._show_summary(parsed)

    def render(self):
        """
        Add the field to the current container, or why the profile takes no cookies.
        """
        self.box = ui.element('div').classes('contents')
        if not self.read_cookies.unreadable_count:
            self._show_field()
            return

        problem: str = CookieJar.describe_unreadable(
            profile=self.profile,
            count=self.read_cookies.unreadable_count,
        )
        with self.box:
            ui.label(
                Formatter.sentences([say_finished(problem), say(UNREADABLE_IMPORT_TEXT)]),
            )
            with ui.element('div').classes('dialog-buttons'):
                Buttons.primary(say('Close'), on_click=self.dialog.close)


class CookiesDialog:
    """
    Export of the cookies of a profile and import of those of another browser.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        profile: Profile,
        opens_import: bool = False,
    ):
        self.state: GuiState = state
        self.starter: ProfileStarter = starter
        self.profile: Profile = profile
        self.opens_import: bool = opens_import
        self.client: Client = ui.context.client
        self.formatter: Formatter = Formatter()
        self.read_cookies: ProfileCookies | None = None
        self.task: asyncio.Task[ProfileCookies] | None = None
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.upload: ui.upload | None = None
        self.segments: Segments | None = None
        self.body: ui.element | None = None
        self.import_view: CookieImport | None = None

    def _finish(self):
        """
        Stop a reading that nobody waits for and forget the cookies.
        """
        self.task.cancel()
        self.dialog.delete()

    def _is_open(self) -> bool:
        """
        Check if the window is still there, a closed page deletes it.
        """
        return self.dialog.value and not self.dialog.is_deleted

    def _show_progress(self, title: str, can_cancel: bool):
        """
        Show that the browser of the profile works, that of a closed one in a copy.
        """
        self.body = None
        self.import_view = None
        self.card.clear()
        with self.card:
            with ui.element('div').classes('dialog-line'):
                ui.spinner(size='18px')
                ui.label(title).classes('dialog-title').props('role=status')
            if not self.state.manager.is_open(self.profile.profile_id):
                ui.label(say(COOKIES_READ_TEXT))
            if can_cancel:
                with ui.element('div').classes('dialog-buttons'):
                    Buttons.quiet(say('Cancel'), on_click=self.dialog.close)

    def _generate_reason(self, error: BaseException) -> str:
        """
        Generate the sentence of an error: 'Shop runs in another program: close it there first.'.
        """
        reason: str = (
            self.formatter.start_error(Formatter.error_text(error)).rstrip('.。')
            or type(error).__name__
        )
        if not isinstance(error, COOKIE_ERRORS):
            return say(UNKNOWN_ERROR_TEXT, reason=reason)

        return Formatter.sentence(reason)

    def _show_error(
        self,
        title: str,
        reason: str,
        on_retry: Callable[[], Awaitable[None]],
    ):
        """
        Show why the cookies were not read or saved.
        """
        self.card.clear()
        with self.card:
            ui.label(title).classes('dialog-title')
            ui.label(reason).classes('path')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Try again'), on_click=on_retry)
                Buttons.primary(say('Close'), on_click=self.dialog.close)

    def _report(self, text: str, is_error: bool = False):
        """
        Show a result outside of the window, a closed page shows none.
        """
        if self.client.is_deleted:
            return

        with self.client:
            if is_error:
                Toast.error(text)
            else:
                Toast.show(text)

    def _show_deleted(self):
        """
        Close the window of a profile that was deleted meanwhile.
        """
        if self._is_open():
            self.dialog.close()
        self._report(say('{name} was deleted.', name=self.profile.name))

    def _start(self):
        """
        Start the profile with its new cookies.
        """
        self.dialog.close()
        background_tasks.create(
            self.starter.start(self.profile.profile_id),
            context=self.client,
        )

    def _show_saved(self, parsed: ParsedCookies, saved: SavedCookies):
        """
        Show how many cookies the profile got and which ones its browser did not keep.
        """
        lost: list[SkippedCookie] = [
            skipped
            for skipped in saved.skipped
            if skipped not in parsed.skipped
        ]
        cookies: str = say('{count} cookies', count=saved.saved)
        is_running: bool = self.state.manager.is_running(
            self.profile.profile_id,
        )
        self.card.clear()
        with self.card:
            ui.label(
                say(
                    '{cookies} saved in {name}',
                    cookies=cookies,
                    name=self.profile.name,
                ),
            ).classes('dialog-title')
            if saved.saved and is_running:
                ui.label(say(RELOAD_TABS_TEXT))
            if lost:
                CookieTexts.add_skipped(
                    title=say('Not kept: {count}', count=len(lost)),
                    skipped=lost,
                    is_open=not saved.saved,
                )
            with ui.element('div').classes('dialog-buttons'):
                if is_running:
                    Buttons.primary(say('Close'), on_click=self.dialog.close)
                else:
                    Buttons.quiet(say('Close'), on_click=self.dialog.close)
                    Buttons.primary(say('Start'), on_click=self._start)

    async def _save(self, parsed: ParsedCookies, replace: bool):
        """
        Save the cookies of another browser in the profile, a closed window does not stop it.
        """
        name: str = self.profile.name
        was_open: bool = self.state.manager.is_open(self.profile.profile_id)
        self._show_progress(
            title=say('Importing into {name}…', name=name),
            can_cancel=False,
        )
        try:
            saved: SavedCookies = await self.state.manager.save_cookies(
                profile_id=self.profile.profile_id,
                parsed=parsed,
                replace=replace,
            )

        except ProfileNotFoundError:
            self._show_deleted()
            return

        except Exception as error:
            if not isinstance(error, COOKIE_ERRORS):
                logger.exception('Cookies not saved', profile=name)
            title: str = say('The cookies were not saved in {name}', name=name)
            reason: str = self._generate_reason(error)
            if self.read_cookies.cookies and not was_open:
                reason += f' {say(OLD_COOKIES_KEPT_TEXT, profile=name)}'
            if self._is_open():
                self._show_error(
                    title=title,
                    reason=reason,
                    on_retry=partial(self._save, parsed, replace),
                )
            else:
                self._report(f'{title}. {reason}', is_error=True)
            return

        self.state.mark_changed()
        if self._is_open():
            self._show_saved(parsed=parsed, saved=saved)
        else:
            cookies: str = say('{count} cookies', count=saved.saved)
            self._report(
                say('{cookies} saved in {name}.', cookies=cookies, name=name),
            )

    def _show_tab(self, tab: str):
        """
        Show the cookies of the profile, or the field for those of another browser.
        """
        self.import_view = None
        self.body.clear()
        with self.body:
            if tab == 'export':
                CookieExport(
                    profile=self.profile,
                    read_cookies=self.read_cookies,
                    dialog=self.dialog,
                ).render()
                return

            self.import_view = CookieImport(
                profile=self.profile,
                read_cookies=self.read_cookies,
                dialog=self.dialog,
                upload=self.upload,
                on_save=self._save,
                on_reset=partial(self._show_tab, 'import'),
            )
            self.import_view.render()

    def _show_cookies(self):
        """
        Show both ways to move cookies, a profile without any begins with the import.
        """
        tab: str = 'export'
        if self.opens_import or not self.read_cookies.cookies:
            tab = 'import'
        self.card.clear()
        with self.card:
            ui.label(say('Cookies of {name}', name=self.profile.name)).classes(
                'dialog-title',
            )
            self.segments = Segments(
                titles={'export': say('Export'), 'import': say('Import')},
                on_pick=self._show_tab,
                label=say('Export or import'),
            )
            self.segments.render(tab)
            self.body = ui.element('div').classes('contents')
            self._show_tab(tab)

    async def _read(self):
        """
        Read the cookies of the profile and show them.
        """
        self._show_progress(
            title=say('Reading the cookies of {name}…', name=self.profile.name),
            can_cancel=True,
        )
        self.task = asyncio.create_task(
            self.state.manager.read_cookies(self.profile.profile_id),
        )
        await asyncio.wait([self.task])
        if self.task.cancelled() or not self._is_open():
            return

        error: BaseException | None = self.task.exception()
        if isinstance(error, ProfileNotFoundError):
            self._show_deleted()
        elif error:
            if not isinstance(error, COOKIE_ERRORS):
                logger.opt(exception=error).error(
                    'Cookies not read',
                    profile=self.profile.name,
                )
            self._show_error(
                title=say('The cookies were not read'),
                reason=self._generate_reason(error),
                on_retry=self._read,
            )
        else:
            self.read_cookies = self.task.result()
            self._show_cookies()

    def _find_import(self) -> CookieImport | None:
        """
        Return the import and show it in place of the export, None while the browser works.
        """
        if not self.body:
            return None

        if not self.import_view:
            self.segments.press('import')
            self._show_tab('import')

        return self.import_view

    async def _take_file(self, event: UploadEventArguments):
        """
        Show the cookies of a dropped or chosen file.
        """
        content: bytes = await event.file.read()
        self.upload.reset()
        import_view: CookieImport | None = self._find_import()
        if import_view:
            await import_view.take_file(content)

    def _refuse_file(self, problem: str):
        """
        Show the import with what is wrong with a file.
        """
        import_view: CookieImport | None = self._find_import()
        if import_view:
            import_view.show_problem(problem)

    async def show(self):
        """
        Read the cookies of the profile in a new dialog.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog wide')
            self.upload = ui.upload(
                max_file_size=COOKIE_FILE_SIZE_LIMIT,
                on_upload=self._take_file,
                on_rejected=partial(
                    self._refuse_file,
                    COOKIE_FILE_SIZE_ERROR,
                ),
                auto_upload=True,
            )
        self.upload.classes('hidden')
        FileDrop.attach(
            dialog=self.dialog,
            upload=self.upload,
            on_folder=partial(self._refuse_file, COOKIE_FOLDER_ERROR),
        )
        self.dialog.on('hide', self._finish)
        self.dialog.open()
        await self._read()
