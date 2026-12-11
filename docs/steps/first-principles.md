# 从第一性原理讲这五步

这篇不列清单，只回答一个问题：**用户说"我要 4 张卡跑一个任务"，到页面上显示"这个任务在 node-a 上用着 4 张卡"，中间到底发生了什么，每一步为什么要这么做。** 想看每一步的完整文件和测试清单，去 [五步对照表](README.md)。

## 先问：从 Input 到 Output，要有人做哪几件事？

用户只给了一句话："我要 4 张卡。"要把它变成"正在 node-a 上用着 4 张卡，跑完卡还回来"，不管用什么技术，中间都得有人做四件事：

| 要做的事 | 通俗说法 |
|---|---|
| ① 记账 | 每个节点有几张卡，谁占着，谁空着 |
| ② 排队 | 卡不够时谁先谁后，能不能插队，为什么还在等 |
| ③ 放置 | 放得下的时候放到哪个节点 |
| ④ 执行和观察 | 真的去跑，并且随时知道它现在是什么状态 |

这四件事我们**一件都不自己写**，全部借 Kubernetes（K8s）和 Kueue 现成的：

- 记账：K8s 的 API Server。每个 Node 对象上写着自己有几张卡，每个 Pod 上写着自己要几张卡，账就在这里。
- 排队：kueue 模式下是 Kueue；native 模式下没有真正的队列，只有 kube-scheduler 里"暂时放不下"的 Pod。
- 放置：kube-scheduler。
- 执行：每个节点上的 kubelet。我们没有真卡也没有真节点，所以用 KWOK 假装。

我们自己要写的只有**两个方向的翻译**：把用户的话翻译成 K8s 的话（第 2 步），再把 K8s 里的状态翻译回用户的话（第 3 步）。

```
用户 ──(提交 gpus=4)──▶ 我们的 API ──翻译──▶ K8s 的 Job
                                              │
                         ② 排队：Kueue（kueue 模式）
                         ③ 放置：kube-scheduler
                         ④ 执行：kubelet（我们没有，用 KWOK 假装）
                                              │
用户 ◀──(RUNNING, node-a)── 我们的 API ◀──翻译── K8s 里的 Job / Pod / Node
```

五步就是按这个图从下往上搭：先有一个能跑东西的（假）世界，再做去程翻译、回程翻译，然后把"排队"换成更好的实现，最后守住异常情况并给人一个页面。

一个常见误会先说清：**Job 是 Kubernetes 自带的概念，不是 Kueue 的。** Kueue 是另装的插件，它不发明新的任务类型，只是管着"一个 Job 什么时候才允许开始"。

---

## 第 1 步：造一个能被调度的假世界

**要解决的问题**：手里没有 GPU，也没有 GPU 服务器，但后面每一步都需要一个"有卡、能放任务、任务会结束"的集群。

**为什么能"假装有卡"？** kube-scheduler 决定放哪个节点时，只看 Node 对象上的一行数字，比如 `allocatable: nvidia.com/gpu: 4`，再减去已经放上去的 Pod 要的卡数。它从来不去问硬件，这个 4 是真是假它不知道。所以只要有人把 4 写进 Node 对象，调度的行为就是真的。我们在 [`gpu-nodes.yaml`](../../deploy/cluster/gpu-nodes.yaml) 里写了两台：node-a 4 张、node-b 2 张。

**KWOK 做了什么？** 两件事：

1. **假节点**：让上面那两个 Node 对象看起来"在线"（定期替它发心跳），否则 K8s 会认为节点挂了。
2. **假 kubelet**：真实集群里，Pod 被分配到节点后，是那台机器上的 kubelet 去拉镜像、启动容器，再汇报"运行中""已完成"。我们没有 kubelet，Pod 就会永远停在"已分配"。KWOK 的 **Stage** 是一份剧本，告诉它"Pod 满足什么条件时，把它的状态改成什么"。

我们的剧本在 [`kwok-stages.yaml`](../../deploy/cluster/kwok-stages.yaml)，它基于 KWOK 官方的默认剧本改了三处：

