SUPPORTED_LANGUAGES = ("en", "de", "it", "fr", "es")

# Shown when the model is unavailable or its answer cannot be used. Plain and honest;
# a person follows up.
FALLBACK_REPLY: dict[str, str] = {
    "en": (
        "Thanks for your message. I couldn't process it automatically just now, "
        "so I've passed it to a colleague who will reply here shortly."
    ),
    "de": (
        "Danke für deine Nachricht. Ich konnte sie gerade nicht automatisch bearbeiten. "
        "Ich habe sie an einen Kollegen weitergegeben, der sich hier bald bei dir meldet."
    ),
    "it": (
        "Grazie per il tuo messaggio. In questo momento non riesco a gestirlo in automatico, "
        "quindi l'ho passato a un collega che ti risponderà qui a breve."
    ),
    "fr": (
        "Merci pour votre message. Je n'ai pas pu le traiter automatiquement pour le moment, "
        "je l'ai donc transmis à un collègue qui vous répondra ici très bientôt."
    ),
    "es": (
        "Gracias por tu mensaje. No he podido procesarlo automáticamente en este momento, "
        "así que se lo he pasado a un compañero que te responderá aquí enseguida."
    ),
}

# Used when a playbook rule requires a colleague instead of an automatic resolution (plan 4.3).
HANDOFF_REPLY: dict[str, str] = {
    "en": "I've passed this to a colleague who will reply here shortly.",
    "de": "Ich habe das an einen Kollegen weitergegeben, der sich hier gleich bei dir meldet.",
    "it": "Ho passato la richiesta a un collega che ti risponderà qui a breve.",
    "fr": "J'ai transmis votre message à un collègue qui vous répondra ici très bientôt.",
    "es": "He pasado tu mensaje a un compañero que te responderá aquí enseguida.",
}


def language_or_default(language: str | None) -> str:
    code = (language or "").strip().lower()[:2]
    return code if code in SUPPORTED_LANGUAGES else "en"
