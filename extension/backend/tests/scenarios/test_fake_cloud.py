"""How many nodes an atomic ProvisioningRequest asks for (no cluster needed)."""

from __future__ import annotations

import pytest

from miniai_ext.lab.autoscaler import nodes_needed


@pytest.mark.parametrize(
    ("pod_sets", "nodes"),
    [
        ([(4, 8)], 4),  # 4 ranks x 8 GPUs: one node each
        ([(3, 4)], 2),  # two 4-GPU ranks share a node
        ([(1, 1)], 1),
        ([(9, 1)], 2),
        ([(2, 8), (1, 2)], 3),  # pod sets are packed separately
        ([(2, 0)], 1),  # CPU-only pods still need a node
    ],
)
def test_nodes_needed(pod_sets: list[tuple[int, int]], nodes: int) -> None:
    assert nodes_needed(pod_sets) == nodes
