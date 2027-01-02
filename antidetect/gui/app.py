import asyncio
import json
import logging
import multiprocessing
import os
import re
import socket
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from functools import partial
from pathlib import Path
from urllib.parse import urlencode, urljoin

import aiohttp
from loguru import logger
from nicegui import Client, app, background_tasks, ui
from nicegui.events import GenericEventArguments

from antidetect import __version__
from antidetect.abs_install import AbsInstallError
from antidetect.ai.structures import AiRun
from antidetect.constants import (
    ICONS_PATH,
    LOCAL_HOSTS,
    PAGE_ENV,
    REOPEN_ENV,
    UPDATED_TO_ENV,
)
from antidetect.extension_files import ExtensionFormatError
from antidetect.extension_updates import ExtensionUpdater
from antidetect.gui.agents_dialog import AgentsDialog
from antidetect.gui.api import LocalApi
from antidetect.gui.app_window import AppWindow
from antidetect.gui.changelog_view import ChangelogDialog, ChangelogView
from antidetect.gui.commands import CommandBook
from antidetect.gui.connect import ConnectDialog
from antidetect.gui.constants import (
    APP_CLOSED_TEXT,
    APP_END_SCRIPT,
    APP_IN_USE_TEXT,
    APP_UPDATES_TEXT,
    AUTOMATION_TAB_TITLES,
    BRAND_MARK,
    BRAND_NAME,
    BROKEN_FILES_TEXT,
    CHANGELOG_BUTTON_TITLE,
    CONNECTION_LOST_SCRIPT,
    COPY_SCRIPT,
    DARK_MODE_BY_THEME,
    DARK_SIDE_COLOR,
    DARK_SURFACE_COLOR,
    DELETE_LOGS_TITLE,
    DISK_ERROR_CODES,
    DOUBLE_CLICK_SCRIPT,
    HEADER_FIT_SCRIPT,
    HELP_LINKS,
    IMPORT_STOPS_TEXT,
    IMPORTS_STOP_TEXT,
    KEEP_TYPED_SCRIPT,
    LIGHT_ACCENT_COLOR,
    LIGHT_BAD_COLOR,
    LIGHT_OK_COLOR,
    LIGHT_WARN_COLOR,
    LIVE_PICTURES_SCRIPT,
    MAC_MENU_NAME_BY_ACTION,
    MAC_MENU_TEXT_BY_NAME,
    NATIVE_WINDOW_SIZE,
    NOTICE_SCRIPT,
    OLD_LOGS_TEXT,
    ONE_TIME_VANISH_TEXT,
    PAGE_CLOSED_SCRIPT,
    PALETTE_SCRIPT,
    QUASAR_LANGUAGE_BY_CODE,
    REFRESH_INTERVAL_S,
    REPORT_BUTTON_TITLE,
    ROW_MENU_SCRIPT,
    SCROLLBAR_SCRIPT,
    SHORTCUTS_SCRIPT,
    START_CSS_BY_THEME,
    TAG_ROW_SCRIPT,
    USUAL_PLACE,
    WARM_UPS_STOP_TEXT,
    WINDOWS_THEME_KEY,
)
from antidetect.gui.extension_page import ExtensionsPage
from antidetect.gui.formatter import Formatter
from antidetect.gui.guard import ChangeMarker
from antidetect.gui.handover_bar import HandoverBar
from antidetect.gui.language import LANGUAGE, say, say_template, say_titles
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.live_screen import LiveScreen
from antidetect.gui.login_codes import CodeDesk
from antidetect.gui.login_texts import CODE_SCRIPT
from antidetect.gui.logins import LoginsPage
from antidetect.gui.native_place import follow_window
from antidetect.gui.palette import CommandPalette
from antidetect.gui.palette_search import RecentCommands
from antidetect.gui.problem_report import ProblemReportDialog
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxies import ProxiesPage
from antidetect.gui.run_news import RunNews, SystemNotice, WarmUpNews
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_webhook import RunWebhook
from antidetect.gui.settings import LogsPage, SettingsPage
from antidetect.gui.state import GuiState
from antidetect.gui.structures import PagePlace, SideMenu
from antidetect.gui.table_page import TablePage
from antidetect.gui.tasks import TasksPage
from antidetect.gui.widgets import Buttons, CodeBlock, ConfirmDialog, Toast
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager
from antidetect.store import ProfileNotFoundError, ProxyNotFoundError, Store
from antidetect.structures import AbsBuild, AbsRelease, GuiTheme
from antidetect.warm_up.structures import WarmUpRun

if os.name == 'nt':
    import winreg


class SideItem(ui.button):
    """
    Item of the side navigation, only its icon stays in a narrow window.
    """

    def __init__(
        self,
        title: str,
        icon: str | None,
        on_click: Callable[[], object] | None,
    ):
        super().__init__(color=None, on_click=on_click)
        self.props('flat no-caps').classes('side-item')
        with self:
            if icon:
                ui.icon(f'sym_o_{icon}')
            else:
                self.classes('sub')
            self.word: ui.label = ui.label().classes('side-word')
        self.show_title(title)

    def show_title(self, title: str):
        """
        Show a title in the item, in its tooltip and to screen readers.
        """
        if title == self.word.text:
            return

        self.word.set_text(title)
        self.props['aria-label'] = title
        self.props['title'] = title


class BrandItem(ui.button):
    """
    Name and version of the app above the side navigation, the button of its menu.
    """

    def __init__(self):
        super().__init__(color=None)
        self.props('flat no-caps').classes('side-brand')
        self.props['aria-haspopup'] = 'menu'
        self.props['title'] = f'{BRAND_NAME} {__version__}'
        self.props['aria-label'] = self.props['title']
        with self:
            ui.html(BRAND_MARK, sanitize=False).classes('brand')
            with ui.element('div').classes('side-word'):
                ui.label(BRAND_NAME).classes('side-name')
                ui.label(__version__).classes('hint')
            ui.icon('sym_o_expand_more')


