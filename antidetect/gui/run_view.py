from functools import partial
from pathlib import Path

from nicegui import ui

from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, EntryKind, RunEntry, RunStatus, TalkEntry
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    RUN_VIEW_TITLES,
    TALK_TITLE_BY_KIND,
    VERDICT_LOOK_BY_VALUE,
    VERDICT_TITLES,
)
from antidetect.gui.widgets import Buttons, PropertySheet, Segments, Toast


class PictureDialog:
    """
    Screenshots of a run in full size, one after another.
    """

    def __init__(self, pictures: list[tuple[Path, str]]):
        self.pictures: list[tuple[Path, str]] = pictures
        self.index: int = 0
        self.image: ui.image | None = None
        self.count_label: ui.label | None = None
        self.text_label: ui.label | None = None

    def _show(self):
        """
        Show the screenshot of the current index.
        """
        path, text = self.pictures[self.index]
        self.image.set_source(path)
        self.count_label.set_text(f'{self.index + 1} of {len(self.pictures)}')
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
            self.image = ui.image().classes('run-picture')
            with ui.element('div').classes('dialog-buttons'):
                self.count_label = ui.label().classes('hint space')
                Buttons.default('Previous', on_click=partial(self._move, -1))
                Buttons.default('Next', on_click=partial(self._move, 1))
                Buttons.quiet('Close', on_click=dialog.close)
        self._show()
        dialog.on('keydown.left', partial(self._move, -1))
        dialog.on('keydown.right', partial(self._move, 1))
        dialog.on('hide', dialog.delete)
        dialog.open()


