"""FastAPI application: REST API under /api/v1 plus health probes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CollectorRegistry
from prometheus_fastapi_instrumentator import Instrumentator
from starlette.exceptions import HTTPException as StarletteHTTPException

from miniai.core import (
    PLACEMENTS,
    InvalidRequestError,
    InvalidTransitionError,
    Node,
    Scheduler,
    Task,
    TaskNotFoundError,
    TaskStatus,
)
from miniai.service import (
    ResourceManager,
    SimulatedResourceManager,
    TransactionalResourceManager,
)
from miniai.settings import Settings
from miniai.store import InMemoryTaskRepository, SqliteTaskRepository, TaskRepository

from .metrics import PlatformCollector
from .schemas import ClusterSummary, NodeOut, Problem, TaskCreate, TaskOut

log = logging.getLogger("miniai")

PROBLEM_JSON = "application/problem+json"


def build_resource_manager(settings: Settings) -> ResourceManager:
    if settings.backend == "kubernetes":
        from miniai.k8s import KubernetesResourceManager, QueueMode

        return KubernetesResourceManager(
            QueueMode(settings.k8s_mode),
            namespace=settings.k8s_namespace,
            image=settings.k8s_image,
            local_queue=settings.k8s_local_queue,
            simulate=settings.k8s_simulate,
            placement=PLACEMENTS[settings.placement](),
            queueing=settings.queueing,
            node_selector=settings.k8s_node_selector,
        )
    nodes = tuple(Node(n.name, n.gpus, n.gpu_model) for n in settings.nodes)

    def factory() -> Scheduler:
        return Scheduler(
            nodes, placement=PLACEMENTS[settings.placement](), queueing=settings.queueing
        )

    if settings.consistency == "transaction":
        if settings.store != "sqlite":
            raise ValueError("consistency=transaction requires store=sqlite")
        return TransactionalResourceManager(nodes, SqliteTaskRepository(settings.db_path), factory)
    repo: TaskRepository = (
        SqliteTaskRepository(settings.db_path)
        if settings.store == "sqlite"
        else InMemoryTaskRepository()
    )
    return SimulatedResourceManager(factory(), repo)


def _rm_dep(request: Request) -> ResourceManager:
    rm: ResourceManager = request.app.state.rm
    return rm


# Module level on purpose: with `from __future__ import annotations` FastAPI resolves
# dependency annotations by name from module globals.
RM = Annotated[ResourceManager, Depends(_rm_dep)]


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        rm = build_resource_manager(settings)
        app.state.rm = rm
        executor = asyncio.create_task(_run_executor(rm, settings.executor_interval_s))
        log.info(
            "started backend=%s placement=%s queueing=%s",
            settings.backend,
            settings.consistency,
            settings.placement,
            settings.queueing.value,
        )
        try:
            yield
        finally:
            executor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await executor
            rm.close()

    app = FastAPI(
        title="Nano AI Computing Platform",
        version="0.1.0",
        lifespan=lifespan,
        # operationId = function name, so generated SDKs get submit_training_job()
        # instead of submit_training_job_api_v1_training_jobs_post().
        generate_unique_id_function=lambda route: route.name,
        responses={404: {"model": Problem}, 409: {"model": Problem}, 422: {"model": Problem}},
    )
    app.state.settings = settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    _install_error_handlers(app)

    # Per-app registry so several apps (tests) in one process don't collide.
    registry = CollectorRegistry()
    registry.register(PlatformCollector(lambda: getattr(app.state, "rm", None)))
    Instrumentator(
        registry=registry, excluded_handlers=["/metrics", "/healthz", "/readyz"]
    ).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)

    # Distributed training jobs on the lab pool (Kueue); needs a cluster at call time.
    from .training import router as training_router

    app.include_router(training_router)

    @app.post("/api/v1/tasks", status_code=status.HTTP_201_CREATED, tags=["tasks"])
    def submit_task(body: TaskCreate, rm: RM) -> TaskOut:
        """Submit a task. It starts RUNNING if GPUs are free, otherwise QUEUED."""
        task = rm.submit(body.name, body.gpus, body.priority, body.duration_s)
        return _with_position(rm, [task])[0]

    @app.get("/api/v1/tasks", tags=["tasks"])
    def list_tasks(
        rm: RM, status_: Annotated[TaskStatus | None, Query(alias="status")] = None
    ) -> list[TaskOut]:
        tasks = rm.list_tasks()
        out = _with_position(rm, tasks)
        return [t for t in out if status_ is None or t.status == status_]

    @app.get("/api/v1/tasks/{task_id}", tags=["tasks"])
    def get_task(task_id: str, rm: RM) -> TaskOut:
        return _with_position(rm, [rm.get_task(task_id)])[0]

    @app.post("/api/v1/tasks/{task_id}/complete", tags=["tasks"])
    def complete_task(task_id: str, rm: RM) -> TaskOut:
        """Mark a RUNNING task completed. Releases its GPUs and triggers scheduling."""
        return TaskOut.from_task(rm.complete(task_id))

    @app.post("/api/v1/tasks/{task_id}/cancel", tags=["tasks"])
    def cancel_task(task_id: str, rm: RM) -> TaskOut:
        """Cancel a QUEUED or RUNNING task."""
        return TaskOut.from_task(rm.cancel(task_id))

    @app.get("/api/v1/nodes", tags=["cluster"])
    def list_nodes(rm: RM) -> list[NodeOut]:
        return [NodeOut.from_usage(u) for u in rm.usage()]

    @app.get("/api/v1/cluster", tags=["cluster"])
    def cluster_summary(rm: RM) -> ClusterSummary:
        usage = rm.usage()
        counts = dict.fromkeys(TaskStatus, 0)
        for t in rm.list_tasks():
            counts[t.status] += 1
        placement, queueing = rm.policy
        return ClusterSummary(
            backend=rm.kind,
            placement=placement,
            queueing=queueing,
            total_gpus=sum(u.capacity for u in usage),
            used_gpus=sum(u.used for u in usage),
            tasks_by_status=counts,
        )

    @app.get("/healthz", tags=["ops"], include_in_schema=False)
    def healthz() -> dict[str, str]:
        """Liveness: the process is up."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"], include_in_schema=False)
    def readyz(rm: RM) -> dict[str, str]:
        """Readiness: state has been restored and the scheduler is serving."""
        rm.usage()
        return {"status": "ready"}

    return app


def _with_position(rm: ResourceManager, tasks: list[Task]) -> list[TaskOut]:
    pos = rm.queue_positions()
    return [TaskOut.from_task(t, pos.get(t.id)) for t in tasks]


async def _run_executor(rm: ResourceManager, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            for t in await asyncio.to_thread(rm.tick):
                log.info("task %s finished after simulated duration", t.id)
        except Exception:  # keep the loop alive; one bad tick must not kill it
            log.exception("simulated executor tick failed")


def _problem(status_code: int, title: str, detail: str, **extra: object) -> JSONResponse:
    body = Problem(title=title, status=status_code, detail=detail, **extra)  # type: ignore[arg-type]
    return JSONResponse(
        body.model_dump(exclude_none=True), status_code=status_code, media_type=PROBLEM_JSON
    )


def _install_error_handlers(app: FastAPI) -> None:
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


app = create_app()
