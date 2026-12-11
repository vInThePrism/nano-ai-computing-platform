---
status: accepted
date: 2026-12-09
---

# 硬件拓扑透传：节点间用 Kueue TAS（block / rack / host），节点内用拓扑感知选卡，设备级约束用 DRA

## 背景与问题

`nvidia.com/gpu: 4` 只是一个整数。物理世界不是：

- **节点之间**：同机柜走 ToR 交换机，跨机柜走 spine，AllReduce 的带宽和延迟差很多；
- **节点之内**：NVLink 桥接对、同一 PCIe 交换机（PIX）、跨 CPU socket（SYS），带宽差一个数量级；
  在 HGX 全 NVSwitch 机型上卡间都是 NVLink，但 NUMA 和"GPU 与哪张 RDMA 网卡在同一个 PCIe Root 下"仍然决定 GPUDirect RDMA 能否不绕 CPU。

原生链路里，kube-scheduler 只数整数；选哪几张卡发生在 Pod 已经绑定到节点之后（kubelet 调 device plugin 的
`GetPreferredAllocation`，配合 Topology Manager），节点选错了就救不回来。

## 决策驱动因素

- 训练作业的通信效率在"被调度进集群的那一刻"就决定了；
- 尽量用 K8s / Kueue 社区已有的机制，而不是给 kube-scheduler 打补丁；
- 每一层都要有能跑的演示和可量化的结果。

## 候选方案与决定

| 层次 | 方案 | 选择 |
|---|---|---|
| 节点间 | A. PodAffinity（同 rack 标签） | 只能逐 Pod 表达，Gang 的第一个 Pod 落下后其余 Pod 才受约束，可能卡死 |
| | **B. Kueue Topology-Aware Scheduling** | **选用**：Topology 对象定义 block → rack → hostname 层级；作业注解 `podset-required-topology` / `preferred` ；Kueue 在准入时为整组选好拓扑域，再通过调度门（scheduling gate）+ nodeSelector 交给 kube-scheduler |
| | C. Volcano network-topology-aware | 同样可行，但要换调度器（见 ADR-0009） |
| 节点内选卡 | A. 按序号取前 k 张（count-only） | 对照组 |
| | **B. 拓扑感知选卡（core/gputopo.py）** | **选用**：按 `nvidia-smi topo -m` 的链路等级给候选组合打分（NV > PIX > PHB > NODE > SYS，再加同 NUMA / 同 PCIe 交换机的小奖励），平分时选"剩下的卡还能配成好对"的方案。等价于 NVIDIA device plugin 的 GetPreferredAllocation（go-gpuallocator）|
| | C. kubelet Topology Manager `single-numa-node` | 只管 NUMA，不懂 NVLink；而且是事后拒绝（Pod 落到节点后 Admit 失败）|
| 设备级约束 | A. device plugin + Topology Manager | 亡羊补牢：调度器选节点时看不到设备 |
| | **B. DRA（resource.k8s.io/v1，K8s 1.34 GA）** | **选用**：驱动通过 ResourceSlice 上报每个设备的属性（pcieRoot、NUMA、NVLink 域、UUID）；ResourceClaim 用 CEL 选设备，用 `matchAttribute` 约束"这几张 GPU 和这张 RDMA 网卡必须在同一个 PCIe Root 下"；kube-scheduler 选节点和选设备是同一步 |

## 证据（都在 CI 里跑）

- 场景 `topology`：制造碎片后，`preferred` 的作业跨机柜放下；`required` 的作业在总空闲卡足够时仍然排队，
  Kueue 给出原因 `topology "datacenter" allows to fit only 1 out of 2 pod(s)`；腾出一个机柜后两个 worker 同落 rack-2。
- 场景 `nvlink`（纯离线回放，同一份 400 个作业的负载只换选卡算法）：PCIe + NVLink 桥接机型上，2 卡作业拿到 NVLink 对的比例 **64% → 91%**，
  跨 CPU socket 的多卡作业 **29% → 10%**；HGX 上 NVLink 比例两者都是 100%，跨 socket 29% → 12%。
  Hypothesis 属性测试证明拓扑感知结果永不劣于按序号选，且在所有 k 张卡组合里得分最优。
- 场景 `dra`：r1-n1 空 4 张卡但分散在 4 个 PCIe Root 下，r2-n2 只空 2 张但在同一个 Root 下；要"2 GPU + 1 RDMA 网卡同 Root"的 claim
  落在 r2-n2（GPU 6、7 + nic-6）；第二个同样的 claim 不会被凑合放在 r1-n1 上，而是 Pending 并给出 `cannot allocate all claims`。

### 后果

- 好处：节点间、节点内、设备级三层都把硬件结构透传给了调度决策，而且每层都有可解释的拒绝原因。
- 代价：
  - TAS 要求节点有准确的拓扑标签（云厂商或 NVIDIA 的拓扑标注工具提供），标签错了调度就错；
  - DRA 和 `nvidia.com/gpu` 两套记账不能同时管同一批卡；Kueue 对 DRA 的配额核算目前仍是 alpha。
    实验室为了演示两种方式共用节点，DRA 场景只用 claim，不和计数型场景同时运行（模拟上的简化，见 `deploy/cluster/lab/dra.yaml`）；
  - 机内选卡在 K8s 里本应由 device plugin / DRA 驱动完成，`core/gputopo.py` 用于平台自调度模式和量化对比。
- 什么时候推翻：当 NVIDIA DRA driver 在集群里稳定后，平台模式的选卡应直接改为生成 ResourceClaim，由调度器统一决策。

## 网络与隔离（讲解为主，未在实验室运行）

- RDMA：Multus 给训练 Pod 挂第二张网卡，SR-IOV device plugin（或 DRA 网卡驱动）分配 VF；调度时把 GPU 和网卡绑在同一 PCIe 交换机下，
  就是上面 `matchAttribute: resource.kubernetes.io/pcieRoot` 的含义。
- eBPF：Cilium 替代 kube-proxy 和 iptables，适合大规模 Service 与多租户 NetworkPolicy；训练的数据面仍走 RDMA，不经过内核协议栈。
- 强隔离：多租户运行不可信代码时用 Kata（RuntimeClass `kata-qemu`），GPU 需要 VFIO 直通，代价是启动延迟和直通带来的拓扑信息丢失
  （VM 里看到的 PCIe 拓扑是虚拟的，NCCL 可能选错路径）。`TrainingJob.runtime_class` 字段已经预留。

## 参考

- [Kueue Topology-Aware Scheduling](https://kueue.sigs.k8s.io/docs/concepts/topology_aware_scheduling/)
- [Dynamic Resource Allocation](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/)、
  [NVIDIA DRA driver for GPUs](https://github.com/NVIDIA/k8s-dra-driver-gpu)
- [NVIDIA go-gpuallocator](https://github.com/NVIDIA/go-gpuallocator)、[kubelet Topology Manager](https://kubernetes.io/docs/tasks/administer-cluster/topology-manager/)
