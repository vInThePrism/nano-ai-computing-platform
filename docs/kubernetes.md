# Kubernetes 设计说明（任务四）

题目说"不要求实际部署"。这个项目选了方向 C，所以下面每个回答**都已经实现，并在 CI 的 kind 集群里验证过**。
文中的路径都可以点开看代码。设计上的取舍见 [ADR-0006](adr/0006-kubernetes-integration.md)、[ADR-0007](../extension/docs/adr/0007-gputask-controller.md)、[ADR-0008](adr/0008-deployment-and-operations.md)。

## 总览

```mermaid
flowchart TB
  P["平台后端<br/>KubernetesResourceManager"]
  subgraph apiserver["kube-apiserver"]
    J["Job（suspend: true）"]
    W["Kueue Workload"]
    POD["Pod<br/>limits: nvidia.com/gpu"]
    N["Node<br/>allocatable: nvidia.com/gpu"]
  end
  KQ["Kueue<br/>配额 + TAS 准入"]
  JC["Job 控制器"]
  KS["kube-scheduler<br/>Filter / Score / Bind"]
  KL["kubelet + NVIDIA device plugin<br/>（本地用 KWOK 模拟）"]

  P -- "① 创建 Job" --> J
  P -- "②a platform 模式：<br/>注入 nodeSelector 并 suspend=false" --> J
  KQ -- "②b kueue 模式：准入后 suspend=false" --> J
  J -. 对应 .-> W
  JC -- "③ 创建 Pod" --> POD
  KS -- "④ 选节点并绑定" --> POD
  KL -- "⑤ 分配物理卡，运行，上报状态" --> POD
  KL -- "上报 GPU 容量" --> N
  P -- "⑥ informer：list + watch Job / Pod / Node / Workload" --> apiserver
```

## 1. 如何把模拟任务转换为 Kubernetes Pod 或 Job？

**一个平台任务对应一个 `batch/v1` Job**，Job 只有一个 Pod，不跨节点。为什么选 Job 而不是裸 Pod：

- Job 有完成语义（`Complete` / `Failed` 条件）、重试策略、`ttlSecondsAfterFinished` 自动清理；
- 最关键的是 **`spec.suspend`**：Job 可以先建出来"排队"，等资源到位再放行。Kueue 等 K8s 批队列都靠这个机制，平台调度器也用它。
  裸 Pod 一旦创建就会立即进入 kube-scheduler 的队列，没有办法"挂起"。

字段映射（实现：[`backend/src/miniai/k8s/job.py::build_job`](../backend/src/miniai/k8s/job.py)）：

| 平台任务 | Job 字段 |
|---|---|
| `id` | `metadata.name: task-<id>`，label `miniai.io/task-id` |
| `name`、`priority`、提交序号 | annotation `miniai.io/name` / `miniai.io/priority` / `miniai.io/seq` |
| `gpus` | 容器 `resources.limits["nvidia.com/gpu"]` |
| QUEUED | `spec.suspend: true` |
| 取消 | 未放行：打 `miniai.io/canceled-at` 注解；已放行：`activeDeadlineSeconds: 1`，Job 控制器负责终止 Pod |
| 模拟时长 | Pod annotation `miniai.io/duration`，由 KWOK 的自定义 Stage 到时把 Pod 置为 Succeeded |

下面是平台（platform 模式）为"4 卡任务 llama-sft"实际生成的 Job，由 `build_job` 直接输出：

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: task-7f3c
  namespace: miniai
  labels:
    app.kubernetes.io/managed-by: miniai
    miniai.io/task-id: 7f3c
    miniai.io/queueing: platform
  annotations:
    miniai.io/name: llama-sft
    miniai.io/priority: "10"
    miniai.io/seq: "1"