- **删掉**官方的 `pod-complete`。它会让每个 Job 的 Pod 一启动就立刻完成，任务根本没法"一直占着卡"。
- **换成**两条完成规则：Pod 上带了 `miniai.io/complete: "true"` 注解才变成 Succeeded（手动"完成"）；或者到了 `miniai.io/duration` 写的时长自动变成 Succeeded（模拟一个会自己跑完的程序）。
- **新增** `miniai-pod-terminate`：运行中的 Pod 被删除时（被抢占、节点被排空），把它标成 Failed（退出码 137，相当于被强杀）。真实集群里这是 kubelet 杀容器后做的事；没有这条，Pod 会永远卡在 Terminating，卡也一直不还。

**另外半件事是工程骨架**：uv、ruff、mypy、pytest，一个只有 `/healthz` 的 FastAPI，[`Makefile`](../../Makefile) 统一入口，[CI](../../.github/workflows/ci.yml)。它和"假卡"是两件互不相关的事，放在第 1 步只因为两者都是"还没有业务逻辑"的准备工作。

**怎么算做完**：`make check` 退出 0；起集群后 `kubectl get nodes` 看到 4 张和 2 张卡；手动给一个运行中的 Pod 打上完成注解，它变成 Succeeded。

---

## 第 2 步：把用户的话翻译成 K8s 的话（任务变 Job）

**要解决的问题**：用户说"我要 4 张卡跑一个任务"，K8s 听不懂"任务"，它只认识自己的对象。我们要选一个合适的对象，把这句话写成它。

**Job 是什么？** K8s 里跑东西的对象大致分两类：

- **Deployment**：常驻服务，挂了就重启，永远不会"结束"，比如一个网站。
- **Job**：一次性任务，跑成功就结束，失败可以按规则重试，结束后不再重启。

训练任务是"跑完就结束"的，天然对应 Job。

**Job 和 Pod 的关系**：Job 自己不跑任何东西，它是管理者，负责创建 Pod。Pod 才是真正占卡的东西。我们在 Pod 模板里写 `resources.limits: nvidia.com/gpu: 4`，kube-scheduler 看到这个 Pod，就知道要找一台还有 4 张空卡的节点。

**为什么不直接建一个 Pod？** Pod 自己也能跑完（变成 Succeeded），它缺的是一个**管理它一生的控制器**。Job 控制器提供了三样我们用得上的东西：

- 失败后按规则重试（`backoffLimit`），并且能区分"程序自己报错"和"被系统杀掉"（`podFailurePolicy`）；
- 结束后自动清理（`ttlSecondsAfterFinished`）；
- 最关键的 **`suspend`**：Job 可以先"暂停"创建，暂停期间一个 Pod 都不生成。第 4 步的 Kueue 就是靠这个开关实现排队的。

**为什么把任务信息写在 Job 的标签和注解上？** 因为在 K8s 模式下我们不另外存数据库，**K8s 就是唯一的账本**。任务 ID 放标签（要用来筛选），名称、优先级放注解（名称可能有中文和空格，标签不允许）；卡数不另存，直接从 Pod 模板的 limits 读回来，免得两处写的不一致。平台重启以后，把 Job 重新读一遍，所有任务就都回来了。

**关键文件**：[`k8s/job.py`](../../backend/src/miniai/k8s/job.py)。它是一个纯函数，输入"任务 ID、名称、卡数"，输出一份 Job 的 YAML，不调任何 API，所以单元测试可以直接断言"gpus=4 生成的 Job 带着 `nvidia.com/gpu: 4`"。真正调 API 创建它的是 [`k8s/manager.py`](../../backend/src/miniai/k8s/manager.py) 里的 `submit()`。

**怎么算做完**：提交一个 4 卡任务，`kubectl get jobs` 能看到它，它的 Pod 落在 node-a（只有 node-a 有 4 张卡）。

---

## 第 3 步：把 K8s 的状态翻译回用户的话，再加两个动作

