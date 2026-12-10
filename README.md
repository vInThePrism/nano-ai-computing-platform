# Nano AI Computing Platform（迷你智算平台）

[![CI](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml)

一个简化的 GPU 任务调度平台，以及在它之上搭起来的 Kubernetes 智算调度实验室。

起点是一个"单租户、整数卡"的调度器：FastAPI 后端 + 可插拔资源管理器（内置模拟调度器 / K8s Job / Kueue）+ best-fit 装箱。
把它搬进 Kubernetes 后，原生 K8s 只认"节点上的整数卡台账"，在"白天抢推理、晚上跑训练"的训推混部场景里会接连出事故。
这个仓库在 4 台 8×H800、2 个机柜的模拟集群上（KWOK 假节点 + 真实的 kube-apiserver / kube-scheduler / Kueue），
把每一场事故和堵住它的中间件都做成了可以现场运行、并由 CI 断言的场景：

| 时间 | 事故 | 救场的中间件 |
|---|---|---|
| 09:00 | 早高峰推理要卡，训练霸占不还（潮汐冲突） | Kueue Cohort 共享池 + 整作业收回 |
| 12:00 | 推理把每台机器都用一点，8 卡训练放不下（碎片） | Scheduler Framework 装箱打分（MostAllocated）+ MIG 切分 |
| 23:00 | 两个多机训练各占一半、互相等待（Gang 死锁） | Gang：Kueue 整作业准入 / Coscheduling |
| 02:00 | 卡凑齐了，但跨机柜、没有 NVLink（拓扑盲区） | Kueue TAS + DRA + RDMA |
| 04:00 | 云上买卡买一半；卡挂了不知道是哪张（弹性与黑盒） | ProvisioningRequest + DCGM / OTel 统一身份 |

完整讲稿：[docs/story.md](docs/story.md)。功能、架构、技术选型、测试等原 README 内容移到了 [docs/overview.md](docs/overview.md)。

## `make story`：一家 AI 公司的一天

按时间线从 09:00 走到 04:00，每一场先演示"不加中间件的惨剧"，再演示"中间件救场"。
开场先从 API Server 读出同一批卡的三种视角：节点上的整数台账、Kueue 共享池、DRA 设备属性。

### 1. 起集群（面试前做好）

```bash
make cluster-up-lite   # 不需要 Docker：KWOK 二进制控制面 + 本地进程 Kueue / miniai-scheduler + 实验室，约 5–10 分钟
# 或
make cluster-up        # 有 Docker 时：kind + KWOK + Kueue
```

需要 `kwokctl`、`kubectl`、`go`、[uv](https://docs.astral.sh/uv/)。`make cluster-down` 清理。

### 2. 演示

```bash
make story             # 序章 + 五场 + 收尾，全程约 70 秒
make story PAUSE=1     # 每一步停下来等回车，边讲边按（推荐面试时用）
make story ACT=0900    # 只跑一场：0900 / 1200 / 2300 / 0200 / 0400
make story DEEP=1      # 每场再加追问场景（原生抢占对照、Gang 放在哪一层、机柜装箱插件、MultiKueue）
make story OFFLINE=1   # 集群没起来时的兜底：只跑离线回放，其余打印讲解
```

参数可以组合，例如 `make story ACT=2300 DEEP=1 PAUSE=1`。

### 3. 你会看到什么

每一场都会打印：真实场景、不加中间件会怎样、谁来救场；然后跑对应场景，每一步显示集群里的作业表
（每个作业跑了几个 rank、在哪个机柜、为什么排队、被谁抢占）和每台机器的空闲卡数，最后一行绿色 ➜ 是这一步要讲的结论。
跑不了的部分（MIG、RDMA 带宽、真实 DCGM）用黄色 📖 标出，只讲原理和代价。

每个场景同时也是 CI 的端到端测试（`make e2e`），演示能跑完，就说明结论在真实的 API Server + Kueue 上成立。

## 许可证

[Apache-2.0](LICENSE)
