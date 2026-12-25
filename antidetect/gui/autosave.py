import asyncio
from collections.abc import Callable
from functools import partial
from time import monotonic

from loguru import logger
from nicegui import app, background_tasks
from nicegui.elements.mixins.value_element import ValueElement
from nicegui.events import ValueChangeEventArguments

from antidetect.gui.formatter import Formatter
from antidetect.gui.structures import FormValues
from antidetect.store import (
    DuplicateNameError,
    DuplicateProxyError,
    ProfileNotFoundError,
    ProxyNotFoundError,
)

SAVE_ERRORS: tuple[type[Exception], ...] = (
    DuplicateNameError,
    DuplicateProxyError,
    OSError,
    ProfileNotFoundError,
    ProxyNotFoundError,
)


class TypedSaves:
    """
    Saves of texts that a person types into a field without a form, after a pause.
    """

    def __init__(self):
        self.pause_s: float = 0.7
        self.value_by_save: dict[Callable[[object], None], object] = {}
        self.timer: asyncio.Task[None] | None = None

    def flush(self):
        """
        Save every typed text now, a full disk does not stop the others.
        """
        value_by_save: dict[Callable[[object], None], object] = (
            self.value_by_save
        )
        self.value_by_save = {}
        for save, value in value_by_save.items():
            try:
                save(value)

            except OSError as error:
                app.handle_exception(error)

    async def _save_later(self):
        """
        Save the typed texts after a pause.
        """
        await asyncio.sleep(self.pause_s)
        self.flush()

    def _keep(
        self,
        save: Callable[[object], None],
        event: ValueChangeEventArguments,
    ):
        """
        Keep a typed text until the pause.
        """
        self.value_by_save[save] = event.value
        if self.timer:
            self.timer.cancel()
        self.timer = background_tasks.create(
            self._save_later(),
            context=event.client,
        )

    def follow(self, control: ValueElement, save: Callable[[object], None]):
        """
        Save what the person types into a field.
        """
        # Trap: 'debounce' of q-input keeps the last letters in the browser until its pause ends.
        control.on_value_change(partial(self._keep, save))
        control.on('blur', self.flush)


class Autosave:
    """
    Saves of the changed fields of a form, a typed text after a pause, with the steps back.
    """

    def __init__(
        self,
        read: Callable[[], FormValues],
        write: Callable[[dict[str, object]], dict[str, object]],
        load: Callable[[set[str]], None],
        typed_fields: frozenset[str],
        take_typed: Callable[[], object] | None = None,
    ):
        self.read: Callable[[], FormValues] = read
        self.write: Callable[[dict[str, object]], dict[str, object]] = write
        self.load: Callable[[set[str]], None] = load
        self.typed_fields: frozenset[str] = typed_fields
        self.take_typed: Callable[[], object] | None = take_typed
        self.pause_s: float = 0.6
        self.retry_interval_s: float = 5.0
        self.saved: dict[str, object] = {}
        self.problems: dict[str, str] = {}
        self.steps: list[dict[str, object]] = []
        self.error: str = ''
        self.seen_changes: dict[str, object] = {}
        self.due_at: float = 0.0

    @property
    def problem(self) -> str:
        """
        Return why the form is not saved as a whole, empty when it is.
        """
        return self.error or next(iter(self.problems.values()), '')

    def _find_changes(self) -> dict[str, object]:
        """
        Return the valid fields of the form that differ from the saved ones.
        """
        form_values: FormValues = self.read()
        self.problems = form_values.problems

        return {
            name: value
            for name, value in form_values.values.items()
            if value != self.saved.get(name)
        }

    def accept(self, names: set[str] | None = None):
        """
        Take the named fields of the form as saved, all of them without names.
        """
        form_values: FormValues = self.read()
        self.problems = form_values.problems
        self.saved.update({
            name: value
            for name, value in form_values.values.items()
            if names is None or name in names
        })

    def _remember_step(self, old_values: dict[str, object]):
        """
        Remember the values before a save, one step for a text typed with pauses.
        """
        names: set[str] = set(old_values)
        if (
            self.steps
            and names <= self.typed_fields
            and set(self.steps[-1]) == names
        ):
            return

        self.steps.append(old_values)

    def _save(self, changes: dict[str, object]):
        """
        Save changed fields, keep the reason when they are not saved.
        """
        try:
            old_values: dict[str, object] = self.write(changes)

        except SAVE_ERRORS as error:
            logger.warning('Change not saved', error=str(error))
            self.error = Formatter.save_error(error)
            self.due_at = monotonic() + self.retry_interval_s
            return

        self.error = ''
        self.saved.update(changes)
        self._remember_step(old_values)

    def flush(self):
        """
        Save the valid changes of the form now.
        """
        changes: dict[str, object] = self._find_changes()
        self.seen_changes = changes
        if changes:
            self._save(changes)

    def finish(self):
        """
        Save the form with the texts that wait for Enter before its page goes away.
        """
        if self.take_typed:
            try:
                self.take_typed()

            except OSError as error:
                logger.warning('Typed text not saved', error=str(error))

        self.flush()

    def save_if_due(self):
        """
        Save a choice at once and a typed text after a pause.
        """
        changes: dict[str, object] = self._find_changes()
        if not changes:
            self.seen_changes = {}
            self.error = ''
            return

        if changes != self.seen_changes:
            self.seen_changes = changes
            self.due_at = monotonic()
            if changes.keys() <= self.typed_fields:
                self.due_at += self.pause_s
        if monotonic() >= self.due_at:
            self._save(changes)

    def restore(self, old_values: dict[str, object]):
        """
        Save old values again and put them into the form.
        """
        names: set[str] = set(old_values)
        try:
            self.write(old_values)

        except SAVE_ERRORS as error:
            self.error = Formatter.save_error(error)
            return

        self.error = ''
        self.load(names)
        self.accept(names)

    def undo(self):
        """
        Bring back the values before the last save.
        """
        self.flush()
        if self.steps:
            self.restore(self.steps.pop())
