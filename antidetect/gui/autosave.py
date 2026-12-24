from collections.abc import Callable
from time import monotonic

from loguru import logger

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
    ):
        self.read: Callable[[], FormValues] = read
        self.write: Callable[[dict[str, object]], dict[str, object]] = write
        self.load: Callable[[set[str]], None] = load
        self.typed_fields: frozenset[str] = typed_fields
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
