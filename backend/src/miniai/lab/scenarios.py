"""Scheduling scenarios: each one is an executable argument.

A scenario sets up a situation on the lab pool (4 nodes x 8 H800, 2 racks,
two tenants), lets the control plane react, and *checks* the outcome. The
same functions run as CI tests (tests/scenarios) and as the interview demo
(`python -m miniai.lab run <name>`), where the Narrator prints each step,
the live cluster state, and the point it makes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from miniai.k8s.workloads import Admission, TrainingJob

from .cluster import Lab, Snapshot, check


class Narrator(Protocol):
    def step(self, text: str) -> None: ...
    def show(self, snap: Snapshot) -> None: ...
    def point(self, text: str) -> None: ...


class Silent:
    def step(self, text: str) -> None:
        pass

    def show(self, snap: Snapshot) -> None:
        pass

    def point(self, text: str) -> None:
        pass


@dataclass(frozen=True)
class Scenario:
    name: str
    line: int
    title: str
    question: str
    run: Callable[[Lab, Narrator], None]
    needs: tuple[str, ...] = field(default=())


REGISTRY: dict[str, Scenario] = {}


def scenario(
    name: str, line: int, title: str, question: str, needs: tuple[str, ...] = ()
) -> Callable[[Callable[[Lab, Narrator], None]], Callable[[Lab, Narrator], None]]:
    def deco(fn: Callable[[Lab, Narrator], None]) -> Callable[[Lab, Narrator], None]:
        REGISTRY[name] = Scenario(name, line, title, question, fn, needs)
        return fn

    return deco


R, Q = "research", "quant"


# =========================================================== line 1: governance
@scenario(
    "gang",
    1,
    "Gang：原生逐 Pod 调度会半途卡死，Kueue 整作业准入不会",
    "两个分布式作业同时进来、卡不够两个都跑，会发生什么？",
)
def gang(lab: Lab, n: Narrator) -> None:
    n.step("集群 4 台 x 8 卡 = 32 卡。两个训练作业同时提交，各要 3 个 worker x 8 卡 = 24 卡。")
    n.step("第一轮：原生 K8s。Job 直接放行，kube-scheduler 一个 Pod 一个 Pod 地放。")
    lab.submit(TrainingJob("llm-a", R, replicas=3, gpus_per_replica=8), Admission.NATIVE)
    lab.submit(TrainingJob("llm-b", R, replicas=3, gpus_per_replica=8), Admission.NATIVE)
    s = lab.wait_snapshot(
        lambda s: (
            sum(j.running for j in s.jobs.values()) == 4
            and sum(j.pending for j in s.jobs.values()) == 2
        ),
        "native: 4 workers running, 2 pending",
    )
    n.show(s)
    check(s.wasted_gpus > 0, "native scheduling should leave at least one partial gang")
    partial = [j.name for j in s.jobs.values() if j.partial]
    n.point(
        f"{', '.join(partial)} 只起了一部分 rank：NCCL rendezvous 要等齐所有 rank，"
        f"已占的 {s.wasted_gpus} 张卡在空转。如果两个都是 2/3，就是互相等待的死锁。"
    )

    lab.reset()
    n.step("第二轮：同样两个作业，交给 Kueue。Job 先挂起（suspend），Kueue 按整作业算配额。")
    lab.submit(TrainingJob("llm-a", R, replicas=3, gpus_per_replica=8))
    lab.submit(TrainingJob("llm-b", R, replicas=3, gpus_per_replica=8))
    s = lab.wait_snapshot(
        lambda s: (
            sum(j.fully_running for j in s.jobs.values()) == 1
            and sum(j.state == "Queued" for j in s.jobs.values()) == 1
        ),
        "kueue: one gang fully running, the other fully queued",
    )
    n.show(s)
    check(s.wasted_gpus == 0, "Kueue must never admit a partial gang")
    waiting = next(j for j in s.jobs.values() if j.state == "Queued")
    check(waiting.running == 0 and waiting.pending == 0, "queued gang must not create pods")
    n.point("要么全上、要么全等：排队的作业连 Pod 都没有创建，不占任何卡。")

    first = next(j for j in s.jobs.values() if j.fully_running)
    n.step(f"{first.name} 训练结束，释放 24 卡。")
    lab.complete(first.name, R)
    s = lab.wait_snapshot(lambda s: s[waiting.name].fully_running, f"{waiting.name} admitted")
    n.show(s)
    n.point(
        "释放后排队作业整体放行。代价：准入层只看配额，单机碎片要靠 TAS 或 waitForPodsReady 兜底。"
    )


@scenario(
    "cohort",
    1,
    "多租户 Cohort：空闲时借卡，忙时按保底配额收回",
    "静态 ResourceQuota 会让夜里闲着的卡借不出去，怎么办？",
)
def cohort(lab: Lab, n: Narrator) -> None:
    n.step("research 和 quant 各保底 16 卡，同在 cohort 'lab' 里，最多各借 16 卡。")
    n.step("夜里 quant 没任务，research 提交 4 个 1x8 的低优先级实验。")
    for i in range(4):
        lab.submit(TrainingJob(f"exp-{i}", R, replicas=1, gpus_per_replica=8, priority="low"))
    s = lab.wait_snapshot(
        lambda s: s.tenant_gpus(R) == 32, "research borrows the idle 16 GPUs of quant"
    )
    n.show(s)
    n.point("research 用了 32 卡：16 卡是自己的，16 卡是借 quant 的。静态 Quota 做不到。")

    n.step("早上 quant 来了一个 2x8 作业，只要回自己的 16 卡保底。")
    lab.submit(TrainingJob("alpha-sweep", Q, replicas=2, gpus_per_replica=8))
    s = lab.wait_snapshot(
        lambda s: s["alpha-sweep"].fully_running and s.tenant_gpus(R) == 16,
        "quant reclaims its nominal quota",
    )
    n.show(s)
    reclaimed = [j for j in s.jobs.values() if j.tenant == R and j.preempted]
    check(len(reclaimed) == 2, f"exactly 2 borrowed research jobs are reclaimed, got {reclaimed}")
    check(all(j.running == 0 for j in reclaimed), "reclaimed jobs are suspended as a whole")
    n.point(
        "Kueue 只收回借出去的部分（reclaimWithinCohort），被收回的作业整体挂起、回到队列，"
        "原因是 " + ", ".join(sorted({j.preempted or "" for j in reclaimed})) + "。"
    )

    n.step("quant 的作业结束，卡又空出来。")
    lab.complete("alpha-sweep", Q)
    s = lab.wait_snapshot(lambda s: s.tenant_gpus(R) == 32, "research borrows again")
    n.show(s)
    n.point("被收回的实验自动重新准入。真实训练要配合周期性 checkpoint，被抢后从断点续训。")


@scenario(
    "priority",
    1,
    "整作业抢占：高优先级来了，低优先级作业整组挂起",
    "为什么不直接用 K8s 原生 PriorityClass 做抢占？（对照场景：native-preemption）",
)
def priority(lab: Lab, n: Narrator) -> None:
    n.step("research 占着自己的 16 卡保底；quant 跑着一个低优先级 2x8 作业。集群满了。")
    lab.submit(TrainingJob("pretrain", R, replicas=2, gpus_per_replica=8))
    lab.submit(TrainingJob("backtest-low", Q, replicas=2, gpus_per_replica=8, priority="low"))
    lab.wait_snapshot(
        lambda s: s["pretrain"].fully_running and s["backtest-low"].fully_running,
        "cluster full",
    )
    n.step("quant 提交一个高优先级 1x8 作业（WorkloadPriorityClass miniai-high）。")
    lab.submit(TrainingJob("risk-urgent", Q, replicas=1, gpus_per_replica=8, priority="high"))
    s = lab.wait_snapshot(
        lambda s: s["risk-urgent"].fully_running and s["backtest-low"].preempted,
        "high priority job preempts the low priority one",
    )
    n.show(s)
    low = s["backtest-low"]
    check(low.running == 0, "the preempted gang must be stopped as a whole, not one rank")
    check(s.wasted_gpus == 0, "no partial gang after preemption")
    check(s["pretrain"].fully_running, "research's job within nominal quota is untouched")
    n.point(
        f"低优先级作业 2 个 rank 一起被挂起（{low.preempted}），没有残废的半个作业；"
        "research 在保底配额内，不受影响。空出的 8 卡不够它重新整体准入，所以它安静排队。"
    )


@scenario(
    "native-preemption",
    1,
    "对照：原生 PriorityClass 抢占只杀一个 Pod，整组训练残废",
    "原生 Pod 级抢占的爆炸半径有多大？",
)
def native_preemption(lab: Lab, n: Narrator) -> None:
    n.step("原生模式：一个 4x8 低优先级训练作业占满 4 台机器（Pod PriorityClass miniai-pod-low）。")
    lab.submit(
        TrainingJob("pretrain", R, replicas=4, gpus_per_replica=8, priority="low"),
        Admission.NATIVE,
    )
    lab.wait_snapshot(lambda s: s["pretrain"].fully_running, "gang running")
    n.step("来了一个 1x8 高优先级 Pod（miniai-pod-high），kube-scheduler 开始抢占。")
    lab.submit(
        TrainingJob("urgent", Q, replicas=1, gpus_per_replica=8, priority="high"),
        Admission.NATIVE,
    )
    s = lab.wait_snapshot(
        lambda s: s["urgent"].fully_running and s["pretrain"].running == 3,
        "one rank of the gang preempted",
    )
    n.show(s)
    check(s["pretrain"].partial, "native preemption leaves a broken gang")
    check(s.wasted_gpus == 24, "the 3 surviving ranks hold 24 GPUs doing nothing")
    n.point(
        "kube-scheduler 只看单个 Pod：为了腾 8 卡只杀了 1 个 rank，剩下 3 个 rank 占着 24 卡"
        "等一个永远调度不上的同伴。Kueue 的抢占单位是整个 Workload，见 priority 场景。"
    )


# ------------------------------------------------------------------- helpers
def run(name: str, lab: Lab, narrator: Narrator | None = None) -> None:
    lab.reset()
    try:
        REGISTRY[name].run(lab, narrator or Silent())
    finally:
        lab.reset()
