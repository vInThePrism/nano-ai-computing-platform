# 统一入口：本地和 CI 跑完全相同的命令。五步对照见 docs/steps/README.md。
# 故事扩展（make story、调度实验室等）在 extension/Makefile：make -C extension help
SHELL := bash
.PHONY: help dev dev-backend dev-frontend lint fmt typecheck test check gen-api \
        cluster-up cluster-up-kwok cluster-down e2e up images demo-reset

help:  ## 列出可用命令
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-16s %s\n",$$1,$$2}'

# ---------------------------------------------------------------- 本地运行（模拟模式，不需要 K8s）
dev:  ## 一条命令起前后端（后端 :8000，页面 http://localhost:5173），Ctrl-C 一起退出
	cd backend && uv sync --locked -q
	cd frontend && npm ci --silent
	@trap 'kill 0' EXIT; \
	  (cd backend && uv run uvicorn miniai.api.app:app --port 8000) & \
	  (cd frontend && npm run dev -- --strictPort) & \
	  wait

demo-reset:  ## 清空模拟模式的任务数据（面试演示前用，之后再 make dev）
	rm -f backend/data/miniai.db backend/data/miniai.db-wal backend/data/miniai.db-shm

dev-backend:  ## 只起后端（http://localhost:8000，API 文档 /docs）
	cd backend && uv run uvicorn miniai.api.app:app --reload --port 8000

dev-frontend:  ## 只起前端（http://localhost:5173，/api 代理到 :8000）
	cd frontend && npm install && npm run dev

up:  ## Docker Compose 起模拟模式（http://localhost:8080）
	docker compose up --build

# ---------------------------------------------------------------- STEP 1：检查（CI 跑的就是这些）
lint:  ## 代码风格检查（ruff）
	cd backend && uv run ruff check . && uv run ruff format --check .

fmt:  ## 自动格式化
	cd backend && uv run ruff check --fix . && uv run ruff format .

typecheck:  ## 类型检查（mypy --strict）
	cd backend && uv run mypy

test:  ## 后端测试（含覆盖率；集群相关的 e2e 默认跳过）
	cd backend && uv run pytest --cov=miniai --cov-report=term-missing

check: lint typecheck test  ## lint + typecheck + test

gen-api:  ## 从后端导出 OpenAPI 并生成前端 TS 类型（STEP 5）
	cd backend && uv run python -m miniai.api.export_openapi > ../frontend/src/api/openapi.json
	cd frontend && npm run gen:api

# ---------------------------------------------------------------- STEP 1/4：本地假 GPU 集群
cluster-up:  ## kind + KWOK 假 GPU 节点（node-a 4、node-b 2）+ Kueue（需要 Docker）
	deploy/cluster/up-kind.sh

cluster-up-kwok:  ## 不需要 Docker：KWOK 二进制控制面 + 本地进程 Kueue
	deploy/cluster/up-kwok.sh --kueue

cluster-down:  ## 删除本地集群
	deploy/cluster/down.sh

e2e:  ## STEP 3-5：在当前 kubectl 上下文的集群上，native / kueue / platform 三种模式各跑 6 个场景
	cd backend && MINIAI_E2E=1 uv run pytest tests/e2e -v

images:  ## 构建前后端镜像
	docker build -t miniai-backend:local backend
	docker build -t miniai-frontend:local frontend
