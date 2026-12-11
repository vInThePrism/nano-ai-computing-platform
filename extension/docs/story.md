# 一家 AI 公司的一天：五场事故，五类中间件（面试讲稿）

> 路径约定：本文中的 `deploy/`、`backend/`、`scheduler/`、`sdk/`、`controllers/` 都相对于 `extension/` 目录；以 `../` 开头的指主线仓库根目录。命令在 `extension/` 下执行（或在根目录用 `make -C extension ...`）。

> 主线：**训推混部 + 潮汐调度**。白天抢推理、晚上跑训练，原生 Kubernetes 会接连出五场烧钱的事故；
> 每一个中间件，本质上都是为了堵住其中一场。
>
> 每一场都按同一个节奏讲：**真实场景 → 不加中间件的惨剧（现场跑）→ 谁来救场、怎么 work（现场跑）→ 仓库里对应的代码**。
> 跑不了的（MIG、RDMA 带宽、真 DCGM）如实说是讲解或模拟。

## 现场怎么跑

```bash
make cluster-up-lite          # 不要 Docker：KWOK 假节点 + 本地进程 Kueue / miniai-scheduler（约 5–10 分钟，面试前起好）
make story                    # 序章 + 五场 + 收尾，全程约 70 秒
make story PAUSE=1            # 每一步停下来等回车，边讲边按（推荐面试时用）
make story ACT=0900           # 只跑一场：0900 / 1200 / 2300 / 0200 / 0400
make story DEEP=1             # 每场再加追问场景（原生抢占对照、Gang 放在哪一层、机柜装箱插件、MultiKueue）
make story OFFLINE=1          # 集群没起来时的兜底：只跑离线回放（碎片原尺寸、NVLink 选卡），其余打印讲解
```

所有场景同时也是 CI 的测试（`make e2e`）：演示能跑完，就是断言在真实的 API Server + Kueue 上成立了。

实验室规模：你的原话是 10 台 8 卡 = 80 卡；实验室按比例缩小为 **4 台 8×H800 = 32 卡，2 个机柜**。
`research` 队列扮演**训练团队**，`quant` 队列扮演**推理团队**，各保底 16 卡，在同一个 Cohort 里。
碎片那一场另外用平台自己的调度器按原尺寸（10×8）离线回放。

| 时间 | 事故 | 救场的中间件 | `make story` 跑的场景 | 状态 |
|---|---|---|---|---|
| 序章 | K8s 只认"节点上的整数卡" | 向上 Kueue 共享池 / 向下 DRA | 现场读 Node、ClusterQueue、ResourceSlice | ✅ 真跑 |
| 09:00 | 潮汐冲突 | Kueue Cohort + reclaim + WorkloadPriorityClass | `tide`（新） | ✅ 真跑 |
| 12:00 | 碎片灾难 | Score 插件 MostAllocated 装箱；MIG/MPS 切分 | `fragmentation-sim`（新，离线原尺寸）、`fragmentation`（新） | ✅ 装箱真跑；📖 MIG 讲解 |
| 23:00 | Gang 死锁 | Kueue 整作业准入（/ Coscheduling、Volcano） | `gang`（复用） | ✅ 真跑 |
| 02:00 | 拓扑盲区 | Kueue TAS + DRA + Multus/SR-IOV/RDMA | `topology`、`nvlink`、`dra`（复用） | ✅ TAS/DRA 真跑；🧪 NVLink 离线回放；📖 RDMA 讲解 |
| 04:00 | 弹性与黑盒 | ProvisioningRequest；DCGM + OTel + 事件 | `elastic`、`gpu-fault`、`why-queued`（复用） | 🧪 云厂商和 DCGM 是模拟，Kueue 一侧真跑 |

✅ 真跑：真实的 kube-apiserver / kube-scheduler / Kueue 在做决定，只有 kubelet 是 KWOK 假的。
🧪 模拟：决策逻辑是真的，但输入（云库存、GPU 指标、负载回放）是造的。📖 讲解：本环境跑不了，只讲原理和代价。

---

## 序章：K8s 原生的粒度是什么

**怎么讲**

