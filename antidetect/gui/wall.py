from collections.abc import Callable
from functools import partial
from urllib.parse import urlsplit

from nicegui import ui
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.structures import AiRun, RunStatus
from antidetect.gui.constants import THROWAWAY_NOTE
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.live_pictures import LivePictures
from antidetect.gui.profile_windows import ProfileWindows
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.structures import WindowLayout, Worker
from antidetect.gui.widgets import Buttons, Toast
from antidetect.launcher import BrowserSession
from antidetect.profile_color import ProfileColors
from antidetect.structures import Profile
from antidetect.warm_up.structures import WarmUpRun


class ViewButton:
    """
    Button that turns the list of profiles into the wall of live pages and back.
    """

    def __init__(self, on_pick: Callable[[str], object]):
        self.on_pick: Callable[[str], object] = on_pick
        self.other_view: str = 'wall'
        self.icon_by_view: dict[str, str] = {
            'list': 'sym_o_format_list_bulleted',
            'wall': 'sym_o_grid_view',
        }
        self.hint_by_view: dict[str, str] = {
            'list': say('List of all profiles'),
            'wall': say('Wall: live pages of the running profiles'),
        }
        self.button: ui.button | None = None

    def show(self, view: str):
        """
        Offer the view that the page does not show.
        """
        self.other_view = 'list' if view == 'wall' else 'wall'
        hint: str = self.hint_by_view[self.other_view]
        self.button.props(f'icon={self.icon_by_view[self.other_view]}')
        self.button.props['aria-label'] = hint
        self.button.props['title'] = hint

    def render(self, view: str):
        """
        Add the button to the current container.
        """
        self.button = Buttons.icon(
            icon='grid_view',
            label='',
            on_click=lambda: self.on_pick(self.other_view),
        )
        self.show(view)


