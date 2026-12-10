# Nano AI Computing Platform（迷你智算平台）

[![CI](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/vInThePrism/nano-ai-computing-platform/actions/workflows/ci.yml)

一个简化的 GPU 任务调度平台，以及在它之上搭起来的 Kubernetes 智算调度实验室。

起点是一个"单租户、整数卡"的调度器：FastAPI 后端 + 可插拔资源管理器（内置模拟调度器 / K8s Job / Kueue）+ best-fit 装箱。
把它搬进 Kubernetes 后，原生 K8s 只认"节点上的整数卡台账"，在"白天抢推理、晚上跑训练"的训推混部场景里会接连出事故。
这个仓库在 4 台 8×H800、2 个机柜的模拟集群上（KWOK 假节点 + 真实的 kube-apiserver / kube-scheduler / Kueue），
把每一场事故和解决它中间件都做成了可以现场运行、并由 CI 断言的场景：

| 时间 | 事故 | 解决问题的中间件 |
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

### 1. 从零搭建并跑通

以下命令适用于 Apple Silicon macOS 和 Ubuntu 24.04（x86-64）。需要联网和 `sudo` 权限，GPU 由 KWOK 模拟，无需 Docker。任选一组系统依赖命令，然后在**同一个终端**粘贴启动命令。

**macOS（Apple Silicon）**

如果还没有 Xcode Command Line Tools，运行 `xcode-select --install` 并完成安装。如果还没有 Homebrew，按 [Homebrew 官网](https://brew.sh/) 安装，并执行安装器最后给出的 `brew shellenv` 命令。

```bash
brew install openssl@3 &&
export PATH="$(brew --prefix openssl@3)/bin:$PATH"
```

**Ubuntu 24.04（x86-64）**

```bash
sudo apt-get update &&
sudo apt-get install -y ca-certificates curl git make openssl
```

**下载、启动并运行五场演示**

在你希望存放代码的目录执行。命令会新建 `nano-ai-computing-platform-demo`，检出演示对应的提交，并按 `backend/uv.lock` 安装 Python 依赖。

```bash
git clone https://github.com/vInThePrism/nano-ai-computing-platform.git nano-ai-computing-platform-demo &&
cd nano-ai-computing-platform-demo &&
git switch --detach aec399f8135818f451df2bd2874b68a6648582ac &&
demo_dir="$PWD/.git/miniai-demo" &&
mkdir -p "$demo_dir/bin" &&
platform="$(uname -s | tr '[:upper:]' '[:lower:]')" &&
arch="$(uname -m | sed 's/^x86_64$/amd64/')" &&
curl -fsSL "https://go.dev/dl/go1.26.12.$platform-$arch.tar.gz" -o "$demo_dir/go.tar.gz" &&
tar -xzf "$demo_dir/go.tar.gz" -C "$demo_dir" &&
curl -fsSL https://astral.sh/uv/0.13.13/install.sh -o "$demo_dir/install-uv.sh" &&
UV_UNMANAGED_INSTALL="$demo_dir/bin" sh "$demo_dir/install-uv.sh" &&
export PATH="$demo_dir/bin:$demo_dir/go/bin:$PATH" &&
curl -fsSL "https://github.com/kubernetes-sigs/kwok/releases/download/v0.8.0/kwokctl-$platform-$arch" -o "$demo_dir/bin/kwokctl" &&
curl -fsSL "https://dl.k8s.io/release/v1.35.0/bin/$platform/$arch/kubectl" -o "$demo_dir/bin/kubectl" &&
chmod +x "$demo_dir/bin/kwokctl" "$demo_dir/bin/kubectl" &&
uv sync --project backend --python 3.12 --locked &&
export PATH="$PWD/backend/.venv/bin:$PATH" &&
export KWOK_WORKDIR="$demo_dir/kwok" KUBECONFIG="$demo_dir/kubeconfig" &&
export KWOK_KUBE_VERSION=v1.35.0 KWOK_VERSION=v0.8.0 UV_PYTHON=3.12 UV_LOCKED=1 &&
make cluster-up-lite &&
kubectl get nodes -l miniai.io/pool=lab -L cloud.miniai.io/rack &&
kubectl get clusterqueues &&
make story
```

第一次启动会下载 Kubernetes 控制面并编译 Go 组件。Kueue 会通过 `sudo` 把本地证书写到 `/etc/kueue/metrics/certs`，可能提示输入系统密码。启动后应看到 4 个实验室节点和 `research`、`quant` 队列，再依次看到五场演示。

如果中途失败，命令会停在报错处。保留这个终端，先看失败的命令。若集群已部分创建且需要重新启动，在本次演示目录运行 `make cluster-down`，再运行 `make cluster-up-lite && make story`。演示结束后也可在同一终端运行 `make cluster-down` 清理集群。

Docker 环境也可以使用 kind，参考 [CI 的集群配置](.github/workflows/ci.yml) 和 [项目总览](docs/overview.md)。

### 2. 演示

```bash
make story
make story PAUSE=1
make story ACT=0900
make story DEEP=1
make story OFFLINE=1
```

`PAUSE=1` 每一步等回车。`ACT` 可选 `0900`、`1200`、`2300`、`0200`、`0400`。`DEEP=1` 加跑追问场景，`OFFLINE=1` 只跑离线回放。参数可以组合，例如 `make story ACT=2300 DEEP=1 PAUSE=1`。

### 3. 你会看到什么

每一场都会打印：真实场景、不加中间件会怎样、谁来救场；然后跑对应场景，每一步显示集群里的作业表
（每个作业跑了几个 rank、在哪个机柜、为什么排队、被谁抢占）和每台机器的空闲卡数，最后一行绿色 ➜ 是这一步要讲的结论。
跑不了的部分（MIG、RDMA 带宽、真实 DCGM）用黄色 📖 标出，只讲原理和代价。

每个场景同时也是 CI 的端到端测试（`make e2e`），演示能跑完，就说明结论在真实的 API Server + Kueue 上成立。

## 许可证

[Apache-2.0](LICENSE)