**要解决的问题**：任务提交以后，真正的状态只有 K8s 知道：Job 结束了没有、Pod 在哪台节点上、Pod 是不是还在等。用户不关心这些，他们只想看到"排队中 / 运行中 / 已完成 / 已取消"。

### 读回：状态怎么翻译

[`k8s/status.py`](../../backend/src/miniai/k8s/status.py) 按顺序判断，先命中哪条就是哪个状态：

| K8s 里看到的 | 翻译成 |
|---|---|
| Job 上有我们打的取消注解 `miniai.io/canceled-at` | CANCELED |
| Job 的条件 Complete 为真 | COMPLETED |
| Job 的条件 Failed 为真（重试用完、超时） | FAILED |
| 有一个已经分配到节点、还没结束的 Pod | RUNNING |
| 其他情况 | QUEUED，并附上原因 |

QUEUED 的原因也分情况：Job 还在挂起（队列没放行，这时根本没有 Pod），就用队列给的原因；Pod 已经存在但 kube-scheduler 放不下，就用 Pod 上 `PodScheduled` 条件里调度器写的话，比如 "0/2 nodes are available: 2 Insufficient nvidia.com/gpu"。

取消注解为什么排第一？因为取消一个运行中的 Job 时，K8s 会把它记成 Failed（下面会讲），而用户的意思明明是"取消"，所以我们的记录优先。

### 为什么用 list-watch，而不是每次都去问 K8s

最直接的写法是：页面每刷新一次，就去 API Server 查一遍所有 Job 和 Pod。问题是这样又慢，任务多了还会压垮 API Server。

K8s 里所有控制器的标准做法叫 **list-watch**（informer）：

1. 启动时把全部 Job、Pod、Node **列一遍**，存进本地缓存；
2. 然后**订阅变化**，K8s 那边有对象变了就推过来，缓存跟着改；
3. 断线重连时带上 `resourceVersion`（每次变化的序号），从断开的地方接着订阅；
4. 如果断得太久，旧的序号已经被 K8s 丢掉了，它会回 **410 Gone**，这时就重新列一遍。

[`k8s/informer.py`](../../backend/src/miniai/k8s/informer.py) 就是这套流程最小的 Python 版本。之后每次读状态，都只是在本地缓存上跑一遍上面的翻译表。

### 两个动作：完成和取消

**完成**：真实世界里，程序跑完就自己结束了，平台不需要"完成"按钮。我们没有真程序，所以用户点"完成"时，平台给 Pod 打上 `miniai.io/complete: "true"` 注解，第 1 步写的 KWOK 剧本看到后把 Pod 改成 Succeeded，Job 控制器随即把 Job 标成 Complete，卡就还回来了。

**取消不是删除 Job。** 删掉的话，这个任务就从账本上消失了，用户再也看不到"它被取消过"。实际做法是先在 Job 上打取消注解（这就是记录），然后按 Job 当时的情况分两种处理（[`manager.py`](../../backend/src/miniai/k8s/manager.py) 的 `cancel()`）：

- **还在挂起（排队中，从没被放行）**：让它永远保持挂起，同时摘掉 Kueue 的队列标签，这样 Kueue 以后也不会再放行它。它一个 Pod 都没有，也就不占任何卡。
- **已经放行（运行中，或者 Pod 在等调度）**：给 Job 设 `activeDeadlineSeconds: 1`，意思是"最多只能跑 1 秒"。Job 控制器会自己杀掉 Pod，并把 Job 标成 Failed（原因 DeadlineExceeded）。所有队列（包括 Kueue）都把这当成"任务结束了，配额可以还了"。状态翻译时取消注解优先，所以用户看到的是 CANCELED。

为什么要绕这一圈，不直接删 Pod？因为 Job 控制器看到 Pod 没了会**再建一个**（它的职责就是保证任务跑完）。要让 Job 自己决定"不跑了"，最干净的办法就是给它一个已经过期的时限。

### 释放后自动补位：我们一行代码都没写

