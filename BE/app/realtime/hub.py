import asyncio
from typing import Any

QUEUE_SIZE = 100


class Subscription:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.topics: set[str] = set()
        self.dropped = False


class Hub:
    """In-process pub/sub. One uvicorn worker only. A full queue drops that subscriber."""

    def __init__(self) -> None:
        self._topics: dict[str, set[Subscription]] = {}

    def subscribe(self, topics: list[str] | set[str]) -> Subscription:
        sub = Subscription()
        for topic in topics:
            self.add_topic(sub, topic)
        return sub

    def add_topic(self, sub: Subscription, topic: str) -> None:
        sub.topics.add(topic)
        self._topics.setdefault(topic, set()).add(sub)

    def remove_topic(self, sub: Subscription, topic: str) -> None:
        sub.topics.discard(topic)
        subs = self._topics.get(topic)
        if subs is not None:
            subs.discard(sub)
            if not subs:
                del self._topics[topic]

    def unsubscribe(self, sub: Subscription) -> None:
        for topic in list(sub.topics):
            self.remove_topic(sub, topic)

    def publish(self, topic: str, event: dict[str, Any]) -> None:
        """`event` is sent as-is; it must carry its `type` at the top level."""
        for sub in list(self._topics.get(topic, ())):
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                sub.dropped = True
                self.unsubscribe(sub)
