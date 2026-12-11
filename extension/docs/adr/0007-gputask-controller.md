---
status: accepted
date: 2026-12-05
---

# GPUTask Controller：声明式 API，用 Go（kubebuilder/controller-runtime）和 Python（kopf）各实现一遍做对比

## 背景与问题

方向 C 有一项是"开发一个简单的 Kubernetes Controller"。ADR-0006 里平台通过 REST API 创建 Job，这是**命令式**的：
平台进程挂掉期间提交的请求会丢失，也没法 `kubectl apply` 一个任务。K8s 原生的做法是定义一个 CRD，
让用户声明"我要一个 4 卡任务"，再由控制器持续把实际状态调和（reconcile）到期望状态。

## 决策驱动因素

- 遵循 K8s API 约定：spec / status 分离，status 子资源，Conditions，ownerReferences 级联删除；
- 尽量用脚手架和框架，少写样板代码；
- 能对比两种主流框架的编程模型。

## API 设计（`miniai.io/v1alpha1`, `GPUTask`）

```yaml
apiVersion: miniai.io/v1alpha1
kind: GPUTask
metadata: {name: llama-sft, namespace: miniai}
spec:
  gpus: 4                 # 1..8，CRD OpenAPI 校验
  priority: 10
  durationSeconds: 120    # 模拟时长（KWOK Stage）
  queueName: gpu-queue    # 可选：交给 Kueue 准入；为空则由 kube-scheduler 直接调度
status:
  phase: Running          # Queued / Running / Completed / Failed
  node: node-a
  jobName: gputask-llama-sft
  reason: ""
  conditions: [{type: Admitted, ...}, {type: Finished, ...}]
```

- **spec 整体不可变**（CEL 规则 `self == oldSelf`），和 Job 一样，改需求就删掉重建，避免"运行中改卡数"这类语义难题；
- **取消 = 删除 GPUTask**：Job 带 ownerReference，被垃圾回收器级联删除，GPU 随之释放，不需要 finalizer；
- `kubectl get gt` 通过 printer columns 直接显示 GPU 数、Phase、节点，`-o wide` 时还显示排队原因。

## 候选方案（框架）

| 框架 | 语言 | 模型 | 优点 | 缺点 |
|---|---|---|---|---|
| **kubebuilder + controller-runtime** | Go | 水平触发（level-triggered）的 `Reconcile(req)`，共享 informer 缓存 | K8s 社区标准（Kueue、Cluster API 等都用它）；从 Go 类型上的 marker 生成 CRD、RBAC、DeepCopy；envtest 用真实 apiserver 测试 | 样板代码多；Go |
| Operator SDK | Go/Ansible/Helm | 底层就是 kubebuilder | 多了 OLM 打包 | 本项目用不上 OLM |
| **kopf** | Python | 边沿触发（edge-triggered）的事件处理函数（`on.create`、`on.event`、`timer`） | 代码极少；和后端同语言，能复用知识 | 没有共享缓存，每次都要调 API 读取；需要自己保证幂等 |
| metacontroller | 任意（Webhook） | 你只写一个"给定父对象返回子对象"的函数 | 最简单 | 要额外部署 metacontroller，生态小 |

## 决定

**两种都实现，并且遵守同一个契约**（同一份 CRD、同样的 label、同样的 status 映射），可以逐行对比：

- Go 版：`controllers/go-gputask/`，由 `kubebuilder init` 和 `kubebuilder create api` 生成脚手架，
  `make manifests` 从 Go 类型上的 marker 生成 CRD 和 RBAC。**仓库里的 CRD 以这里生成的为准**，Python 版直接复用。
- Python 版：`backend/src/miniai_ext/controller/gputask_kopf.py`。

两个版本都写成**幂等的 reconcile**：确保 Job 存在，然后从头计算 status，状态没变就不写。
kopf 本身是事件驱动的，但我们在每个事件处理函数里都调用同一个 `reconcile`，再加上 `on.resume`（控制器重启时对每个对象重新调和），
在 kopf 上得到"水平触发"的效果。