提交 4 + 2 + 1 卡，第三个排队；完成那个 4 卡任务后，第三个自动变成 RUNNING。这不是我们去叫醒它的：kube-scheduler 发现有节点空出了卡，会自己重新尝试放置还在等的 Pod。这正是"四件事都借 K8s"带来的最大好处。

**怎么算做完**：状态翻译表有单元测试覆盖；集群上跑一遍 4 + 2 + 1 的补位场景。

---

## 第 4 步：把"排队"换成真正的队列（Kueue + TAS）

### native 模式的问题在哪

native 模式下，Job 一创建就生成 Pod。所谓"排队"，其实只是 Pod 放不下、卡在 Pending：

- **没有真正的队列**：谁先谁后、能不能插队，由调度器内部决定，用户控制不了。
- **原因说得不清楚**：调度器会说 "Insufficient nvidia.com/gpu"（卡不够），但不会告诉你"总数够，只是碎在两台机器上"。
- **没有准入控制**：用户提交 100 个任务，100 个 Pod 全被创建出来，都在等，都在消耗调度器的处理时间。

### Kueue 怎么解决：借 Job 的 suspend 开关

1. 我们创建 Job 时设 `suspend: true`，并带上队列标签 `kueue.x-k8s.io/queue-name`。这时 Job 不生成 Pod，只是一张**申请单**。
2. Kueue 看到申请单，检查配额够不够（[`queues.yaml`](../../deploy/cluster/kueue/queues.yaml) 里设的 GPU 总量是 6 = 4 + 2）。
3. 够，Kueue 把 `suspend` 改成 false，Job 这才生成 Pod，再交给 kube-scheduler 放到具体节点。
4. 不够，申请单留在队列里，Kueue 在对应的 Workload 对象上写下"为什么没批"，我们读出来当作排队原因。

分工一句话：**Kueue 管"现在能不能开始"（准入），kube-scheduler 管"放在哪"（放置）。**

Job 上要多带的东西（队列标签、优先级标签、TAS 注解）和"从 Workload 读排队原因"都在 [`k8s/kueue.py`](../../backend/src/miniai/k8s/kueue.py)。用哪种模式由环境变量 `MINIAI_K8S_MODE`（`native` / `kueue`）切换。

### TAS 补的是一个洞

Kueue 的配额是**整个集群一个总数**。假设 node-a 还剩 1 张、node-b 还剩 2 张，总共 3 张，这时来一个 3 卡任务：

- 没有 TAS 时：配额够，Kueue 批了。Job 生成 Pod，但没有任何一台节点能放下 3 张卡，Pod 永远 Pending。页面上它仍然显示**排队中**（按第 3 步的翻译表，Pod 没分配到节点就是 QUEUED），看起来没毛病，**真正的损失是这 3 张卡的配额已经被它占住了**：Kueue 以为它已经"在用"，后面本来放得下的小任务反而可能被挡住。
- 有了 **TAS（Topology-Aware Scheduling，拓扑感知调度）**：Kueue 批准前除了看总配额，还检查"这个任务能不能整个放进同一个拓扑域"。我们把拓扑域定义成 `kubernetes.io/hostname`，也就是一台节点。于是上面那个 3 卡任务不会被批准，保持排队，原因写着 "... in a single kubernetes.io/hostname topology domain"，也不占配额。

要打开 TAS，需要三样东西配合：`queues.yaml` 里的 Topology 对象、绑定这个 Topology 的 ResourceFlavor，以及 Job 的 Pod 模板上的注解 `kueue.x-k8s.io/podset-required-topology: kubernetes.io/hostname`。

**两种模式在同一个场景下的对比**（CI 里的 e2e `test_fragmented_cluster_reason_differs_by_mode` 每次都在跑）：任务都保持 QUEUED，区别在**谁拦住了它、用户被告知了什么**：

| 模式 | 谁拦住 | 用户看到的原因 | 占不占配额和 Pod |
|---|---|---|---|
| native | kube-scheduler | "Pending (kube-scheduler): ... Insufficient nvidia.com/gpu"，说卡不够，但看不出是"碎片" | Pod 已经建出来了 |
| kueue + TAS | Kueue 准入 | "Kueue: ... single kubernetes.io/hostname topology domain"，直接说一台节点放不下 | 没有 Pod，不占配额 |

