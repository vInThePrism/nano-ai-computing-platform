# 故事扩展（"一家 AI 公司的一天：五场事故"）的入口。主线五步见 ../Makefile。
.PHONY: help lint typecheck test check cluster-up cluster-up-lite cluster-down lab-up demo story e2e sdk deploy-kind

help:  ## 列出可用命令
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-16s %s\n",$$1,$$2}'

lint:  ## ruff
	cd backend && uv run ruff check . && uv run ruff format --check .

typecheck:  ## mypy --strict
	cd backend && uv run mypy

test:  ## 扩展的单元测试（需要集群的场景默认跳过）
	cd backend && uv run pytest

check: lint typecheck test  ## lint + typecheck + test

cluster-up:  ## kind：主线集群 + 调度实验室 + KubeRay + miniai-scheduler（需要 Docker）
	deploy/cluster/up-kind.sh

cluster-up-lite:  ## 不需要 Docker：KWOK 二进制控制面 + 本地 Kueue + 实验室 + MultiKueue
	deploy/cluster/up-kwok.sh

cluster-down:  ## 删除主集群、MultiKueue worker 和本地进程
	deploy/cluster/down.sh

lab-up:  ## 在当前集群加上调度实验室（4x8 H800、2 机柜、2 租户 Cohort）
	deploy/cluster/lab/up.sh

demo:  ## 逐个场景讲解并现场验证（DEMO=gang 只跑一个；PAUSE=1 每步停顿）
	cd backend && uv run python -m miniai_ext.lab $(if $(DEMO),run $(DEMO),all) $(if $(PAUSE),--pause,)

story:  ## 一家 AI 公司的一天，5 场事故 x 中间件救场（ACT=0900；PAUSE=1；DEEP=1；OFFLINE=1 无集群）
	cd backend && uv run python -m miniai_ext.lab story $(foreach a,$(ACT),--act $(a)) $(if $(PAUSE),--pause,) $(if $(DEEP),--deep,) $(if $(OFFLINE),--offline,)

e2e:  ## 在实验室集群上跑全部场景
	cd backend && MINIAI_E2E=1 uv run pytest tests/scenarios -v

sdk:  ## 从扩展 API 的 OpenAPI 重新生成 Python SDK（sdk/python/miniai-client）
	cd backend && uv run python -m miniai_ext.export_openapi > ../sdk/python/openapi.json
	cd sdk/python && uvx openapi-python-client@0.30.0 generate --path openapi.json --meta uv \
		--config openapi-python-client.yaml --output-path miniai-client --overwrite

deploy-kind:  ## 把平台本身部署进 kind 集群（kubernetes 后端 + platform 模式）
	docker build -t miniai-backend:local ../backend
	docker build -t miniai-frontend:local ../frontend
	kind load docker-image miniai-backend:local miniai-frontend:local --name miniai
	kubectl apply -k deploy/k8s/overlays/kubernetes
	kubectl -n miniai rollout status deploy/backend deploy/frontend --timeout=180s
	@echo "kubectl -n miniai port-forward svc/frontend 8080:80  ->  http://localhost:8080"
