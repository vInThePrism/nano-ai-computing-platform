# 第 5 步：边界处理和最小页面

## 做了什么

| 部分 | 实现 |
|---|---|
| 请求校验 | [`backend/src/miniai/api/schemas.py`](../../backend/src/miniai/api/schemas.py)（Pydantic：`gpus` 为严格正整数，拒绝布尔值、小数、字符串和多余字段）+ 调度核心的 `validate_request()`（`core/scheduler.py`：大于最大单节点卡数，最大值从节点实时读取，不写死 4） |
| 错误统一格式 | [`backend/src/miniai/api/errors.py`](../../backend/src/miniai/api/errors.py)：所有错误都是 RFC 9457 `application/problem+json` |
| 状态机 | [`backend/src/miniai/core/models.py`](../../backend/src/miniai/core/models.py)：只有 RUNNING 能完成，只有未结束的能取消，非法转移抛 `InvalidTransitionError` |
| 页面 | [`frontend/`](../../frontend/)：Vite + React + TypeScript + antd；`src/components/SubmitForm.tsx`（提交）、`TaskTable.tsx`（列表、筛选、排队位置和原因、完成和取消按钮）、`ClusterView.tsx`（GPU 卡位图）；`src/api/` 的类型由后端 OpenAPI 生成（`make gen-api`），CI 检查没有漂移 |

**错误码表**：

| 情形 | 状态码 |
|---|---|
| `gpus` 为 0、负数、小数、字符串、布尔值；名称为空；缺字段；多余字段 | 422 |
| `gpus` 大于最大单节点卡数（不允许跨节点拆分，永远放不下） | 422，detail 说明最大节点有几张 |
| 任务不存在（查询、完成、取消） | 404 |
| 重复完成、重复取消、完成排队中的任务、取消已结束的任务 | 409，带 `current_status` |

**取消排队中和运行中**：模拟模式下排队中的取消不释放任何卡，运行中的取消释放卡并触发调度。K8s 模式见[第 3 步](step3-status.md)：native 模式下排队中的 Job 并没有挂起（它有一个 Pending 的 Pod），所以走 `activeDeadlineSeconds` 分支；kueue / platform 模式下排队中的 Job 是挂起的，走"保持挂起 + 摘掉队列标签"分支。

## 验证

- [`backend/tests/step5_api/test_api.py`](../../backend/tests/step5_api/test_api.py)：通过真实 HTTP 跑题目的 6 个场景（锁和事务两种并发模型各一遍）、10 种非法请求都是 422 problem+json、重复完成/取消 409 且用量不变、不存在的任务 404、指标。
- [`backend/tests/e2e/test_k8s_modes.py`](../../backend/tests/e2e/test_k8s_modes.py)：同样的场景在三种 K8s 模式下各跑一遍（`make e2e`）。
- 浏览器：`make dev`，打开 http://localhost:5173 ，提交 4、2、1 卡，点"完成"和"取消"，再提交 0 卡或 5 卡看错误提示。