spec:
  suspend: true                  # 先排队；平台调度器决定放行时改为 false
  backoffLimit: 3                # 只给"被信号杀掉"（137/143）的情况重试
  podFailurePolicy:
    rules:
    - action: Ignore             # 节点故障 / 驱逐不算失败，直接重建 Pod（节点故障恢复）
      onPodConditions:
      - type: DisruptionTarget
    - action: FailJob            # 退出码 1-127 是程序自己的错误：立即失败，不浪费 GPU 重试
      onExitCodes:               # （同 Kubeflow 的 ExitCode 重启策略；被 Kueue 抢占的 Pod 以 137 退出，
        operator: In             #   不能被当成业务失败）
        values: [1, 2, ..., 127]
  ttlSecondsAfterFinished: 86400
  template:
    metadata:
      labels:
        app.kubernetes.io/managed-by: miniai
        miniai.io/task-id: 7f3c
        miniai.io/queueing: platform
    spec:
      restartPolicy: Never
      # nodeSelector: {kubernetes.io/hostname: node-a}   # 放行时由平台注入
      containers:
      - name: main
        image: busybox:1.36      # 真实场景换成训练镜像
        command: ["sh", "-c", "echo simulated GPU task; sleep infinity"]
        resources:
          limits:
            nvidia.com/gpu: "4"  # 扩展资源：只写 limits，requests 自动等于 limits
      tolerations:               # 节点 NotReady / 不可达 30 秒后就驱逐（默认 300 秒）
      - {key: node.kubernetes.io/not-ready,   operator: Exists, effect: NoExecute, tolerationSeconds: 30}
      - {key: node.kubernetes.io/unreachable, operator: Exists, effect: NoExecute, tolerationSeconds: 30}
```

kueue 模式只多了一个 label 和一个 annotation：

```yaml
metadata:
  labels:
    kueue.x-k8s.io/queue-name: gpu-queue        # 提交到哪个 LocalQueue
spec:
  template:
    metadata:
      annotations:
        # 拓扑感知调度：整个 PodSet 必须放在同一个节点里，Kueue 才准入
        kueue.x-k8s.io/podset-required-topology: kubernetes.io/hostname
```

对应的队列定义（[`deploy/cluster/kueue/queues.yaml`](../deploy/cluster/kueue/queues.yaml)，节选）：

```yaml
apiVersion: kueue.x-k8s.io/v1beta2
kind: ClusterQueue
metadata:
  name: gpu-cluster-queue
spec:
  namespaceSelector: {}
  queueingStrategy: BestEffortFIFO
  resourceGroups:
  - coveredResources: ["nvidia.com/gpu"]
    flavors:
    - name: a100                       # ResourceFlavor，带 topologyName: hostname
      resources:
      - name: nvidia.com/gpu
        nominalQuota: 6                # node-a 4 + node-b 2
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: LocalQueue
metadata:
  name: gpu-queue
  namespace: miniai
spec:
  clusterQueue: gpu-cluster-queue
```

更进一步，项目还定义了 **`GPUTask` CRD**，让用户直接用 `kubectl` 提交任务，由控制器把它转换成 Job（Go 和 Python 两种实现，见 ADR-0007；代码在 [`extension/controllers/go-gputask`](../extension/controllers/go-gputask) 和 [`extension/backend/src/miniai_ext/controller`](../extension/backend/src/miniai_ext/controller)，属于扩展）：

```yaml
apiVersion: miniai.io/v1alpha1
kind: GPUTask
metadata:
  name: llama-sft
  namespace: miniai
spec:
  gpus: 4                 # CRD 校验：1–8，创建后不可修改（CEL 规则）
  priority: 10
  durationSeconds: 120    # 可选，模拟时长
  # queueName: gpu-queue  # 可选，交给 Kueue
