"""Runtime configuration from environment variables (12-factor style)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from miniai.core import QueueingStrategy


class NodeSpec(BaseModel):
    name: str
    gpus: int = Field(gt=0)
    gpu_model: str = "generic"
    ready: bool = True


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MINIAI_", env_file=".env", extra="ignore")

    backend: Literal["simulated", "kubernetes"] = "simulated"
    """simulated: built-in scheduler. kubernetes: delegate to a real cluster."""

    consistency: Literal["lock", "transaction"] = "lock"
    """lock: single writer, in-memory scheduler guarded by a mutex (default).
    transaction: DB is the source of truth; each request is one SQLite write
    transaction, so several API replicas may share one database file."""

    store: Literal["sqlite", "memory"] = "sqlite"
    db_path: str = "data/miniai.db"

    placement: Literal["best-fit", "first-fit", "worst-fit"] = "best-fit"
    queueing: QueueingStrategy = QueueingStrategy.BACKFILL_RESERVE
    nodes: list[NodeSpec] = Field(
        default_factory=lambda: [NodeSpec(name="node-a", gpus=4), NodeSpec(name="node-b", gpus=2)]
    )

    # ---- Kubernetes backend (MINIAI_BACKEND=kubernetes)
    k8s_mode: Literal["native", "kueue", "platform"] = "platform"
    """native: Job + kube-scheduler. kueue: Job in a Kueue LocalQueue.
    platform: suspended Job admitted by this platform's own scheduler."""
    k8s_namespace: str = "miniai"
    k8s_image: str = "busybox:1.36"
    k8s_local_queue: str = "gpu-queue"
    k8s_node_selector: str = "miniai.io/pool notin (lab)"
    """Nodes this platform schedules onto (label selector)."""
    k8s_simulate: bool = True
    """Add KWOK tolerations so tasks run on the simulated GPU nodes."""

    executor_interval_s: float = 1.0
    """How often the simulated executor checks for tasks whose duration elapsed."""

    cors_origins: list[str] = ["http://localhost:5173"]