### StrictFIFO 和 BestEffortFIFO

这是第 4 步要对比的第二组实现，改 `queues.yaml` 里 ClusterQueue 的 `queueingStrategy` 切换：

- **StrictFIFO**：队首放不下，后面的全部等着。好处是大任务不会饿死，代价是卡可能闲着。
- **BestEffortFIFO**（当前默认）：队首放不下时，后面放得下的小任务先走。卡用得更满，代价是大任务可能一直被插队。

（另外还有第三种实现 platform 模式：Job 同样挂起创建，但由我们自己的调度器选节点再放行，相当于一个迷你 Kueue，用来和 Kueue 对比。它不在这篇的主线里。）

**怎么算做完**：同一套 e2e 在两种模式下都通过；碎片场景的对比如上表。

---

## 第 5 步：让异常情况也守住承诺，再给人一个页面

**第一性原理**：系统对外有一套承诺（提交了就会被记账、状态如实反映、卡会被还回来）。前四步做的是正常路径，这一步回答"输入不正常时，承诺还成立吗"。

| 边界 | 返回 | 为什么 |
|---|---|---|
| 0 卡、负数 | 422 | 没有意义的请求，必须在进 K8s 之前拒绝 |
| 5 卡 | 422 | 最大的节点只有 4 张卡，这个任务**永远**放不下。不拦的话会建出一个永远排队的 Job，在 StrictFIFO 下还会堵死整个队列 |
| `true` 这种布尔值 | 422 | Python 里 `True == 1`，不拦会被当成 1 卡。请求模型用 `StrictInt`，字符串 `"2"`、小数也一起拒绝 |
| 重复完成、重复取消、完成一个还在排队的任务 | 409 | 任务状态有一张"允许怎么变"的表（排队 → 运行/取消，运行 → 完成/取消/失败，结束了就不能再变）。不在表里的变化一律拒绝，告诉调用方"这次操作没有生效"，而不是假装成功。这是**状态机拒绝非法转移**，不是幂等 |
| 取消排队中 vs 运行中 | 200 | 两种在 K8s 里动作不同，见第 3 步 |
| 任务不存在 | 404 | |

所有错误统一成 **RFC 9457 `application/problem+json`** 格式（固定的 `type`、`title`、`status`、`detail` 字段），前端和脚本用同一种方式读错误。把领域错误翻译成 HTTP 状态码的地方只有一个：[`api/errors.py`](../../backend/src/miniai/api/errors.py)。

**页面**（[`frontend/`](../../frontend/)，Vite + React + TypeScript）只是给人用的入口，不含任何业务逻辑，只调 API：提交表单、任务列表、每台节点的卡位、完成和取消按钮。放在最后做，是因为 API 稳定了再做页面不会返工。

**整个计划的验收**是 [`backend/tests/e2e/test_k8s_modes.py`](../../backend/tests/e2e/test_k8s_modes.py)：同一组必做场景在每种模式下各跑一遍（`make e2e`，CI 每次都跑）。它回答的问题是："native 和 Kueue 两种实现，对同一套业务规则，行为是不是一致？"不一致的地方（比如上面碎片场景的原因和配额），就是要写进取舍结论的内容。

---

## 一句话总结五步

1. **造一个能被调度的假世界**：Node 上写着有几张卡，KWOK 剧本让 Pod 有完整的一生。
2. **去程翻译**：用户的"我要 4 张卡"变成一个带 GPU limit 的 Job，任务信息就写在 Job 身上。
3. **回程翻译**：从 Job、Pod 推导出用户看得懂的状态，并提供"完成"和"取消"两个动作，取消是留下记录而不是删除。
4. **换上真正的队列**：Kueue 用 suspend 做准入，TAS 补上"总数够但单台放不下"的洞。
5. **守住异常输入下的承诺**：非法请求 422、非法状态转移 409、不存在 404，统一 problem+json，再给人一个页面。
