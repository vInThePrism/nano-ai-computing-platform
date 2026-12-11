"""Property-based test: random operation sequences never break the ledger.

Uses Hypothesis' rule-based state machine (the same technique as model-based
testing in e.g. etcd/raft test suites): generate arbitrary interleavings of
submit / complete / cancel, including invalid and repeated operations, and check
the invariants after every step.
"""

from __future__ import annotations

import hypothesis.strategies as st
from hypothesis import settings
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from miniai.core import (
    DEFAULT_NODES,
    PLACEMENTS,
    QueueingStrategy,
    Scheduler,
    SchedulerError,
    TaskStatus,
)


class SchedulerMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.sched: Scheduler | None = None
        self.n = 0

    @rule(
        placement=st.sampled_from(sorted(PLACEMENTS)),
        queueing=st.sampled_from(list(QueueingStrategy)),
    )
    def configure(self, placement: str, queueing: QueueingStrategy) -> None:
        if self.sched is None:
            self.sched = Scheduler(DEFAULT_NODES, PLACEMENTS[placement](), queueing)

    def _s(self) -> Scheduler:
        if self.sched is None:
            self.sched = Scheduler(DEFAULT_NODES)
        return self.sched

    @rule(gpus=st.integers(min_value=-1, max_value=6), prio=st.integers(0, 3))
    def submit(self, gpus: int, prio: int) -> None:
        self.n += 1
        try:
            self._s().submit(f"t{self.n}", "x", gpus, prio)
        except SchedulerError:
            assert gpus <= 0 or gpus > 4

    @rule(idx=st.integers(min_value=0, max_value=30), op=st.sampled_from(["complete", "cancel"]))
    def finish(self, idx: int, op: str) -> None:
        s = self._s()
        before = {u.name: u.used for u in s.usage()}
        try:
            changed = getattr(s, op)(f"t{idx}")
        except SchedulerError:
            # A rejected operation must not change anything.
            assert {u.name: u.used for u in s.usage()} == before
            return
        assert changed[0].status.is_terminal

    @invariant()
    def ledger_is_consistent(self) -> None:
        s = self._s()
        s.check_invariants()
        for u in s.usage():
            assert 0 <= u.used <= u.capacity

    @invariant()
    def only_running_tasks_hold_gpus(self) -> None:
        s = self._s()
        holders = {tid for u in s.usage() for tid in u.allocations.values()}
        running = {t.id for t in s.tasks() if t.status is TaskStatus.RUNNING}
        assert holders == running

    @invariant()
    def no_idle_gpu_while_fitting_task_waits_under_best_effort(self) -> None:
        s = self._s()
        if s.queueing is not QueueingStrategy.BEST_EFFORT_FIFO:
            return
        free = max(u.free for u in s.usage())
        assert all(t.gpus > free for t in s.tasks() if t.status is TaskStatus.QUEUED)


TestSchedulerMachine = SchedulerMachine.TestCase
TestSchedulerMachine.settings = settings(max_examples=300, stateful_step_count=40, deadline=None)