class RunView:
    """
    One run: its steps, its screenshots, all it has used and its talk with the AI.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.run: AiRun | None = None
        self.view: str = 'steps'
        self.shown_text: str = ''
        self.shown_talk_count: int = 0
        self.lines_box: ui.element | None = None
        self.verdict_box: ui.element | None = None

    def _list_pictures(self) -> list[tuple[Path, str]]:
        """
        Return the screenshots with what the AI saw and did there.
        """
        folder: Path = self.service.get_run_folder(self.run)
        text_by_picture: dict[str, str] = {}
        shown_picture: str = ''
        for entry in self.run.entries:
            shown_picture = entry.picture or shown_picture
            if not shown_picture:
                continue

            words: str = '\n'.join(text for text in (entry.seen, entry.text) if text)
            text: str = text_by_picture.get(shown_picture, '')
            text_by_picture[shown_picture] = f'{text}\n{words}'.strip()

        return [(folder / name, text) for name, text in text_by_picture.items()]

    def _open_picture(self, name: str):
        """
        Open a screenshot in full size.
        """
        pictures: list[tuple[Path, str]] = self._list_pictures()
        names: list[str] = [path.name for path, _ in pictures]
        PictureDialog(pictures).show(names.index(name))

    def _add_seen(self, entry: RunEntry):
        """
        Add what the AI saw on the page, with its screenshot.
        """
        with ui.element('div').classes('run-line seen'):
            ui.label(entry.seen or 'The same page as last time').classes('inline')
            if entry.picture:
                Buttons.link('Screenshot', on_click=partial(self._open_picture, entry.picture))

    def _add_answers(self, entry: RunEntry):
        """
        Add the buttons that answer a question.
        """
        if not entry.answers:
            return

        with ui.element('div').classes('sheet-line'):
            for answer in entry.answers:
                Buttons.default(
                    answer,
                    on_click=partial(
                        self.service.say,
                        run=self.run,
                        text=answer,
                        source_id=self.run.source_id,
                        model=self.run.model,
                    ),
                )

    def _add_entry(self, entry: RunEntry):
        """
        Add a line of the chat.
        """
        if entry.seen or entry.picture:
            self._add_seen(entry)
        if entry.kind is not EntryKind.STEP:
            with ui.element('div').classes(f'run-line {entry.kind}'):
                ui.label(entry.text)
                if entry is self.run.entries[-1] and self.run.status is RunStatus.ASKING:
                    self._add_answers(entry)
            return

        with ui.element('div').classes('run-line step'):
            ui.icon('sym_o_history' if entry.is_recalled else 'sym_o_chevron_right')
            outcome: str = '' if entry.outcome in ('', 'ok') else f' — {entry.outcome}'
            ui.label(f'{entry.text}{outcome}')

    @staticmethod
    def _add_facts(title: str, text_by_name: dict[str, str]):
        """
        Add a group of names with their values.
        """
        if not text_by_name:
            return

        PropertySheet.add_title(title)
        with ui.element('div').classes('facts'):
            for name, text in text_by_name.items():
                ui.label(name).classes('fact-label')
                ui.label(text).classes('fact-value')

    def _show_steps(self):
        """
        Show the chat of the run.
        """
        for entry in self.run.entries:
            self._add_entry(entry)
        self._add_facts(title='Found', text_by_name=self.run.result_by_name)
        if self.run.status is RunStatus.FAILED:
            ui.label('Say what to do next, or repeat it with another model.').classes('hint')

    def _show_pictures(self):
        """
        Show the screenshots side by side.
        """
        pictures: list[tuple[Path, str]] = self._list_pictures()
        if not pictures:
            ui.label('No screenshots yet.').classes('muted')
            return

        with ui.element('div').classes('picture-grid'):
            for index, (path, text) in enumerate(pictures):
                tile: ui.element = ui.element('button').classes('picture-tile')
                tile.on('click', partial(self._open_picture, path.name))
                with tile:
                    ui.image(path).props('loading=lazy ratio=1.6 fit=contain')
                    ui.label(f'{index + 1}. {text}').classes('hint picture-words')

    def _put_lines_back(self):
        """
        Return the lines of the run to their lists.
        """
        self.service.put_lines_back(self.run)
        Toast.show('Put back.')

    def _show_details(self):
        """
        Show everything that the run has used and what came out of it.
        """
        run: AiRun = self.run
        self._add_facts(title='Found', text_by_name=run.result_by_name)
        self._add_facts(title='Values', text_by_name=run.text_by_name)
        if run.line_by_list:
            self._add_facts(title='Taken from lists', text_by_name=run.line_by_list)
            if not self.service.is_busy(run):
                with ui.element('div').classes('sheet-line'):
                    Buttons.default('Put back into the list', on_click=self._put_lines_back)
        number_texts: dict[str, str] = {}
        for number in run.numbers:
            fate: str = 'got a message' if number.has_message else 'cancelled, money returned'
            if number.is_open:
                fate = 'open'
            number_texts[number.phone] = (
                f'{number.country}, {number.product}, {number.price:g}: {fate}'
            )
        self._add_facts(title='Phone numbers', text_by_name=number_texts)
        places: dict[str, str] = {
            'Profile': run.profile_name,
            'Browser': run.browser,
            'IP': f'{run.exit_ip} {run.exit_place}'.strip(),
            'Sites': ', '.join(run.hosts),
            'AI': f'{run.source_name} · {run.model}',
            'Answers of the AI': f'{run.turn_count}, {run.recalled_count} steps from memory',
            'Cost': ModelField.format_cost(run.cost_usd),
            'Time': f'{run.duration_s:.0f} s',
            'Started': run.created_at.astimezone().strftime('%d.%m.%Y %H:%M'),
        }
        self._add_facts(
            title='Run',
            text_by_name={name: text for name, text in places.items() if text},
        )

    def _show_talk(self):
        """
        Add the questions to the AI that are not shown yet, with its answers.
        """
        talk: list[TalkEntry] = self.service.read_talk(self.run)
        if not talk:
            self.lines_box.clear()
            with self.lines_box:
                ui.label('Nothing was asked yet.').classes('muted')
            return

        if not self.shown_talk_count:
            self.lines_box.clear()
        with self.lines_box:
            for index, entry in enumerate(talk[self.shown_talk_count:], self.shown_talk_count):
                title: str = f'{index + 1}. {TALK_TITLE_BY_KIND[entry.kind]}'
                if entry.cost_usd:
                    title += f' · {ModelField.format_cost(entry.cost_usd)}'
                with ui.expansion(title).props('dense').classes('talk'):
                    ui.label('Sent').classes('hint')
                    ui.label(entry.question).classes('talk-text')
                    ui.label('Answer').classes('hint')
                    ui.label(entry.answer).classes('talk-text')
        self.shown_talk_count = len(talk)

    def _show_verdict(self):
        """
        Show how the run has ended, the person can correct it.
        """
        run: AiRun = self.run
        self.verdict_box.clear()
        is_ended: bool = run.status not in ACTIVE_STATUSES
        self.verdict_box.set_visibility(is_ended)
        if not is_ended:
            return

        with self.verdict_box:
            if not run.verdict and self.service.is_busy(run):
                ui.label('The AI checks its work…').classes('muted')
                return

            Segments(
                titles=VERDICT_TITLES,
                on_pick=lambda value: self.service.set_verdict(run=run, verdict=value),
                label='Outcome',
            ).render(run.verdict or '')
            if run.verdict:
                who: str = 'You said so' if run.is_verdict_by_person else run.verdict_reason
                ui.label(who).classes(f'verdict-reason {VERDICT_LOOK_BY_VALUE[run.verdict]}')

    def show(self, run: AiRun):
        """
        Show a run in the picked view when something has changed there.
        """
        shown_text: str = f'{self.view} {run.model_dump_json()} {self.service.is_busy(run)}'
        if shown_text == self.shown_text:
            return

        if self.run is not run:
            self.shown_talk_count = 0
        self.run = run
        self.shown_text = shown_text
        self._show_verdict()
        if self.view == 'talk':
            self._show_talk()
            return

        self.shown_talk_count = 0
        self.lines_box.clear()
        with self.lines_box:
            if self.view == 'steps':
                self._show_steps()
            elif self.view == 'pictures':
                self._show_pictures()
            else:
                self._show_details()
        if self.view == 'steps':
            self.lines_box.run_method('scrollTo', 0, 1_000_000)

    def _pick_view(self, view: str):
        """
        Show another side of the run.
        """
        self.view = view
        self.shown_talk_count = 0
        self.show(self.run)
        if view != 'steps':
            self.lines_box.run_method('scrollTo', 0, 0)

    def render(self):
        """
        Add the view to the current container.
        """
        self.shown_text = ''
        self.shown_talk_count = 0
        with ui.element('div').classes('run-tabs'):
            Segments(
                titles=RUN_VIEW_TITLES,
                on_pick=self._pick_view,
                label='What to show',
            ).render(self.view)
            self.verdict_box = ui.element('div').classes('verdict')
        self.lines_box = ui.element('div').classes('run-lines')
