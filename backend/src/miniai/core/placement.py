"""Placement strategies: given a task and the free GPUs per node, pick a node.

Modelled on the "hard filter + soft score" split used by both kube-scheduler
(Filter / Score plugins) and Determined's ``agentrm/fitting_methods.go``:

* hard constraint: a node is feasible only if it has ``>= task.gpus`` free GPUs
  (tasks never span nodes);
* soft constraint: each strategy scores the feasible nodes differently.

See docs/adr/0003-scheduling-policy.md for why Best Fit is the default.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from .models import Node


class PlacementStrategy(Protocol):
    name: str

    def choose(self, gpus: int, nodes: Sequence[Node], free: Mapping[str, int]) -> Node | None:
        """Return the node to place a ``gpus``-sized task on, or None if none fits."""
        ...


def _feasible(gpus: int, nodes: Sequence[Node], free: Mapping[str, int]) -> list[Node]:
    return [n for n in nodes if free[n.name] >= gpus]


class FirstFit:
    """Take the first feasible node in declaration order. Cheapest, fragments most."""

    name = "first-fit"

    def choose(self, gpus: int, nodes: Sequence[Node], free: Mapping[str, int]) -> Node | None:
        feasible = _feasible(gpus, nodes, free)
        return feasible[0] if feasible else None


class BestFit:
    """Bin-packing: the feasible node with the *fewest* free GPUs left over.

    Keeps whole nodes empty for large multi-GPU jobs. Equivalent to Determined's
    ``BestFit`` (score = 1 / (1 + free)) and kube-scheduler's ``MostAllocated``.
    """

    name = "best-fit"

    def choose(self, gpus: int, nodes: Sequence[Node], free: Mapping[str, int]) -> Node | None:
        feasible = _feasible(gpus, nodes, free)
        if not feasible:
            return None
        return min(feasible, key=lambda n: (free[n.name] - gpus, n.name))


class WorstFit:
    """Spread: the feasible node with the highest free ratio.

    Good for load balancing / blast-radius, bad for GPU fragmentation. Equivalent to
    Determined's ``WorstFit`` and kube-scheduler's default ``LeastAllocated``.
    """

    name = "worst-fit"

    def choose(self, gpus: int, nodes: Sequence[Node], free: Mapping[str, int]) -> Node | None:
        feasible = _feasible(gpus, nodes, free)
        if not feasible:
            return None
        return min(feasible, key=lambda n: (-free[n.name] / n.gpus, -free[n.name], n.name))


PLACEMENTS: dict[str, type[FirstFit] | type[BestFit] | type[WorstFit]] = {
    FirstFit.name: FirstFit,
    BestFit.name: BestFit,
    WorstFit.name: WorstFit,
}
