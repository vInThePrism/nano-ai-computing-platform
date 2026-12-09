"""Inside one node: *which* GPUs a task gets, not just how many.

`nvidia.com/gpu: 4` is a count. The physical box is not uniform:

    nvidia-smi topo -m (HGX H800)          PCIe box with NVLink bridges
    GPU0-7  all NV8 via NVSwitch            GPU0-GPU1 NV2 bridge, GPU1-GPU2 PIX
    GPU0-3 on NUMA 0, GPU4-7 on NUMA 1      GPU3-GPU4 SYS (other CPU socket)
    one PCIe switch per 2 GPUs (+ NIC)

For a 2-GPU tensor-parallel job, GPUs 0+1 on a bridged pair talk over NVLink;
GPUs 1+2 go through the PCIe switch; GPUs 3+4 cross the CPU socket interconnect.
Same count, an order of magnitude apart in bandwidth. The pick also matters for
the *next* job: taking one GPU out of every pair leaves no good pair behind.

Upstream this decision lives in two places, both mirrored here:
* NVIDIA k8s-device-plugin `GetPreferredAllocation` (go-gpuallocator): scores
  candidate sets by pairwise link type, the same table as below.
* DRA (resource.k8s.io): the scheduler itself chooses devices by attributes
  (pcieRoot, NUMA, NVLink domain) - see deploy/cluster/lab/dra.yaml.

This module is pure and exhaustive (C(8, k) <= 70 candidate sets per node).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from itertools import combinations
from typing import Protocol


class Link(IntEnum):
    """Connection between two GPUs, as in `nvidia-smi topo -m`. Higher is better."""

    SYS = 1
    """Crosses the CPU socket interconnect (UPI / QPI)."""
    NODE = 2
    """Same NUMA node, different PCIe host bridges."""
    PHB = 3
    """Same PCIe host bridge (CPU root complex)."""
    PIX = 4
    """Same PCIe switch: GPUDirect P2P without touching the CPU."""
    NV = 5
    """NVLink (bridge or NVSwitch)."""


# Relative usefulness for collective communication (roughly bandwidth-shaped).
LINK_SCORE: dict[Link, int] = {Link.NV: 100, Link.PIX: 30, Link.PHB: 12, Link.NODE: 6, Link.SYS: 1}


@dataclass(frozen=True, slots=True)
class GpuTopology:
    name: str
    numa: tuple[int, ...]
    pcie_switch: tuple[int, ...]
    nvlink: tuple[int | None, ...]
    """NVLink island per GPU; GPUs in the same island are NVLink-connected."""
    host_bridge: tuple[int, ...] | None = None

    @property
    def gpus(self) -> int:
        return len(self.numa)

    def link(self, a: int, b: int) -> Link:
        if self.nvlink[a] is not None and self.nvlink[a] == self.nvlink[b]:
            return Link.NV
        if self.pcie_switch[a] == self.pcie_switch[b]:
            return Link.PIX
        if self.host_bridge and self.host_bridge[a] == self.host_bridge[b]:
            return Link.PHB
        if self.numa[a] == self.numa[b]:
            return Link.NODE
        return Link.SYS

    def pair_score(self, a: int, b: int) -> int:
        """Link bandwidth class, plus a small locality bonus that still matters on
        an all-NVLink board: same CPU socket (host memory, dataloader threads) and
        same PCIe switch (the RDMA NIC that GPUDirect will use)."""
        bonus = (4 if self.numa[a] == self.numa[b] else 0) + (
            2 if self.pcie_switch[a] == self.pcie_switch[b] else 0
        )
        return LINK_SCORE[self.link(a, b)] + bonus

    def set_score(self, ids: Sequence[int]) -> int:
        return sum(self.pair_score(a, b) for a, b in combinations(ids, 2))


TOPOLOGIES: dict[str, GpuTopology] = {
    # 8 x SXM on an NVSwitch baseboard: every pair is NVLink; what still differs is
    # NUMA and which PCIe switch (and therefore which RDMA NIC) a GPU sits behind.
    "hgx-8": GpuTopology(
        "hgx-8",
        numa=(0, 0, 0, 0, 1, 1, 1, 1),
        pcie_switch=(0, 0, 1, 1, 2, 2, 3, 3),
        nvlink=(0,) * 8,
    ),
    # 8 x PCIe cards with 2-way NVLink bridges, two bridged pairs per PCIe switch:
    # a typical inference / fine-tuning box.
    "pcie-bridged-8": GpuTopology(
        "pcie-bridged-8",
        numa=(0, 0, 0, 0, 1, 1, 1, 1),
        pcie_switch=(0, 0, 0, 0, 1, 1, 1, 1),
        nvlink=(0, 0, 1, 1, 2, 2, 3, 3),
        host_bridge=(0, 0, 0, 0, 1, 1, 1, 1),
    ),
    # 8 x PCIe cards, no NVLink: everything rides PCIe switches and sockets.
    "pcie-8": GpuTopology(
        "pcie-8",
        numa=(0, 0, 0, 0, 1, 1, 1, 1),
        pcie_switch=(0, 0, 1, 1, 2, 2, 3, 3),
        nvlink=(None,) * 8,
        host_bridge=(0, 0, 0, 0, 1, 1, 1, 1),
    ),
}


class GpuPicker(Protocol):
    name: str

    def pick(self, topology: GpuTopology | None, free: Sequence[int], k: int) -> list[int]: ...


class LowestIndex:
    """What a count-only allocator does: the first k free GPUs."""

    name = "lowest-index"

    def pick(self, topology: GpuTopology | None, free: Sequence[int], k: int) -> list[int]:
        return sorted(free)[:k]


class TopologyAware:
    """Best-connected set first; among equals, keep the leftovers well connected.

    1. maximise the pairwise link score of the chosen set (bandwidth for this job);
    2. tie-break: maximise how well the remaining free GPUs can still pair up
       (fragmentation for the next job) - e.g. a 1-GPU task takes a GPU whose
       NVLink partner is already busy instead of breaking an intact pair;
    3. tie-break: lowest indices (deterministic).
    """

    name = "topology-aware"

    def pick(self, topology: GpuTopology | None, free: Sequence[int], k: int) -> list[int]:
        free = sorted(free)
        if topology is None or k >= len(free):
            return free[:k]

        def leftover(ids: tuple[int, ...]) -> int:
            rest = [g for g in free if g not in ids]
            return sum(
                max((topology.pair_score(g, h) for h in rest if h != g), default=0) for g in rest
            )

        best = max(
            combinations(free, k),
            key=lambda ids: (topology.set_score(ids), leftover(ids), [-i for i in ids]),
        )
        return list(best)


PICKERS: dict[str, type[LowestIndex] | type[TopologyAware]] = {
    "lowest-index": LowestIndex,
    "topology-aware": TopologyAware,
}