class PictureDialog:
    """
    Large live picture of a profile that runs without a window.
    """

    @staticmethod
    def show(profile: Profile):
        """
        Show the page of a profile until the dialog closes.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog live'):
            with ui.element('div').classes('dialog-line'):
                ui.label(profile.name).classes('dialog-title cut')
                ui.element('div').classes('space')
                Buttons.icon(icon='close', label=say('Close'), on_click=dialog.close)
            image: ui.element = ui.element('img').props('alt=""')
            image.props['data-live'] = LivePictures.generate_url(
                profile_id=profile.profile_id,
                size='full',
            )
            ui.label(
                say('The picture renews by itself. Clicks do not reach the page.'),
            ).classes('hint')
        dialog.on('hide', dialog.delete)
        dialog.open()


class WallCard:
    """
    Card of a running profile with its page, its name and who works in it.
    """

    def __init__(
        self,
        profile_id: str,
        onlook: Callable[[str], object],
        on_edit: Callable[[str], object],
        on_stop: Callable[[str], object],
    ):
        self.profile_id: str = profile_id
        self.onlook: Callable[[str], object] = onlook
        self.on_edit: Callable[[str], object] = on_edit
        self.on_stop: Callable[[str], object] = on_stop
        self.shown_state: tuple[object, ...] = ()
        self.box: ui.element | None = None
        self.picture_button: ui.element | None = None
        self.wait_label: ui.label | None = None
        self.look_label: ui.label | None = None
        self.worker_box: ui.element | None = None
        self.name_button: ui.element | None = None
        self.stop_button: ui.button | None = None
        self.site_label: ui.label | None = None

    def _show_worker(self, worker: Worker | None):
        """
        Show who works in the profile, nothing while it is the person.
        """
        self.box.classes(remove='works asks')
        self.worker_box.clear()
        if not worker:
            return

        self.box.classes(add='works asks' if worker.needs_person else 'works')
        self.worker_box.props['title'] = worker.text
        with self.worker_box:
            ui.icon(worker.icon)
            ui.label(worker.text).classes('cut')

    def refresh(
        self,
        profile: Profile,
        site: str,
        wait_text: str,
        look_text: str,
        worker: Worker | None,
    ):
        """
        Show what has changed in the profile.
        """
        shown_state: tuple[object, ...] = (
            profile.name,
            profile.color,
            site,
            wait_text,
            look_text,
            worker,
        )
        if shown_state == self.shown_state:
            return

        self.shown_state = shown_state
        color: str = ProfileColors().determine_hex(profile) or 'transparent'
        self.box.style(f'--profile-color: {color}')
        self.picture_button.props['aria-label'] = say('Show {name}', name=profile.name)
        self.wait_label.set_text(wait_text)
        self.look_label.set_text(look_text)
        self._show_worker(worker)
        self.name_button.props['title'] = profile.name
        self.name_button.clear()
        with self.name_button:
            ui.label(profile.name).classes('cut')
        self.stop_button.props['aria-label'] = say('Stop {name}', name=profile.name)
        self.site_label.set_text(site)

    def render(self):
        """
        Add the card to the current container.
        """
        with ui.element('div').classes('wall-card') as self.box:
            self.picture_button = ui.element('button').classes('wall-picture')
            self.picture_button.props('type=button')
            self.picture_button.on('click', partial(self.onlook, self.profile_id))
            with self.picture_button:
                self.wait_label = ui.label().classes('hint')
                image: ui.element = ui.element('img').props('alt=""')
                image.props['data-live'] = LivePictures.generate_url(
                    profile_id=self.profile_id,
                    size='small',
                )
                self.look_label = ui.label().classes('wall-look')
                self.worker_box = ui.element('div').classes('wall-worker')
            with ui.element('div').classes('wall-line'):
                ui.element('span').classes('profile-color')
                self.name_button = ui.element('button').classes('text-button name cut')
                self.name_button.props('type=button')
                self.name_button.on('click', partial(self.on_edit, self.profile_id))
                self.stop_button = Buttons.default(
                    say('Stop'),
                    on_click=partial(self.on_stop, self.profile_id),
                )
                self.stop_button.classes('btn-row')
            self.site_label = ui.label().classes('hint cut')


class WallView:
    """
    Wall of the running profiles with live pictures of their pages.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        rows: RowGenerator,
        on_edit: Callable[[str], object],
        show_list: Callable[[], object],
    ):
        self.state: GuiState = state
        self.starter: ProfileStarter = starter
        self.rows: RowGenerator = rows
        self.on_edit: Callable[[str], object] = on_edit
        self.show_list: Callable[[], object] = show_list
        self.windows: ProfileWindows = ProfileWindows(state)
        self.profiles: list[Profile] = []
        self.card_by_id: dict[str, WallCard] = {}
        self.box: ui.element | None = None
        self.grid: ui.element | None = None
        self.empty_box: ui.element | None = None
        self.empty_label: ui.label | None = None
        self.empty_hint: ui.label | None = None
        self.offer_box: ui.element | None = None
        self.offered: list[tuple[str, str]] | None = None
        self.offer_limit: int = 3
        self.arrange_button: ui.button | None = None

    def is_on_wall(self, profile: Profile) -> bool:
        """
        Check if a profile runs, starts or closes now.
        """
        return (
            self.state.manager.is_running(profile.profile_id)
            or self.state.is_busy(profile.profile_id)
        )

    @staticmethod
    def _describe_site(url: str) -> str:
        """
        Describe an open page: 'https://www.shop.example/cart' -> 'shop.example'.
        """
        host: str = urlsplit(url).hostname or ''

        return host.removeprefix('www.') or say('Empty tab')

    def _find_worker(self, profile_id: str) -> Worker | None:
        """
        Return the AI, the agent or the warm-up that works in a profile, None for the person.
        """
        run: AiRun | None = self.state.find_working_run(profile_id)
        if run:
            return Worker(
                icon='sym_o_auto_awesome',
                text=say_finished(self.rows.generate_run_text(run)),
                needs_person=run.status is RunStatus.ASKING,
            )

        agent_text: str = self.state.find_agent_text(profile_id)
        if agent_text:
            return Worker(icon='sym_o_cable', text=agent_text)

        warm_up: WarmUpRun | None = self.state.find_warm_up(profile_id)
        if warm_up and self.state.warm_up.is_busy(profile_id):
            return Worker(
                icon='sym_o_travel_explore',
                text=say_finished(
                    self.rows.warm_up_words.generate_text(warm_up),
                ),
            )

        return None

    def _has_window(self, session: BrowserSession) -> bool:
        """
        Check if the window of a profile is on the screen of this person.
        """
        return self.state.is_local and self.windows.has_window(session)

    def _refresh_card(self, profile: Profile):
        """
        Show the state of one profile on its card.
        """
        profile_id: str = profile.profile_id
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        wait_text: str = '' if session else say('Starting')
        if self.state.is_stopping(profile_id):
            wait_text = say('Stopping')
        site: str = ''
        if session and session.last_page:
            site = self._describe_site(session.last_page.url)
        if profile.throwaway:
            site = ' · '.join(filter(None, [say(THROWAWAY_NOTE), site]))
        look_text: str = say('Look closer')
        if session and self._has_window(session):
            look_text = say('Bring to front')
        self.card_by_id[profile_id].refresh(
            profile=profile,
            site=site,
            wait_text=wait_text,
            look_text=look_text,
            worker=self._find_worker(profile_id),
        )

    def refresh_cards(self):
        """
        Show the pages and the workers of the profiles on the wall.
        """
        if not self.box.visible:
            return

        for profile in self.profiles:
            if self.is_on_wall(profile):
                self._refresh_card(profile)

    async def look(self, profile_id: str):
        """
        Bring the window of a profile forward, a profile without one shows a larger picture.
        """
        session: BrowserSession | None = self.state.manager.get_session(
            profile_id,
        )
        if not session:
            return

        if not self._has_window(session):
            PictureDialog.show(self.state.manager.store.get_profile(profile_id))
            return

        try:
            await self.windows.show(session)

        except (PlaywrightError, TimeoutError):
            Toast.error(say('The window of {name} does not answer.', name=session.profile.name))

    def _place_cards(self, profile_ids: list[str]):
        """
        Leave a card for each of the profiles, in their order.
        """
        if profile_ids == list(self.card_by_id):
            return

        for profile_id in self.card_by_id.keys() - set(profile_ids):
            self.card_by_id.pop(profile_id).box.delete()
        for index, profile_id in enumerate(profile_ids):
            card: WallCard | None = self.card_by_id.pop(profile_id, None)
            if not card:
                card = WallCard(
                    profile_id=profile_id,
                    onlook=self.look,
                    on_edit=self.on_edit,
                    on_stop=self.starter.stop,
                )
                with self.grid:
                    card.render()
            card.box.move(self.grid, target_index=index)
            self.card_by_id[profile_id] = card

    def _offer_starts(self, profiles: list[Profile]):
        """
        Offer to start the profiles that a person has used last.
        """
        used: list[Profile] = sorted(
            profiles,
            key=lambda profile: profile.last_started_at or profile.created_at,
            reverse=True,
        )
        offered: list[tuple[str, str]] = [
            (profile.profile_id, profile.name)
            for profile in used[:self.offer_limit]
        ]
        if offered == self.offered:
            return

        self.offered = offered
        self.offer_box.clear()
        with self.offer_box:
            for profile_id, name in offered:
                Buttons.default(
                    say('Start {name}', name=Formatter.cut(text=name, limit=40)),
                    on_click=partial(self.starter.start, profile_id),
                    icon='play_arrow',
                )

    def hide(self):
        """
        Hide the wall and the button for its windows.
        """
        self.box.set_visibility(False)
        self.arrange_button.set_visibility(False)

    def show(self, profiles: list[Profile], has_filter: bool):
        """
        Show the cards of the running profiles, the others go away.
        """
        self.profiles = sorted(
            filter(self.is_on_wall, profiles),
            key=lambda profile: Formatter.sort_name(profile.name),
        )
        self._place_cards([profile.profile_id for profile in self.profiles])
        self.box.set_visibility(True)
        self.empty_label.set_text(
            say('No running profile matches your search')
            if has_filter
            else say('No profile is running'),
        )
        self.empty_hint.set_visibility(not has_filter)
        self.empty_box.set_visibility(not self.profiles)
        if not self.profiles:
            self._offer_starts(profiles)
        window_count: int = len(self.windows.list_sessions())
        self.arrange_button.set_visibility(window_count > 1)
        self.refresh_cards()

    async def arrange(self, layout: WindowLayout):
        """
        Put the windows of the running profiles next to each other.
        """
        await self.windows.arrange(layout)

    def add_arrange_button(self):
        """
        Add the button that orders the windows on the screen.
        """
        with Buttons.quiet(say('Arrange windows')) as self.arrange_button, ui.menu():
            ui.menu_item(
                say('In a grid'),
                on_click=partial(self.arrange, WindowLayout.GRID),
            )
            ui.menu_item(
                say('In a row'),
                on_click=partial(self.arrange, WindowLayout.ROW),
            )
        self.arrange_button.props['title'] = say('Moves the windows, their size stays')

    def render(self):
        """
        Add the wall to the current container.
        """
        with ui.element('div').classes('page-body') as self.box:
            self.grid = ui.element('div').classes('wall')
            with ui.element('div').classes('empty') as self.empty_box:
                self.empty_label = ui.label().classes('section-title')
                self.empty_hint = ui.label(
                    say('Start a profile and its page shows up here, live.'),
                )
                self.offer_box = ui.element('div').classes('wall-offers')
                Buttons.link(say('Show the list'), on_click=self.show_list)
        ui.timer(1.0, self.refresh_cards)
