"""Offline experiment: count-only GPU picking vs topology-aware picking.

Replays the same seeded workload (a mix of 1/2/4-GPU jobs with random
durations) through the platform's real Scheduler twice, changing only the
GpuPicker, and measures what the jobs actually got:

* nvlink_ok   share of 2-GPU jobs that got an NVLink-connected pair
* cross_numa  share of multi-GPU jobs that straddle both CPU sockets
* mean_score  mean pairwise link score of multi-GPU sets (core.gputopo.LINK_SCORE)

No cluster needed; deterministic for a given seed. Used by the "nvlink" demo
scenario and by tests/core/test_gputopo.py.
"""

from __future__ import annotations

import heapq
import random
from dataclasses import dataclass
from itertools import combinations

from miniai.core import TOPOLOGIES, GpuPicker, Link, Node, Scheduler


@dataclass(frozen=True)
class SimResult:
    picker: str
    jobs: int
    multi_gpu_jobs: int
    nvlink_ok: float
    cross_numa: float
    mean_score: float

    def row(self) -> str:
        return (
            f"{self.picker:<15} multi-GPU jobs {self.multi_gpu_jobs:>4}   "
            f"2-GPU on NVLink {self.nvlink_ok:6.1%}   cross-socket {self.cross_numa:6.1%}   "
            f"mean link score {self.mean_score:6.1f}"
        )


def simulate(
    picker: GpuPicker,
    topology: str = "pcie-bridged-8",
    nodes: int = 4,
    jobs: int = 400,
    seed: int = 7,
) -> SimResult:
    topo = TOPOLOGIES[topology]
    rng = random.Random(seed)
    now = 0.0
    sched = Scheduler(
        [Node(f"n{i}", topo.gpus, "sim", topology) for i in range(nodes)],
        clock=lambda: now,
        gpu_picker=picker,
    )
    # workload: mostly small jobs, some 2- and 4-GPU tensor-parallel jobs
    arrivals = []
    t = 0.0
    for i in range(jobs):
        t += rng.expovariate(1.2)
        gpus = rng.choices([1, 2, 4], weights=[5, 3, 2])[0]
        arrivals.append((t, f"j{i}", gpus, rng.uniform(2, 12)))

    ends: list[tuple[float, str]] = []
    duration: dict[str, float] = {}
    multi = ok = cross = pairs = 0
    score = 0

    def record(started: list[str]) -> None:
        nonlocal multi, ok, cross, score, pairs
        for tid in started:
            task = sched.get(tid)
            heapq.heappush(ends, (now + duration[tid], tid))
            ids = task.gpu_ids
            if len(ids) < 2:
                continue
            multi += 1
            links = [topo.link(a, b) for a, b in combinations(ids, 2)]
            ok += len(ids) == 2 and links[0] is Link.NV
            pairs += len(ids) == 2
            cross += len({topo.numa[i] for i in ids}) > 1
            score += topo.set_score(ids) // len(links)

    for t_arr, tid, gpus, dur in arrivals:
        while ends and ends[0][0] <= t_arr:
            now, done = heapq.heappop(ends)
            started = [x.id for x in sched.complete(done) if x.id != done]
            record(started)
        now = t_arr
        duration[tid] = dur
        changed = sched.submit(tid, tid, gpus)
        record([x.id for x in changed if x.gpu_ids and x.started_at == now])
    return SimResult(
        picker=picker.name,
        jobs=jobs,
        multi_gpu_jobs=multi,
        nvlink_ok=ok / pairs if pairs else 0.0,
        cross_numa=cross / multi if multi else 0.0,
        mean_score=score / multi if multi else 0.0,
    )
