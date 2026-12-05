---
status: accepted
date: 2026-12-05
---

# Git 工作流：GitHub Flow + Conventional Commits + Merge Commit

## 背景与问题

题目要求"使用独立功能分支开发，保留有意义的提交记录，通过 PR 展示核心代码变更和验证情况"。
另外仓库所有者希望以后可以**单独替换或回滚某一个功能**。需要确定分支模型、提交规范和合并策略。

## 决策驱动因素

- 每个功能能被一次性回滚（`git revert` 一个提交就能撤掉整个功能）；
- `main` 上的历史可读，同时保留功能分支里细粒度的提交，方便面试时讲开发过程；
- 规范来自业界通用做法，而不是自创。

## 候选方案

**分支模型**

1. Git Flow（`develop` / `release/*` / `hotfix/*` 多条长期分支）
2. **GitHub Flow**（只有一条长期分支 `main`，所有改动走短命功能分支 + PR）
3. Trunk-Based Development（直接往 `main` 提交小改动，靠 feature flag 隔离）

**合并策略**

1. Squash and merge：一个 PR 压成一个提交
2. Rebase and merge：把分支上的提交逐个线性贴到 `main`
3. **Create a merge commit**（`--no-ff`）：保留分支提交，再加一个合并提交

## 决定

- 分支模型选 **GitHub Flow**。Git Flow 是为"有发布周期、要同时维护多个版本"的软件设计的，
  对一个持续交付的单服务项目来说 `develop` 分支只是多了一次同步，属于为复杂而复杂
  （Git Flow 原作者 Vincent Driessen 在 2020 年的原文更新里也建议持续交付的 Web 应用改用 GitHub Flow）。
  Trunk-Based 要求非常完善的 CI 和 feature flag，且绕过了 PR，不满足题目"通过 PR 展示变更"的要求。
- 合并策略选 **merge commit**：
  - 每个功能在 `main` 上对应**恰好一个合并提交**，回滚只需 `git revert -m 1 <merge-sha>`；
  - 分支内的细粒度提交（先写测试、再实现、再修 bug）完整保留，`git log --first-parent main`
    看到的是"功能级"历史，`git log` 看到的是"开发过程"历史，两种视角都有；
  - Squash 也能一键回滚，但会丢掉开发过程；Rebase 会让一个功能散成多个提交，回滚要找一串 SHA。
- 提交信息遵循 **[Conventional Commits 1.0](https://www.conventionalcommits.org/zh-hans/v1.0.0/)**：
  `feat(scheduler): ...`、`fix(api): ...`、`test: ...`、`docs(adr): ...`、`ci: ...`、`chore: ...`。
  好处是机器可读，可以直接用 release-please / git-cliff 生成 CHANGELOG 和语义化版本号。

### 分支命名

`<type>/<短描述>`，type 与 Conventional Commits 一致，例如 `feat/scheduler-core`、`docs/k8s-design`、`ci/github-actions`。

### PR 规则

- 一个 PR 只做一件事，PR 描述按模板写"改了什么 / 为什么 / 取舍 / 如何验证 / 如何回滚"；
- CI 全绿才允许合并；
- 合并后删除功能分支；
- 每完成一个里程碑打一个 SemVer 标签（`v0.1.0` …）。

### 后果

- 好处：功能级回滚简单；历史同时保留"做了什么"和"怎么做的"。
- 代价：`main` 历史不是线性的，`git log --graph` 会有分叉；需要用 `--first-parent` 看主线。
- 何时推翻：多人高频协作、PR 数量很大时，squash 能让主线更干净，届时可改为 squash + 要求 PR 粒度更小。

## 参考

- GitHub Flow: https://docs.github.com/en/get-started/using-github/github-flow
- A successful Git branching model（含 2020 年作者附注）: https://nvie.com/posts/a-successful-git-branching-model/
- GitHub 合并方式说明: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/about-merge-methods-on-github
- Conventional Commits: https://www.conventionalcommits.org/
