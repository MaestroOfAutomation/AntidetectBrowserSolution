import re
from typing import NamedTuple

from antidetect.ai.constants import FIELD_ROLES, FORM_ROLES
from antidetect.ai.page_reader import PageReader
from antidetect.ai.structures import PageElement, PageView

PressKey = tuple[str, str, tuple[str, ...]]


class Press(NamedTuple):
    """
    Press of a control in words, with what the fields of its page held.
    """
    step: str
    element: PageElement | None
    view: PageView
    fields: tuple[str, ...]
    empty_fields: tuple[str, ...]
    has_password: bool

    @property
    def key(self) -> PressKey:
        """
        Return what makes two presses the same order.
        """
        return self.view.url, self.step, self.fields

    @property
    def form(self) -> tuple[str, ...]:
        """
        Return all fields of the page, the ones that were left empty last.
        """
        return *self.fields, *(f'{field} = ""' for field in self.empty_fields)

    @property
    def is_button(self) -> bool:
        """
        Check if a press can send something, Enter and a place of the screenshot too.
        """
        return not self.element or self.element.role == 'button'

    def is_on(self, view: PageView) -> bool:
        """
        Check if a page still has the control that was pressed.
        """
        if not self.element:
            return True

        control: tuple[str, str] = (self.element.title, self.element.nearby)

        return any(
            (other.title, other.nearby) == control
            for other in view.elements
        )


class PressBook:
    """
    Memory of the presses of a run that would send the same order twice.
    """

    def __init__(self, reader: PageReader):
        self.reader: PageReader = reader
        self.last: Press | None = None
        self.is_followed: bool = True
        self.sent_keys: set[PressKey] = set()
        self.lines: list[str] = []
        self.double_step: str = ''
        self.shown_form: tuple[str, ...] = ()
        self.left_fields: set[str] = set()
        self.max_fields: int = 40
        self.max_empty_fields: int = 12
        self.max_choices: int = 20
        self.choice_length: int = 60
        self.max_lines: int = 16

    @staticmethod
    def _join_words(text: str) -> set[str]:
        """
        Return the words of a text, neighbours as one too: 'E-mail' -> 'e', 'mail', 'email'.
        """
        words: list[str] = re.findall(r'[^\W_]+', text.casefold())

        return {
            ''.join(words[start:end])
            for start in range(len(words))
            for end in range(start + 1, len(words) + 1)
        }

    def _list_form(
        self,
        fields: list[PageElement],
        element: PageElement | None,
    ) -> list[PageElement]:
        """
        Return the elements from the first filled field to the pressed button.
        """
        if not fields:
            return []

        # Shops have 'Your email' for their news below the form, on every page.
        refs: list[str] = [other.ref for other in self.reader.elements]
        start: int = refs.index(fields[0].ref)
        last_ref: str = fields[-1].ref
        if element and element.ref in refs[start:]:
            last_ref = element.ref

        return self.reader.elements[start:refs.index(last_ref)]

    def generate_press(
        self,
        step: str,
        element: PageElement | None,
        view: PageView,
    ) -> Press:
        """
        Generate a press with the state of the page before it.
        """
        fields: list[PageElement] = [
            field
            for field in self.reader.elements
            if field.role in FORM_ROLES and (field.value or field.marks)
        ]
        field_texts: tuple[str, ...] = tuple(
            self.reader.describe_field(field)
            for field in fields[:self.max_fields]
        )
        empty_fields: list[PageElement] = [
            field
            for field in self._list_form(fields=fields, element=element)
            if field.role in FIELD_ROLES and not field.value and not field.marks
        ]
        empty_texts: tuple[str, ...] = tuple(
            self.reader.describe_field(field)
            for field in empty_fields[:self.max_empty_fields]
        )

        return Press(
            step=step,
            element=element,
            view=view,
            fields=field_texts,
            empty_fields=empty_texts,
            has_password=any(
                self.reader.is_secret_field(field)
                for field in fields
            ),
        )

    def is_repeated(self, press: Press) -> bool:
        """
        Check if the site has gone on after the same press before.
        """
        return press.key in self.sent_keys

    def follow(self, view: PageView):
        """
        Remember the last press as sent when the site has gone on after it.
        """
        press: Press | None = self.last
        if self.is_followed or view is press.view:
            return

        self.is_followed = True
        has_sent: bool = self.reader.watch.has_sent
        is_next_page: bool = view.url != press.view.url
        is_gone: bool = has_sent and not press.is_on(view)
        if not press.is_button or not (is_next_page or is_gone):
            return

        # A site asks to log in again when a session has ended: that is no second order.
        is_order: bool = has_sent and not press.has_password
        if is_order:
            self.double_step = press.step if self.is_repeated(press) else ''
        self.sent_keys.add(press.key)

    def is_unanswered(self, press: Press) -> bool:
        """
        Check if the site can still take the last press and this one sends the same.
        """
        if not self.last or not self.reader.watch.is_unanswered():
            return False

        # A site gets the same form from Enter in a field and from the button beside it.
        is_form: bool = (
            press.is_button
            and self.last.is_button
            and press.fields == self.last.fields
        )

        return press.step == self.last.step or is_form

    def _list_choices(self, press: Press) -> list[str]:
        """
        Return what stands beside the same control elsewhere on a page: 'Desk lamp, $29.99'.
        """
        if not press.element or not press.element.nearby:
            return []

        control: tuple[str, str] = (press.element.role, press.element.name)
        choices: list[str] = [
            other.nearby[:self.choice_length]
            for other in press.view.elements
            if (other.role, other.name) == control
            and other.nearby not in ('', press.element.nearby)
        ]

        return list(dict.fromkeys(choices))[:self.max_choices]

    def _generate_line(self, press: Press) -> str:
        """
        Generate a press for the check of a run, '' when its step says all.
        """
        parts: list[str] = []
        choices: list[str] = self._list_choices(press)
        if choices:
            parts.append(f'the others there: {" | ".join(choices)}')
        if press.is_button and press.fields:
            is_same: bool = press.form == self.shown_form
            parts.append(f'fields: {"the same" if is_same else "; ".join(press.form)}')

        return f'{press.step}. {". ".join(parts)}' if parts else ''

    def add(self, press: Press):
        """
        Remember a press.
        """
        line: str = self._generate_line(press)
        if line:
            self.lines.append(line)
        if press.is_button:
            self.shown_form = press.form
            self.left_fields.update(press.empty_fields)
        self.last = press
        self.is_followed = False

    def find_left_value(self, steps: str) -> str | None:
        """
        Return the value of the task whose field was left empty and that no step has typed.
        """
        labels: set[str] = {
            label
            for field in self.left_fields
            if field not in steps
            for label in self._join_words(field)
        }
        typed_text: str = steps.casefold()
        for name, value in self.reader.book.text_by_name.items():
            # A site has two fields for 'Ann Lee'.
            is_typed: bool = f'{{{name}}}' in steps or all(
                word in typed_text
                for word in value.casefold().split()
            )
            label: str = ''.join(re.findall(r'[^\W_]+', name.casefold()))
            if label in labels and not is_typed:
                return name

        return None

    def generate_proof(self) -> str:
        """
        Return the last presses for the check of a run.
        """
        return '\n'.join(self.lines[-self.max_lines:])
