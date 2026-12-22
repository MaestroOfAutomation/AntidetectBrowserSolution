import asyncio
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from time import monotonic

from loguru import logger
from pydantic import ValidationError

from antidetect.ai.actions import ACTION_ERRORS, ActionError, ActionRunner
from antidetect.ai.constants import (
    AGENT_PROMPT,
    ASK_NUMBER_PROMPT,
    LINK_WORDS,
    NOTES_LANGUAGE,
    NOTES_PROMPT,
    SMS_ACTIONS_PROMPT,
    TALK_FILE,
    VERDICT_LANGUAGE,
    VERDICT_PROMPT,
)
from antidetect.ai.five_sim import FiveSimClient
from antidetect.ai.model import ModelClient, ModelError
from antidetect.ai.page_reader import PageReader
from antidetect.ai.path import PathBook
from antidetect.ai.picture import PagePicture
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
    PageView,
    RentedNumber,
    RunEntry,
    RunStatus,
    SmsLimits,
    TalkEntry,
    TalkKind,
    Verdict,
    VerdictAnswer,
)
from antidetect.ai.value_book import PLACEHOLDER_PATTERN, ValueBook

FINAL_ACTIONS: frozenset[ActionKind] = frozenset({ActionKind.DONE, ActionKind.FAIL})


