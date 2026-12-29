import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine
from functools import partial
from typing import TypeVar
from urllib.parse import urlsplit

from loguru import logger
from nicegui import Client, background_tasks, ui
from nicegui.events import UploadEventArguments, ValueChangeEventArguments

from antidetect.constants import (
    VISIT_FILE_SIZE_LIMIT,
    VISIT_FILES_TEXT,
    VISIT_FOLDER_TEXT,
)
from antidetect.gui.constants import (
    FILE_PICK_HANDLER,
    KNOWN_VISITS_TEXT,
    OLD_VISITS_TEXT,
    UNKNOWN_ERROR_TEXT,
    UPLOAD_RESET_HANDLER,
    VISIT_FILE_LOST_ERROR,
    VISIT_FILE_SIZE_ERROR,
    VISITS_HINT,
    VISITS_OPEN_TEXT,
    WRONG_VISITS_TEXT,
)
from antidetect.gui.cookies import CookiesDialog
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, FileDrop, PropertySheet, Toast
from antidetect.history_finder import HistoryFinder
from antidetect.launcher import LAUNCH_ERRORS
from antidetect.manager import ProfileAlreadyRunningError
from antidetect.store import ProfileNotFoundError
from antidetect.structures import (
    FoundHistory,
    ParsedVisits,
    Profile,
    SavedVisits,
    SiteVisit,
)
from antidetect.visit_files import VisitFileParser, VisitFormatError

VISIT_ERRORS: tuple[type[Exception], ...] = (
    *LAUNCH_ERRORS,
    ProfileAlreadyRunningError,
    VisitFormatError,
)
Outcome = TypeVar('Outcome')


async def show_if_slow(
    work: Coroutine[None, None, Outcome],
    show_progress: Callable[[], None],
) -> Outcome:
    """
    Wait for work and show its progress once it takes longer than a blink.
    """
    task: asyncio.Task[Outcome] = asyncio.create_task(work)
    await asyncio.wait([task], timeout=0.3)
    if not task.done():
        show_progress()

    return await task


