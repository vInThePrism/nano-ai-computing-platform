---
status: accepted
date: 2026-12-05
---

# 交付与运维：多阶段镜像 + Compose + Kustomize；探针与 Prometheus 指标；节点故障用 podFailurePolicy 自愈

## 背景与问题

方向 C 剩下的几项：Docker 打包、部署到 K8s、健康检查和监控指标、模拟节点故障并设计恢复机制。
约束：面试官要能在普通开发机上一条命令跑起来；部署方式要接近生产实践。

## 1. 镜像

| 选项 | 取舍 |
|---|---|
| 单阶段镜像 | 构建工具和缓存都留在最终镜像里，体积大，攻击面大 |
| **多阶段：build 阶段装依赖，运行阶段只拷 `.venv`** | 官方推荐做法（uv Docker 指南）。依赖层只在 `uv.lock` 变化时重建 |
| distroless Python | 更小、无 shell，但调试困难，Python 版本受限 |

**决定**：多阶段 + `python:3.12-slim` + 非 root 用户（uid 10001）。前端是 Node 构建，然后用
**nginx-unprivileged**（uid 101、8080 端口）托管静态文件，并反向代理 `/api`，浏览器只看到一个源。

小取舍：uv 官方指南从 `ghcr.io/astral-sh/uv` 拷贝二进制，这里改成 `pip install uv==<固定版本>`。
ghcr.io 在一些网络环境（例如国内）很慢或不可达，而 PyPI 镜像很容易配置（`--build-arg PIP_INDEX_URL=...`）。

## 2. 本地一键运行与集群部署

| 选项 | 取舍 |
|---|---|
| **Docker Compose**（`make up` / `docker compose up`） | 最低门槛：模拟模式下前后端加 SQLite 数据卷，一条命令起来 |
| Tilt / Skaffold | 适合在 K8s 上反复开发迭代，对面试复现来说太重 |
| **Kustomize**（`kubectl apply -k`） | kubectl 内置，不需要额外工具；base 加 overlay 的方式清楚表达"两种部署形态只差几行" |
| Helm | 适合分发给别人安装、参数很多的场景；需要模板语言和额外的 CLI |

**决定**：本地用 Compose，集群用 Kustomize（`extension/deploy/k8s/`，重组后归入扩展）：

- `base`：Namespace、最小权限 RBAC、后端和前端的 Deployment 与 Service、三种探针、资源 requests/limits、
  安全上下文（非 root、只读根文件系统、drop ALL capabilities、seccomp RuntimeDefault）；
- `overlays/simulated`：内置调度器，SQLite 放在 PVC 上；
- `overlays/kubernetes`：平台以 ServiceAccount 身份驱动自己所在的集群，任务变成 Job，进程无状态。

GPUTask 控制器的部署清单由 kubebuilder 生成在 `extension/controllers/go-gputask/config/`（`make deploy IMG=...`），不重复维护。
需要对外分发时，再用 `kubebuilder edit --plugins=helm/v2-alpha` 生成 Helm chart。

**后端为什么是 `replicas: 1` 加 `strategy: Recreate`**：默认的锁模式是单写者（ADR-0004）。
RollingUpdate 会让新旧两个 Pod 同时运行调度器，这正是测试 `test_two_lock_managers_on_one_db_are_unsafe` 演示的那个 bug。
真要多副本，可以切到 transaction 模式，或者加 Lease 选主。前端无状态，2 个副本。

**RBAC 最小权限**（已用 `kubectl auth can-i --as=system:serviceaccount:miniai:miniai-backend` 验证）：
Job 可增删改查；Pod 只读加 patch（模拟器的"完成"注解），**不能创建或删除 Pod**；Node 只读；Kueue Workload 只读。

## 3. 健康检查与指标

- `/healthz`（liveness）：进程活着就返回 200。**故意不检查数据库或 K8s 连接**，否则依赖一抖动，kubelet 就会把所有副本一起重启，故障被放大；
- `/readyz`（readiness）：状态已恢复、可以服务时才返回 200，没就绪时从 Service 摘流；
- startupProbe：启动慢时（例如 informer 首次 list）不会被 liveness 误杀。

**指标**：两层，都基于现成的开源库：

