---
status: accepted
date: 2026-12-09
---

# 调度器层：自编译 miniai-scheduler（Coscheduling + GangTopology），并与 1.35 原生 Workload Gang、Kueue 准入层对比

## 背景与问题

ADR-0009 把 Gang、配额、抢占放在了**准入层**（Kueue）。准入层只做"账面"判断：配额够不够、TAS 能不能找到一个机柜。
它不替 kube-scheduler 做最后一步的放置。两个问题因此留在调度层：

1. **原子绑定**：准入通过后，Pod 仍是一个一个被调度的。节点视图和准入时不一致（节点坏了、被别的调度器抢了）时，
   仍可能只绑上一部分 rank。
2. **放置质量**：默认 `NodeResourcesFit` 只按 cpu/memory 打分，`nvidia.com/gpu` 不参与。GPU 落在哪台机器、哪个机柜基本是随机的，
   产生碎片（剩 16 卡却没有一台整机）和跨机柜通信。

## 候选方案

| | Gang 在哪做 | 怎么用 | 等待期间 | 维护成本 |
|---|---|---|---|---|
| Kueue（ADR-0009） | 准入层 | Job `suspend` | **不占资源**（Pod 都没建） | 低 |
| Volcano | 替换调度器 | PodGroup + volcano-scheduler | 预留 | 高：整套调度器、自己的 Queue 体系 |
| **scheduler-plugins Coscheduling（选用之一）** | kube-scheduler Permit | PodGroup `minMember`，`schedulerName` | 预留，`permitWaitingTimeSeconds` 可配 | 中：自编译第二调度器 |
| **K8s 1.35 Workload API + GangScheduling（对比）** | 默认调度器 Permit | `Workload` + `pod.spec.workloadRef` | 预留，alpha 固定 5 分钟 | 低（将来）：alpha，需要 feature gate |
| scheduler extender | HTTP 回调 | 无 | — | 慢（每个 Pod 一次 HTTP）、拿不到调度器缓存，已不推荐 |

放置打分：自己写一个 **Score 插件 GangTopology**（`scheduler/pkg/gangtopology`）。

- **同组跟随**：同一个 gang（PodGroup 标签或 Job 名）已有成员被绑定或 assume 时，同机柜 100 分、同 block 40 分。
- **首个成员选机柜**：选"能放下整个剩余 gang 的最紧的机柜"（best fit），把空机柜留给更大的作业；放不下的机柜按比例给低分。
- **柜内装箱**：落下后节点越满越好（MostAllocated），保住整机。
- 权重 3:1，机柜优先于装箱：跨机柜一跳的 AllReduce 代价大于一台机器的碎片。

## 决策

- 编一个 **miniai-scheduler**：kube-scheduler v1.35.7 + Coscheduling（scheduler-plugins v0.35.7）+ GangTopology，作为**第二个调度器**运行，
  GPU 作业用 `schedulerName: miniai-scheduler` 选用。系统 Pod 仍走默认调度器。
- GangTopology 做成 **Score** 不是 Filter：同机柜是偏好，不是正确性条件；硬约束交给 Kueue TAS 的 `required`。
- 打分是纯函数（`score.go`），插件文件只做框架类型适配，Go 单测直接测函数。
- 实验室同时打开 1.35 的 `GenericWorkload` + `GangScheduling` feature gate（`kind-config.yaml`、`versions.env`），
  把三种 Gang 放在同一个场景里对比。

## 证据（`make demo DEMO=gang-layers`、`DEMO=rack-packing`，CI 里同样跑）

- **gang-layers**：一台机器被占，提交 4x8。原生 Workload Gang：3 个 Pod 拿到节点但停在 Permit，**0 个绑定**；
  这时 1x4 的小任务也调度不上，因为 3 台空机器被 gang 预留着（这是调度层 Gang 的代价，Kueue 没有）。
  Coscheduling：同样 0 绑定；空出机器后 4 个一起绑定。
- **rack-packing**：r1-n1 已用 4 卡，提交 3x4 再提交 2x8。miniai-scheduler 把 3x4 全放进 rack-1（恰好 12 卡），整个 rack-2 留给 2x8。
  默认调度器每次结果不同，所以演示只展示一次，统计结论放在 Go 回放测试里。
- **Go 回放测试**（`TestReplayGangTopologyBeatsDefault`，4 机柜 × 4 机器 × 8 卡，2000 个混合作业，到达即全有或全无放置）：

  | 策略 | 放下的作业 | ≥16 卡大作业放下 | 多 Pod 作业同机柜比例 |
  |---|---|---|---|
  | GPU 无感（默认调度器） | 1387 | 36 / 440 | 10.0% |
  | 摊开（LeastAllocated on GPU） | 1309 | 14 / 440 | 15.1% |
  | **GangTopology** | **1414** | **92 / 440** | **79.8%** |

## 踩到的坑（面试可讲）

- **Coscheduling 不会在资源释放时重排队**：它的 `EventsToRegister` 只注册了 Pod Add 和 PodGroup Add/Update。
  被整组拒绝的 Pod 进了 unschedulable 队列后，别的 Pod 结束释放 GPU 并不会唤醒它们，要等默认 5 分钟的兜底刷新。
  这里用 `--pod-max-in-unschedulable-pods-duration=10s`（已废弃但 1.35 仍可用）缓解；根治是给插件补 QueueingHint
  （AssignedPod Delete / Node Update 时重新入队），这正是 KEP-4247 QueueingHint 要解决的那类问题。
- **两个调度器会抢同一台机器**：默认调度器看不到 miniai-scheduler 的预留（assume 只在各自缓存里），
  所以 GPU 作业应全部走同一个调度器，或只用一个带多 profile 的调度器。
- **Workload API 是 alpha**：`kubectl get workloads` 会和 Kueue 的 Workload 重名，要写全 `workloads.kueue.x-k8s.io`。
  Python 客户端的类型模型不认识 `pod.spec.workloadRef`，实验室改用通用路径提交原始 JSON。

## 后果

- 多了一个要编译、升级的二进制（跟 kube-scheduler 小版本绑定）。托管 K8s 上通常不能换默认调度器，第二调度器是唯一可行形态。
- 长期看，1.35 起 Gang 进入上游（Workload API），Coscheduling 的价值会转向"可配置的超时 + 自定义打分"；
  打分插件 GangTopology 与 Gang 实现无关，两种 Gang 下都能用。
- 生产形态：**Kueue 管配额、排队和抢占（不占资源地等待）→ 调度层管原子绑定和放置质量**。两层叠加，不是二选一。
