from collections.abc import Collection
from functools import partial
from pathlib import Path

from nicegui import ui

from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    EntryKind,
    MadeUpValue,
    RunEntry,
    TalkEntry,
)
from antidetect.ai.value_book import ValueBook
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    AFTER_RUN_TITLES,
    MADE_UP_HINT,
    SECRET_DOTS,
    TALK_TITLE_BY_KIND,
    VERDICT_TITLES,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_results import RunResults
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import (
    Buttons,
    FolderOpener,
    PropertySheet,
    Toast,
)


class PictureDialog:
    """
    Screenshots of a run in full size, one after another.
    """

    def __init__(self, pictures: list[tuple[str, str]]):
        self.pictures: list[tuple[str, str]] = pictures
        self.index: int = 0
        self.image: ui.image | None = None
        self.count_label: ui.label | None = None
        self.text_label: ui.label | None = None

    def _show(self):
        """
        Show the screenshot of the current index.
        """
        url, text = self.pictures[self.index]
        self.image.set_source(url)
        self.count_label.set_text(
            say('{index} of {total}', index=self.index + 1, total=len(self.pictures)),
        )
        self.text_label.set_text(text)

    def _move(self, step: int):
        """
        Show the next or the previous screenshot, the last one leads to the first.
        """
        self.index = (self.index + step) % len(self.pictures)
        self._show()

    def show(self, index: int):
        """
        Open the dialog at a screenshot.
        """
        self.index = index
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog history'):
            self.text_label = ui.label().classes('picture-text')
            self.image = ui.image().props('fit=contain').classes('run-picture')
            with ui.element('div').classes('dialog-buttons'):
                self.count_label = ui.label().classes('hint space')
                Buttons.default(say('Previous'), on_click=partial(self._move, -1))
                Buttons.default(say('Next'), on_click=partial(self._move, 1))
                Buttons.close(dialog.close)
        self._show()
        dialog.on('keydown.left', partial(self._move, -1))
        dialog.on('keydown.right', partial(self._move, 1))
        dialog.on('hide', dialog.delete)
        dialog.open()


class RunFacts:
    """
    Groups of names with their values, a password stands there as dots.
    """

    def __init__(self):
        self.revealed_names: set[str] = set()

    def _switch_secret(self, name: str, text: str, label: ui.label):
        """
        Show a password in place of its dots, or the dots again.
        """
        self.revealed_names ^= {name}
        label.set_text(text if name in self.revealed_names else SECRET_DOTS)

    def _add_secret(self, name: str, text: str):
        """
        Add a password as dots with the buttons that show and copy it.
        """
        with ui.element('div').classes('fact-secret'):
            label: ui.label = ui.label(
                text if name in self.revealed_names else SECRET_DOTS,
            )
            label.classes('fact-value')
            Buttons.icon(
                icon='visibility',
                label=say('Show or hide {name}', name=name),
                on_click=partial(self._switch_secret, name, text, label),
            )
            copy_button: ui.button = Buttons.icon(
                icon='content_copy',
                label=say('Copy {name}', name=name),
            )
            copy_button.props['data-copy'] = text

    def add(
        self,
        title: str,
        text_by_name: dict[str, str],
        secret_names: Collection[str] = (),
    ):
        """
        Add a group of names with their values.
        """
        if not text_by_name:
            return

        PropertySheet.add_title(title)
        with ui.element('div').classes('facts'):
            for name, text in text_by_name.items():
                ui.label(name).classes('fact-label')
                if name in secret_names:
                    self._add_secret(name=name, text=text)
                else:
                    ui.label(text).classes('fact-value')