> 踩过的坑：最初给 kopf 版加了 `@kopf.timer` 做 30 秒定时 resync。kopf 为了能在删除时停掉定时器，会给**每个**对象加上 finalizer
> `kopf.zalando.org/KopfFinalizerMarker`。控制器一旦停掉，`kubectl delete gputask` 就会永远卡住。实测发现后删掉了定时器，
> 改为依赖 `on.resume` 和 Job/Pod 事件。controller-runtime 的 SyncPeriod 是在缓存层做的，不需要 finalizer，没有这个问题。这是控制器正确性的关键：事件可能丢失或重复，而水平触发的控制器不依赖事件本身。

| 对比点 | Go / controller-runtime | Python / kopf |
|---|---|---|
| 代码量（不含生成代码） | 约 250 行 | 约 190 行 |
| 读 Job / Pod | 走共享 informer 缓存，不打 apiserver | 每次 reconcile 都调 API |
| 子资源变化触发 | `Owns(&Job{})` + `Watches(&Pod{}, mapFn)` | `@kopf.on.event` 监听带 label 的 Job / Pod |
| 冲突处理 | `Status().Update` 返回 Conflict 就 requeue | 用 merge patch 写 status，不带 resourceVersion，最后写入者生效 |
| 测试 | envtest（真实 apiserver + etcd）+ 表驱动单测 | 纯函数单测 |
| 适用 | 生产级 Operator | 原型和小型内部工具 |

**结论**：生产环境选 Go/controller-runtime，因为有缓存、有生态、性能可控、测试设施完善；kopf 适合快速验证想法。

### 与平台 API 的关系

控制器创建的 Job 带 `app.kubernetes.io/managed-by: gputask-controller`，而平台 API 只管理 `managed-by: miniai` 的 Job，
两边不会互相干扰，比如平台的 platform 调度器不会去放行 GPUTask 挂在 Kueue 里的 Job。
下一步可以让平台 API 改为创建 GPUTask 而不是直接创建 Job，这样平台就变成 CRD 之上的一层 UI 和 API，
所有状态都由控制器维护。这里没有这样做，是为了让 ADR-0006 的三种模式保持独立、可以对比。

### 验证

- Go：`make test`，envtest 启动真实 apiserver，验证创建了带 ownerReference 和 GPU limits 的 Job、status 为 Queued、reconcile 幂等；外加 `deriveStatus` / `buildJob` 的表驱动单测；
- Python：`tests/controller/test_gputask_kopf.py`，和 Go 版同样的映射表；
- 实测：两个控制器分别在 KWOK 集群上运行，依次 `kubectl apply` 4、2、1 卡的 GPUTask，结果依次为 Running/node-a、Running/node-b、Queued（原因来自 kube-scheduler）。
  `kubectl delete gt <4卡任务>` 后，1 卡任务自动变为 Running/node-a。

## 后果

- 好处：任务可以声明式地 `kubectl apply`，平台进程宕机也不会丢任务；两种框架的取舍有可运行的代码作证。
- 代价：两份实现需要同步维护（由同一份 CRD 和对称的测试表约束）。
- 何时推翻：真正投入使用时只保留 Go 版，并加上 admission webhook 校验 `gpus` 不超过最大单节点容量（CRD 静态校验无法感知集群）。

## 参考

- Kubebuilder Book: https://book.kubebuilder.io/
- controller-runtime: https://github.com/kubernetes-sigs/controller-runtime
- kopf: https://kopf.readthedocs.io/
- K8s API Conventions（spec/status、conditions）: https://github.com/kubernetes/community/blob/master/contributors/devel/sig-architecture/api-conventions.md
- Level vs edge triggering: https://hackernoon.com/level-triggering-and-reconciliation-in-kubernetes-1f17fe30333d