class VisitImport:
    """
    Choice of a browser or a file, then what its history adds to the profile.
    """

    def __init__(
        self,
        found: list[FoundHistory],
        dialog: ui.dialog,
        upload: ui.upload,
        on_save: Callable[[ParsedVisits], Awaitable[None]],
        on_reset: Callable[[str], None],
        on_cookies: Callable[[], Awaitable[None]],
        generate_reason: Callable[[Exception], str],
    ):
        self.found: list[FoundHistory] = found
        self.dialog: ui.dialog = dialog
        self.upload: ui.upload = upload
        self.on_save: Callable[[ParsedVisits], Awaitable[None]] = on_save
        self.on_reset: Callable[[str], None] = on_reset
        self.on_cookies: Callable[[], Awaitable[None]] = on_cookies
        self.generate_reason: Callable[[Exception], str] = generate_reason
        self.parser: VisitFileParser = VisitFileParser()
        self.is_reading: bool = False
        self.box: ui.element | None = None

    @staticmethod
    def _describe_sites(visits: list[SiteVisit]) -> str:
        """
        Describe the sites with the most visits: 'youtube.com 312 · shop.example 90 · 48 more'.
        """
        count_by_site: Counter[str] = Counter(
            urlsplit(visit.url).netloc.removeprefix('www.')
            for visit in visits
        )
        parts: list[str] = [
            f'{site} {Formatter.number(count)}'
            for site, count in count_by_site.most_common(3)
        ]
        if len(count_by_site) > 3:
            parts.append(say('{count} more', count=len(count_by_site) - 3))

        return ' · '.join(parts)

    def _describe(self, title: str, parsed: ParsedVisits) -> list[str]:
        """
        Describe what an import adds: ['History: 4,120 visits of 1,079 pages', 'youtube.com 312'].
        """
        lines: list[str] = [say('{title}: nothing to import.', title=title)]
        if parsed.visits:
            page_count: int = len({visit.url for visit in parsed.visits})
            lines = [
                say(
                    '{title}: {visits} of {pages}',
                    title=title,
                    visits=Formatter.visits(len(parsed.visits)),
                    pages=say(
                        '{number} pages',
                        number=Formatter.number(page_count),
                        count=page_count,
                    ),
                ),
                self._describe_sites(parsed.visits),
            ]
        if parsed.old_count:
            lines.append(
                say(
                    OLD_VISITS_TEXT,
                    number=Formatter.number(parsed.old_count),
                    count=parsed.old_count,
                ),
            )
        if parsed.wrong_count:
            lines.append(
                say(
                    WRONG_VISITS_TEXT,
                    number=Formatter.number(parsed.wrong_count),
                    count=parsed.wrong_count,
                ),
            )

        return lines

    def _show_summary(self, lines: list[str], parsed: ParsedVisits):
        """
        Show what an import adds to the profile.
        """
        self.box.clear()
        with self.box:
            with ui.element('div').classes('sheet-line'):
                ui.label(lines[0]).classes('path').props('role=status')
                Buttons.link(say('Change'), on_click=partial(self.on_reset, ''))
            for line in lines[1:]:
                ui.label(line).classes('hint path')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                if parsed.visits:
                    Buttons.primary(
                        say(
                            'Import {visits}',
                            visits=Formatter.visits(len(parsed.visits)),
                        ),
                        on_click=partial(self.on_save, parsed),
                    )

    def show_progress(self, text: str):
        """
        Show that a file is on its way or is being read.
        """
        if self.box.is_deleted:
            return

        self.box.clear()
        with self.box, ui.element('div').classes('dialog-line'):
            ui.spinner(size='18px')
            ui.label(text).props('role=status')

    async def read(
        self,
        title: str,
        parse: Callable[[], Coroutine[None, None, ParsedVisits]],
    ):
        """
        Read a history and show what it has, or the field again with what is wrong.
        """
        if self.is_reading:
            return

        self.is_reading = True
        try:
            parsed: ParsedVisits = await show_if_slow(
                work=parse(),
                show_progress=partial(
                    self.show_progress,
                    say('Reading {title}…', title=title),
                ),
            )
            lines: list[str] = await asyncio.to_thread(
                self._describe,
                title=title,
                parsed=parsed,
            )

        except Exception as error:
            reason: str = self.generate_reason(error)
            if not self.box.is_deleted:
                self.on_reset(f'{title}: {reason.removesuffix(say(VISIT_FILES_TEXT))}')
            return

        finally:
            self.is_reading = False
        if not self.box.is_deleted:
            self._show_summary(lines=lines, parsed=parsed)

    def _generate_title(self, found: FoundHistory) -> str:
        """
        Generate the name of a history: 'Firefox', with several people 'Google Chrome, Work'.
        """
        browsers: list[str] = [history.browser for history in self.found]
        if browsers.count(found.browser) == 1:
            return found.browser

        return f'{found.browser}, {found.person}'

    async def _pick_found(self, event: ValueChangeEventArguments):
        """
        Read the history of a browser of this computer.
        """
        found: FoundHistory = self.found[event.value]
        await self.read(
            title=self._generate_title(found),
            parse=partial(
                asyncio.to_thread,
                self.parser.parse_file,
                found.path,
            ),
        )

    def _add_browsers(self):
        """
        Add the browsers of this computer.
        """
        titles: list[str] = list(map(self._generate_title, self.found))
        with PropertySheet.add_row(say('This computer')):
            found_select: ui.select = ui.select(
                dict(enumerate(titles)),
                on_change=self._pick_found,
            )
            found_select.props['display-value'] = say('Choose a browser')
            PropertySheet.name_control(
                control=found_select,
                title=say('Browser of this computer'),
            )

    def render(self, problem: str):
        """
        Add the choice to the current container, with what was wrong with the last one.
        """
        upload_id: str = str(self.upload.id)
        self.box = ui.element('div').classes('contents')
        with self.box:
            with ui.element('div').classes('sheet'):
                if self.found:
                    self._add_browsers()
                with PropertySheet.add_row(say('A file')):
                    Buttons.default(say('Choose a file…')).classes('self-start').on(
                        'click',
                        js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', upload_id),
                    )
                    ui.label(say(VISIT_FILES_TEXT)).classes('hint')
                    ui.label(problem).classes('bad path').props('role=alert')
            with ui.element('div').classes('text-line hint'):
                ui.label(say(VISITS_HINT))
                Buttons.link(say('Import cookies…'), on_click=self.on_cookies)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Close'), on_click=self.dialog.close)


