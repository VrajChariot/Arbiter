import re
import unicodedata


def normalise(text: str) -> str:
    """Casefolds, unifies apostrophes and drops accents, so 'Notfall' and 'Gasgerüch' match."""
    text = text.casefold().replace("\u2019", "'")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def is_emergency(text: str, keywords: dict[str, list[str]]) -> bool:
    haystack = normalise(text)
    for words in keywords.values():
        for word in words:
            pattern = rf"(?<!\w){re.escape(normalise(word))}(?!\w)"
            if re.search(pattern, haystack):
                return True
    return False
