---
status: accepted
date: 2026-12-05
---

# 并发控制与持久化：默认"单写者 + 全局锁 + SQLite"，另实现"数据库事务为事实来源"做对比

## 背景与问题

1. 多个请求同时提交时，"检查空闲 GPU"和"写入占用"之间如果被插入另一个请求，就会超卖（check-then-act 竞态）；
2. 服务重启后，任务和 GPU 占用要能恢复；
3. 部署多个副本时，不能重复调度；
4. 状态变化和资源分配必须一致：不能内存里说"已释放"，磁盘上却还是 RUNNING。

## 决策驱动因素

- 正确性第一，而且要能被测试证明；
- 面试官零依赖复现（不装数据库服务）；
- 能讲清楚扩展到多副本时怎么做。

## 候选方案

**存储**

| 方案 | 优点 | 缺点 |
|---|---|---|
| 纯内存 | 最简单 | 重启全丢 |
| **SQLite（标准库 `sqlite3`）** | 一个文件，零依赖；有 ACID 事务；WAL 模式下读不阻塞写 | 单机；写操作全局串行 |
| SQLite + SQLModel / SQLAlchemy ORM | 模型声明更省代码 | 只有一张表，ORM 反而把关键的"事务边界"藏起来了 |
| PostgreSQL | `SELECT … FOR UPDATE`、真正的多机并发 | 需要额外服务，复现门槛高 |
| etcd / K8s API 当存储 | 云原生，带 watch | 在没有 K8s 的模拟模式下用不上（K8s 模式见 ADR-0006） |

**并发控制**

| 方案 | 怎么做 | 多副本 | 代价 |
|---|---|---|---|
| **A. 单写者 + 进程内互斥锁**（默认，`SimulatedResourceManager`） | 一把锁内完成"改状态 → 调度一轮 → 落库" | 需要选主，只有 leader 写 | 最简单；内存里有缓存，读很快 |
| **B. 数据库事务作为事实来源**（`TransactionalResourceManager`） | 每个请求一个 `BEGIN IMMEDIATE` 事务：读全部任务 → 重建调度器 → 修改 → 写回 → 提交 | **天然安全**，副本无状态，可以任意加 | 每个请求都要重读 O(任务数) |
| C. 单线程事件循环（actor） | API 只投递事件，唯一的调度线程消费 | 同 A，需要选主 | 代码要绕一层队列 |
| D. 乐观锁（version 列 + 冲突重试） | 写回时校验 version，冲突就重试 | 安全 | 高冲突时大量重试；调度一次要改多行，版本粒度难定 |

## 决定

- 存储用 **SQLite + 标准库 `sqlite3`**，手写 SQL，显式写出 `BEGIN IMMEDIATE / COMMIT / ROLLBACK`。
  表上加 `CHECK` 约束和 `UNIQUE(seq)`，让数据库也帮忙兜底。
- 并发控制 **默认 A，同时实现 B**，用 `MINIAI_CONSISTENCY=lock|transaction` 切换，两种模式都跑完整的 API 测试。
  - A 是这个规模下最合理的取舍：调度一轮的计算量是 O(队列长度 × 节点数)，微秒级，一把锁完全不是瓶颈。
    kube-scheduler 也是"单个调度循环 + 内存缓存 + 选主"的模型。
  - B 说明了另一种扩展路线：把状态全部放进数据库，副本做成无状态。
- 一致性：A 模式下如果落库失败，立即从数据库重建内存状态（`test_failed_write_rolls_back_memory`），保证内存和磁盘不会分叉。
- 重启恢复：GPU 归属是任务上的字段，**加载任务就等于恢复了资源账本**。加载时会检查不变量，
  如果数据库里出现两张任务占同一张卡这类脏数据，直接报错拒绝启动（`test_restart_with_inconsistent_db_fails_loudly`），而不是带病运行。

### 多副本怎么避免重复调度

- A 模式：用 **leader election**。K8s 里用 `coordination.k8s.io/v1` 的 Lease 对象（client-go 的 `leaderelection` 包，
  kube-scheduler 和 controller-manager 都用它），只有 leader 运行调度和处理写请求，follower 只读或转发。
  `test_two_lock_managers_on_one_db_are_unsafe` 演示了不选主会怎样：副本 b 的内存视图是过期的，它会把 node-a 再分配一次。
- B 模式：不需要选主。`test_transactional_replicas_share_one_db_safely` 让两个"副本"（两个独立连接）
  并发提交 60 个任务，没有任何超卖。

### 验证

- `test_concurrency.py`：用 `threading.Barrier` 让 12 个线程在同一时刻提交，共提交 60 个任务，断言没有任何一张卡被分配两次；
- `test_persistence.py`：重启恢复、脏数据拒绝启动、写失败时回滚内存、模拟执行器到时自动完成；
- `tests/api/test_api.py`：完整的 HTTP 测试，在 lock 和 transaction 两种模式下各跑一遍。

### 后果

- 好处：默认路径简单、快；水平扩展的两条路线都有实现或测试作证。
- 代价：SQLite 只适合单机。真正上多机多副本时，B 模式应该换成 PostgreSQL（`SERIALIZABLE` 或 `SELECT … FOR UPDATE`），A 模式要加 Lease 选主。
- 何时推翻：任务量到十万级时，B 模式的全量重读不可接受，应改为增量调度加行级锁；或者直接用 K8s API 作为存储（ADR-0006）。

## 参考

- SQLite 事务与 `BEGIN IMMEDIATE`: https://www.sqlite.org/lang_transaction.html
- SQLite WAL: https://www.sqlite.org/wal.html
- client-go leader election: https://pkg.go.dev/k8s.io/client-go/tools/leaderelection
- RFC 9457 Problem Details（API 错误格式）: https://www.rfc-editor.org/rfc/rfc9457
