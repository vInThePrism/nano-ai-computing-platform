---
status: accepted
date: 2026-12-05
---

# 调度策略：Best Fit 放置 + 带预留的回填（BackfillReserve），三种策略均可切换

## 背景与问题

集群为 node-a（4 卡）、node-b（2 卡）。任务不能跨节点，GPU 独占。每次调度要回答两个独立的问题：

1. **放置（placement）**：选中的任务放到哪个节点？
2. **排队顺序（queueing）**：队列里先考虑谁？队首放不下时后面的任务能不能先跑？

本质上这是**在线装箱（online bin packing）**问题。

## 决策驱动因素

- 正确性：绝不超卖、绝不跨节点；
- GPU 利用率：有空卡时尽量别闲着；
- 公平：大任务不能被小任务无限期饿死；
- 可解释、可测试，并且和工业界的命名、做法对得上。

## 候选方案

**放置**（`backend/src/miniai/core/placement.py`，三个都实现了）

| 策略 | 规则 | 工业界对应 | 适合 |
|---|---|---|---|
| First Fit | 第一个放得下的节点 | — | 最简单，但碎片最多 |
| **Best Fit** | 放得下且剩余最少的节点 | Determined `BestFit`、kube-scheduler `MostAllocated`、KAI Scheduler 默认的 GPU binpack | 多卡训练任务为主 |
| Worst Fit | 空闲比例最高的节点 | Determined `WorstFit`、kube-scheduler 默认 `LeastAllocated` | 在线服务、负载均衡 |

**排队顺序**（`backend/src/miniai/core/scheduler.py`，三个都实现了；命名沿用 Kueue 的 `queueingStrategy`）

| 策略 | 规则 | 问题 |
|---|---|---|
| StrictFIFO | 队首放不下，后面一律等待 | 队头阻塞（head-of-line blocking），有空卡也闲着 |
| BestEffortFIFO | 队首放不下就跳过，试下一个（回填） | 大任务可能被源源不断的小任务饿死 |
| **BackfillReserve** | 回填，但第一个放不下的任务会**预留**一个节点，小任务只能回填到其他节点 | 预留期间该节点上的零散空卡会闲置一段时间 |

队列排序统一是"优先级高者优先，同优先级按提交顺序（单调递增的 `seq`，不依赖时钟）"。

## 决定

默认 **Best Fit + BackfillReserve**，另外两种放置和两种排队策略保留实现，通过配置切换，并有测试对比它们的行为。

**为什么放置用 Best Fit**：`test_best_fit_avoids_fragmentation_first_fit_does_not` 演示了差别。
两个节点都空时来一个 1 卡任务，First Fit 放到 node-a，之后来一个 4 卡任务：集群明明还有 5 张空卡，
但没有一个节点能放下 4 张，只能排队，这就是碎片。Best Fit 把 1 卡任务塞进 node-b，整台 node-a 留给大任务。
Determined 的源码注释给出的建议相同：多卡任务为主的集群用 BestFit。

**为什么排队用 BackfillReserve**：

- StrictFIFO 在 `test_strict_fifo_head_of_line_blocking` 里，node-b 空着 2 张卡，1 卡任务却要等 4 卡任务，浪费资源；
- BestEffortFIFO 在 `test_best_effort_fifo_can_starve_big_task` 里，4 卡任务前面的空位总被 1 卡任务抢走，永远凑不齐 4 张；
- BackfillReserve 在 `test_backfill_reserve_protects_big_task` 里，4 卡任务预留 node-a，小任务继续用 node-b，两个问题都避免了。

这是 Slurm **EASY backfill** 的简化版。真正的 EASY backfill 会根据作业的预计运行时长判断回填会不会推迟被预留作业的开始时间，
我们没有可靠的运行时长，所以退化为"直接预留整个节点"。代价是被预留节点上的零散空卡会闲置一会儿。

**为什么超过最大单节点容量的请求直接拒绝，而不是排队**：这类请求永远满足不了，在 StrictFIFO 下还会把整个队列堵死。

### 正确性怎么保证（关键设计）

1. **任务表是唯一事实来源**：没有单独的 `used` 计数器。GPU 归属是任务上的字段（`node` + `gpu_ids`），
   节点占用每次都从 RUNNING 任务推导。kube-scheduler 的节点缓存也是从 Pod 的 `spec.nodeName` 重建的。
2. **释放只发生在状态机的 RUNNING → 终态 这条边上**：任务一旦进入终态就没有出边，重复 complete/cancel
   在状态机这一步就被拒绝（HTTP 409），释放逻辑根本不会执行。
3. **不变量测试**：`test_invariants.py` 用 Hypothesis 的状态机测试随机生成上百组"提交、完成、取消（包括非法和重复操作）"
   的序列，每一步都检查：每张卡最多属于一个任务、占用量不超过容量、只有 RUNNING 任务持有 GPU。

### 后果

- 好处：利用率和公平性都兼顾；策略可插拔，后续接入 K8s 时同样的概念可以映射到 Kueue / kube-scheduler 的配置。
- 代价：被预留节点会短暂闲置部分 GPU；同一时间只预留一个节点（只保护队首一个大任务）。
- 何时推翻：有可靠的运行时长预估时，改为真正的 EASY backfill；任务规模很大时，改为增量调度，而不是每次全量扫描队列。

## 参考

- Determined `master/internal/rm/agentrm/fitting_methods.go`（BestFit / WorstFit 打分）
- kube-scheduler NodeResourcesFit 插件的 `MostAllocated` / `LeastAllocated`: https://kubernetes.io/docs/reference/scheduling/config/#scheduling-plugins
- Kueue ClusterQueue `queueingStrategy`: https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/#queueing-strategy
- Slurm backfill: https://slurm.schedmd.com/sched_config.html
- Hypothesis stateful testing: https://hypothesis.readthedocs.io/en/latest/stateful.html