class PageTimers:
    """
    Timers of a page, they stand still while no browser shows it.
    """

    def __init__(self):
        self.client: Client = ui.context.client
        self.stopped: list[ui.timer] = []
        self.silence_s: float = 60.0
        self.client.on_disconnect(self._stop)
        self.client.on_connect(self._go_on)

    async def _stop(self):
        """
        Stop the timers unless the browser comes back in a minute.
        """
        # Trap: a timer with 'once' that stands at its moment never runs.
        await asyncio.sleep(self.silence_s)
        if self.client.has_socket_connection:
            return

        for element in self.client.elements.values():
            if isinstance(element, ui.timer) and element.active:
                element.deactivate()
                self.stopped.append(element)

    def _go_on(self):
        """
        Start the timers again.
        """
        for timer in self.stopped:
            if not timer.is_deleted:
                timer.activate()
        self.stopped = []


class GuiShell:
    """
    Side navigation and pages of one open GUI tab.
    """

    def __init__(self, state: GuiState, api_port: int, api_token: str | None):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.palette: CommandPalette | None = None
        self.connect_dialog: ConnectDialog = ConnectDialog(
            state=state,
            has_token=bool(api_token),
        )
        self.agents_dialog: AgentsDialog = AgentsDialog(
            state=state,
            api_port=api_port,
            api_token=api_token,
        )
        self.panels: ui.tab_panels | None = None
        self.proxies_page: ProxiesPage | None = None
        self.show_failed: Callable[[list[str]], None] | None = None
        self.logins_page: LoginsPage = LoginsPage(state)
        self.extensions_page: ExtensionsPage = ExtensionsPage(state)
        self.handover_bar: HandoverBar = HandoverBar(state)
        self.tasks_page: TasksPage = TasksPage(
            state=state,
            on_connect_agent=self.agents_dialog.show,
            on_show_tab=self._mark_tab,
        )
        self.report_dialog: ProblemReportDialog = ProblemReportDialog(
            state=state,
            api_port=api_port,
            api_token=api_token,
        )
        self.settings_page: SettingsPage = SettingsPage(
            state=state,
            api_port=api_port,
            api_token=api_token,
            choose_theme=self._choose_theme,
        )
        self.logs_page: LogsPage = LogsPage(state)
        self.changelog_dialog: ChangelogDialog = ChangelogDialog(state)
        self.code_desk: CodeDesk = CodeDesk(state.manager.logins)
        self.item_by_page: dict[str, SideItem | BrandItem] = {}
        self.item_by_tab: dict[str, SideItem] = {}
        self.view_by_page: dict[str, LoginsPage | TablePage | TasksPage] = {}
        self.seen_address: str = ''
        self.shown_address: str = ''
        self.address_limit: int = 8000
        self.run_news: RunNews = RunNews(state)
        self.warm_up_news: WarmUpNews = WarmUpNews(state)
        self.shown_asking_count: int = 0
        self.running_label: ui.label | None = None
        self.tasks_label: ui.label | None = None
        self.update_item: SideItem | None = None
        self.brand_menu: ui.menu | None = None
        self.dark: ui.dark_mode | None = None
        self.update_pause_s: float = 1.0
        self.end_text: str = APP_CLOSED_TEXT
        self.end_pause_s: float = 0.3

    def _count_running(self) -> int:
        """
        Return how many profiles run.
        """
        return sum(
            self.state.manager.is_running(profile_id)
            for profile_id in self.store.profile_by_id
        )

    def _generate_import_text(self) -> str:
        """
        Generate which imports a quit stops.
        """
        names: list[str] = [
            profile.name
            for profile_id, profile in self.store.profile_by_id.items()
            if profile_id in self.state.manager.importing_ids
        ]
        if not names:
            return ''

        if len(names) > 1:
            return say(IMPORTS_STOP_TEXT, count=len(names))

        return say(IMPORT_STOPS_TEXT, title=names[0])

    def _generate_vanishing_text(self) -> str:
        """
        Generate which one-time profiles a quit deletes.
        """
        names: list[str] = [
            profile.name
            for profile in self.store.list_profiles()
            if profile.throwaway
            and self.state.manager.is_open(profile.profile_id)
        ]
        if not names:
            return ''

        return say(
            ONE_TIME_VANISH_TEXT,
            names=Formatter.names(names),
            count=len(names),
        )

    def _generate_running_text(self) -> str:
        """
        Generate what a quit closes: '3 open browsers will close.'.
        """
        sentences: list[str] = []
        browser_count: int = self.state.count_open_browsers()
        if browser_count:
            sentences.append(
                say('{count} open browsers will close.', count=browser_count),
            )
        vanishing_text: str = self._generate_vanishing_text()
        if vanishing_text:
            sentences.append(vanishing_text)
        run_count: int = self.state.ai.count_busy()
        if run_count:
            sentences.append(
                say(
                    'AI automation works on {count} runs. Quitting stops them.',
                    count=run_count,
                ),
            )
        import_text: str = self._generate_import_text()
        if import_text:
            sentences.append(import_text)
        warm_ups: list[WarmUpRun] = self.state.warm_up.list_busy_runs()
        if warm_ups:
            names: str = Formatter.names([run.profile_name for run in warm_ups])
            sentences.append(say(WARM_UPS_STOP_TEXT, names=names))

        return Formatter.sentences(sentences)

    def _show_closing(self, label: ui.label):
        """
        Show how many browsers a quit still waits for.
        """
        label.set_text(
            say(
                'Waiting for {count} browsers to save cookies and close.',
                count=self.state.count_open_browsers(),
            ),
        )

    def _show_quitting(self):
        """
        Show the browsers that a quit waits for in place of the page.
        """
        dialog: ui.dialog = ui.dialog().props('persistent')
        with dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Quitting')).classes('dialog-title')
            label: ui.label = ui.label()
            ui.timer(0.25, partial(self._show_closing, label))
        self._show_closing(label)
        dialog.open()

    async def _show_end(self):
        """
        Cover the page of every open tab with the last word of the app.
        """
        script: str = APP_END_SCRIPT.format(text=json.dumps(say(self.end_text)))
        for client in list(Client.instances.values()):
            client.run_javascript(script)
        # Trap: 'run_javascript()' only queues the script, the server has to live until it is sent.
        await asyncio.sleep(self.end_pause_s)

    async def _end_app(self, pause_s: float):
        """
        Close every browser, then end the app.
        """
        await asyncio.sleep(pause_s)
        self.state.save_forms()
        self.state.cancel_starts(self.store.profile_by_id)
        try:
            # Trap: a run whose browser closes ends as failed, and the next one of its queue starts.
            await self.state.warm_up.stop_all()
            await self.state.ai.stop_all()
            await self.state.manager.stop_all()

        finally:
            await self._show_end()
            app.shutdown()

    def _quit(self, pause_s: float = 0.0):
        """
        End the app while the page shows how many browsers are left.
        """
        if self.state.count_open_browsers():
            self._show_quitting()
        # Workaround: NiceGUI cancels a timer and what it waits for once it forgets a closed page.
        background_tasks.create(self._end_app(pause_s))

    def _confirm_quit(self):
        """
        Ask before the app stops every profile and quits.
        """
        ConfirmDialog.show(
            title=say('Quit?'),
            text=self._generate_running_text(),
            button_title=say('Quit'),
            on_confirm=self._quit,
            is_danger=False,
        )

    def _list_visible_ids(self) -> list[str]:
        """
        Return the profiles whose browsers have a window on the screen of the user.
        """
        profile_ids: list[str] = []
        for profile_id in self.store.profile_by_id:
            if self.state.warm_up.is_busy(profile_id):
                continue

            session: BrowserSession | None = self.state.manager.get_session(
                profile_id,
            )
            if session and not session.plan.headless and not session.display:
                profile_ids.append(profile_id)

        return profile_ids

    def _update_and_restart(self, dialog: ui.dialog, update_argv: list[str]):
        """
        Quit the app so that the updater installs the new version and starts the app again.
        """
        if self.state.installation.is_in_use():
            Toast.error(say(APP_IN_USE_TEXT, version=self.state.latest_version))
            return

        dialog.close()
        try:
            self.state.installation.start_update(
                update_argv=update_argv,
                version=self.state.latest_version,
                log_path=self.state.update_log_path,
                profile_ids=self._list_visible_ids(),
                page_address=self.shown_address,
            )

        except OSError as error:
            Toast.error(
                say(
                    'The update did not start: {reason}.',
                    reason=Formatter.save_error(error),
                ),
            )
            return

        Toast.show(say('Updating. The app opens again by itself.'))
        self.end_text = APP_UPDATES_TEXT
        self._quit(pause_s=self.update_pause_s)

    def _show_update(self):
        """
        Show the new version with its changes and the command that installs it.
        """
        version: str = self.state.latest_version
        update_argv: list[str] | None = self.state.installation.determine_update_argv()
        can_update: bool = self.state.is_local and update_argv is not None
        running_text: str = self._generate_running_text()
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog update'):
            ui.label(say('Update to {version}', version=version)).classes('dialog-title')
            ChangelogView(state=self.state, after=__version__).render()
            if can_update:
                ui.label(say('The app quits, runs this command and opens again.'))
            else:
                ui.label(say('Quit the app, then run this command.'))
            CodeBlock.add(self.state.installation.update_command, language='bash')
            if self.state.installation.arm_package:
                ui.label(
                    say(
                        'The app runs on a Python for Intel and gets one for Apple silicon. '
                        'The app and its browsers then start faster.',
                    ),
                )
            if can_update and running_text:
                again_text: str = say(
                    'Profiles with a window start again after the update.',
                )
                ui.label(Formatter.sentences([running_text, again_text]))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.close(dialog.close)
                if can_update:
                    Buttons.primary(
                        say('Update and restart'),
                        on_click=partial(
                            self._update_and_restart,
                            dialog,
                            update_argv,
                        ),
                    )
        dialog.on('hide', dialog.delete)
        dialog.open()

    def _show_update_result(self):
        """
        Say once that the app has a new version, or why the update did not install.
        """
        version: str | None = self.state.updated_to
        self.state.updated_to = None
        if not version:
            return

        if self.state.installation.is_newer(version):
            if self.state.installation.is_in_use():
                Toast.error(say(APP_IN_USE_TEXT, version=version))
                return

            Toast.error(
                say(
                    'Version {version} did not install, the app is still {old_version}. Wait a '
                    'few minutes and press Update to {version} on the left again. If that does '
                    'not help, quit the app and run this in a terminal: {command}. The output of '
                    'the update is in {path}.',
                    version=version,
                    old_version=__version__,
                    command=self.state.installation.update_command,
                    path=self.state.update_log_path,
                ),
            )
            return

        self.store.forget_update()
        Toast.show_button(
            text=say('Updated to {version}.', version=__version__),
            button_title=say(CHANGELOG_BUTTON_TITLE),
            on_click=self.changelog_dialog.show,
        )
        if self.state.list_old_logs():
            Toast.show_button(
                text=say(OLD_LOGS_TEXT),
                button_title=say(DELETE_LOGS_TITLE),
                on_click=self.logs_page.ask_delete,
            )

    def _show_newer_version(self):
        """
        Say once that a newer version of the app has opened the data folder.
        """
        version: str | None = self.state.newer_version
        self.state.newer_version = None
        if version:
            Toast.error(
                say(
                    'Version {version} has opened this data folder, this app is {old_version}. '
                    'Update the app: it ignores settings that it does not know.',
                    version=version,
                    old_version=__version__,
                ),
            )

    def _show_broken_files(self):
        """
        Say once which files of the data folder did not load.
        """
        names: list[str] = sorted(
            path.relative_to(self.store.data_path).as_posix()
            for path in self.store.broken_paths
        )
        self.store.broken_paths.clear()
        if names:
            Toast.error(say(BROKEN_FILES_TEXT, names=Formatter.names(names)))

    def _reopen_profiles(self):
        """
        Start the profiles that the update closed.
        """
        profile_ids: list[str] = [
            profile_id
            for profile_id in self.state.reopen_ids
            if profile_id in self.store.profile_by_id
        ]
        self.state.reopen_ids = []
        if profile_ids:
            background_tasks.create(
                ProfileStarter(
                    state=self.state,
                    show_failed=self.show_failed,
                ).start_many(profile_ids),
                context=ui.context.client,
            )

    def _show_theme(self):
        """
        Show the saved theme, another tab can have changed it.
        """
        theme: GuiTheme = self.store.settings.theme
        self.dark.set_value(DARK_MODE_BY_THEME[theme])

    @staticmethod
    def _generate_address(place: PagePlace) -> str:
        """
        Generate the address that opens a place: './?page=tasks&tab=results'.
        """
        parameters: dict[str, str] = {
            name: value
            for name, value in place.items()
            if value and value != USUAL_PLACE.get(name)
        }
        token: str | None = ui.context.client.request.query_params.get('token')
        if token:
            parameters['token'] = token

        return f'./?{urlencode(parameters)}' if parameters else './'

    def _read_address(self) -> str:
        """
        Return the address that opens the page again as it is now.
        """
        place: PagePlace = PagePlace(page=self.panels.value)
        page_address: str = self._generate_address(place)
        if self.panels.value not in self.view_by_page:
            return page_address

        address: str = self._generate_address(
            place | self.view_by_page[self.panels.value].read_place(),
        )
        # Trap: uvicorn answers '400 Bad Request' to an address of 64 KB.
        if len(address) > self.address_limit:
            return page_address

        return address

    def _keep_place(self):
        """
        Write what the page shows into the address of its tab once it stays the same.
        """
        # Chrome adds each new address to its history, also one of 'history.replaceState()'.
        address: str = self._read_address()
        if address == self.seen_address and address != self.shown_address:
            ui.navigate.history.replace(address)
            self.shown_address = address
        self.seen_address = address

    def _show_runs(self, asking_count: int):
        """
        Show how many runs of the AI need the person, or how many work when none does.
        """
        running_count: int = self.state.ai.count_running()
        titles: list[str] = []
        if running_count:
            titles.append(say('{count} running', count=running_count))
        if asking_count:
            waiting: str = say('What waits for you')
            titles.append(f'{waiting}: {asking_count}')
        title: str = ' · '.join(titles)
        if title == self.tasks_label.props.get('title', ''):
            return

        self.tasks_label.props['title'] = title
        self.tasks_label.set_text(str(asking_count or running_count) if titles else '')
        self.tasks_label.classes(
            add='warn' if asking_count else 'run',
            remove='run' if asking_count else 'warn',
        )

    def _show_state(self):
        """
        Show the theme, the running profiles, the runs that need the person and the new version.
        """
        self._show_theme()
        running_count: int = self._count_running()
        running_text: str = str(running_count) if running_count else ''
        if running_text != self.running_label.text:
            self.running_label.props['title'] = say('{count} running', count=running_count)
            self.running_label.set_text(running_text)
        asking_count: int = self.run_news.count()
        self._show_runs(asking_count)
        if asking_count != self.shown_asking_count:
            self.shown_asking_count = asking_count
            ui.page_title(f'({asking_count}) {BRAND_NAME}' if asking_count else BRAND_NAME)
        self.run_news.show()
        self.warm_up_news.show()
        self.handover_bar.show()
        self.update_item.set_visibility(bool(self.state.latest_version))
        self.update_item.show_title(
            say('Update to {version}', version=self.state.latest_version),
        )
        self._keep_place()

    @staticmethod
    def _mark(
        item_by_name: dict[str, SideItem | BrandItem],
        open_name: str,
    ):
        """
        Mark the item of the page on the screen.
        """
        for name, item in item_by_name.items():
            if name == open_name:
                item.classes(add='active').props['aria-current'] = 'page'
            else:
                item.classes(remove='active').props.pop('aria-current', None)
            item.update()

    def _mark_tab(self, tab: str):
        """
        Mark the page of AI automation that is on the screen.
        """
        self._mark(item_by_name=self.item_by_tab, open_name=tab)

    def _open_page(self, page: str):
        """
        Show a page and mark it in the navigation.
        """
        self.panels.set_value(page)
        if page == 'settings':
            self.settings_page.ai_settings.show_sources()
        if page == 'logins':
            background_tasks.create(self.logins_page.show_opened())
        if page == 'extensions':
            self.extensions_page.show_rows()
        if page == 'tasks':
            background_tasks.create(self.tasks_page.show_opened())
        for item in self.item_by_tab.values():
            item.set_visibility(page == 'tasks')
        self._mark(item_by_name=self.item_by_page, open_name=page)

    def _press_page(self, page: str):
        """
        Show a page from the navigation, its list and not the profile that was open over it.
        """
        self._open_page(page)
        view: LoginsPage | TablePage | TasksPage | None = (
            self.view_by_page.get(page)
        )
        if isinstance(view, ProfilesPage | ProxiesPage):
            view.editor.show_list()

    def _open_proxy_list(self):
        """
        Open the Proxies page with the field for a list of proxies.
        """
        self._open_page('proxies')
        self.proxies_page.open_add_dialog()

    def _choose_theme(self, theme: GuiTheme):
        """
        Take a theme and remember it.
        """
        self.store.update_settings({'theme': theme})
        self._show_theme()

    def _add_brand_menu(self):
        """
        Add the name of the app with the help, the logs and the quit under it.
        """
        self.item_by_page['logs'] = BrandItem()
        with self.item_by_page['logs'], ui.menu() as self.brand_menu:
            ui.menu_item(
                say(CHANGELOG_BUTTON_TITLE),
                on_click=self.changelog_dialog.show,
            )
            for title, url in HELP_LINKS:
                # Trap: the app window on macOS opens a link that is clicked, never
                # 'window.open()'.
                link_item: ui.menu_item = ui.menu_item(say(title))
                link_item.props['href'] = url
                link_item.props['target'] = '_blank'
            ui.menu_item(
                say(REPORT_BUTTON_TITLE),
                on_click=self.report_dialog.show,
            )
            ui.menu_item(say('Logs'), on_click=partial(self._open_page, 'logs'))
            if self.state.is_local:
                ui.separator()
                ui.menu_item(say('Quit'), on_click=self._confirm_quit)

    def _add_page_items(self):
        """
        Add the pages of the app, the ones of AI automation under it.
        """
        pages: list[tuple[str, str, str]] = [
            ('profiles', say('Profiles'), 'group'),
            ('proxies', say('Proxies'), 'dns'),
            ('logins', say('Logins'), 'key'),
            ('extensions', say('Extensions'), 'extension'),
            ('tasks', say('AI automation'), 'smart_toy'),
        ]
        for name, title, icon in pages:
            self.item_by_page[name] = SideItem(
                title=title,
                icon=icon,
                on_click=partial(self._press_page, name),
            )
        for tab, title in say_titles(AUTOMATION_TAB_TITLES).items():
            self.item_by_tab[tab] = SideItem(
                title=title,
                icon=None,
                on_click=partial(self.tasks_page.open_tab, tab),
            )
        with self.item_by_page['profiles']:
            self.running_label = ui.label().classes('side-count')
        with self.item_by_page['tasks']:
            self.tasks_label = ui.label().classes('side-count')

    def _add_sidebar(self):
        """
        Add the navigation with the update, the search and the settings.
        """
        self.dark = ui.dark_mode(DARK_MODE_BY_THEME[self.store.settings.theme])
        is_mac: bool = 'Mac' in ui.context.client.request.headers.get('user-agent', '')
        with ui.element('nav').classes('side'):
            self._add_brand_menu()
            self._add_page_items()
            ui.element('div').classes('space')
            self.update_item = SideItem(
                title=say('Update'),
                icon='download',
                on_click=self._show_update,
            )
            self.update_item.classes('side-update')
            with SideItem(
                title=say('Find'),
                icon='search',
                on_click=lambda: self.palette.toggle(),
            ):
                ui.label('⌘K' if is_mac else say('Ctrl+K')).classes('side-count side-keys')
            with SideItem(
                title=say('AI agents'),
                icon='cable',
                on_click=self.agents_dialog.show,
            ):
                ui.label('MCP').classes('side-count side-keys')
            self.item_by_page['settings'] = SideItem(
                title=say('Settings'),
                icon='settings',
                on_click=partial(self._open_page, 'settings'),
            )

    def _open_run(self, run: AiRun):
        """
        Show a run of the AI from its profile.
        """
        self._open_page('tasks')
        self.tasks_page.show_run(run)

    def _open_new_task(self, profile_ids: list[str]):
        """
        Show the form of a new task of the AI with profiles picked in the table.
        """
        self._open_page('tasks')
        self.tasks_page.show_new_for(profile_ids)

    def _open_logins(self, profile_id: str):
        """
        Show the accounts that a profile may use.
        """
        self._open_page('logins')
        self.logins_page.open_for(profile_id)

    def _show_setting(self, name: str):
        """
        Show a part of the settings: 'webhook'.
        """
        self._open_page('settings')
        self.settings_page.show_part(name)

    def _add_pages(self):
        """
        Add the pages, one shown at a time.
        """
        profiles_page: ProfilesPage = ProfilesPage(
            state=self.state,
            open_proxies=self._open_proxy_list,
            connect_script=self.connect_dialog.show,
            open_run=self._open_run,
            open_new_task=self._open_new_task,
            open_logins=self._open_logins,
            open_agent_connection=self.agents_dialog.show,
            open_profiles=partial(self._open_page, 'profiles'),
            check_proxies=lambda ids: self.proxies_page.check_proxies(ids),
            check_quietly=lambda ids: self.proxies_page.check_quietly(ids),
        )
        self.show_failed = profiles_page.show_failed
        self.proxies_page = ProxiesPage(
            state=self.state,
            open_profiles=partial(self._open_page, 'profiles'),
            run_action=profiles_page.run_action,
            open_run=self._open_run,
        )
        self.view_by_page = {
            'profiles': profiles_page,
            'proxies': self.proxies_page,
            'logins': self.logins_page,
            'tasks': self.tasks_page,
        }
        with ui.element('main').classes('main'):
            self.handover_bar.render()
            self.panels = ui.tab_panels(value='profiles', animated=False, keep_alive=True)
        with self.panels:
            with ui.tab_panel('profiles').props('tabindex=-1'):
                profiles_page.render()
            with ui.tab_panel('proxies').props('tabindex=-1'):
                self.proxies_page.render()
            with ui.tab_panel('logins').props('tabindex=-1'):
                self.logins_page.render()
            with ui.tab_panel('extensions').props('tabindex=-1'):
                self.extensions_page.render()
            with ui.tab_panel('tasks').props('tabindex=-1'):
                self.tasks_page.render()
            with ui.tab_panel('settings').props('tabindex=-1'):
                self.settings_page.render()
            with ui.tab_panel('logs').props('tabindex=-1'):
                self.logs_page.render()
        self.palette = CommandPalette(
            recent=RecentCommands(self.store.data_path),
            list_commands=CommandBook(
                state=self.state,
                profiles_page=profiles_page,
                proxies_page=self.proxies_page,
                logins_page=self.logins_page,
                extensions_page=self.extensions_page,
                tasks_page=self.tasks_page,
                open_page=self._open_page,
                menu=SideMenu(
                    open_help=self.brand_menu.open,
                    show_news=self.changelog_dialog.show,
                    show_report=self.report_dialog.show,
                    show_setting=self._show_setting,
                    show_agents=self.agents_dialog.show,
                    choose_theme=self._choose_theme,
                    quit_app=(
                        self._confirm_quit
                        if self.state.is_local
                        else None
                    ),
                ),
            ).list_commands,
        )
        self.palette.render()

    def _open_place(self):
        """
        Show the place that the address of the tab names.
        """
        place: PagePlace = PagePlace(**ui.context.client.request.query_params)
        page: str = place.get('page', 'profiles')
        if page not in self.item_by_page:
            page = 'profiles'
        self._open_page(page)
        if page in self.view_by_page:
            self.view_by_page[page].open_place(place)
        self.seen_address = self.shown_address = self._read_address()

    @staticmethod
    def _forget_page():
        """
        Delete a page whose tab is closed or loads again.
        """
        ui.context.client.delete()

    def _open_notice(self, event: GenericEventArguments):
        """
        Show the page of a message that the person has clicked, with its run if it has one.
        """
        self._open_page(event.args['page'])
        run: AiRun | None = self.state.ai.run_by_id.get(event.args['run_id'])
        if run:
            self.tasks_page.open_start(run)

    @staticmethod
    async def _show_system_notice(event: GenericEventArguments):
        """
        Show a message with the means of the system.
        """
        await SystemNotice.show(title=event.args['title'], text=event.args['text'])

    @staticmethod
    def _report_copy(event: GenericEventArguments):
        """
        Show whether the copy script of the page put the text on the clipboard.
        """
        if not event.args['ok']:
            Toast.error(say('The copy failed. Select the text and press Ctrl+C.'))
            return

        Toast.show(event.args['note'])

    @staticmethod
    def _show_error(error: Exception):
        """
        Say why a press did nothing when the disk or another tab has stopped it.
        """
        if isinstance(error, OSError) and error.errno in DISK_ERROR_CODES:
            Toast.error(
                say('This did not work. {reason}.', reason=Formatter.save_error(error)),
            )
        elif isinstance(error, ProfileNotFoundError):
            Toast.error(say('This profile is deleted already.'))
        elif isinstance(error, ProxyNotFoundError):
            Toast.error(say('This proxy is deleted already.'))

    def render(self):
        """
        Add the whole layout to the page.
        """
        ui.colors(
            primary=LIGHT_ACCENT_COLOR,
            positive=LIGHT_OK_COLOR,
            negative=LIGHT_BAD_COLOR,
            warning=LIGHT_WARN_COLOR,
            dark=DARK_SURFACE_COLOR,
            dark_page=DARK_SIDE_COLOR,
        )
        ui.add_css(START_CSS_BY_THEME[self.store.settings.theme])
        ui.page_title(BRAND_NAME)
        ui.on_exception(self._show_error)
        ui.on('clipboard', self._report_copy)
        ui.on('copy_code', self.code_desk.copy)
        ui.on('open_notice', self._open_notice)
        ui.on('system_notice', self._show_system_notice)
        ui.on('page_closed', self._forget_page)
        ui.on('toggle_palette', lambda: self.palette.toggle())
        ui.add_body_html(say_template(COPY_SCRIPT))
        ui.add_body_html(say_template(NOTICE_SCRIPT))
        self.state.column_book.render()
        with ui.element('div').classes('shell'):
            self._add_sidebar()
            self._add_pages()
        self._open_place()
        self._show_state()
        PageTimers()
        ui.timer(REFRESH_INTERVAL_S, self._show_state)
        # A timer runs only once a browser has connected to the page: 'curl /' is no reader.
        # Trap: a page that is closed takes its timers along, and the news of the update can be the
        # last thing that somebody reads there.
        if self.state.reopen_ids:
            ui.timer(0.1, self._reopen_profiles, once=True)
        if self.state.updated_to:
            ui.timer(0.1, self._show_update_result, once=True)
        if self.state.newer_version:
            ui.timer(0.1, self._show_newer_version, once=True)
        if self.store.broken_paths:
            ui.timer(0.1, self._show_broken_files, once=True)