class RunSlot:
    """
    Place of a run among those that work at once.
    """

    def __init__(self, semaphore: asyncio.Semaphore):
        self.semaphore: asyncio.Semaphore = semaphore
        self.is_held: bool = False

    async def acquire(self):
        """
        Wait for a place.
        """
        await self.semaphore.acquire()
        self.is_held = True

    def release(self):
        """
        Give the place to another run, a second time changes nothing.
        """
        if self.is_held:
            self.is_held = False
            self.semaphore.release()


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
        sms: FiveSimClient | None,
        sms_limits: SmsLimits,
        on_number: Callable[[RentedNumber], None],
        max_cost_usd: float,
        rules: str,
        sites: SiteBook,
        find_result_names: Callable[[], list[str]],
        run_folder: Path,
        slot: RunSlot,
        on_change: Callable[[], None],
    ):
        self.run: AiRun = run
        self.notes: str = task.notes
        self.model: ModelClient = model
        self.reader: PageReader = reader
        self.book: ValueBook = reader.book
        self.actions: ActionRunner = ActionRunner(
            task_text=run.entries[0].text,
            reader=reader,
            guard=guard,
            sms=sms,
            sms_limits=sms_limits,
            on_number=on_number,
            ask_person=self.ask_person,
        )
        self.path: PathBook = PathBook(
            path=task.path,
            prompt=run.entries[0].text,
            book=self.book,
        )
        self.answer: asyncio.Future[str] | None = None
        self.waited_s: float = 0.0
        self.max_cost_usd: float = max_cost_usd
        self.max_turns: int = 60
        self.rules: str = rules
        self.sites: SiteBook = sites
        self.find_result_names: Callable[[], list[str]] = find_result_names
        self.run_folder: Path = run_folder
        self.slot: RunSlot = slot
        self.last_seen: str = ''
        self.last_picture_name: str | None = None
        self.last_view: PageView | None = None
        self.last_picture: PagePicture | None = None
        self.on_change: Callable[[], None] = on_change
        self.count_by_turn: Counter[str] = Counter()
        self.is_led: bool = False
        self.max_bad_answers: int = 3
        self.max_same_turns: int = 6

    def add_entry(self, entry: RunEntry):
        """
        Write a line of the run.
        """
        self.run.entries.append(entry)
        self.on_change()

    async def ask_person(self, question: str, answers: tuple[str, ...] = ()) -> str:
        """
        Show a question to the person and wait for the answer.
        """
        started_at: float = monotonic()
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
        try:
            text: str = await self.answer

        finally:
            self.answer = None
            self.run.status = RunStatus.WAITING
        self.on_change()
        await self.slot.acquire()
        self.run.status = RunStatus.RUNNING
        self.waited_s += monotonic() - started_at
        self.add_entry(RunEntry(kind=EntryKind.PERSON, text=text))

        return text

    def hear(self, text: str):
        """
        Take words of the person in the middle of the work, the next answer of the model has them.
        """
        self.is_led = True
        self.path.forget()
        self.add_entry(RunEntry(kind=EntryKind.PERSON, text=text))

    def _list_orders(self) -> str:
        """
        Return all words of the person in this run.
        """
        return '\n'.join(
            entry.text
            for entry in self.run.entries
            if entry.kind is EntryKind.PERSON
        )

    def _generate_prompt(self) -> str:
        """
        Generate the rules for the model, with the numbers of 5sim when the run may rent them.
        """
        sms_actions: str = SMS_ACTIONS_PROMPT if self.actions.sms else ASK_NUMBER_PROMPT

        return AGENT_PROMPT.replace('{sms_actions}', sms_actions)

    def _generate_values(self) -> str:
        """
        Generate the values of the task, only the names of the secret ones.
        """
        lines: list[str] = [
            f'{{{name}}} is secret' if self.book.is_secret(name) else f'{{{name}}} = {text}'
            for name, text in self.book.text_by_name.items()
        ]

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
            elif entry.kind is EntryKind.QUESTION:
                lines.append(f'You asked: {entry.text}')
            elif entry.kind is EntryKind.PERSON:
                lines.append(f'The person: {entry.text}')
            elif entry.kind is EntryKind.RESULT:
                lines.append(f'You ended: {entry.text}')
            elif entry.kind is EntryKind.NOTE:
                lines.append(entry.text)

        return '\n'.join(lines)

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
        site_notes: str = self.sites.find_text(SiteBook.determine_host(view.url))
        if site_notes:
            parts.append(f'WHAT OTHER TASKS HAVE LEARNED ABOUT THIS SITE:\n{site_notes}')
        if self.notes:
            parts.append(
                'NOTES FROM EARLIER RUNS, follow them as long as the page agrees and give the '
                f'actions of a whole page in one answer:\n{self.notes}',
            )
        result_names: list[str] = self.find_result_names()
        if result_names:
            parts.append(
                'NAMES THAT OTHER RUNS OF THIS TASK HAVE IN "values", use the same ones:\n'
                f'{", ".join(result_names[:12])}',
            )
        parts.append(f'DONE SO FAR:\n{self.generate_log() or "nothing"}')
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
        picture: PagePicture | None = None,
    ) -> str:
        """
        Ask the model without the secret values and keep the talk.
        """
        question = self.book.hide(question)
        reply: ModelReply = await self.model.ask(
            prompt=prompt,
            text=question,
            picture=picture.generate_square() if picture else None,
        )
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

            return raw_answer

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
        problem: str = ''
        for _ in range(self.max_bad_answers):
            answer: str = await self._ask(
                kind=TalkKind.STEP,
                prompt=prompt,
                question=question + problem,
                picture=picture,
            )
            self.run.turn_count += 1
            try:
                return self.parse_turn(answer)

            except (ValidationError, ValueError) as error:
                reason: str = str(error).splitlines()[-1].strip()
                logger.warning(
                    'Model answered in a wrong form',
                    answer=self.book.hide(answer)[:300],
                )
                problem = f'\n\nYour last answer was no valid JSON with actions: {reason}'

        words: str = ' '.join(self.book.hide(answer).split())[:300]

        raise ModelError(f'{self.model.model} gave no actions: {words}')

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
                    self.add_entry(
                        RunEntry(
                            kind=EntryKind.NOTE,
                            text=f'{len(turn.actions) - index} planned actions left out: {change}',
                        ),
                    )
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
            seen = ''
            picture_name = None
            try:
                entry.outcome = await self.actions.run(
                    action=action,
                    view=view,
                    orders=self._list_orders(),
                )

            except ACTION_ERRORS as error:
                entry.outcome = f'did not work: {str(error).splitlines()[0][:300]}'
                self.on_change()
                break

            good_actions.append(action)
            self.on_change()

        return good_actions

    def _save_picture(self, picture: PagePicture | None) -> str | None:
        """
        Save the screenshot of a turn for the person and return its name.
        """
        if not picture:
            return None

        name: str = f'{len(self.run.entries):03}.jpg'
        self.run_folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.run_folder / name).write_bytes(picture.generate_page())

        return name

    async def _check_limits(self):
        """
        Ask the person before a run goes over its money or its turns.
        """
        is_costly: bool = self.run.cost_usd >= self.max_cost_usd
        if not is_costly and self.run.turn_count < self.max_turns:
            return

        await self.ask_person(
            f'{self.run.turn_count} turns and ${self.run.cost_usd:.2f} so far. Go on?',
        )
        self.max_cost_usd = self.run.cost_usd + self.max_cost_usd
        self.max_turns += 60

    def _count_same(self, turn: AgentTurn, view: PageView) -> int:
        """
        Count how often the model did the same on the same page.
        """
        key: str = view.text + turn.model_dump_json(include={'actions'})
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

    def _finish(self, action: AgentAction, seen: str, picture_name: str | None):
        """
        Write the end of the task.
        """
        is_done: bool = action.do is ActionKind.DONE
        self.run.status = RunStatus.DONE if is_done else RunStatus.FAILED
        # A model lists the values of the task too: {"password": "{password}"}.
        self.run.result_by_name |= {
            self._generalize_name(name): text
            for name, text in action.values.items()
            if not PLACEHOLDER_PATTERN.fullmatch(text)
        }
        self.add_entry(
            RunEntry(
                kind=EntryKind.RESULT,
                text=action.text or ('Done' if is_done else 'Failed'),
                seen=seen,
                picture=picture_name,
            ),
        )

    async def work(self):
        """
        Work on the task until it is done or cannot be done.
        """
        self.run.status = RunStatus.RUNNING
        self.on_change()
        while True:
            await self._check_limits()
            view, picture = await self.reader.read()
            if not self.actions.is_open_address(view.url):
                raise ActionError(f'{view.url} is not open to tasks')

            self.last_view = view
            self.last_picture = picture
            host: str = SiteBook.determine_host(view.url)
            if host and host not in self.run.hosts:
                self.run.hosts.append(host)
            picture_name: str | None = self._save_picture(picture)
            recalled: AgentTurn | None = self.path.recall(view)
            turn: AgentTurn = recalled or await self._ask_model(view=view, picture=picture)
            first: AgentAction = turn.actions[0]
            if first.do in FINAL_ACTIONS:
                self._finish(action=first, seen=turn.seen, picture_name=picture_name)
                return

            same_count: int = self._count_same(turn=turn, view=view)
            if same_count >= self.max_same_turns:
                raise ActionError('the model does the same again and again')

            good_actions: list[AgentAction] = await self._run_actions(
                turn=turn,
                view=view,
                picture_name=picture_name,
                is_recalled=bool(recalled),
            )
            self.path.remember(view=view, actions=good_actions)
            if recalled:
                self.run.recalled_count += 1
                if len(good_actions) < len(recalled.actions):
                    self.path.forget()
            if same_count >= 3:
                text: str = f'You did the same {same_count} times and nothing changed: do otherwise'
                self.add_entry(RunEntry(kind=EntryKind.NOTE, text=text))

    async def judge(self):
        """
        Let the model check from the last page whether the task is really done.
        """
        page_text: str = self.last_view.text if self.last_view else 'none'
        answer: str = await self._ask(
            kind=TalkKind.VERDICT,
            prompt=VERDICT_PROMPT,
            question=(
                f'TASK:\n{self._list_orders()}\n\nVALUES:\n{self._generate_values()}\n\n'
                f'WHAT WAS DONE:\n{self.generate_log()}\n\n'
                f'FOUND:\n{json.dumps(self.run.result_by_name, ensure_ascii=False)}\n\n'
                f'THE LAST PAGE:\n{page_text}\n\n{VERDICT_LANGUAGE}'
            ),
            picture=self.last_picture,
        )
        try:
            verdict: VerdictAnswer = VerdictAnswer.model_validate(self.parse_json(answer))

        except (ValidationError, ValueError):
            verdict = VerdictAnswer(verdict=Verdict.UNCLEAR, reason='The check gave no answer')

        self.run.verdict = verdict.verdict
        self.run.verdict_reason = self.book.hide(verdict.reason)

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
