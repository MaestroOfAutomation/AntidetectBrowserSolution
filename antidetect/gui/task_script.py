from nicegui import ui

from antidetect.ai.structures import AiTask
from antidetect.constants import TOKEN_COOKIE
from antidetect.gui.constants import (
    AI_TASKS_GUIDE_URL,
    API_GUIDE_URL,
    CONNECT_TOKEN_TEXT,
    EXAMPLE_HOST,
    EXAMPLE_TASK_ID,
    EXAMPLE_TASK_TITLE,
    TASK_SCRIPT_BY_CLIENT,
    TASK_SCRIPT_HINT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.structures import ScriptExample
from antidetect.gui.widgets import Buttons, CodeBlock, Segments


class TaskScriptDialog:
    """
    Script that starts a task, for each client.
    """

    def __init__(self):
        self.client: str = next(iter(TASK_SCRIPT_BY_CLIENT))
        self.host: str = ''
        self.task: AiTask = AiTask()
        self.code_box: ui.element | None = None

    def fill_example(self, example: str) -> str:
        """
        Put the address of the app and the task into an example.
        """
        title: str = Formatter.cut(text=self.task.title, limit=70)

        return (
            example.replace(EXAMPLE_HOST, self.host)
            .replace(EXAMPLE_TASK_ID, self.task.task_id)
            .replace(EXAMPLE_TASK_TITLE, title)
        )

    def _show_code(self):
        """
        Show the script of the picked client.
        """
        example: ScriptExample = TASK_SCRIPT_BY_CLIENT[self.client]
        self.code_box.clear()
        with self.code_box:
            CodeBlock.add(
                self.fill_example(example.code),
                language=example.language,
            )

    def _pick_client(self, client: str):
        """
        Show the script of another client.
        """
        self.client = client
        self._show_code()

    def show(self, task: AiTask):
        """
        Show the script for a task.
        """
        self.task = task
        self.host = ui.context.client.request.headers['host']
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog connect'):
            ui.label(say('Start this task from a script')).classes('dialog-title')
            Segments(
                titles={client: client for client in TASK_SCRIPT_BY_CLIENT},
                on_pick=self._pick_client,
                label=say('Client'),
            ).render(self.client)
            self.code_box = ui.element('div').classes('w-full')
            ui.label(say(TASK_SCRIPT_HINT)).classes('hint')
            if TOKEN_COOKIE in ui.context.client.request.cookies:
                ui.label(say(CONNECT_TOKEN_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                with ui.element('div').classes('sheet-line toggles'):
                    ui.link(say('Python library'), AI_TASKS_GUIDE_URL, new_tab=True)
                    ui.link(say('API guide'), API_GUIDE_URL, new_tab=True)
                ui.element('div').classes('space')
                Buttons.primary(say('Close'), on_click=dialog.close)
        dialog.on('hide', dialog.delete)
        self._show_code()
        dialog.open()
