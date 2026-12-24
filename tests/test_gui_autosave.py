from pathlib import Path

import pytest

from antidetect.gui import autosave as autosave_module
from antidetect.gui.autosave import Autosave
from antidetect.gui.structures import FormValues
from antidetect.store import DuplicateNameError


class Form:
    """Форма из имени (текст) и цвета (выбор), у которой имя 'bad' не проходит проверку."""

    def __init__(self):
        self.fields: dict[str, object] = {'name': 'one', 'color': 'red'}
        self.stored: dict[str, object] = dict(self.fields)
        self.is_disk_full: bool = False

    def read(self) -> FormValues:
        values = dict(self.fields)
        problems = {}
        if values['name'] == 'bad':
            del values['name']
            problems['name'] = 'This name is taken.'

        return FormValues(values=values, problems=problems)

    def write(self, changes: dict[str, object]) -> dict[str, object]:
        if self.is_disk_full:
            raise PermissionError(13, 'Permission denied', '/data/.tmp-1x')

        old_values = {name: self.stored[name] for name in changes}
        self.stored.update(changes)

        return old_values

    def load(self, names: set[str]):
        self.fields.update({name: self.stored[name] for name in names})


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Часы, которые идут только по команде теста."""
    now = [100.0]
    monkeypatch.setattr(autosave_module, 'monotonic', lambda: now[0])

    return now


@pytest.fixture
def form() -> Form:
    """Форма, где всё сохранено."""
    return Form()


@pytest.fixture
def autosave(form: Form) -> Autosave:
    """Автосохранение открытой формы."""
    saver = Autosave(read=form.read, write=form.write, load=form.load, typed_fields=frozenset({'name'}))
    saver.accept()

    return saver


def test_typed_text_waits_for_pause(autosave: Autosave, form: Form, clock: list[float]):
    """Текст сохраняется через 0,6 с после последней буквы, а не после каждой."""
    form.fields['name'] = 'tw'
    autosave.save_if_due()
    clock[0] += 0.5
    form.fields['name'] = 'two'
    autosave.save_if_due()
    clock[0] += 0.5
    autosave.save_if_due()
    assert form.stored['name'] == 'one'
    clock[0] += 0.2
    autosave.save_if_due()
    assert form.stored['name'] == 'two'


def test_choice_is_saved_at_once(autosave: Autosave, form: Form, clock: list[float]):
    """Выбор из списка сохраняется сразу."""
    form.fields['color'] = 'blue'
    autosave.save_if_due()
    assert form.stored['color'] == 'blue'


def test_bad_field_does_not_block_others(autosave: Autosave, form: Form):
    """Плохое поле не сохраняется и остаётся с причиной, остальные сохраняются."""
    form.fields.update({'name': 'bad', 'color': 'blue'})
    autosave.flush()
    assert form.stored == {'name': 'one', 'color': 'blue'}
    assert autosave.problem == 'This name is taken.'
    assert form.fields['name'] == 'bad'


def test_undo_one_step_for_one_text(autosave: Autosave, form: Form):
    """Undo возвращает текст, каким он был до правки, а не до последней буквы, и не теряет ввод до паузы."""
    for name in ('tw', 'two'):
        form.fields['name'] = name
        autosave.flush()
    form.fields['name'] = 'two words'
    autosave.undo()
    assert form.stored['name'] == form.fields['name'] == 'one'
    assert not autosave.steps


def test_failed_write_is_shown_and_repeated(autosave: Autosave, form: Form, clock: list[float]):
    """Если диск не принял запись, причина видна, а попытка повторяется сама."""
    form.is_disk_full = True
    form.fields['color'] = 'blue'
    autosave.save_if_due()
    assert autosave.problem == f'Permission denied: {Path("/data")}'
    form.is_disk_full = False
    autosave.save_if_due()
    assert form.stored['color'] == 'red'
    clock[0] += 5.1
    autosave.save_if_due()
    assert (form.stored['color'], autosave.problem) == ('blue', '')


def test_name_taken_meanwhile_gives_reason(form: Form):
    """Имя, которое занял скрипт между проверкой и записью, не роняет форму."""

    def refuse(changes: dict[str, object]) -> dict[str, object]:
        raise DuplicateNameError('Profile two already exists')

    autosave = Autosave(read=form.read, write=refuse, load=form.load, typed_fields=frozenset({'name'}))
    autosave.accept()
    form.fields['name'] = 'two'
    autosave.flush()
    assert autosave.problem == 'Profile two already exists'
