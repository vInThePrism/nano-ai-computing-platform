# AI 使用说明

## 1. 使用了哪些 AI 工具？

- **Claude Code**（模型 Claude Opus 5.5）：主要工具。用于调研、方案对比、编写代码和测试、在本地 KWOK 集群上调试，
  以及按功能分支提交和开 PR。每个提交带 `Co-Authored-By: Claude` 标记，PR 描述里也注明了生成方式，AI 参与的范围在 Git 历史里可以追溯。
- AI 调研时使用了网页搜索，用来核对开源项目的当前版本和官方文档（Kueue、KWOK、kubebuilder、uv、Vite 等），
  因为这些项目更新很快，模型训练数据里的版本可能已经过时。

## 2. AI 主要协助了哪些工作？

| 阶段 | AI 做了什么 | 我做了什么 |
|---|---|---|
| 需求与方向 | 拆解题目，逐项列出 A / B / C / D 选做方向的可选技术方案和学习价值 | 选择方向 C，定下原则：**尽量复用开源实现；每个选择都要写清楚取舍；关键部分做两种以上实现对比** |
| 调研 | 查阅 Kueue、Volcano、Determined、Slurm、KWOK、fake-gpu-operator 等开源项目的做法和命名 | 判断哪些值得借鉴，例如沿用 Kueue 的 `queueingStrategy` 命名、Slurm 的 EASY backfill 思路 |
| 设计 | 起草 8 份 ADR，每份至少两个候选方案 | 审阅取舍是否站得住 |
| 编码 | 调度核心、API、前端、K8s 后端、两种控制器、部署清单 | 审阅 PR，在面试中负责讲解 |
| 测试 | 6 个必测场景、策略对比、Hypothesis 属性测试、并发和持久化测试、kind 上的 e2e | 确认每个题目要求都有对应的测试 |
| 工程流程 | GitHub Flow、Conventional Commits、PR 模板、CI | 决定合并策略（merge commit，便于按功能回滚） |

## 3. 是否遇到 AI 生成的不合理方案或代码？如何发现和处理？

遇到过。下面都是真实发生、在 Git 历史或 ADR 里有记录的例子。**几乎全部是被测试或真实集群运行发现的，而不是靠"读一遍觉得没问题"。**

**(1) kopf 控制器的定时器导致资源删不掉**（发现方式：在真实集群上手工验证）

AI 最初给 Python 版控制器加了 `@kopf.timer` 做 30 秒定时 resync，单元测试全部通过。但在集群上 `kubectl delete gputask` 时命令卡住不返回。
排查发现：kopf 为了在删除时能停掉定时器，会给**每个** GPUTask 加上 finalizer，控制器不在运行时对象就永远删不掉。
处理：去掉定时器，依赖 `on.resume` 和 Job / Pod 事件触发（提交 `fix(controller): drop kopf timer…`），并把这个坑写进 [ADR-0007](../extension/docs/adr/0007-gputask-controller.md)。
教训：单元测试测的是函数，测不到框架在对象上加了什么东西；控制器必须在真实 apiserver 上验证删除路径。

**(2) Kueue 配额够了，但任务还是会被拆不下的节点"准入"**（发现方式：e2e 场景测试）

AI 第一版的 Kueue 配置只设置了 ClusterQueue 的 GPU 配额（6 张）。在 e2e 测试里构造"node-a 剩 1 张、node-b 剩 2 张"的情况，
提交 3 卡任务：配额上够（3 张空闲），Kueue 准入了，但没有一个节点放得下，Pod 永远 Pending。这违反了"不允许跨节点拆分"的本意，
平台还会把它显示成"运行中"。
处理：启用 Kueue 的 **Topology-Aware Scheduling**，要求整个 PodSet 落在同一个 `kubernetes.io/hostname` 拓扑域里。
修复后实测任务正确地保持排队，原因是 *all pods must fit in a single kubernetes.io/hostname topology domain*。记录在 [ADR-0006](adr/0006-kubernetes-integration.md)。

**(3) FastAPI 依赖注入在启用 `from __future__ import annotations` 后失效**（发现方式：API 测试失败）

