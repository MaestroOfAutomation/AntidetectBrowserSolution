import json
from collections.abc import Iterable
from urllib.parse import quote, quote_plus


def list_coded_forms(secret: str) -> set[str]:
    """
    Return how an error or an address writes a secret text: 'K7"&' -> 'K7\\"&', 'K7%22%26'.
    """
    return {
        secret,
        # Playwright writes a typed text as a string of JavaScript.
        json.dumps(secret, ensure_ascii=False)[1:-1],
        json.dumps(secret)[1:-1],
        repr(secret)[1:-1],
        # A form with method="get" puts 'K7&q!' into the address as 'K7%26q%21', the
        # encodeURIComponent() of a script as 'K7%26q!'.
        quote(secret, safe=''),
        quote_plus(secret),
        quote(secret, safe="!'()*"),
    }


def hide_secrets(text: str, secrets: Iterable[str]) -> str:
    """
    Return an error without secret texts: 'fill("Kq7-violet")' -> 'fill("***")'.
    """
    forms: set[str] = set()
    for secret in filter(None, secrets):
        forms |= list_coded_forms(secret)
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, '***')

    return text