class VisitsDialog:
    """
    Import of the browsing history of another browser into a closed profile.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        profile: Profile,
    ):
        self.state: GuiState = state
        self.starter: ProfileStarter = starter
        self.profile: Profile = profile
        self.client: Client = ui.context.client
        self.formatter: Formatter = Formatter()
        self.found: list[FoundHistory] = []
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.upload: ui.upload | None = None
        self.import_view: VisitImport | None = None
        self.is_uploading: bool = False
        self.is_saving: bool = False

    def _is_shown(self) -> bool:
        """
        Check if the window is still there, a closed page deletes it.
        """
        return self.dialog.value and not self.dialog.is_deleted

    def _is_profile_open(self) -> bool:
        """
        Check if the browser of the profile runs or starts.
        """
        return self.state.manager.is_open(self.profile.profile_id)

    def _generate_reason(self, error: Exception) -> str:
        """
        Generate the sentence of an error: 'Shop runs in another program: close it there first.'.
        """
        reason: str = (
            self.formatter.start_error(Formatter.error_text(error)).rstrip('.。')
            or type(error).__name__
        )
        if not isinstance(error, VISIT_ERRORS):
            logger.opt(exception=error).error(
                'Browsing history not imported',
                profile=self.profile.name,
            )
            return say(UNKNOWN_ERROR_TEXT, reason=reason)

        return Formatter.sentence(reason)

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

    def _show_error(
        self,
        title: str,
        reason: str,
        on_retry: Callable[[], Awaitable[None]],
    ):
        """
        Show why the history was not saved.
        """
        self.card.clear()
        with self.card:
            ui.label(title).classes('dialog-title')
            ui.label(reason).classes('path')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Try again'), on_click=on_retry)
                Buttons.primary(say('Close'), on_click=self.dialog.close)

    def _start(self):
        """
        Start the profile with its new history.
        """
        self.dialog.close()
        background_tasks.create(
            self.starter.start(self.profile.profile_id),
            context=self.client,
        )

    def _show_saved(self, saved: SavedVisits):
        """
        Show how many visits the profile has got.
        """
        self.card.clear()
        with self.card:
            ui.label(
                say(
                    '{visits} saved in {name}',
                    visits=Formatter.visits(saved.saved),
                    name=self.profile.name,
                ),
            ).classes('dialog-title')
            if saved.known:
                ui.label(
                    say(
                        KNOWN_VISITS_TEXT,
                        visits=Formatter.visits(saved.known),
                    ),
                )
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Close'), on_click=self.dialog.close)
                Buttons.primary(say('Start'), on_click=self._start)

    def _show_saving(self):
        """
        Show that the visits are being saved.
        """
        if not self._is_shown():
            return

        self.card.clear()
        with self.card, ui.element('div').classes('dialog-line'):
            ui.spinner(size='18px')
            title: ui.label = ui.label(
                say('Importing into {name}…', name=self.profile.name),
            )
            title.classes('dialog-title').props('role=status')

    async def _save(self, parsed: ParsedVisits):
        """
        Save the visits in the profile, a closed window does not stop it.
        """
        if self.is_saving:
            return

        self.is_saving = True
        self.import_view = None
        name: str = self.profile.name
        try:
            saved: SavedVisits = await show_if_slow(
                work=self.state.manager.save_visits(
                    profile_id=self.profile.profile_id,
                    parsed=parsed,
                ),
                show_progress=self._show_saving,
            )

        except ProfileNotFoundError:
            if self._is_shown():
                self.dialog.close()
            self._report(say('{name} was deleted.', name=name))
            return

        except Exception as error:
            reason: str = self._generate_reason(error)
            problem: str = say('The history was not saved in {name}', name=name)
            if self._is_shown():
                self._show_error(
                    title=problem,
                    reason=reason,
                    on_retry=partial(self._save, parsed),
                )
            else:
                self._report(f'{problem}. {reason}', is_error=True)
            return

        finally:
            self.is_saving = False
        self.state.mark_changed()
        if self._is_shown():
            self._show_saved(saved)
        else:
            self._report(
                say(
                    '{visits} saved in {name}.',
                    visits=Formatter.visits(saved.saved),
                    name=name,
                ),
            )

    async def _open_cookies(self):
        """
        Open the cookies of the profile in place of this window.
        """
        self.dialog.close()
        with self.client:
            cookies_dialog: CookiesDialog = CookiesDialog(
                state=self.state,
                starter=self.starter,
                profile=self.profile,
                opens_import=True,
            )
            await cookies_dialog.show()

    async def _stop_profile(self, on_stopped: Callable[[], None]):
        """
        Close the browser of the profile, then go on.
        """
        await self.starter.stop(self.profile.profile_id)
        if self._is_shown() and not self._is_profile_open():
            on_stopped()

    def _show_open(self, on_stopped: Callable[[], None]):
        """
        Ask to close the browser of the profile.
        """
        self.card.clear()
        with self.card:
            ui.label(say('{name} is open', name=self.profile.name)).classes('dialog-title')
            ui.label(say(VISITS_OPEN_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(
                    say('Stop the browser'),
                    on_click=partial(self._stop_profile, on_stopped),
                )

    def _show_first(self, problem: str = ''):
        """
        Show where the history comes from, or that the profile is open.
        """
        self.import_view = None
        if self._is_profile_open():
            self._show_open(on_stopped=self._show_first)
            return

        self.card.clear()
        with self.card:
            title: ui.label = ui.label(
                say('Import browsing history into {name}', name=self.profile.name),
            )
            title.classes('dialog-title')
            self.import_view = VisitImport(
                found=self.found,
                dialog=self.dialog,
                upload=self.upload,
                on_save=self._save,
                on_reset=self._show_first,
                on_cookies=self._open_cookies,
                generate_reason=self._generate_reason,
            )
            self.import_view.render(problem)

    async def _wait_for_file(self):
        """
        Show that a file is on its way, a page on another computer can send it for minutes.
        """
        self.is_uploading = True
        await asyncio.sleep(0.3)
        if self.is_uploading and self.import_view:
            self.import_view.show_progress(say('Uploading the file…'))

    async def _take_file(self, event: UploadEventArguments):
        """
        Read a dropped or chosen file.
        """
        self.is_uploading = False
        if self.import_view:
            await self.import_view.read(
                title=event.file.name,
                parse=partial(
                    VisitFileParser().parse_chunks,
                    event.file.iterate(),
                ),
            )

    def _refuse_file(self, problem: str):
        """
        Show the choice with what is wrong with a file.
        """
        self.is_uploading = False
        if self.import_view:
            self._show_first(say_finished(problem))

    def show(self):
        """
        Ask for a history in a new dialog.
        """
        if self.state.is_local:
            self.found = HistoryFinder().find_all()
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog wide')
            self.upload = ui.upload(
                max_file_size=VISIT_FILE_SIZE_LIMIT,
                on_begin_upload=self._wait_for_file,
                on_upload=self._take_file,
                on_rejected=partial(self._refuse_file, VISIT_FILE_SIZE_ERROR),
                auto_upload=True,
            )
        self.upload.classes('hidden')
        self.upload.on(
            'failed',
            partial(self._refuse_file, VISIT_FILE_LOST_ERROR),
            args=[],
        )
        # QUploader does not take the same file twice, and a reset before 'finish' stops an upload.
        self.upload.on(
            'finish',
            js_handler=UPLOAD_RESET_HANDLER.replace('UPLOAD_ID', str(self.upload.id)),
        )
        FileDrop.attach(
            dialog=self.dialog,
            upload=self.upload,
            on_folder=partial(self._refuse_file, VISIT_FOLDER_TEXT),
        )
        self.dialog.on('hide', self.dialog.delete)
        self._show_first()
        self.dialog.open()
