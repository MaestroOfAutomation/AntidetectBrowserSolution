import asyncio
import json
import re
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from itertools import pairwise
from pathlib import Path
from time import monotonic
from typing import TypeVar

from loguru import logger
from patchright.async_api import Page
from pydantic import ValidationError
from pydantic_core import ErrorDetails

from antidetect.ai.actions import (
    ACTION_ERRORS,
    ActionError,
    ActionRunner,
    PageTakenError,
    describe_error,
)
from antidetect.ai.constants import (
    AGENT_PROMPT,
    ASK_NUMBER_PROMPT,
    ASKED_NAMES_TEXT,
    CLOSED_ADDRESS_TEXT,
    DRIVEN_ANSWERS,
    DRIVEN_LOG_TEXT,
    DRIVEN_TEXT,
    ERROR_PAGE_URL,
    EXIT_ANSWERS,
    FIGURE_PATTERN,
    FOUND_EXAMPLE,
    LATER_WORDS_TEXT,
    LIMIT_ANSWERS,
    LINK_WORDS,
    LOOK_ACTION,
    LOOKS_TEXT,
    NAME_FILLERS,
    NAMES_PROMPT,
    NO_CHECK_TEXT,
    NOTES_LANGUAGE,
    NOTES_PROMPT,
    NUMBER_PROMPT,
    PASSKEY_VALUE_TEXT,
    PHOTO_PROMPT,
    PLANNED_START_TEXT,
    SITE_PATTERN,
    START_ANSWERS,
    TALK_FILE,
    URL_PATTERN,
    VALUES_RULE,
    VERDICT_LANGUAGE,
    VERDICT_PROMPT,
)
from antidetect.ai.model import ModelClient, ModelError
from antidetect.ai.page_reader import PageReader
from antidetect.ai.path import PathBook
from antidetect.ai.phone_line import PhoneLine
from antidetect.ai.picture import PagePicture
from antidetect.ai.press_book import PressBook
from antidetect.ai.run_queue import RunSlot
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.site_book import SiteBook
from antidetect.ai.structures import (
    ActionKind,
    AgentAction,
    AgentTurn,
    AiRun,
    AiTask,
    EntryKind,
    LearnedNotes,
    ModelReply,
    MouseTrail,
    PageElement,
    PageView,
    PhotoAnswer,
    ResultNames,
    RunEntry,
    RunStatus,
    TalkEntry,
    TalkKind,
    Verdict,
    VerdictAnswer,
)
from antidetect.ai.two_factor_values import TwoFactorValues
from antidetect.ai.value_book import PLACEHOLDER_PATTERN, ValueBook
from antidetect.structures import replace_half_emoji

T = TypeVar('T')
FINAL_ACTIONS: frozenset[ActionKind] = frozenset({ActionKind.DONE, ActionKind.FAIL})
# Trap: a click that stops after its mousedown can still send an order, a text sends nothing.
STOPPABLE_ACTIONS: frozenset[ActionKind] = frozenset({
    ActionKind.LOOK,
    ActionKind.SCROLL,
    ActionKind.TYPE,
    ActionKind.WAIT,
})


class RefusedError(RuntimeError):
    """
    The person does not want a run to go on.
    """


