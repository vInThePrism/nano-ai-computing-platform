---
status: accepted
date: 2026-12-09
---

# 工程闭环：统一身份模型串起硬件与控制面；SDK 从 OpenAPI 生成

## 背景与问题

一个任务 Pending 或变慢，根因可能在队列配额、调度碎片、镜像拉取，也可能是某张卡过热降频或报了 XID。
这些信号分散在不同系统里：Kueue 的 Workload 条件、kube-scheduler 的事件、kubelet、DCGM 指标。
如果它们没有共同的键，就只能靠人肉对时间线。

另一方面，研究员和量化开发者要的是一行命令提交和查看，而不是写 YAML。

## 决策驱动因素

- 能回答"哪个租户的哪个作业的哪个 rank，在哪台机器的哪张卡上，出了什么事，控制面做了什么"；
- 复用业界的指标名和标签（dcgm-exporter），换成真实集群时只是换数据源；
- SDK 与服务端契约不能漂移。

## 决定

### 1. 统一身份模型

```
tenant  ->  job  ->  rank (pod)  ->  node  ->  gpu (UUID)
team-x      llm-a    llm-a-0-xxxx   h800-r1-n1  GPU-h800-r1-n1-3
```

每一层的信号都带上它那一层和上一层的键：Pod 带 `miniai.io/tenant`、`miniai.io/job` 标签和 rank（`job-completion-index`）；
GPU 指标带 `UUID`、`Hostname`、`namespace`、`pod`（dcgm-exporter 的标准标签，来自 kubelet pod-resources API）。

### 2. 组件（实验室中的替身 → 生产中的对应物）

| 实验室 | 生产 | 作用 |
|---|---|---|
| `FakeDcgm` | NVIDIA dcgm-exporter | 每卡指标：`DCGM_FI_DEV_GPU_UTIL`、`FB_USED`、`GPU_TEMP`、`XID_ERRORS`，带 pod 标签 |
| `GpuHealthController` | NVIDIA GPU 健康检查、node-problem-detector、NVSentinel 一类组件 | 致命 XID（48/79/94/95/119/120）→ 节点打 `nvidia.com/gpu-health=xid-N:NoExecute` 污点 + Warning 事件 |
| `diagnose()` | 平台的根因分析服务 | 沿身份模型把 Kueue 条件、抢占者、调度器消息、Pod 事件、节点污点、GPU XID 串成一条证据链，并给出 ROOT CAUSE |
| `timeline()` | OpenTelemetry trace | 用对象上的时间戳还原 span：排队 → 准入 → 全部 rank 启动 |

场景 `gpu-fault`：注入 XID 79 → 控制器打污点 → 污点驱逐（`DisruptionTarget`）→ podFailurePolicy 忽略 → Job 在健康节点重建 rank →
`diagnose` 输出 `ROOT CAUSE: GPU-h800-r1-n1-3 on h800-r1-n1 raised XID 79 ...`。
场景 `why-queued`：Kueue 的 Preempted 条件只给出抢占者的 Workload UID，平台把它解析回 `quant/alpha-sweep`。

### 3. SDK 与 CLI

**从 OpenAPI 生成**（openapi-python-client），CI 检查生成结果与提交版本一致；`miniai` CLI 是生成 SDK 上的一层薄封装。
生成的 SDK 当场抓到了一个契约问题：路由里抛出的 HTTPException 返回的是 FastAPI 默认的 `{"detail": ...}`，
不符合声明的 problem+json，SDK 解析失败。修复后所有错误统一为 RFC 9457 problem+json。

## 候选方案

| | 优点 | 缺点 |
|---|---|---|
| **生成 SDK（选用）** | 契约即代码，字段改名在 CI 就暴露；新增接口零成本 | 生成代码不够地道，所以 CLI 手写一层 |
| 手写 SDK | 更好用 | 会和服务端漂移，要人肉同步 |
| 直接给研究员 kubectl + YAML | 零开发 | 把 Kueue 标签、TAS 注解、拓扑层级都暴露给用户，出错率高 |

| | 优点 | 缺点 |
|---|---|---|
| **按身份模型在查询时关联（选用）** | 不改采集链路；任何信号只要带键就能接进来 | 查询时需要多源 join，大规模时要预聚合 |
| 统一采集成一种信号（全部转成日志或 trace） | 单一后端 | 丢失指标的高效聚合能力，成本高 |

### 后果

- 好处：研究员问"为什么还没跑 / 为什么重启了"，平台给出带证据的回答；硬件故障到作业影响的链路可追溯。
- 代价：实验室里 GPU 到 Pod 的映射是按创建顺序模拟的（KWOK 没有 kubelet）；真实集群应读取 pod-resources API 或 DRA 的 claim。
  时间线目前从对象时间戳推导，精度是秒；生产应在控制器里直接打 OpenTelemetry span。
- 什么时候推翻：数据量大到查询时 join 太慢时，应在采集侧（OTel Collector 的 k8sattributes 处理器）就把身份标签补全。

## 参考

- [dcgm-exporter](https://github.com/NVIDIA/dcgm-exporter)、[NVIDIA XID 错误说明](https://docs.nvidia.com/deploy/xid-errors/)
- [openapi-python-client](https://github.com/openapi-generators/openapi-python-client)、[RFC 9457](https://www.rfc-editor.org/rfc/rfc9457)
- [OpenTelemetry k8sattributes processor](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/processor/k8sattributesprocessor)
