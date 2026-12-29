from collections.abc import Callable
from functools import partial

from antidetect.gui.constants import PALETTE_THEMES
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.proxies import ProxiesPage
from antidetect.gui.state import GuiState
from antidetect.gui.structures import Command, PagePlace, WindowLayout
from antidetect.gui.tasks import TasksPage
from antidetect.launcher import BrowserSession
from antidetect.profile_color import ProfileColors
from antidetect.store import Store
from antidetect.structures import GuiTheme, Profile, ProxyEntry


class CommandBook:
    """
    Everything that the palette can do, with English words too for a window in another language.
    """

    def __init__(
        self,
        state: GuiState,
        profiles_page: ProfilesPage,
        proxies_page: ProxiesPage,
        tasks_page: TasksPage,
        open_page: Callable[[str], None],
        choose_theme: Callable[[GuiTheme], None],
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.profiles_page: ProfilesPage = profiles_page
        self.proxies_page: ProxiesPage = proxies_page
        self.tasks_page: TasksPage = tasks_page
        self.open_page: Callable[[str], None] = open_page
        self.choose_theme: Callable[[GuiTheme], None] = choose_theme
        self.formatter: Formatter = Formatter()

    def _run_on_profiles(self, action: Callable[[], object]) -> object:
        """
        Show the page of the profiles and do something there.
        """
        self.open_page('profiles')

        return action()

    def _open_proxy(self, address: str):
        """
        Show a proxy in the table.
        """
        self.open_page('proxies')
        self.proxies_page.clear_filters()
        self.proxies_page.search_input.set_value(address)

    def _open_task(self, task_id: str):
        """
        Show a task of the AI with its last run.
        """
        self.open_page('tasks')
        self.tasks_page.open_place(PagePlace(tab='tasks', task_id=task_id))

    def _open_new_task(self):
        """
        Show the form of a new task of the AI.
        """
        self.open_page('tasks')
        self.tasks_page.show_form(self.tasks_page.form.generate_task())

    def _list_main_commands(
        self,
        profile: Profile,
        words: str,
    ) -> list[Command]:
        """
        Return how to start a closed profile, or how to show and stop a running one.
        """
        name: str = profile.name
        profile_id: str = profile.profile_id
        color: str = ProfileColors().determine_hex(profile)
        if not self.profiles_page.wall.is_on_wall(profile):
            return [
                Command(
                    key=f'open:{profile_id}',
                    title=say('Start {name}', name=name),
                    icon='sym_o_play_arrow',
                    run=partial(self.profiles_page.starter.start, profile_id),
                    words=f'start open run launch {words}',
                    color=color,
                    is_main=True,
                ),
            ]

        return [
            Command(
                key=f'open:{profile_id}',
                title=say('Show {name}', name=name),
                icon='sym_o_open_in_new',
                run=partial(self.profiles_page.wall.look, profile_id),
                words=f'show window open {words}',
                color=color,
                is_main=True,
            ),
            Command(
                key=f'stop:{profile_id}',
                title=say('Stop {name}', name=name),
                icon='sym_o_stop',
                run=partial(self.profiles_page.starter.stop, profile_id),
                words=f'stop close {words}',
                color=color,
            ),
        ]

    def _list_profile_commands(self, profile: Profile) -> list[Command]:
        """
        Return what the palette can do with a profile.
        """
        name: str = profile.name
        profile_id: str = profile.profile_id
        words: str = ' '.join(profile.tags)
        color: str = ProfileColors().determine_hex(profile)
        commands: list[Command] = [
            *self._list_main_commands(profile=profile, words=words),
            Command(
                key=f'edit:{profile_id}',
                title=say('Settings of {name}', name=name),
                icon='sym_o_tune',
                run=partial(
                    self._run_on_profiles,
                    partial(self.profiles_page.editor.show, profile_id),
                ),
                words=f'settings edit {words}',
                color=color,
            ),
            Command(
                key=f'warm-up:{profile_id}',
                title=say('Warm up {name}', name=name),
                icon='sym_o_travel_explore',
                run=partial(
                    self._run_on_profiles,
                    partial(self.profiles_page.open_warm_up, [profile_id]),
                ),
                words=f'warm up {words}',
                color=color,
            ),
        ]
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        if session and session.cdp_url:
            commands.append(Command(
                key=f'cdp:{profile_id}',
                title=say('Copy the CDP address of {name}', name=name),
                icon='sym_o_content_copy',
                words=f'copy cdp address {words}',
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
                key=f'proxy:{entry.proxy_id}',
                title=entry.label or address,
                icon='sym_o_dns',
                run=partial(self._open_proxy, address),
                words=f'proxy {self._generate_proxy_words(entry, address)}',
                hint=say('Proxy'),
            ))

        return commands

    def _list_page_commands(self) -> list[Command]:
        """
        Return the pages of the window.
        """
        pages: list[tuple[str, str, str]] = [
            ('profiles', 'Profiles', 'sym_o_group'),
            ('proxies', 'Proxies', 'sym_o_dns'),
            ('tasks', 'AI automation', 'sym_o_smart_toy'),
            ('settings', 'Settings', 'sym_o_settings'),
            ('logs', 'Logs', 'sym_o_article'),
        ]

        return [
            Command(
                key=f'page:{page}',
                title=say(title),
                icon=icon,
                run=partial(self.open_page, page),
                words=f'{title} page',
                hint=say('Page'),
            )
            for page, title, icon in pages
        ]

    def _list_window_commands(self) -> list[Command]:
        """
        Return what the palette can do without a profile.
        """
        commands: list[Command] = [
            Command(
                key='new-profile',
                title=say('New profile'),
                icon='sym_o_add',
                run=partial(
                    self._run_on_profiles,
                    partial(self.profiles_page.editor.show, None),
                ),
                words='new profile create add',
            ),
            Command(
                key='wall',
                title=say('Wall of running profiles'),
                icon='sym_o_grid_view',
                run=partial(
                    self._run_on_profiles,
                    partial(self.profiles_page.show_view, 'wall'),
                ),
                words='wall live pictures running',
            ),
            Command(
                key='new-task',
                title=say('New task for the AI'),
                icon='sym_o_smart_toy',
                run=self._open_new_task,
                words='new task ai automation create',
            ),
        ]
        if len(self.profiles_page.wall.windows.list_sessions()) > 1:
            commands.append(Command(
                key='arrange-windows',
                title=say('Arrange windows in a grid'),
                icon='sym_o_view_quilt',
                run=partial(self.profiles_page.wall.arrange, WindowLayout.GRID),
                words='arrange windows grid order tile',
            ))
        commands += [
            Command(
                key=f'theme:{theme}',
                title=say(title),
                icon='sym_o_dark_mode',
                run=partial(self.choose_theme, theme),
                words=f'{title} theme colors',
            )
            for theme, title in PALETTE_THEMES.items()
            if theme is not self.store.settings.theme
        ]

        return commands

    def list_commands(self) -> list[Command]:
        """
        Return everything that a person can do now.
        """
        commands: list[Command] = [
            *self._list_window_commands(),
            *self._list_page_commands(),
        ]
        for profile in self.store.list_profiles():
            commands += self._list_profile_commands(profile)
        commands += [
            Command(
                key=f'task:{task.task_id}',
                title=task.title,
                icon='sym_o_smart_toy',
                run=partial(self._open_task, task.task_id),
                words='task ai automation',
                hint=say('AI task'),
            )
            for task in self.state.ai.list_tasks()
        ]

        return commands + self._list_proxy_commands()
