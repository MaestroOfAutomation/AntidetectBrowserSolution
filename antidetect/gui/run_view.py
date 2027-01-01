from collections.abc import Callable, Collection
from datetime import timedelta
from functools import partial
from os.path import commonprefix
from pathlib import Path

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.constants import ACTIVE_STATUSES
from antidetect.ai.forecast import RunForecast
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import (
    AiRun,
    EntryKind,
    MadeUpValue,
    RunEntry,
    RunStatus,
    TalkEntry,
    Verdict,
)
from antidetect.ai.value_book import ValueBook
from antidetect.gui.ai_settings import ModelField
from antidetect.gui.constants import (
    FOLLOW_STEPS_SCRIPT,
    MADE_UP_HINT,
    RUN_VIEW_TITLES,
    SECRET_DOTS,
    SEND_HINT,
    SEND_KEY_HANDLER,
    STEPS_SCROLL_HANDLER,
    TALK_TITLE_BY_KIND,
    TRIAL_FAILED_TEXT,
    VERDICT_LOOK_BY_VALUE,
    VERDICT_TITLES,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_titles
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_results import RunResults
from antidetect.gui.run_words import RunWords
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import (
    Buttons,
    FolderOpener,
    PropertySheet,
    Segments,
    Toast,
)
from antidetect.structures import AiSource


class MessageField:
    """
    Field for the words of the person to a run.
    """

    def __init__(
        self,
        state: GuiState,
        run: AiRun,
        on_answer: Callable[[AiRun, str, str], object] | None = None,
    ):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.run: AiRun = run
        self.on_answer: Callable[[AiRun, str, str], object] | None = on_answer
        self.source_select: ui.select | None = None

    def _keep_draft(self, event: ValueChangeEventArguments):
        """
        Keep the words that are not sent yet while the person looks at other runs.
        """
        self.state.draft_by_run[self.run.run_id] = event.value or ''

    def say(self, text: str) -> bool:
        """
        Send words to the run, an ended one goes on with the chosen AI.
        """
        source_id: str = self.run.source_id
        if self.source_select:
            source_id = self.source_select.value or ''
        model: str = self.run.model
        source: AiSource | None = self.service.find_source(source_id)
        if source and source_id != self.run.source_id:
            model = source.model
        try:
            self.service.say(
                run=self.run,
                text=text,
                source_id=source_id,
                model=model,
            )

        except AiUnavailableError as error:
            Toast.error(str(error))
            return False

        return True

    def _send(self, text_input: ui.textarea):
        """
        Send the words of the field.
        """
        text: str = (text_input.value or '').strip()
        question: str = self.run.entries[-1].text
        is_answer: bool = self.run.status is RunStatus.ASKING
        if not text or not self.say(text):
            return

        text_input.set_value('')
        if is_answer and self.on_answer:
            self.on_answer(self.run, question, text)

    def _add_input(self, placeholder: str) -> ui.textarea:
        """
        Add the field, Enter sends its words.
        """
        text_input: ui.textarea = ui.textarea(
            value=self.state.draft_by_run.get(self.run.run_id, ''),
            placeholder=placeholder,
            on_change=self._keep_draft,
        )
        text_input.props('outlined dense autogrow')
        text_input.on(
            'keydown.enter',
            partial(self._send, text_input),
            js_handler=SEND_KEY_HANDLER,
        )
        PropertySheet.name_control(text_input, say('Message to the AI'))

        return text_input

    def refresh(self):
        """
        Show the choice of the AI under an ended run when there is a choice.
        """
        source_ids: set[str] = {
            source.source_id
            for source in self.state.manager.store.settings.ai_sources
        }
        is_ended: bool = self.run.status not in ACTIVE_STATUSES
        has_choice: bool = bool(source_ids - {self.run.source_id})
        self.source_select.set_visibility(is_ended and has_choice)

    def render_short(self):
        """
        Add the field for the answer to a question to the current container.
        """
        with ui.element('div').classes('typed-line'):
            text_input: ui.textarea = self._add_input(say('Answer'))
            Buttons.icon(
                icon='send',
                label=say('Send'),
                on_click=partial(self._send, text_input),
            )

    def render(self):
        """
        Add the field to the current container, an ended run can go on with another AI.
        """
        source_titles: dict[str, str] = {
            source.source_id: source.name
            for source in self.state.manager.store.settings.ai_sources
        }
        source_id: str | None = next(iter(source_titles), None)
        if self.run.source_id in source_titles:
            source_id = self.run.source_id
        with ui.element('div').classes('run-say'):
            text_input: ui.textarea = self._add_input(say('Answer, or say what to do next'))
            self.source_select = ui.select(source_titles, value=source_id)
            self.source_select.props('outlined dense options-dense').classes('say-source')
            PropertySheet.name_control(self.source_select, say('AI that goes on'))
            send_button: ui.button = Buttons.primary(
                say('Send'),
                on_click=partial(self._send, text_input),
            )
            send_button.props['title'] = say(SEND_HINT)


class TrialOffer:
    """
    Offer to start the other runs of a start once the first one has ended.
    """

    def __init__(self, service: AiService, on_start: Callable[[], object]):
        self.service: AiService = service
        self.on_start: Callable[[], object] = on_start
        self.formatter: Formatter = Formatter()
        self.shown_texts: tuple[str, str] | None = None
        self.box: ui.element | None = None
        self.start_button: ui.button | None = None

    def _generate_title(self, run: AiRun, count: int) -> str:
        """
        Generate the title of the button: 'Start the other 29: about $0.03, 4 min'.
        """
        forecast: RunForecast = RunForecast([run])
        if not forecast.is_known:
            return say('Start the other {count}', count=count)

        parallel: int = self.service.task_by_id[run.task_id].parallel
        seconds: float = forecast.calculate_time(count=count, parallel=parallel)
        cost_usd: float = forecast.calculate_cost(count)
        if not cost_usd:
            return say(
                'Start the other {count}: {duration}',
                count=count,
                duration=self.formatter.about(seconds),
            )

        return say(
            'Start the other {count}: about {cost}, {duration}',
            count=count,
            cost=ModelField.format_cost(cost_usd),
            duration=Formatter.lower_start(
                self.formatter.duration(timedelta(seconds=seconds)),
            ),
        )

    @staticmethod
    def _generate_text(run: AiRun) -> str:
        """
        Generate what the first run has shown: 'It works: 23 s, $0.001.'.
        """
        is_checked: bool = bool(run.verdict) or run.status is not RunStatus.DONE
        if run.status in ACTIVE_STATUSES or not is_checked:
            return say('The others wait for this run.')

        if run.verdict is not Verdict.SUCCESS:
            return say(TRIAL_FAILED_TEXT)

        parts: list[str] = [say('{seconds} s', seconds=f'{run.duration_s:.0f}')]
        if run.cost_usd:
            parts.append(ModelField.format_cost(run.cost_usd))

        return say('It works: {items}.', items=Formatter.join(parts))

    def show(self, run: AiRun):
        """
        Show the offer while rows wait for the run.
        """
        count: int = len(self.service.list_waiting_rows(run))
        text: str = self._generate_text(run)
        title: str = self._generate_title(run=run, count=count)
        self.box.set_visibility(bool(count))
        # Trap: the click on a button that is drawn again between 'mousedown' and 'mouseup' is lost.
        if (text, title) == self.shown_texts:
            return

        self.shown_texts = (text, title)
        self.box.clear()
        add_button: Callable[..., ui.button] = Buttons.default
        if run.verdict is Verdict.SUCCESS:
            add_button = Buttons.primary
        with self.box:
            ui.label(text).classes('space')
            self.start_button = add_button(title, on_click=self.on_start)

    def render(self):
        """
        Add the offer to the current container.
        """
        self.shown_texts = None
        self.box = ui.element('div').classes('run-offer')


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
                Buttons.quiet(say('Close'), on_click=dialog.close)
        self._show()
        dialog.on('keydown.left', partial(self._move, -1))
        dialog.on('keydown.right', partial(self._move, 1))
        dialog.on('hide', dialog.delete)
        dialog.open()


class RunView:
    """
    One run: its steps, its screenshots, all it has used and its talk with the AI.
    """

    def __init__(self, state: GuiState, on_say: Callable[[str], object]):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.on_say: Callable[[str], object] = on_say
        self.run: AiRun | None = None
        self.view: str = 'steps'
        self.shown_text: str = ''
        self.shown_talk_count: int = 0
        self.shown_steps: list[tuple[str, ui.element]] = []
        self.shown_tiles: list[tuple[ui.image, ui.label]] = []
        self.revealed_names: set[str] = set()
        self.lines_box: ui.element | None = None
        self.picture_grid: ui.element | None = None
        self.verdict_box: ui.element | None = None
        self.page_box: ui.element | None = None
        self.page_image: ui.image | None = None
        self.page_label: ui.label | None = None

    def _generate_line(self, index: int) -> str:
        """
        Generate the words of a line of the run, a pressed answer in the language of its button.
        """
        entry: RunEntry = self.run.entries[index]
        answers: tuple[str, ...] = self.run.entries[index - 1].answers if index else ()
        if entry.kind is EntryKind.PERSON and entry.text in answers:
            return say_finished(entry.text)

        return RunWords.generate_line(entry)

    def _list_pictures(self) -> dict[str, str]:
        """
        Return the names of the screenshots with what the AI saw and did there.
        """
        text_by_picture: dict[str, str] = {}
        shown_picture: str = ''
        for index, entry in enumerate(self.run.entries):
            shown_picture = entry.picture or shown_picture
            if shown_picture:
                step: str = '' if entry.close_up else self._generate_line(index)
                words: str = '\n'.join(text for text in (entry.seen, step) if text)
                text: str = text_by_picture.get(shown_picture, '')
                text_by_picture[shown_picture] = f'{text}\n{words}'.strip()
            if entry.close_up:
                text_by_picture[entry.close_up] = f'{entry.text}\n{entry.outcome}'

        return text_by_picture

    def _open_picture(self, name: str):
        """
        Open a screenshot in full size.
        """
        text_by_picture: dict[str, str] = self._list_pictures()
        pictures: list[tuple[str, str]] = [
            (RunPictures.generate_url(run=self.run, name=picture), text)
            for picture, text in text_by_picture.items()
        ]
        # A step gives its screenshot another name after each action: 004.jpg -> 004.1.jpg.
        steps: list[str] = [picture.partition('.')[0] for picture in text_by_picture]
        PictureDialog(pictures).show(steps.index(name.partition('.')[0]))

    def _add_seen(self, entry: RunEntry):
        """
        Add what the AI saw on the page, with its screenshot.
        """
        with ui.element('div').classes('run-line seen'):
            ui.label(entry.seen or say('The same page as last time')).classes('inline')
            if entry.picture:
                Buttons.link(
                    say('Screenshot'),
                    on_click=partial(self._open_picture, entry.picture),
                )

    def _add_close_up(self, name: str):
        """
        Add the picture of what a step has looked closer at.
        """
        url: str = RunPictures.generate_url(run=self.run, name=name)
        tile: ui.element = ui.element('button').classes('picture-tile close-up')
        tile.on('click', partial(self._open_picture, name))
        with tile:
            ui.image(url)

    def _add_answers(self, entry: RunEntry):
        """
        Add the buttons that answer a question.
        """
        if not entry.answers:
            return

        with ui.element('div').classes('sheet-line'):
            for answer in entry.answers:
                Buttons.default(
                    say_finished(answer),
                    on_click=partial(
                        self.service.answer,
                        run=self.run,
                        question=entry,
                        text=answer,
                    ),
                )

    def _is_open_question(self, entry: RunEntry) -> bool:
        """
        Check if the run waits for the answer to a line of the chat.
        """
        return (
            entry is self.run.entries[-1]
            and self.run.status is RunStatus.ASKING
        )

    def _add_entry(self, index: int):
        """
        Add a line of the chat.
        """
        entry: RunEntry = self.run.entries[index]
        if entry.seen or entry.picture:
            self._add_seen(entry)
        if entry.kind is not EntryKind.STEP:
            with ui.element('div').classes(f'run-line {entry.kind}'):
                ui.label(self._generate_line(index))
                if self._is_open_question(entry):
                    self._add_answers(entry)
            return

        with ui.element('div').classes('run-line step'):
            ui.icon('sym_o_history' if entry.is_recalled else 'sym_o_chevron_right')
            outcome: str = Formatter.hide_advice(entry.outcome)
            ending: str = '' if outcome in ('', 'ok') else f' — {outcome}'
            ui.label(f'{entry.text}{ending}')
            if entry.close_up:
                self._add_close_up(entry.close_up)

    def _switch_secret(self, name: str, label: ui.label):
        """
        Show a password in place of its dots, or the dots again.
        """
        self.revealed_names ^= {name}
        text: str = SECRET_DOTS
        if name in self.revealed_names:
            text = self.run.text_by_name[name]
        label.set_text(text)

    def _add_secret(self, name: str, text: str):
        """
        Add a password as dots with the buttons that show and copy it.
        """
        is_revealed: bool = name in self.revealed_names
        with ui.element('div').classes('fact-secret'):
            label: ui.label = ui.label(text if is_revealed else SECRET_DOTS)
            label.classes('fact-value')
            Buttons.icon(
                icon='visibility',
                label=say('Show or hide {name}', name=name),
                on_click=partial(self._switch_secret, name, label),
            )
            copy_button: ui.button = Buttons.icon(
                icon='content_copy',
                label=say('Copy {name}', name=name),
            )
            copy_button.props['data-copy'] = text

    def _add_facts(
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

    def _add_found(self):
        """
        Add what the run has found and the files that it has downloaded.
        """
        run: AiRun = self.run
        self._add_facts(title=say('Found'), text_by_name=run.result_by_name)
        self._add_made_up()
        if not run.files:
            return

        book: ValueBook = RunResults.generate_book(run)
        self._add_facts(
            title=say('Files'),
            text_by_name={say('Downloaded'): book.hide('\n'.join(run.files))},
        )
        if not self.state.is_local:
            return

        folder: Path = self.service.get_files_folder(run)
        with ui.element('div').classes('sheet-line'):
            Buttons.default(
                say('Open the folder'),
                on_click=partial(FolderOpener.open_folder, folder),
            )

    def _add_ending(self):
        """
        Add what the run has found and the button that lets an ended run go on.
        """
        self._add_found()
        is_ended: bool = self.run.status in (
            RunStatus.FAILED,
            RunStatus.STOPPED,
        )
        if is_ended and self.service.is_last_try(self.run):
            with ui.element('div').classes('sheet-line'):
                Buttons.default(say('Go on'), on_click=partial(self.on_say, 'Go on'))
                ui.label(
                    say(
                        'Go on from here, say what to do next, or repeat it with another model.',
                    ),
                ).classes('hint')

    def _show_steps(self):
        """
        Show the chat of the run from its first changed line on.
        """
        run: AiRun = self.run
        texts: list[str] = [
            f'{entry.model_dump_json()} {self._is_open_question(entry)}'
            for entry in run.entries
        ]
        texts.append(f'{run.status} {run.result_by_name} {run.made_up_values} {run.files}')
        shown_texts: list[str] = [text for text, _ in self.shown_steps]
        # Trap: Chrome drops the words that the person has selected in a line that is drawn again.
        first_index: int = len(commonprefix([texts, shown_texts]))
        for _, box in self.shown_steps[first_index:]:
            box.delete()
        del self.shown_steps[first_index:]
        with self.lines_box:
            for index, text in enumerate(texts[first_index:], first_index):
                with ui.element('div').classes('run-entry') as box:
                    if index < len(run.entries):
                        self._add_entry(index)
                    else:
                        self._add_ending()
                self.shown_steps.append((text, box))

    def _add_tile(self, name: str):
        """
        Add the place of a screenshot, a click opens it in full size.
        """
        tile: ui.element = ui.element('button').classes('picture-tile')
        tile.on('click', partial(self._open_picture, name))
        with tile:
            image: ui.image = ui.image().props('loading=lazy ratio=1.6 fit=contain')
            words_label: ui.label = ui.label().classes('hint picture-words')
        self.shown_tiles.append((image, words_label))

    def _show_pictures(self):
        """
        Show the screenshots side by side, those that are there stay in their places.
        """
        text_by_picture: dict[str, str] = self._list_pictures()
        if not text_by_picture:
            ui.label(say('No screenshots yet.')).classes('muted')
            return

        if not self.shown_tiles:
            self.picture_grid = ui.element('div').classes('picture-grid')
        with self.picture_grid:
            for name in list(text_by_picture)[len(self.shown_tiles):]:
                self._add_tile(name)
        for index, (name, text) in enumerate(text_by_picture.items()):
            image, words_label = self.shown_tiles[index]
            image.set_source(RunPictures.generate_url(run=self.run, name=name))
            words_label.set_text(f'{index + 1}. {text}')

    def _put_lines_back(self):
        """
        Return the lines of the run to their lists.
        """
        self.service.put_lines_back(self.run)
        Toast.show(say('Put back.'))

    def _show_details(self):
        """
        Show everything that the run has used and what came out of it.
        """
        run: AiRun = self.run
        book: ValueBook = RunResults.generate_book(run)
        self._add_found()
        self._add_facts(
            title=say('Values'),
            text_by_name=run.text_by_name,
            secret_names=list(filter(book.is_secret, run.text_by_name)),
        )
        if run.line_by_list:
            self._add_facts(
                title=say('Taken from lists'),
                text_by_name={
                    list_name: book.hide(line)
                    for list_name, line in run.line_by_list.items()
                },
            )
            if not self.service.is_busy(run) and self.service.is_last_try(run):
                with ui.element('div').classes('sheet-line'):
                    Buttons.default(
                        say('Put back into the list'),
                        on_click=self._put_lines_back,
                    )
        number_texts: dict[str, str] = {}
        for number in run.numbers:
            fate: str = (
                say('got a message')
                if number.has_message
                else say('cancelled, money returned')
            )
            if number.is_open:
                fate = say('open')
            number_texts[number.phone] = (
                f'{number.country}, {number.product}, ${number.price:g}: {fate}'
            )
        self._add_facts(title=say('Phone numbers'), text_by_name=number_texts)
        places: dict[str, str] = {
            say('Profile'): run.profile_name,
            say('Browser'): run.browser,
            'IP': f'{run.exit_ip} {run.exit_place}'.strip(),
            say('Sites'): ', '.join(run.hosts),
            say('AI'): f'{run.source_name} · {run.model}',
            say('Answers of the AI'): say(
                '{turn_count}, {count} steps from memory',
                turn_count=run.turn_count,
                count=run.recalled_count,
            ),
            say('Cost'): ModelField.format_cost(run.cost_usd),
            say('Time'): say('{seconds} s', seconds=f'{run.duration_s:.0f}'),
            say('Started'): Formatter.full_date(run.created_at),
        }
        self._add_facts(
            title=say('Run'),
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
                ui.label(say('Nothing was asked yet.')).classes('muted')
            return

        if not self.shown_talk_count:
            self.lines_box.clear()
        with self.lines_box:
            for index, entry in enumerate(talk[self.shown_talk_count:], self.shown_talk_count):
                title: str = f'{index + 1}. {say(TALK_TITLE_BY_KIND[entry.kind])}'
                if entry.cost_usd:
                    title += f' · {ModelField.format_cost(entry.cost_usd)}'
                with ui.expansion(title).props('dense').classes('talk'):
                    ui.label(say('Sent')).classes('hint')
                    ui.label(entry.question).classes('talk-text')
                    ui.label(say('Answer')).classes('hint')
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
                ui.label(say('The AI checks its work…')).classes('muted')
                return

            if run.verdict:
                reason: str = (
                    say('Marked by you')
                    if run.is_verdict_by_person
                    else RunWords.generate_reason(run)
                )
                ui.label(reason).classes(f'verdict-reason {VERDICT_LOOK_BY_VALUE[run.verdict]}')
            with Buttons.default(say('Mark as…')), ui.menu():
                for verdict in Verdict:
                    if verdict is run.verdict:
                        continue

                    on_click: Callable[[], object] = partial(
                        self.service.set_verdict,
                        run=run,
                        verdict=verdict,
                    )
                    ui.menu_item(
                        say(VERDICT_TITLES[verdict]),
                        on_click=on_click,
                    )

    def _show_page(self):
        """
        Show the last screenshot beside the steps.
        """
        name: str | None = RunPictures.find_last(self.run)
        self.page_box.set_visibility(self.view == 'steps' and bool(name))
        if not name:
            return

        url: str = RunPictures.generate_url(run=self.run, name=name)
        self.page_image.set_source(url)
        is_active: bool = self.run.status in ACTIVE_STATUSES
        self.page_label.set_text(say('The page now') if is_active else say('The last page'))

    def _open_page(self):
        """
        Open the last screenshot in full size.
        """
        self._open_picture(RunPictures.find_last(self.run))

    def _show_last_step(self, is_followed: bool):
        """
        Scroll to the last step, a followed run leaves the reader of an earlier one there.
        """
        if is_followed:
            script: str = FOLLOW_STEPS_SCRIPT.replace('BOX_ID', str(self.lines_box.id))
            self.lines_box.client.run_javascript(script)
            return

        self.lines_box.run_method('scrollTo', 0, 1_000_000)

    def show(self, run: AiRun):
        """
        Show a run in the picked view when something has changed there.
        """
        shown_text: str = f'{self.view} {run.model_dump_json()} {self.service.is_busy(run)}'
        if shown_text == self.shown_text:
            return

        is_same_run: bool = self.run is run
        if not is_same_run:
            self.shown_talk_count = 0
            self.revealed_names = set()
        self.run = run
        self.shown_text = shown_text
        if self.view != 'steps' or not is_same_run:
            self.shown_steps = []
        if self.view != 'pictures' or not is_same_run:
            self.shown_tiles = []
        self._show_verdict()
        self._show_page()
        if self.view == 'talk':
            self._show_talk()
            return

        self.shown_talk_count = 0
        if not self.shown_steps and not self.shown_tiles:
            self.lines_box.clear()
        with self.lines_box:
            if self.view == 'steps':
                self._show_steps()
            elif self.view == 'pictures':
                self._show_pictures()
            else:
                self._show_details()
        if self.view == 'steps':
            self._show_last_step(is_followed=is_same_run)

    def _pick_view(self, view: str):
        """
        Show another side of the run.
        """
        self.view = view
        self.shown_talk_count = 0
        self.show(self.run)
        if view == 'steps':
            self._show_last_step(is_followed=False)
        else:
            self.lines_box.run_method('scrollTo', 0, 0)

    def render(self):
        """
        Add the view to the current container.
        """
        self.shown_text = ''
        self.shown_talk_count = 0
        self.shown_steps = []
        self.shown_tiles = []
        with ui.element('div').classes('run-tabs'):
            Segments(
                titles=say_titles(RUN_VIEW_TITLES),
                on_pick=self._pick_view,
                label=say('What to show'),
            ).render(self.view)
            self.verdict_box = ui.element('div').classes('verdict')
        with ui.element('div').classes('run-body'):
            self.lines_box = ui.element('div').classes('run-lines')
            self.lines_box.on('scroll', js_handler=STEPS_SCROLL_HANDLER)
            self.page_box = ui.element('button').classes('picture-tile run-page')
            self.page_box.on('click', self._open_page)
            with self.page_box:
                self.page_image = ui.image()
                self.page_label = ui.label().classes('hint')
