---
status: accepted
date: 2026-12-05
---

# 前端：React + Vite + Ant Design + TanStack Query，类型从 OpenAPI 生成，2 秒轮询刷新

## 背景与问题

题目要求的 Web 页面要能提交任务、展示任务列表和状态、展示节点 GPU 使用情况、完成或取消任务，并给出必要的异常提示。
前后端要走真实 API。UI 不需要复杂，但必须好用，最好一眼就能看出"哪张卡被谁占着"。

## 决策驱动因素

- 尽量复用成熟的开源组件，少写样式和状态管理代码；
- 前后端接口不能悄悄不一致；
- 调度器会自己改状态（排队任务被调度、模拟执行器到时完成），页面要能自动跟上。

## 候选方案

| 层 | 候选 | 取舍 |
|---|---|---|
| 框架 | **React** / Vue / 后端直出 HTML + htmx / Streamlit | React 生态最大；htmx 省掉前端工程，但题目考察的是"前后端链路"；Streamlit 不是真正的前后端分离 |
| 构建 | **Vite** / Next.js / CRA | 这是一个纯客户端的管理台，不需要 SSR，Next.js 偏重；CRA 已停止维护 |
| 组件库 | **Ant Design** / MUI / shadcn/ui + Tailwind | antd 的 Table（筛选、排序、分页）、Form 校验、Popconfirm、message 都开箱即用，国内中后台的事实标准，自带中文语言包；shadcn 更灵活，但表格和表单要自己拼 |
| 服务端状态 | **TanStack Query** / 手写 `useEffect + fetch` / Redux Toolkit Query | TanStack Query 内置轮询、缓存、请求去重、变更后失效重拉；手写容易出现竞态和重复请求 |
| API 类型 | **openapi-typescript + openapi-fetch** / 手写 TS 类型 / orval 生成 hooks | 后端 FastAPI 自动产出 OpenAPI，前端从它生成类型，接口改了编译期就报错；orval 生成得更多，但引入的抽象也更多 |
| 实时刷新 | **轮询（2 秒）** / SSE / WebSocket | 见下文 |

## 决定

**React 19 + Vite + TypeScript + Ant Design 5 + TanStack Query 5 + openapi-typescript/openapi-fetch。**

**为什么用轮询而不是 SSE 或 WebSocket**：

- 状态变化的频率是秒级，数据量很小（几十个任务），2 秒轮询的开销可以忽略；
- 轮询是无状态的，后端多副本、重启、网络抖动都不需要额外处理；SSE 和 WebSocket 要处理断线重连，
  在 transaction 模式（ADR-0004）下还需要跨副本广播事件；
- 后续想升级时，后端加一个 `GET /api/v1/events`（SSE），前端收到事件后调用 `queryClient.invalidateQueries()` 即可，组件不需要改。
  K8s 模式下状态本身来自 informer 的 watch（ADR-0006），届时 SSE 会更自然。

**校验放在哪里**：前端表单做即时校验（必填、整数、1 到最大单节点容量），提升体验；**后端校验才是事实来源**，
前端把后端返回的 RFC 9457 `detail` 原样展示。例如两个人同时点"完成"，后到的那个会看到 409 的原因。

**跨域**：开发时由 Vite 把 `/api` 代理到后端，部署时由 nginx 反向代理，浏览器只看到同一个源，不需要 CORS。

### 页面上能看到什么

- 每个节点一张卡片，**每张 GPU 一个格子**，按任务着色，鼠标悬停显示任务名；被预留的节点显示"已预留"标签，并解释原因；
- 任务表：状态筛选、按 GPU 数 / 优先级 / 时间排序、队列位置、排队原因、节点和卡号；
- 提交以后立刻提示结果："分配到 node-a GPU [0,1,2,3]"或"排队：waiting for …"。

![Web UI](../images/web-ui.png)

### 后果

- 好处：几乎没有手写样式，组件和数据层都是社区标准；接口有类型保证。
- 代价：Vite 8 模板默认使用 TypeScript 7（Go 原生编译器），而 openapi-typescript 7 依赖 TypeScript 5 的编译器 API，peer 依赖冲突。
  处理办法：生成脚本用 `npx openapi-typescript@7.13.0` 在独立环境运行（锁定版本），不污染项目依赖；CI 里有一步检查生成文件与后端是否一致。
- 代价：antd 打包后约 360 KB（gzip），对内部管理台可以接受；需要可以按路由拆包。
- 何时推翻：任务量大、需要秒级以下的实时性时，改用 SSE；需要多页面时加 React Router。

## 参考

- TanStack Query 轮询: https://tanstack.com/query/latest/docs/framework/react/guides/window-focus-refetching
- openapi-typescript / openapi-fetch: https://openapi-ts.dev/
- Ant Design: https://ant.design/
