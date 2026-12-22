import asyncio
import random
from collections.abc import Callable
from typing import Any

from patchright._impl._dialog import Dialog
from patchright._impl._errors import Error as PlaywrightError

from antidetect.constants import DIALOG_ANSWER_MAX_S, DIALOG_ANSWER_MIN_S


class DialogGuard:
    """
    Answers alert(), confirm(), prompt() and beforeunload that no listener of the script takes.

    patchright without a listener closes them in 10-75 ms, and the page measures that time.
    """

    def __init__(self, context: Any, waits_for_person: bool, has_cdp: bool):
        self.context: Any = context._impl_obj
        self.waits_for_person: bool = waits_for_person
        self.has_cdp: bool = has_cdp
        self.task_by_dialog: dict[Dialog, asyncio.Task] = {}

    async def answer(self, dialog: Dialog):
        """
        Close a dialog after the time a person needs to read it.
        """
        answer_s: float = random.uniform(
            DIALOG_ANSWER_MIN_S,
            DIALOG_ANSWER_MAX_S,
        )
        if self.has_cdp:
            # A client of the CDP port sees the same dialog and answers it within this time.
            answer_s += DIALOG_ANSWER_MAX_S
        await asyncio.sleep(answer_s)
        try:
            if dialog.type == 'beforeunload':
                await dialog.accept()
            else:
                await dialog.dismiss()

        except PlaywrightError:
            # A client of the CDP port answered, or the page is gone.
            return

    def receive(self, dialog: Dialog):
        """
        Leave a dialog to the person at the window or to the script, answer it otherwise.
        """
        listeners: list[Callable] = self.context.listeners('dialog')
        if dialog.page:
            listeners += dialog.page.listeners('dialog')
        if self.waits_for_person or listeners != [self.receive]:
            return

        self.task_by_dialog[dialog] = self.context._loop.create_task(
            self.answer(dialog),
        )

    def forget(self, dialog: Dialog):
        """
        Drop the answer to a closed dialog: Chrome would take it for the next dialog of the page.
        """
        task: asyncio.Task | None = self.task_by_dialog.pop(dialog, None)
        if task:
            task.cancel()

    def cancel(self, _: Any):
        """
        Drop the answers of a browser that is gone.
        """
        for dialog in list(self.task_by_dialog):
            self.forget(dialog)

    def attach(self):
        """
        Listen to the dialogs of the context: patchright closes a dialog without a listener itself.
        """
        self.context.on('dialog', self.receive)
        self.context.on('dialogclosed', self.forget)
        self.context.once('close', self.cancel)
