# 第 2 步：任务变 Job（native 模式）

## 做了什么

`POST /api/v1/tasks` 校验后创建一个 `batch/v1` Job，`GET /api/v1/tasks` 从集群里列出来。打开 `MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=native` 即可。

| 部分 | 实现 |
|---|---|
| Task → Job 清单（纯函数） | [`backend/src/miniai/k8s/job.py`](../../backend/src/miniai/k8s/job.py) 的 `build_job()` |
| 创建、列出 | [`backend/src/miniai/k8s/manager.py`](../../backend/src/miniai/k8s/manager.py) 的 `submit()`、`list_tasks()` |
| 路由与后端选择 | [`backend/src/miniai/api/app.py`](../../backend/src/miniai/api/app.py) 的 `build_resource_manager()` |
| 配置 | [`backend/src/miniai/settings.py`](../../backend/src/miniai/settings.py)：`MINIAI_BACKEND`、`MINIAI_K8S_MODE`、`MINIAI_K8S_NAMESPACE`、`MINIAI_K8S_SIMULATE` |

Job 的关键字段：

- `resources.limits: {nvidia.com/gpu: N}`：扩展资源 request 必须等于 limit，只写 limit 即可；kube-scheduler 按节点 `allocatable` 做整数加减，天然"不超卖、不跨节点"。
- **标签放要拿来筛选的**：`miniai.io/task-id`、`app.kubernetes.io/managed-by=miniai`（informer 用它筛选）。**注解放只展示的**：`miniai.io/name`（名称可能有中文和空格，标签值不允许）、`miniai.io/priority`、`miniai.io/seq`。卡数不另存，从 Pod 模板的 limits 读回，避免两处不一致。
- 假节点有污点，模拟集群里加 `kwok.x-k8s.io/node` 容忍（`MINIAI_K8S_SIMULATE=false` 时不加）。
- `podFailurePolicy`：退出码 1–127（程序自己的错）直接失败；被信号杀死（137 等：抢占、驱逐）或 `DisruptionTarget`（节点故障）不算用户的错，重试。`ttlSecondsAfterFinished: 86400` 防止已完成 Job 无限堆积。
- Job 名用平台生成的 ID 拼出（`task-<id>`），同名任务不会冲突。

## 取舍

- **Job 而不是裸 Pod**：裸 Pod 能结束（Succeeded），但没有控制器管它的一生：失败不按规则重试、节点挂了没人重建、没有 `suspend`（第 4 步所有队列都靠它）。
- **Job 而不是 JobSet / PyTorchJob**：每个任务只在一台节点上跑一个 Pod，单 Pod Job 足够；多机作业在 [extension](../../extension/README.md) 里用 Indexed Job。

## 验证

- 单元测试 [`backend/tests/step2_job/test_job.py`](../../backend/tests/step2_job/test_job.py)：给定 gpus 生成的清单带正确的 limit、标签、注解、容忍和失败策略。
- 集群上：

```bash
make cluster-up && MINIAI_BACKEND=kubernetes MINIAI_K8S_MODE=native make dev-backend
curl -s localhost:8000/api/v1/tasks -H 'content-type: application/json' -d '{"name":"a","gpus":4}'
kubectl -n miniai get jobs,pods -o wide     # Pod 落在 node-a
```
