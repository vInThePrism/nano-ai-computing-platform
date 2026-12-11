# 调度实验室：讲解逻辑 ↔ 代码 ↔ 演示 ↔ 测试

> 路径约定：本文中的 `deploy/`、`backend/`、`scheduler/`、`sdk/`、`controllers/` 都相对于 `extension/` 目录；以 `../` 开头的指主线仓库根目录。命令在 `extension/` 下执行（或在根目录用 `make -C extension ...`）。

这份文档把"K8s 与集群调度理解到什么程度"的讲解逻辑，逐段对应到仓库里能运行、能被 CI 证明的东西。
讲的每一句话，都可以当场用一条命令跑给面试官看。

另一种讲法（按时间线）：[一家 AI 公司的一天](story.md)，`make story` 把下面的场景串成 09:00 → 04:00 的五场事故。

## 一条命令起环境

```bash
make cluster-up        # kind + KWOK 假节点 + Kueue + 实验室（需要 Docker）
make cluster-up-lite   # 不要 Docker：KWOK 二进制控制面 + 本地进程 Kueue/KubeRay/miniai-scheduler + 实验室 + 两个 MultiKueue 工作机房
make demo              # 按顺序跑全部场景（约 1 分钟）；DEMO=gang 只跑一个；PAUSE=1 每步停顿
make e2e               # 同一批场景作为测试跑（CI 也跑这个）
```

实验室（`deploy/cluster/lab/`）：

```
block-1
├── rack-1: h800-r1-n1 (8×H800)  h800-r1-n2 (8×H800)
└── rack-2: h800-r2-n1 (8×H800)  h800-r2-n2 (8×H800)        共 32 卡

Cohort "lab"
├── ClusterQueue research  保底 16，最多再借 16
└── ClusterQueue quant     保底 16，最多再借 16
```

每台机器还通过 DRA ResourceSlice 上报 8 张 GPU + 8 张 RDMA 网卡及其 PCIe Root、NUMA、UUID。

## 0. 破题：范式错配

> K8s 生来管无状态微服务：容器独立、随时可杀、只关心同质化的 CPU 和内存。
> 大模型和量化研究任务恰恰相反：强耦合、吃物理拓扑、极其昂贵的有状态批作业。

骨架（已在 PR1–PR7 完成）：自定义 Controller（GPUTask CRD）+ `suspend` 闸门 + Kueue 队列。
下面三条线是在这个骨架上补齐的部分。

## 1. 资源治理：从"防死锁"到"算力拉满"

| 讲法 | 演示 | 代码 | 证据 |
|---|---|---|---|
| 原生逐 Pod 调度：两个分布式作业并发，各占一半互等 | `DEMO=gang` 第一轮 | `k8s/workloads.py`（`Admission.NATIVE`）| 4 个 worker 跑、2 个 Pending，空转卡数 > 0；常见结果是两个作业都 2/3，即死锁 |
| Kueue 整作业准入：要么全上、要么全等 | `DEMO=gang` 第二轮 | `Admission.KUEUE`：Job 先 `suspend` | 排队的作业 0 个 Pod，空转 0 卡；释放后整体放行 |
| 静态 ResourceQuota 是死天花板，Cohort 保底 + 借用 + 收回 | `DEMO=cohort` | `deploy/cluster/lab/kueue.yaml` | research 借满 32 卡 → quant 来了，正好收回 2 个借出的作业，原因 `InCohortReclamation` → quant 结束后自动重新借 |
| 整作业级抢占 + checkpoint | `DEMO=priority` | `../deploy/cluster/priorities.yaml`（WorkloadPriorityClass）| 低优先级作业 2 个 rank 一起挂起（`InClusterQueue`），保底内的作业不受影响 |
| 弹性扩容：先确认能买齐整批机器再准入 | `DEMO=elastic` | `deploy/cluster/autoscaling/`，`lab/autoscaler.py`，ADR-0013 | 按 Pod 扩容：库存 3 台时买 3 台、3/4 rank 空转 24 卡；ProvisioningRequest：一台不买、0 个 Pod，补货后一次买齐 4 台再放行，结束后缩容 |
| 不可信代码进 Kata 虚机，虚机开销计入租户配额 | `DEMO=kata` | `deploy/cluster/runtime/`，`Lab.with_runtime_scheduling`，ADR-0017 | Kata 作业只落 rack-2，Kueue 记账多 2 CPU + 4Gi，runc 作业 0；发现 Kueue TAS 看不到 RuntimeClass 的 nodeSelector，平台提交时补上 |
| 租户网络隔离 | `deploy/cluster/network/verify.sh`（CI，kind） | `deploy/cluster/network/`，ADR-0017 | 真实数据包：同租户 OK、跨租户 BLOCKED、monitoring OK；RDMA 走 Multus + SR-IOV 第二网卡（`rdma_rails`，单测） |
| 多数据中心：一个全局队列，作业去有空位的机房 | `DEMO=multikueue` | `deploy/cluster/multikueue/`，ADR-0015 | 2x8 只能整体放进 dc-west 就派到 dc-west；两边都满时在两边同时排队，dc-east 一空出来就派过去 |
| 原生 PriorityClass 误杀单个 Pod | `DEMO=native-preemption` | 对照组 | 4 rank 作业被杀 1 个，剩 3 个占着 24 卡空等 |
| Gang 放在哪一层：调度层（Coscheduling / 1.35 原生 Workload API）vs 准入层（Kueue） | `DEMO=gang-layers` | `scheduler/`（miniai-scheduler）、`Admission.COSCHEDULING / WORKLOAD_API`，ADR-0012 | 一台机器被占时 4x8 作业 0 个绑定（3 个停在 Permit）；同时 1x4 小任务也调度不上（调度层 Gang 等待时预留资源，Kueue 不预留）；空出后 4 个一起绑定 |

