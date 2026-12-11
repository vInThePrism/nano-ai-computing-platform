# 架构决策记录（ADR）

本目录记录项目里每一个"有取舍"的技术决定。格式采用开源社区通用的
[MADR](https://adr.github.io/madr/)（Markdown Architectural Decision Records）模板。

写法约定：

- 一个决定一份文件，编号递增：`NNNN-短标题.md`；
- 必须列出**至少两个**候选方案，并写清楚为什么选这个、放弃那个；
- 决定被推翻时不删除旧文件，而是把状态改成 `superseded by ADR-XXXX`，保留演进历史；
- 新 ADR 从 [`template.md`](template.md) 复制。

0001–0006、0008 属于主线五步；0007、0009–0017 属于故事扩展，文件在 [`extension/docs/adr/`](../../extension/docs/adr/)。

| 编号 | 决定 | 状态 |
|---|---|---|
| [0001](0001-git-workflow.md) | Git 工作流：GitHub Flow + Conventional Commits + Merge Commit | accepted |
| [0002](0002-backend-stack.md) | 后端技术栈：Python + uv + FastAPI，核心与 I/O 分层 | accepted |
| [0003](0003-scheduling-policy.md) | 调度策略：Best Fit + BackfillReserve，可切换 | accepted |
| [0004](0004-concurrency-and-persistence.md) | 并发与持久化：全局锁 + SQLite（默认），数据库事务模式（对比） | accepted |
| [0005](0005-frontend.md) | 前端：React + Vite + antd + TanStack Query，OpenAPI 生成类型，轮询 | accepted |
| [0006](0006-kubernetes-integration.md) | K8s 接入：任务即 Job，原生 / Kueue / 平台自调度三种实现，KWOK 模拟 GPU | accepted |
| [0007](../../extension/docs/adr/0007-gputask-controller.md) | GPUTask Controller：Go（kubebuilder）与 Python（kopf）两种实现 | accepted |
| [0008](0008-deployment-and-operations.md) | 交付与运维：多阶段镜像、Compose、Kustomize、探针、Prometheus、节点故障自愈 | accepted |
| [0009](../../extension/docs/adr/0009-gang-quota-preemption.md) | 资源治理：Indexed Job 表达分布式作业；Gang、Cohort 配额、整作业抢占交给 Kueue | accepted |
| [0010](../../extension/docs/adr/0010-topology-and-dra.md) | 硬件拓扑透传：Kueue TAS（block/rack/host）、机内拓扑感知选卡、DRA 设备约束 | accepted |
| [0011](../../extension/docs/adr/0011-observability-and-sdk.md) | 工程闭环：统一身份模型 + DCGM + GPU 健康控制器 + 根因报告；SDK 从 OpenAPI 生成 | accepted |
| [0012](../../extension/docs/adr/0012-scheduler-plugins.md) | 调度器层：自编译 miniai-scheduler（Coscheduling + GangTopology 打分），对比 1.35 原生 Workload Gang | accepted |
| [0013](../../extension/docs/adr/0013-elastic-provisioning.md) | 弹性伸缩：Kueue ProvisioningRequest 原子扩容，先买齐再准入；对比按 Pending Pod 扩容 | accepted |
| [0014](../../extension/docs/adr/0014-framework-integration.md) | 框架接入：KubeRay RayJob 经 Kueue 统一排队和整体抢占，不重写分布式框架 | accepted |
| [0015](../../extension/docs/adr/0015-multikueue.md) | 多数据中心：MultiKueue 全局队列分发到各机房，各机房保留自己的 Kueue | accepted |
| [0016](../../extension/docs/adr/0016-observability-signals.md) | 可观测性补全：对象反推 OTel trace、身份 join 的 recording rules、带单测的告警、控制器 Events 与 pprof | accepted |
| [0017](../../extension/docs/adr/0017-runtime-and-network-isolation.md) | 运行时与网络隔离：Kata 按信任等级选用且开销计入配额；租户 NetworkPolicy（kind 上真实数据包验证）；RDMA 走 Multus + SR-IOV 旁路 | accepted |
