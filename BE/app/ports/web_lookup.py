from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class WebResult:
    title: str
    url: str
    snippet: str


class WebLookup(Protocol):
    async def search(self, query: str, *, max_results: int = 5) -> list[WebResult]: ...
