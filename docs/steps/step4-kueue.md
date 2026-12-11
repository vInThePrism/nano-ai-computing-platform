# 第 4 步：Kueue 模式和 TAS

## 做了什么

`MINIAI_K8S_MODE=kueue` 时，Job 挂起创建并带上 Kueue 的标签，由 Kueue 按配额准入，准入后再由 kube-scheduler 绑定。

| 部分 | 实现 |
|---|---|
| Job 上的 Kueue 指令、Workload 条件 → 排队原因（纯函数） | [`backend/src/miniai/k8s/kueue.py`](../../backend/src/miniai/k8s/kueue.py) |
| 挂起创建 | [`backend/src/miniai/k8s/job.py`](../../backend/src/miniai/k8s/job.py)：`suspend: mode is not NATIVE` |
| Workload informer、原因 | [`backend/src/miniai/k8s/manager.py`](../../backend/src/miniai/k8s/manager.py) 的 `__init__`、`_queue_reasons()` |
| 队列对象 | [`deploy/cluster/kueue/queues.yaml`](../../deploy/cluster/kueue/queues.yaml)：Topology → ResourceFlavor（`topologyName`）→ ClusterQueue（`nvidia.com/gpu` 配额 6、`queueingStrategy`、队列内抢占）→ LocalQueue |
| 优先级 | [`deploy/cluster/priorities.yaml`](../../deploy/cluster/priorities.yaml)：三个 WorkloadPriorityClass；平台 0–100 的优先级映射成 `kueue.x-k8s.io/priority-class` 标签 |
| Kueue 配置 | [`deploy/cluster/kueue/config-extra.yaml`](../../deploy/cluster/kueue/config-extra.yaml)：`waitForPodsReady`（配额批了但 Pod 没起来，超时整组退回） |
| 安装 | [`deploy/cluster/up-kind.sh`](../../deploy/cluster/up-kind.sh)（装发布版 Kueue）、[`deploy/cluster/kueue-local.sh`](../../deploy/cluster/kueue-local.sh)（无 Docker：源码编译后本地进程运行） |

**为什么要 TAS**：ClusterQueue 的配额是全集群的。node-a 剩 1、node-b 剩 2 时，3 卡任务"配额够"，但没有一台节点放得下；没有 TAS 时 Kueue 会准入，Pod 一直 Pending，配额还记在它头上。TAS 要三处配置才生效：`Topology` 对象 → `ResourceFlavor.spec.topologyName` → Pod 模板注解 `kueue.x-k8s.io/podset-required-topology: kubernetes.io/hostname`。

**StrictFIFO vs BestEffortFIFO**：改 `queues.yaml` 里 ClusterQueue 的 `queueingStrategy`。StrictFIFO 队首放不下时后面的都等（队头阻塞，但大任务不会饿死）；BestEffortFIFO 允许后面的小任务先走。同样的取舍在模拟调度器里是 `MINIAI_QUEUEING`（见 [ADR-0003](../adr/0003-scheduling-policy.md)）。

**第三种实现：platform 模式**（`MINIAI_K8S_MODE=platform`，`manager.py::reconcile_platform`）：Job 同样挂起创建，但由平台自己的调度核心（和模拟模式同一份 Best Fit + BackfillReserve）选节点，写入 `nodeSelector` 后解除挂起。和 Kueue 用的是同一个钩子（`suspend` + 挂起期间可改的调度约束），可以把 Kueue 理解成这段代码的通用版。

## 验证

- 单元测试 [`backend/tests/step4_kueue/test_kueue.py`](../../backend/tests/step4_kueue/test_kueue.py)：Kueue 模式的 Job 带队列标签、优先级标签、TAS 注解；native/platform 不带；Workload 条件转成原因；`queues.yaml` 三处 TAS 配置互相对上、配额等于 4+2。
- e2e [`backend/tests/e2e/test_k8s_modes.py`](../../backend/tests/e2e/test_k8s_modes.py)：
  - `test_required_scenarios` 在 native / kueue / platform 三种模式下都过；
  - `test_fragmented_cluster_reason_differs_by_mode`：构造"node-a 剩 1、node-b 剩 2，提交 3 卡"。三种模式都保持 QUEUED，区别在原因和代价：kueue 模式根本不准入（不建 Pod、不占配额），原因来自 Workload（TAS：没有单个 hostname 拓扑域放得下）；native 模式 Pod 已建出来并 Pending，原因是 kube-scheduler 的 "Insufficient nvidia.com/gpu"，看不出是碎片；platform 模式由平台调度器说明"单节点最多只剩 2 张"；
  - `test_kueue_priority_preemption`：高优先级任务通过 WorkloadPriorityClass 抢占低优先级任务，被抢占的任务回到 QUEUED，原因写明 preempted。

```bash
make cluster-up                  # 或 make cluster-up-kwok（不需要 Docker）
make e2e
MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=kueue make dev-backend
```
