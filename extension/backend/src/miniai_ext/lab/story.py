"""A day at an AI company: five incidents, one middleware each (docs/story.md).

`python -m miniai_ext.lab story` walks the clock from 09:00 to 04:00. Every act
names the real situation, runs the "no middleware" disaster and then the
rescue, using the same scenarios CI asserts (miniai_ext.lab.scenarios). What the
lab cannot run (MIG, RDMA bandwidth, real DCGM) is printed as an explanation
and marked so, never faked.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from .cluster import KUEUE, Lab
from .scenarios import REGISTRY


@dataclass(frozen=True)
class Act:
    key: str
    clock: str
    title: str
    scene: str
    disaster: str
    rescue: str
    scenarios: tuple[str, ...]
    deep: tuple[str, ...] = ()
    """Follow-up scenarios, run with --deep (answers to likely follow-up questions)."""
    explain: tuple[str, ...] = field(default=())
    """Talked through, not run here; each line says why."""


OPENING = """\
物理上，卡插在一台台服务器里；K8s 原生眼里只有一张台账：'A 机器 nvidia.com/gpu: 8'。
中间件对它做了两层封装：
  向上：把整机台账封成共享池（Kueue ClusterQueue + Cohort），推理保底、训练借用，按潮汐借还；
  向下：把节点里的'8'拆开（DRA ResourceSlice、MIG 切分），看清 NVLink / PCIe / NUMA，甚至一卡多用。
下面是同一个集群的三种视角，都是现场从 API Server 读出来的。"""

CLOSING = """\
原生 K8s 是'把进程塞进服务器跑起来'的通用底座；
今天这五场事故，每个中间件堵一场：
  09:00 潮汐   Kueue Cohort + reclaim + WorkloadPriorityClass   整作业借还，不误杀单个 rank
  12:00 碎片   Scheduler Framework Score（MostAllocated）+ MIG    装箱留整机，小推理切卡
  23:00 死锁   Gang（Kueue 准入层 / Coscheduling、Volcano 调度层）  全有或全无
  02:00 拓扑   Kueue TAS + DRA + Multus/SR-IOV/RDMA               机柜内、NVLink 内、网卡同 PCIe Root
  04:00 弹性   ProvisioningRequest + DCGM/OTel 统一身份           凑齐再放行；一个 task_id 串到 GPU UUID
