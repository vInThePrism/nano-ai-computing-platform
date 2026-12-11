"""Every lab scenario, run against a real API server + Kueue.

The scenarios live in miniai_ext.lab.scenarios so the interview demo
(`python -m miniai_ext.lab run NAME`) executes exactly what is asserted here.
Needs the lab pool (`deploy/cluster/lab/up.sh`). Skipped unless MINIAI_E2E=1.
"""

from __future__ import annotations

import os

import pytest

from miniai_ext.lab import REGISTRY

E2E = os.environ.get("MINIAI_E2E") == "1"


@pytest.fixture(scope="module")
def lab() -> object:
    from miniai_ext.lab import Lab

    lab = Lab()
    if not lab.installed():
        pytest.skip("lab pool not installed (deploy/cluster/lab/up.sh)")
    return lab


@pytest.mark.parametrize("name", [n for n, s in REGISTRY.items() if s.cluster])
@pytest.mark.skipif(not E2E, reason="set MINIAI_E2E=1")
def test_cluster_scenario(lab: object, name: str) -> None:
    from miniai_ext.lab import Lab, run

    assert isinstance(lab, Lab)
    if name == "multikueue" and not lab.datacenters():
        pytest.skip("no MultiKueue worker clusters (deploy/cluster/multikueue/up.sh)")
    run(name, lab)


@pytest.mark.parametrize("name", [n for n, s in REGISTRY.items() if not s.cluster])
def test_offline_scenario(name: str) -> None:
    from miniai_ext.lab import run

    run(name, None)
