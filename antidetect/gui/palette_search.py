import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from antidetect.gui.constants import (
    ACCENTS_PATTERN,
    JOINED_PARTICLES,
    JOINED_PARTS_PATTERN,
    JOINED_SIGN_PATTERN,
    PLAIN_LETTERS,
    RECENT_COMMANDS_FILE,
)
from antidetect.gui.structures import Command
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
        self.joined_lengths: range = range(2, 25)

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
    @lru_cache(maxsize=256)
    def _generate_fuzzy_pattern(word: str) -> re.Pattern[str]:
        """
        Generate the pattern of a word with missing letters: 'shp' fits 'shop' and not 's 4 h p'.
        """
        # Trap: 17 letters 'a' and a 'b' take 8 seconds on a name of 40 letters 'a'.
        return re.compile(r'\w{0,2}?'.join(map(re.escape, word)))

    @staticmethod
    def _is_word_start(word: str, text: str) -> bool:
        """
        Check that a word of a text starts so: 'sh' of 'open shop', not 'op' of 'shop'.
        """
        # A regular expression is seven times slower, 500 profiles have 7000 commands.
        place: int = text.find(word)
        while place > 0 and word[0].isalnum() and text[place - 1].isalnum():
            place = text.find(word, place + 1)

        return place >= 0

    @staticmethod
    @lru_cache(maxsize=256)
    def _split_joined(word: str) -> tuple[str, ...]:
        """
        Return the signs of a Chinese or Japanese word: '导入cookie' -> ('导', '入', 'cookie').
        """
        if not re.search(JOINED_SIGN_PATTERN, word):
            return ()

        return tuple(re.findall(JOINED_PARTS_PATTERN, word))

    def _is_made_of_pieces(self, parts: tuple[str, ...], text: str) -> bool:
        """
        Check that a word without spaces is made of pieces of a text: '导入cookie', '导入 Cookies'.
        """
        if len(parts) not in self.joined_lengths:
            return False

        ends: set[int] = {0}
        for start in range(len(parts)):
            if start not in ends:
                continue

            for end in range(start + 1, len(parts) + 1):
                piece: str = ''.join(parts[start:end])
                if len(piece) == 1:
                    if piece in JOINED_PARTICLES or f' {piece} ' in f' {text} ':
                        ends.add(end)
                    continue

                if piece not in text:
                    break

                ends.add(end)

        return len(parts) in ends

    def _rank_word(self, word: str, title: str, words: str) -> float:
        """
        Return how well a word fits a command, 0 when it does not.
        """
        # '2' is a word of 'Codes: Shop DE 2' and only a part of '2FA codes: Shop DE 1'.
        if word.isdigit() and word in title.split():
            return 4.0

        is_in_title: bool = word in title
        if is_in_title and self._is_word_start(word=word, text=title):
            return 3.0

        is_in_words: bool = word in words
        if is_in_words and word in words.split():
            return 2.0

        if is_in_words and self._is_word_start(word=word, text=words):
            return 1.5

        # The middle of a word is a weak sign: 'порт' is a word of the API and a part of 'Импорт'.
        parts: tuple[str, ...] = self._split_joined(word)
        if is_in_title:
            return 1.5 if parts else 0.6

        if is_in_words:
            return 1.0 if parts else 0.55

        if parts and self._is_made_of_pieces(parts=parts, text=f'{title} {words}'):
            return 0.8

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
        simple_query: str = self._simplify(query)
        query_words: list[str] = simple_query.split()
        for note in self.notes:
            for word in self._simplify(note.words).split():
                is_piece: bool = len(self._split_joined(word)) > 1 and word in simple_query
                if is_piece or word in query_words:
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
