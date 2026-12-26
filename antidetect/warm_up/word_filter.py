import json
import re

from antidetect.warm_up.constants import UNWANTED_WORDS_PATH


class WordFilter:
    """
    Words that nobody wants to find in the history of a profile: 'how to hide a pregnancy'.
    """

    def __init__(self, language: str):
        words_by_language: dict[str, list[str]] = json.loads(
            UNWANTED_WORDS_PATH.read_text(encoding='utf-8'),
        )
        words: list[str] = [
            *words_by_language['common'],
            *words_by_language.get(language.partition('-')[0], []),
        ]
        self.pattern: re.Pattern[str] = re.compile(
            '|'.join(words),
            re.IGNORECASE,
        )

    def is_wanted(self, text: str) -> bool:
        """
        Check if a search that a site offers is an ordinary one.
        """
        return not self.pattern.search(text)
