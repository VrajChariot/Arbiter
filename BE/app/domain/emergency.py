import re
import unicodedata


def normalise(text: str) -> str:
    """Casefolds, unifies apostrophes and drops accents, so 'Notfall' and 'Gasgerüch' match."""
    text = text.casefold().replace("\u2019", "'")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


STEM = "*"


def _pattern(word: str) -> str:
    """A keyword matches a whole word or phrase; a trailing '*' makes it a stem."""
    norm = normalise(word)
    if norm.endswith(STEM):
        return rf"(?<!\w){re.escape(norm[: -len(STEM)])}"
    return rf"(?<!\w){re.escape(norm)}(?!\w)"


def is_emergency(text: str, keywords: dict[str, list[str]]) -> bool:
    haystack = normalise(text)
    for words in keywords.values():
        for word in words:
            if re.search(_pattern(word), haystack):
                return True
    return False
