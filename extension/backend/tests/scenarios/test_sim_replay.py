"""NVLink-aware GPU picking: replay experiment (lab.sim) over the core picker."""

from __future__ import annotations

from miniai.core import LowestIndex, TopologyAware
from miniai_ext.lab.sim import simulate


def test_replay_experiment_shows_the_gain() -> None:
    naive = simulate(LowestIndex())
    smart = simulate(TopologyAware())
    assert naive.multi_gpu_jobs == smart.multi_gpu_jobs > 100
    assert smart.nvlink_ok > naive.nvlink_ok + 0.2
    assert smart.cross_numa < naive.cross_numa / 2
