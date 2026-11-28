import logging
import os
import shutil
from pathlib import Path

import pytest

from app.adapters.playbook.yaml_provider import PlaybookError, YamlPlaybookProvider

SRC = Path(__file__).resolve().parents[2] / "playbook" / "playbook.yaml"


@pytest.fixture
def path(tmp_path) -> Path:
    p = tmp_path / "playbook.yaml"
    shutil.copy(SRC, p)
    return p


def _touch_later(p: Path) -> None:
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


def test_invalid_at_startup_raises_with_the_path(path):
    path.write_text(path.read_text().replace("team: property_management", "team: plumbing", 1))
    with pytest.raises(PlaybookError, match=r"(?s)playbook\.yaml.*plumbing"):
        YamlPlaybookProvider(path)


def test_hot_reload_changes_behaviour_without_restart(
    path,
):
    provider = YamlPlaybookProvider(path)
    case = provider.get().case("house_info")
    assert case is not None and case.agent_may_resolve is True
    text = path.read_text()
    head, tail = text.split("  - id: house_info", 1)
    tail = tail.replace("agent_may_resolve: true", "agent_may_resolve: false", 1)
    path.write_text(head + "  - id: house_info" + tail)
    _touch_later(path)
    case = provider.get().case("house_info")
    assert case is not None and case.agent_may_resolve is False


def test_broken_reload_keeps_last_good_and_logs(path, caplog):
    provider = YamlPlaybookProvider(path)
    good = provider.get()
    path.write_text(path.read_text().replace("team: property_management", "team: plumbing", 1))
    _touch_later(path)
    with caplog.at_level(logging.ERROR):
        assert provider.get() == good
    assert "playbook reload failed" in caplog.text and "plumbing" in caplog.text
