---
status: accepted
date: 2026-12-09
---

# 框架接入：平台不重写分布式框架，RayJob / PyTorchJob 作为 Kueue 集成接入同一套队列

## 背景与问题

研究员用的是 Ray、PyTorch DDP/FSDP、DeepSpeed，各有自己的 operator（KubeRay、Kubeflow Trainer）。
平台如果为每种框架各写一套调度和配额，等于重复造 operator；如果完全不管，各框架各自抢卡，配额和抢占就失效了。

## 决策

- 平台只做**统一的队列、配额、抢占和可观测层**；作业形态交给框架 operator。接入方式是 Kueue 的 integration
  （`../deploy/cluster/kueue/config-extra.yaml`：batch/job、jobset、rayjob、raycluster、pytorchjob、trainjob）。
- 实验室实际跑 **KubeRay v1.8.0**（与 Kueue v0.21.0 依赖的版本一致），从 Go module proxy 编译后作为本地进程运行
  （`deploy/cluster/kuberay-local.sh`，CI 里同样）。
- `build_ray_job()`：1 个 CPU head + N 个 GPU worker 的 RayJob；Kueue 把它当成一个 Workload 的两个 PodSet。

## 证据（`make demo DEMO=rayjob`）

- RayJob 与 Indexed Job 共用 LocalQueue `gpu` 和 quant 的配额，head 不占 GPU，worker 16 卡。
- 高优先级 Indexed Job 到来时，Kueue 抢占**整个 RayJob**：设为 suspend，KubeRay 删掉整个 RayCluster，head 和 worker 一起走；
  高优先级作业结束后 RayJob 重新准入、集群重建。

## 踩到的坑

- **InteractiveMode 下 RayJob 停在 `Waiting` 时，KubeRay 不响应 `spec.suspend`**（只有 Initializing/Running 能转 Suspending），
  Kueue 标记了抢占但抢不动。平台提交时带上 `spec.jobId`（用户 `ray job submit --submission-id` 用的 id），让它进入 Running。
- Kueue 的 webhook 要求 `shutdownAfterJobFinishes: true`：作业结束必须把卡还回来，不允许留着空闲的 Ray 集群。
- 实验室 ClusterQueue 原来只覆盖 `nvidia.com/gpu`；RayJob head 申请 cpu/memory，Kueue 对未覆盖的资源直接拒绝整个 Workload，
  所以配额补上了 cpu/memory。

## 后果

- 每接一种框架，要确认它的 suspend 语义和 Kueue 一致（上面的 Waiting 问题就是例子）。
- KWOK 下没有真的 Ray head，所以只验证调度语义，不验证 Ray 作业本身。
