from typing import Protocol

from app.domain.playbook import Playbook


class PlaybookProvider(Protocol):
    def get(self) -> Playbook: ...
