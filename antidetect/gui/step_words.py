import re

from antidetect.gui.constants import STEP_TITLE_BY_START
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say


class StepWords:
    """
    Steps of an AI in the words of a person: 'click button "Buy"' -> 'Clicked “Buy”'.
    """

    @staticmethod
    def _shorten(part: str) -> str:
        """
        Shorten a name of a page: 'https://shop.example/cart' -> 'shop.example/cart'.
        """
        return Formatter.cut(text=re.sub(r'^https?://', '', part), limit=80)

    @classmethod
    def describe(cls, text: str) -> str:
        """
        Describe a step, one without words of its own stays as the AI has done it.
        """
        for pattern, words in STEP_TITLE_BY_START.items():
            found: re.Match[str] | None = re.search(
                pattern,
                text,
                flags=re.DOTALL,
            )
            if found:
                parts: dict[str, str] = {
                    name: cls._shorten(part)
                    for name, part in found.groupdict().items()
                }
                return say(words, **parts)

        return text
