# 第 1 步：骨架和假集群

## 做了什么

| 部分 | 实现 | 说明 |
|---|---|---|
| Python 项目 | [`backend/pyproject.toml`](../../backend/pyproject.toml)、`backend/uv.lock` | uv 管依赖并锁版本；ruff（lint + format）、mypy `--strict`、pytest + Hypothesis |
| 最小服务 | [`backend/src/miniai/api/app.py`](../../backend/src/miniai/api/app.py) 的 `create_app()`、`/healthz`、`/readyz` | 后面每一步都在同一个 `create_app()` 上加路由 |
| 配置 | [`backend/src/miniai/settings.py`](../../backend/src/miniai/settings.py) | 12-factor：全部来自 `MINIAI_*` 环境变量；默认两节点 node-a(4)、node-b(2) |
| 统一入口 | [`Makefile`](../../Makefile) | 本地和 CI 跑同一组命令：`make check`、`make dev`、`make cluster-up`、`make e2e` |
| CI | [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) | 后端检查、前端构建、OpenAPI 类型同步、kind 上的 e2e、Compose 冒烟 |
| 假 GPU 节点 | [`deploy/cluster/gpu-nodes.yaml`](../../deploy/cluster/gpu-nodes.yaml) | 两个 KWOK Node，`status.allocatable` 里写 `nvidia.com/gpu: 4` / `2`，带 `kwok.x-k8s.io/node` 污点 |
| Pod 生命周期 | [`deploy/cluster/kwok-stages.yaml`](../../deploy/cluster/kwok-stages.yaml) | 基于 KWOK 上游 stage-fast；**删掉**会让所有 Job Pod 立刻完成的 `pod-complete`，换成"Pod 带 `miniai.io/complete=true` 注解才 Succeeded"和"到 `miniai.io/duration` 时长自动 Succeeded"；另加 `miniai-pod-terminate`：Pod 被删时标成 Failed(137)，否则会永远卡在 Terminating、卡不释放 |
| 起集群 | [`up-kwok.sh`](../../deploy/cluster/up-kwok.sh)（不需要 Docker）、[`up-kind.sh`](../../deploy/cluster/up-kind.sh)（kind + KWOK 控制器）、[`down.sh`](../../deploy/cluster/down.sh)、[`versions.env`](../../deploy/cluster/versions.env)（所有外部组件版本集中锁定） | |

## 取舍

- **KWOK 而不是 fake-gpu-operator / minikube**：要精确造出"4 卡 + 2 卡"两台节点，并且能编程控制 Pod 什么时候结束；KWOK 节点只是 API 对象，kube-scheduler 照样按 `allocatable` 做整数加减。详见 [ADR-0006](../adr/0006-kubernetes-integration.md)。
- **kind 和 kwokctl 两条路**：kind 需要 Docker，是 CI 用的方式；`kwokctl --runtime binary` 直接起 apiserver / scheduler 等二进制，不需要 Docker，适合不能嵌套容器的环境。

## 验证

```bash
make check                                   # ruff + mypy --strict + pytest，退出码 0
deploy/cluster/up-kwok.sh                    # 或 make cluster-up（kind）
kubectl get nodes -L nvidia.com/gpu.count    # node-a 4、node-b 2
```

手动让一个 Pod "完成"：给它打注解，KWOK Stage 会把它改成 Succeeded。

```bash
kubectl -n miniai annotate pod <pod> miniai.io/complete=true
kubectl -n miniai get pod <pod>              # STATUS Completed
```

不需要集群的部分由 [`backend/tests/step1_skeleton/`](../../backend/tests/step1_skeleton/test_skeleton.py) 检查：`/healthz`、默认节点、假节点的卡数、KWOK Stage 里没有上游 `pod-complete` 且有手动完成和终止 Stage。CI 的 `e2e-kubernetes` 任务在 kind 上真的读一遍节点卡数。
