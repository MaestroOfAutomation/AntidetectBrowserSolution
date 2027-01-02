from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.structures import AiTask
from antidetect.gui.constants import (
    ARRANGE_WINDOWS_NOTE,
    ASKED_EVENTS,
    AUTOMATION_TAB_TITLES,
    CHANGELOG_TITLE,
    NEVER_OWN_IP_TITLE,
    PALETTE_THEMES,
    PALETTE_WORDS,
    REPORT_TITLE,
)
from antidetect.gui.extension_page import ExtensionsPage
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_titles
from antidetect.gui.logins import LoginsPage
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxies import ProxiesPage
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.structures import (
    Command,
    PagePlace,
    SideMenu,
    WindowLayout,
)
from antidetect.gui.tasks import TasksPage
from antidetect.gui.widgets import ConfirmDialog
from antidetect.launcher import BrowserSession
from antidetect.login_vault import VAULT_ERRORS
from antidetect.profile_color import ProfileColors
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    Extension,
    Profile,
    ProxyEntry,
    SiteLogin,
)


class CommandBook:
    """
    Everything that the palette can do, found by the words that people use for it.
    """

    def __init__(
        self,
        state: GuiState,
        profiles_page: ProfilesPage,
        proxies_page: ProxiesPage,
        logins_page: LoginsPage,
        extensions_page: ExtensionsPage,
        tasks_page: TasksPage,
        open_page: Callable[[str], None],
        menu: SideMenu,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.profiles_page: ProfilesPage = profiles_page
        self.proxies_page: ProxiesPage = proxies_page
        self.logins_page: LoginsPage = logins_page
        self.extensions_page: ExtensionsPage = extensions_page
        self.tasks_page: TasksPage = tasks_page
        self.open_page: Callable[[str], None] = open_page
        self.menu: SideMenu = menu
        self.formatter: Formatter = Formatter()
        self.page_bonus: float = 1.3
        self.window_bonus: float = 1.2
        self.main_bonus: float = 0.5

    @property
    def can_arrange(self) -> bool:
        """
        Check if there are windows to put next to each other.
        """
        return len(self.profiles_page.wall.windows.list_sessions()) > 1

    def _run_on_profiles(self, action: Callable[[], object]) -> object:
        """
        Show the page of the profiles and do something there.
        """
        self.open_page('profiles')

        return action()

    def _run_on_tasks(self, action: Callable[[], object]):
        """
        Show the page of the tasks and do something there.
        """
        self.open_page('tasks')
        self.tasks_page.open_tab('tasks')
        action()

    def _open_proxy(self, address: str):
        """
        Show a proxy in the table.
        """
        self.open_page('proxies')
        self.proxies_page.clear_filters()
        self.proxies_page.search_input.set_value(address)

    def _add_proxies(self):
        """
        Show where a list of proxies goes, without a proxy the page itself asks for one.
        """
        self.open_page('proxies')
        self.proxies_page.open_add_dialog()

    def _add_login(self):
        """
        Show the empty form of an account on a site.
        """
        self.open_page('logins')
        self.logins_page.open_add_dialog()

    def _import_logins(self):
        """
        Show where a list of accounts goes.
        """
        self.open_page('logins')
        self.logins_page.open_import_dialog()

    def _set_recovery(self):
        """
        Ask for the password that opens the logins on another computer.
        """
        self.open_page('logins')
        self.logins_page.open_for('')
        self.logins_page.open_recovery()

    def _open_extension(self, extension: Extension):
        """
        Show where an extension of the library loads.
        """
        self.open_page('extensions')
        self.extensions_page.show_place(extension)

    def _sign_in(self, login: SiteLogin):
        """
        Ask for the profile that signs in with an account.
        """
        self.open_page('logins')
        self.logins_page.open_for('')
        self.logins_page.sign_in(login)

    async def _check_proxies(self):
        """
        Check every saved proxy.
        """
        self.open_page('proxies')
        await self.proxies_page.check_proxies(list(self.store.proxy_by_id))

    def _open_task(self, task_id: str):
        """
        Show a task of the AI with its last run.
        """
        self.open_page('tasks')
        self.tasks_page.open_place(PagePlace(tab='tasks', task_id=task_id))

    def _open_tasks_tab(self, tab: str):
        """
        Show a page of AI automation.
        """
        self.open_page('tasks')
        self.tasks_page.open_tab(tab)

    def _open_new_task(self):
        """
        Show the form of a new task of the AI.
        """
        self.open_page('tasks')
        self.tasks_page.show_form(self.tasks_page.form.generate_task())

    def _import_task(self):
        """
        Ask for the file of a task that another person has shared.
        """
        self.open_page('tasks')
        self.tasks_page.import_dialog.show()

    @staticmethod
    def _generate_words(name: str, extra: str = '') -> str:
        """
        Generate what a person may type for a command, in English and in the language of the window.
        """
        words: str = PALETTE_WORDS[name]

        return f'{words} {say(words)} {extra}'

    async def _ask_about(self, event_name: str, profile: Profile):
        """
        Ask before a change of a profile that the query of the palette has not named.
        """
        if event_name == 'delete':
            await self.profiles_page.confirm_delete(
                profile_ids=[profile.profile_id],
                is_question_due=True,
            )
            return

        name: str = profile.name
        texts_by_event: dict[str, tuple[str, str]] = {
            'stop': (say('Stop {name}?', name=name), say('Stop')),
            'restart': (say('Restart {name}?', name=name), say('Restart')),
            'renew_ip': (say('New IP for {name}?', name=name), say('New IP')),
        }
        title, button_title = texts_by_event[event_name]
        ConfirmDialog.show(
            title=title,
            text='',
            button_title=button_title,
            on_confirm=partial(
                self.profiles_page.run_action,
                event_name=event_name,
                profile_id=profile.profile_id,
            ),
            is_danger=False,
        )

    def _ask_to_stop_all(self, profiles: list[Profile]):
        """
        Ask before all running profiles stop.
        """
        ConfirmDialog.show(
            title=say('Stop all running profiles?'),
            text=Formatter.names([profile.name for profile in profiles]),
            button_title=say('Stop all'),
            on_confirm=partial(
                self.profiles_page.starter.stop_many,
                [profile.profile_id for profile in profiles],
            ),
            is_danger=False,
        )

    def _list_main_commands(self, profile: Profile) -> list[Command]:
        """
        Return how to start a closed profile, or how to show and stop a running one.
        """
        name: str = profile.name
        profile_id: str = profile.profile_id
        tags: str = ' '.join(profile.tags)
        color: str = ProfileColors().determine_hex(profile)
        if not self.profiles_page.wall.is_on_wall(profile):
            return [
                Command(
                    key=f'open:{profile_id}',
                    title=say('Start {name}', name=name),
                    icon='sym_o_play_arrow',
                    run=partial(self.profiles_page.starter.start, profile_id),
                    words=self._generate_words(name='open', extra=tags),
                    color=color,
                    bonus=self.main_bonus,
                ),
            ]

        return [
            Command(
                key=f'open:{profile_id}',
                title=say('Show {name}', name=name),
                icon='sym_o_open_in_new',
                run=partial(self.profiles_page.wall.look, profile_id),
                words=self._generate_words(name='show', extra=tags),
                color=color,
                bonus=self.main_bonus,
            ),
            Command(
                key=f'stop:{profile_id}',
                title=say('Stop {name}', name=name),
                icon='sym_o_stop',
                run=partial(self.profiles_page.starter.stop, profile_id),
                ask=partial(self._ask_about, event_name='stop', profile=profile),
                name=name,
                words=self._generate_words(name='stop', extra=tags),
                color=color,
            ),
        ]

    def _list_actions(self, profile: Profile) -> list[tuple[str, str, str]]:
        """
        Return the actions of the menu of a profile that it has now, each with a title and an icon.
        """
        name: str = profile.name
        is_running: bool = self.state.manager.is_running(profile.profile_id)
        actions: list[tuple[str, str, str]] = [
            ('edit', say('Settings of {name}', name=name), 'tune'),
            ('warm_up', say('Warm up {name}', name=name), 'travel_explore'),
            ('proxy', say('Change the proxy of {name}', name=name), 'dns'),
            ('ai_task', say('AI task in {name}', name=name), 'smart_toy'),
            ('cookies', say('Cookies of {name}', name=name), 'cookie'),
            ('check', say('Check {name}', name=name), 'fact_check'),
            ('history', say('History of {name}', name=name), 'history'),
            ('connect', say('Connect a script to {name}', name=name), 'terminal'),
            ('logins', say('Logins of {name}', name=name), 'key'),
            ('visits', say('Import browsing history into {name}', name=name), 'input'),
            ('export', say('Export {name} with its logins', name=name), 'ios_share'),
            ('clone', say('Clone {name}', name=name), 'content_copy'),
            ('template', say('Save {name} as a template', name=name), 'bookmark_add'),
            ('delete', say('Delete {name}', name=name), 'delete'),
        ]
        if profile.throwaway:
            actions.append(('keep', say('Keep {name}', name=name), 'keep'))
        if is_running:
            actions.append(('restart', say('Restart {name}', name=name), 'restart_alt'))
        elif self.profiles_page.can_start_headless(profile):
            actions.append((
                'start_headless',
                say('Start {name} without a window', name=name),
                'visibility_off',
            ))
        if profile.proxy_id in self.store.proxy_by_id:
            actions.append(('renew_ip', say('New IP for {name}', name=name), 'autorenew'))
        if profile.browser is BrowserKind.ABS:
            actions.append((
                'fingerprint',
                say('New fingerprint for {name}', name=name),
                'fingerprint',
            ))
        if self.store.has_saved_data(profile):
            actions.append((
                'reset',
                say('Reset browser data of {name}', name=name),
                'cleaning_services',
            ))

        return actions

    def _list_proxy_actions(self, profile: Profile) -> list[Command]:
        """
        Return what a profile does with its proxy besides a new IP.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        if not entry:
            return []

        rows: RowGenerator = self.profiles_page.rows
        copy_cells: dict[str, str] = rows.generate_copy_cells(
            self.store.parse_proxy(entry),
        )
        name: str = profile.name
        color: str = ProfileColors().determine_hex(profile)
        words: str = ' '.join([name, *profile.tags])
        commands: list[Command] = [
            Command(
                key=f'copy-proxy:{profile.profile_id}',
                title=say('Copy proxy'),
                icon='sym_o_content_copy',
                words=self._generate_words(name='proxy', extra=words),
                hint=name,
                color=color,
                copied_text=copy_cells['proxy_url'],
                copied_note=copy_cells['copy_note'],
            ),
        ]

        return commands

    def _list_profile_commands(self, profile: Profile) -> list[Command]:
        """
        Return what the palette can do with a profile.
        """
        profile_id: str = profile.profile_id
        tags: str = ' '.join(profile.tags)
        color: str = ProfileColors().determine_hex(profile)
        commands: list[Command] = self._list_main_commands(profile)
        commands += [
            Command(
                key=f'{action}:{profile_id}',
                title=title,
                icon=f'sym_o_{icon}',
                run=partial(
                    self._run_on_profiles,
                    partial(
                        self.profiles_page.run_action,
                        event_name=action,
                        profile_id=profile_id,
                    ),
                ),
                ask=partial(
                    self._run_on_profiles,
                    partial(
                        self._ask_about,
                        event_name=action,
                        profile=profile,
                    ),
                ) if action in ASKED_EVENTS else None,
                name=profile.name,
                words=self._generate_words(name=action, extra=tags),
                color=color,
            )
            for action, title, icon in self._list_actions(profile)
        ]
        commands += self._list_proxy_actions(profile)
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        if session and session.cdp_url:
            commands.append(Command(
                key=f'cdp:{profile_id}',
                title=say('Copy the CDP address of {name}', name=profile.name),
                icon='sym_o_content_copy',
                words=self._generate_words(name='cdp', extra=tags),
                color=color,
                copied_path=f'/cdp/{profile_id}',
            ))

        return commands

    @staticmethod
    def _generate_proxy_words(entry: ProxyEntry, address: str) -> str:
        """
        Generate the words of a proxy: 'fr.example:1080 shop FR Paris'.
        """
        parts: list[str] = [address, *entry.tags]
        if entry.check and entry.check.geo:
            geo = entry.check.geo
            parts += [geo.country_code, geo.city or '', geo.ip]

        return ' '.join(parts)

    def _list_proxy_commands(self) -> list[Command]:
        """
        Return a command for each proxy that shows it in the table.
        """
        commands: list[Command] = []
        for entry in self.store.list_proxies():
            address: str = self.formatter.address(self.store.parse_proxy(entry))
            commands.append(Command(
                key=f'address:{entry.proxy_id}',
                title=entry.label or address,
                icon='sym_o_dns',
                run=partial(self._open_proxy, address),
                words=f'proxy {self._generate_proxy_words(entry, address)}',
                hint=say('Proxy'),
            ))

        return commands

    def _generate_login_words(self, login: SiteLogin) -> str:
        """
        Generate the words of an account from its tags and the profiles that it belongs to.
        """
        names: list[str] = [
            self.store.profile_by_id[profile_id].name
            for profile_id in (*login.used_at_by_profile, *login.profile_ids)
            if profile_id in self.store.profile_by_id
        ]

        return ' '.join([*names, *login.tags])

    def _list_login_commands(self) -> list[Command]:
        """
        Return the recovery password with the codes and the sign-ins that somebody can open here.
        """
        commands: list[Command] = [Command(
            key='recovery',
            title=say('Recovery password'),
            icon='sym_o_lock_reset',
            run=self._set_recovery,
            words=self._generate_words('recovery'),
            hint=say('Logins'),
        )]
        try:
            logins: list[SiteLogin] = self.logins_page.book.list_logins()

        except VAULT_ERRORS:
            return commands

        for login in logins:
            title: str = Formatter.login_title(login)
            extra: str = self._generate_login_words(login)
            if login.two_factor:
                commands.append(Command(
                    key=f'code:{login.login_id}',
                    title=say('Copy the 2FA code of {login}', login=title),
                    icon='sym_o_password',
                    words=self._generate_words(name='code', extra=extra),
                    code_login_id=login.login_id,
                ))
            commands.append(Command(
                key=f'sign-in:{login.login_id}',
                title=say('Sign in as {login}', login=title),
                icon='sym_o_login',
                run=partial(self._sign_in, login),
                words=self._generate_words(name='sign-in', extra=extra),
            ))

        return commands

    def _list_extension_commands(self) -> list[Command]:
        """
        Return the extensions of the library.
        """
        return [
            Command(
                key=f'extension:{extension.name}',
                title=extension.title,
                icon='sym_o_extension',
                run=partial(self._open_extension, extension),
                words=self._generate_words('extension'),
                hint=say('Extensions'),
            )
            for extension in self.extensions_page.catalog.list_extensions()
        ]

    def _list_page_commands(self) -> list[Command]:
        """
        Return the pages of the window.
        """
        pages: list[tuple[str, str, str]] = [
            ('profiles', say('Profiles'), 'sym_o_group'),
            ('proxies', say('Proxies'), 'sym_o_dns'),
            ('logins', say('Logins'), 'sym_o_key'),
            ('extensions', say('Extensions'), 'sym_o_extension'),
            ('tasks', say('AI automation'), 'sym_o_smart_toy'),
            ('settings', say('Settings'), 'sym_o_settings'),
            ('logs', say('Logs'), 'sym_o_article'),
        ]
        commands: list[Command] = [
            Command(
                key=f'page:{page}',
                title=title,
                icon=icon,
                run=partial(self.open_page, page),
                words=self._generate_words(page),
                hint=say('Page'),
                bonus=self.page_bonus,
            )
            for page, title, icon in pages
        ]
        commands += [
            Command(
                key=f'page:tasks:{tab}',
                title=title,
                icon='sym_o_smart_toy',
                run=partial(self._open_tasks_tab, tab),
                words=say('AI automation'),
                hint=say('AI automation'),
                bonus=self.page_bonus,
            )
            for tab, title in say_titles(AUTOMATION_TAB_TITLES).items()
            if tab != 'tasks'
        ]

        return commands

    def _list_setting_commands(self) -> list[Command]:
        """
        Return the parts of the settings that people look for by their own words.
        """
        parts: list[tuple[str, str]] = [
            ('own-ip', say(NEVER_OWN_IP_TITLE)),
            ('browsers', say('Browser of new profiles')),
            ('ai', say('Connect an AI')),
            ('phone-numbers', say('Phone numbers')),
            ('webhook', say('Messages about AI tasks')),
            ('api', say('Scripts and API')),
            ('agent-files', say('Files for sites')),
            ('folders', say('Folders')),
            ('paths', say('Use another binary')),
        ]

        return [
            Command(
                key=f'setting:{name}',
                title=title,
                icon='sym_o_settings',
                run=partial(self.menu.show_setting, name),
                words=self._generate_words(name),
                hint=say('Settings'),
            )
            for name, title in parts
        ]

    def _generate_command(
        self,
        key: str,
        title: str,
        icon: str,
        run: Callable[[], object],
    ) -> Command:
        """
        Generate a command that needs no profile.
        """
        return Command(
            key=key,
            title=title,
            icon=f'sym_o_{icon}',
            run=run,
            words=self._generate_words(key),
            bonus=self.window_bonus,
        )

    def _list_profile_page_commands(self) -> list[Command]:
        """
        Return what the page of the profiles can do without a chosen one.
        """
        page: ProfilesPage = self.profiles_page
        actions: list[tuple[str, str, str, Callable[[], object]]] = [
            ('new-profile', say('New profile'), 'add', partial(page.editor.show, None)),
            (
                'wall',
                say('Wall of running profiles'),
                'grid_view',
                partial(page.show_view, 'wall'),
            ),
            (
                'warm-ups',
                say('Planned warm-ups'),
                'event_repeat',
                page.warm_up_schedules.show,
            ),
            (
                'import-profiles',
                say('Import profiles'),
                'move_to_inbox',
                page.import_dialog.show,
            ),
            ('trash', say('Trash'), 'delete', page.trash_dialog.show),
            ('one-time', say('One-time profile'), 'hourglass_empty', page.one_time.start),
            (
                'several-profiles',
                say('Several new profiles'),
                'library_add',
                page.several_dialog.show,
            ),
            (
                'bookmarks',
                say('Shared bookmarks'),
                'bookmarks',
                page.bookmarks_dialog.show,
            ),
        ]
        if page.view == 'wall':
            actions[1] = (
                'list',
                say('List of all profiles'),
                'format_list_bulleted',
                partial(page.show_view, 'list'),
            )
        running: list[Profile] = [
            profile
            for profile in self.store.list_profiles()
            if page.wall.is_on_wall(profile)
        ]
        if running:
            actions.append((
                'stop-all',
                say('Stop all running profiles'),
                'stop_circle',
                partial(self._ask_to_stop_all, running),
            ))
        if self.can_arrange:
            actions.append((
                'arrange-windows',
                say('Arrange windows in a grid'),
                'view_quilt',
                partial(page.wall.arrange, WindowLayout.GRID),
            ))

        return [
            self._generate_command(
                key=key,
                title=title,
                icon=icon,
                run=partial(self._run_on_profiles, run),
            )
            for key, title, icon, run in actions
        ]

    def _reset_columns(self):
        """
        Return the columns of every table to the usual ones.
        """
        ui.run_javascript('tableColumns.resetAll()')
        for page in (
            self.profiles_page,
            self.proxies_page,
            self.tasks_page.results,
        ):
            page.columns.show_usual()

    def _list_window_commands(self) -> list[Command]:
        """
        Return what the palette can do without a profile.
        """
        actions: list[tuple[str, str, str, Callable[[], object]]] = [
            ('add-proxies', say('Add proxies'), 'playlist_add', self._add_proxies),
            ('add-login', say('Add login'), 'key', self._add_login),
            ('import-logins', say('Import logins'), 'key', self._import_logins),
            ('new-task', say('New task for the AI'), 'smart_toy', self._open_new_task),
            ('help', say('Help'), 'help', self.menu.open_help),
            ('news', say(CHANGELOG_TITLE), 'new_releases', self.menu.show_news),
            ('report', say(REPORT_TITLE), 'bug_report', self.menu.show_report),
            (
                'config',
                say('Move settings, proxies and tasks to another computer'),
                'import_export',
                partial(self.menu.show_setting, 'config'),
            ),
            (
                'save-table',
                say('Save the list as CSV'),
                'table',
                self.profiles_page.save_table,
            ),
            (
                'columns',
                say('Reset the columns of all tables'),
                'view_column',
                self._reset_columns,
            ),
            (
                'agents',
                say('Use with your AI agent'),
                'cable',
                self.menu.show_agents,
            ),
            (
                'import-task',
                say('Import a task'),
                'file_open',
                self._import_task,
            ),
        ]
        if self.store.proxy_by_id:
            actions.append((
                'check-proxies',
                say('Check all proxies'),
                'network_check',
                self._check_proxies,
            ))
        if self.menu.quit_app:
            actions.append(('quit', say('Quit'), 'power_settings_new', self.menu.quit_app))

        return [
            self._generate_command(key=key, title=title, icon=icon, run=run)
            for key, title, icon, run in actions
        ]

    def _list_theme_commands(self) -> list[Command]:
        """
        Return the themes that the window does not have now.
        """
        return [
            Command(
                key=f'theme:{theme}',
                title=say(title),
                icon='sym_o_dark_mode',
                run=partial(self.menu.choose_theme, theme),
                words=self._generate_words(name='theme', extra=title),
                bonus=self.window_bonus,
            )
            for theme, title in PALETTE_THEMES.items()
            if theme is not self.store.settings.theme
        ]

    def _list_task_commands(self, task: AiTask) -> list[Command]:
        """
        Return what the palette can do with a task of the AI.
        """
        name: str = task.title
        commands: list[Command] = [
            Command(
                key=f'task:{task.task_id}',
                title=name,
                icon='sym_o_smart_toy',
                run=partial(self._open_task, task.task_id),
                words=self._generate_words('task'),
                hint=say('AI task'),
            ),
        ]
        commands += [
            Command(
                key=f'{key}:{task.task_id}',
                title=title,
                icon=f'sym_o_{icon}',
                run=partial(self._run_on_tasks, action),
                name=name,
                words=self._generate_words(key),
            )
            for key, title, icon, action in (
                (
                    'edit-task',
                    say('Edit the task {name}', name=name),
                    'edit',
                    partial(self.tasks_page.edit_task, task.task_id),
                ),
                (
                    'task-notes',
                    say('Experience of {name}', name=name),
                    'psychology',
                    partial(self.tasks_page.notes_dialog.show, task),
                ),
                (
                    'share-task',
                    say('Share the task {name}', name=name),
                    'ios_share',
                    partial(self.tasks_page.share_task, task.task_id),
                ),
            )
        ]

        return commands

    def _list_notes(self) -> list[Command]:
        """
        Return why nothing answers to a word now, the palette shows them when it finds no command.
        """
        notes: list[Command] = []
        profiles: list[Profile] = self.store.list_profiles()
        if not any(map(self.profiles_page.wall.is_on_wall, profiles)):
            stop_words: str = self._generate_words('stop')
            restart_words: str = self._generate_words('restart')
            notes.append(Command(
                key='none-running',
                title=say('No profile is running'),
                icon='sym_o_stop',
                words=f'{stop_words} {restart_words}',
                is_note=True,
            ))
        if not self.can_arrange:
            notes.append(Command(
                key='few-windows',
                title=say(ARRANGE_WINDOWS_NOTE),
                icon='sym_o_view_quilt',
                words=self._generate_words('arrange-windows'),
                is_note=True,
            ))

        return notes

    def list_commands(self) -> list[Command]:
        """
        Return everything that a person can do now.
        """
        commands: list[Command] = [
            *self._list_profile_page_commands(),
            *self._list_window_commands(),
            *self._list_page_commands(),
            *self._list_setting_commands(),
            *self._list_theme_commands(),
            *self._list_extension_commands(),
            *self._list_login_commands(),
            *self._list_notes(),
        ]
        for profile in self.store.list_profiles():
            commands += self._list_profile_commands(profile)
        for task in self.state.ai.list_tasks():
            commands += self._list_task_commands(task)

        return commands + self._list_proxy_commands()