> 物理上，卡确实插在一台台服务器里。但在 K8s 原生眼里，它只是一张死板的台账："A 机器 `nvidia.com/gpu: 8`，B 机器 8"。
> 这个数字是 NVIDIA device plugin 通过 kubelet 上报的扩展资源，调度器只会做整数加减：
> 它不知道这些卡该归谁用，也不知道卡和卡之间怎么连。
>
> 中间件对这张台账做了两层封装：
> - **向上封成共享算力池**：Kueue 的 ClusterQueue 和 Cohort 打破单台机器的边界，把全集群的卡封成"推理保底池"和"训练弹性池"，按潮汐互相借还。
> - **向下拆开黑盒**：DRA 让节点把"8"拆成 8 个带属性的设备（PCIe Root、NUMA、NVLink 域、UUID），MIG 再把一张卡切成几份。

**现场**：`make story` 一开头就从 API Server 读出同一批卡的三种视角：

```
① K8s 原生台账（Node.status.allocatable）：
    h800-r1-n1   nvidia.com/gpu: 8    (rack-1)   ……共 32 卡
② 向上封成共享池（Kueue ClusterQueue / Cohort）：
    ClusterQueue research （训练团队） cohort=lab  保底 16  最多再借 16
    ClusterQueue quant    （推理团队） cohort=lab  保底 16  最多再借 16
③ 向下拆开看细节（DRA ResourceSlice）：
    gpu-0  pcieRoot=pci0000:15  numa=0  nvlink=nvswitch-0  GPU-h800-r1-n1-0
```

**仓库对应**：`deploy/cluster/lab/nodes.yaml`（台账）、`deploy/cluster/lab/kueue.yaml`（共享池）、`deploy/cluster/lab/dra.yaml`（设备属性）。

---

## 09:00 早高峰流量暴涨（潮汐冲突）

**真实场景**：昨晚没人用产品，训练把全集群占满。9 点用户起床，推理服务必须立刻扩到 16 卡，慢一秒用户就报错。

**不加中间件（现场跑 `tide` 前半段）**

1. 原生 K8s 没有"队列借还"：训练没跑完就死占着卡，16 个推理 Pod 全部 `Pending`，原因写着 `Insufficient nvidia.com/gpu`。
2. 给推理加原生 `PriorityClass`（Pod 级抢占）：推理是上来了，但 kube-scheduler 按 Pod 挑牺牲者，看不见"作业"。
   现场一次的结果：**4 个训练 rank 被杀了 3 个，剩下 1 个 rank 占着 8 张卡等永远回不来的同伴；推理只要 16 卡，却还有 8 张卡闲着**。
   （每次杀几个不确定，有时 4 个全杀；不确定本身就是问题。）

**谁来救场：Kueue（Cohort 共享池 + 整作业收回）（现场跑 `tide` 后半段）**

- 推理和训练各有一个账本（ClusterQueue），放进同一个 Cohort。推理有保底 16 卡；夜里推理闲着，训练可以借。
  现场：训练两个 2×8 作业用了 32 卡 = 自己 16 + 借推理 16。静态 `ResourceQuota` 只有天花板，借不出去。
- 9 点推理回来要保底，Kueue 触发**收回（reclaim）**：只收回借出去的那一个作业，整组挂起（Job `suspend: true`），
  原因 `InCohortReclamation`；保底内的训练不动，没有半死不活的作业。
- 晚上推理缩容，被挂起的训练自动重新准入，从 checkpoint 续训。白天还、晚上借，这就是潮汐。

**怎么 work（追问时讲）**

- 收回靠的是 ClusterQueue 的 `preemption.reclaimWithinCohort: Any`：只要推理在自己的保底额度内，借出去的就必须还，**与优先级无关**。
  `WorkloadPriorityClass` 管的是**同一个队列内**谁先谁后（`withinClusterQueue: LowerPriority`，见 `DEMO=priority`）。
- 挂起不是"通知程序存档"：Kueue 把 Job 设成 suspend，Job 控制器删掉所有 Pod，容器收到 SIGTERM，
  宽限期内存 checkpoint 是训练程序自己的事（或者靠周期性 checkpoint）。
- 被信号杀死的 Pod 退出码是 137，不能被当成业务失败：仓库里的 podFailurePolicy 区分 1–127（程序错误，直接失败）和 128+（被杀，重试）。

**仓库对应**：`deploy/cluster/lab/kueue.yaml`（Cohort、保底、借用上限、收回策略）、`../deploy/cluster/priorities.yaml`（WorkloadPriorityClass 和 Pod PriorityClass 两套）、
`backend/src/miniai_ext/workloads.py`（`Admission.KUEUE` 先 suspend 再交给 Kueue）、ADR-0009。追问场景：`DEMO=native-preemption`、`DEMO=priority`、`DEMO=why-queued`（被谁抢占的）。