测试中顺带发现并修复的真问题：被 Kueue 抢占的 Pod 以 137 退出，旧的 podFailurePolicy 会把整个作业判 Failed。
现在按 Kubeflow ExitCode 策略区分"程序错误（1–127）"和"被信号杀死（128+）"。

## 2. 打破硬件黑盒：拓扑向上透传

| 讲法 | 演示 | 代码 | 证据 |
|---|---|---|---|
| 跨节点：Block / Rack / Host 层级标签，作业收拢在同机柜 | `DEMO=topology` | Kueue `Topology` 对象 + `podset-required/preferred-topology` | preferred 跨机柜放下；required 在总空闲足够时仍拒绝，原因"只能放下 2 个中的 1 个"；腾出 rack-2 后两个 worker 同落 rack-2 |
| 单机内：`gpu: 4` 和"4 个苹果"没区别 | `DEMO=nvlink`（离线，不需要集群）| `core/gputopo.py`，`lab/sim.py` | 同一负载回放：2 卡作业拿到 NVLink 对 64% → 91%，跨 socket 29% → 10%；属性测试证明结果最优且永不劣于按序号 |
| Scheduler Framework 打分插件：同作业收拢一个机柜、柜内装箱 | `DEMO=rack-packing` | `scheduler/pkg/gangtopology`（Go） | 3x4 全进 rack-1、2x8 拿到整个 rack-2；Go 回放 2000 个作业：大作业放下 36 → 92，同机柜比例 10% → 80% |
| Device Plugin + Topology Manager 是亡羊补牢，DRA 在选节点时一步到位 | `DEMO=dra` | `deploy/cluster/lab/dra.yaml` | r1-n1 空 4 卡但分散在 4 个 PCIe Root；"2 GPU + 1 RDMA 网卡同 Root"的 claim 落到 r2-n2 的 GPU 6/7 + nic-6；第二个 claim 宁可 Pending 也不凑合 |
| Multus + SR-IOV + RDMA，GPU 与网卡同 PCIe Switch；Kata 的 VFIO 代价 | （讲解）| ADR-0010 "网络与隔离"；`TrainingJob.runtime_class` | DRA 场景的 `matchAttribute: resource.kubernetes.io/pcieRoot` 就是"GPU 和网卡同交换机"的声明式写法 |

## 3. 控制面解耦与确定性排障

| 讲法 | 演示 | 代码 | 证据 |
|---|---|---|---|
| 平台不重写框架：RayJob 和 Indexed Job 共用队列、配额、抢占 | `DEMO=rayjob` | `build_ray_job()`，`deploy/cluster/kuberay-local.sh`，ADR-0014 | head(CPU)+2x8 worker 一次准入；高优先级到来时整个 RayJob 被挂起、RayCluster 整体删除；结束后重新准入 |
| OpenAPI 生成 SDK / CLI | `sdk/python/miniai-cli/smoke.sh` | `sdk/python/`，`make sdk` | CI 检查 SDK 无漂移；生成的 SDK 抓到了一个返回非 problem+json 的路由 |
| 统一身份模型 tenant → task → pod → node → gpu_uuid | `DEMO=gpu-fault` | `lab/observability.py` | 注入 XID 79 → 污点驱逐 → rank 在健康节点重建 → 报告给出 `ROOT CAUSE: GPU-h800-r1-n1-3 ... XID 79` |
| 同一份时间点导出成 OpenTelemetry trace，Pod span 带 GPU UUID | `DEMO=why-queued` 第三步 | `lab/tracing.py`，ADR-0016 | 1 个 trace、4 个 span，全部挂在作业根 span 下，Pod span 带 node 和 8 个 GPU UUID |
| 占着卡却不干活的作业会告警（半个 Gang、NCCL 卡住） | `promtool test rules` | `deploy/observability/`，ADR-0016 | 合成序列：挂住的作业 15 分钟后触发 GpuAllocatedButIdle，忙的作业不触发；XID 79 立即告警 |
| 为什么排队、谁抢占了谁、每段多久 | `DEMO=why-queued`；CLI `miniai why` / `miniai timeline` | `diagnose()`，`timeline()` | Kueue 只给抢占者的 UID，平台解析为 `quant/alpha-sweep` |

