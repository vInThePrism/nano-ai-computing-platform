---
status: accepted
date: 2026-12-09
---

# 可观测性补全：trace 从对象反推、指标按身份模型 join、告警有单测、控制器写 Events

ADR-0011 定了统一身份模型（tenant → job → pod → node → gpu_uuid）和根因报告。这里补齐四类信号，每一类都要回答"凭什么信它"。

## 1. Trace：从 Kubernetes 对象反推 span，而不是给每个组件埋点

排队、准入检查（等扩容）、调度、kubelet 拉起，这些等待发生在 Kueue、autoscaler、kube-scheduler 里，平台改不了它们的代码。
但它们都把"什么时候做完了自己那一步"写在了对象上（Workload 条件的 lastTransitionTime、Pod 的 PodScheduled/startTime）。
`miniai_ext.lab.tracing.job_spans()` 把这些时间点变成 OpenTelemetry span：

```
training-job quant/alpha-sweep
  kueue.queue (waiting for quota / topology)      · preempted: InCohortReclamation
  kueue.admission-checks atomic-scale-up          (只有挂了准入检查的队列才有：等机器)
  pod alpha-sweep-0   node=h800-r1-n1  gpu.uuid=[...]   · scheduled · started
```

- 取舍：精度是秒级（对象时间戳），看不到组件内部；换来的是零侵入、事后可重建任意作业的 trace。
- `OTEL_EXPORTER_OTLP_ENDPOINT` 设置后用 OTLP/HTTP 发给 Tempo / Jaeger / OTel Collector。
- 每个 Pod span 带 `gpu.uuid`、`k8s.node.name`，和 DCGM 指标同一套标签，trace 里看到慢的 rank 可以直接跳到那几张卡。

## 2. 指标：身份 join 做成 recording rule

dcgm-exporter 知道 GPU → (namespace, pod)，kube-state-metrics 知道 pod → (tenant, job)。
`deploy/observability/prometheus/rules.yaml` 把两者 `on (namespace, pod)` join 成 `miniai:job_gpu_util:avg` 等序列。
平台作业名导出为 `miniai_job`，因为 `job` 是 Prometheus 自己的抓取标签。

## 3. 告警：针对这个平台最贵的故障，并且有单测

- `GpuAllocatedButIdle`：作业占着卡但利用率 < 5% 超过 15 分钟。它对应的是实验室里反复出现的问题：半个 Gang、NCCL 卡住、某个 rank 在坏节点上。
  这时配额显示"在用"，DCGM 显示 0%。
- `GpuXidFatal`：致命 XID（48/79/94/95/119/120），和 GPU 健康控制器的判断一致。
- `KueueAdmissionSlow`：p90 准入等待 > 30 分钟。
- `rules.test.yaml` 用 promtool 的规则单测喂合成序列（一个挂住的作业、一个忙的作业、一张 XID 79 的卡），断言 join 结果和告警。CI 里用 `prom/prometheus` 镜像跑。
- `tests/deploy/test_observability_config.py` 检查看板和规则只查询"真的有人导出"的序列（DCGM、kube-state-metrics、Kueue v0.21、API），防止语法正确但永远空的面板。

## 4. 控制器：Events + pprof

- Go GPUTask 控制器用 `events.k8s.io/v1` 写 Event：创建 Job 一条，每次 phase 变化一条，状态写入成功后才发，冲突重试不会重复。
  envtest 用 FakeRecorder 断言"第二次 reconcile 不产生 Event"（幂等）。
- `--pprof-bind-address` 打开 net/http/pprof（controller-runtime 原生支持），默认关闭。

## 不做的

- 日志（Loki）：平台日志已是结构化 JSON，接 Loki 只是部署问题，不影响设计。
- 持续 profiling（Pyroscope）：pprof 端点已经有，接入是运维选择。