| 层 | 实现 | 指标 |
|---|---|---|
| HTTP（RED） | `prometheus-fastapi-instrumentator` | `http_requests_total`、`http_request_duration_seconds` 等，按路由和状态码区分 |
| 领域 | 自定义 `prometheus_client` **Collector** | `miniai_node_gpus`、`miniai_node_gpus_allocated`、`miniai_node_reserved`、`miniai_tasks{status}`、`miniai_queue_oldest_wait_seconds` |

领域指标**在抓取时从资源管理器实时计算**，而不是在业务代码里加加减减维护 gauge。这和调度器"推导而不计数"的账本原则一致
（kube-state-metrics 也是这么做的），指标不可能和真实状态漂移。典型告警：`miniai_queue_oldest_wait_seconds > 1800`
（有任务排队超过半小时），以及 `sum(miniai_node_gpus_allocated)/sum(miniai_node_gpus)` 长期偏低但队列不空（碎片或预留过多）。
真实 GPU 集群中还应接入 NVIDIA DCGM Exporter，采集 GPU 利用率、显存、XID 错误。

## 4. 节点故障与任务恢复

| 方案 | 取舍 |
|---|---|
| 不处理：`backoffLimit: 0`，节点挂了任务就 Failed | 把基础设施故障当成用户代码错误，用户只能手动重提 |
| 提高 `backoffLimit` | 代码 bug 也会被反复重试，浪费 GPU |
| **`podFailurePolicy`：带 `DisruptionTarget` 条件的 Pod 失败 → `Ignore`** | K8s 原生（1.31 GA）。区分"被驱逐或节点没了"和"程序自己失败"：前者不计入重试次数，直接重建 Pod；后者照常判定失败 |
| 平台自己检测节点心跳并迁移 | 重复造 node-lifecycle-controller 的轮子 |

**决定**：所有 Job 都带 `podFailurePolicy: Ignore on DisruptionTarget`；Pod 容忍 `not-ready` / `unreachable` 污点的时间从默认的 300 秒缩短到 30 秒，加快驱逐。

不同模式下的恢复路径：

- **native / kueue**：Job 控制器在别的节点重建 Pod，kube-scheduler（或 Kueue）重新放置；
- **platform**：Job 被平台通过 nodeSelector 钉在了原节点上，原节点没了以后新 Pod 会永远 Pending。所以平台调度器检测到
  "已放行的 Job 指向一个不存在的节点"时，会**把 Job 重新挂起**：Job 控制器删除 Pod 并清空 `startTime`，nodeSelector 又变为可修改，
  下一轮调度把它放到别的节点。Kueue 驱逐工作负载也是这个思路。

**实测**（KWOK 集群，platform 模式）：2 卡任务按 Best Fit 放在 node-b，执行 `kubectl delete node node-b` 模拟整机故障。
约 20 秒后 PodGC 清理孤儿 Pod（带 DisruptionTarget），平台日志打出 *node node-b is gone; re-queueing*，
约 35 秒时任务在 node-a 上恢复为 RUNNING，Job 的 `status.failed` 仍然为空（没有消耗重试次数）。

模拟模式下的对应设计（未实现，写在这里供后续参考）：给节点增加 `Ready` 状态，节点下线时把其上的 RUNNING 任务退回 QUEUED，
并保留原来的提交顺序，然后触发一轮调度。

## 后果

- 好处：`docker compose up` 或 `make -C extension deploy-kind` 一条命令就能起来；CI 会真正构建镜像、部署进 kind、通过 API 提交任务验证；故障恢复用的是 K8s 原生机制。
- 代价：Kustomize 不适合参数很多的分发场景；有状态的单写者后端不能直接扩副本。
- 何时推翻：需要分发给外部团队时改用 Helm chart；需要高可用时，后端切到 transaction 模式（PostgreSQL）或加选主。

## 参考

- uv Docker 指南: https://docs.astral.sh/uv/guides/integration/docker/
- Pod failure policy: https://kubernetes.io/docs/concepts/workloads/controllers/job/#pod-failure-policy
- Taint-based evictions: https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/#taint-based-evictions
- Liveness / readiness / startup probes: https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/
- prometheus-fastapi-instrumentator: https://github.com/trallnag/prometheus-fastapi-instrumentator
- NVIDIA DCGM Exporter: https://github.com/NVIDIA/dcgm-exporter
