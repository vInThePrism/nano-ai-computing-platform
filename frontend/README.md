# 前端

React + Vite + TypeScript + Ant Design + TanStack Query。选型理由见 [ADR-0005](../docs/adr/0005-frontend.md)。

```bash
npm install
npm run dev        # http://localhost:5173，/api 代理到 http://localhost:8000
npm run gen:api    # 后端接口变化后重新生成 src/api/schema.d.ts（或在仓库根目录 make gen-api）
npm run build
```
