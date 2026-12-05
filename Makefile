# 统一入口：本地和 CI 跑完全相同的命令
.PHONY: help lint fmt test typecheck check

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