## 三个追问，和能当场给出的证据

**追问 1：Gang 放准入层（Kueue）和调度器层（Volcano / Coscheduling）有什么区别？**
侵入性 vs. 物理碎片感知。证据：`gang` 场景里 Kueue 不创建排队作业的 Pod；但准入只看配额和拓扑域容量，
所以配置了 `waitForPodsReady`（`../deploy/cluster/kueue/config-extra.yaml`）和 TAS 兜底。详见 ADR-0009。
现在三种都能当场对比：`gang-layers` 场景里调度层 Gang（Coscheduling、1.35 原生 Workload API）保证每个 Pod 真的有节点，
但等待时把机器预留着，连 1x4 的小任务都进不来；Kueue 的排队作业不占任何资源。结论是两层叠加，详见 ADR-0012。

**追问 2：为什么不能让大任务直接触发云上买卡？**
半成品空转烧钱：4 节点任务先放行 2 个 Pod 去触发扩容，只扩出 1 台，剩下的卡全在干烧。
正解是准入与扩容联动（Kueue ProvisioningRequest + Cluster Autoscaler / Karpenter），凑齐再整体解冻。
证据：`elastic` 场景。按 Pod 扩容时库存 3 台，买了 3 台跑 3/4 个 rank，24 卡空转；原子 ProvisioningRequest 一台不买、
Job 不建 Pod，库存补到 4 台后一次买齐再放行，结束后自动缩容。详见 ADR-0013。

**追问 3：为什么不直接用原生 PriorityClass 做抢占？**
粒度错配与爆炸半径。证据：`native-preemption`（杀 1 个 rank，3 个空转）对比 `priority`（整组挂起）。
代价是已算进度丢失，必须绑定 checkpoint；另外被信号杀死的 Pod 不能被当成业务失败（上面修掉的 137 问题）。

## 建议的现场演示顺序（约 8 分钟）

1. `make demo DEMO=gang PAUSE=1` —— 死锁和整作业准入，一屏讲清范式错配；
2. `DEMO=native-preemption` 紧接 `DEMO=priority` —— 爆炸半径对比；
3. `DEMO=cohort` —— 借用和收回；`DEMO=gang-layers` —— 追问 1 的现场答案；
   `DEMO=rack-packing` —— 自己写的调度插件；
4. `DEMO=nvlink` —— 量化数字；`DEMO=dra` —— 下一代解法；
5. `DEMO=gpu-fault` —— 以 ROOT CAUSE 那一行收尾，接到 Logical MFU / Nsight 归因的经验。

## 诚实的边界

- 节点和 kubelet 是 KWOK 模拟的：Pod 会"运行"，但不真正执行，GPU 指标由 `FakeDcgm` 生成；
- GPU 到 Pod 的映射按创建顺序模拟（真实集群读 kubelet pod-resources API 或 DRA claim）；
- ResourceSlice 是静态写入的（真实集群由 NVIDIA DRA driver 和网卡 DRA 驱动发布）；DRA 场景用原生调度（Kueue 对 DRA 的配额核算仍是 alpha）；
- trace 的精度是秒：span 是从对象时间戳反推的，看不到组件内部；
- 云上扩容由 `FakeCloud` 扮演（创建 KWOK 节点），ProvisioningRequest 协议和 Kueue 一侧是真的。
- Kata 只验证了"声明 → 调度 → 配额"这一侧：KWOK 节点上没有真的起虚机，VFIO 直通和 guest 内的 NCCL 拓扑没有测；
- NetworkPolicy 只在 CI 的 kind（kindnet）上用真实数据包验证，本地 KWOK 没有数据面；Cilium 出口策略、Multus/SR-IOV 只有清单和单测。