class Agent:
    """
    Loop of a task: read the page, ask the model, run its actions.
    """

    def __init__(
        self,
        run: AiRun,
        task: AiTask,
        model: ModelClient,
        reader: PageReader,
        guard: SecretGuard,
        phone: PhoneLine | None,
        max_cost_usd: float,
        rules: str,
        sites: SiteBook,
        find_result_names: Callable[[], list[str]],
        run_folder: Path,
        slot: RunSlot,
        wait_proxy: Callable[[], Awaitable[None]],
        on_change: Callable[[], None],
        two_factor: TwoFactorValues | None = None,
        passkey_sites: Sequence[str] = (),
    ):
        self.run: AiRun = run
        self.notes: str = task.notes
        self.is_planned: bool = bool(task.plan.week_days)
        self.model: ModelClient = model
        self.reader: PageReader = reader
        self.book: ValueBook = reader.book
        self.actions: ActionRunner = ActionRunner(
            task_text=run.entries[0].text,
            reader=reader,
            guard=guard,
            phone=phone,
            ask_person=self.ask_person,
            find_given_text=self._find_given_text,
            two_factor=two_factor,
        )
        # A run that goes on has given the site a login of its own before.
        self.actions.origin.typed_texts.update(run.result_by_name.values())
        self.actions.made_up.restore(run.made_up_values)
        self.actions.made_up.find_shown_text = self._find_shown_text
        self.path: PathBook = PathBook(
            path=task.path,
            prompt=run.entries[0].text,
            rules=rules.strip(),
            book=self.book,
        )
        self.answer: asyncio.Future[str] | None = None
        self.was_driven: bool = False
        self.driver_text: str = ''
        self.driving_note: str = ''
        self.is_page_free: asyncio.Event = asyncio.Event()
        self.is_page_free.set()
        self.is_given_back: asyncio.Event = asyncio.Event()
        self.is_given_back.set()
        self.page_poll_s: float = 0.1
        self.started_at: float = monotonic()
        self.waited_s: float = 0.0
        self.stands_since: float | None = None
        self.driven_s: float = 0.0
        self.max_cost_usd: float = max_cost_usd
        self.max_turns: int = 60
        self.max_names: int = 8
        # A run that the person goes on with has spent its money and its turns before.
        self.cost_limit_usd: float = run.cost_usd + max_cost_usd
        self.turn_limit: int = run.turn_count + self.max_turns
        self.rules: str = rules
        self.sites: SiteBook = sites
        self.find_result_names: Callable[[], list[str]] = find_result_names
        self.passkey_sites: Sequence[str] = passkey_sites
        self.asked_names: list[str] = []
        self.looks: list[str] = []
        self.run_folder: Path = run_folder
        self.slot: RunSlot = slot
        self.wait_proxy: Callable[[], Awaitable[None]] = wait_proxy
        self.last_seen: str = ''
        self.last_picture_name: str | None = None
        self.last_view: PageView | None = None
        self.last_picture: PagePicture | None = None
        self.seen_photos: set[int] = set()
        self.shown_looks_by_url: defaultdict[str, set[str]] = defaultdict(set)
        self.has_looked: bool = False
        self.place_by_name: dict[str, str] = {}
        self.shown_lines: list[str] = []
        self.on_change: Callable[[], None] = on_change
        self.count_by_turn: Counter[str] = Counter()
        self.is_led: bool = False
        self.max_bad_answers: int = 3
        self.max_same_turns: int = 6
        self.max_shown_pages: int = 8
        self.max_shown_length: int = 1500

    @property
    def worked_s(self) -> float:
        """
        Return how long the run has worked, without the time when it waited.
        """
        now: float = (
            monotonic()
            if self.stands_since is None
            else self.stands_since
        )
        waited_s: float = self.waited_s + self.model.paused_s

        return self.run.duration_s + now - self.started_at - waited_s

    def _let_clock_go(self):
        """
        Go on with the clock of the run after a wait.
        """
        if self.stands_since is not None:
            self.waited_s += monotonic() - self.stands_since
        self.stands_since = None

    def add_entry(self, entry: RunEntry):
        """
        Write a line of the run.
        """
        entry.at_s = self.worked_s
        if entry.picture:
            entry.page_url = self.run.last_url
        if entry.kind is EntryKind.PERSON or entry.text == DRIVEN_LOG_TEXT:
            entry.driven_s = self.driven_s
            self.driven_s = 0.0
        if entry.text in (DRIVEN_TEXT, DRIVEN_LOG_TEXT):
            entry.outcome = self.driving_note
            self.driving_note = ''
        self.run.entries.append(entry)
        self.on_change()

    async def ask_person(self, question: str, answers: tuple[str, ...] = ()) -> str:
        """
        Show a question to the person and wait for the answer.
        """
        if self.stands_since is None:
            self.stands_since = monotonic()
        self.answer = asyncio.get_running_loop().create_future()
        self.run.status = RunStatus.ASKING
        self.add_entry(
            RunEntry(
                kind=EntryKind.QUESTION,
                text=question,
                answers=answers,
                seen=self.last_seen,
                picture=self.last_picture_name,
            ),
        )
        # The person can answer in an hour: another run works meanwhile.
        self.last_seen = ''
        self.last_picture_name = None
        self.slot.release()
        if not self.actions.is_page_taken:
            self.reader.release_choosers()
        try:
            text: str = await self.answer
            await self.is_given_back.wait()

        finally:
            self.answer = None
            self.reader.catch_choosers()
            self.run.status = RunStatus.WAITING
        self.on_change()
        await self.slot.acquire()
        self.run.status = RunStatus.RUNNING
        self._let_clock_go()
        self.add_entry(RunEntry(kind=EntryKind.PERSON, text=text))

        return text

    def hear(self, text: str):
        """
        Take words of the person in the middle of the work, the next answer of the model has them.
        """
        self.is_led = True
        self.path.forget()
        self.add_entry(RunEntry(kind=EntryKind.PERSON, text=text))

    async def give_page(self):
        """
        Let the person drive the page, a step that the AI has begun there ends first.
        """
        self.was_driven = True
        if self.stands_since is None:
            self.stands_since = monotonic()
        self.actions.is_page_taken = True
        self.run.is_page_taken = True
        self.is_given_back.clear()
        self.on_change()
        await self.is_page_free.wait()
        self.reader.mouse.trail.is_over = True

    def take_page(self, text: str):
        """
        Go on with the page that the person gives back, with their words about it.
        """
        self.actions.is_page_taken = False
        self.run.is_page_taken = False
        self.driver_text = text
        self.reader.catch_choosers()
        if not self.answer:
            self._let_clock_go()
        self.is_given_back.set()
        self.on_change()
        question: RunEntry = self.run.entries[-1]
        # An open 'Yes' or 'No' stays open: it is about the AI and not about the page.
        if (
            not self.answer
            or self.answer.done()
            or question.answers not in ((), DRIVEN_ANSWERS)
        ):
            return

        self.driver_text = ''
        self.answer.set_result(text or DRIVEN_ANSWERS[0])

    def note_driving(self, text: str):
        """
        Write down what became of the typing of the person, beside the line that they drive.
        """
        if not text:
            return

        last_entry: RunEntry = self.run.entries[-1]
        if last_entry.text != DRIVEN_TEXT:
            self.driving_note = text
            return

        last_entry.outcome = text
        self.on_change()

    async def _wait_page(self):
        """
        Wait while the person drives the page, the way of the run is not one of the AI then.
        """
        if not self.was_driven:
            return

        self.is_led = True
        self.path.forget()
        if self.actions.is_page_taken:
            await self.ask_person(DRIVEN_TEXT, DRIVEN_ANSWERS)
        else:
            self.add_entry(RunEntry(kind=EntryKind.NOTE, text=DRIVEN_LOG_TEXT))
        if self.driver_text:
            self.hear(self.driver_text)
        self.driver_text = ''
        self.was_driven = False

    async def _use_page(
        self,
        step: Coroutine[None, None, T],
        can_stop: bool,
    ) -> T:
        """
        Do a step on the page, one that can stop ends at once when the person takes the page.
        """
        self.is_page_free.clear()
        job: asyncio.Task[T] = asyncio.create_task(step)
        try:
            while not job.done():
                await asyncio.wait([job], timeout=self.page_poll_s)
                if job.done() or not self.actions.is_page_taken:
                    continue

                if self.actions.is_page_idle:
                    self.is_page_free.set()
                elif can_stop:
                    job.cancel()
                    await asyncio.wait([job])
                    raise PageTakenError('the person has taken the page')

            return job.result()

        finally:
            job.cancel()
            self.is_page_free.set()

    def _list_orders(self) -> str:
        """
        Return all words of the person in this run.
        """
        return '\n'.join(
            entry.text
            for entry in self.run.entries
            if entry.kind is EntryKind.PERSON
        )

    def _list_later_words(self) -> list[str]:
        """
        Return what the person has said after the task, without the answers to questions.
        """
        return [
            entry.text
            for last_entry, entry in pairwise(self.run.entries)
            if entry.kind is EntryKind.PERSON
            and last_entry.kind is not EntryKind.QUESTION
        ]

    def _find_given_text(self) -> str:
        """
        Return all words of the person in this run and the rules for all tasks.
        """
        return f'{self._list_orders()}\n{self.rules}'

    def _find_shown_text(self) -> str:
        """
        Return the notes and the questions of this run, the person can read them before its end.
        """
        questions: list[str] = [
            f'{entry.text} {" ".join(entry.answers)}'
            for entry in self.run.entries
            if entry.kind is EntryKind.QUESTION
        ]
        host: str = SiteBook.determine_host(self.last_view.url)

        return '\n'.join((self.notes, self.sites.find_text(host), *questions))

    def _generate_prompt(self) -> str:
        """
        Generate the rules for the model, with the values and the rented number of the task.
        """
        sms_actions: str = NUMBER_PROMPT if self.actions.phone else ASK_NUMBER_PROMPT
        look_action: str = LOOK_ACTION if self.model.can_see else ''
        prompt: str = AGENT_PROMPT.replace('{sms_actions}', sms_actions).replace(
            '{look_action}',
            look_action,
        )
        names: list[str] = [
            *self.book.text_by_name,
            *(self.actions.phone.number_names if self.actions.phone else ()),
        ]
        if not names:
            return prompt

        return prompt + VALUES_RULE.replace('{example}', f'{{{names[0]}}}')

    def _generate_values(self) -> str:
        """
        Generate the values of the task, only the names of the secret ones.
        """
        # 'is secret' reads as 'nobody has given it': models made up a password of their own.
        lines: list[str] = [
            (
                f'{{{name}}}: the browser keeps it, write {{{name}}} and it is typed'
                if self.book.is_secret(name)
                else f'{{{name}}} = {text}'
            )
            for name, text in self.book.text_by_name.items()
        ]
        lines.extend(
            PASSKEY_VALUE_TEXT.format(site=site)
            for site in self.passkey_sites
        )
        if self.actions.phone:
            lines.extend(self.actions.phone.generate_values())

        return '\n'.join(lines)

    def generate_log(self) -> str:
        """
        Generate what the run has done so far.
        """
        lines: list[str] = []
        number: int = 0
        for entry in self.run.entries[1:]:
            if entry.seen:
                lines.append(f'Saw: {entry.seen}')
            if entry.kind is EntryKind.STEP:
                number += 1
                lines.append(f'{number}. {entry.text} -> {entry.outcome}')
            elif entry.text in (DRIVEN_TEXT, DRIVEN_LOG_TEXT):
                lines.append(f'{DRIVEN_LOG_TEXT} {entry.outcome}'.strip())
            elif entry.answers in (EXIT_ANSWERS, START_ANSWERS):
                # 'The IP of ann has changed: 203.0.113.7 → …' is not for the provider.
                continue
            elif entry.kind is EntryKind.QUESTION:
                lines.append(f'You asked: {entry.text}')
            elif entry.kind is EntryKind.PERSON:
                lines.append(f'The person: {entry.text}')
            elif entry.kind is EntryKind.RESULT:
                lines.append(f'You ended: {entry.text}')
            elif entry.kind is EntryKind.NOTE:
                lines.append(entry.outcome or entry.text)

        return '\n'.join(lines)

    def _generate_found(self) -> str:
        """
        Generate what the run has written down for the person.
        """
        return '\n'.join(f'{name}: {text}' for name, text in self.run.result_by_name.items())

    @staticmethod
    def _generate_list(texts: list[str]) -> str:
        """
        Generate a line for each text.
        """
        return '\n'.join(f'- {text}' for text in texts)

    def _generate_question(self, view: PageView) -> str:
        """
        Generate what the model gets in one turn, the page last.
        """
        parts: list[str] = [f'TASK:\n{self.run.entries[0].text}']
        values: str = self._generate_values()
        if values:
            parts.append(f'VALUES:\n{values}')
        if self.rules:
            parts.append(f'RULES OF THE PERSON FOR ALL TASKS:\n{self.rules}')
        if self.is_planned:
            parts.append(PLANNED_START_TEXT)
        site_notes: str = self.sites.find_text(SiteBook.determine_host(view.url))
        if site_notes:
            parts.append(f'WHAT OTHER TASKS HAVE LEARNED ABOUT THIS SITE:\n{site_notes}')
        if self.notes:
            parts.append(
                'NOTES FROM EARLIER RUNS, follow them as long as the page agrees and give the '
                f'actions of a whole page in one answer:\n{self.notes}',
            )
        result_names: list[str] = self.find_result_names()
        if self.asked_names:
            parts.append(ASKED_NAMES_TEXT.format(names=', '.join(self.asked_names)))
        elif result_names:
            parts.append(
                'NAMES THAT OTHER RUNS OF THIS TASK HAVE IN "found", use the same ones:\n'
                f'{", ".join(result_names[:12])}',
            )
        if self.looks and self.model.can_see:
            looks: str = self._generate_list(self.looks)
            parts.append(LOOKS_TEXT.format(looks=looks))
            # Trap: without these lines "write to this seller too" is left undone in 3 runs of 8.
            later_words: list[str] = self._list_later_words()
            if later_words:
                words: str = self._generate_list(later_words)
                parts.append(LATER_WORDS_TEXT.format(words=words))
        parts.append(f'DONE SO FAR:\n{self.generate_log() or "nothing"}')
        if self.run.result_by_name:
            parts.append(f'WRITTEN DOWN ALREADY:\n{self._generate_found()}')
        parts.append(f'THE PAGE NOW:\n{view.text}')

        return '\n\n'.join(parts)

    @staticmethod
    def write_talk(run: AiRun, folder: Path, entry: TalkEntry):
        """
        Add a question to the model and its answer to the file that the person can read.
        """
        run.cost_usd += entry.cost_usd or 0.0
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (folder / TALK_FILE).open('a', encoding='utf-8') as talk_file:
            talk_file.write(f'{entry.model_dump_json()}\n')

    async def _ask(
        self,
        kind: TalkKind,
        prompt: str,
        question: str,
        picture: bytes | None = None,
        temperature: float | None = None,
    ) -> str:
        """
        Ask the model without the secret values and keep the talk.
        """
        question = self.book.hide(question)
        try:
            reply: ModelReply = await self.model.ask(
                prompt=prompt,
                text=question,
                picture=picture,
                temperature=temperature,
            )

        except ModelError as error:
            self.run.cost_usd += error.cost_usd
            raise

        self.write_talk(
            run=self.run,
            folder=self.run_folder,
            entry=TalkEntry(
                kind=kind,
                question=question,
                answer=self.book.hide(reply.text),
                cost_usd=reply.cost_usd,
            ),
        )

        return reply.text

    @staticmethod
    def parse_json(text: str) -> dict:
        """
        Parse the first JSON object of an answer, also inside a block of code or after some words.
        """
        decoder: json.JSONDecoder = json.JSONDecoder(strict=False)
        start: int = text.find('{')
        while start >= 0:
            try:
                raw_answer, _ = decoder.raw_decode(text, start)

            except ValueError:
                start = text.find('{', start + 1)
                continue

            # A model can end a text within an emoji: '"Shop \ud83d"'.
            return replace_half_emoji(raw_answer)

        raise ValueError('no JSON object')

    @classmethod
    def parse_turn(cls, text: str) -> AgentTurn:
        """
        Parse the actions of an answer, one action without a list too.
        """
        raw_turn: dict = cls.parse_json(text)
        if 'do' in raw_turn:
            raw_turn = {'actions': [raw_turn]}

        return AgentTurn.model_validate(raw_turn)

    async def _ask_model(self, view: PageView, picture: PagePicture | None) -> AgentTurn:
        """
        Ask the model for the next actions, again when its answer has a wrong form.
        """
        question: str = self._generate_question(view)
        prompt: str = self._generate_prompt()
        square: bytes | None = picture.generate_square() if picture else None
        problem: str = ''
        for _ in range(self.max_bad_answers):
            answer: str = await self._ask(
                kind=TalkKind.STEP,
                prompt=prompt,
                question=question + problem,
                picture=square,
            )
            self.run.turn_count += 1
            try:
                return self.parse_turn(answer)

            except ValueError as error:
                reason: str = str(error)
                if isinstance(error, ValidationError):
                    # The last line of its text is a link to errors.pydantic.dev.
                    first: ErrorDetails = error.errors()[0]
                    reason = f'{".".join(map(str, first["loc"]))}: {first["msg"]}'
                logger.warning(
                    'Model answered in a wrong form',
                    answer=self.book.hide(answer)[:300],
                )
                problem = f'\n\nYour last answer was no valid JSON with actions: {reason}'

        words: str = ' '.join(self.book.hide(answer).split())[:300]
        if '{' in words or not words:
            # The person reads why the run has ended, '{"actions": [{"do":' tells nothing.
            raise ModelError(
                f'{self.model.model} gave {self.max_bad_answers} answers without actions '
                'that the app can read',
            )

        raise ModelError(f'{self.model.model} gave no actions: {words}')

    async def _ask_photo(
        self,
        image: bytes,
        details: list[str],
    ) -> PhotoAnswer:
        """
        Ask the model what a photo alone shows, a second time when its answer has a wrong form.
        """
        question: str = (
            f'TASK:\n{self.run.entries[0].text}\n\n'
            f'THE DETAILS:\n{self._generate_list(details)}'
        )
        for _ in range(2):
            answer: str = await self._ask(
                kind=TalkKind.PHOTO,
                prompt=PHOTO_PROMPT,
                question=question,
                picture=image,
                temperature=0.0,
            )
            try:
                return PhotoAnswer.model_validate(self.parse_json(answer))

            except (ValidationError, ValueError):
                logger.warning(
                    'Photo in a wrong form',
                    answer=self.book.hide(answer)[:300],
                )

        raise ActionError(f'{self.model.model} did not say what it shows')

    def _list_missing_looks(self, url: str) -> list[str]:
        """
        Return the marks of the thing to find that no photo of a page has shown yet.
        """
        return [
            look
            for look in self.looks
            if look not in self.shown_looks_by_url[url]
        ]

    async def _look_closer(
        self,
        action: AgentAction,
        view: PageView,
        entry: RunEntry,
    ) -> str:
        """
        Return in words what a place of the screenshot shows in full size.
        """
        if not self.model.can_see:
            raise ActionError(f'{self.model.model} takes no pictures')

        # Trap: beside a wish like "is there a lever on the small photo" half of the marks get lost.
        is_known: bool = not self._list_missing_looks(view.url)
        details: list[str] = [action.text] if is_known else self.looks
        if is_known and not action.text:
            raise ActionError('look needs "text": what to find out there')

        image: bytes = self.actions.cut_place(
            action=action,
            view=view,
            picture=self.last_picture,
        )
        # Trap: a model that has seen no levers asks again until an answer says "yes".
        question_key: int = hash((image, *details))
        if question_key in self.seen_photos:
            raise ActionError('you have looked there already: look closer at another photo')

        self.seen_photos.add(question_key)
        self.has_looked = True
        entry.close_up = f'{len(self.run.entries) - 1:03}-closer.jpg'
        (self.run_folder / entry.close_up).write_bytes(image)
        self.on_change()
        photo: PhotoAnswer = await self._ask_photo(image=image, details=details)
        self.shown_looks_by_url[view.url].update(
            detail.detail
            for detail in photo.details
            if detail.fits
        )
        shown: str = '; '.join(
            f'{detail.detail}: {detail.mark}, {detail.shown}'
            for detail in photo.details
        )
        if is_known:
            return shown

        missing_looks: str = ', '.join(self._list_missing_looks(view.url))
        if missing_looks:
            return f'{shown}. No photo of this page has shown yet: {missing_looks}'

        return f'{shown}. The photos of this page have shown every detail'

    async def _run_actions(
        self,
        turn: AgentTurn,
        view: PageView,
        picture_name: str | None,
        is_recalled: bool,
    ) -> list[AgentAction]:
        """
        Run the actions of a turn until one fails or the page is another one, return the good ones.
        """
        good_actions: list[AgentAction] = []
        first_entry: RunEntry | None = None
        seen: str = turn.seen
        for index, action in enumerate(turn.actions):
            if action.do in FINAL_ACTIONS:
                break

            if index:
                change: str | None = await self.actions.find_change(
                    action=action,
                    last_action=turn.actions[index - 1],
                    view=view,
                )
                if change:
                    left_count: int = len(turn.actions) - index
                    ending: str = '' if left_count == 1 else 's'
                    self.add_entry(
                        RunEntry(
                            kind=EntryKind.NOTE,
                            text=f'{left_count} planned action{ending} left out: {change}',
                        ),
                    )
                    break

            if self.was_driven:
                break

            entry: RunEntry = RunEntry(
                kind=EntryKind.STEP,
                text=self.actions.describe(action=action, view=view),
                seen=seen,
                picture=picture_name,
                is_recalled=is_recalled,
            )
            # A question has its own line and shows what it is about.
            if action.do is ActionKind.ASK:
                self.last_seen = seen
                self.last_picture_name = picture_name
            else:
                self.add_entry(entry)
                first_entry = first_entry or entry
            seen = ''
            picture_name = None
            try:
                if action.do is ActionKind.LOOK:
                    entry.outcome = await self._look_closer(
                        action=action,
                        view=view,
                        entry=entry,
                    )
                else:
                    entry.outcome = await self._use_page(
                        step=self.actions.run(action=action, view=view),
                        can_stop=action.do in STOPPABLE_ACTIONS,
                    )

            except ACTION_ERRORS as error:
                # Page.goto fails with the whole address, '?key=…' of a value too.
                reason: str = self.book.hide(describe_error(error))
                entry.outcome = f'did not work: {reason[:600]}'
                if action.do is ActionKind.ASK:
                    self.add_entry(entry)
                self._draw_mouse(entry=first_entry, number=index + 1)
                self.on_change()
                break

            good_actions.append(action)
            self._draw_mouse(entry=first_entry, number=index + 1)
            self.on_change()

        return good_actions

    def _write_picture(self, picture: PagePicture, name: str):
        """
        Write a screenshot with the way of the mouse over it.
        """
        trail: MouseTrail = self.reader.mouse.trail
        (self.run_folder / name).write_bytes(picture.generate_page(trail))
        trail.is_drawn = True

    def _draw_mouse(self, entry: RunEntry | None, number: int):
        """
        Draw what the mouse has done in a turn on its screenshot.
        """
        if not entry or not entry.picture or self.reader.mouse.trail.is_drawn:
            return

        # Chrome shows the old file again for an address that it knows.
        old_name: str = entry.picture
        entry.picture = f'{old_name.partition(".")[0]}.{number}.jpg'
        self._write_picture(picture=self.last_picture, name=entry.picture)
        (self.run_folder / old_name).unlink(missing_ok=True)

    def _save_picture(self, picture: PagePicture | None) -> str | None:
        """
        Save the screenshot of a turn for the person and return its name.
        """
        if not picture:
            return None

        name: str = f'{len(self.run.entries):03}.jpg'
        self.run_folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._write_picture(picture=picture, name=name)

        return name

    async def _check_limits(self):
        """
        Ask the person before a run goes over its money or its turns.
        """
        is_costly: bool = self.run.cost_usd >= self.cost_limit_usd
        if not is_costly and self.run.turn_count < self.turn_limit:
            return

        answer: str = await self.ask_person(
            f'{self.run.turn_count} turns and ${self.run.cost_usd:.2f} so far. Go on?',
            LIMIT_ANSWERS,
        )
        if SecretGuard.is_no(answer):
            raise RefusedError(f'Stopped by you after ${self.run.cost_usd:.2f}')

        self.cost_limit_usd = self.run.cost_usd + self.max_cost_usd
        self.turn_limit = self.run.turn_count + self.max_turns

    def _count_same(self, turn: AgentTurn, view: PageView) -> int:
        """
        Count how often the model did the same on the same page.
        """
        steps: list[str] = [
            self.actions.describe(action=action, view=view)
            for action in turn.actions
        ]
        targets: list[PageElement] = [
            view.element_by_number[action.on]
            for action in turn.actions
            if action.on in view.element_by_number
        ]
        state: list[str] = [view.text]
        if targets:
            # An ad of another site in a frame is a new one every time.
            is_framed: bool = any(target.is_framed for target in targets)
            state = [
                f'{element.title} {element.value} {element.marks}'
                for element in view.elements
                if is_framed or not element.is_framed
            ]
        key: str = '\n'.join((view.url, *steps, *state))
        self.count_by_turn[key] += 1

        return self.count_by_turn[key]

    def _generalize_name(self, name: str) -> str:
        """
        Return a name that fits all profiles: 'delivery cost to Berlin' -> 'delivery cost'.
        """
        for text in self.book.text_by_name.values():
            if not text or not name.casefold().endswith(f' {text.casefold()}'):
                continue

            words: list[str] = name[:-len(text)].split()
            if words[-1].casefold() in LINK_WORDS and len(words) > 1:
                return ' '.join(words[:-1])

        return name

    @staticmethod
    def _list_name_words(name: str) -> list[str]:
        """
        Return the words of a name in one order: 'cost of delivery', 'Delivery cost' -> the same.
        """
        words: list[str] = [
            word
            for word in re.split(r'[\s_:,.-]+', name.casefold())
            if word
        ]
        told_words: set[str] = set(words) - NAME_FILLERS
        # 'Train from Paris to Berlin' is not 'train from Berlin to Paris'.
        if told_words & LINK_WORDS:
            return words

        return sorted(told_words)

    def _find_same_name(self, name: str) -> str:
        """
        Return the name that this or another run has given to the same thing.
        """
        words: list[str] = self._list_name_words(name)
        known_names: tuple[str, ...] = (
            *self.run.result_by_name,
            *self.asked_names,
            *self.find_result_names(),
        )
        for known_name in known_names:
            if self._list_name_words(known_name) == words:
                return known_name

        return name

    @staticmethod
    def _generate_place(texts: list[str], index: int) -> str:
        """
        Generate the words before a value without the row above: 'Valencia, 3–5 days, $41.20'.
        """
        shapes: list[str] = [
            re.sub(r'\d[\d.,]*', '0', text)
            for text in texts[:index + 1]
        ]
        first_index: int = max(index - 4, 0)
        for near_index in range(first_index, index):
            if shapes[near_index] == shapes[index]:
                first_index = near_index + 1

        return ', '.join(text[:60] for text in texts[first_index:index + 1] if text)

    def _find_place(self, text: str, view: PageView) -> str:
        """
        Return where a found value stands on a page, '' for no clear place.
        """
        texts: list[str] = [
            element.value or element.name
            for element in view.elements
        ]
        pattern: str = rf'(?<![\w.,]){re.escape(text)}(?!\w|[.,]\d)'
        places: list[str] = [
            self._generate_place(texts=texts, index=index)
            for index, found_text in enumerate(texts)
            if re.search(pattern, found_text, re.IGNORECASE)
        ]
        # Two lines can have the same price: 'Paris, $7.40' and 'Berlin, 3 days, $7.40'.
        words: set[str] = set(re.findall(r'\w{4,}', self.run.entries[0].text.casefold()))
        named_places: list[str] = [
            place
            for place in places
            if words & set(re.findall(r'\w{4,}', place.casefold()))
        ]
        if len(places) > 1:
            places = named_places

        return places[0] if len(places) == 1 else ''

    def _keep_found(self, text_by_name: dict[str, str], view: PageView):
        """
        Keep what the model has found on a page.
        """
        kept_names: set[str] = set()
        for raw_name, text in text_by_name.items():
            # A model lists the values of the task too: {"password": "{password}"}.
            is_value: bool = bool(PLACEHOLDER_PATTERN.fullmatch(text))
            # Trap: a model copies 'a thing that the task asks to write down' out of the format.
            if is_value or raw_name == FOUND_EXAMPLE:
                continue

            name: str = self._generalize_name(raw_name)
            same_name: str = self._find_same_name(name)
            # One answer: {"first day, last price": "1", "last day, first price": "2"}.
            if same_name not in kept_names:
                name = same_name
            kept_names.add(name)
            place: str = self._find_place(text=text, view=view)
            # Models repeat a value in later turns, where the site does not show it any more.
            if place or self.run.result_by_name.get(name) != text:
                self.place_by_name[name] = place
            self.run.result_by_name[name] = text

    def _keep_shown(self, seen: str, view: PageView):
        """
        Keep the lines of a page with the numbers that the model has seen there: '$588' of a sofa.
        """
        texts: list[str] = [
            element.value or element.name
            for element in view.elements
        ]
        figures: set[str] = set(re.findall(FIGURE_PATTERN, seen))
        shown_indexes: set[int] = set()
        for index, text in enumerate(texts):
            if figures & set(re.findall(FIGURE_PATTERN, text)):
                first_index: int = max(index - 2, 0)
                last_index: int = min(index + 2, len(texts) - 1)
                shown_indexes.update(range(first_index, last_index + 1))
        shown: str = ' | '.join(texts[index][:60] for index in sorted(shown_indexes))
        line: str = f'{view.url}: {shown[:self.max_shown_length]}'
        if shown and line not in self.shown_lines:
            self.shown_lines.append(line)

    def _finish(
        self,
        action: AgentAction,
        view: PageView,
        seen: str,
        picture_name: str | None,
    ):
        """
        Write the end of the task.
        """
        is_done: bool = action.do is ActionKind.DONE
        self.run.status = RunStatus.DONE if is_done else RunStatus.FAILED
        self._keep_found(text_by_name=action.values, view=view)
        self.add_entry(
            RunEntry(
                kind=EntryKind.RESULT,
                text=action.text or ('Done' if is_done else 'Failed'),
                seen=seen,
                picture=picture_name,
            ),
        )

    def _find_start_address(self) -> str:
        """
        Return the only address of a task, '' when it names another site too.
        """
        task_text: str = self.run.entries[0].text
        urls: set[str] = {url.rstrip('.,:;!?') for url in re.findall(URL_PATTERN, task_text)}
        rest: str = re.sub(URL_PATTERN, ' ', task_text)

        return urls.pop() if len(urls) == 1 and not re.search(SITE_PATTERN, rest) else ''

    async def _open_start_address(self):
        """
        Open the address of a task in an empty tab.
        """
        page: Page = await self.reader.get_page()
        address: str = self._find_start_address()
        if self.run.has_steps or page.url != 'about:blank' or not address:
            return

        await self._run_actions(
            turn=AgentTurn(
                actions=[
                    AgentAction(do=ActionKind.OPEN, text=address),
                ],
            ),
            view=PageView(url=page.url, text='', elements=[]),
            picture_name=None,
            is_recalled=False,
        )

    def _clean_names(self, names: list[str]) -> list[str]:
        """
        Return the first names of an answer without repeats and empty ones.
        """
        clean_names: list[str] = [
            name
            for name in dict.fromkeys(map(str.strip, names))
            if name
        ]

        return clean_names[:self.max_names]

    async def name_results(self) -> ResultNames:
        """
        Let the model name what the task asks to write down and the marks of what it has to find.
        """
        question: str = f'TASK:\n{self.run.entries[0].text}'
        used_names: list[str] = self.find_result_names()
        if used_names:
            question += f'\n\nNAMES IN USE:\n{", ".join(used_names[:12])}'
        answer: str = await self._ask(
            kind=TalkKind.NAMES,
            prompt=NAMES_PROMPT,
            question=question,
        )
        made: ResultNames = ResultNames.model_validate(self.parse_json(answer))

        return ResultNames(
            prompt=self.run.entries[0].text,
            names=self._clean_names(made.names),
            looks=self._clean_names(made.looks or []),
        )

    async def _look_at_photo(self, view: PageView):
        """
        Look closer at the big photo of a page before the model decides about it.
        """
        if not self.last_picture or not self.model.can_see:
            return

        photo: PageElement | None = self.last_picture.find_photo(view.elements)
        if not photo or not self._list_missing_looks(view.url):
            return

        image: bytes = self.last_picture.generate_close_up(photo.box)
        if hash((image, *self.looks)) in self.seen_photos:
            return

        await self._run_actions(
            turn=AgentTurn(
                actions=[
                    AgentAction(do=ActionKind.LOOK, on=photo.number),
                ],
            ),
            view=view,
            picture_name=None,
            is_recalled=False,
        )

    async def work(self):
        """
        Work on the task until it is done or cannot be done.
        """
        self.run.status = RunStatus.RUNNING
        self.on_change()
        await self._wait_page()
        await self._open_start_address()
        while True:
            await self._wait_page()
            await self._check_limits()
            try:
                view, picture = await self._use_page(
                    step=self.reader.read(),
                    can_stop=True,
                )

            except PageTakenError:
                continue

            if self.reader.is_opened_again:
                self.reader.is_opened_again = False
                self.add_entry(
                    RunEntry(
                        kind=EntryKind.NOTE,
                        text='The tab has crashed, its page was opened again in a new one',
                    ),
                )
            if not self.actions.is_open_address(view.url):
                address: str = self.book.hide(view.url)
                raise ActionError(CLOSED_ADDRESS_TEXT.format(address=address))

            if view.url == ERROR_PAGE_URL:
                await self.wait_proxy()
            self.last_view = view
            self.last_picture = picture
            host: str = SiteBook.determine_host(view.url)
            if host:
                self.run.last_url = self.book.hide(view.url)
            if host and host not in self.run.hosts:
                self.run.hosts.append(host)
            picture_name: str | None = self._save_picture(picture)
            recalled: AgentTurn | None = None
            if not self.has_looked:
                recalled = self.path.recall(view)
            if not recalled:
                await self._look_at_photo(view)
            turn: AgentTurn = recalled or await self._ask_model(view=view, picture=picture)
            has_looked: bool = self.has_looked
            self.has_looked = False
            was_driven: bool = self.was_driven
            await self._wait_page()
            self._keep_found(text_by_name=turn.found, view=view)
            if was_driven:
                continue

            first: AgentAction = turn.actions[0]
            if first.do in FINAL_ACTIONS:
                self._finish(
                    action=first,
                    view=view,
                    seen=turn.seen,
                    picture_name=picture_name,
                )
                return

            self._keep_shown(seen=turn.seen, view=view)
            same_count: int = 0
            # A slow site can need more than one pause of the same length.
            if not self.reader.watch.is_unanswered():
                same_count = self._count_same(turn=turn, view=view)
            if same_count >= self.max_same_turns:
                raise ActionError(
                    f'The AI did the same {same_count} times and nothing changed',
                )

            good_actions: list[AgentAction] = await self._run_actions(
                turn=turn,
                view=view,
                picture_name=picture_name,
                is_recalled=bool(recalled),
            )
            self.path.remember(
                view=view,
                actions=[
                    action
                    for action in good_actions
                    if action.do is not ActionKind.LOOK
                ],
                has_found=bool(turn.found) or has_looked,
            )
            # What the last run did next was right for another answer of the person.
            if any(action.do is ActionKind.ASK for action in good_actions):
                self.path.forget()
            if recalled:
                self.run.recalled_count += 1
                if len(good_actions) < len(recalled.actions):
                    self.path.break_off()
            if same_count >= 3:
                self.add_entry(
                    RunEntry(
                        kind=EntryKind.NOTE,
                        text=f'The AI did the same {same_count} times and nothing changed',
                        outcome=(
                            f'You did the same {same_count} times and nothing changed: '
                            'do otherwise'
                        ),
                    ),
                )

    def _generate_proof(self) -> str:
        """
        Generate what the run has done, for the check of it.
        """
        found_lines: list[str] = []
        for name, text in self.run.result_by_name.items():
            place: str = self.place_by_name.get(name, '')
            found_lines.append(f'{name}: {text}{f" (its page: {place})" if place else ""}')
        shown_lines: list[str] = self.shown_lines[-self.max_shown_pages:]
        missing_names: list[str] = [
            name
            for name in self.asked_names
            if name not in self.run.result_by_name
        ]
        if missing_names:
            found_lines.append(f'Nothing under these names: {", ".join(missing_names)}')

        return '\n\n'.join((
            f'TASK:\n{self._list_orders()}',
            *([PLANNED_START_TEXT] if self.is_planned else ()),
            f'VALUES:\n{self._generate_values() or "none"}',
            f'STEPS:\n{self.generate_log()}',
            f'WHAT WAS PRESSED:\n{self.actions.presses.generate_proof() or "nothing to add"}',
            f'WRITTEN DOWN:\n{chr(10).join(found_lines) or "nothing"}',
            f'EARLIER PAGES:\n{chr(10).join(shown_lines) or "nothing to add"}',
            f'THE LAST PAGE:\n{self.last_view.text if self.last_view else "none"}',
            VERDICT_LANGUAGE,
        ))

    async def _ask_verdict(self) -> VerdictAnswer:
        """
        Ask the model to check the run, a second time when its answer has a wrong form.
        """
        question: str = self._generate_proof()
        square: bytes | None = None
        if self.last_picture:
            square = self.last_picture.generate_square()
        for _ in range(2):
            answer: str = await self._ask(
                kind=TalkKind.VERDICT,
                prompt=VERDICT_PROMPT,
                question=question,
                picture=square,
            )
            try:
                return VerdictAnswer.model_validate(self.parse_json(answer))

            except (ValidationError, ValueError):
                logger.warning('Check in a wrong form', answer=self.book.hide(answer)[:300])

        return VerdictAnswer(verdict=Verdict.UNCLEAR, reason=NO_CHECK_TEXT)

    def _keep_forgotten(self, text_by_name: dict[str, str]) -> bool:
        """
        Keep what a run has said at its end and has not written down, return if there was any.
        """
        ending: str = f'{self.run.entries[-1].text}\n{self.last_view.text}'
        written: str = '\n'.join(self.run.result_by_name.values())
        forgotten: dict[str, str] = {
            name: text
            for name, text in text_by_name.items()
            if text in ending and text not in written
        }
        self._keep_found(text_by_name=forgotten, view=self.last_view)

        return bool(forgotten)

    def _find_doubt(self) -> str | None:
        """
        Return why a run that looks good needs a look of the person.
        """
        presses: PressBook = self.actions.presses
        if presses.double_step:
            return f'Sent twice: {presses.double_step}. Look if the site has two orders'

        left_name: str | None = presses.find_left_value(
            steps='\n'.join(
                entry.text
                for entry in self.run.entries
                if entry.kind is EntryKind.STEP and entry.outcome.startswith('ok')
            ),
        )
        if left_name:
            return f'The field for {{{left_name}}} was left empty. Look if the site needs it'

        return None

    async def judge(self):
        """
        Let the model compare all that the task asks for with what the run has done.
        """
        answer: VerdictAnswer = await self._ask_verdict()
        is_success: bool = answer.verdict is Verdict.SUCCESS
        # Trap: a model adds a value to "found" by itself and fails the run without it.
        has_news: bool = self._keep_forgotten(answer.found)
        if has_news and (answer.mistakes or not is_success):
            answer = await self._ask_verdict()
        reason: str = answer.reason
        # A model writes "success" also under a list with a wrong line.
        if answer.mistakes and answer.verdict is Verdict.SUCCESS:
            reason = answer.mistakes
        self.run.verdict = Verdict.FAILED if answer.mistakes else answer.verdict
        self.actions.presses.follow(self.last_view)
        doubt: str | None = self._find_doubt()
        if doubt and self.run.verdict is Verdict.SUCCESS:
            self.run.verdict = Verdict.UNCLEAR
            reason = doubt
        self.run.verdict_reason = self.book.hide(reason)
        self.run.is_reason_by_ai = reason not in (doubt, NO_CHECK_TEXT)

    async def learn(self) -> LearnedNotes | None:
        """
        Let the model write down what the next runs and other tasks can use.
        """
        site_lines: list[str] = [
            f'{host}: {self.sites.find_text(host) or "no notes yet"}'
            for host in self.run.hosts
        ]
        answer: str = await self._ask(
            kind=TalkKind.NOTES,
            prompt=NOTES_PROMPT,
            question=(
                f'TASK:\n{self.run.entries[0].text}\n\nVALUES:\n{self._generate_values()}\n\n'
                f'HOW IT ENDED:\n{self.run.verdict or "unclear"}: {self.run.verdict_reason}\n\n'
                f'OLD NOTES OF THE TASK:\n{self.notes or "none"}\n\n'
                f'SITES WITH THEIR OLD NOTES:\n{chr(10).join(site_lines)}\n\n'
                f'WHAT WAS DONE:\n{self.generate_log()}\n\n{NOTES_LANGUAGE}'
            ),
        )
        try:
            learned: LearnedNotes = LearnedNotes.model_validate(self.parse_json(answer))

        except (ValidationError, ValueError):
            logger.warning('Notes in a wrong form', answer=self.book.hide(answer)[:200])
            return None

        # Only sites of this run: a page cannot write notes about another site.
        return learned.model_copy(
            update={
                'task': self.book.hide(learned.task),
                'sites': {
                    host: self.book.hide(text)
                    for host, text in learned.sites.items()
                    if host in self.run.hosts
                },
            },
        )
