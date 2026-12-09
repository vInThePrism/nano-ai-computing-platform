"""Topology-aware GPU picking inside a node (core.gputopo)."""

from __future__ import annotations

from itertools import combinations

import hypothesis.strategies as st
from hypothesis import given

from miniai.core import TOPOLOGIES, Link, LowestIndex, Node, Scheduler, TopologyAware
from miniai.lab.sim import simulate

BRIDGED = TOPOLOGIES["pcie-bridged-8"]
HGX = TOPOLOGIES["hgx-8"]
topo_names = st.sampled_from(sorted(TOPOLOGIES))


def test_link_table_matches_nvidia_smi_semantics() -> None:
    assert BRIDGED.link(0, 1) is Link.NV  # bridged pair
    assert BRIDGED.link(1, 2) is Link.PIX  # same PCIe switch, no bridge
    assert BRIDGED.link(3, 4) is Link.SYS  # other socket
    assert HGX.link(0, 7) is Link.NV  # NVSwitch: everything is NVLink


def test_two_gpus_take_a_bridged_pair_not_the_first_two_free() -> None:
    free = [1, 2, 3, 4, 5, 6, 7]  # GPU 0 busy
    assert LowestIndex().pick(BRIDGED, free, 2) == [1, 2]  # PCIe hop
    assert BRIDGED.link(*TopologyAware().pick(BRIDGED, free, 2)) is Link.NV


def test_single_gpu_avoids_breaking_an_intact_pair() -> None:
    # GPU 4 busy, so GPU 5 has lost its partner. Taking 5 keeps pair (0,1) whole.
    free = [0, 1, 5]
    assert LowestIndex().pick(BRIDGED, free, 1) == [0]
    assert TopologyAware().pick(BRIDGED, free, 1) == [5]


def test_all_nvlink_board_still_prefers_one_socket() -> None:
    free = [3, 4, 5, 6, 7]
    assert LowestIndex().pick(HGX, free, 2) == [3, 4]  # crosses sockets
    picked = TopologyAware().pick(HGX, free, 2)
    assert len({HGX.numa[i] for i in picked}) == 1


@given(topo_names, st.sets(st.integers(0, 7), min_size=1), st.data())
def test_never_worse_than_count_only(name: str, free: set[int], data: st.DataObject) -> None:
    topo = TOPOLOGIES[name]
    k = data.draw(st.integers(1, len(free)))
    smart = TopologyAware().pick(topo, sorted(free), k)
    naive = LowestIndex().pick(topo, sorted(free), k)
    assert len(smart) == k and set(smart) <= free
    assert topo.set_score(smart) >= topo.set_score(naive)
    # and it is optimal: no other k-subset of the free GPUs scores higher
    assert topo.set_score(smart) == max(topo.set_score(c) for c in combinations(free, k))


@given(st.sets(st.integers(0, 7), min_size=2))
def test_uses_an_nvlink_pair_whenever_one_is_free(free: set[int]) -> None:
    pairs = [(a, b) for a, b in combinations(sorted(free), 2) if BRIDGED.link(a, b) is Link.NV]
    picked = TopologyAware().pick(BRIDGED, sorted(free), 2)
    assert (BRIDGED.link(*picked) is Link.NV) == bool(pairs)


def test_scheduler_assigns_gpu_ids_with_the_topology() -> None:
    s = Scheduler([Node("n", 8, "L20", "pcie-bridged-8")])
    s.submit("a", "a", 1)
    s.submit("b", "b", 2)
    assert s.get("a").gpu_ids == [0]
    b = s.get("b").gpu_ids
    assert BRIDGED.link(*b) is Link.NV  # a count-only allocator would give [1, 2]
    s.submit("c", "c", 1)
    assert s.get("c").gpu_ids == [1]  # fills the broken pair first


def test_replay_experiment_shows_the_gain() -> None:
    naive = simulate(LowestIndex())
    smart = simulate(TopologyAware())
    assert naive.multi_gpu_jobs == smart.multi_gpu_jobs > 100
    assert smart.nvlink_ok > naive.nvlink_ok + 0.2
    assert smart.cross_numa < naive.cross_numa / 2
