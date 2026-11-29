import uuid


def conversation_topic(conversation_id: uuid.UUID | str) -> str:
    """Guest-visible topic: the guest's own socket and staff watchers both receive it."""
    return f"conversation:{conversation_id}"


def staff_conversation_topic(conversation_id: uuid.UUID | str) -> str:
    """Staff-only topic: copilot whispers, drafts and call summaries. Guests never join it."""
    return f"staff:conversation:{conversation_id}"
