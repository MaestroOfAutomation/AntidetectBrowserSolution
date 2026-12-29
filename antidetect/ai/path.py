import hashlib
from time import monotonic
from urllib.parse import urlsplit

from antidetect.ai.structures import (
    ActionKind,
    AgentAction,
    AgentTurn,
    PageElement,
    PageView,
    PathAction,
    PathTurn,
    TaskPath,
)
from antidetect.ai.value_book import PLACEHOLDER_PATTERN, ValueBook

# Every other action needs the judgement of the model: a choice, a place on the screenshot.
KNOWN_ACTIONS: frozenset[ActionKind] = frozenset({
    ActionKind.OPEN,
    ActionKind.CLICK,
    ActionKind.TYPE,
    ActionKind.PRESS,
    ActionKind.SCROLL,
    ActionKind.WAIT,
})
CHOICE_ROLES: frozenset[str] = frozenset({'menuitemradio', 'option', 'radio'})


class PathBook:
    """
    Way of the last good run: a page that looks the same gets the same actions without the model.
    """

    def __init__(
        self,
        path: TaskPath,
        prompt: str,
        rules: str,
        book: ValueBook,
    ):
        self.book: ValueBook = book
        self.prompt: str = prompt
        self.rules_hash: str = self._generate_hash(rules) if rules else ''
        self.hash_by_name: dict[str, str] = {
            name: '' if name in book.vault_names else self._generate_hash(text)
            for name, text in book.text_by_name.items()
        }
        self.has_new_values: bool = path.hash_by_name != self.hash_by_name
        self.known_turns: list[PathTurn] = self._list_known_turns(path)
        self.next_index: int = 0
        self.has_failed: bool = False
        self.turns: list[PathTurn] = []
        self.started_at: float = monotonic()

    @staticmethod
    def _generate_hash(text: str) -> str:
        """
        Return the SHA-256 of a text.
        """
        return hashlib.sha256(text.encode()).hexdigest()

    def _is_usable(self, path: TaskPath) -> bool:
        """
        Check if a path fits the task: a new value is one that the last run has typed as it is.
        """
        if path.prompt != self.prompt or path.rules_hash != self.rules_hash:
            return False

        if path.hash_by_name.keys() != self.hash_by_name.keys():
            return False

        typed_names: set[str] = {
            name
            for turn in path.turns
            for action in turn.actions
            for name in PLACEHOLDER_PATTERN.findall(action.text)
        }

        # {delivery} = express is never typed, it decides which button to click.
        return all(
            text_hash == path.hash_by_name[name] or name in typed_names
            for name, text_hash in self.hash_by_name.items()
        )

    def _list_known_turns(self, path: TaskPath) -> list[PathTurn]:
        """
        Return the turns of a path that fits the task, up to its first question to the person.
        """
        if not self._is_usable(path):
            return []

        known_turns: list[PathTurn] = []
        for turn in path.turns:
            # 'Place order' came after 'Yes' of the person, the model has to ask for it again.
            if any(action.do is ActionKind.ASK for action in turn.actions):
                break

            known_turns.append(turn)

        return known_turns

    def _generate_key(self, view: PageView) -> str:
        """
        Generate the hash of a page with the names of the values in place of their texts.
        """
        address = urlsplit(view.url)
        lines: list[str] = [f'{address.netloc}{address.path}']
        for element in view.elements:
            lines.append(
                '|'.join((
                    element.role,
                    element.name,
                    element.value,
                    ','.join(element.marks),
                    ','.join(element.options),
                )),
            )

        return self._generate_hash(self.book.generalize('\n'.join(lines)))

    def _is_known_action(self, action: PathAction) -> bool:
        """
        Check if an action is right for other values too.
        """
        if action.do not in KNOWN_ACTIONS:
            return False

        if action.do is ActionKind.TYPE:
            # 'Ann' of the value 'Ann Lee' would be wrong for 'Bob Stone'.
            return not PLACEHOLDER_PATTERN.sub('', action.text).strip()

        if action.do is ActionKind.CLICK:
            # 'Ms' was right for 'Ann Lee', the model chooses again for 'Bob Stone'.
            if self.has_new_values and action.role in CHOICE_ROLES:
                return False

            return bool(action.role) and not self.book.shares_word(action.name)

        return True

    def _find_element(self, action: PathAction, view: PageView) -> PageElement | None:
        """
        Return the only element that an action was for.
        """
        matches: list[PageElement] = [
            element
            for element in view.elements
            if element.number is not None
            and element.role == action.role
            and self.book.generalize(element.name) == action.name
            and self.book.generalize(element.nearby) == action.nearby
        ]

        return matches[0] if len(matches) == 1 else None

    def _find_turn(self, view: PageView) -> PathTurn | None:
        """
        Return the next turn of the path that began on this page and step to the one after it.
        """
        key: str = self._generate_key(view)
        for index in range(self.next_index, len(self.known_turns)):
            if self.known_turns[index].page_key == key:
                self.next_index = index + 1
                return self.known_turns[index]

        return None

    def recall(self, view: PageView) -> AgentTurn | None:
        """
        Return the actions of the last run for this page, None when the model has to decide.
        """
        turn: PathTurn | None = self._find_turn(view)
        if not turn or turn.has_found:
            return None

        if not all(self._is_known_action(action) for action in turn.actions):
            return None

        actions: list[AgentAction] = []
        for action in turn.actions:
            number: int | None = None
            if action.role:
                element: PageElement | None = self._find_element(action=action, view=view)
                if not element:
                    return None

                number = element.number
            actions.append(
                AgentAction(
                    do=action.do,
                    on=number,
                    text=action.text,
                ),
            )

        return AgentTurn(actions=actions)

    def forget(self):
        """
        Leave the rest of the run to the model.
        """
        self.known_turns = []

    def remember(
        self,
        view: PageView,
        actions: list[AgentAction],
        has_found: bool,
    ):
        """
        Add the actions that have worked on a page.
        """
        path_actions: list[PathAction] = []
        for action in actions:
            element: PageElement | None = view.element_by_number.get(action.on)
            is_place: bool = action.do is ActionKind.CLICK and element is None
            path_actions.append(
                PathAction(
                    do=action.do,
                    role=element.role if element else '',
                    name=self.book.generalize(element.name) if element else '',
                    nearby=self.book.generalize(element.nearby) if element else '',
                    text=self.book.generalize(action.text),
                ),
            )
            if is_place:
                break

        if path_actions:
            self.turns.append(
                PathTurn(
                    page_key=self._generate_key(view),
                    actions=path_actions,
                    has_found=has_found,
                ),
            )

    def generate_path(self, run_id: str) -> TaskPath:
        """
        Return the way of this run for the next one.
        """
        return TaskPath(
            run_id=run_id,
            prompt=self.prompt,
            rules_hash=self.rules_hash,
            hash_by_name=self.hash_by_name,
            turns=self.turns,
        )

    def break_off(self):
        """
        Stop a repeat whose actions do not work any more.
        """
        self.has_failed = True
        self.forget()
