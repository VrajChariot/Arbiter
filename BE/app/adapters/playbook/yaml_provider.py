import logging
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.domain.playbook import Playbook

log = logging.getLogger(__name__)


class PlaybookError(Exception):
    pass


def _load(path: Path) -> Playbook:
    try:
        return Playbook.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as e:
        raise PlaybookError(f"{path}: {e}") from e


class YamlPlaybookProvider:
    """Playbook from a YAML file. Reloads when the file's mtime changes.

    Invalid at startup: raises PlaybookError, so the app does not start.
    Invalid on reload: keeps the last good playbook and logs the error.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._playbook = _load(self._path)
        self._mtime = self._path.stat().st_mtime_ns

    def get(self) -> Playbook:
        try:
            mtime = self._path.stat().st_mtime_ns
        except OSError:
            return self._playbook
        if mtime != self._mtime:
            self._mtime = mtime  # one reload attempt per change, good or bad
            try:
                self._playbook = _load(self._path)
            except PlaybookError as e:
                log.error("playbook reload failed: %s", e)
        return self._playbook