**边界**：真实推理是 Deployment / LeaderWorkerSet + HPA/KEDA 扩容，由 Kueue 的 pod integration 按 Pod 准入；这里用 16 个单卡 Pod 的 Job 代替，配额、优先级、收回的路径一样。

---

## 12:00 推理把整机切得支离破碎（碎片灾难）

**真实场景**：中午推理只用了少量单卡，算法团队想插空跑一个 8 卡单机训练。集群大半空着，按理说绰绰有余。

**不加中间件**

- 离线原尺寸（`fragmentation-sim`，平台自己的调度器回放 10 台 × 8 卡）：
  worst-fit（≈ K8s 默认 `LeastAllocated`，雨露均沾）把 10 个单卡推理撒到 10 台机器，每台"用 1 剩 7"：**空着 70 张卡，8 卡训练排队**。
- 实验室现场（`fragmentation`）：8 个单卡推理撒到 4 台机器，每台剩 6 卡：**空着 24 张卡，8 卡训练 Pending**。

**谁来救场：Scheduler Framework 的 Score 打分（装箱）+ GPU 切分**

1. **装箱（Best Fit / `MostAllocated`）**：调度器故意把单卡推理往已经半满的机器上塞。
   离线：best-fit 塞满一台再用下一台，留出 8 台整机，训练立刻放下。
   现场：交给 `miniai-scheduler`（`NodeResourcesFit` 改成 `MostAllocated` + 自己写的 GangTopology 打分插件），8 个推理全在一台机器上，8 卡训练直接跑起来。
   这就是平台第一版调度器里就写过的 best-fit（`../backend/src/miniai/core/placement.py`），在 K8s 里换成了调度器插件。
2. **切分（MIG / MPS / vGPU）**：轻量模型用不满一张卡，就把一张物理卡切成几份。📖 本环境没有真 GPU，只讲：
   - MIG 是硬切：显存和 SM 隔离，故障隔离好；但切法固定，改切法要先清空这张卡。
   - MPS / 时间片是软共享：灵活，但没有显存隔离，一个进程 OOM 可能连累邻居。
   - 切完以后 device plugin 上报 `nvidia.com/mig-1g.10gb` 这类新资源名（或由 DRA 的可切分设备上报），调度器侧仍是"按资源名记账 + 装箱"。

**怎么 work（追问时讲）**

- K8s 默认 profile 的 `NodeResourcesFit` 只按 CPU/内存打分，根本不看 GPU；在 128 核的机器上各节点分数几乎一样，GPU Pod 的落点近乎随机。
  为了让"打散"的惨剧稳定复现，`deploy/cluster/scheduler/config.yaml` 加了一个 `miniai-spread` profile，把默认的 `LeastAllocated` 显式作用到 GPU 上。
- 代价：装箱让一台机器挂掉时影响更多推理副本，所以线上推理还要配 PodDisruptionBudget、多副本跨机；装箱的是"小推理"，不是同一个服务的全部副本。

**仓库对应**：`scheduler/pkg/gangtopology/`（Go，Score 插件）、`deploy/cluster/scheduler/config.yaml`（MostAllocated / miniai-spread 两个 profile）、
`../backend/src/miniai/core/placement.py`（BestFit / WorstFit）、ADR-0003、ADR-0012。追问场景：`DEMO=rack-packing`（Go 回放 2000 个作业：大作业放下 36 → 92）。

**讲之前改一个数字**：原稿说"10 台机器、8 个单卡推理撒在 8 台上，就凑不出整机"。其实还剩 2 台没被碰过，8 卡训练放得下。
要么说"10 个单卡推理撒在 10 台上"（离线回放就是这么跑的），要么说"8 台机器的集群"。

---

## 23:00 夜间大训练同时进场（死锁灾难）

**真实场景**：推理缩容，空出一批卡。两个多机训练同时提交，加起来超过空闲卡数。

**不加中间件（现场跑 `gang` 第一轮）**：kube-scheduler 只看单个 Pod，没有"作业"的概念。
现场：32 卡，两个 3×8 作业，一个 3/3 跑起来，另一个 1/3，**已占的 8 张卡在空转**；如果两边都是 2/3，就是互相等待的死锁：卡 100% 占满，有效算力为 0。

**谁来救场：Gang Scheduling（全有或全无）（现场跑 `gang` 第二轮）**

- Kueue 在**准入层**先算总账：Job 一提交就是 suspend，够 24 卡才把整个作业放进去；另一个作业在队列里等，**连 Pod 都不创建**，不占任何卡。
  原因写得很清楚：`insufficient unused quota for nvidia.com/gpu in flavor h800, 16 more needed`。
