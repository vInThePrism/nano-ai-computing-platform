"""The story (docs/story.md, `make story`) only names scenarios that exist,
and its offline parts run without a cluster."""

from __future__ import annotations

from miniai_ext.lab.__main__ import main
from miniai_ext.lab.story import ACTS, check_registry


def test_story_names_known_scenarios() -> None:
    check_registry()
    assert [a.clock for a in ACTS] == ["09:00", "12:00", "23:00", "02:00", "04:00"]


def test_story_offline_runs() -> None:
    assert main(["story", "--offline"]) == 0