class GuiServer:
    """
    NiceGUI app with the local API on one port.
    """

    def __init__(self, manager: ProfileManager):
        self.manager: ProfileManager = manager
        self.state: GuiState = GuiState(manager)
        self.api_port: int = manager.store.settings.gui_port
        self.api_token: str | None = None
        self.update_interval_s: float = 60 * 60 * 4  # 4 hours
        self.extension_interval_s: float = 60 * 10  # 10 minutes
        self.folder_interval_s: float = 2.0
        self.dead_proxy_interval_s: float = 30.0

    def _render_index(self):
        """
        Render the GUI for a new browser tab.
        """
        client: Client = ui.context.client
        # 'curl /' accepts no language: the open tabs go on in theirs.
        accepted: str | None = client.request.headers.get('accept-language')
        code: str = self.manager.store.settings.language
        if code not in LANGUAGE.title_by_code and accepted:
            code = LANGUAGE.find_code(accepted)
        if code:
            LANGUAGE.choose(code)
        code = LANGUAGE.catalog.code
        client.page.language = QUASAR_LANGUAGE_BY_CODE.get(code, code)
        GuiShell(
            state=self.state,
            api_port=self.api_port,
            api_token=self.api_token,
        ).render()

    async def _update_abs(self):
        """
        Remember the newest release of abs and download it when it replaces a downloaded build.
        """
        release: AbsRelease | None = await self.state.abs_installation.fetch_latest_release()
        self.state.remember_abs_release(release)
        if not self.state.abs_update_version or self.state.is_abs_installing:
            return

        build: AbsBuild = await self.state.install_abs_release(release)
        logger.info('New build of ABS installed', version=build.version)

    async def update_worker(self):
        """
        Ask PyPI and GitHub for a new version of the app and download a new build of abs.
        """
        while True:
            if self.manager.store.settings.check_updates:
                try:
                    await self.state.check_version()

                except (aiohttp.ClientError, TimeoutError) as error:
                    logger.warning('Failed to check for a new version', error=str(error))

                try:
                    await self._update_abs()

                except (AbsInstallError, OSError) as error:
                    logger.warning('Failed to update ABS', error=str(error))

            await asyncio.sleep(self.update_interval_s)

    async def extension_worker(self):
        """
        Ask the store for new versions of the extensions once a day, install them between starts.
        """
        updater: ExtensionUpdater = self.manager.extension_updater
        await asyncio.to_thread(updater.catalog.return_lost)
        while True:
            try:
                if await asyncio.to_thread(updater.install_ready):
                    self.state.mark_changed()
                is_due: bool = await asyncio.to_thread(updater.is_due)
                if self.manager.store.settings.check_updates and is_due:
                    await updater.check()
                    await asyncio.to_thread(updater.install_ready)
                    self.state.mark_changed()

            except ExtensionFormatError as error:
                logger.warning('New versions of extensions not found', error=str(error))

            except Exception:
                logger.exception('Extensions not updated')

            await asyncio.sleep(self.extension_interval_s)

    async def folder_worker(self):
        """
        Show what scripts and commands change in the data folder while the app is open.
        """
        while True:
            try:
                if await self.manager.take_outside_changes():
                    self.state.mark_changed()
                self.state.ai.stop_deleted()

            except OSError as error:
                # The drive of a file server is not there now, the next look comes in two seconds.
                logger.debug('Data folder not read', error=str(error))

            except Exception:
                logger.exception('Failed to read the data folder again')

            await asyncio.sleep(self.folder_interval_s)

    async def _check_dead_proxy(self, proxy_id: str):
        """
        Ask a proxy of an open profile again, its row tells that pages load once it answers.
        """
        try:
            await self.manager.check_proxy(proxy_id=proxy_id, is_watched=False)

        except ProxyNotFoundError:
            return

        except Exception:
            logger.exception('Failed to check a proxy again', proxy_id=proxy_id)
            return

        self.state.mark_changed()

    async def dead_proxy_worker(self):
        """
        Ask the proxies of open profiles again until they answer.
        """
        while True:
            await asyncio.sleep(self.dead_proxy_interval_s)
            await asyncio.gather(
                *map(self._check_dead_proxy, self.state.list_dead_proxies()),
            )

    @staticmethod
    def _set_default_props():
        """
        Give every field of the app one look.
        """
        for field_class in (ui.input, ui.number, ui.textarea, ui.input_chips):
            field_class.default_props('outlined dense hide-bottom-space')
        ui.select.default_props(
            'outlined dense options-dense hide-bottom-space dropdown-icon=sym_o_expand_more '
            'clear-icon=sym_o_close popup-content-class=select-popup',
        )
        # Trap: QImg lets a new picture fade in from nothing: '.q-img__image--with-transition'.
        ui.image.default_props('no-transition no-spinner')

    def _is_dark(self) -> bool:
        """
        Check if the app opens in the dark theme, its own or the one of the system.
        """
        theme: GuiTheme = self.manager.store.settings.theme
        if theme is not GuiTheme.SYSTEM:
            return theme is GuiTheme.DARK

        if sys.platform == 'darwin':
            # 'defaults' prints 'Dark' or fails: the light theme has no 'AppleInterfaceStyle'.
            completed: subprocess.CompletedProcess = subprocess.run(
                ['/usr/bin/defaults', 'read', '-g', 'AppleInterfaceStyle'],
                capture_output=True,
                check=False,
            )

            return completed.returncode == 0

        if os.name != 'nt':
            return False

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                WINDOWS_THEME_KEY,
            ) as theme_key:
                return winreg.QueryValueEx(theme_key, 'AppsUseLightTheme')[0] == 0

        except OSError:
            # A Windows whose colors nobody has changed has no 'AppsUseLightTheme'.
            return False

    def _choose_mac_language(self):
        """
        Speak the language that the page of the app window on macOS is going to ask for.
        """
        code: str = self.manager.store.settings.language
        if code not in LANGUAGE.title_by_code:
            # 'defaults' prints '("de-DE", "en-US")', the window asks for the first one.
            completed: subprocess.CompletedProcess = subprocess.run(
                ['/usr/bin/defaults', 'read', '-g', 'AppleLanguages'],
                capture_output=True,
                text=True,
                check=False,
            )
            codes: list[str] = re.findall(r'[\w-]+', completed.stdout)
            code = LANGUAGE.find_code(codes[0]) if codes else 'en'
        LANGUAGE.choose(code)

    def _generate_mac_titles(self) -> dict[str, str]:
        """
        Generate the menu of the app window on macOS in the language of the window.
        """
        text_by_name: dict[str, str] = {
            name: say(text)
            for name, text in MAC_MENU_TEXT_BY_NAME.items()
        }
        app.native.start_args['localization'] = text_by_name

        return {
            action: text_by_name[name]
            for action, name in MAC_MENU_NAME_BY_ACTION.items()
        }

    def _place_window(self):
        """
        Open the app window where it was and let its process remember the next place.
        """
        window: AppWindow = AppWindow(self.manager.store.data_path)
        title_by_action: dict[str, str] = {}
        if sys.platform == 'darwin':
            self._choose_mac_language()
            title_by_action = self._generate_mac_titles()
        app.native.window_args.update(window.generate_args())
        app.native.start_args.update(
            func=follow_window,
            args=(str(window.path), title_by_action),
        )

    def is_port_busy(self) -> bool:
        """
        Check if a program on this computer listens on the port of the GUI already.
        """
        with socket.socket() as probe:
            probe.settimeout(1.0)

            return probe.connect_ex(('127.0.0.1', self.api_port)) == 0

    @staticmethod
    def cut_parameters(record: logging.LogRecord) -> bool:
        """
        Cut the parameters, with a token or a proxy login, from an address that NiceGUI logs.
        """
        record.msg = re.sub(r'(https?://[^\s?]+)\?\S*', r'\1', record.getMessage())
        record.args = ()

        return True

    @staticmethod
    def _close_window():
        """
        End the process of the window.
        """
        # Workaround: uvicorn repeats SIGTERM for itself, and Python ends without its children then.
        for process in multiprocessing.active_children():
            process.terminate()

    def run(
        self,
        host: str,
        port: int | None,
        native: bool,
        show: bool,
        token: str | None,
    ):
        """
        Serve the GUI and the API until stopped.
        """
        self.api_token = token
        self.api_port = port or self.api_port
        self.state.is_local = host in LOCAL_HOSTS
        # The tab that started the update reloads by itself once the app is back.
        self.state.updated_to = os.environ.pop(UPDATED_TO_ENV, None)
        show = show and not self.state.updated_to
        reopen_ids: str | None = os.environ.pop(REOPEN_ENV, None)
        if reopen_ids:
            self.state.reopen_ids = reopen_ids.split(',')
        page_address: str = os.environ.pop(PAGE_ENV, '')
        if self.manager.store.is_updated():
            self.state.updated_to = self.state.updated_to or __version__
            self.state.installation.refresh_app_bundle()
        self.state.newer_version = self.manager.store.find_newer_version()
        address: str = f'http://{host}:{self.api_port}'
        if self.is_port_busy():
            logger.error(
                'Port is busy: the app runs there already, or start it with --port',
                address=address,
            )
            if show or native:
                webbrowser.open(f'http://127.0.0.1:{self.api_port}')
            raise SystemExit(1)

        # 'http://127.0.0.1:8188/cpd?proxy=http://user:pass@… not found' for a wrong path.
        logging.getLogger('nicegui').addFilter(self.cut_parameters)
        api: LocalApi = LocalApi(
            manager=self.manager,
            ai=self.state.ai,
            warm_up=self.state.warm_up,
        )
        api.register(app=app, token=token)
        app.add_middleware(ChangeMarker, on_change=self.state.mark_changed)
        RunPictures(self.state.ai).register(app)
        LivePictures(self.state).register(app)
        self.state.screens.register(app)
        app.on_shutdown(self.state.save_forms)
        app.on_shutdown(
            lambda: self.state.cancel_starts(self.manager.store.profile_by_id),
        )
        app.on_shutdown(self.state.warm_up.stop_all)
        app.on_shutdown(self.state.ai.stop_all)
        app.on_shutdown(self.manager.stop_all)
        app.on_shutdown(self._close_window)
        app.on_startup(self.update_worker)
        app.on_startup(self.extension_worker)
        app.on_startup(self.folder_worker)
        app.on_startup(self.dead_proxy_worker)
        app.on_startup(self.manager.throwaway_worker)
        app.on_startup(self.manager.trash_worker)
        app.on_startup(self.state.ai.left_numbers_worker)
        app.on_startup(self.state.ai.trash_worker)
        app.on_startup(self.state.planner.start_worker)
        webhook: RunWebhook = RunWebhook(self.state)
        app.on_startup(webhook.look_worker)
        app.on_startup(webhook.send_worker)
        app.on_startup(self.state.warm_up_planner.start_worker)
        app.on_startup(
            partial(asyncio.to_thread, self.manager.leftovers.delete_all),
        )
        self._set_default_props()
        ui.add_css(Path(__file__).with_name('theme.css'), shared=True)
        ui.add_css(Path(__file__).with_name('tables.css'), shared=True)
        ui.add_css(Path(__file__).with_name('tasks.css'), shared=True)
        ui.add_css(Path(__file__).with_name('task_form.css'), shared=True)
        ui.add_css(Path(__file__).with_name('live_screen.css'), shared=True)
        ui.add_css(Path(__file__).with_name('run_page.css'), shared=True)
        ui.add_css(Path(__file__).with_name('profile_page.css'), shared=True)
        ui.add_body_html(SHORTCUTS_SCRIPT, shared=True)
        ui.add_body_html(LIVE_PICTURES_SCRIPT, shared=True)
        LiveScreen.add_script()
        ui.add_body_html(PALETTE_SCRIPT, shared=True)
        ui.add_body_html(DOUBLE_CLICK_SCRIPT, shared=True)
        ui.add_body_html(CODE_SCRIPT, shared=True)
        ui.add_body_html(KEEP_TYPED_SCRIPT, shared=True)
        ui.add_body_html(PAGE_CLOSED_SCRIPT, shared=True)
        ui.add_body_html(CONNECTION_LOST_SCRIPT, shared=True)
        ui.add_body_html(HEADER_FIT_SCRIPT, shared=True)
        ui.add_body_html(SCROLLBAR_SCRIPT, shared=True)
        ui.add_body_html(TAG_ROW_SCRIPT, shared=True)
        ui.add_body_html(ROW_MENU_SCRIPT, shared=True)
        # A window that is minimized for 5 minutes sleeps on macOS, a tab in the background in
        # Chrome: the page answers again days later and goes on as it was.
        ui.page('/', reconnect_timeout=60 * 60 * 24 * 7)(self._render_index)  # 7 days
        logger.info(
            'GUI started',
            address=address,
            data_path=str(self.manager.store.data_path),
        )
        # Workaround: the window of pywebview drops every file that a page saves.
        app.native.settings['ALLOW_DOWNLOADS'] = True
        # Workaround: pywebview turns the selection of text off: 'body {user-select: none}'.
        app.native.window_args['text_select'] = True
        if page_address:
            app.native.window_args['url'] = urljoin(address, page_address)
        if native and self._is_dark():
            # Trap: pywebview gives a window '#FFFFFF', it shows before the page and at a new size.
            app.native.window_args['background_color'] = DARK_SIDE_COLOR
        favicon_path: Path = Path(__file__).with_name('favicon.svg')
        if native and sys.platform == 'win32':
            # Workaround: a window takes no .svg: 'Could not set native window icon'.
            favicon_path = ICONS_PATH / 'antidetect.ico'
        if native:
            self._place_window()

        ui.run(
            host=host,
            port=self.api_port,
            title=BRAND_NAME,
            favicon=favicon_path,
            native=native,
            window_size=NATIVE_WINDOW_SIZE if native else None,
            show=show,
            reload=False,
            dark=None,
            show_welcome_message=True,
            # A no-cors fetch of a foreign site succeeds with any answer, also with a 403, and fails
            # on a closed port. With the header the browser fails it here too.
            headers=[('Cross-Origin-Resource-Policy', 'same-site')],
            # Chrome takes a CDP message of 100 MB, uvicorn stops at 16: a file that a script gives
            # to a page from its memory goes in one message.
            ws_max_size=100 * 1024 * 1024,
            # Workaround: with its usual 3 s NiceGUI forgets a page that is silent for 5 s, as in
            # the start of many profiles, and the page loads itself again without the open editor.
            reconnect_timeout=30.0,
            # Without a limit an API client that waits for a profile keeps the app from its end.
            timeout_graceful_shutdown=5,
        )
