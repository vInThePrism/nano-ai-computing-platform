"""Kubernetes backend: tasks run as batch/v1 Jobs. See docs/adr/0006."""

from .manager import KubernetesResourceManager
from .objects import QueueMode, build_job, task_from_job

__all__ = ["KubernetesResourceManager", "QueueMode", "build_job", "task_from_job"]