- 第一个作业结束，排队的作业整体放行。

**怎么 work（追问：Gang 放在哪一层？）**

- 准入层（Kueue）：不预留资源，排队的作业零占用；但只看配额和拓扑域容量，单机碎片靠 TAS 和 `waitForPodsReady` 兜底。
- 调度层（Coscheduling、Volcano、K8s 1.35 原生 Workload API）：保证每个 Pod 真的有节点，但等待期间要把机器预留着，连小任务都进不来。
- 结论是两层叠加。`make story ACT=2300 DEEP=1` 会再跑 `gang-layers`，现场对比三种实现。

**仓库对应**：`backend/src/miniai_ext/workloads.py`（`Admission.NATIVE / KUEUE / COSCHEDULING / WORKLOAD_API` 四种准入）、
`../deploy/cluster/kueue/`（`waitForPodsReady`）、ADR-0009、ADR-0012。

---

## 02:00 卡凑齐了，但训练慢得像蜗牛（物理拓扑盲区）

**真实场景**：好不容易凑齐机器，训练却比预期慢一半，GPU 利用率在 30% 徘徊。

**不加中间件**

- 跨机慢：多台机器被撒在不同机柜，梯度同步要跨好几层交换机，还走内核协议栈。
- 机内慢：K8s 只知道"这里有 4 张空卡"，随手挑了没有 NVLink 直连、还跨 CPU 的几张。

**谁来救场（三个现场场景）**

1. **Kueue TAS（`topology`）**：节点带 `block → rack → hostname` 标签。现场：两个机柜各被占一台机器，空闲 16 卡、配额也够，
   但 `required` 同机柜的 2×8 作业被**拒绝准入**，原因是"只能放下 2 个中的 1 个，所有 Pod 必须在同一个 rack"；腾出 rack-2 后两个 worker 同落 rack-2。
   对照：`preferred` 只是尽力而为，凑不齐就跨机柜放。
2. **机内选卡（`nvlink`，🧪 离线回放）**：同一份负载只换选卡算法，PCIe+NVLink 桥接机型上 2 卡作业拿到 NVLink 对的比例 **64% → 91%**，跨 CPU socket **29% → 10%**。
   但在 K8s 里，这一步发生在 Pod 已经绑定到节点之后（kubelet 调 device plugin），节点选错了救不回来。
3. **DRA（`dra`）**：调度器选节点时就看见每张卡的属性。现场：r1-n1 空着 4 张卡，但分散在 4 个 PCIe Root 下；
   "2 GPU + 1 RDMA 网卡，必须同一个 PCIe Root"的 claim 落到 r2-n2 的 GPU 6/7 + nic-6；第二个同样的 claim 宁可 Pending 也不凑合。

**RDMA（📖 讲解）**：Multus 给训练 Pod 插第二张网卡，SR-IOV 把物理网卡切成 VF 直通进容器，GPUDirect RDMA 让显存跨机直接读写、绕过 CPU 和内核协议栈。
仓库里有 Multus + SR-IOV 清单和 `TrainingJob.rdma_rails`（每条 rail 一张 VF、`IPC_LOCK`、`NCCL_IB_HCA`），由单测检查；
DRA 场景里的 `matchAttribute: resource.kubernetes.io/pcieRoot` 就是"GPU 和网卡在同一个 PCIe 交换机下"的声明式写法。KWOK 没有数据面，带宽没有测。

**仓库对应**：`deploy/cluster/lab/kueue.yaml`（Topology 对象）、`deploy/cluster/lab/dra.yaml`、`../backend/src/miniai/core/gputopo.py`、
`deploy/cluster/network/`、ADR-0010、ADR-0017。追问场景：`DEMO=rack-packing`（调度器插件侧的机柜收拢）。

---

## 04:00 去云上临时买卡，或者卡突然挂了（弹性与黑盒）

**真实场景**：夜里任务太多，临时从云上按小时租 4 台；或者训练突然卡死、推理延迟飙高，不知道是排队、网络还是某张卡出了问题。

**弹性（`elastic`）**

- 不加中间件：经典 cluster-autoscaler 按 Pending Pod 一台台买。现场：区域只剩 3 台库存，买了 3 台、跑起 3 个 rank，**第 4 个永远等不到，24 张刚买的卡在空转烧钱**。
- 救场：Kueue `ProvisioningRequest` 准入检查。先占住配额，再向 autoscaler 要"4 台，要么全给要么不给"；库存只有 3 台时**一台都不买**，Job 保持 suspend；
  库存补到 4 台后一次买齐，Kueue 才放行，4 个 rank 同时起来；结束后自动缩容。
