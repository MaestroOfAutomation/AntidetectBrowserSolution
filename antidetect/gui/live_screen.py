from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.ai.agent import Agent
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun
from antidetect.gui.constants import REFRESH_INTERVAL_S
from antidetect.gui.language import say
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_screens import RunScreens
from antidetect.gui.structures import ScreenSize
from antidetect.gui.widgets import Buttons


class LiveScreen:
    """
    Live page of a run while the AI works there, its last screenshot at other times.
    """

    def __init__(
        self,
        service: AiService,
        on_open: Callable[[], object],
        size: ScreenSize = ScreenSize.SMALL,
    ):
        self.service: AiService = service
        self.on_open: Callable[[], object] = on_open
        self.size: ScreenSize = size
        self.run: AiRun | None = None
        self.shown_state: tuple[object, ...] = ()
        self.large_screen: LiveScreen | None = None
        self.box: ui.element | None = None
        self.view: ui.element | None = None
        self.canvas: ui.element | None = None
        self.image: ui.element | None = None
        self.last_label: ui.label | None = None
        self.address_label: ui.label | None = None

    @property
    def is_live(self) -> bool:
        """
        Check if the AI of the run works in a tab now.
        """
        return self.run.run_id in self.service.agent_by_run_id

    @property
    def has_picture(self) -> bool:
        """
        Check if there is a live page or a screenshot to show.
        """
        return self.is_live or bool(RunPictures.find_last(self.run))

    def _find_address(self) -> str:
        """
        Return the address of the live page without the secret values of the run.
        """
        agent: Agent | None = self.service.agent_by_run_id.get(self.run.run_id)
        if not agent:
            return ''

        address: str = agent.reader.page.url
        if address == 'about:blank':
            return say('Empty tab')

        return agent.reader.book.hide(address).partition('://')[2]

    def _close(self, dialog: ui.dialog):
        """
        Forget the large window.
        """
        self.large_screen = None
        dialog.delete()

    def _open(self):
        """
        Show the live page in a large window, the last screenshot of an ended run with the others.
        """
        if not self.is_live:
            self.on_open()
            return

        with ui.dialog() as dialog, ui.card().props('flat') as card:
            card.classes('dialog live large')
            with ui.element('div').classes('dialog-line'):
                ui.label(self.run.profile_name).classes('dialog-title cut')
                ui.element('div').classes('space')
                Buttons.icon(icon='close', label=say('Close'), on_click=dialog.close)
            self.large_screen = LiveScreen(
                service=self.service,
                on_open=dialog.close,
                size=ScreenSize.FULL,
            )
            self.large_screen.render()
            self.large_screen.show(self.run)
            ui.label(
                say('The picture renews by itself. Clicks do not reach the page.'),
            ).classes('hint')
        dialog.on('hide', partial(self._close, dialog))
        dialog.open()

    def show(self, run: AiRun):
        """
        Show a run, call it again when something may have changed there.
        """
        self.run = run
        if self.large_screen:
            self.large_screen.show(run)
        name: str | None = RunPictures.find_last(run)
        address: str = self._find_address()
        shown_state: tuple[object, ...] = (
            run.run_id,
            self.is_live,
            name,
            address,
        )
        if shown_state == self.shown_state:
            return

        self.shown_state = shown_state
        self.canvas.props['data-screen'] = RunScreens.generate_url(
            run=run,
            size=self.size,
        )
        if not self.is_live:
            del self.canvas.props['data-screen']
        self.image.set_visibility(bool(name))
        if name:
            self.image.props['src'] = RunPictures.generate_url(run=run, name=name)
        self.last_label.set_visibility(not self.is_live)
        self.address_label.set_text(address)
        self.address_label.props['title'] = address

    def _refresh(self):
        """
        Follow the page of the run to its next address.
        """
        if self.run:
            self.show(self.run)

    def render(self):
        """
        Add the page to the current container, as wide as it.
        """
        self.shown_state = ()
        with ui.element('div').classes('screen') as self.box:
            self.view = ui.element('button').classes('screen-view').props('type=button')
            self.view.props['aria-label'] = say('Look closer')
            self.view.on('click', self._open)
            with self.view:
                self.image = ui.element('img').props('alt=""').classes('screen-last')
                self.canvas = ui.element('canvas').classes('screen-now')
                ui.element('span').classes('screen-mouse').props('hidden')
                ui.label(say('Live')).classes('screen-mark now')
                self.last_label = ui.label(say('The last page')).classes('screen-mark last')
            self.address_label = ui.label().classes('hint cut')
            ui.timer(REFRESH_INTERVAL_S, self._refresh)
