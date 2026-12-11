# 五步实现对照表

主线代码按"五步"组织：每一步的实现、测试、验证方法都能在下表里直接找到。

> 想先弄懂**每一步为什么要这么做**，读 [从第一性原理讲这五步](first-principles.md)：用人话讲从"我要 4 张卡"到"任务在 node-a 上跑着"之间发生了什么。下表是查文件用的。
Python 包不能按步骤物理拆目录（会把 `job.py` 这种被多个步骤复用的模块拆碎），所以采用的组织方式是：

- **代码**：按步骤拆成职责单一的模块（`k8s/job.py` 是第 2 步，`k8s/status.py`、`k8s/informer.py` 是第 3 步，`k8s/kueue.py` 是第 4 步，`api/errors.py` 是第 5 步），每个文件开头的 docstring 写明 `STEP n`；跨步骤的文件（`api/app.py`、`k8s/manager.py`）在文件头列出"哪个函数属于哪一步"。
- **测试**：按步骤分目录，`backend/tests/step1_skeleton/` … `step5_api/`，外加 `simulated/`（模拟模式，题目任务一、三）和 `e2e/`（真实 API Server 上的三种模式）。
- **文档**：本目录每步一页。

| 步骤 | 做什么 | 代码 | 测试 / 验证 |
|---|---|---|---|
| [1 骨架和假集群](step1-skeleton.md) | uv + ruff + mypy + pytest；FastAPI `/healthz`；Makefile 统一入口；CI；KWOK 假节点 node-a(4)、node-b(2) 和"打注解才完成"的 Stage | `backend/pyproject.toml`、`backend/src/miniai/api/app.py`、`backend/src/miniai/settings.py`、`Makefile`、`.github/workflows/ci.yml`、`deploy/cluster/{gpu-nodes.yaml,kwok-stages.yaml,up-kwok.sh,up-kind.sh,versions.env,down.sh}` | `backend/tests/step1_skeleton/`；`make check`；集群上 `kubectl get nodes` 看到 4 和 2 张卡 |
| [2 任务变 Job](step2-job.md) | `POST /tasks` 校验后创建 `batch/v1` Job（`nvidia.com/gpu` limit），`GET /tasks` 列出；任务 ID 放标签，名称、优先级放注解 | `backend/src/miniai/k8s/job.py`、`k8s/manager.py::submit`、`api/app.py`、`settings.py` | `backend/tests/step2_job/`；集群上 4 卡落 node-a |
| [3 状态读回、完成、取消](step3-status.md) | list-watch 缓存 Job/Pod/Node，推导 QUEUED / RUNNING / COMPLETED / CANCELED / FAILED；完成 = 给 Pod 打注解触发 KWOK Stage；取消 = 给 Job 打注解 + 挂起保留 / `activeDeadlineSeconds: 1`，**不删 Job** | `backend/src/miniai/k8s/informer.py`、`k8s/status.py`、`k8s/manager.py::complete/cancel` | `backend/tests/step3_status/`（状态映射表）；`backend/tests/e2e/`：4+2+1，完成 4 卡后第 3 个自动 RUNNING |
| [4 Kueue 模式和 TAS](step4-kueue.md) | Job 挂起创建并带队列标签，Kueue 按配额准入；ResourceFlavor 绑 Topology，`podset-required-topology: kubernetes.io/hostname` 约束单节点；排队原因取自 Workload 条件；StrictFIFO / BestEffortFIFO；另有第三种实现 platform 模式 | `backend/src/miniai/k8s/kueue.py`、`k8s/manager.py::_queue_reasons / reconcile_platform`、`deploy/cluster/kueue/`、`deploy/cluster/priorities.yaml`、`deploy/cluster/kueue-local.sh`、`settings.py`（`MINIAI_K8S_MODE`） | `backend/tests/step4_kueue/`；e2e 同一套场景三种模式都过；"node-a 剩 1、node-b 剩 2，提交 3 卡"对比 |
| [5 边界处理和最小页面](step5-api-ui.md) | 非法请求 422、重复完成/取消 409、不存在 404，统一 RFC 9457 problem+json；React 页面：提交、列表、GPU 卡位、完成和取消 | `backend/src/miniai/api/errors.py`、`api/schemas.py`、`api/app.py`、`frontend/` | `backend/tests/step5_api/`（错误码表）；e2e；浏览器里手点 |

**模拟模式**（默认启动方式，不需要 K8s）是题目任务一的直接实现：`backend/src/miniai/core/`（纯函数调度核心：Best Fit 放置 + BackfillReserve 排队）、`service.py`（锁 / 事务两种并发模型）、`store/`（SQLite）。它和第 2–4 步的 Kubernetes 后端实现同一个 `ResourceManager` 接口，所以第 5 步的 API 和页面对两种后端完全一样。测试在 `backend/tests/simulated/`。

题目要求 ↔ 实现的完整对照见 [README](../../README.md#笔试要求对照)。故事线（"一家 AI 公司的一天"）相关的多机作业、Cohort、调度器插件、DRA、弹性、可观测等实现不在五步里，统一放在 [`extension/`](../../extension/README.md)。
