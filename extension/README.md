# extension：一家 AI 公司的一天（未来方向的备选实现）

主线（仓库根目录）只做笔试要求的"单租户、整数卡、两台节点"，按[五步](../docs/steps/README.md)组织。
这个目录放的是在主线之上、围绕"训推混部的五场事故"故事做的更多实现。它们是**未来方向的备选**：

- 依赖主线的 `miniai` 包（Job 清单、状态映射、informer、调度核心），**不修改主线**；
- 主线的运行、测试和 CI 不依赖这里的任何东西；
- 这里的东西有自己的 Makefile、Python 包、测试和 CI 任务。

先读调研：**[docs/future-extension.md](docs/future-extension.md)**：从"平台现在会什么"出发，列出真实世界的输入和要做的决定，再逐项给出业界的两种思路、代价和建议。下面的代码就是其中建议方案的原型。

## 五场事故 ↔ 代码

| 时间 | 事故 | 中间件 | 代码 / 清单 |
|---|---|---|---|
| 09:00 | 早高峰推理要卡，训练霸占不还（潮汐） | Kueue Cohort 共享池 + 整作业收回 | `deploy/cluster/lab/kueue.yaml`、`backend/src/miniai_ext/lab/scenarios.py`（`tide`、`cohort`） |
| 12:00 | 推理把每台机器都用一点，8 卡训练放不下（碎片） | 调度器装箱打分（MostAllocated）+ MIG 原理 | `deploy/cluster/scheduler/config.yaml`、`scheduler/`（Go 插件）、场景 `fragmentation` |
| 23:00 | 两个多机训练各占一半、互相等待（Gang 死锁） | Kueue 整作业准入 / Coscheduling / 1.35 Workload API | `backend/src/miniai_ext/workloads.py`、场景 `gang`、`gang-layers` |
| 02:00 | 卡凑齐了但跨机柜、没有 NVLink（拓扑盲区） | Kueue TAS（rack）+ DRA + RDMA | `deploy/cluster/lab/{kueue,dra}.yaml`、`deploy/cluster/network/`、场景 `topology`、`dra`、`rack-packing` |
| 04:00 | 云上买卡买一半；卡坏了不知道是哪张 | ProvisioningRequest + DCGM / OTel 统一身份 | `deploy/cluster/autoscaling/`、`backend/src/miniai_ext/lab/{autoscaler,observability,tracing}.py`、`deploy/observability/` |

完整讲稿：[docs/story.md](docs/story.md)；讲解 ↔ 代码 ↔ 演示 ↔ 测试的逐段对照：[docs/scheduling-lab.md](docs/scheduling-lab.md)；
取舍记录：[docs/adr/](docs/adr/)（0007 GPUTask Controller、0009–0017）。

## 目录

```text
backend/                  Python 包 miniai_ext（uv 项目，依赖 ../backend 的 miniai）
  src/miniai_ext/lab/     调度实验室：集群读写、9+ 个场景、make story 的五幕、FakeCloud、FakeDcgm、OTel
  src/miniai_ext/workloads.py   多机 TrainingJob -> Indexed Job / Kueue / Coscheduling / Workload API
  src/miniai_ext/training.py    /api/v1/training-jobs（提交、诊断、时间线、dcgm 格式指标）
  src/miniai_ext/controller/    GPUTask CRD 控制器的 kopf 实现
  src/miniai_ext/app.py         主线 API + training-jobs 路由
  tests/                  场景（需要集群）、训练作业 API、workloads、控制器、可观测配置
controllers/go-gputask/   GPUTask CRD 控制器的 Go 实现（kubebuilder，envtest）
scheduler/                miniai-scheduler：Coscheduling + GangTopology 打分插件（Go）
sdk/python/               从 OpenAPI 生成的 Python SDK + miniai CLI
deploy/cluster/           实验室集群：up-kind.sh / up-kwok.sh / down.sh（先调主线脚本再叠加）、
                          lab/（4×8 H800、2 机柜、2 租户、DRA）、multikueue/、network/、runtime/、
                          autoscaling/、scheduler/、kuberay-local.sh、scheduler-local.sh、kueue-config-extra.yaml
deploy/k8s/               平台自身部署进集群的 Kustomize 清单
deploy/observability/     Prometheus 规则（promtool 单测）、Grafana 看板
docs/                     story.md、scheduling-lab.md、future-extension.md、adr/
```

## 运行

在仓库根目录执行（或 `cd extension` 后去掉 `-C extension`）：

```bash
make -C extension check            # 扩展的 lint + mypy + 单元测试（不需要集群）
make -C extension story OFFLINE=1  # 不需要集群：只跑离线回放部分

make -C extension cluster-up       # kind：主线集群 + 实验室 + KubeRay + miniai-scheduler（需要 Docker、kind、go）
make -C extension cluster-up-lite  # 不需要 Docker：KWOK 二进制控制面 + 本地进程 Kueue + 实验室 + MultiKueue
make -C extension story            # 09:00 -> 04:00 五场事故，每场先惨剧后救场
make -C extension story ACT=2300 DEEP=1 PAUSE=1
make -C extension demo DEMO=gang PAUSE=1
make -C extension e2e              # 全部场景作为测试跑
make -C extension cluster-down
```

`story` 参数：`PAUSE=1` 每一步等回车；`ACT` 可选 `0900`、`1200`、`2300`、`0200`、`0400`；`DEEP=1` 加跑追问场景；`OFFLINE=1` 只跑离线回放。

在全新机器上从零跑通 `make story` 的完整命令（下载 Go、uv、kwokctl、kubectl，适用于 Apple Silicon macOS 和 Ubuntu 24.04）在重组前的提交上验证过，见 [`aec399f` 的 README](https://github.com/vInThePrism/nano-ai-computing-platform/blob/aec399f8135818f451df2bd2874b68a6648582ac/README.md)：那个提交里还没有 `extension/` 目录，命令是根目录的 `make cluster-up-lite && make story`。重组后的等价命令是上面的 `make -C extension cluster-up-lite story`；CI 的 `extension-e2e` 任务在 kind 上验证同一批场景。

## CI

`.github/workflows/ci.yml` 里以 `extension` 开头的任务：Python 检查、kind 上的实验室 e2e（含 MultiKueue、租户 NetworkPolicy 真实数据包、SDK/CLI 冒烟、平台部署进集群）、Go 调度器插件单测、GPUTask 控制器 envtest、Prometheus 规则单测。
