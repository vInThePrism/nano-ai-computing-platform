"""Prometheus metrics.

Two layers, both from existing open-source libraries:

* HTTP RED metrics (rate / errors / duration per route) from
  prometheus-fastapi-instrumentator - nothing hand-written.
* Domain metrics from a *custom Collector*: values are read from the resource
  manager at scrape time instead of being incremented/decremented in business
  code. Same principle as the scheduler's "derive, don't count" ledger: a gauge
  that is computed on demand can never drift from the truth
  (this is also how kube-state-metrics works).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator

from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from miniai.core import TaskStatus
from miniai.service import ResourceManager


class PlatformCollector(Collector):
    def __init__(self, get_rm: Callable[[], ResourceManager | None]) -> None:
        self._get_rm = get_rm

    def collect(self) -> Iterator[GaugeMetricFamily]:
        rm = self._get_rm()
        if rm is None:
            return
        capacity = GaugeMetricFamily(
            "miniai_node_gpus", "GPUs on a node", labels=["node", "gpu_model"]
        )
        used = GaugeMetricFamily(
            "miniai_node_gpus_allocated", "GPUs allocated to running tasks", labels=["node"]
        )
        reserved = GaugeMetricFamily(
            "miniai_node_reserved", "1 if the node is reserved for a queued task", labels=["node"]
        )
        for u in rm.usage():
            capacity.add_metric([u.name, u.gpu_model], u.capacity)
            used.add_metric([u.name], u.used)
            reserved.add_metric([u.name], 1 if u.reserved_for else 0)

        tasks = GaugeMetricFamily("miniai_tasks", "Tasks by status", labels=["status"])
        counts = dict.fromkeys(TaskStatus, 0)
        oldest_wait = 0.0
        now = time.time()
        for t in rm.list_tasks():
            counts[t.status] += 1
            if t.status is TaskStatus.QUEUED:
                oldest_wait = max(oldest_wait, now - t.created_at)
        for s, n in counts.items():
            tasks.add_metric([s.value], n)
        wait = GaugeMetricFamily(
            "miniai_queue_oldest_wait_seconds",
            "How long the oldest queued task has been waiting",
            value=oldest_wait,
        )
        yield from (capacity, used, reserved, tasks, wait)
