import asyncio
from functools import partial
from http import HTTPStatus

import aiohttp
from loguru import logger
from nicegui import ui
from yarl import URL

from antidetect.ai.structures import AiRun, AiTask
from antidetect.gui.constants import (
    RUN_GROUP_TITLES,
    WEBHOOK_ADDRESS_ERROR,
    WEBHOOK_CHECK_TEXT,
    WEBHOOK_HELP_URL_BY_NAME,
    WEBHOOK_IP_HINT,
    WEBHOOK_MOVED_ERROR,
    WEBHOOK_NOTE,
    WEBHOOK_SILENCE_ERROR,
    WEBHOOK_STATUS_ERROR,
    WEBHOOK_TEXT,
    WEBHOOK_TEXT_FIELD_BY_HOST,
)
from antidetect.gui.folded_row import FoldedRow
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.run_news import RunNews
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.structures import (
    RunChange,
    RunChangeKind,
    SettingText,
    WebhookMessage,
    WebhookProfile,
)
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.store import Store


class WebhookError(Exception):
    """
    Address that has not taken a message, 'is_final' when another try changes nothing.
    """

    def __init__(self, reason: str, is_final: bool = False):
        super().__init__(reason)
        self.is_final: bool = is_final


class RunWebhook:
    """
    Messages about runs to the address of the person.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.words: RunWords = RunWords(state.ai)
        self.messages: asyncio.Queue[WebhookMessage] = asyncio.Queue(
            maxsize=100,
        )
        self.look_interval_s: float = 1.0
        self.pauses_s: tuple[float, ...] = (2.0, 10.0)
        self.timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(total=10.0)

    def _find_task_name(self, change: RunChange) -> str:
        """
        Return the name that the person gave to the task, its text can have sites and passwords.
        """
        tasks: list[AiTask] = [change.task] if change.task else [
            self.state.ai.task_by_id[run.task_id]
            for run in change.runs
            if run.task_id in self.state.ai.task_by_id
        ]
        names: set[str] = {task.name for task in tasks}

        return names.pop() if len(names) == 1 else ''

    def _generate_state(self, change: RunChange) -> str:
        """
        Generate the state in words: 'Needs you', '48 success · 2 failed'.
        """
        if change.kind is RunChangeKind.MISSED:
            return say('Did not start')

        if change.kind is RunChangeKind.PAUSED:
            return say('{count} runs wait for you', count=len(change.runs))

        if len(change.runs) > 1:
            return self.words.generate_counts(change.runs)

        return say(RUN_GROUP_TITLES[self.words.determine_group(change.runs[0])])

    def _generate_message(self, change: RunChange) -> WebhookMessage:
        """
        Generate the message about a change, without questions, results and sites.
        """
        task_name: str = self._find_task_name(change)
        runs: list[AiRun] = change.runs
        names: list[str] = [task_name or say('AI task')]
        if len(runs) == 1 and runs[0].profile_name:
            names.insert(0, runs[0].profile_name)

        return WebhookMessage(
            event=change.kind.value,
            task=task_name,
            profiles=[
                WebhookProfile(
                    name=run.profile_name,
                    state=self.words.determine_group(run),
                )
                for run in runs
            ],
            text=say(
                '{title}: {details}',
                title=Formatter.join(names),
                details=self._generate_state(change),
            ),
        )

    @staticmethod
    def find_problem(address: str) -> str:
        """
        Return why no message goes to an address.
        """
        try:
            url: URL = URL(address)

        except ValueError:
            return WEBHOOK_ADDRESS_ERROR

        is_right: bool = url.scheme in ('http', 'https') and bool(url.host)

        return '' if is_right else WEBHOOK_ADDRESS_ERROR

    async def _post(self, address: str, message: WebhookMessage):
        """
        Post a message once, from this computer and not through a proxy.
        """
        problem: str = self.find_problem(address)
        if problem:
            raise WebhookError(problem, is_final=True)

        body: dict[str, object] = message.model_dump()
        host: str = URL(address).host
        text_field: str | None = WEBHOOK_TEXT_FIELD_BY_HOST.get(host)
        if text_field:
            body = {text_field: message.text}
        try:
            async with (
                aiohttp.ClientSession(timeout=self.timeout) as session,
                session.post(
                    address,
                    json=body,
                    allow_redirects=False,
                ) as answer,
            ):
                status: int = answer.status

        except (aiohttp.ClientError, OSError, ValueError):
            # Trap: aiohttp names the secret address: 'Cannot connect to host hooks.example:443'.
            raise WebhookError(WEBHOOK_SILENCE_ERROR) from None

        if HTTPStatus.OK <= status < HTTPStatus.MULTIPLE_CHOICES:
            return

        if status < HTTPStatus.BAD_REQUEST:
            # 'http://hooks.example' answers 301 with 'Location: https://hooks.example'.
            raise WebhookError(WEBHOOK_MOVED_ERROR, is_final=True)

        is_busy: bool = status == HTTPStatus.TOO_MANY_REQUESTS
        raise WebhookError(
            WEBHOOK_STATUS_ERROR.format(status=status),
            is_final=not is_busy and status < HTTPStatus.INTERNAL_SERVER_ERROR,
        )

    async def _send(self, message: WebhookMessage):
        """
        Send a message with two more tries, a dead address stays in the log without its text.
        """
        for pause_s in (*self.pauses_s, None):
            address: str = self.store.settings.webhook_url
            if not address:
                return

            try:
                await self._post(address=address, message=message)
                return

            except WebhookError as error:
                if error.is_final or pause_s is None:
                    logger.warning('Webhook message not sent', reason=str(error))
                    return

            await asyncio.sleep(pause_s)

    async def check(self, address: str) -> str:
        """
        Post a message of a check and return why it did not arrive.
        """
        message: WebhookMessage = WebhookMessage(
            event='check',
            text=say(WEBHOOK_CHECK_TEXT),
        )
        try:
            await self._post(address=address, message=message)

        except WebhookError as error:
            return say_finished(str(error))

        return ''

    def _queue_changes(self, changes: list[RunChange]):
        """
        Queue the messages about changes, the oldest ones make room.
        """
        if not self.store.settings.webhook_url:
            return

        for change in changes:
            if self.messages.full():
                self.messages.get_nowait()
                logger.warning('Webhook message dropped, too many wait')
            self.messages.put_nowait(self._generate_message(change))

    async def look_worker(self):
        """
        Watch the runs, news without an address are forgotten.
        """
        news: RunNews = RunNews(self.state)
        while True:
            await asyncio.sleep(self.look_interval_s)
            try:
                self._queue_changes(news.take_changes())

            except Exception:
                logger.exception('Failed to collect the news about runs')
                continue

    async def send_worker(self):
        """
        Send the messages one after another, the runs do not wait for it.
        """
        while True:
            await self._send(await self.messages.get())


class WebhookField:
    """
    Address for the messages about runs with a check of it.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.webhook: RunWebhook = RunWebhook(state)
        self.row: FoldedRow = FoldedRow()
        self.address_input: ui.input | None = None
        self.check_button: ui.button | None = None
        self.label: ui.label | None = None

    def _show(self, text: str, look: str):
        """
        Show how the last check went.
        """
        self.label.set_text(text)
        self.label.classes(replace=look)

    def _show_words(self):
        """
        Show whether the messages go out, the address itself is a secret.
        """
        address: str = self.store.settings.webhook_url
        problem: str = self.webhook.find_problem(address) if address else ''
        setting: SettingText = SettingText(
            text=say('messages|On') if address else say('messages|Off'),
            note=say(WEBHOOK_NOTE),
            tone='' if address else 'muted',
        )
        if problem:
            setting = setting._replace(text=say_finished(problem), tone='bad')
        self.row.show(setting)

    def _save(self, address: str):
        """
        Save a typed address, an empty one turns the messages off.
        """
        address = address.strip()
        self.store.update_settings({'webhook_url': address})
        if self.label.is_deleted:
            return

        problem: str = self.webhook.find_problem(address) if address else ''
        self._show(text=say_finished(problem), look='bad')
        self._show_words()

    async def _check(self):
        """
        Send a message to the typed address.
        """
        self.state.typed_saves.flush()
        self.check_button.set_enabled(False)
        problem: str = await self.webhook.check(
            self.address_input.value.strip(),
        )
        if self.label.is_deleted:
            return

        self.check_button.set_enabled(True)
        self._show(
            text=problem or say('It works: a message has arrived.'),
            look='bad' if problem else 'ok',
        )

    def render(self):
        """
        Add the row to the current container.
        """
        with self.row.add(title=say('Messages about AI tasks'), part='webhook'):
            ui.label(say(WEBHOOK_TEXT))
            with ui.element('div').classes('sheet-line'):
                self.address_input = ui.input(
                    value=self.store.settings.webhook_url,
                    placeholder='https://',
                    password=True,
                    password_toggle_button=True,
                ).classes('col')
                self.address_input.props('autocomplete=off')
                PropertySheet.name_control(
                    control=self.address_input,
                    title=say('Address for the messages'),
                )
                self.check_button = Buttons.default(
                    say('Check'),
                    on_click=self._check,
                )
                self.check_button.bind_enabled_from(
                    self.address_input,
                    'value',
                    backward=lambda address: bool(address.strip()),
                )
            ui.label(say(WEBHOOK_IP_HINT)).classes('hint')
            self.label = ui.label()
            with ui.element('div').classes('sheet-line links'):
                for name, url in WEBHOOK_HELP_URL_BY_NAME.items():
                    ui.link(
                        say('Get the address in {name}', name=name),
                        url,
                        new_tab=True,
                    )
        self.address_input.on_value_change(partial(self._show, text='', look=''))
        self.state.typed_saves.follow(
            control=self.address_input,
            save=self._save,
        )
        self._show_words()
