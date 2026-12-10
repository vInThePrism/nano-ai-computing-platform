# Nano AI Computing Platform（迷你智算平台）

[![CI](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml)

一个简化的 GPU 任务管理与调度平台。用户在 Web 页面提交 GPU 任务，系统按资源情况调度执行，并展示任务状态和集群 GPU 使用情况。

必做部分全部完成。选做方向选了 **C：云原生与基础设施**，并且不只写文档，而是真的接入 Kubernetes：
同一个平台既可以用内置的模拟调度器运行，也可以把任务变成真实的 K8s Job，交给集群执行。
**每一个有取舍的技术决定都写成了 [ADR](docs/adr/README.md)**，关键部分实现了两种以上的方案，供对比。

![Web UI](docs/images/web-ui.png)

## 目录

- [功能一览](#功能一览)
- [架构](#架构)
- [技术选型与取舍](#技术选型与取舍)
- [快速开始](#快速开始)
- [测试](#测试)
- [仓库结构](#仓库结构)
- [已知限制](#已知限制)
- 其他文档：[面试主线：一家 AI 公司的一天（`make story`）](docs/story.md) · [调度实验室：讲解 ↔ 代码 ↔ 演示](docs/scheduling-lab.md) · [Kubernetes 设计说明（任务四）](docs/kubernetes.md) · [AI 使用说明](docs/ai-usage.md) · [ADR 索引](docs/adr/README.md) · [开发约定](CONTRIBUTING.md)

## 功能一览

| 题目要求 | 实现 |
|---|---|
| 任务一：调度 | 两节点 node-a(4)、node-b(2)，不跨节点、不超卖；状态 QUEUED / RUNNING / COMPLETED / CANCELED（K8s 模式另有 FAILED）；完成或取消后释放 GPU 并重新调度 |
| 调度算法 | 默认 **Best Fit 放置 + BackfillReserve 排队**（防碎片、防饿死、防队头阻塞），另有 First Fit / Worst Fit、StrictFIFO / BestEffortFIFO 可切换，并有对比测试（[ADR-0003](docs/adr/0003-scheduling-policy.md)） |
| 任务二：前后端 | React + antd 页面：提交、任务列表（筛选、排序、排队位置、排队原因）、GPU 卡位图、完成和取消（带二次确认）、错误提示；后端 FastAPI REST API，错误统一为 RFC 9457 `problem+json` |
| 任务三：正确性 | 6 个必测场景各有测试，另有 Hypothesis 状态机属性测试（随机操作序列下不变量始终成立）、并发测试、持久化恢复测试；同一套 6 个场景在 3 种 K8s 模式下用真实 apiserver 端到端再跑一遍 |
| 任务四：K8s 设计 | [docs/kubernetes.md](docs/kubernetes.md) 回答 5 个问题，附 YAML；并且已经实现并在 CI 中验证 |
| 任务五：Git | GitHub Flow、功能分支、Conventional Commits、每个功能一个 PR（含取舍和验证说明）、merge commit 便于按功能回滚，CI 必须通过才合并（[ADR-0001](docs/adr/0001-git-workflow.md)） |
| 方向 C：Docker | 前后端多阶段、非 root 镜像；`docker compose up` 一键启动 |
| 方向 C：部署到 K8s | Kustomize base + 两个 overlay，最小权限 RBAC，三种探针 |
| 方向 C：Controller | `GPUTask` CRD，**Go（kubebuilder）和 Python（kopf）两种实现**（[ADR-0007](docs/adr/0007-gputask-controller.md)） |
| 方向 C：节点故障 | `podFailurePolicy` + 平台重新排队，实测删除节点后任务约 35 秒在另一节点恢复（[ADR-0008](docs/adr/0008-deployment-and-operations.md)） |
| 方向 C：监控 | `/healthz`、`/readyz`、`/metrics`（HTTP 指标 + GPU 分配、队列等待等领域指标） |
| **调度实验室** | 4×8 H800、2 机柜、2 租户 Cohort 的模拟集群上，9 个可运行、可演示的场景：Gang 死锁 vs 整作业准入、Cohort 借用与收回、整作业抢占 vs 原生 Pod 级抢占、机柜级拓扑准入（Kueue TAS）、机内 NVLink 选卡回放实验、DRA（GPU + RDMA 网卡同 PCIe Root）、XID 故障到作业的根因报告、抢占者反查（[讲解对照](docs/scheduling-lab.md)，ADR [0009](docs/adr/0009-gang-quota-preemption.md) / [0010](docs/adr/0010-topology-and-dra.md) / [0011](docs/adr/0011-observability-and-sdk.md)） |
| 训练作业 API / SDK / CLI | `/api/v1/training-jobs`（提交、列表、诊断、时间线）+ dcgm 格式指标；Python SDK 从 OpenAPI 生成，`miniai` CLI（[sdk/python](sdk/python/README.md)） |
| 顺带：方向 A | 两种并发模型（单写者锁 / 数据库事务，后者支持多副本），SQLite 持久化，重启后恢复（[ADR-0004](docs/adr/0004-concurrency-and-persistence.md)） |

## 架构

```mermaid
flowchart LR
  subgraph Browser
    UI["React + antd<br/>TanStack Query 每 2s 轮询"]
  end
  subgraph Backend["FastAPI 后端"]
    API["REST API /api/v1<br/>problem+json 错误"]
    RM{{"ResourceManager 接口"}}
    SIM["SimulatedResourceManager<br/>锁 + 内存调度器"]
    TX["TransactionalResourceManager<br/>每个请求一个数据库事务"]
    K8S["KubernetesResourceManager<br/>informer + Job"]
    CORE["调度核心（纯函数，无 I/O）<br/>Placement × Queueing"]
    DB[("SQLite<br/>WAL")]
    MET["/metrics /healthz /readyz"]
  end
  subgraph Cluster["Kubernetes（kind + KWOK）"]
    JOB["batch/v1 Job<br/>nvidia.com/gpu"]
    KUEUE["Kueue（kueue 模式）"]
    KS["kube-scheduler"]
    NODES["node-a 4×GPU<br/>node-b 2×GPU（KWOK 假节点）"]
    CRD["GPUTask CRD<br/>Go / kopf 控制器"]
  end
  UI -- "openapi-fetch<br/>（类型由 OpenAPI 生成）" --> API
  API --> RM
  RM --> SIM & TX & K8S
  SIM --> CORE
  TX --> CORE
  SIM & TX --> DB
  K8S -- "platform 模式" --> CORE
  K8S -- "create / patch / watch" --> JOB
  JOB --> KUEUE --> KS --> NODES
  CRD -- "owns" --> JOB
```

要点：

- **调度核心是纯函数**（`backend/src/miniai/core/`）：没有 I/O，没有锁，只回答"现在这些任务、这些节点，谁该放到哪"。
  GPU 占用不记计数器，而是**每次从任务列表推导**，所以不可能出现"计数器和任务不一致"导致的重复释放或超卖。
- **ResourceManager 是唯一的接缝**：API 层只认这个接口，背后可以换成三种实现。
  模拟模式用 `MINIAI_CONSISTENCY=lock|transaction` 选择并发模型；`MINIAI_BACKEND=kubernetes` 时任务变成 K8s Job。
- **Kubernetes 模式有三种排队实现**（`MINIAI_K8S_MODE`）：`native`（直接交给 kube-scheduler）、`kueue`（交给 Kueue 准入）、
  `platform`（默认：挂起 Job，由上面的调度核心决定何时放行、放到哪个节点）。详见 [docs/kubernetes.md](docs/kubernetes.md)。

## 技术选型与取舍

每一项的完整对比在对应 ADR 里，这里只列结论和一句话理由。

| 领域 | 选择 | 主要备选 | 为什么 | ADR |
|---|---|---|---|---|
| 后端 | Python 3.12 + **FastAPI** + uv | Go + Gin、Java + Spring Boot | 和 K8s / AI 生态都贴近；Pydantic 校验和 OpenAPI 免费得到；uv 锁文件可复现 | [0002](docs/adr/0002-backend-stack.md) |
| 放置 | **Best Fit**（First / Worst Fit 可切换） | First Fit、Worst Fit | 多卡任务为主时碎片最少，对应 Determined BestFit、kube-scheduler MostAllocated | [0003](docs/adr/0003-scheduling-policy.md) |
| 排队 | **BackfillReserve**（StrictFIFO / BestEffortFIFO 可切换） | 严格 FIFO、纯回填 | 简化的 Slurm EASY backfill：小任务能回填，大任务不会饿死 | [0003](docs/adr/0003-scheduling-policy.md) |
| 并发 | **全局锁 + 单写者**（默认），**数据库事务**（对比实现） | Redis 分布式锁、乐观锁 | 单进程下最简单且正确；事务模式让多副本共享一个库也安全 | [0004](docs/adr/0004-concurrency-and-persistence.md) |
| 持久化 | **SQLite（WAL）** | 纯内存、PostgreSQL | 零依赖可重启恢复；`BEGIN IMMEDIATE` 提供写串行化 | [0004](docs/adr/0004-concurrency-and-persistence.md) |
| 前端 | React 19 + Vite + **antd** + TanStack Query；**openapi-typescript** 生成类型 | Vue、手写 fetch、SSE / WebSocket | 组件现成；前后端类型由 OpenAPI 保证一致，CI 校验没有漂移；轮询最简单可靠 | [0005](docs/adr/0005-frontend.md) |
| 本地 GPU 集群 | kind + **KWOK** 假 GPU 节点 | fake-gpu-operator、minikube | 精确造出 4 卡和 2 卡节点，Pod 生命周期可编程，CI 能跑 | [0006](docs/adr/0006-kubernetes-integration.md) |
| 任务对象 | **batch/v1 Job** | 裸 Pod、JobSet、PyTorchJob | `suspend` 是所有 K8s 批队列的通用机制；不跨节点所以不需要 JobSet | [0006](docs/adr/0006-kubernetes-integration.md) |
| K8s 排队 | **platform**（默认）、**Kueue**、native 三种 | 只用 kube-scheduler | 三种都实现并跑同一套 e2e；生产推荐 Kueue | [0006](docs/adr/0006-kubernetes-integration.md) |
| 状态获取 | 自写最小 **informer**（list + watch + 410 重新 list） | 定时 LIST、Events | 所有 K8s 控制器的标准做法，不压 apiserver | [0006](docs/adr/0006-kubernetes-integration.md) |
| Controller | **Go（kubebuilder / controller-runtime）** 与 **Python（kopf）** | Java Operator SDK、metacontroller | Go 是社区主流，测试用 envtest；kopf 用于对比开发体验和陷阱 | [0007](docs/adr/0007-gputask-controller.md) |
| 交付 | 多阶段镜像 + **Compose** + **Kustomize** | Helm、Tilt / Skaffold | 无额外工具，一条命令启动 | [0008](docs/adr/0008-deployment-and-operations.md) |
| 监控 | prometheus-fastapi-instrumentator + 抓取时计算的自定义 Collector | 在业务代码里维护 gauge | 指标从真实状态推导，不会漂移 | [0008](docs/adr/0008-deployment-and-operations.md) |
| 节点故障 | **podFailurePolicy** + 平台重新排队 | 提高 backoffLimit | 区分"基础设施故障"和"代码失败" | [0008](docs/adr/0008-deployment-and-operations.md) |

## 快速开始

### 方式一：Docker Compose（推荐，只需要 Docker）

```bash
git clone https://github.com/vInThePrism/nano-ai-computing-platform.git
cd nano-ai-computing-platform
make up            # 等价于 docker compose up --build
```

打开 http://localhost:8080 。这是模拟模式：内置调度器，数据存在 Docker 卷里的 SQLite 中，重启容器后任务和 GPU 分配都会恢复。

### 方式二：本地开发模式（需要 [uv](https://docs.astral.sh/uv/) 和 Node.js 22）

```bash
make dev-backend   # http://localhost:8000，交互式 API 文档在 /docs
make dev-frontend  # 另开一个终端：http://localhost:5173（/api 代理到 8000）
```

切换策略，例如：`MINIAI_PLACEMENT=first-fit MINIAI_QUEUEING=StrictFIFO make dev-backend`。全部配置见
[`backend/src/miniai/settings.py`](backend/src/miniai/settings.py)（环境变量前缀 `MINIAI_`）。

### 方式三：接入 Kubernetes（需要 Docker、kind、kubectl）

```bash
make cluster-up                                   # kind + KWOK 假 GPU 节点（node-a 4 卡、node-b 2 卡）+ Kueue
MINIAI_BACKEND=kubernetes make dev-backend        # 平台在集群外运行，任务变成 Job
MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=kueue make dev-backend   # 或交给 Kueue 排队
kubectl -n miniai get jobs,pods -o wide -w        # 观察任务
```

把平台本身也部署进集群：`make deploy-kind`，然后 `kubectl -n miniai port-forward svc/frontend 8080:80`。

试用 GPUTask Controller：

```bash
cd controllers/go-gputask && make install run     # 安装 CRD，在本机运行 Go 控制器
kubectl apply -f config/samples/                  # 另开一个终端
kubectl -n miniai get gputasks                    # NAME  GPUS  PHASE  NODE ...
# 或者用 Python 实现：cd backend && uv run --extra controller kopf run -m miniai.controller.gputask_kopf -n miniai
```

面试主线演示：`make story PAUSE=1`（训推混部的一天，五场事故，每场先惨剧后救场，讲稿见 [docs/story.md](docs/story.md)）。

调度实验室演示：`make demo`（全部场景）或 `make demo DEMO=gang PAUSE=1`（单个场景、每步停顿），讲解对照见 [docs/scheduling-lab.md](docs/scheduling-lab.md)。

没有 Docker？`make cluster-up-lite` 用 KWOK 的二进制控制面在本机起一个集群，Kueue 从源码编译后作为本地进程运行，并装好调度实验室。`make cluster-down` 清理。

## 测试

```bash
make check        # ruff + mypy --strict + pytest（CI 跑的就是这个）
make test         # 只跑后端测试（带覆盖率）
cd frontend && npm run lint && npm run build
```

当前：**141 个测试通过**，3 个 e2e 测试默认跳过（需要集群）。

| 层次 | 文件 | 覆盖 |
|---|---|---|
| 必测场景 | `backend/tests/core/test_scenarios.py` | 题目任务三的 6 个场景，一一对应，测试名带编号 |
| 策略对比 | `backend/tests/core/test_policies.py` | 碎片（Best Fit vs First Fit）、队头阻塞（StrictFIFO）、饿死（BestEffortFIFO）、预留（BackfillReserve）、优先级 |
| 属性测试 | `backend/tests/core/test_invariants.py` | Hypothesis 状态机：随机的提交、完成、取消序列下，"不超卖、不跨节点、卡号不重复、有空位不闲置"始终成立 |
| API | `backend/tests/api/test_api.py` | REST 接口、错误码（400 / 404 / 409 / 422）、指标 |
| 并发与持久化 | `backend/tests/service/` | 多线程并发提交不超卖；两种并发模型对比（含一个演示"两个锁实例共享一个库会出错"的反例测试）；重启恢复 |
| K8s 清单 | `backend/tests/k8s/test_objects.py` | Job 清单生成、状态映射、节点故障时不判定失败 |
| K8s 端到端 | `backend/tests/e2e/test_k8s_modes.py` | 在真实 apiserver 上，native / kueue / platform 三种模式各跑 6 个场景：`make cluster-up && make e2e` |
| 控制器 | `controllers/go-gputask/internal/controller/`、`backend/tests/controller/` | Go：envtest + 表驱动；kopf：同一张状态表 |

CI（`.github/workflows/ci.yml`）每个 PR 会跑：后端检查、前端 lint 和构建、OpenAPI 类型是否同步、Go 控制器 envtest、
构建镜像并对 Compose 做冒烟测试、在 kind 上跑三种模式的 e2e，最后把平台部署进 kind，通过 API 提交任务验证。

## 仓库结构

```text
backend/                 FastAPI 后端（uv 管理）
  src/miniai/core/       调度核心：模型、放置策略、排队策略（纯函数）
  src/miniai/store/      内存 / SQLite 存储
  src/miniai/service.py  两种并发模型的 ResourceManager
  src/miniai/k8s/        Kubernetes 后端：Job 清单、informer、三种模式
  src/miniai/controller/ GPUTask 控制器的 kopf 实现
  src/miniai/api/        REST API、OpenAPI 导出、Prometheus 指标
  tests/                 单元、属性、并发、持久化、e2e 测试
frontend/                React + Vite + antd
controllers/go-gputask/  GPUTask 控制器的 Go 实现（kubebuilder）
deploy/cluster/          本地集群：kind / KWOK 脚本、假 GPU 节点、KWOK Stage、Kueue 队列
deploy/k8s/              平台自身的 Kustomize 部署清单
docs/                    ADR、K8s 设计说明、AI 使用说明
```

## 已知限制

| 限制 | 影响 | 下一步 |
|---|---|---|
| 不真正执行 GPU 计算 | 任务通过"完成"按钮、模拟时长（模拟模式的执行器或 KWOK Stage）结束 | 换成真实镜像，删除 KWOK 的完成 Stage 即可 |
| 默认 lock 模式只允许单个写者 | 后端不能直接扩副本（部署清单为此用了 `replicas: 1` + `Recreate`） | 切到 `MINIAI_CONSISTENCY=transaction`，或加 Lease 选主；多机部署换 PostgreSQL |
| `MINIAI_STORE=memory` 时重启即丢失 | 只用于测试 | 默认就是 SQLite |
| K8s 模式下页面上的 GPU 卡号只是展示用编号 | K8s API 不暴露 Pod 实际分到的物理卡（由 device plugin 决定） | 节点侧通过 kubelet PodResources API 或 DCGM 获取 |
| native 模式不支持平台优先级 | kube-scheduler 不认识我们的 priority | 映射到 PriorityClass |
| 模拟模式没有"节点下线"的概念 | 节点故障恢复只在 K8s 模式中实现和验证 | 设计写在 ADR-0008：节点下线时把其上任务退回队列，保留原提交顺序 |
| BackfillReserve 是简化版 EASY backfill | 预留节点上的零散空卡会闲置一段时间 | 有可靠的预计运行时长后，实现完整的 EASY backfill |
| 没有预估等待时间 | 页面只显示排队位置和原因 | 需要任务时长估计，与上一条一起做 |
| 前端轮询（2 秒） | 有最多 2 秒延迟 | 规模大时换 SSE |
| 没有认证、多租户和配额 | 任何人都能提交和取消任何任务 | 接 OIDC；配额可直接用 Kueue 的 ClusterQueue / Cohort |
| Docker 镜像只在 CI 中构建验证 | 开发沙箱不能运行 Docker | 已由 CI 的 images / compose-smoke / deploy-kind 步骤覆盖 |

## 许可证

[Apache-2.0](LICENSE)
