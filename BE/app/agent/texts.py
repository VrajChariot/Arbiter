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

# Voice call ringing lines (plan 7.2 B3): stage 0 bridge, 1 still connecting, 2 nobody free.
CALL_BRIDGE_REPLY: dict[str, str] = {
    "en": "I'm bringing in a colleague now. You won't need to repeat anything.",
    "de": "Ich hole jetzt eine Kollegin oder einen Kollegen dazu. Du musst nichts wiederholen.",
    "it": "Sto coinvolgendo un collega. Non dovrai ripetere nulla.",
    "fr": "Je fais venir un collègue. Vous n'aurez rien à répéter.",
    "es": "Estoy llamando a un compañero. No tendrás que repetir nada.",
}

CALL_STILL_CONNECTING_REPLY: dict[str, str] = {
    "en": "Still connecting you, thank you for waiting.",
    "de": "Ich verbinde dich noch, danke fürs Warten.",
    "it": "Ti sto ancora collegando, grazie per l'attesa.",
    "fr": "Je vous mets toujours en relation, merci de patienter.",
    "es": "Sigo conectándote, gracias por esperar.",
}

CALL_NOBODY_FREE_REPLY: dict[str, str] = {
    "en": (
        "Nobody is free right now. A colleague will message you here as soon as possible. "
        "You can also stay on the line."
    ),
    "de": (
        "Gerade ist niemand frei. Eine Kollegin oder ein Kollege schreibt dir hier so bald wie "
        "möglich. Du kannst auch in der Leitung bleiben."
    ),
    "it": (
        "Al momento nessuno è libero. Un collega ti scriverà qui il prima possibile. "
        "Puoi anche restare in linea."
    ),
    "fr": (
        "Personne n'est disponible pour le moment. Un collègue vous écrira ici dès que possible. "
        "Vous pouvez aussi rester en ligne."
    ),
    "es": (
        "Ahora mismo no hay nadie libre. Un compañero te escribirá aquí lo antes posible. "
        "También puedes seguir en la línea."
    ),
}


def language_or_default(language: str | None) -> str:
    code = (language or "").strip().lower()[:2]
    return code if code in SUPPORTED_LANGUAGES else "en"
