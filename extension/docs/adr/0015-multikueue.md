---
status: accepted
date: 2026-12-09
---

# 多数据中心：MultiKueue 全局队列分发，各机房保留自己的 Kueue

## 背景与问题

GPU 分散在多个机房（或多个云区域），每个机房一套 K8s。研究员不该关心"投到哪个机房"；
平台要做到：一个入口、全局配额、作业去有空位的机房、状态能回看。

## 候选方案

| | 怎么分发 | 每个机房的配额/抢占 | 代价 |
|---|---|---|---|
| 研究员手动选集群 | 人 | 各自独立 | 体验差，热点机房排长队、冷门机房空闲 |
| Karmada / OCM（通用多集群） | PropagationPolicy 按权重/亲和分发资源 | 不懂 Gang 和队列 | 资源对象级分发，Gang 的"整体放得下"要自己补 |
| **MultiKueue（选用）** | 管理集群准入后把 Workload 同时发给各机房（AllAtOnce），先准入的机房赢，其余副本撤回 | 每个机房自己的 Kueue 管 Gang、配额、抢占 | 各机房都要装 Kueue 和管理集群启用的所有框架 CRD |
| 自研分发器 | 自定义 | 自定义 | 重复造轮子 |

## 决策

- 管理集群（实验室主集群）加 ClusterQueue `global` + AdmissionCheck `multikueue` + MultiKueueConfig `datacenters`，自己不放 GPU。
- 两个工作机房 dc-east（1×8 卡）、dc-west（2×8 卡），每个有自己的 Kueue 和 ClusterQueue；LocalQueue 名字和管理集群一致（`gpu-global`）。
- `deploy/cluster/multikueue/up.sh` 同时支持两种本地环境：KWOK 二进制集群 + 本地进程 Kueue（端口偏移），或 kind 集群（CI，`kind get kubeconfig --internal` 让管理集群的 Kueue Pod 能访问工作集群）。

## 证据（`make demo DEMO=multikueue`）

- 2x8 只能整体放进 dc-west，派过去，dc-east 的副本撤回；管理集群上的 Job 只镜像状态。
- 1x8 派到 dc-east；再来一个 1x8 时两个机房都满，它在两边同时排队；dc-east 的作业结束后立刻派到 dc-east。

## 踩到的坑

- **工作集群必须有管理集群启用的每一种框架 CRD**（JobSet、Ray、PyTorchJob、TrainJob），哪怕它从来不跑这些作业：
  管理集群要在每个工作集群上 watch 这些类型，缺一个就判定整个工作集群断连。`multikueue/framework-crds.sh` 从 Go module proxy 装这些 CRD。
- 多个本地 Kueue 进程的端口偏移撞上了 KubeRay 的健康检查端口，启动脚本的就绪检查读到了别人的 `readyz`。现在同时检查进程本身是否存活。

## 后果

- 数据本地性和镜像分发没有解决：作业能去任何机房，前提是数据集和镜像在各机房都就绪。生产上要按数据位置给 MultiKueueConfig 分组。
- 管理集群是单点：它挂了不影响已经在跑的作业，但新作业进不来。
