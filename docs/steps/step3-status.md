# 第 3 步：状态读回、完成、取消

## 做了什么

| 部分 | 实现 |
|---|---|
| list-watch 缓存 | [`backend/src/miniai/k8s/informer.py`](../../backend/src/miniai/k8s/informer.py)：一次 LIST 记下 `resourceVersion`，再从这个版本 WATCH；`allowWatchBookmarks`；410 Gone 时重新 LIST。缓存 Job、Pod、Node（Kueue 模式加 Workload） |
| 状态映射（纯函数） | [`backend/src/miniai/k8s/status.py`](../../backend/src/miniai/k8s/status.py) 的 `task_from_job()`、`gpu_nodes()`、`node_usage()` |
| 完成、取消 | [`backend/src/miniai/k8s/manager.py`](../../backend/src/miniai/k8s/manager.py) 的 `complete()`、`cancel()`、`_wait_for()` |

**状态映射表**（按顺序判断，先命中先返回）：

| 条件 | 状态 | 原因字段 |
|---|---|---|
| Job 有 `miniai.io/canceled-at` 注解 | CANCELED | |
| Job 条件 `Complete=True` | COMPLETED | |
| Job 条件 `Failed=True` | FAILED | `reason: message` |
| 有已绑定节点、未结束、未在删除中的 Pod | RUNNING | |
| Job `suspend: true`（kueue / platform 模式还没放行，此时没有 Pod） | QUEUED | 队列给的原因（第 4 步） |
| 已放行但还没有 Pod | QUEUED | 等 Job 控制器建 Pod |
| Pod Pending | QUEUED | Pod `PodScheduled` 条件里 kube-scheduler 的消息 |

先看取消注解，是因为取消后 Job 会以 `Failed/DeadlineExceeded` 结束，Pod 也可能还没消失；顺序反了会短暂显示 RUNNING 或 FAILED。

**完成**：只对 RUNNING 有效。给 Pod 打 `miniai.io/complete=true` 注解，第 1 步的 KWOK Stage 把 Pod 改成 Succeeded，Job 控制器把 Job 标成 Complete，GPU 随之释放。真实集群里任务自己结束，这一步不需要。

**取消**：只对未结束的任务有效。**不删除 Job**，而是：

1. 给 Job 打 `miniai.io/canceled-at` 注解，作为记录（K8s 是唯一账本，删了就查不到了，重复取消也无法返回 409）；
2. Job 还在挂起（从没被放行）：保持挂起，并去掉 Kueue 队列标签，防止以后被准入；
3. Job 已放行（Running 或 Pending）：设 `activeDeadlineSeconds: 1`，Job 控制器自己杀掉 Pod、把 Job 标成结束，Kueue 也因此认为配额已归还。

另外，用 Python 客户端默认参数删除 Job 时传播策略是 orphan，Pod 不会被删、卡不会释放，这也是不用"删除"实现取消的原因之一。

**补位**：释放后谁让排队的任务开始，取决于模式：native 模式是 kube-scheduler 重试 Pending 的 Pod；kueue 模式是 Kueue 重新准入；platform 模式是平台自己的调度循环（第 4 步）。

**写后读**：提交、完成、取消之后，`_wait_for()` 等 informer 缓存出现期望状态再返回（最多 3 秒），避免刚提交就 GET 到 404。

## 验证

- 单元测试 [`backend/tests/step3_status/test_status.py`](../../backend/tests/step3_status/test_status.py) 覆盖上面的映射表（挂起、Pending 带调度器消息、Running、Complete、Failed、取消优先于 Failed、节点用量）。
- e2e [`backend/tests/e2e/test_k8s_modes.py`](../../backend/tests/e2e/test_k8s_modes.py) `test_required_scenarios`：提交 4+2+1 卡，第 3 个排队且有原因；完成 4 卡后它自动 RUNNING；重复完成/取消被拒绝且用量不变；取消运行中的任务释放卡。
