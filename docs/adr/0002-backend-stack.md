---
status: accepted
date: 2026-12-05
---

# 后端技术栈：Python 3.12 + uv + FastAPI，调度核心与 I/O 分层

## 背景与问题

后端要提供任务管理 API，并且以后要对接 Kubernetes API。题目最后说明面试会要求"现场解释代码、定位问题、增加功能"，
所以**作者能最快读懂和修改**是第一约束，其次是 K8s 生态的契合度。

## 决策驱动因素

- 现场改代码的速度（作者最熟悉 Python）；
- 对接 K8s 的官方客户端是否成熟；
- 面试官复现成本（一条命令装好依赖）；
- 调度核心要能脱离 Web 框架单独测试。

## 候选方案

| 方案 | K8s 客户端 | 优点 | 缺点 |
|---|---|---|---|
| **Python + FastAPI** | `kubernetes`（官方）、`kopf`（Operator 框架） | 作者最熟；pydantic 校验 + 自动 OpenAPI；AI/训练平台生态（Ray、KubeRay 周边、MLflow）大量使用 Python | GIL；在 K8s 控制器领域不是主流 |
| Go + Gin / net/http | `client-go`、`controller-runtime`（K8s 本身就是 Go） | K8s 生态母语；单二进制部署；并发原语好 | 作者写得慢，现场改代码风险高 |
| Java + Spring Boot | fabric8 | 企业常用 | 样板代码多，启动慢 |
| Node + NestJS | `@kubernetes/client-node` | 前后端同语言 | 与 AI Infra 生态距离最远 |

**依赖管理**：pip + requirements.txt / Poetry / **uv**。

## 决定

- **Python 3.12 + FastAPI**。决定性因素是"能讲清楚、能现场改"。Go 的优势集中在写 Controller，
  这部分在 ADR-0007 单独评估，必要时 Controller 用 Go 另写一份做对比，而不是让整个后端迁就它。
- **uv**（Astral 出品，Rust 实现）：一个工具管 Python 版本、虚拟环境和锁文件（`uv.lock`），
  比 pip 快一到两个数量级，CI 里 `uv sync --locked` 保证和本地完全一致的依赖。Poetry 也能锁版本，但更慢，
  且不管理 Python 解释器本身。
- **工具链**：ruff（lint + format，取代 flake8/isort/black）、mypy `--strict`、pytest + Hypothesis。
- **分层**：`core/` 只有纯逻辑，没有任何 I/O；Web 层和存储层在外面。这借鉴了 Determined 把
  `agentrm`（自管节点）和 `kubernetesrm`（交给 K8s）做成同一接口两种实现的结构：调度核心可以独立测试，
  也可以在 K8s 模式下被整体替换掉。

### 后果

- 好处：现场改功能快；核心逻辑单测毫秒级完成；后续可以平滑增加 K8s 资源管理器。
- 代价：若要写生产级 Controller，Python（kopf）不如 Go（controller-runtime）主流。
- 何时推翻：团队主力语言是 Go，或者需要和 K8s 代码深度复用类型定义时。

## 参考

- uv: https://docs.astral.sh/uv/
- FastAPI: https://fastapi.tiangolo.com/
- Determined 资源管理器分层：`master/internal/rm/agentrm`、`master/internal/rm/kubernetesrm`