AI 把依赖别名（`Annotated[ResourceManager, Depends(...)]`）定义在 `create_app()` 函数内部。由于模块启用了延迟注解求值，
FastAPI 在模块作用域里解析不到这个名字，把 `rm` 当成了必填的查询参数，所有接口都返回 *422 rm: Field required*。
处理：把别名移到模块级。这个错误编译器和类型检查都发现不了，只有跑接口测试才暴露。

**(4) 依赖版本冲突：TypeScript 7 与 openapi-typescript**（发现方式：`npm install` 失败）

AI 按旧知识直接把 `openapi-typescript` 加为开发依赖，但 Vite 8 模板默认的 TypeScript 7 与它要求的 TypeScript 5 peer 依赖冲突。
处理：先搜索确认当前版本状况，然后改为 `npx openapi-typescript@<固定版本>` 在独立环境里生成，并在 CI 里检查生成文件和后端是否一致（[ADR-0005](adr/0005-frontend.md)）。
教训：AI 对快速迭代的工具链的认识可能是过时的，版本相关的结论要查当前文档。

**(5) 测试本身写错了**（发现方式：测试失败后分析原因，而不是改断言让它通过）

演示"两个单写者实例共享一个数据库会出问题"的反例测试，AI 起初断言"会出现超卖"。实际结果是第二个实例写入时触发了数据库的
`UNIQUE(seq)` 约束，抛出 `IntegrityError`。处理：理解真实的失败方式（第二个实例的内存视图是过时的，它根本看不到 GPU 冲突，只是碰巧被提交序号的唯一约束挡住了），
把测试改成断言这个真实行为，并在注释里写清楚（`backend/tests/service/test_concurrency.py::test_two_lock_managers_on_one_db_are_unsafe`）。
这也正是 [ADR-0004](adr/0004-concurrency-and-persistence.md) 里"多副本必须用 transaction 模式"的依据。

**(6) AI 的操作失误：`git stash drop` 丢了一个未提交的文件**

整理分支时 AI 丢弃了一个 stash，里面有还没提交的 `metrics.py`。处理：用 `git fsck --unreachable` 找到悬空的提交，把文件恢复出来。
之后坚持"每完成一部分就提交并推送"，也就是题目对 Git 的要求本身。

## 4. 如何确保项目的核心功能正确？

1. **核心逻辑和 I/O 分离**：调度核心是纯函数，不碰数据库、网络和锁，所以可以被穷尽地测试。
2. **题目的 6 个场景一一对应测试**：`backend/tests/core/test_scenarios.py`，测试名带场景编号，面试官可以逐条对照。
3. **属性测试检查不变量，而不只是举例子**：Hypothesis 状态机生成随机的提交、完成、取消、重复操作序列，每一步之后都检查
   "不超卖、不跨节点、同一张卡不分给两个任务、有空位时队首不会无故等待"（`test_invariants.py`）。这类测试能发现人和 AI 都想不到的操作顺序。
4. **账本"推导而不计数"**：GPU 占用每次从任务状态推导，没有单独的计数器，所以"重复释放"在结构上不可能发生；重复的完成或取消返回 409。
5. **同一套场景在真实 K8s 上再跑一遍**：e2e 测试在 kind 集群上，对 native、kueue、platform 三种模式各跑一遍 6 个场景。
6. **CI 把关，绿了才合并**：ruff、`mypy --strict`、全部测试、前端构建、OpenAPI 类型同步检查、Go 控制器 envtest、镜像构建、Compose 冒烟、
   kind e2e 以及部署后通过 API 提交任务。每个 PR 的描述里写了验证方式。
7. **手工在集群上验证测试覆盖不到的行为**：节点故障恢复（删除节点后任务在另一节点恢复）、RBAC 最小权限（`kubectl auth can-i`）、控制器的删除路径。

**我能解释和维护的边界**：每个模块的设计理由都在 ADR 里，代码结构和 ADR 一一对应。面试时如果要求现场加功能
（例如支持 GPU 型号约束、预估等待时间），入口分别是 `core/placement.py`（过滤节点）和 `core/scheduler.py`（排队位置和 `due_for_completion`）。