- 代价：准入要等"买机器 + 开机"，等待期间配额被占住。

**可观测（`gpu-fault`、`why-queued`）**

- 统一身份模型：`租户 → 作业 → rank(Pod) → 节点 → GPU UUID`，DCGM 指标带的是同一套标签。
- 现场注入 XID 79（GPU 从 PCIe 总线上掉了）：健康控制器给节点打 NoExecute 污点 → rank 被驱逐、在健康节点重建（不算业务失败）→
  报告最后一行：`ROOT CAUSE: GPU-h800-r1-n1-3 on h800-r1-n1 raised XID 79 ...`。
- "我的任务为什么不跑了"：Kueue 的 Preempted 条件里只有 Workload UID，平台反查成 `preempted by quant/alpha-sweep`；
  同一份时间点导出成 OpenTelemetry trace，Pod span 带节点和 GPU UUID，从 trace 里慢的 rank 直接跳到那几张卡的曲线。

**仓库对应**：`deploy/cluster/autoscaling/`、`backend/src/miniai_ext/lab/autoscaler.py`（FakeCloud）、`backend/src/miniai_ext/lab/observability.py`、
`backend/src/miniai_ext/lab/tracing.py`、`deploy/observability/`（告警规则 + promtool 测试）、ADR-0013、ADR-0016。追问场景：`DEMO=multikueue`（多机房一个全局队列）。

**边界**：云厂商由 FakeCloud 扮演（创建 KWOK 节点），ProvisioningRequest 协议和 Kueue 一侧是真的；GPU 指标由 FakeDcgm 生成，标签和真实 DCGM Exporter 相同；
trace 精度是秒，从对象时间戳反推。

---

## 收尾：架构其实很朴素

> 原生 K8s 只是一个"把进程塞进服务器跑起来"的通用底座。
> 今天看到的所有中间件，都在围着一件事打补丁：让几十万一张的卡在白天推理和晚上训练之间无缝切换，不碎、不锁、不被通信拖慢、出了事能定位。

| 时间 | 事故 | 补丁 | 补在哪一层 |
|---|---|---|---|
| 09:00 | 潮汐冲突 | Kueue Cohort + reclaim | 准入层：配额与借还 |
| 12:00 | 碎片 | Score 插件装箱 + MIG | 调度层打分 + 设备层切分 |
| 23:00 | 死锁 | Gang | 准入层（Kueue）或调度层（Coscheduling / Volcano） |
| 02:00 | 拓扑 | TAS + DRA + RDMA | 准入层选域 + 调度层选设备 + 网络层 |
| 04:00 | 弹性与黑盒 | ProvisioningRequest + DCGM/OTel | 准入层联动扩容 + 统一身份的可观测 |

## 讲之前校准的几处说法

这几处不改也能讲，但面试官追问时最好说得准：

1. **收回和优先级是两回事**：9 点推理要回卡，靠的是 Cohort 的 `reclaimWithinCohort`（保底额度内借出去的必须还），不需要推理优先级更高；
   `WorkloadPriorityClass` 决定同一个队列内谁抢谁。
2. **"通知训练程序存档"**：Kueue 只负责 suspend，Pod 被删时进程收到 SIGTERM，存 checkpoint 是训练程序（或周期性 checkpoint）的责任。
3. **12:00 的数字**：10 台机器上撒 8 个单卡推理，还剩 2 台整机，见上面碎片一节。
4. **Kueue 的 Gang 是配额级的全有或全无**：它保证"配额够才放行"，不保证每个 Pod 都真的有节点，要配 TAS 或 `waitForPodsReady`。
5. **DRA 能看到 NVLink 的前提**：驱动要把这些属性发布到 ResourceSlice（NVIDIA DRA driver 负责）；本仓库的 ResourceSlice 是静态写入的。

## 需要的话可以接着展开的

- 这个故事和平台第一版的关系：第一版（FastAPI + 可插拔资源管理器 + best-fit）是"单租户、整数卡"的调度器；
  这五场事故对应的就是把它搬进 K8s 后要补的五块，`docs/scheduling-lab.md` 有按"三条线"组织的另一种讲法。
- 视频生成业务的落点：视频 DiT 推理更像"短的批作业"，一次要多卡，同样需要 Gang 和拓扑（这是推断，不是内部信息）。
