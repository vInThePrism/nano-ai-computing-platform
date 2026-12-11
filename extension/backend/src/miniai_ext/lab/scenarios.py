"""Scheduling scenarios: each one is an executable argument.

A scenario sets up a situation on the lab pool (4 nodes x 8 H800, 2 racks,
two tenants), lets the control plane react, and *checks* the outcome. The
same functions run as CI tests (tests/scenarios) and as the interview demo
(`python -m miniai_ext.lab run <name>`), where the Narrator prints each step,
the live cluster state, and the point it makes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from kubernetes.utils import parse_quantity
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from miniai.core import BestFit, LowestIndex, Node, Scheduler, TopologyAware, WorstFit
from miniai_ext.workloads import Admission, Topology, TrainingJob

from .autoscaler import FakeCloud
from .cluster import Lab, Snapshot, check
from .observability import (
    HEALTH_TAINT as HEALTH_TAINT_KEY,
)
from .observability import (
    FakeDcgm,
    GpuHealthController,
    assignments,
    clear_faults,
    diagnose,
    inject_xid,
    timeline,
    trace_job,
)
from .sim import simulate
from .tracing import provider, tree


class Narrator(Protocol):
    def step(self, text: str) -> None: ...
    def show(self, snap: Snapshot | str) -> None: ...
    def point(self, text: str) -> None: ...


class Silent:
    def step(self, text: str) -> None:
        pass

    def show(self, snap: Snapshot | str) -> None:
        pass

    def point(self, text: str) -> None:
        pass


@dataclass(frozen=True)
class Scenario:
    name: str
    line: int
    title: str
    question: str
    run: Callable[[Lab | None, Narrator], None]
    cluster: bool = True
    """False: pure in-process experiment, runs without a cluster."""


REGISTRY: dict[str, Scenario] = {}


Fn = Callable[[Any, Narrator], None]


def scenario(
    name: str, line: int, title: str, question: str, cluster: bool = True
) -> Callable[[Fn], Fn]:
    def deco(fn: Fn) -> Fn:
        REGISTRY[name] = Scenario(name, line, title, question, fn, cluster)
        return fn

    return deco


R, Q = "research", "quant"
KATA = "kata-qemu-nvidia-gpu"  # deploy/cluster/runtime/runtimeclasses.yaml


def _qty(q: str) -> float:
    return float(parse_quantity(q))  # type: ignore[no-untyped-call]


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


@scenario(
    "gang-layers",
    1,
    "Gang 放在哪一层：调度层（Coscheduling / 1.35 原生 Workload）对比准入层（Kueue）",
    "Kueue 已经有整作业准入了，Volcano、Coscheduling、K8s 1.35 的 Gang 又解决什么？代价是什么？",
)
def gang_layers(lab: Lab, n: Narrator) -> None:
    apis = lab.gang_apis()
    check(apis[Admission.WORKLOAD_API], "cluster lacks the Workload API (GenericWorkload gate)")
    check(apis[Admission.COSCHEDULING], "cluster lacks the PodGroup CRD (scheduler-local.sh)")

    def blocked_cluster() -> None:
        lab.submit(
            TrainingJob("busy", R, replicas=1, gpus_per_replica=8, node_name="h800-r1-n1"),
            Admission.NATIVE,
        )
        lab.wait_snapshot(lambda s: s["busy"].fully_running, "one node busy")

    n.step("h800-r1-n1 被一个 8 卡任务占着，只剩 3 台空机器 = 24 卡。提交一个 4x8 的作业。")
    n.step(
        "第一种：K8s 1.35 原生 Workload API（alpha）。Pod 带 workloadRef，默认调度器里的 GangScheduling 插件生效。"
    )
    blocked_cluster()
    lab.submit(TrainingJob("llm-native-gang", Q, 4, 8), Admission.WORKLOAD_API)
    s = lab.wait_snapshot(
        lambda s: s["llm-native-gang"].reserved == 3 and s["llm-native-gang"].running == 0,
        "3 pods reserved on nodes, none bound",
    )
    n.show(s)
    check(s.wasted_gpus == 0, "scheduler-layer gang binds nothing until all 4 fit")
    n.point(
        "调度器给 3 个 Pod 找到了节点，但它们停在 Permit（WaitOnPermit）不绑定，凑不齐 4 个就一个都不跑，没有半个作业。"
    )

    n.step("这时另一个研究员提交一个 1x4 的小任务。表面上有 24 张卡空着。")
    lab.submit(TrainingJob("notebook", R, 1, 4), Admission.NATIVE)
    time.sleep(3)
    s = lab.snapshot()
    n.show(s)
    check(s["notebook"].running == 0, "the waiting gang's reservation blocks the small job")
    n.point(
        "调度层 Gang 的代价：等待期间 3 台机器被预留（assume）在调度器缓存里，"
        "24 张卡既没跑训练也不让别人用。1.35 alpha 的超时固定 5 分钟。Kueue 的排队作业连 Pod 都不建，不占任何东西。"
    )
    lab.delete("notebook", R)

    n.step("占卡的任务结束，第 4 台机器空出来。")
    lab.complete("busy", R)
    s = lab.wait_snapshot(lambda s: s["llm-native-gang"].fully_running, "gang bound together")
    n.show(s)

    lab.reset()
    n.step(
        "第二种：scheduler-plugins 的 Coscheduling，编进我们自己的第二调度器 miniai-scheduler（PodGroup minMember=4）。"
    )
    blocked_cluster()
    lab.submit(TrainingJob("llm-cosched", Q, 4, 8), Admission.COSCHEDULING)
    s = lab.wait_snapshot(
        lambda s: s["llm-cosched"].pending == 4 and s["llm-cosched"].queue_message,
        "PodGroup waiting",
    )
    time.sleep(2)
    s = lab.snapshot()
    n.show(s)
    check(s["llm-cosched"].running == 0, "Coscheduling binds nothing until minMember fit")
    n.point(
        "同样一个都不绑。区别：Coscheduling 是树外插件，要自己编译、部署第二个调度器，"
        "超时（permitWaitingTimeSeconds）可配；超时后整组释放、退避重试，不会一直占着。"
    )
    lab.complete("busy", R)
    s = lab.wait_snapshot(lambda s: s["llm-cosched"].fully_running, "PodGroup bound", timeout=90)
    n.show(s)
    n.point(
        "结论：调度层 Gang 保证『放得下』（每个 Pod 都真的有节点），代价是等待时预留资源；"
        "准入层（Kueue）只算配额、不占资源，但『放得下』要靠 TAS 或 waitForPodsReady 兜底。"
        "生产上两层叠加：Kueue 管配额和排队，调度层管最后一步的原子绑定。"
    )


@scenario(
    "elastic",
    1,
    "弹性扩容：先确认能买齐整批机器再放行（ProvisioningRequest），而不是按 Pending Pod 一台台买",
    "为什么不能让大任务直接触发云上买卡？",
)
def elastic(lab: Lab, n: Narrator) -> None:
    n.step(
        "云上这个区域只剩 3 台 H800 整机可买。research 要跑一个 4x8 的作业，本地实验室池不够，走云上弹性池。"
    )
    n.step(
        "第一轮：经典按 Pod 扩容（cluster-autoscaler 的默认方式）。Job 直接放行，Pending 一个 Pod 买一台。"
    )
    cloud = FakeCloud(lab, "pod-driven", stock=3)
    with cloud.running():
        lab.submit(TrainingJob("burst", R, 4, 8, pool="elastic"), Admission.NATIVE)
        s = lab.wait_snapshot(
            lambda s: s["burst"].running == 3 and not cloud.stock,
            "3 nodes bought, 3 of 4 ranks running",
        )
        time.sleep(1)
        s = lab.snapshot()
    n.show(s)
    n.show("\n".join(cloud.log))
    check(s["burst"].partial, "pod-driven scale-up leaves a partial gang")
    check(len(cloud.nodes()) == 3, "3 nodes were bought")
    n.point(
        f"买了 3 台机器，跑起 3 个 rank，第 4 个永远等不到：{s.wasted_gpus} 张刚买的卡在空转烧钱。"
        "autoscaler 只看得到 Pod，看不到『这 4 个 Pod 是一个整体』。"
    )

    lab.reset()
    n.step("第二轮：交给 Kueue。队列 gpu-burst 挂了 ProvisioningRequest 准入检查（原子扩容类）。")
    cloud = FakeCloud(lab, "atomic", stock=3)
    with cloud.running():
        lab.submit(TrainingJob("burst", R, 4, 8, pool="elastic"))
        s = lab.wait_snapshot(
            lambda s: "bought none" in (s["burst"].queue_message or ""),
            "atomic request refused, nothing bought",
        )
        n.show(s)
        n.show("\n".join(cloud.log))
        check(s["burst"].running == 0 and s["burst"].pending == 0, "job stays suspended, no pods")
        check(not cloud.nodes(), "atomic scale-up buys nothing when it cannot buy everything")
        n.point(
            "Kueue 先占住配额，再向 autoscaler 要『4 台，要么全给要么不给』。库存只有 3 台，一台都没买，"
            "Job 保持 suspend、连 Pod 都没建。Kueue 把预留的配额也退回队列，退避后再试（retryStrategy）。"
        )

        n.step("换了个可用区，库存补到 4 台。")
        cloud.stock = 4
        s = lab.wait_snapshot(
            lambda s: s["burst"].fully_running, "provisioned, then admitted", timeout=90
        )
        n.show(s)
        n.show("\n".join(cloud.log))
        check(len(cloud.nodes()) == 4, "exactly the 4 nodes of the gang were bought")
        check(s.wasted_gpus == 0, "no partial gang")
        n.point("重试时 4 台一次买齐，Provisioned 之后 Kueue 才解除 suspend，4 个 rank 同时起来。")

        n.step("训练结束。")
        lab.complete("burst", R)
        lab.wait_for(lambda: not cloud.nodes(), "idle cloud nodes scaled down", timeout=60)
        n.show("\n".join(cloud.log[-4:]))
        n.point(
            "空闲机器自动缩容。代价：准入要等『买机器 + 开机』这段时间，"
            "而且等待期间配额是被占住的（QuotaReserved），换来的是不再为半个作业买单。"
        )


@scenario(
    "multikueue",
    1,
    "多数据中心：一个全局队列，MultiKueue 把作业派到有空位的机房",
    "多个机房各有一套 K8s，研究员要关心作业该投到哪个机房吗？",
)
def multikueue(lab: Lab, n: Narrator) -> None:
    dcs = lab.datacenters()
    check(set(dcs) == {"dc-east", "dc-west"}, f"worker clusters missing: {sorted(dcs)}")
    east, west = dcs["dc-east"], dcs["dc-west"]
    for dc in dcs.values():
        dc.wait_for(dc.is_empty, "worker datacenter is empty", timeout=60)

    def show() -> Snapshot:
        s = lab.snapshot()
        n.show("[manager: global queue]\n" + s.table())
        for name, dc in dcs.items():
            n.show(f"[{name}]\n" + dc.snapshot().table())
        return s

    n.step(
        "管理集群只有一个全局队列 gpu-global，自己没有 GPU。dc-east 有 1 台 8 卡，dc-west 有 2 台 8 卡。"
    )
    n.step("research 往全局队列提交一个 2x8 的作业。")
    lab.submit(TrainingJob("pretrain", R, 2, 8, pool="global"))
    lab.wait_snapshot(lambda s: s["pretrain"].cluster == "dc-west", "dispatched to dc-west")
    west.wait_snapshot(lambda s: s["pretrain"].fully_running, "running in dc-west")
    show()
    check(not east._jobs(), "the copy in dc-east is withdrawn")
    n.point(
        "MultiKueue 把作业同时发给两个机房（AllAtOnce），各机房自己的 Kueue 判断放不放得下；"
        "只有 dc-west 能整体放下，它赢了，dc-east 的副本被撤回。管理集群上的 Job 只镜像状态。"
    )

    n.step("再提交一个 1x8，然后又一个 1x8。")
    lab.submit(TrainingJob("finetune", R, 1, 8, pool="global"))
    lab.wait_snapshot(lambda s: s["finetune"].cluster == "dc-east", "dispatched to dc-east")
    east.wait_snapshot(lambda s: s["finetune"].fully_running, "running in dc-east")
    lab.submit(TrainingJob("eval", R, 1, 8, pool="global"))
    s = lab.wait_snapshot(
        lambda s: s["eval"].queue_message and "admission check" in s["eval"].queue_message,
        "eval waits: both datacenters are full",
    )
    show()
    check(s["eval"].cluster is None, "nowhere to run: not dispatched")
    n.point(
        "两个机房都满了：全局配额还够（64 卡），但没有机房能接，作业在全局队列里等，不会被塞进某个机房排长队。"
    )

    n.step("dc-east 的 finetune 结束。")
    east.complete("finetune", R)
    lab.wait_snapshot(lambda s: s["eval"].cluster == "dc-east", "eval dispatched to dc-east", 90)
    east.wait_snapshot(lambda s: s["eval"].fully_running, "eval running in dc-east")
    show()
    n.point(
        "空位一出来，等待的作业就派到那个机房。研究员只管提交到一个队列；"
        "代价是数据和镜像要在各机房都就绪（数据本地性），跨机房的状态同步靠管理集群的 watch。"
    )


# ======================================================== line 2: topology
@scenario(
    "topology",
    2,
    "拓扑感知准入：分布式作业必须收拢在同一机柜",
    "跨机柜通信很贵，调度器怎么保证一个作业的 worker 在同一个机柜？",
)
def topology(lab: Lab, n: Narrator) -> None:
    n.step("制造碎片：rack-1 和 rack-2 各有一台机器被单卡作业占满，两个机柜各剩一台空闲。")
    lab.submit(TrainingJob("busy-r1", R, replicas=1, gpus_per_replica=8, node_name="h800-r1-n1"))
    lab.submit(TrainingJob("busy-r2", R, replicas=1, gpus_per_replica=8, node_name="h800-r2-n1"))
    lab.wait_snapshot(
        lambda s: s["busy-r1"].fully_running and s["busy-r2"].fully_running, "fragmented"
    )

    n.step("先提交 2x8 的作业，只声明 preferred（尽量同机柜）。")
    lab.submit(TrainingJob("tp-preferred", Q, 2, 8, topology=Topology.preferred("rack")))
    s = lab.wait_snapshot(lambda s: s["tp-preferred"].fully_running, "preferred admitted")
    n.show(s)
    check(len(set(s["tp-preferred"].racks)) == 2, "preferred falls back to spanning racks")
    n.point("preferred 是尽力而为：凑不齐同机柜就跨机柜放，作业能跑但 AllReduce 要走机柜间链路。")

    lab.complete("tp-preferred", Q)
    n.step("同样的作业改成 required（必须同机柜）再提交一次。")
    lab.submit(TrainingJob("tp-required", Q, 2, 8, topology=Topology.required("rack")))
    s = lab.wait_snapshot(
        lambda s: (
            s["tp-required"].state == "Queued"
            and "topology" in (s["tp-required"].queue_message or "")
        ),
        "required waits for a whole rack",
    )
    n.show(s)
    check(s["tp-required"].running == 0, "required gang must not start across racks")
    n.point(
        "总配额和总空闲卡都够（16 卡），但没有一个机柜能放下两个 worker，Kueue 拒绝准入并给出原因。"
    )

    n.step("rack-2 上的单卡作业结束。")
    lab.complete("busy-r2", R)
    s = lab.wait_snapshot(lambda s: s["tp-required"].fully_running, "required admitted")
    n.show(s)
    check(set(s["tp-required"].racks) == {"rack-2"}, "both workers land in rack-2")
    n.point(
        "两个 worker 都落在 rack-2。Kueue TAS 在准入时就按 block/rack/host 选好域，"
        "再把 nodeSelector 注入 Pod，kube-scheduler 只在域内选机器。"
    )


@scenario(
    "rack-packing",
    2,
    "调度器插件 GangTopology：同一作业收拢到一个机柜，给大作业留整机",
    "默认调度器选机器时看不看 GPU？一个作业的 Pod 散在各处有什么代价？",
)
def rack_packing(lab: Lab, n: Narrator) -> None:
    def setup() -> None:
        lab.submit(
            TrainingJob("busy-4", R, replicas=1, gpus_per_replica=4, node_name="h800-r1-n1"),
            Admission.NATIVE,
        )
        lab.wait_snapshot(lambda s: s["busy-4"].fully_running, "r1-n1 half used")

    n.step("h800-r1-n1 已有一个 4 卡任务。提交一个 3x4 的数据并行作业，再提交一个 2x8 的大作业。")
    n.step("第一轮：默认 kube-scheduler。")
    setup()
    lab.submit(TrainingJob("ddp", Q, 3, 4), Admission.NATIVE)
    s = lab.wait_snapshot(lambda s: s["ddp"].fully_running, "ddp running")
    ddp_nodes, ddp_racks = len(set(s["ddp"].nodes)), len(set(s["ddp"].racks))
    lab.submit(TrainingJob("big", Q, 2, 8), Admission.NATIVE)
    time.sleep(3)
    s = lab.snapshot()
    n.show(s)
    lucky = s["big"].fully_running
    n.point(
        f"这一次 ddp 落在 {ddp_nodes} 台机器、{ddp_racks} 个机柜，2x8 大作业"
        + ("碰巧放下了。" if lucky else "凑不出两台整机，放不下。")
        + "关键是『碰巧』：默认 NodeResourcesFit 只按 cpu/memory 打分，nvidia.com/gpu 不参与，"
        "GPU 落在哪台机器、哪个机柜基本靠运气（Go 回放测试里统计了 1000 次）。"
    )
    lab.reset()
    n.step("第二轮：同样的负载交给 miniai-scheduler（Coscheduling + GangTopology 打分插件）。")
    setup()
    lab.submit(TrainingJob("ddp", Q, 3, 4), Admission.COSCHEDULING)
    s = lab.wait_snapshot(lambda s: s["ddp"].fully_running, "ddp running", timeout=90)
    check(
        set(s["ddp"].racks) == {"rack-1"},
        f"GangTopology keeps the gang in one rack: {s['ddp'].nodes}",
    )
    lab.submit(TrainingJob("big", Q, 2, 8), Admission.COSCHEDULING)
    s = lab.wait_snapshot(lambda s: s["big"].fully_running, "big job fits", timeout=90)
    n.show(s)
    check(set(s["big"].racks) == {"rack-2"}, "the big job gets the whole free rack")
    n.point(
        "GangTopology 先选『正好装得下整个作业的最紧的机柜』（rack-1 剩 12 卡 = 需求 12 卡），"
        "再在柜内装箱（先填满 r1-n1）。整个 rack-2 留给了 2x8 大作业，两个作业都不跨机柜。"
    )
    n.point(
        "为什么是 Score 不是 Filter：同机柜是偏好，不是正确性条件；硬约束交给 Kueue TAS 的 required。"
        "插件逻辑是纯函数（scheduler/pkg/gangtopology/score.go），Go 单测覆盖。"
    )


@scenario(
    "nvlink",
    2,
    "机内选卡：同样是 2 张卡，NVLink 对和跨 CPU socket 差一个数量级",
    "nvidia.com/gpu: 2 只是个数字，调度器怎么知道该给哪两张？",
    cluster=False,
)
def nvlink(_: None, n: Narrator) -> None:
    n.step("回放同一份负载（400 个 1/2/4 卡作业，4 台机器），只换选卡算法，统计作业实际拿到的卡。")
    rows = []
    for topo in ("pcie-bridged-8", "hgx-8"):
        naive = simulate(LowestIndex(), topology=topo)
        smart = simulate(TopologyAware(), topology=topo)
        rows += [f"[{topo}]", "  " + naive.row(), "  " + smart.row()]
        if topo == "pcie-bridged-8":
            check(smart.nvlink_ok > naive.nvlink_ok, "topology-aware gets more NVLink pairs")
            check(smart.cross_numa < naive.cross_numa, "and crosses sockets less")
            gain = (naive, smart)
    n.show("\n".join(rows))
    naive, smart = gain
    n.point(
        f"PCIe+NVLink 桥接机型：2 卡作业拿到 NVLink 对的比例 {naive.nvlink_ok:.0%} → "
        f"{smart.nvlink_ok:.0%}，跨 CPU socket 的多卡作业 {naive.cross_numa:.0%} → "
        f"{smart.cross_numa:.0%}。HGX 全 NVSwitch 机型上卡间都是 NVLink，差别只剩 NUMA 和网卡亲和。"
    )
    n.point(
        "这件事在 K8s 里发生在 Pod 已经绑定到节点之后（kubelet 调 device plugin 的 "
        "GetPreferredAllocation），节点选错了它救不回来，所以下一步是 DRA：让调度器选节点时就看到每张卡。"
    )


@scenario(
    "dra",
    2,
    "DRA：GPU 和 RDMA 网卡必须挂在同一个 PCIe Root 下",
    "为什么说 Device Plugin + Topology Manager 是亡羊补牢，DRA 好在哪？",
)
def dra(lab: Lab, n: Narrator) -> None:
    n.step(
        "每台机器通过 ResourceSlice 上报 8 张 GPU + 8 张 RDMA 网卡及其 PCIe Root。先占掉一部分卡制造碎片："
    )
    gpu = "gpu.miniai.io"
    for node, count, expr in (
        ("h800-r1-n1", 4, f'device.attributes["{gpu}"].index % 2 == 0'),
        ("h800-r1-n2", 8, "true"),
        ("h800-r2-n1", 8, "true"),
        ("h800-r2-n2", 6, f'device.attributes["{gpu}"].index < 6'),
    ):
        name = f"hold-{node[5:]}"
        lab.claim_template(
            R,
            name,
            [
                {
                    "name": "gpu",
                    "exactly": {
                        "deviceClassName": gpu,
                        "allocationMode": "ExactCount",
                        "count": count,
                        "selectors": [{"cel": {"expression": expr}}],
                    },
                }
            ],
        )
        lab.submit(
            TrainingJob(name, R, gpus_per_replica=0, resource_claim_template=name, node_name=node),
            Admission.NATIVE,
        )
    lab.wait_snapshot(
        lambda s: all(j.fully_running for j in s.jobs.values()) and len(s.jobs) == 4,
        "devices held",
    )
    attrs = lab.device_attributes()
    free = lab.dra_free()
    lines = []
    for node in sorted(free):
        by_root: dict[str, list[str]] = {}
        for d in free[node]:
            root = attrs[(gpu, node, d)]["resource.kubernetes.io/pcieRoot"]
            by_root.setdefault(root, []).append(d)
        groups = "  ".join(f"{r}[{','.join(ds)}]" for r, ds in sorted(by_root.items()))
        lines.append(f"  {node}: {len(free[node])} free   {groups}")
    n.show(
        "free GPUs (ResourceSlices minus allocated claims), grouped by PCIe root:\n"
        + "\n".join(lines)
    )
    check(
        len(free.get("h800-r1-n1", [])) == 4 and len(free.get("h800-r2-n2", [])) == 2,
        "fragmentation set up as intended",
    )
    n.point(
        "只数张数的调度器会选空得最多的 r1-n1，可那 4 张空卡分散在 4 个 PCIe Root 下，凑不出同一交换机下的一对。"
    )

    n.step(
        "提交一个 GPUDirect RDMA worker：ResourceClaim 要 2 GPU + 1 RDMA 网卡，约束 matchAttribute pcieRoot。"
    )
    lab.submit(
        TrainingJob(
            "allreduce", Q, gpus_per_replica=0, resource_claim_template="gpu2-nic-same-pcie-root"
        ),
        Admission.NATIVE,
    )
    s = lab.wait_snapshot(lambda s: s["allreduce"].fully_running, "claim allocated")
    s.show_free = False
    allocs = lab.allocations(Q, "allreduce")
    roots = {attrs[(a.driver, a.pool, a.device)]["resource.kubernetes.io/pcieRoot"] for a in allocs}
    n.show(
        s.table()
        + "\nallocated: "
        + ", ".join(f"{a.pool}/{a.device}" for a in allocs)
        + f"  (pcieRoot {', '.join(sorted(roots))})"
    )
    check(s["allreduce"].nodes == ["h800-r2-n2"], "scheduler picks the node where the claim fits")
    check(len(allocs) == 3 and len(roots) == 1, "2 GPUs + 1 NIC under one PCIe root")
    n.point(
        "kube-scheduler 在选节点的同一步里就按属性选好了设备：落在 r2-n2，GPU 6/7 + 同 Root 的网卡。"
    )

    n.step("再提交一个一样的 worker。")
    lab.submit(
        TrainingJob(
            "allreduce-2", Q, gpus_per_replica=0, resource_claim_template="gpu2-nic-same-pcie-root"
        ),
        Admission.NATIVE,
    )
    s = lab.wait_snapshot(
        lambda s: s["allreduce-2"].pending and s["allreduce-2"].queue_message,
        "unschedulable with a reason",
    )
    s.show_free = False
    n.show(s)
    n.point(
        "r1-n1 明明还空 4 张卡，但没有两张在同一个 PCIe Root 下，于是不调度、并说明原因，而不是凑合放上去。"
    )


# ================================================ line 3: observability / RCA
@scenario(
    "kata",
    1,
    "安全容器：不可信代码跑进 Kata 轻量虚机，虚机的开销照样计入租户配额",
    "外部合作方的代码要不要和自家研究员共用一个内核？隔离的代价由谁付？",
)
def kata(lab: Lab, n: Narrator) -> None:
    n.step(
        "research 接了一个外部合作方的 2x8 作业，指定 runtimeClassName: kata-qemu-nvidia-gpu；"
        "quant 的 2x8 作业用默认 runc。"
    )
    lab.submit(TrainingJob("partner-ft", R, 2, 8, runtime_class=KATA))
    lab.wait_snapshot(lambda s: s["partner-ft"].fully_running, "kata job running")
    # Submitted second on purpose: a runc job can land on Kata nodes too, and
    # if it takes rack-2 first the Kata job has nowhere to go (see the point).
    lab.submit(TrainingJob("quant-ft", Q, 2, 8))
    s = lab.wait_snapshot(
        lambda s: s["partner-ft"].fully_running and s["quant-ft"].fully_running, "both running"
    )
    n.show(s)
    kata_job, runc_job = s["partner-ft"], s["quant-ft"]
    check(set(kata_job.racks) == {"rack-2"}, "kata pods only on nodes with Kata installed")
    check(
        _qty(kata_job.charged.get("cpu", "0")) == 2
        and _qty(kata_job.charged.get("memory", "0")) == 4 * 2**30,
        f"Kueue charges the VM overhead (1 CPU + 2Gi per pod): {kata_job.charged}",
    )
    check(
        _qty(runc_job.charged.get("cpu", "0")) == 0,
        f"runc pays no overhead: {runc_job.charged}",
    )
    n.point(
        f"Kueue 记账：kata 作业 {kata_job.charged}，runc 作业 {runc_job.charged}。"
        "容器本身没申请 CPU/内存，多出来的 2 CPU + 4Gi 是 RuntimeClass.overhead："
        "每个 Pod 一个虚机（guest 内核 + kata-agent + QEMU），这笔钱记在用它的租户头上。"
    )
    n.point(
        "RuntimeClass.scheduling.nodeSelector 把 Pod 限定在装了 Kata + VFIO 的 rack-2；"
        "GPU 通过 VFIO 整卡直通，所以 MIG / 时间片共享都用不了，guest 里看到的 PCIe 拓扑也被拍平。"
        "自家研究员继续用 runc：隔离是按租户的信任等级买的，不是全平台一刀切。"
        "坑 1：Kueue 的拓扑感知准入在 Pod 创建之前就按 Job 模板选好了主机，看不到 RuntimeClass 的 nodeSelector，"
        "会选到没装 Kata 的 rack-1，Pod 永远调度不上；所以平台提交时把 RuntimeClass 的 nodeSelector 抄进 Job 模板"
        "（Lab.with_runtime_scheduling）。"
        "坑 2：nodeSelector 只拦 kata 去别处，不拦 runc 占 Kata 节点；生产上要给 Kata 节点加污点，"
        "RuntimeClass.scheduling.tolerations 自动带上容忍，或者在 Kueue 里给 Kata 节点单独一个 ResourceFlavor。"
    )


@scenario(
    "rayjob",
    3,
    "框架接入：KubeRay 的 RayJob 和 Indexed Job 走同一个队列、同一份配额、同一套抢占",
    "平台要不要自己实现分布式训练框架？PyTorchJob / RayJob 怎么接进来？",
)
def rayjob(lab: Lab, n: Narrator) -> None:
    check(lab.has_kuberay(), "KubeRay CRDs not installed (deploy/cluster/kuberay-local.sh)")
    n.step(
        "quant 用 Ray 做超参搜索：提交一个 RayJob（1 个 CPU head + 2 个 8 卡 worker），低优先级。"
    )
    lab.submit_ray(TrainingJob("ray-sweep", Q, replicas=2, gpus_per_replica=8, priority="low"))
    s = lab.wait_snapshot(lambda s: s["ray-sweep"].fully_running, "RayCluster up")
    n.show(s)
    check(s["ray-sweep"].gpus_held == 16, "head holds no GPU, 2 workers hold 16")
    n.point(
        "Kueue 把 head 和 worker 组当成同一个 Workload 的两个 PodSet，一次性准入；"
        "RayJob 和 Indexed Job 用的是同一个 LocalQueue（gpu）、同一份 quant 配额。"
    )

    n.step("research 占满自己的 16 卡；quant 又来了一个高优先级 2x8 的 Indexed Job。")
    lab.submit(TrainingJob("pretrain", R, 2, 8))
    lab.wait_snapshot(lambda s: s["pretrain"].fully_running, "research uses its nominal quota")
    lab.submit(TrainingJob("risk-urgent", Q, 2, 8, priority="high"))
    s = lab.wait_snapshot(
        lambda s: s["risk-urgent"].fully_running and s["ray-sweep"].running == 0,
        "the RayJob is preempted as a whole",
    )
    n.show(s)
    ray = s["ray-sweep"]
    check(ray.state == "Queued" and ray.pending == 0, "the whole RayJob is suspended, no pods")
    check(s.wasted_gpus == 0, "no partial Ray cluster left behind")
    n.point(
        "抢占的单位是整个 RayJob：Kueue 把 RayJob 设为 suspend，"
        "KubeRay 删掉整个 RayCluster，head 和 worker 一起走，不会留下没有 head 的 worker。"
    )

    n.step("高优先级作业结束。")
    lab.complete("risk-urgent", Q)
    s = lab.wait_snapshot(lambda s: s["ray-sweep"].fully_running, "RayJob re-admitted")
    n.show(s)
    n.point(
        "RayJob 被重新准入，KubeRay 重建集群。踩到的坑：InteractiveMode 下 RayJob 停在 Waiting 时 KubeRay 不理会 suspend，"
        "Kueue 抢不动它；所以平台提交时就带上 jobId，让它进入 Running。"
        "平台不重写分布式框架，只做统一的队列、配额、抢占和可观测层；"
        "PyTorchJob、JobSet、TrainJob 走的是同一条路（deploy/cluster/kueue/config-extra.yaml 里的 integrations）。"
    )


@scenario(
    "gpu-fault",
    3,
    "硬件故障到作业的证据链：XID 79 → 污点驱逐 → rank 重建 → 根因报告",
    "训练突然变慢或挂了，你怎么在几分钟内定位到是哪张卡？",
)
def gpu_fault(lab: Lab, n: Narrator) -> None:
    n.step("quant 提交 2x8 训练作业。统一身份模型把每张卡挂到 租户→作业→rank→节点→GPU UUID 上。")
    lab.submit(TrainingJob("pretrain", Q, replicas=2, gpus_per_replica=8))
    lab.wait_snapshot(lambda s: s["pretrain"].fully_running, "running")
    mine = [a for a in assignments(lab) if a.job == "pretrain"]
    bad = mine[3]
    rows = [f"  {a.tenant} -> {a.job} -> {a.pod} -> {a.node} -> {a.uuid}" for a in mine[:2]]
    dcgm = [
        line
        for line in FakeDcgm(lab).render().splitlines()
        if "DCGM_FI_DEV_GPU_UTIL" in line and f'pod="{bad.pod}"' in line
    ][:2]
    n.show("\n".join([*rows, "  ...", "dcgm-exporter (same labels):", *("  " + x for x in dcgm)]))

    n.step(f"故障注入：{bad.node} 的 GPU {bad.index} 报 XID 79（GPU 从 PCIe 总线上掉了）。")
    inject_xid(lab, bad.node, bad.index, 79)
    xid_line = next(
        line
        for line in FakeDcgm(lab).render().splitlines()
        if "DCGM_FI_DEV_XID_ERRORS" in line and f'UUID="{bad.uuid}"' in line
    )
    n.show("  " + xid_line)
    n.step(
        "GPU 健康控制器（相当于 NVIDIA GPU health check / node-problem-detector）发现致命 XID，给节点打 NoExecute 污点。"
    )
    check(GpuHealthController(lab).reconcile() == [bad.node], "controller taints the bad node")
    s = lab.wait_snapshot(
        lambda s: s["pretrain"].fully_running and bad.node not in s["pretrain"].nodes,
        "the rank on the bad node is rebuilt elsewhere",
        timeout=90,
    )
    n.show(s)
    n.point(
        "污点触发驱逐，Pod 带 DisruptionTarget 退出，podFailurePolicy 忽略它，Job 在健康节点上重建这个 rank，不算业务失败。"
    )

    n.step("根因报告：把控制面事实和硬件事实按身份模型串起来。")
    d = diagnose(lab, Q, "pretrain")
    n.show(d.text())
    check(d.mentions("XID 79"), "report names the XID")
    check(d.mentions(bad.uuid), "report names the GPU UUID")
    check(d.mentions("TaintManagerEviction"), "report shows the eviction")
    check(d.mentions(HEALTH_TAINT_KEY), "report shows the taint")
    check(d.root_cause is not None and bad.uuid in d.root_cause, "root cause points at the GPU")
    n.point(
        "一条证据链：哪个租户的哪个作业、哪个 rank、在哪台机器的哪张卡、什么 XID、控制面做了什么。和 Nsight 归因一个思路：消灭黑盒。"
    )


@scenario(
    "why-queued",
    3,
    "排队可解释：为什么在等、被谁抢占、每段等了多久",
    "研究员问“我的任务为什么还没跑”，平台怎么回答？",
)
def why_queued(lab: Lab, n: Narrator) -> None:
    n.step("research 借满整个 cohort 跑 4 个低优先级实验；quant 来要回保底配额。")
    for i in range(4):
        lab.submit(TrainingJob(f"exp-{i}", R, replicas=1, gpus_per_replica=8, priority="low"))
    lab.wait_snapshot(lambda s: s.tenant_gpus(R) == 32, "research borrows")
    lab.submit(TrainingJob("alpha-sweep", Q, replicas=2, gpus_per_replica=8))
    s = lab.wait_snapshot(lambda s: s["alpha-sweep"].fully_running, "quant reclaims")
    victim = next(j.name for j in s.jobs.values() if j.preempted)
    n.step(f"研究员问：{victim} 为什么不跑了？")
    d = diagnose(lab, R, victim)
    n.show(d.text())
    check(d.root_cause == "preempted by quant/alpha-sweep", "report names the preemptor")
    n.point(
        "Kueue 的 Preempted 条件里只有 Workload UID，平台把它解析回作业名：被 quant/alpha-sweep 按保底配额收回。"
    )

    spans = timeline(lab, Q, "alpha-sweep")
    n.show("\n".join(f"  {name:<45} {a:6.1f}s -> {b:6.1f}s" for name, a, b in spans))
    check(spans and spans[0][0].startswith("queued"), "timeline has the queueing span")

    n.step(
        "同一份时间点导出成 OpenTelemetry trace（设置 OTEL_EXPORTER_OTLP_ENDPOINT 就发到 Tempo / Jaeger）。"
    )
    memory = InMemorySpanExporter()
    trace_spans = trace_job(lab, Q, "alpha-sweep", provider(memory))
    n.show(tree(trace_spans))
    exported = memory.get_finished_spans()
    check(len(exported) == len(trace_spans) == 4, "root + queue + 2 pod spans exported")
    roots = [s for s in exported if s.parent is None]
    check(
        len(roots) == 1 and all(s.context.trace_id == roots[0].context.trace_id for s in exported),
        "one trace, every span under the job root",
    )
    pod_spans = [s for s in exported if s.name.startswith("pod ")]
    check(
        all(s.attributes and s.attributes.get("gpu.uuid") for s in pod_spans),
        "pod spans carry GPU UUIDs",
    )
    n.point(
        "每个 Pod span 带着 node 和 GPU UUID，和 DCGM 指标的标签是同一套身份模型："
        "在 trace 里看到哪个 rank 慢，直接跳到那几张卡的利用率和温度曲线。"
        "span 是从 Kueue 条件和 Pod 时间戳反推的，不用改 Kueue 或调度器的代码。"
    )


# ============================================ docs/story.md: a day of incidents
# research plays the training team, quant the inference team (both 16 GPUs
# guaranteed in cohort "lab"): the user's 10 x 8 = 80 GPUs scaled to 4 x 8 = 32.
TRAIN, INFER = R, Q
SPREAD, PACK = "miniai-spread", "miniai-scheduler"  # deploy/cluster/scheduler/config.yaml


def _running(name: str) -> Callable[[Snapshot], bool]:
    return lambda s: s[name].fully_running


@scenario(
    "tide",
    1,
    "09:00 潮汐：推理早高峰要回 16 卡，训练整作业让路，晚上再借回去",
    "白天推理、晚上训练，同一批卡怎么来回借？原生 PriorityClass 为什么不行？",
)
def tide(lab: Lab, n: Narrator) -> None:
    n.step(
        "角色：research 队列 = 训练团队，quant 队列 = 推理团队，各保底 16 卡，同在 cohort 'lab'。"
        "按比例缩小：10 台 80 卡 → 4 台 32 卡，推理早高峰要 16 卡。"
    )
    n.step(
        "惨剧 A（原生 K8s，没有队列借还）：夜里训练 4x8 占满全集群；9:00 推理扩出 16 个单卡 Pod。"
    )
    lab.submit(TrainingJob("pretrain", TRAIN, replicas=4, priority="low"), Admission.NATIVE)
    lab.wait_snapshot(lambda s: s["pretrain"].fully_running, "training fills the cluster")
    lab.submit(
        TrainingJob("infer", INFER, replicas=16, gpus_per_replica=1, priority="low"),
        Admission.NATIVE,
    )
    s = lab.wait_snapshot(lambda s: s["infer"].pending == 16, "inference pods created")
    time.sleep(3)  # give kube-scheduler time to try (and fail)
    s = lab.snapshot()
    n.show(s)
    check(s["infer"].running == 0, "without queues the busy training keeps every GPU")
    n.point(
        "推理 16 个 Pod 全部 Pending：原生 K8s 只有'先到先得'，训练不结束就不还卡，线上开始报错。"
    )

    n.step(
        "惨剧 B：给推理加上原生 PriorityClass（miniai-pod-high），让 kube-scheduler 按 Pod 抢占。"
    )
    lab.delete("infer", INFER)
    lab.submit(
        TrainingJob("infer-hp", INFER, replicas=16, gpus_per_replica=1, priority="high"),
        Admission.NATIVE,
    )
    s = lab.wait_snapshot(
        lambda s: s["infer-hp"].fully_running and s["pretrain"].running < 4,
        "inference preempts single training pods",
    )
    n.show(s)
    pre = s["pretrain"]
    idle = sum(s.node_free.values())
    check(not pre.fully_running, "pod-level preemption breaks the training gang")
    check(s.wasted_gpus + idle > 0, "and GPUs end up doing nothing")
    killed = pre.replicas - pre.running
    if pre.partial:
        tail = f"剩下 {pre.running} 个 rank 占着 {s.wasted_gpus} 张卡等永远回不来的同伴"
    else:
        tail = "4 个 rank 全军覆没（推理 Pod 落在 4 台机器上，每台各抢一次）"
    n.point(
        f"推理是上来了，但 kube-scheduler 按 Pod 挑牺牲者，看不见'作业'：杀了 {killed} 个 rank，{tail}；"
        f"推理只要 16 卡，现在却有 {idle} 张卡闲着。训练整段白跑，卡白烧。"
    )

    lab.reset()
    n.step(
        "救场（Kueue）：夜里训练团队提交两个 2x8 低优先级作业。pretrain-a 用自己保底的 16 卡，"
        "pretrain-b 借推理团队闲着的 16 卡。"
    )
    for name in ("pretrain-a", "pretrain-b"):
        lab.submit(TrainingJob(name, TRAIN, replicas=2, priority="low"))
        lab.wait_snapshot(_running(name), f"{name} admitted")
    s = lab.snapshot()
    n.show(s)
    check(s.tenant_gpus(TRAIN) == 32, "training borrows the idle inference quota")
    n.point("账本：训练用 32 卡 = 自己 16 + 借推理 16。静态 ResourceQuota 只有天花板，借不出去。")

    n.step(
        "09:00 推理团队要回保底：16 个单卡推理 Pod 作为一个 Workload 提交（WorkloadPriorityClass high）。"
    )
    lab.submit(TrainingJob("infer", INFER, replicas=16, gpus_per_replica=1, priority="high"))
    s = lab.wait_snapshot(
        lambda s: s["infer"].fully_running and s.tenant_gpus(TRAIN) == 16, "inference reclaims"
    )
    n.show(s)
    victims = [j for j in s.jobs.values() if j.tenant == TRAIN and j.preempted]
    check(len(victims) == 1, f"exactly one borrowed training job is reclaimed, got {victims}")
    victim = victims[0]
    check(victim.running == 0, "the reclaimed job is suspended as a whole")
    check(s.wasted_gpus == 0, "no half-alive gang after reclaim")
    n.point(
        f"Kueue 只收回借出去的那一个作业：{victim.name} 两个 rank 一起挂起（suspend: true，"
        f"原因 {victim.preempted}），回到队列；保底内的训练不受影响，没有半死不活的作业。"
        "真实训练在收到 SIGTERM 时存 checkpoint。"
    )

    n.step("晚上推理缩容，16 卡还回池子。")
    lab.complete("infer", INFER)
    s = lab.wait_snapshot(
        lambda s: s[victim.name].fully_running and s.tenant_gpus(TRAIN) == 32,
        "training borrows again",
    )
    n.show(s)
    n.point(f"{victim.name} 自动重新准入，从 checkpoint 续训。白天还、晚上借，这就是潮汐。")


@scenario(
    "fragmentation",
    1,
    "12:00 碎片：打散（LeastAllocated）让每台机器都缺卡，装箱（MostAllocated）留出整机",
    "集群明明空着 24 张卡，为什么一个 8 卡单机训练调度不上？",
)
def fragmentation(lab: Lab, n: Narrator) -> None:
    def round_(scheduler: str) -> Snapshot:
        lab.submit(
            TrainingJob(
                "infer-noon", INFER, replicas=8, gpus_per_replica=1, scheduler_name=scheduler
            ),
            Admission.NATIVE,
        )
        lab.wait_snapshot(lambda s: s["infer-noon"].fully_running, "8 inference pods running")
        lab.submit(
            TrainingJob("finetune", TRAIN, replicas=1, scheduler_name=scheduler), Admission.NATIVE
        )
        time.sleep(3)
        return lab.snapshot()

    n.step("中午推理只用 8 张卡（8 个单卡 Pod），然后来一个 1x8 单机微调。32 卡里空着 24 卡。")
    n.step(
        "惨剧：LeastAllocated（K8s 默认打分，雨露均沾）。演示用调度器 profile miniai-spread 把它作用在 GPU 上，"
        "默认 profile 只按 CPU/内存打分，GPU 的落点近乎随机。"
    )
    s = round_(SPREAD)
    n.show(s)
    check(max(s.node_free.values()) < 8, "spread leaves no whole node")
    check(sum(s.node_free.values()) >= 16, "while plenty of GPUs are free")
    check(s["finetune"].running == 0, "the 8-GPU job cannot be placed")
    n.point(
        f"每台机器都被用掉一点，最大空闲只有 {max(s.node_free.values())} 卡；"
        f"空着 {sum(s.node_free.values())} 张卡，8 卡单机训练却 Pending。"
    )

    lab.reset()
    n.step(
        "救场：同样的负载交给 miniai-scheduler（NodeResourcesFit=MostAllocated + 自写 GangTopology 打分插件）。"
    )
    s = round_(PACK)
    n.show(s)
    check(s["finetune"].fully_running, "packing keeps whole nodes for the 8-GPU job")
    used = [node for node, free in s.node_free.items() if free < 8]
    n.point(
        f"8 个推理 Pod 被塞进同一台机器，其余整机留给训练：微调直接跑起来（现在用掉的机器 {len(used)} 台）。"
        "代价：单机故障时推理一起受影响，所以线上推理还要配 PodDisruptionBudget/多副本跨机。"
    )


@scenario(
    "fragmentation-sim",
    1,
    "12:00 碎片（离线，原尺寸）：10 台 8 卡机，10 个单卡推理之后放一个 8 卡训练",
    "Best-fit 和 Worst-fit 在你的平台调度器里差多少？",
    cluster=False,
)
def fragmentation_sim(_: None, n: Narrator) -> None:
    n.step(
        "用平台自己的调度器（miniai.core.Scheduler）回放原尺寸：10 台 x 8 卡 = 80 卡。"
        "推理用 10 张单卡（不是 8 张：只撒 8 台的话还剩 2 台整机，训练照样放得下）。"
    )
    rows = []
    result: dict[str, tuple[int, str]] = {}
    for placement in (WorstFit(), BestFit()):
        sched = Scheduler(
            [Node(f"n{i:02d}", 8) for i in range(10)], placement=placement, clock=lambda: 0.0
        )
        for i in range(10):
            sched.submit(f"infer-{i}", f"infer-{i}", 1)
        free = [8 - len(u.allocations) for u in sched.usage()]
        whole = sum(f == 8 for f in free)
        sched.submit("train", "train", 8)
        status = str(sched.get("train").status)
        rows.append(
            f"{placement.name:<10} free per node {free}  "
            f"idle {sum(free)}  whole nodes {whole}  8-GPU train: {status}"
        )
        result[placement.name] = (whole, status)
    n.show("\n".join(rows))
    check(result["worst-fit"][1] == "QUEUED", "spread starves the 8-GPU job")
    check(result["best-fit"][1] == "RUNNING", "packing places it at once")
    n.point(
        "worst-fit（≈ LeastAllocated）把 10 个推理撒在 10 台机器上，每台'用 1 剩 7'："
        "空 70 卡，8 卡训练排队；"
        f"best-fit（≈ MostAllocated）塞满一台再用下一台（8+2），留出 {result['best-fit'][0]} 台整机，训练立刻放下。"
    )


# ------------------------------------------------------------------- helpers
def run(name: str, lab: Lab | None, narrator: Narrator | None = None) -> None:
    sc = REGISTRY[name]
    if not sc.cluster:
        sc.run(None, narrator or Silent())
        return
    if lab is None:
        raise ValueError(f"scenario {name} needs a cluster")
    lab.reset()
    clear_faults(lab)
    try:
        sc.run(lab, narrator or Silent())
    finally:
        lab.reset()
        clear_faults(lab)
