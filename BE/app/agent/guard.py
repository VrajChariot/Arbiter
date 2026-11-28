import re

from app.domain.emergency import normalise
from app.domain.playbook import Playbook

# What a guest must never read, whatever the model wrote. The prompt asks the model not to say
# these things; this is the check that does not depend on the model complying.
_ALWAYS = (
    r"\barb-\d+",  # internal case numbers
    r"[€$£]",
    r"\b\d+(?:[.,]\d+)?\s?(?:eur|euro|euros|usd|dollars?)\b",
    r"\b(?:eur|euro|euros|usd)\s?\d",
    r"\b(?:in_progress|close_proposed|resolved_by_agent|guest_contact|needs_human)\b",
)
# Promised times the playbook does not give. Plain "shortly" or "soon" is allowed.
_TIME_PROMISES = (
    r"\b(?:within|in) (?:the )?(?:next )?(?:an? |one |\d+ )?(?:hour|hours|days?)\b",
    r"\binnerhalb (?:der|einer|von|\d+)[^.!?]{0,20}(?:stunde|stunden|tag|tage|tagen)\b",
    r"\bspatestens\b",
    r"\bentro (?:un'ora|\d+ ore)\b",
    r"\bdans l'heure\b|\bdans les \d+ heures\b",
    r"\bdentro de (?:una hora|\d+ horas)\b",
)


def reply_problem(reply: str, playbook: Playbook) -> str | None:
    """Returns why a model reply must not be shown to the guest, or None when it is fine."""
    text = normalise(reply)
    for pattern in (*_ALWAYS, *_TIME_PROMISES):
        if re.search(pattern, text):
            return f"pattern {pattern}"
    internal = {c.id for c in playbook.case_types} | {t.id for t in playbook.teams}
    for word in internal:
        if "_" in word and re.search(rf"\b{re.escape(word)}\b", text):
            return f"internal id {word}"
    return None
