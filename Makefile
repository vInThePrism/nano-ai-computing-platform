# 统一入口：本地和 CI 跑完全相同的命令
.PHONY: help lint fmt test typecheck check gen-api dev-backend dev-frontend cluster-up cluster-up-lite cluster-down e2e images deploy-kind up

help:  ## 列出可用命令
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-14s %s\n",$$1,$$2}'

lint:  ## 代码风格检查（ruff）
	cd backend && uv run ruff check . && uv run ruff format --check .

fmt:  ## 自动格式化
	cd backend && uv run ruff check --fix . && uv run ruff format .

typecheck:  ## 类型检查（mypy --strict）
	cd backend && uv run mypy

test:  ## 运行后端测试（含覆盖率）
	cd backend && uv run pytest --cov=miniai --cov-report=term-missing

check: lint typecheck test  ## CI 跑的全部检查

gen-api:  ## 从后端导出 OpenAPI 并生成前端 TS 类型
	cd backend && uv run python -m miniai.api.export_openapi > ../frontend/src/api/openapi.json
	cd frontend && npm run gen:api

dev-backend:  ## 启动后端（http://localhost:8000，API 文档 /docs）
	cd backend && uv run uvicorn miniai.api.app:app --reload --port 8000

dev-frontend:  ## 启动前端（http://localhost:5173）
	cd frontend && npm install && npm run dev

cluster-up:  ## kind + KWOK 假 GPU 节点 + Kueue（需要 Docker）
	deploy/cluster/up-kind.sh

cluster-up-lite:  ## 仅 KWOK 二进制控制面（不需要 Docker，不含 Kueue）
	deploy/cluster/up-kwok.sh

cluster-down:  ## 删除本地集群
	deploy/cluster/down.sh

e2e:  ## 在当前 kubectl 上下文的集群上跑三种 K8s 模式的端到端测试
	cd backend && MINIAI_E2E=1 uv run pytest tests/e2e -v

up:  ## Docker Compose 一键启动模拟模式（http://localhost:8080）
	docker compose up --build

images:  ## 构建前后端镜像
	docker build -t miniai-backend:local backend
	docker build -t miniai-frontend:local frontend

deploy-kind: images  ## 把平台本身部署进 kind 集群（kubernetes 后端 + platform 模式）
	kind load docker-image miniai-backend:local miniai-frontend:local --name miniai
	kubectl apply -k deploy/k8s/overlays/kubernetes
	kubectl -n miniai rollout status deploy/backend deploy/frontend --timeout=180s
	@echo "kubectl -n miniai port-forward svc/frontend 8080:80  ->  http://localhost:8080"
