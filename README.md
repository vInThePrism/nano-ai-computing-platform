# Nano AI Computing Platform（迷你智算平台）

[![CI](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml)

一个简化的 GPU 任务管理与调度平台：在 Web 页面提交 GPU 任务，后端按资源情况调度，页面展示任务状态和每张 GPU 的占用。
同一套 API 有两种后端：**内置的模拟调度器**（默认，不需要 Kubernetes），和**把任务变成真实 Kubernetes Job** 的 K8s 后端（native / Kueue / 平台自调度三种排队方式，在 KWOK 假 GPU 节点上运行并由 CI 验证）。

![Web UI](docs/images/web-ui.png)

## 快速开始

### 0. 前置条件（只装一次）

需要 git、make、[uv](https://docs.astral.sh/uv/getting-started/installation/)（Python 包管理器，会自动下载 Python 3.12）、Node.js 22 和 python3（`demo.sh` 用它格式化 JSON）。macOS 上：

```bash
xcode-select --install                              # git、make（已装过会提示已安装）
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv；装完新开一个终端
brew install node@22 && brew link --force node@22    # 或者用 nvm：nvm install 22
uv --version && node --version && make --version    # 三个都能打印版本就行
```

### 1. 拿到最新代码

仓库是私有的，第一次 clone 推荐用 GitHub CLI（`brew install gh && gh auth login`），它会处理登录：

```bash
cd ~
gh repo clone vInThePrism/nano-ai-computing-platform
# 或者用 HTTPS（会要求输入 GitHub 用户名和 Personal Access Token，不是密码）：
# git clone https://github.com/vInThePrism/nano-ai-computing-platform.git
```

**已经 clone 过**（提示"目标路径已经存在"）就不要再 clone，进目录更新到最新：

```bash
cd ~/nano-ai-computing-platform
git status                 # 有本地改动的话，先 git stash 收起来，否则 pull 可能失败
git switch main
git pull
```

之后所有 `make` 命令都要**在仓库目录里**运行。看到 `No rule to make target` 一般是两种原因：当前目录不是仓库根目录（先 `cd ~/nano-ai-computing-platform`），或者代码太旧（先 `git pull`）。

### 2. 启动

```bash
cd ~/nano-ai-computing-platform
make dev
```

打开 http://localhost:5173 。`make dev` 同时启动后端（http://localhost:8000 ，交互式 API 文档在 `/docs`）和前端，`Ctrl-C` 一起退出。
这是模拟模式：两台节点 node-a(4 卡)、node-b(2 卡)，任务数据存在 `backend/data/miniai.db`，重启后恢复。

只有 Docker 时：`docker compose up --build`，然后打开 http://localhost:8080 。

用命令行走一遍题目的场景（另开一个终端，后端在运行）：

```bash
api=localhost:8000/api/v1
curl -s $api/tasks -H 'content-type: application/json' -d '{"name":"a","gpus":4}'   # RUNNING on node-a
curl -s $api/tasks -H 'content-type: application/json' -d '{"name":"b","gpus":2}'   # RUNNING on node-b
curl -s $api/tasks -H 'content-type: application/json' -d '{"name":"c","gpus":1}'   # QUEUED，带排队原因
curl -s $api/tasks/<a 的 id>/complete -X POST                                        # a 完成，c 自动 RUNNING
curl -s $api/tasks/<a 的 id>/complete -X POST                                        # 409，不会重复释放
curl -s $api/tasks -H 'content-type: application/json' -d '{"name":"d","gpus":5}'   # 422 problem+json
curl -s $api/nodes                                                                   # 每台节点每张卡的占用
```

### 面试演示：`./demo.sh`

上面这组命令做成了一个按回车逐步执行的脚本：自动取出任务 a 的 ID，状态码 2xx 显示绿色、4xx 显示红色，JSON 自动格式化。

开两个终端，**两个都先 `cd` 到仓库目录**：

```bash
# 终端 1：清空旧数据，从 0 负载开始，然后起前后端（保持运行，不要关）
cd ~/nano-ai-computing-platform
make demo-reset && make dev

# 终端 2：等终端 1 出现 "Uvicorn running on http://127.0.0.1:8000" 之后再跑
cd ~/nano-ai-computing-platform
./demo.sh                      # 每按一次回车执行一步，共 8 步
```

| 步 | 动作 | 预期 |
|---|---|---|
| 1 | 提交 a（4 卡） | 201，RUNNING，node-a |
| 2 | 提交 b（2 卡） | 201，RUNNING，node-b，6 张卡全满 |
| 3 | 提交 c（1 卡） | 201，QUEUED，带排队原因和排队位置 |
| 4 | 完成 a | 200，COMPLETED，释放 node-a 的 4 卡 |
| 5 | 看任务列表 | c 已自动 RUNNING（放在 node-a） |
| 6 | 再次完成 a | 409，状态机拒绝，卡的用量不变 |
| 7 | 提交 d（5 卡） | 422 problem+json：大于最大单节点卡数，永远放不下 |
| 8 | 查 `/nodes` | 每台节点每张卡被哪个任务占着，和页面卡位图一致 |

建议分屏：左边浏览器开 http://localhost:5173（另一个标签页开 http://localhost:8000/docs ），右边终端跑脚本。
如果后端里已经有任务，脚本会先提示你重置。`NO_PAUSE=1 ./demo.sh` 不等回车一口气跑完，可以用来提前自检；`API=...` 可以换后端地址。

## 笔试要求对照

| 要求 | 实现 | 在哪里 |
|---|---|---|
| **任务一** 提交任务（名称 + GPU 数） | `POST /api/v1/tasks` | `backend/src/miniai/api/app.py` |
| 只能在一台节点上，不拆分 | 放置时只考虑单台节点的空闲卡；大于最大单节点卡数直接 422 | `backend/src/miniai/core/placement.py`、`core/scheduler.py` |
| 不超额分配 | GPU 占用不记计数器，每次从任务列表推导；状态变化在一把锁（或一个数据库事务）内完成 | `core/scheduler.py`、`service.py` |
| 资源够就 RUNNING，不够就 QUEUED | 每次提交、完成、取消后跑一轮调度 | `core/scheduler.py::schedule` |
| 完成或取消后释放并重新调度 | 同上；状态机保证只释放一次 | `core/models.py::ALLOWED_TRANSITIONS` |
| 查询任务和 GPU 使用 | `GET /tasks`、`/tasks/{id}`、`/nodes`、`/cluster` | `api/app.py` |
| 状态 QUEUED / RUNNING / COMPLETED / CANCELED | 另有 FAILED（只在 K8s 后端出现） | `core/models.py` |
| 模拟执行 | 手动"完成"按钮，或提交时填模拟时长由执行器自动完成；K8s 后端由 KWOK Stage 模拟 | `api/app.py::_run_executor`、`deploy/cluster/kwok-stages.yaml` |
| 调度算法及原因 | **Best Fit 放置 + BackfillReserve 排队**（防碎片、防饿死、小任务可回填）；First/Worst Fit、StrictFIFO、BestEffortFIFO 可切换并有对比测试 | [ADR-0003](docs/adr/0003-scheduling-policy.md) |
| **任务二** 页面：提交、列表、节点使用、完成/取消、异常提示 | React + antd；后端错误统一为 RFC 9457 `problem+json`，页面直接显示 `detail` | `frontend/src/components/`、`backend/src/miniai/api/errors.py` |
| 真实 API 交互 | 前端类型由后端 OpenAPI 生成，CI 检查没有漂移 | `frontend/src/api/`、`make gen-api` |
| **任务三** 6 个场景 + 自动化测试 | 每个场景一条测试，测试名带编号；另有状态机属性测试、并发测试、持久化测试；同样 6 个场景在 3 种 K8s 模式下端到端再跑 | `backend/tests/simulated/test_scenarios.py`、`tests/step5_api/`、`tests/e2e/` |
| **任务四** K8s 设计（5 个问题 + YAML） | 逐题回答并附 Job、Node、Kueue YAML；而且已实现 | [docs/kubernetes.md](docs/kubernetes.md)、[docs/steps/](docs/steps/README.md) |
| **任务五** Git、功能分支、PR、README、可复现 | GitHub Flow + Conventional Commits + merge commit，每个功能一个 PR 并写明验证；CI 必须通过才合并 | [ADR-0001](docs/adr/0001-git-workflow.md)、[PR 列表](https://github.com/vInThePrism/nano-ai-computing-platform/pulls?q=is%3Apr) |

## 代码怎么读：五步

主线按五步搭起来，每一步的代码、测试和验证方法见 **[docs/steps/](docs/steps/README.md)**（先读 **[从第一性原理讲这五步](docs/steps/first-principles.md)**，用人话讲每一步为什么这么做）：

1. [骨架和假集群](docs/steps/step1-skeleton.md)：uv/ruff/mypy/pytest、`/healthz`、Makefile、CI；KWOK 假节点 node-a(4)、node-b(2)
2. [任务变 Job](docs/steps/step2-job.md)：`k8s/job.py`
3. [状态读回、完成、取消](docs/steps/step3-status.md)：`k8s/informer.py`、`k8s/status.py`
4. [Kueue 模式和 TAS](docs/steps/step4-kueue.md)：`k8s/kueue.py`、`deploy/cluster/kueue/`
5. [边界处理和最小页面](docs/steps/step5-api-ui.md)：`api/errors.py`、`frontend/`

测试目录与之一一对应：`backend/tests/step1_skeleton/` … `step5_api/`；模拟调度器的测试在 `backend/tests/simulated/`。

## 架构

```mermaid
flowchart LR
  UI["React 页面<br/>每 2 秒轮询"] -- "REST /api/v1<br/>problem+json 错误" --> API["FastAPI"]
  API --> RM{{"ResourceManager 接口"}}
  RM --> SIM["模拟后端（默认）<br/>锁或事务 + SQLite"]
  RM --> K8S["Kubernetes 后端<br/>informer + Job"]
  SIM --> CORE["调度核心（纯函数）<br/>Best Fit × BackfillReserve"]
  K8S -- "platform 模式" --> CORE
  K8S -- "create / patch / watch" --> JOB["batch/v1 Job<br/>nvidia.com/gpu"]
  JOB -- "native" --> KS["kube-scheduler"]
  JOB -- "kueue" --> KUEUE["Kueue（配额 + TAS）"] --> KS
  KS --> NODES["KWOK 假节点<br/>node-a 4 卡 / node-b 2 卡"]
```

- **调度核心是纯函数**（`backend/src/miniai/core/`）：不做 I/O、不加锁，只回答"这些任务、这些节点，谁该放到哪"。
- **ResourceManager 是唯一的接缝**：API 只认这个接口。`MINIAI_BACKEND=simulated|kubernetes` 选后端，`MINIAI_K8S_MODE=native|kueue|platform` 选 K8s 排队方式。
- **K8s 后端以集群为唯一账本**：任务就是 Job，状态由 Job、Pod、Node（和 Kueue Workload）推导，平台重启不丢东西。

## 技术选型

| 领域 | 选择 | 备选 | 理由 | ADR |
|---|---|---|---|---|
| 后端 | Python 3.12 + FastAPI + uv | Go + Gin、Java + Spring | 贴近 K8s / AI 生态；Pydantic 校验和 OpenAPI 现成；uv 锁文件可复现 | [0002](docs/adr/0002-backend-stack.md) |
| 放置 | Best Fit | First Fit、Worst Fit | 多卡任务为主时碎片最少（对应 kube-scheduler 的 MostAllocated） | [0003](docs/adr/0003-scheduling-policy.md) |
| 排队 | BackfillReserve | StrictFIFO、BestEffortFIFO | 简化版 Slurm EASY backfill：小任务能回填，大任务不会饿死 | [0003](docs/adr/0003-scheduling-policy.md) |
| 并发与持久化 | 全局锁 + SQLite（默认）；数据库事务（对比实现） | Redis 锁、乐观锁、PostgreSQL | 单进程下最简单且正确；事务模式支持多副本共享一个库 | [0004](docs/adr/0004-concurrency-and-persistence.md) |
| 前端 | React + Vite + antd + TanStack Query；openapi-typescript | Vue、手写 fetch、SSE | 组件现成；前后端类型一致由 CI 保证；轮询最简单 | [0005](docs/adr/0005-frontend.md) |
| 假 GPU 集群 | KWOK（kind 或 kwokctl 二进制） | fake-gpu-operator、minikube | 精确造出 4 卡和 2 卡节点，Pod 生命周期可编程，CI 能跑 | [0006](docs/adr/0006-kubernetes-integration.md) |
| 任务对象 | batch/v1 Job | 裸 Pod、JobSet | `suspend` 是所有 K8s 批队列的通用钩子；失败策略、完成跟踪现成 | [0006](docs/adr/0006-kubernetes-integration.md) |
| K8s 排队 | native、Kueue、platform 三种都实现 | 只用 kube-scheduler | 同一套 e2e 对比三者；生产推荐 Kueue | [0006](docs/adr/0006-kubernetes-integration.md) |
| 状态获取 | 自写最小 informer（list + watch + 410 重新 list） | 定时 LIST | 所有 K8s 控制器的标准做法，不压 apiserver | [0006](docs/adr/0006-kubernetes-integration.md) |
| 交付 | 多阶段非 root 镜像 + Compose | Helm | 一条命令起来 | [0008](docs/adr/0008-deployment-and-operations.md) |

## 运行方式

| 方式 | 命令 | 需要 |
|---|---|---|
| 模拟模式（推荐） | `make dev` → http://localhost:5173 | uv、Node.js 22 |
| 模拟模式，分开启动 | `make dev-backend`；另一个终端 `make dev-frontend` | 同上 |
| Docker Compose | `docker compose up --build` → http://localhost:8080 | Docker |
| 接入 K8s（kind） | `make cluster-up`，然后 `MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=kueue make dev`；`kubectl -n miniai get jobs,pods -o wide -w` 观察 | Docker、kind、kubectl |
| 接入 K8s（不需要 Docker） | `make cluster-up-kwok`，其余同上 | kwokctl、kubectl、go、openssl |

切换策略，例如 `MINIAI_PLACEMENT=first-fit MINIAI_QUEUEING=StrictFIFO make dev`。全部配置见 [`backend/src/miniai/settings.py`](backend/src/miniai/settings.py)（环境变量前缀 `MINIAI_`）。`make help` 列出所有命令，`make cluster-down` 清理集群。

## 测试

```bash
make check                                 # ruff + mypy --strict + pytest（150 个测试，需要集群的 7 个默认跳过）
cd frontend && npm run lint && npm run build
make cluster-up && make e2e                # 真实 API Server 上，三种模式各跑一遍
```

| 目录 | 覆盖 |
|---|---|
| `backend/tests/simulated/` | 题目 6 个场景（一一对应）；策略对比（碎片、队头阻塞、饿死、预留、优先级）；Hypothesis 状态机属性测试（随机操作下不超卖、不跨节点、卡号不重复）；并发提交不超卖；两种并发模型；重启恢复 |
| `backend/tests/step1_skeleton/` … `step4_kueue/` | 健康检查和假集群清单；Job 清单；状态映射表；Kueue 指令、排队原因、TAS 配置 |
| `backend/tests/step5_api/` | 通过 HTTP 跑 6 个场景、错误码表（422 / 404 / 409）、指标 |
| `backend/tests/e2e/` | 在 kind 上：6 个场景 × native / kueue / platform；碎片场景下三种模式的原因对比；Kueue 优先级抢占 |

CI（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）每个 PR 跑：后端检查、前端 lint 和构建、OpenAPI 类型同步、kind 上的 e2e、Docker Compose 冒烟测试，以及扩展部分的检查。

## 仓库结构

```text
backend/                  FastAPI 后端（uv）
  src/miniai/core/        调度核心：模型与状态机、放置策略、排队策略（纯函数）
  src/miniai/service.py   模拟后端的两种并发模型；store/ 内存与 SQLite 存储
  src/miniai/k8s/         K8s 后端：job.py（第 2 步）、informer.py / status.py（第 3 步）、kueue.py（第 4 步）、manager.py
  src/miniai/api/         REST API、problem+json 错误（第 5 步）、Prometheus 指标
  tests/                  simulated/、step1_skeleton/ … step5_api/、e2e/
frontend/                 React + Vite + antd
deploy/cluster/           假 GPU 集群：kind / kwokctl 脚本、KWOK 节点和 Stage、Kueue 队列和优先级
docs/                     steps/（五步对照）、kubernetes.md（任务四）、adr/、ai-usage.md
extension/                故事扩展（见下），不影响主线的运行和测试
```

## 已知限制

| 限制 | 影响 | 下一步 |
|---|---|---|
| 不真正执行 GPU 计算 | 任务靠"完成"按钮或模拟时长结束 | 换成真实镜像，删掉 KWOK 的完成 Stage |
| 默认锁模式只允许单个写者 | 后端不能直接扩副本 | `MINIAI_CONSISTENCY=transaction`，或加选主；多机部署换 PostgreSQL |
| K8s 后端页面上的卡号只是展示编号 | K8s API 不暴露 Pod 实际分到哪张物理卡 | 节点侧读 kubelet PodResources API 或 DCGM |
| native 模式不支持平台优先级 | kube-scheduler 不认识平台的优先级 | 映射到 PriorityClass；kueue 模式已映射到 WorkloadPriorityClass |
| Kueue 配额 6 是手写的 | 节点变化后配额和真实容量会对不上 | 配额和容量联动见 extension 的 ProvisioningRequest |
| 模拟后端没有"节点下线" | 节点故障恢复只在 K8s 后端实现和验证 | 设计见 [ADR-0008](docs/adr/0008-deployment-and-operations.md) |
| BackfillReserve 是简化版 | 预留节点上的零散空卡会闲置一段时间 | 有可靠的预计时长后做完整的 EASY backfill |
| 没有预估等待时间 | 页面只显示排队位置和原因 | 需要任务时长估计 |
| 前端轮询（2 秒） | 最多 2 秒延迟 | 规模大时换 SSE |
| 没有认证、多租户和配额 | 任何人都能提交和取消任何任务 | 接 OIDC；多租户配额见 extension（Kueue Cohort） |
| e2e 需要集群 | `make check` 默认跳过 7 个集群测试 | CI 的 `e2e-kubernetes` 任务在 kind 上跑 |

## 扩展：一家 AI 公司的一天

在主线之上，[`extension/`](extension/README.md) 放着面向"训推混部的五场事故"故事的更多实现：4×8 H800 调度实验室、多机 Gang、Cohort 借用与收回、调度器插件、TAS 机柜级拓扑与 DRA、ProvisioningRequest 弹性、可观测性、GPUTask CRD 控制器、SDK 和 CLI，以及 `make -C extension story` 演示。它是未来方向的备选实现，依赖主线但不修改主线。调研文档见 [extension/docs/future-extension.md](extension/docs/future-extension.md)。

其他文档：[Kubernetes 设计说明（任务四）](docs/kubernetes.md) · [ADR 索引](docs/adr/README.md) · [AI 使用说明](docs/ai-usage.md) · [开发约定](CONTRIBUTING.md)

## 许可证

[Apache-2.0](LICENSE)