class RunDetails:
    """
    Everything that a run has used and what came out of it, its files, screenshots and its talk.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.facts: RunFacts = RunFacts()
        self.run: AiRun | None = None
        self.shown_text: str = ''
        self.box: ui.element | None = None

    def _list_pictures(self) -> dict[str, str]:
        """
        Return the names of the screenshots with what the AI saw and did there.
        """
        text_by_picture: dict[str, str] = {}
        shown_picture: str = ''
        for entry in self.run.entries:
            shown_picture = entry.picture or shown_picture
            if shown_picture:
                step: str = '' if entry.close_up else RunWords.generate_line(entry)
                words: str = '\n'.join(text for text in (entry.seen, step) if text)
                text: str = text_by_picture.get(shown_picture, '')
                text_by_picture[shown_picture] = f'{text}\n{words}'.strip()
            if entry.close_up:
                text_by_picture[entry.close_up] = f'{entry.text}\n{entry.outcome}'

        return text_by_picture

    def _add_tiles(self):
        """
        Add the screenshots side by side, a click opens one in full size.
        """
        text_by_picture: dict[str, str] = self._list_pictures()
        if not text_by_picture:
            ui.label(say('No screenshots yet.')).classes('muted')
            return

        pictures: list[tuple[str, str]] = [
            (RunPictures.generate_url(run=self.run, name=name), text)
            for name, text in text_by_picture.items()
        ]
        picture_dialog: PictureDialog = PictureDialog(pictures)
        with ui.element('div').classes('picture-grid'):
            for index, (url, text) in enumerate(pictures):
                tile: ui.element = ui.element('button').classes('picture-tile')
                tile.props('type=button')
                tile.on('click', partial(picture_dialog.show, index))
                with tile:
                    ui.image(url).props('loading=lazy ratio=1.6 fit=contain')
                    ui.label(f'{index + 1}. {text}').classes('hint picture-words')

    def _add_files(self):
        """
        Add the files that the run has downloaded.
        """
        if not self.run.files:
            return

        book: ValueBook = RunResults.generate_book(self.run)
        self.facts.add(
            title=say('Files'),
            text_by_name={say('Downloaded'): book.hide('\n'.join(self.run.files))},
        )
        if not self.state.is_local:
            return

        folder: Path = self.service.get_files_folder(self.run)
        with ui.element('div').classes('sheet-line'):
            Buttons.default(
                say('Open the folder'),
                on_click=partial(FolderOpener.open_folder, folder),
            )

    def show_files(self, run: AiRun):
        """
        Show the files and the screenshots of a run in a dialog.
        """
        self.run = run
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog run-pictures'):
            ui.label(say('Files and pictures')).classes('dialog-title')
            with ui.element('div').classes('dialog-part'):
                self._add_files()
                self._add_tiles()
            with ui.element('div').classes('dialog-buttons'):
                ui.element('div').classes('space')
                Buttons.close(dialog.close)
        dialog.on('hide', dialog.delete)
        dialog.open()

    def _show_talk(self):
        """
        Show every question to the AI with its answer in a dialog.
        """
        talk: list[TalkEntry] = self.service.read_talk(self.run)
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog run-pictures'):
            ui.label(say('The whole talk with the AI')).classes('dialog-title')
            with ui.element('div').classes('dialog-part'):
                if not talk:
                    ui.label(say('Nothing was asked yet.')).classes('muted')
                for index, entry in enumerate(talk):
                    title: str = f'{index + 1}. {say(TALK_TITLE_BY_KIND[entry.kind])}'
                    if entry.cost_usd:
                        title += f' · {ModelField.format_cost(entry.cost_usd)}'
                    with ui.expansion(title).props('dense').classes('talk'):
                        ui.label(say('Sent')).classes('hint')
                        ui.label(entry.question).classes('talk-text')
                        ui.label(say('Answer')).classes('hint')
                        ui.label(entry.answer).classes('talk-text')
            with ui.element('div').classes('dialog-buttons'):
                ui.element('div').classes('space')
                Buttons.close(dialog.close)
        dialog.on('hide', dialog.delete)
        dialog.open()

    def _add_made_up(self):
        """
        Add what the AI has typed into the fields of sites without words of the person for them.
        """
        values: list[MadeUpValue] = self.run.made_up_values
        if not values:
            return

        has_sites: bool = len({value.host for value in values}) > 1
        PropertySheet.add_title(say('Filled in by the AI itself'))
        with ui.element('div').classes('facts'):
            for value in values:
                site: str = f', {value.host}' if has_sites else ''
                ui.label(f'{value.field_name}{site}').classes('fact-label')
                with ui.element('div').classes('fact-value'):
                    ui.label(value.text)
                    if value.is_maybe_given:
                        ui.label(say('Maybe your words in another form')).classes('hint')
        ui.label(say(MADE_UP_HINT)).classes('hint')

    def _put_lines_back(self):
        """
        Return the lines of the run to their lists.
        """
        self.service.put_lines_back(self.run)
        Toast.show(say('Put back.'))

    def _add_lines(self, book: ValueBook):
        """
        Add the lines that the run has taken from lists.
        """
        self.facts.add(
            title=say('Taken from lists'),
            text_by_name={
                list_name: book.hide(line)
                for list_name, line in self.run.line_by_list.items()
            },
        )
        if not self.run.line_by_list or self.service.is_busy(self.run):
            return

        with ui.element('div').classes('sheet-line'):
            Buttons.default(
                say('Put back into the list'),
                on_click=self._put_lines_back,
            )

    def _generate_numbers(self) -> dict[str, str]:
        """
        Generate what became of the rented phone numbers: 'Germany, telegram, $0.5: open'.
        """
        text_by_phone: dict[str, str] = {}
        for number in self.run.numbers:
            fate: str = say('cancelled, money returned')
            if number.is_open:
                fate = say('open')
            elif number.has_message:
                fate = say('got a message')
            text_by_phone[number.phone] = (
                f'{number.country}, {number.product}, ${number.price:g}: {fate}'
            )

        return text_by_phone

    def _generate_run_facts(self) -> dict[str, str]:
        """
        Generate what the run was started with and what it has spent.
        """
        run: AiRun = self.run
        outcome: str = ''
        if run.verdict:
            reason: str = (
                say('Marked by you')
                if run.is_verdict_by_person
                else RunWords.generate_reason(run)
            )
            outcome = ': '.join(filter(None, [say(VERDICT_TITLES[run.verdict]), reason]))
        task: AiTask | None = self.service.task_by_id.get(run.task_id)
        limit_usd: float = self.state.manager.store.settings.ai_max_cost_usd

        return {
            say('Outcome'): outcome,
            say('Task'): run.entries[0].text if run.entries else '',
            say('AI'): f'{run.source_name} · {run.model}',
            say('Limit'): say('Asks you after {cost}', cost=ModelField.format_cost(limit_usd)),
            say('Answers of the AI'): say(
                '{turn_count}, {count} steps from experience',
                turn_count=run.turn_count,
                count=run.recalled_count,
            ),
            say('Cost'): ModelField.format_cost(run.cost_usd),
            say('Time'): Formatter.clock(run.duration_s),
            say('Profile'): run.profile_name,
            say('Browser'): run.browser,
            say('Window'): say('without a window') if run.is_headless else say('with a window'),
            say('Afterwards'): say(AFTER_RUN_TITLES[run.after_run.value]),
            'IP': f'{run.exit_ip} {run.exit_place}'.strip(),
            say('Sites'): ', '.join(run.hosts),
            say('Started'): Formatter.full_date(run.created_at),
            say('Experience'): task.notes if task else '',
        }

    def show(self, run: AiRun):
        """
        Show the details of a run when something has changed there.
        """
        questions: list[RunEntry] = [
            entry
            for entry in run.entries
            if entry.kind is not EntryKind.STEP
        ]
        shown_text: str = f'{run.model_dump_json(exclude={"entries"})} {len(questions)}'
        shown_text += str(self.service.is_busy(run))
        if shown_text == self.shown_text and run is self.run:
            return

        if run is not self.run:
            self.facts.revealed_names = set()
        self.run = run
        self.shown_text = shown_text
        book: ValueBook = RunResults.generate_book(run)
        self.box.clear()
        with self.box:
            self.facts.add(title=say('Found'), text_by_name=run.result_by_name)
            self._add_made_up()
            self._add_files()
            self.facts.add(
                title=say('Values'),
                text_by_name=run.text_by_name,
                secret_names=list(filter(book.is_secret, run.text_by_name)),
            )
            self._add_lines(book)
            self.facts.add(
                title=say('Phone numbers'),
                text_by_name=self._generate_numbers(),
            )
            self.facts.add(
                title=say('Run'),
                text_by_name={
                    name: text
                    for name, text in self._generate_run_facts().items()
                    if text
                },
            )
            with ui.element('div').classes('sheet-line'):
                Buttons.link(say('The whole talk with the AI'), on_click=self._show_talk)

    def render(self):
        """
        Add the details to the current container.
        """
        self.shown_text = ''
        self.run = None
        self.box = ui.element('div').classes('run-details')