全都围着一件事：让几十万一张的卡在白天推理和晚上训练之间无缝切换，不碎、不锁、不被通信拖慢。"""

ACTS: tuple[Act, ...] = (
    Act(
        "0900",
        "09:00",
        "早高峰流量暴涨（潮汐冲突）",
        "夜里训练借满全集群；9 点推理要立刻扩到 16 卡，慢一秒用户报错。",
        "没有队列借还，推理 Pod 全 Pending；加原生 PriorityClass，kube-scheduler 只杀训练的个别 Pod，剩下的 rank 空转。",
        "Kueue：两个 ClusterQueue 在同一 Cohort，推理保底、训练借用；推理回来时 reclaim 整作业挂起（suspend），晚上再借回去。",
        ("tide",),
        deep=("native-preemption", "priority", "why-queued"),
        explain=(
            "📖 真实推理是 Deployment / LeaderWorkerSet + HPA/KEDA 扩容，Kueue 用 pod integration 按 Pod 准入；"
            "这里用 16 个单卡 Pod 的 Job 代替，配额、优先级、收回的路径一样。",
        ),
    ),
    Act(
        "1200",
        "12:00",
        "推理把整机切得支离破碎（碎片灾难）",
        "推理只用了少量单卡，集群大半空着，一个 8 卡单机训练想插空跑。",
        "默认打分 LeastAllocated 雨露均沾，每台机器都'用一点'，凑不出一台整机。",
        "Scheduler Framework Score：MostAllocated 装箱（平台自己的 best-fit，和自写 GangTopology 插件）；轻量推理再用 MIG/MPS 切卡。",
        ("fragmentation-sim", "fragmentation"),
        deep=("rack-packing",),
        explain=(
            "📖 MIG / MPS / vGPU 没有演示：KWOK 没有真 GPU。切分后 device plugin 上报 nvidia.com/mig-1g.10gb 这类新资源名，"
            "或由 DRA 的可切分设备上报；对调度器来说仍是'按资源名记账'，和上面的装箱逻辑一致。",
            "📖 代价：MIG 是硬切（显存、SM 隔离，故障隔离好，但切法固定、改切法要清空卡）；"
            "MPS / 时间片是软共享（灵活，但没有显存隔离，一个进程 OOM 可能连累邻居）。",
        ),
    ),
    Act(
        "2300",
        "23:00",
        "夜间大训练同时进场（死锁灾难）",
        "推理缩容后空出一批卡，两个多机训练同时提交，加起来超过空闲卡数。",
        "kube-scheduler 只看单个 Pod，两边各分一部分，互相等最后一台机器：卡占满、有效算力为 0。",
        "Gang（全有或全无）：Kueue 在准入层先算总账，够了整体放行，不够连 Pod 都不建；Coscheduling / Volcano 在调度层做同样的事。",
        ("gang",),
        deep=("gang-layers",),
    ),
    Act(
        "0200",
        "02:00",
        "卡凑齐了，但训练慢得像蜗牛（物理拓扑盲区）",
        "多机作业被随机撒在不同机柜；单机 4 卡作业拿到的卡之间没有 NVLink、还跨 CPU。",
        "梯度同步跨多层交换机、走内核协议栈；'gpu: 4' 只是个数字，挑到哪 4 张全凭运气。",
        "Kueue TAS 按 机房→机柜→机器 标签收拢；DRA 让调度器选节点时看见每张卡的 NVLink/PCIe/NUMA；RDMA 网卡透传绕过 CPU。",
        ("topology", "nvlink", "dra"),
        deep=("rack-packing",),
        explain=(
            "📖 RDMA 没测带宽：KWOK 没有数据面。仓库里有 Multus + SR-IOV 清单（deploy/cluster/network/）"
            "和 TrainingJob.rdma_rails（每条 rail 一张 VF，IPC_LOCK，NCCL_IB_HCA），由单测检查；"
            "DRA 场景里的 matchAttribute pcieRoot 就是'GPU 和网卡同一个 PCIe 交换机'的声明式写法。",
        ),
    ),
    Act(
        "0400",
        "04:00",
        "去云上临时买卡，或者卡突然挂了（弹性与黑盒）",
        "夜里任务太多想临时租 4 台；跑着跑着训练卡死，不知道是排队、网络还是某张卡过热。",
        "按 Pending Pod 一台台买：买到 3 台、第 4 台没货，3 台 24 卡干烧；出问题只能挨个组件翻日志。",
        "Kueue ProvisioningRequest 先让 Autoscaler 一次凑齐再放行；DCGM 硬件指标 + Kueue/K8s 事件 + OTel trace 用同一个身份串起来。",
        ("elastic", "gpu-fault", "why-queued"),
        deep=("multikueue",),
        explain=(
            "📖 云厂商由 FakeCloud 扮演（创建 KWOK 节点），ProvisioningRequest 协议和 Kueue 一侧是真的；"
            "GPU 指标由 FakeDcgm 生成，标签和真实 DCGM Exporter 相同。",
        ),
    ),
)

BY_KEY = {a.key: a for a in ACTS}


def check_registry() -> None:
    """Every scenario an act names must exist (tested offline)."""
    for a in ACTS:
        for name in a.scenarios + a.deep:
            if name not in REGISTRY:
                raise KeyError(f"act {a.clock} names unknown scenario {name}")


def ledger(lab: Lab) -> str:
    """Three views of the same GPUs: node ledger, Kueue pool, DRA devices."""
    lines = ["① K8s 原生台账（Node.status.allocatable）："]
    nodes = lab._items(lab.core.list_node, label_selector="miniai.io/pool=lab")
    total = 0
    for nd in sorted(nodes, key=lambda x: x["metadata"]["name"]):
        md = nd["metadata"]
        gpus = int(nd["status"]["allocatable"].get("nvidia.com/gpu", "0"))
        total += gpus
        rack = md["labels"].get("cloud.miniai.io/rack", "?")
        lines.append(f"    {md['name']:<12} nvidia.com/gpu: {gpus}    ({rack})")
    lines.append(f"    共 {total} 卡。调度器只知道这些整数，不知道谁该用、卡之间怎么连。")

    lines.append("② 向上封成共享池（Kueue ClusterQueue / Cohort）：")
    for cq in ("research", "quant"):
        obj = cast(
            dict[str, Any], lab.custom.get_cluster_custom_object(*KUEUE, "clusterqueues", cq)
        )
        role = "训练团队" if cq == "research" else "推理团队"
        for rg in obj["spec"]["resourceGroups"]:
            for fl in rg["flavors"]:
                for r in fl["resources"]:
                    if r["name"] == "nvidia.com/gpu":
                        lines.append(
                            f"    ClusterQueue {cq:<9}（{role}） cohort={obj['spec'].get('cohortName')}"
                            f"  保底 {r['nominalQuota']}  最多再借 {r.get('borrowingLimit', '∞')}"
                        )

    lines.append("③ 向下拆开看细节（DRA ResourceSlice，h800-r1-n1 的前 4 张卡）：")
    attrs = lab.device_attributes()
    shown = 0
    for (driver, pool, dev), a in sorted(attrs.items()):
        if driver == "gpu.miniai.io" and pool == "h800-r1-n1" and shown < 4:
            shown += 1
            lines.append(
                f"    {dev}  pcieRoot={a.get('resource.kubernetes.io/pcieRoot')}  "
                f"numa={a.get('numaNode')}  nvlink={a.get('nvlinkDomain')}  {a.get('uuid')}"
            )
    return "\n".join(lines)
