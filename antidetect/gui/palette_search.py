import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from antidetect.gui.constants import (
    ACCENTS_PATTERN,
    PLAIN_LETTERS,
    RECENT_COMMANDS_FILE,
)
from antidetect.gui.structures import Command
from antidetect.gui.table_page import TablePage
from antidetect.store import Store


class RecentCommands:
    """
    Commands that a person has run last, the newest first.
    """

    def __init__(self, data_path: Path):
        self.path: Path = data_path / RECENT_COMMANDS_FILE
        self.limit: int = 20
        self.keys: list[str] = []
        self._read()

    def _read(self):
        """
        Read the keys, a broken file has none.
        """
        try:
            self.keys = json.loads(self.path.read_text(encoding='utf-8'))

        except (OSError, ValueError):
            self.keys = []

    def add(self, key: str):
        """
        Put a command in the first place.
        """
        others: list[str] = [other for other in self.keys if other != key]
        self.keys = [key, *others][:self.limit]
        Store.write_atomic(path=self.path, text=json.dumps(self.keys))


class CommandSearch:
    """
    Search among the commands that forgives missing letters: 'strt shp' -> 'Start Shop DE'.
    """

    def __init__(self, commands: list[Command], recent_keys: list[str]):
        self.commands: list[Command] = [
            command
            for command in commands
            if not command.is_note
        ]
        self.notes: list[Command] = [
            command
            for command in commands
            if command.is_note
        ]
        self.recent_keys: list[str] = recent_keys
        self.fuzzy_lengths: range = range(3, 13)

    @staticmethod
    @lru_cache(maxsize=32768)
    def _simplify(text: str) -> str:
        """
        Return a text without case and accents: 'İçe aktar' -> 'ice aktar'.
        """
        folded: str = text.casefold()
        if folded.isascii():
            return folded

        # Trap: NFKD also takes Korean syllables apart, '설정' has six signs until NFC joins them.
        parts: str = unicodedata.normalize('NFKD', folded)
        plain: str = re.sub(ACCENTS_PATTERN, '', parts).translate(PLAIN_LETTERS)

        return unicodedata.normalize('NFC', plain)

    @staticmethod
    def _generate_fuzzy_pattern(word: str) -> re.Pattern[str]:
        """
        Generate the pattern of a word with missing letters: 'shp' fits 'shop' and not 's 4 h p'.
        """
        # Trap: 17 letters 'a' and a 'b' take 8 seconds on a name of 40 letters 'a'.
        return re.compile(r'\w{0,2}?'.join(map(re.escape, word)))

    def _rank_word(self, word: str, title: str, words: str) -> float:
        """
        Return how well a word fits a command, 0 when it does not.
        """
        # '2' is a word of 'Codes: Shop DE 2' and only a part of '2FA codes: Shop DE 1'.
        if word.isdigit() and word in title.split():
            return 4.0

        if word in title:
            return 3.0 if TablePage.find_word(word, title) else 1.5

        if word in words.split():
            return 2.0

        if word in words:
            return 1.5 if TablePage.find_word(word, words) else 1.0

        if len(word) not in self.fuzzy_lengths:
            return 0.0

        return 0.5 if self._generate_fuzzy_pattern(word).search(title) else 0.0

    def _rank(self, command: Command, query_words: list[str]) -> float:
        """
        Return how well a command fits all words of the query, 0 when one of them does not.
        """
        title: str = self._simplify(command.title)
        words: str = self._simplify(command.words)
        total: float = command.bonus
        if title.split() == query_words:
            total += 1.0
        for word in query_words:
            rank: float = self._rank_word(word=word, title=title, words=words)
            if not rank:
                return 0.0

            total += rank
        if command.key in self.recent_keys:
            total += 0.6

        return total

    def list_recent(self) -> list[Command]:
        """
        Return the commands that a person has run last and still can run.
        """
        command_by_key: dict[str, Command] = {
            command.key: command
            for command in self.commands
        }

        return [
            command_by_key[key]
            for key in self.recent_keys
            if key in command_by_key
        ]

    def find_note(self, query: str) -> str:
        """
        Return why a query finds nothing, '' when no note has one of its words.
        """
        query_words: set[str] = set(self._simplify(query).split())
        for note in self.notes:
            if query_words.intersection(self._simplify(note.words).split()):
                return note.title

        return ''

    def find(self, query: str) -> list[Command]:
        """
        Return the commands that fit a query, the best first.
        """
        query_words: list[str] = self._simplify(query).split()
        ranked: list[tuple[float, Command]] = [
            (rank, command)
            for command in self.commands
            if (rank := self._rank(command=command, query_words=query_words))
        ]
        ranked.sort(key=lambda pair: -pair[0])

        return [command for _, command in ranked]
