import re
from collections.abc import Sequence
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.constants import OUTCOME_COLUMNS
from antidetect.ai.result_files import ResultTable
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, AiTask, ResultChoice, ResultFormat
from antidetect.gui.constants import (
    RESULT_FIELDS_HINT,
    RESULT_FORMAT_HINT_BY_NAME,
    RESULT_FORMAT_TITLES,
    RESULT_MEDIA_TYPE_BY_FORMAT,
    RESULT_SECRET_TEXT,
    RESULT_SEPARATOR_TITLES,
    SECRET_DOTS,
)
from antidetect.gui.language import say, say_titles
from antidetect.gui.widgets import Buttons, PropertySheet, Segments


class ResultExport:
    """
    Choice of the runs, the fields and the format of a file with results.
    """

    def __init__(
        self,
        service: AiService,
        runs: list[AiRun],
        selected_runs: Sequence[AiRun] = (),
        rows_hint: str = '',
    ):
        self.service: AiService = service
        self.shown_runs: list[AiRun] = runs
        self.selected_runs: Sequence[AiRun] = selected_runs
        self.rows_hint: str = rows_hint
        self.last_runs: list[AiRun] = self._list_last_runs(runs)
        self.takes_last: bool = not any(run.is_planned for run in runs)
        self.runs: list[AiRun] = self._choose_runs(
            is_selected=bool(selected_runs),
        )
        self.table: ResultTable = ResultTable(self.runs)
        self.choice: ResultChoice = self._read_choice()
        self.preview_count: int = 3
        self.button_by_column: dict[str, ui.button] = {}
        self.number_by_column: dict[str, ui.label] = {}
        self.dialog: ui.dialog | None = None
        self.fields_box: ui.element | None = None
        self.last_box: ui.element | None = None
        self.last_hint: ui.label | None = None
        self.format_hint: ui.label | None = None
        self.separator_row: ui.element | None = None
        self.preview_label: ui.label | None = None
        self.secret_label: ui.label | None = None
        self.copy_button: ui.button | None = None
        self.download_button: ui.button | None = None

    @staticmethod
    def _list_last_runs(runs: list[AiRun]) -> list[AiRun]:
        """
        Return the newest run of each profile in each task.
        """
        last_by_place: dict[tuple[str, str], AiRun] = {}
        for run in runs:
            place: tuple[str, str] = (run.task_id, run.profile_id)
            other: AiRun | None = last_by_place.get(place)
            if not other or run.created_at > other.created_at:
                last_by_place[place] = run
        last_ids: set[str] = {run.run_id for run in last_by_place.values()}

        return [run for run in runs if run.run_id in last_ids]

    def _choose_runs(self, is_selected: bool) -> list[AiRun]:
        """
        Return the runs that go into the file.
        """
        if is_selected:
            return list(self.selected_runs)

        return self.last_runs if self.takes_last else self.shown_runs

    def _find_task(self) -> AiTask | None:
        """
        Return the task of the runs, None when they belong to several.
        """
        task_ids: set[str] = {run.task_id for run in self.runs}

        if len(task_ids) != 1:
            return None

        return self.service.task_by_id.get(task_ids.pop())

    def _list_usual_columns(self, file_format: ResultFormat) -> list[str]:
        """
        Return the fields of an export without a choice.
        """
        columns: list[str] = [
            'profile',
            *self.table.title_by_value_column,
            *self.table.title_by_found_column,
        ]
        # 'ann@mail.example:Kq7' goes on into another program, an outcome would be in its way.
        if file_format is ResultFormat.LINES:
            return columns

        return columns + [
            column
            for column in OUTCOME_COLUMNS
            if any(line[column] for line in self.table.lines)
        ]

    def _fit_columns(
        self,
        columns: list[str],
        file_format: ResultFormat,
    ) -> list[str]:
        """
        Return the chosen fields that the runs have, the usual ones without any.
        """
        known_columns: set[str] = set(self.table.columns)

        return [
            column
            for column in columns
            if column in known_columns
        ] or self._list_usual_columns(file_format)

    def _read_choice(self) -> ResultChoice:
        """
        Read the choice of the last export of the task.
        """
        task: AiTask | None = self._find_task()
        choice: ResultChoice = task.result_choice if task else ResultChoice()

        columns: list[str] = self._fit_columns(
            columns=choice.columns,
            file_format=choice.file_format,
        )

        return choice.model_copy(update={'columns': columns})

    def _is_usual(self) -> bool:
        """
        Check if the person has left the fields as they were.
        """
        usual_columns: list[str] = self._list_usual_columns(
            self.choice.file_format,
        )

        return self.choice.columns == usual_columns

    def _remember(self):
        """
        Keep the choice for the next export of the task.
        """
        task: AiTask | None = self._find_task()
        if not task:
            return

        columns: list[str] = []
        if not self._is_usual():
            known_columns: set[str] = set(self.table.columns)
            # Trap: failed runs have no 'found: price', a file of them must not forget it.
            columns = self.choice.columns + [
                column
                for column in task.result_choice.columns
                if column not in known_columns
            ]
        choice: ResultChoice = self.choice.model_copy(update={'columns': columns})
        if choice != task.result_choice:
            task.result_choice = choice
            self.service.save_task(task)

    def _generate_file_name(self) -> str:
        """
        Generate the name of the file: 'Sofas in Berlin' -> 'sofas-in-berlin.csv'.
        """
        task: AiTask | None = self._find_task()
        name: str = re.sub(r'[^\w.-]+', '-', task.name.lower() if task else '')

        return f'{name[:60].strip("-.") or "ai-automation"}.{self.choice.file_format}'

    def _show(self):
        """
        Show the pressed fields and the beginning of the file.
        """
        columns: list[str] = self.choice.columns
        for column, button in self.button_by_column.items():
            is_pressed: bool = column in columns
            button.classes(add='pressed') if is_pressed else button.classes(remove='pressed')
            button.props['aria-pressed'] = 'true' if is_pressed else 'false'
            number: str = str(columns.index(column) + 1) if is_pressed else ''
            self.number_by_column[column].set_text(number)
        file_format: ResultFormat = self.choice.file_format
        self.format_hint.set_text(say(RESULT_FORMAT_HINT_BY_NAME[file_format]))
        self.separator_row.set_visibility(file_format is ResultFormat.LINES)
        preview: ResultTable = ResultTable(
            self.runs[:self.preview_count],
            secret_text=SECRET_DOTS,
        )
        self.preview_label.set_text(preview.generate_text(self.choice) if columns else '')
        self.preview_label.set_visibility(bool(columns))
        secret_columns: set[str] = self.table.secret_columns & set(columns)
        self.secret_label.set_visibility(bool(secret_columns))
        self.copy_button.props['data-copy'] = self.table.generate_text(self.choice)
        self.copy_button.props['data-copy-note'] = say(
            'Copied {count} runs',
            count=len(self.runs),
        )
        for button in (self.copy_button, self.download_button):
            button.set_enabled(bool(columns))
            button.update()

    def _press(self, column: str):
        """
        Add a field to the end of the file or take it out.
        """
        if column in self.choice.columns:
            self.choice.columns.remove(column)
        else:
            self.choice.columns.append(column)
        self._show()

    def _choose_fields(self, columns: list[str]):
        """
        Take all fields or none.
        """
        self.choice.columns = list(columns)
        self._show()

    def _choose_all_fields(self):
        """
        Press every field that the runs have.
        """
        self._choose_fields(self.table.columns)

    def _pick_format(self, file_format: str):
        """
        Show the results in another format.
        """
        is_usual: bool = self._is_usual()
        self.choice.file_format = ResultFormat(file_format)
        if is_usual:
            self.choice.columns = self._list_usual_columns(
                self.choice.file_format,
            )
        elif self.choice.file_format is ResultFormat.LINES:
            self.choice.columns = [
                column
                for column in self.choice.columns
                if column not in OUTCOME_COLUMNS
            ]
        self._show()

    def _pick_separator(self, separator: str):
        """
        Put another sign between the fields of a line.
        """
        self.choice.separator = separator
        self._show()

    def _add_field_group(self, title: str, title_by_column: dict[str, str]):
        """
        Add a button for each field of a group.
        """
        with PropertySheet.add_row(title), ui.element('div').classes('field-picks'):
            for column, column_title in title_by_column.items():
                button: ui.button = ui.button(
                    column_title,
                    color=None,
                    on_click=partial(self._press, column),
                )
                button.props('flat no-caps').classes('field-pick')
                with button:
                    self.number_by_column[column] = ui.label().classes('count')
                self.button_by_column[column] = button

    def _add_fields(self):
        """
        Add the fields in groups, those that few people need under a link.
        """
        self.button_by_column = {}
        title_by_column: dict[str, str] = say_titles(
            self.table.title_by_run_column,
        )
        usual_titles: dict[str, str] = {
            column: title_by_column.pop(column)
            for column in ('profile', *OUTCOME_COLUMNS, 'started')
        }
        groups: list[tuple[str, dict[str, str]]] = [
            (say('Values'), self.table.title_by_value_column),
            (say('Found'), self.table.title_by_found_column),
            (say('Run'), usual_titles),
        ]
        for group_title, group_titles in groups:
            if group_titles:
                self._add_field_group(
                    title=group_title,
                    title_by_column=group_titles,
                )
        with PropertySheet.add_row(''):
            toggle_box: ui.element = ui.element('div')
        with ui.element('div').classes('sheet') as more_sheet:
            self._add_field_group(title='', title_by_column=title_by_column)
        with toggle_box:
            PropertySheet.add_toggle(
                say('More fields'),
                sheet=more_sheet,
                is_open=bool(title_by_column.keys() & set(self.choice.columns)),
            )

    def _take_runs(self, is_selected: bool):
        """
        Put other runs into the file, the fields that the person has pressed stay.
        """
        is_usual: bool = self._is_usual()
        self.runs = self._choose_runs(is_selected)
        self.table = ResultTable(self.runs)
        self.choice.columns = self._fit_columns(
            columns=[] if is_usual else self.choice.columns,
            file_format=self.choice.file_format,
        )
        self.fields_box.clear()
        with self.fields_box:
            self._add_fields()
        self.last_box.set_visibility(
            not is_selected and len(self.last_runs) < len(self.shown_runs),
        )
        self.last_hint.set_text(
            say(
                '{count} of {total} runs',
                count=len(self.runs),
                total=len(self.shown_runs),
            ),
        )
        self._show()

    def _pick_rows(self, rows: str):
        """
        Take the selected runs or all that the table shows.
        """
        self._take_runs(is_selected=rows == 'selected')

    def _switch_last(self, event: ValueChangeEventArguments):
        """
        Take the last run of each profile or the earlier ones too.
        """
        self.takes_last = event.value
        self._take_runs(is_selected=False)

    def _download(self):
        """
        Give the file to the browser of the user.
        """
        ui.download.content(
            self.table.generate_file(self.choice),
            filename=self._generate_file_name(),
            media_type=RESULT_MEDIA_TYPE_BY_FORMAT[self.choice.file_format],
        )
        self._remember()

    def _add_rows_choice(self):
        """
        Add the choice between the selected runs and all that the table shows.
        """
        all_title: str = say('All {count} shown', count=len(self.shown_runs))
        with PropertySheet.add_row(say('Runs')):
            if self.selected_runs:
                Segments(
                    titles={
                        'selected': say('{count} selected', count=len(self.selected_runs)),
                        'all': all_title,
                    },
                    on_pick=self._pick_rows,
                    label=say('Runs'),
                ).render('selected')
            else:
                ui.label(all_title)
                if self.rows_hint:
                    ui.label(self.rows_hint).classes('hint')
            with ui.element('div').classes('sheet-line') as self.last_box:
                ui.switch(
                    say('Only the last run of each profile'),
                    value=self.takes_last,
                    on_change=self._switch_last,
                )
                self.last_hint = ui.label().classes('hint')

    def _add_format_choice(self):
        """
        Add the choice of the format with the sign between the fields of a line.
        """
        with PropertySheet.add_row(say('Format')):
            Segments(
                titles=say_titles(RESULT_FORMAT_TITLES),
                on_pick=self._pick_format,
                label=say('Format'),
            ).render(self.choice.file_format)
            self.format_hint = ui.label().classes('hint')
        with PropertySheet.add_row(say('Between fields')) as self.separator_row:
            Segments(
                titles=say_titles(RESULT_SEPARATOR_TITLES),
                on_pick=self._pick_separator,
                label=say('Between fields'),
            ).render(self.choice.separator)

    def show(self):
        """
        Open the choice in a dialog.
        """
        with ui.dialog() as self.dialog, ui.card().props('flat').classes('dialog export'):
            ui.label(say('Export the results')).classes('dialog-title')
            with ui.element('div').classes('sheet'):
                self._add_rows_choice()
                self.fields_box = ui.element('div').classes('sheet')
                with PropertySheet.add_row(''), ui.element('div').classes('sheet-line'):
                    Buttons.link(say('All fields'), on_click=self._choose_all_fields)
                    Buttons.link(say('No fields'), on_click=lambda: self._choose_fields([]))
                    ui.label(say(RESULT_FIELDS_HINT)).classes('hint')
                self._add_format_choice()
            self.preview_label = ui.label().classes('mono export-preview')
            self.secret_label = ui.label(say(RESULT_SECRET_TEXT)).classes('hint warn')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Close'), on_click=self.dialog.close)
                self.copy_button = Buttons.default(say('Copy'), on_click=self._remember)
                self.download_button = Buttons.primary(
                    say('Download'),
                    on_click=self._download,
                )
        self._take_runs(is_selected=bool(self.selected_runs))
        self.dialog.on('hide', self.dialog.delete)
        self.dialog.open()
