"""HTTP request/response models (the public API contract)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from miniai.core import NodeUsage, Task, TaskStatus


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=63, examples=["llama-sft"])
    # StrictInt: "2", 1.5 and true are rejected instead of being coerced.
    gpus: StrictInt = Field(ge=1, examples=[2])
    priority: StrictInt = Field(default=0, ge=0, le=100)
    duration_s: float | None = Field(
        default=None, gt=0, le=86_400, description="Simulated run time; omit to finish manually"
    )


class TaskOut(BaseModel):
    id: str
    name: str
    gpus: int
    priority: int
    status: TaskStatus
    node: str | None
    gpu_ids: list[int]
    created_at: float
    started_at: float | None
    finished_at: float | None
    reason: str | None
    duration_s: float | None
    queue_position: int | None = None

    @classmethod
    def from_task(cls, t: Task, queue_position: int | None = None) -> TaskOut:
        return cls(
            id=t.id,
            name=t.name,
            gpus=t.gpus,
            priority=t.priority,
            status=t.status,
            node=t.node,
            gpu_ids=t.gpu_ids,
            created_at=t.created_at,
            started_at=t.started_at,
            finished_at=t.finished_at,
            reason=t.reason,
            duration_s=t.duration_s,
            queue_position=queue_position,
        )


class GpuSlot(BaseModel):
    index: int
    task_id: str | None


class NodeOut(BaseModel):
    name: str
    gpu_model: str
    capacity: int
    used: int
    free: int
    reserved_for: str | None
    gpus: list[GpuSlot]

    @classmethod
    def from_usage(cls, u: NodeUsage) -> NodeOut:
        return cls(
            name=u.name,
            gpu_model=u.gpu_model,
            capacity=u.capacity,
            used=u.used,
            free=u.free,
            reserved_for=u.reserved_for,
            gpus=[GpuSlot(index=i, task_id=u.allocations.get(i)) for i in range(u.capacity)],
        )


class ClusterSummary(BaseModel):
    backend: str
    placement: str
    queueing: str
    total_gpus: int
    used_gpus: int
    tasks_by_status: dict[TaskStatus, int]


class Problem(BaseModel):
    """RFC 9457 problem details."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None
    task_id: str | None = None
    current_status: TaskStatus | None = None
