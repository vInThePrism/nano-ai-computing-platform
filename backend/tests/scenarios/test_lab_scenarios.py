"""Every lab scenario, run against a real API server + Kueue.

The scenarios live in miniai.lab.scenarios so the interview demo
(`python -m miniai.lab run NAME`) executes exactly what is asserted here.
Needs the lab pool (`deploy/cluster/lab/up.sh`). Skipped unless MINIAI_E2E=1.
"""

from __future__ import annotations

import os

import pytest

from miniai.lab import REGISTRY

pytestmark = pytest.mark.skipif(os.environ.get("MINIAI_E2E") != "1", reason="set MINIAI_E2E=1")


@pytest.fixture(scope="module")
def lab() -> object:
    from miniai.lab import Lab

    lab = Lab()
    if not lab.installed():
        pytest.skip("lab pool not installed (deploy/cluster/lab/up.sh)")
    return lab


@pytest.mark.parametrize("name", list(REGISTRY))
def test_scenario(lab: object, name: str) -> None:
    from miniai.lab import Lab, run

    assert isinstance(lab, Lab)
    run(name, lab)