```

```console
$ kubectl -n miniai get gputasks
NAME        GPUS   PHASE     NODE     AGE
llama-sft   4      Running   node-a   12s
```

## 2. GPU 资源如何声明和分配？

**节点侧（声明容量）**：真实集群里，每个 GPU 节点上运行 [NVIDIA device plugin](https://github.com/NVIDIA/k8s-device-plugin)
（通常由 GPU Operator 统一安装）。它通过 kubelet 的 Device Plugin API 注册扩展资源 `nvidia.com/gpu`，
kubelet 把数量写进 `Node.status.capacity/allocatable`：

```yaml
# kubectl get node node-a -o yaml（节选）。本地由 KWOK 直接写入，见 deploy/cluster/gpu-nodes.yaml
metadata:
  labels:
    nvidia.com/gpu.product: NVIDIA-A100-SXM4-80GB   # 真实集群里由 GPU Feature Discovery 打上
    nvidia.com/gpu.count: "4"
status:
  allocatable:
    nvidia.com/gpu: "4"
```

**Pod 侧（声明需求）**：在容器的 `resources.limits` 里写 `nvidia.com/gpu: N`。扩展资源的规则是：

- 只能是整数，不能超卖（不像 CPU 可以写 0.5，也不像 CPU 的 requests 可以小于 limits）；
- requests 必须等于 limits，所以只写 limits 就够了；
- 一张卡同一时刻只分给一个容器。

**分配流程**：

1. kube-scheduler 的 `NodeResourcesFit` 插件检查"节点 allocatable − 已绑定 Pod 的请求 ≥ 本 Pod 请求"，过滤掉放不下的节点，
   再按打分策略（默认 `LeastAllocated` 分散，可配置成 `MostAllocated` 装箱）选出节点；
2. Pod 绑定到节点后，kubelet 调用 device plugin 的 `Allocate`，选定**具体哪几张卡**，以环境变量 `NVIDIA_VISIBLE_DEVICES` 和设备文件注入容器。
   调度器只管"数量"，不管"哪几张"。

**和题目规则的对应**："不跨节点"是 K8s 的天然语义（一个 Pod 只能在一个节点上）；"不超卖"由 kube-scheduler 和 kubelet 的准入检查共同保证。

进阶话题（未实现，面试时可以展开）：GPU 共享（MIG 切分、time-slicing、MPS）；K8s 1.34 起 GA 的
**DRA（Dynamic Resource Allocation）**，用 `ResourceClaim` 按型号、显存等属性申请 GPU，比整数的扩展资源表达力强得多；
多机训练用 JobSet 加 Kueue 做 gang 准入。

## 3. Pod 一直处于 Pending 状态时，应该如何排查？

先看 Pending 属于哪一种。按顺序排查：

```bash
kubectl -n miniai get pod <pod> -o wide           # NODE 列为空：还没调度上；有值：调度上了但容器没起来
kubectl -n miniai describe pod <pod>              # 最重要：看底部 Events
kubectl -n miniai get events --sort-by=.lastTimestamp --field-selector involvedObject.name=<pod>
```

**情况 A：还没调度到节点**（`PodScheduled=False`），Events 里有 `FailedScheduling`，消息会逐项说明每个节点为什么被过滤：

| Events 消息 | 原因 | 怎么办 |
|---|---|---|
| `0/2 nodes are available: 2 Insufficient nvidia.com/gpu` | GPU 不够（或任何一个节点都放不下，例如碎片） | `kubectl describe node` 看 `Allocated resources`；等待或减少卡数；看是否有僵尸 Pod 占卡 |
| `node(s) had untolerated taint {nvidia.com/gpu: ...}` | GPU 节点有污点，Pod 没有对应的 toleration | 加 toleration（GPU Operator 常见配置） |
| `node(s) didn't match Pod's node affinity/selector` | `nodeSelector` / 亲和性写错，或节点 label 缺失（例如 GFD 没装） | `kubectl get nodes --show-labels` 核对 |
| 根本没有 `nvidia.com/gpu` 这项 | 节点上 device plugin 没运行或没注册 | `kubectl get node -o jsonpath='{.status.allocatable}'`；查 `nvidia-device-plugin` DaemonSet 日志、驱动、容器运行时配置 |
| `pod has unbound immediate PersistentVolumeClaims` | 存储卷没绑定 | 查 PVC / StorageClass |
| 没有任何 Events | 调度器可能没在运行，或者 `schedulerName` 指向了一个不存在的调度器 | 查 kube-scheduler；看 Pod 的 `spec.schedulerName` |

**情况 B：Job 自己还是挂起的**（`kubectl get job` 显示 SUSPENDED，或者根本没有 Pod）。这不是调度器的问题，而是**排队器还没放行**：

- kueue 模式：`kubectl -n miniai get workloads`，再 `kubectl describe workload <name>`，看 `QuotaReserved=False` 的原因，
  例如配额用完，或 TAS 的 *all pods must fit in a single kubernetes.io/hostname topology domain*；
- platform 模式：直接看平台页面上任务的"排队原因"（例如 *waiting for 4 free GPUs on one node (max free now: 2); node-a is reserved for an earlier task*）。

**情况 C：已经调度到节点，但还在 Pending**（NODE 列有值，`ContainerCreating`）：镜像拉取（`ErrImagePull`、`ImagePullBackOff`）、
卷挂载失败、device plugin 的 `Allocate` 失败。看 `describe pod` 的 Events 和节点上的 kubelet 日志（`journalctl -u kubelet`）。

**平台怎么帮用户排查**：平台不让用户自己去敲 kubectl。三种模式都把"为什么还在排队"转换成页面上的一句话：
native 模式取 Pod 的 `PodScheduled` 条件消息，kueue 模式取 Workload 的 `QuotaReserved` 条件消息，platform 模式取自己调度器的原因
（实现：[`backend/src/miniai/k8s/status.py::task_from_job`](../backend/src/miniai/k8s/status.py)，Kueue 原因见 [`kueue.py`](../backend/src/miniai/k8s/kueue.py)）。

## 4. 平台如何获取 Kubernetes 中任务的真实运行状态？

**用 informer，而不是定时轮询。** informer 是所有 K8s 控制器（包括 kube-scheduler、Job 控制器）获取状态的标准方式：

1. 先 **LIST** 一次，拿到全量对象和集合的 `resourceVersion`；
2. 从这个 `resourceVersion` 开始 **WATCH**，apiserver 推送每一个增量事件（ADDED / MODIFIED / DELETED）；
3. 在本地内存里维护一份缓存，API 请求直接读缓存，不打 apiserver；
4. 连接断开就从最后一个 `resourceVersion` 继续 WATCH；如果收到 **410 Gone**（版本已被 etcd 压缩），就重新 LIST。

平台的实现在 [`backend/src/miniai/k8s/informer.py`](../backend/src/miniai/k8s/informer.py)，同时 watch Job、Pod、Node，
kueue 模式下还 watch Kueue 的 Workload。缓存里的对象通过纯函数 `task_from_job` 映射成平台状态：

| 观察到的 K8s 状态 | 平台状态 |
|---|---|
| Job 带 `miniai.io/canceled-at` 注解 | CANCELED |
| Job 条件 `Complete=True` | COMPLETED |
| Job 条件 `Failed=True` | FAILED（K8s 模式新增，任务自身失败） |
| Pod 已绑定节点且未结束 | RUNNING |
| Job 处于 suspended | QUEUED（原因来自 Kueue 或平台调度器） |
| Pod 未绑定节点 | QUEUED（原因来自 kube-scheduler） |

为什么不用别的方式：

| 方式 | 问题 |
|---|---|
| 定时 LIST | LIST 是 apiserver 上最贵的请求，任务一多就把 apiserver 压垮；状态还有轮询间隔的延迟 |
| Kubernetes Events | 尽力投递、会过期，只能辅助排查，不能作为状态来源 |
| 让任务容器自己回调平台 | 容器挂掉、节点宕机时根本回调不了，而这恰恰是最需要知道的时候 |

**K8s 本身就是这个模式下的数据库**：平台进程不存状态，重启后 LIST 一遍就恢复。写操作之后，平台会短暂等待 informer 看到自己的写入
（read-your-writes），避免用户刚点了"完成"，页面却还显示 RUNNING。

GPUTask 控制器用的是同一个机制：Go 版本由 controller-runtime 的共享 informer 提供，`Owns(&batchv1.Job{})` 让 Job 的变化触发 GPUTask 的 reconcile。

## 5. 目前的模拟调度逻辑与 Kubernetes Scheduler 分别负责什么？

一句话：**平台调度器决定"什么时候、谁先跑"，kube-scheduler 决定"放到哪个节点、能不能放下"。**

| 职责 | 平台调度器（`core/`） | Kueue | kube-scheduler |
|---|---|---|---|
| 排队顺序（优先级、FIFO、回填） | ✅ | ✅ | ❌ 只有带退避的重试，不保证 FIFO |
| 防饿死（预留） | ✅ BackfillReserve | ✅ 可借用配额 + 抢占 | ❌ |
| 配额、多租户公平 | ❌（可扩展） | ✅ ClusterQueue / Cohort | ❌ |
| "能不能放进某个节点"的最终校验 | 预判 | 预判（TAS） | ✅ **权威**（NodeResourcesFit） |
| 选择节点 | platform 模式下决定，并通过 nodeSelector 传达 | TAS 选拓扑域 | ✅ 其余情况下由它打分选择 |
| 绑定 Pod 到节点 | ❌ | ❌ | ✅ |
| 分配具体哪几张卡 | 模拟模式下自己记 `gpu_ids` | ❌ | ❌（kubelet + device plugin 负责） |

三种模式的分工：

- **模拟模式**：没有 K8s，平台调度器把上表所有职责都做了，包括"绑定"和"选卡"。
- **native 模式**：平台不做调度，Job 直接放行，kube-scheduler 包办一切。问题是 kube-scheduler 是**面向 Pod 的、逐个调度的**，
  它没有"作业队列"的概念：Pending 的 Pod 按优先级和退避时间反复重试，不保证 FIFO，大任务可能被饿死，也不知道"等待"和"永远放不下"的区别。
  这正是 Kueue、Volcano、YuniKorn 等批调度项目存在的原因。
- **kueue 模式**：Kueue 负责"准入"（配额、顺序、TAS），准入后 kube-scheduler 负责"放置和绑定"。这是 K8s 社区推荐的分层方式。
- **platform 模式**（默认）：平台调度器扮演 Kueue 的角色。它在 informer 的缓存上运行和模拟模式完全相同的
  Best Fit + BackfillReserve 算法，决定放行哪个 Job，并注入 `nodeSelector: kubernetes.io/hostname=<node>`。
  kube-scheduler 仍然做最终校验和绑定：如果平台算错了，Pod 会 Pending 而不是超卖。**双重保险，K8s 永远是权威。**
  为了避免两轮调度之间重复分配同一批卡，平台还实现了 kube-scheduler 里同名的 **assume 缓存**：放行的那一刻就先把卡记为已占用，等 informer 确认。

为什么不直接写一个 kube-scheduler 插件（Scheduling Framework）？插件只能影响单个 Pod 的过滤和打分，管不了"队列里谁先跑"；
而且需要替换或额外部署调度器，运维成本高。用 `suspend` 在 Pod 创建之前控制准入，是 Kueue 证明过的、侵入性最小的做法。

## 本地复现

```bash
make cluster-up        # kind + KWOK 假 GPU 节点 node-a(4) / node-b(2) + Kueue（没有 Docker：make cluster-up-kwok）
make e2e               # 三种模式各跑一遍任务三的 6 个场景
```

节点故障演练（platform 模式）：提交一个 2 卡任务，等它在 node-b 上 RUNNING，然后 `kubectl delete node node-b`。
大约 35 秒后，任务在 node-a 上重新进入 RUNNING，`kubectl get job` 的 FAILED 计数不变。原理见 [ADR-0008](adr/0008-deployment-and-operations.md#4-节点故障与任务恢复)。
