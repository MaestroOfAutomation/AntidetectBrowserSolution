import asyncio
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from nicegui import Client, ui
from nicegui.events import GenericEventArguments, MultiUploadEventArguments
from patchright.async_api import (
    CDPSession,
    Dialog,
    Error as PlaywrightError,
    FileChooser,
    Page,
)
from pydantic import ValidationError

from antidetect.ai.constants import ERROR_PAGE_URL, GIVEN_CUT_TEXT
from antidetect.ai.page_driver import PageDriver
from antidetect.ai.page_drivers import PageDrivers, PageNotGivenError
from antidetect.ai.page_reader import PageReader
from antidetect.ai.structures import AiRun, HandStep, ListLine, Point
from antidetect.gui.constants import (
    EMPTY_TAB_URL,
    GIVEN_FILE_SIZE_LIMIT,
    HAND_MODES,
)
from antidetect.gui.language import say
from antidetect.gui.page_screens import PageScreens
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import (
    ScreenMode,
    ScreenSize,
    ScreenTab,
    ShownStep,
)
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.structures import Profile


class LiveScreen:
    """
    Page of a profile as it is now with its tabs and its address, the person can drive it.
    """

    def __init__(
        self,
        state: GuiState,
        on_change: Callable[[], object] = lambda: None,
        is_alone: bool = False,
    ):
        self.state: GuiState = state
        self.drivers: PageDrivers = state.ai.drivers
        self.on_change: Callable[[], object] = on_change
        self.is_alone: bool = is_alone
        self.profile_id: str = ''
        self.run: AiRun | None = None
        self.step: ShownStep | None = None
        self.holder: str = ''
        self.is_taking: bool = False
        self.is_large: bool = False
        self.is_typing_address: bool = False
        self.title_by_page: dict[Page, str] = {}
        self.failed_url_by_page: dict[Page, str] = {}
        self.pages: list[Page] = []
        self.titles_at: float = 0.0
        self.known_mode: ScreenMode | None = None
        self.looked_at: float = 0.0
        self.shown_state: tuple[object, ...] = ()
        self.shown_over: object = None
        self.drive_interval_s: float = 0.2
        self.watch_interval_s: float = 1.0
        self.title_timeout_s: float = 0.5
        self.client: Client | None = None
        self.box: ui.element | None = None
        self.tabs_box: ui.element | None = None
        self.mark_box: ui.element | None = None
        self.take_box: ui.element | None = None
        self.address_label: ui.label | None = None
        self.address_input: ui.input | None = None
        self.size_button: ui.button | None = None
        self.page_box: ui.element | None = None
        self.canvas: ui.element | None = None
        self.image: ui.element | None = None
        self.keys_field: ui.element | None = None
        self.hint_label: ui.label | None = None
        self.over_box: ui.element | None = None
        self.silent_label: ui.label | None = None
        self.soon_label: ui.label | None = None

    @property
    def is_open(self) -> bool:
        """
        Check if the AI of the run works now, or the browser of a profile is open.
        """
        if self.run:
            return self.run.run_id in self.drivers.agent_by_run_id

        return self.state.manager.is_running(self.profile_id)

    @property
    def driver(self) -> PageDriver | None:
        """
        Return the person of this window who drives the page, None while their typing ends.
        """
        driver: PageDriver | None = self.drivers.find_driver(self.profile_id)
        if not driver or driver.is_ending or driver.holder != self.holder:
            return None

        return driver

    @property
    def has_ai(self) -> bool:
        """
        Check if a task works in the profile.
        """
        return self.drivers.find_agent(self.profile_id) is not None

    @property
    def is_left(self) -> bool:
        """
        Check if the AI waits for its page while nobody drives it.
        """
        return (
            self.is_open
            and self.drivers.is_given_to_person(self.profile_id)
            and not self.drivers.find_driver(self.profile_id)
        )

    @property
    def mode(self) -> ScreenMode:
        """
        Return what the screen shows and who works there.
        """
        if self.is_taking:
            return ScreenMode.TAKING

        if self.is_open and self.driver:
            return ScreenMode.DRIVEN

        if self.step:
            return ScreenMode.STEP

        if not self.is_open:
            return ScreenMode.ENDED

        driver: PageDriver | None = self.drivers.find_driver(self.profile_id)
        if not driver:
            return ScreenMode.LIVE

        return ScreenMode.FINISHING if driver.is_ending else ScreenMode.HELD

    @staticmethod
    def _describe_address(url: str) -> str:
        """
        Describe an address: 'https://shop.example/cart' -> 'shop.example/cart'.
        """
        if url in ('', EMPTY_TAB_URL):
            return ''

        scheme, _, place = url.partition('://')

        return place if scheme in ('http', 'https') and place else url

    def _find_url(self, page: Page) -> str:
        """
        Return the address of a tab, for a page that has not opened the one that was asked for.
        """
        if page.url != ERROR_PAGE_URL:
            return page.url

        return self.failed_url_by_page.get(page, '')

    def _hide(self, text: str) -> str:
        """
        Hide the secret values of the run in a text for somebody who only looks.
        """
        reader: PageReader | None = self.drivers.find_reader(self.profile_id)

        return reader.book.hide(text) if reader and not self.driver else text

    def _find_page(self) -> Page | None:
        """
        Return the shown tab.
        """
        if not self.is_open:
            return None

        reader: PageReader | None = self.drivers.find_reader(self.profile_id)

        return reader.page if reader else None

    def _is_empty(self) -> bool:
        """
        Check if the tab has no page yet, a dark Chrome paints it black.
        """
        page: Page | None = self._find_page()

        return (
            page is not None
            and self.mode is not ScreenMode.STEP
            and page.url == EMPTY_TAB_URL
            and not self.title_by_page.get(page)
        )

    def _generate_address(self) -> str:
        """
        Generate the address over the page.
        """
        if self.mode is ScreenMode.STEP:
            return self.step.address

        page: Page | None = self._find_page()
        if page:
            address: str = self._describe_address(self._find_url(page))

            return self._hide(address) or say('Empty tab')

        return self._describe_address(self.run.last_url) if self.run else ''

    def _list_tabs(self) -> list[ScreenTab]:
        """
        Return the tabs of the browser, a step and an ended run have the one of their page.
        """
        shown_page: Page | None = self._find_page()
        if self.mode is ScreenMode.STEP or not shown_page:
            host: str = self._generate_address().partition('/')[0]
            return (
                [ScreenTab(title=host, is_shown=True, page=None)]
                if host
                else []
            )

        return [
            ScreenTab(
                title=self._hide(self.title_by_page.get(page, ''))
                or urlsplit(self._find_url(page)).hostname
                or say('Empty tab'),
                is_shown=page is shown_page,
                page=page,
            )
            for page in self.pages or [shown_page]
        ]

    async def _read_title(self, page: Page) -> str:
        """
        Read the title of a tab, one that does not answer keeps the last one.
        """
        try:
            async with asyncio.timeout(self.title_timeout_s):
                return await page.title()

        except (PlaywrightError, TimeoutError):
            return self.title_by_page.get(page, '')

    async def _read_failed_url(self, page: Page) -> str:
        """
        Read the address of a page that has not opened, Chrome itself calls it ERROR_PAGE_URL.
        """
        try:
            async with asyncio.timeout(self.title_timeout_s):
                devtools: CDPSession = await page.context.new_cdp_session(page)
                history: dict = await devtools.send('Page.getNavigationHistory')
                await devtools.detach()

        except (PlaywrightError, TimeoutError):
            return self.failed_url_by_page.get(page, '')

        return history['entries'][history['currentIndex']]['url']

    async def _read_tabs(self):
        """
        Read the titles of the tabs when somebody looks at them.
        """
        is_early: bool = monotonic() - self.titles_at < self.watch_interval_s
        self.pages = (
            self.drivers.list_tabs(self.profile_id)
            if self.is_open
            else []
        )
        is_watched: bool = self.state.screens.is_watched(self.profile_id)
        if not self.pages or not is_watched:
            return

        failed_pages: list[Page] = [
            page
            for page in self.pages
            if page.url == ERROR_PAGE_URL
        ]
        is_known: bool = set(failed_pages) == self.failed_url_by_page.keys()
        # Trap: 'page.url' stays the same when the next address does not open either.
        if not is_early or not is_known:
            failed_urls: list[str] = await asyncio.gather(
                *map(self._read_failed_url, failed_pages),
            )
            self.failed_url_by_page = dict(
                zip(failed_pages, failed_urls, strict=True),
            )
        if is_early:
            return

        self.titles_at = monotonic()
        titles: list[str] = await asyncio.gather(
            *map(self._read_title, self.pages),
        )
        self.title_by_page = dict(zip(self.pages, titles, strict=True))

    async def take(self):
        """
        Let the person drive the page, a step that the AI has begun ends first.
        """
        if self.is_taking or self.driver:
            return

        self.step = None
        self.is_taking = True
        self._show_state()
        self.on_change()
        try:
            driver: PageDriver = await self.drivers.take(
                profile_id=self.profile_id,
                holder=self.holder,
            )

        except PageNotGivenError as error:
            with self.box:
                Toast.error(str(error))

        else:
            driver.on_copy = self._send_copy

        finally:
            self.is_taking = False
        self._show_state()
        self.on_change()

    async def give_back(self):
        """
        Let the AI go on with the page after the typing that waits, or leave a profile without one.
        """
        driver: PageDriver | None = self.driver
        if driver and driver.is_working:
            driver.close()
            self._show_state()
            self.on_change()
        is_whole: bool = await self.state.give_page_back(self.profile_id)
        if self.box.is_deleted:
            return

        if not is_whole:
            with self.box:
                Toast.error(say(GIVEN_CUT_TEXT))
        self._show_state()
        self.on_change()

    def leave(self):
        """
        Let the page go that this window drives, the AI goes on waiting for it.
        """
        if self.driver:
            self.drivers.leave_soon(self.profile_id)

    def _send_copy(self, text: str):
        """
        Put what the person has copied on the page into the clipboard of their computer.
        """
        self.client.run_javascript(f'window.screenCopied?.({json.dumps(text)})')

    def _take_steps(self, event: GenericEventArguments):
        """
        Give the hand of the profile what the person does over the picture.
        """
        for raw_step in event.args['detail']:
            driver: PageDriver | None = self.driver
            if not driver or self.is_taking:
                return

            try:
                step: HandStep = HandStep.model_validate(raw_step)

            except ValidationError:
                continue

            driver.take(step)

    async def _open_address(self):
        """
        Open the address that the person has typed, other words go to the search of Google.
        """
        address: str | None = PageDriver.generate_address(self.address_input.value or '')
        self.is_typing_address = False
        if not self.driver:
            return

        if not address:
            Toast.error(say('Only the addresses of sites open here.'))
            return

        self.keys_field.run_method('focus')
        await self.driver.open_address(address)

    async def _move(self, move: Callable[[PageDriver], object]):
        """
        Go back, forward or load the page again.
        """
        if self.driver:
            await move(self.driver)

    async def _show_tab(self, page: Page):
        """
        Go on in another tab.
        """
        if not self.driver:
            return

        if self.driver.has_window:
            Toast.show(say('This browser has a window: switch the tabs there.'))
            return

        await self.driver.show_tab(page)
        self._show_state()

    async def _close_tab(self, page: Page):
        """
        Close a tab of the browser.
        """
        if self.driver:
            await self.driver.close_tab(page)

    def _show_address(self):
        """
        Show the address of the page in its field, an empty tab leaves the field empty.
        """
        page: Page | None = self._find_page()
        address: str = self._generate_address()
        if page and not self._describe_address(self._find_url(page)):
            address = ''
        self.address_input.set_value(address)

    def _begin_address(self):
        """
        Leave the address alone while the person types into it.
        """
        self.is_typing_address = True

    def _end_address(self):
        """
        Show the address of the page again.
        """
        self.is_typing_address = False
        self._show_address()

    def _switch_size(self):
        """
        Show the page as large as the window, or in its place again.
        """
        self.is_large = not self.is_large
        self._show_state()

    def _add_tab(self, tab: ScreenTab, can_close: bool):
        """
        Add a tab of the browser, only the person who drives can press it.
        """
        with ui.element('div').classes('screen-tab') as tab_box:
            if tab.is_shown:
                tab_box.classes('shown')
            ui.label(tab.title).classes('cut').props['title'] = tab.title
            if not self.driver:
                return

            if not tab.is_shown:
                tab_box.props('role=button tabindex=0')
                tab_box.on('click', partial(self._show_tab, tab.page))
                tab_box.on('keydown.enter', partial(self._show_tab, tab.page))
            if can_close:
                close_button: ui.button = Buttons.icon(
                    icon='close',
                    label=say('Close the tab'),
                )
                close_button.on('click.stop', partial(self._close_tab, tab.page))

    def _show_tabs(self, tabs: list[ScreenTab]):
        """
        Show the tabs of the browser.
        """
        self.tabs_box.clear()
        with self.tabs_box:
            for tab in tabs:
                self._add_tab(tab=tab, can_close=len(tabs) > 1)
            # Trap: Chrome brings its window over the other programs with a new tab.
            if self.driver and not self.driver.has_window:
                Buttons.icon(
                    icon='add',
                    label=say('New tab'),
                    on_click=partial(self._move, PageDriver.add_tab),
                )

    def describe_finish(self) -> str:
        """
        Describe what the hand still does for the person who has given the page back.
        """
        driver: PageDriver | None = self.drivers.find_driver(self.profile_id)
        is_typing: bool = driver is not None and driver.had_typing

        return say('Finishing your typing…') if is_typing else say('One moment…')

    def _return_to_live(self):
        """
        Show the live page in place of the picture of a step.
        """
        self.step = None
        self._show_state()
        self.on_change()

    def _show_mark(self, mode: ScreenMode):
        """
        Show who works on the page, or from when its picture is.
        """
        self.mark_box.clear()
        self.mark_box.props['title'] = say('Live') if mode is ScreenMode.LIVE else ''
        with self.mark_box:
            if mode is ScreenMode.LIVE:
                ui.element('span').classes('screen-dot')
                ui.label(say('Live'))
            elif mode is ScreenMode.TAKING:
                ui.label(say('The AI ends its step…') if self.has_ai else say('One moment…'))
            elif mode is ScreenMode.FINISHING:
                ui.label(self.describe_finish())
            elif mode is ScreenMode.DRIVEN:
                ui.icon('sym_o_arrow_selector_tool')
                ui.label(say('You drive'))
            elif mode is ScreenMode.HELD:
                ui.label(say('Another window drives'))
            elif mode is ScreenMode.STEP:
                Buttons.link(
                    say('Back to live') if self.is_open else say('The last page'),
                    on_click=self._return_to_live,
                )
                ui.label(self.step.time_text).classes('muted')
            elif not self.run:
                ui.label(say('The browser is closed')).classes('muted')
            elif RunPictures.find_last(self.run):
                ui.label(say('The last page')).classes('muted')

    def _show_take_button(self, mode: ScreenMode):
        """
        Show the button that takes the page or gives it back, for a screen without a page around it.
        """
        self.take_box.clear()
        self.take_box.set_visibility(self.is_alone or self.is_large)
        with self.take_box:
            if mode is ScreenMode.DRIVEN:
                Buttons.primary(
                    say('Give back to the AI') if self.has_ai else say('Done'),
                    on_click=self.give_back,
                )
            elif mode is ScreenMode.LIVE:
                Buttons.primary(say('Take control'), on_click=self.take)

    async def _choose_line(self, index: int | None):
        """
        Choose a line of the list, None closes it.
        """
        if self.driver:
            await self.driver.choose_line(index)
        self._show_over()

    def _add_list(self, lines: list[ListLine]):
        """
        Add the lines of a list of the page, Chrome shows them in a window of their own.
        """
        share: Point | None = self.state.screens.find_share(
            profile_id=self.profile_id,
            place=self.driver.list_place,
        )
        with ui.element('div').classes('screen-list').props('role=listbox') as list_box:
            if share:
                list_box.style(f'left: min({share.x:.1%}, 60%); top: min({share.y:.1%}, 50%)')
            for index, line in enumerate(lines):
                line_button: ui.element = ui.element('button').classes('screen-list-line')
                line_button.props('type=button role=option')
                line_button.props['aria-selected'] = str(line.is_chosen).lower()
                if line.is_locked:
                    line_button.props('disabled')
                line_button.on('click', partial(self._choose_line, index))
                with line_button:
                    ui.label(line.text or ' ')

    async def _accept_dialog(self, text_input: ui.input | None = None):
        """
        Press OK in the window of the site.
        """
        text: str = text_input.value or '' if text_input else ''
        if self.driver:
            await self.driver.answer_dialog(is_yes=True, text=text)
        self._show_over()

    async def _dismiss_dialog(self):
        """
        Press Cancel in the window of the site.
        """
        if self.driver:
            await self.driver.answer_dialog(is_yes=False, text='')
        self._show_over()

    def _add_dialog(self, dialog: Dialog):
        """
        Add an alert(), confirm() or prompt() of the site.
        """
        text_input: ui.input | None = None
        with ui.element('div').classes('screen-card').props('role=alertdialog'):
            ui.label(say('The site says')).classes('hint')
            ui.label(dialog.message).classes('screen-words')
            if dialog.type == 'prompt':
                text_input = ui.input(value=dialog.default_value)
                text_input.props('outlined dense autofocus')
                PropertySheet.name_control(text_input, say('Answer'))
                text_input.on(
                    'keydown.enter',
                    partial(self._accept_dialog, text_input),
                )
            with ui.element('div').classes('dialog-buttons'):
                ui.element('div').classes('space')
                if dialog.type != 'alert':
                    Buttons.default(say('Cancel'), on_click=self._dismiss_dialog)
                Buttons.primary(
                    say('OK'),
                    on_click=partial(self._accept_dialog, text_input),
                )

    async def _give_files(self, event: MultiUploadEventArguments):
        """
        Give the site the files that the person has chosen on their computer.
        """
        folder: Path = self.drivers.get_files_folder(self.profile_id)
        paths: list[Path] = []
        for file in event.files:
            # The name comes from the browser of the person: '../../notes.txt'.
            path: Path = folder / Path(file.name.replace('\\', '/')).name
            await file.save(path)
            paths.append(path)
        if self.driver:
            await self.driver.give_files(paths)
        self._show_over()

    async def _give_no_files(self):
        """
        Leave the question of the site for a file without an answer.
        """
        if self.driver:
            await self.driver.give_files([])
        self._show_over()

    def _add_chooser(self, chooser: FileChooser):
        """
        Add the question of the site for a file.
        """
        upload: ui.upload = ui.upload(
            multiple=chooser.is_multiple(),
            max_file_size=GIVEN_FILE_SIZE_LIMIT,
            on_multi_upload=self._give_files,
            on_rejected=lambda: Toast.error(say('This file is too large.')),
            auto_upload=True,
        )
        upload.classes('hidden')
        with ui.element('div').classes('screen-card').props('role=alertdialog'):
            ui.label(
                say('The site asks for files')
                if chooser.is_multiple()
                else say('The site asks for a file'),
            ).classes('screen-words')
            with ui.element('div').classes('dialog-buttons'):
                ui.element('div').classes('space')
                Buttons.default(say('Cancel'), on_click=self._give_no_files)
                Buttons.primary(
                    say('Choose…'),
                    on_click=lambda: upload.run_method('pickFiles'),
                )

    def _show_over(self):
        """
        Show what the browser paints outside of the page: a list, a window of the site, a question.
        """
        driver: PageDriver | None = self.driver
        over: object = None
        if driver:
            over = driver.dialog or driver.chooser or driver.lines or None
        if over is self.shown_over:
            return

        self.shown_over = over
        self.over_box.clear()
        self.over_box.set_visibility(over is not None)
        if not driver or over is None:
            return

        with self.over_box:
            if over is driver.dialog:
                self._add_dialog(driver.dialog)
            elif over is driver.chooser:
                self._add_chooser(driver.chooser)
            else:
                close_box: ui.element = ui.element('div').classes('screen-list-shade')
                close_box.on('click', partial(self._choose_line, None))
                self._add_list(driver.lines)

    def _show_picture(self, mode: ScreenMode):
        """
        Show the live page, the picture of a step or the last one.
        """
        picture_url: str = ''
        if mode is ScreenMode.STEP:
            picture_url = self.step.picture_url
        elif self.run:
            name: str | None = RunPictures.find_last(self.run)
            if name:
                picture_url = RunPictures.generate_url(run=self.run, name=name)
        self.image.set_visibility(bool(picture_url))
        self.soon_label.set_visibility(self.run is not None and not picture_url)
        if picture_url:
            self.image.props['src'] = picture_url
        if mode in (ScreenMode.STEP, ScreenMode.ENDED):
            self.canvas.props.pop('data-screen', None)
            self.canvas.update()
            return

        is_sharp: bool = self.is_large or mode in HAND_MODES
        self.canvas.props['data-screen'] = PageScreens.generate_url(
            profile_id=self.profile_id,
            size=ScreenSize.FULL if is_sharp else ScreenSize.SMALL,
        )

    def _show_state(self):
        """
        Show what has changed on the screen.
        """
        if not self.box or not self.profile_id:
            return

        mode: ScreenMode = self.mode
        last_picture: str | None = (
            RunPictures.find_last(self.run)
            if self.run
            else None
        )
        has_page: bool = (
            not self.run
            or RunWords.is_working(self.run)
            or bool(last_picture)
        )
        self.box.set_visibility(has_page)
        tabs: list[ScreenTab] = self._list_tabs()
        address: str = self._generate_address()
        self._show_over()
        driver: PageDriver | None = self.driver
        self.silent_label.set_visibility(bool(driver and driver.is_silent))
        if not self.is_typing_address:
            self._show_address()
        shown_state: tuple[object, ...] = (
            mode,
            tabs,
            address,
            self.is_large,
            self.step,
            last_picture,
            self.has_ai,
        )
        if shown_state == self.shown_state:
            return

        self.shown_state = shown_state
        self.box.props['data-mode'] = mode.value
        self.box.props['data-empty'] = str(self._is_empty()).lower()
        self.box.classes(add='large') if self.is_large else self.box.classes(remove='large')
        self.size_button.props(
            f'icon={"sym_o_close_fullscreen" if self.is_large else "sym_o_open_in_full"}',
        )
        size_title: str = say('Small again') if self.is_large else say('As large as the window')
        self.size_button.props['aria-label'] = size_title
        self.size_button.props['title'] = size_title
        self.address_label.set_text(address)
        self.address_label.props['title'] = address
        self.hint_label.set_text(
            say('The AI drives. Take control to click here yourself.')
            if self.has_ai
            else say('Take control to click here yourself.'),
        )
        self._show_tabs(tabs)
        self._show_mark(mode)
        self._show_take_button(mode)
        self._show_picture(mode)

    def show(self, profile_id: str, run: AiRun | None = None):
        """
        Show a profile or the work of its AI, call it again when something may have changed there.
        """
        is_other: bool = (
            profile_id != self.profile_id
            or (run is None) != (self.run is None)
        )
        if is_other or (run and self.run and run.run_id != self.run.run_id):
            self.leave()
            self.step = None
            self.pages = []
            self.title_by_page = {}
            self.failed_url_by_page = {}
            self.titles_at = 0.0
        self.profile_id = profile_id
        self.run = run
        self._show_state()

    def show_step(self, step: ShownStep | None):
        """
        Show the picture of a step in place of the live page, None returns to it.
        """
        self.step = step
        self._show_state()

    async def _refresh(self):
        """
        Follow the page, its tabs and the person who drives it.
        """
        pause_s: float = (
            self.drive_interval_s
            if self.mode in HAND_MODES
            else self.watch_interval_s
        )
        is_early: bool = monotonic() - self.looked_at < pause_s * 0.9
        if is_early or not self.profile_id:
            return

        self.looked_at = monotonic()
        await self._read_tabs()
        mode: ScreenMode = self.mode
        self._show_state()
        if mode is not self.known_mode:
            self.known_mode = mode
            self.on_change()

    def _add_tabs_row(self):
        """
        Add the row with the tabs and who works on the page.
        """
        with ui.element('div').classes('screen-tabs'):
            self.tabs_box = ui.element('div').classes('screen-tab-list')
            self.mark_box = ui.element('div').classes('screen-mark')
            self.take_box = ui.element('div').classes('screen-take')

    def _add_address_row(self):
        """
        Add the row with the address, its buttons are there only for the person who drives.
        """
        moves: list[tuple[str, str, Callable[[PageDriver], object], str]] = [
            ('arrow_back', say('Go back'), PageDriver.go_back, 'screen-back'),
            ('arrow_forward', say('Go forward'), PageDriver.go_forward, 'screen-forward'),
            ('refresh', say('Load again'), PageDriver.reload, 'screen-reload'),
        ]
        with ui.element('div').classes('screen-line'):
            for icon, title, move, look in moves:
                move_button: ui.button = Buttons.icon(
                    icon=icon,
                    label=title,
                    on_click=partial(self._move, move),
                )
                move_button.classes(f'screen-move {look}')
            self.address_label = ui.label().classes('screen-address cut')
            self.address_input = ui.input(placeholder=say('Address')).classes('screen-field')
            self.address_input.props(
                'borderless dense autocomplete=off spellcheck=false',
                remove='outlined',
            )
            PropertySheet.name_control(self.address_input, say('Address'))
            self.address_input.on('focus', self._begin_address)
            self.address_input.on('blur', self._end_address)
            self.address_input.on('keydown.enter', self._open_address)
            self.size_button = Buttons.icon(
                icon='open_in_full',
                label=say('As large as the window'),
                on_click=self._switch_size,
            )
            self.size_button.classes('screen-size')

    def _add_page(self):
        """
        Add the picture of the page with the pointer of the hand over it.
        """
        with ui.element('div').classes('screen-page') as self.page_box:
            self.page_box.on('hand', self._take_steps, ['detail'])
            self.image = ui.element('img').props('alt=""').classes('screen-last')
            self.canvas = ui.element('canvas').classes('screen-now')
            self.canvas.props('role=img')
            self.canvas.props['aria-label'] = say('The page now')
            ui.element('span').classes('screen-ring')
            ui.element('span').classes('screen-mouse').props('hidden')
            self.keys_field = ui.element('textarea').classes('screen-keys')
            self.keys_field.props(
                'tabindex=-1 autocomplete=off autocapitalize=off autocorrect=off spellcheck=false',
            )
            self.keys_field.props['aria-label'] = say('The keys go to the page')
            self.hint_label = ui.label().classes('screen-hint').props('aria-hidden=true')
            self.silent_label = ui.label(say('The page does not answer.'))
            self.silent_label.classes('screen-silent')
            self.soon_label = ui.label(say('Its page will show up here.')).classes('screen-soon')
            self.over_box = ui.element('div').classes('screen-over')
        self.over_box.set_visibility(False)
        self.silent_label.set_visibility(False)
        self.soon_label.set_visibility(False)

    def render(self):
        """
        Add the screen to the current container, as wide as it.
        """
        self.shown_state = ()
        self.shown_over = None
        self.is_large = False
        if not self.client:
            self.client = ui.context.client
            self.holder = self.client.id
            self.client.on_delete(self.leave)
        with ui.element('div').classes('screen') as self.box:
            self._add_tabs_row()
            self._add_address_row()
            self._add_page()
            ui.timer(self.drive_interval_s, self._refresh)

    @staticmethod
    def add_script():
        """
        Add the script of all screens to the page of the app.
        """
        script: str = Path(__file__).with_name('live_screen.js').read_text(encoding='utf-8')
        ui.add_body_html(f'<script>{script}</script>', shared=True)


class ScreenDialog:
    """
    Live page of an open profile over the page of the app, the person can drive it there.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state

    def show(self, profile: Profile):
        """
        Show the page of a profile until the dialog closes.
        """
        screen: LiveScreen = LiveScreen(state=self.state, is_alone=True)
        with ui.dialog() as dialog, ui.card().props('flat') as card:
            card.classes('dialog screen-dialog saves-itself')
            with ui.element('div').classes('dialog-line'):
                ui.label(profile.name).classes('dialog-title cut')
                ui.element('div').classes('space')
                Buttons.icon(icon='close', label=say('Close'), on_click=dialog.close)
            screen.render()
            screen.show(profile.profile_id)
        dialog.on('hide', screen.leave)
        dialog.on('hide', dialog.delete)
        dialog.open()
