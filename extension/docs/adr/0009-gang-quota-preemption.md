---
status: accepted
date: 2026-12-09
---

# 资源治理：分布式作业用 Indexed Job 表达，Gang / 配额 / 抢占交给 Kueue 在准入层做

## 背景与问题

题目里的任务是"单 Pod、不跨节点"。真实的大模型训练是一组强耦合的 rank：NCCL rendezvous 要等齐所有 rank 才开始，
少一个就整组空转。多个团队共享昂贵的 GPU 时，平台要同时回答三个问题：

1. **Gang**：卡不够两个作业同时跑时，怎么避免"各拿一半、互相等待"的死锁？
2. **配额**：怎么既保证每个团队的保底，又不让闲卡借不出去？
3. **抢占**：高优先级作业来了，抢谁、怎么抢，才不会把一个训练作业"杀一半"？

原生 K8s 的答案分别是：逐 Pod 调度（会死锁）、ResourceQuota（硬上限、不能借）、Pod 级 PriorityClass 抢占（爆炸半径大）。
`miniai_ext.lab` 里的场景 `gang`、`cohort`、`priority`、`native-preemption` 在真实 apiserver + Kueue 上把这三个坑和解法都跑了一遍。

## 决策驱动因素

- 不魔改 kube-scheduler，能直接用在托管 K8s（EKS/GKE/ACK）上；
- 与上层框架（PyTorchJob、RayJob、JobSet）解耦：换框架不换调度；
- 每个结论都要能在 CI 里被测试证明，而不只是写在文档里。

## 候选方案

| | 在哪一层做 Gang | 配额 | 抢占单位 | 侵入性 |
|---|---|---|---|---|
| A. 原生 K8s（对照组） | 无，逐 Pod | ResourceQuota，硬上限 | Pod | 无 |
| **B. Kueue** | 准入层：整个 Workload 一次性准入，Job 未准入前 `suspend: true`，连 Pod 都不创建 | ClusterQueue + Cohort：保底 nominal、可借 borrowingLimit、借出可收回 | Workload（整组挂起） | 低：不替换调度器 |
| C. Volcano | 调度器层：PodGroup `minMember`，替换为 volcano-scheduler | Queue（capability / deserved） | PodGroup | 高：第二个调度器 |
| D. scheduler-plugins Coscheduling | 调度器层：kube-scheduler 的 Permit 阶段等齐 `minMember` | 需另配 ElasticQuota 插件 | Pod（需配合） | 中：自编译 kube-scheduler |

作业对象：

| | 说明 |
|---|---|
| **Indexed Job（选用）** | 内置；`completionMode: Indexed`，`parallelism = completions = N`，`JOB_COMPLETION_INDEX` 就是 rank；Kueue 当作一个 PodSet 整体准入 |
| JobSet | 多角色（driver + workers）时更好，但需要额外安装 JobSet 控制器 |
| PyTorchJob / TrainJob / RayJob | 生产推荐，框架负责 rendezvous 和容错；最终也是"一组 Pod"，Kueue 都原生集成（`kueue/config-extra.yaml` 已打开这些 integration） |

## 决定

选择 **B：Kueue 在准入层做 Gang、配额和抢占**；作业用 **Indexed Job** 表达；**原生 K8s 作为对照组**保留在实验室里。

- Gang：Kueue 只在整个 Workload 放得下时才把 Job 的 `suspend` 改成 false；放不下的作业连 Pod 都没有，不占卡（场景 `gang`）。
- 配额：两个团队 research / quant 各一个 ClusterQueue，nominal 16 卡、borrowingLimit 16 卡，放在同一个 Cohort；
  `reclaimWithinCohort: Any` 让出借方忙时按保底收回（场景 `cohort`）。
- 抢占：`withinClusterQueue: LowerPriority`，优先级来自 Job 标签 `kueue.x-k8s.io/priority-class`（WorkloadPriorityClass）。
  被抢占的作业整组挂起、回到队列（场景 `priority`）；对照场景 `native-preemption` 证明 Pod 级抢占会留下 3/4 的残废作业。
- 兜底：Kueue 只按配额（+ TAS）准入，不保证每个 Pod 真能起来，所以打开 `waitForPodsReady`（60s 内没全部 Ready 就整组驱逐并退避重排）。

### 顺带修掉的问题

1. **平台 kueue 模式的优先级从未生效**：原来只写在 `miniai.io/priority` 注解里，Kueue 不读。现在映射到三档 WorkloadPriorityClass，
   并有回归测试 `test_kueue_priority_preemption`。
2. **被抢占的作业会被判 Failed**：被 Kueue 挂起或抢占的 Pod 以 137（SIGKILL）退出；原来的 podFailurePolicy 只忽略 `DisruptionTarget`，
   `backoffLimit: 0` 时 Job 控制器可能把它算成失败，整个作业直接 Failed。改为和 Kubeflow ExitCode 重启策略一致：
   退出码 1–127（程序自己的错）立即失败，128+（被信号杀死）计入 backoffLimit 重试。这个问题是 `cohort` 场景跑出来的。

### 后果

- 好处：不替换调度器；同一套队列可以接 Job / JobSet / PyTorchJob / RayJob；抢占、借用、收回都有明确原因（Workload 条件），平台能解释。
- 代价：准入层看的是配额和拓扑域的容量，看不到某个节点上零散的碎片和具体哪张卡，所以需要 TAS（ADR-0010）和 `waitForPodsReady` 兜底；
  被抢占的作业已算的进度会丢，必须配合业务的周期性 checkpoint。
- 什么时候推翻：集群规模大到准入层的视图和实际放置频繁不一致、`waitForPodsReady` 回退成为常态时，Gang 应下沉到调度器层
  （Coscheduling 的 Permit 或 Volcano），代价是维护一个定制调度器。

## 面试追问："Gang 放准入层和放调度器层有什么区别？"

核心是**侵入性 vs. 物理碎片感知**。Kueue 在准入层查总配额，不改原生调度器，但它看不到单机零散碎片，
所以要靠 `waitForPodsReady` 超时撤回 + TAS 兜底；Volcano / Coscheduling 在调度器的 Permit 阶段卡住 `minMember`，
能杜绝物理碎片导致的半截作业，代价是维护定制调度器的工程复杂度。

## 参考

- Kueue：[Preemption](https://kueue.sigs.k8s.io/docs/concepts/preemption/)、[Cohort](https://kueue.sigs.k8s.io/docs/concepts/cohort/)、
  [WorkloadPriorityClass](https://kueue.sigs.k8s.io/docs/concepts/workload_priority_class/)、[waitForPodsReady](https://kueue.sigs.k8s.io/docs/tasks/manage/setup_wait_for_pods_ready/)
- [Volcano](https://volcano.sh/)、[scheduler-plugins Coscheduling](https://github.com/kubernetes-sigs/scheduler-plugins/tree/master/pkg/coscheduling)
- [Pod failure policy](https://kubernetes.io/docs/concepts/workloads/controllers/job/#pod-failure-policy)、Kubeflow Training Operator ExitCode restart policy
