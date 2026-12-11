---
status: accepted
date: 2026-12-05
---

# Kubernetes 接入：任务即 Job；三种排队实现（原生 / Kueue / 平台自调度）可切换；KWOK 模拟 GPU 节点

## 背景与问题

题目任务四要求说明如何把平台接入真实的 K8s GPU 集群。项目选了方向 C 深入，所以这部分**不只写文档，而是真的接上**，
同时要能在没有 GPU、没有云资源的普通开发机上复现。需要回答四个问题：

1. 本地怎么得到一个"有 GPU"的 K8s 集群？
2. 平台任务映射成哪种 K8s 对象？
3. 排队和放置由谁负责：平台、kube-scheduler，还是专门的批调度器？
4. 平台如何得知任务的真实状态？

## 决策驱动因素

- 尽量复用 K8s 社区标准组件，而不是自造轮子；
- 面试官一条命令就能复现，也能在 CI 里自动验证；
- 题目原有的 6 个场景在 K8s 模式下必须同样成立；
- 能讲清楚平台调度和 kube-scheduler 的分工。

## 1. 本地 GPU 集群

| 方案 | 原理 | 优点 | 缺点 |
|---|---|---|---|
| kind + 手动 patch 节点 `nvidia.com/gpu` | 真实 kubelet，给 Node status 写入扩展资源 | 最接近真实集群 | 只能有一个真实节点（或多个 docker 节点，较重）；patch 会被 kubelet 覆盖 |
| kind + [NVIDIA/run:ai fake-gpu-operator](https://github.com/run-ai/fake-gpu-operator) | 模拟 device plugin，甚至模拟 DCGM 指标 | 连设备插件和监控都能模拟 | 需要真实 kubelet 和 Helm，组件多 |
| **[KWOK](https://kwok.sigs.k8s.io/)**（Kubernetes WithOut Kubelet，kubernetes-sigs） | 真实的 apiserver / scheduler / controller-manager，只模拟 kubelet；节点规格和 Pod 生命周期用 `Stage` 描述 | 可以精确造出 node-a(4)、node-b(2)；极轻（单机能模拟几千个节点）；Pod 的完成时机可以编程 | 容器不会真的运行（本项目本来就不要求） |
| minikube / k3d | 本地真实集群 | 常见 | 同样没有 GPU |

**决定：KWOK 作为假 GPU 节点，提供两种拓扑。**

- `make cluster-up`：**kind（1 个真实节点，运行 Kueue 和平台本身）+ KWOK 控制器（2 个假 GPU 节点）**。这是 CI 和推荐的本地方式。
- `make cluster-up-kwok`：`kwokctl --runtime binary`，整个控制面以本地进程运行，**不需要 Docker**；Kueue 从源码编译后作为本地进程运行（`deploy/cluster/kueue-local.sh`）。

Pod 生命周期用 `deploy/cluster/kwok-stages.yaml` 描述。它基于 KWOK 官方的 `stage-fast.yaml`，
只把"Job 的 Pod 立刻完成"这个 Stage 换成了两个平台自定义的 Stage：

- Pod 带注解 `miniai.io/complete=true` 时变为 Succeeded，对应页面上的"完成"按钮；
- Pod 带注解 `miniai.io/duration` 时，到时间后变为 Succeeded，对应"模拟时长"。

这样"模拟执行器"就从平台进程挪进了集群：完成事件由集群产生，平台只负责观察。这和真实情况一致。

## 2. 任务映射成什么对象

| 方案 | 取舍 |
|---|---|
| 裸 Pod | 没有重试、完成跟踪和 `suspend`，排队器无法挂起它 |
| **batch/v1 Job** | 标准批处理对象：`backoffLimit`、完成条件、`ttlSecondsAfterFinished`，最关键的是 **`spec.suspend`**，Kueue 等所有 K8s 批队列都靠它挂起和放行作业 |
| JobSet / Kubeflow TrainJob(PyTorchJob) / RayJob | 多机分布式训练才需要（gang 调度、多角色）。本题任务不跨节点，用不上；平台扩展到多机训练时再引入 |

**决定：一个任务 = 一个 Job**（单 Pod，`restartPolicy: Never`，`backoffLimit: 0`）。GPU 用扩展资源 `nvidia.com/gpu`
写在 `limits` 里（扩展资源要求 requests 等于 limits，只写 limits 即可）。平台的元数据（显示名、优先级、提交序号）
放在 label 和 annotation 里，**K8s 本身就是这个模式下的数据库**，平台进程无状态，重启后重新 list 一遍就恢复了。

生成逻辑在 `backend/src/miniai/k8s/job.py::build_job`（Kueue 相关字段在 `kueue.py`），是纯函数，有单元测试（`backend/tests/step2_job/`、`step4_kueue/`）。

## 3. 排队和放置由谁负责：三种实现

`MINIAI_K8S_MODE=native|kueue|platform`，三种实现都跑同一套端到端测试（`tests/e2e/test_k8s_modes.py`，覆盖题目的 6 个场景）：

| | native | kueue | **platform（默认）** |
|---|---|---|---|
| Job 创建时 | 直接运行 | `suspend: true` + `kueue.x-k8s.io/queue-name` | `suspend: true` |
| 谁决定"现在能不能跑" | 没有人：Pod 直接进入 kube-scheduler 的队列，Pending | **Kueue**：按 ClusterQueue 的 GPU 配额准入 | **平台的调度核心**（ADR-0003 的 Best Fit + BackfillReserve） |
| 谁决定放在哪个节点 | kube-scheduler | Kueue TAS 选拓扑域 + kube-scheduler 绑定 | 平台通过注入 `nodeSelector: kubernetes.io/hostname` 指定，kube-scheduler 只负责绑定和校验 |
| 排队原因从哪里来 | Pod 的 `PodScheduled=False` 消息，例如 *0/2 nodes are available: 2 Insufficient nvidia.com/gpu* | Workload 的 `QuotaReserved=False` 消息 | 平台调度器自己的原因（含"节点被预留"） |
| 公平性和顺序 | 没有：Pending Pod 按优先级和退避时间重试，不保证 FIFO，大任务可能饿死 | StrictFIFO / BestEffortFIFO、配额、借用、抢占、公平共享 | 和模拟模式完全一致，包括防饿死的预留 |
| 额外组件 | 无 | Kueue | 无 |

**为什么三种都做**：它们代表业界三种真实的做法，取舍不同：

- **native** 是基线，也是最常见的"平台把 YAML 往集群一丢"的做法。它的问题是没有真正的队列：kube-scheduler 只是不停地重试 Pending Pod，
  没有配额，没有 FIFO，**更不知道"等待"和"永远调度不上"的区别**。
- **kueue** 是 Kubernetes SIG-Scheduling 官方的批作业排队方案，复用价值最高，GKE、OpenShift AI 等都在用。
  这里有一个容易踩的坑：**Kueue 的配额是集群级的**。node-a 剩 1 卡、node-b 剩 2 卡时，3 卡任务在配额上是够的，
  但没有任何一个节点放得下，准入以后 Pod 会一直 Pending。我们用 Kueue 的 **Topology-Aware Scheduling**
  （`kueue.x-k8s.io/podset-required-topology: kubernetes.io/hostname`）让 Kueue 只在单个节点放得下时才准入，
  已经实测：任务会以 *"all pods must fit in a single kubernetes.io/hostname topology domain"* 的原因保持排队。
- **platform** 展示的是"自研调度器怎么和 K8s 协作"：**复用 Kueue 的机制（suspend + 修改调度约束），换成自己的策略**。
  K8s 1.27 起，从未运行过的 suspended Job 可以修改 Pod 模板里的 `nodeSelector`，Kueue 正是这样注入 ResourceFlavor 的。
  平台还实现了 kube-scheduler 的 **assume 缓存**：放行一个 Job 后，在 informer 观察到变化之前，就先把这几张卡算作已占用，
  防止下一轮调度把同一批卡重复分配出去。

**为什么默认 platform**：它让模拟模式里的调度策略（以及为此写的测试和 ADR）在真实集群上原样生效，便于对比。
生产环境里如果团队没有特殊的策略需求，**更推荐 Kueue**：功能完整（配额、借用、抢占、公平共享、多集群 MultiKueue），而且由社区维护。

**取消任务怎么实现**（对三种模式统一）：

- 尚未准入（suspended）：打上 `miniai.io/canceled-at` 注解，并去掉 Kueue 的 queue-name，让它永远保持挂起，作为记录留存；
- 已准入（Running 或 Pending）：设置 `activeDeadlineSeconds: 1`，由 Job 控制器终止 Pod，Job 变为 Failed/DeadlineExceeded。
  Kueue 和平台都能识别为"已结束，释放配额"。之所以不直接删除 Job，是为了保留任务记录，也不和 Kueue 争抢 `suspend` 字段。

## 4. 如何获取真实状态

| 方案 | 取舍 |
|---|---|
| 定时 LIST | 简单，但 LIST 是 apiserver 上最贵的请求，规模一大就压垮 apiserver |
| **Informer（LIST 一次 + WATCH 增量 + 本地缓存）** | 所有 K8s 控制器的标准做法（client-go 的 Reflector/Store） |
| Kubernetes Events | 只适合辅助排查，不保证送达，不能作为状态来源 |

**决定**：`backend/src/miniai/k8s/informer.py` 用官方 Python 客户端实现了一个最小 informer，
对 Job、Pod、Node（Kueue 模式下还有 Workload）各维护一份缓存：先 LIST 并记下 `resourceVersion`，再从这个版本开始 WATCH；
收到 410 Gone（版本已被压缩）就重新 LIST；断线后指数退避重连。状态映射是纯函数 `task_from_job`：

| K8s 观察到的状态 | 平台状态 |
|---|---|
| 带 `miniai.io/canceled-at` 注解 | CANCELED |
| Job 条件 `Complete=True` | COMPLETED |
| Job 条件 `Failed=True` | FAILED（K8s 模式新增，任务自身失败） |
| Pod 已绑定节点且仍在运行 | RUNNING |
| Job 处于 suspended | QUEUED（原因来自 Kueue 或平台调度器） |
| Pod 未绑定 | QUEUED（原因来自 kube-scheduler 的 PodScheduled 消息） |

写操作之后会短暂等待 informer 反映自己的写入（read-your-writes），避免页面刚点完就看到旧状态。

## Python 客户端的选择

官方 `kubernetes` 客户端、`kr8s`、`lightkube` 三者中选 **官方客户端**：文档最多，watch / resourceVersion 语义和 client-go 一一对应，
方便讲清楚 informer 原理。kr8s 的 API 更友好，但抽象掉了这些细节。

## 后果

- 好处：题目的 6 个场景在真实 apiserver 上、三种模式下全部自动化验证；三种排队方案可以直接对比；平台进程无状态。
- 代价：K8s 不向 API 暴露 Pod 实际拿到的是哪几张物理卡（由 device plugin 决定，节点上的 kubelet PodResources API 才能查到），
  所以 K8s 模式下页面上的卡号只是按顺序编号的展示用值；native 模式不支持平台优先级（需要映射到 PriorityClass）。
- 何时推翻：需要多机分布式训练时，把 Job 换成 JobSet 或 Kubeflow TrainJob，并由 Kueue 做 gang 准入；
  需要真实的完成信号时，删掉 KWOK 的完成 Stage，由工作负载自己退出。

## 参考

- KWOK: https://kwok.sigs.k8s.io/ （Stage 配置: https://kwok.sigs.k8s.io/docs/user/stages-configuration/ ）
- Kueue: https://kueue.sigs.k8s.io/ （TAS: https://kueue.sigs.k8s.io/docs/concepts/topology_aware_scheduling/ ）
- Job suspend 与可变调度约束: https://kubernetes.io/docs/concepts/workloads/controllers/job/#mutable-scheduling-directives
- 扩展资源与 device plugin: https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/
- client-go informer 机制: https://pkg.go.dev/k8s.io/client-go/tools/cache
