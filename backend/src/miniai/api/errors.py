"""STEP 5 — 边界处理：所有错误统一为 RFC 9457 ``application/problem+json``。

| 情形                                         | 状态码 |
|----------------------------------------------|--------|
| 请求体不合法（gpus 为 0、负数、布尔值、超过最大单节点卡数；名称为空） | 422 |
| 任务不存在                                     | 404    |
| 状态机不允许（重复完成/取消、完成排队中的任务）    | 409    |
| 路由里抛出的 HTTPException                      | 原状态码 |

The scheduler core raises domain errors (core/models.py); this module is the only
place that turns them into HTTP. See docs/steps/step5-api-ui.md.
"""

from __future__ import annotations

from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from miniai.core import InvalidRequestError, InvalidTransitionError, TaskNotFoundError

from .schemas import Problem

PROBLEM_JSON = "application/problem+json"


def _problem(status_code: int, title: str, detail: str, **extra: object) -> JSONResponse:
    body = Problem(title=title, status=status_code, detail=detail, **extra)  # type: ignore[arg-type]
    return JSONResponse(
        body.model_dump(exclude_none=True), status_code=status_code, media_type=PROBLEM_JSON
    )


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(TaskNotFoundError)
    async def not_found(_: Request, exc: TaskNotFoundError) -> JSONResponse:
        return _problem(404, "Task not found", str(exc), task_id=exc.task_id)

    @app.exception_handler(InvalidTransitionError)
    async def conflict(_: Request, exc: InvalidTransitionError) -> JSONResponse:
        return _problem(
            409,
            "Invalid state transition",
            str(exc),
            task_id=exc.task_id,
            current_status=exc.current,
        )

    @app.exception_handler(InvalidRequestError)
    async def invalid(_: Request, exc: InvalidRequestError) -> JSONResponse:
        return _problem(422, "Invalid task request", str(exc))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Every error is problem+json, including HTTPException from routers: the
        # generated SDK parses error bodies by the declared Problem schema.
        return _problem(exc.status_code, HTTPStatus(exc.status_code).phrase, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}" for e in exc.errors()
        )
        return _problem(422, "Invalid task request", detail)
