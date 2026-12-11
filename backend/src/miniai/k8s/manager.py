"""Resource manager that runs tasks as Kubernetes Jobs (STEP 2-4).

Where each step lives in this file:

* STEP 2  submit()                         validate, build the Job (job.py), create it
* STEP 3  __init__ informers, _snapshot(),  list-watch cache -> status (status.py);
          complete(), cancel()              complete = annotate the Pod (KWOK Stage);
                                            cancel = annotate the Job + suspend-keep /
                                            activeDeadlineSeconds, never delete it
* STEP 4  _queue_reasons(), workloads       Kueue mode (kueue.py);
          reconcile_platform()              platform mode, a third implementation

Kubernetes is the source of truth: a task *is* a Job (its labels/annotations
hold the platform metadata), and status is derived from the Job + Pod objects
kept fresh by informers. The platform has no database in this mode, so a
restart loses nothing: it simply re-lists.

Three queueing modes (see objects.QueueMode and docs/adr/0006):

* native   - Job created immediately; kube-scheduler keeps the Pod Pending
             until a node has enough ``nvidia.com/gpu``.
* kueue    - Job created suspended in a Kueue LocalQueue; Kueue admits it by
             GPU quota (+ Topology-Aware Scheduling for "one node"), then
             kube-scheduler binds it.
* platform - Job created suspended; this process runs the same core Scheduler
             as the simulated backend (Best Fit + BackfillReserve), picks the
             node, injects a nodeSelector and un-suspends the Job. This is
             a tiny Kueue: the same "suspend + mutate scheduling directives"
             mechanism, but our own policy.
"""

from __future__ import annotations

import copy
import logging
import threading
import time
import uuid
from typing import Any

from kubernetes import client, config

from miniai.core import (
    InvalidRequestError,
    InvalidTransitionError,
    Node,
    NodeUsage,
    PlacementStrategy,
    QueueingStrategy,
    Scheduler,
    Task,
    TaskNotFoundError,
    TaskStatus,
)

from .informer import Informer
from .job import (
    A_CANCELED,
    A_COMPLETE,
    HOSTNAME,
    L_MANAGED,
    MANAGER,
    JobSpec,
    QueueMode,
    build_job,
    job_name,
)
from .kueue import KUEUE_GROUP, KUEUE_QUEUE, KUEUE_VERSION, queue_reasons
from .status import gpu_nodes, node_usage, pod_is_active, task_from_job

log = logging.getLogger("miniai.k8s")

DEFAULT_NODE_SELECTOR = "miniai.io/pool notin (lab)"


def load_kube_config() -> client.ApiClient:
    try:
        config.load_incluster_config()  # running as a Pod with a ServiceAccount
    except config.ConfigException:
        config.load_kube_config()  # local dev: ~/.kube/config or $KUBECONFIG
    return client.ApiClient()


class KubernetesResourceManager:
    kind = "kubernetes"

    def __init__(
        self,
        mode: QueueMode,
        namespace: str = "miniai",
        image: str = "busybox:1.36",
        local_queue: str = "gpu-queue",
        simulate: bool = True,
        placement: PlacementStrategy | None = None,
        queueing: QueueingStrategy = QueueingStrategy.BACKFILL_RESERVE,
        api_client: client.ApiClient | None = None,
        kueue_version: str = KUEUE_VERSION,
        node_selector: str = DEFAULT_NODE_SELECTOR,
    ) -> None:
        self.mode = mode
        self.namespace = namespace
        self.image = image
        self.local_queue = local_queue
        self.simulate = simulate
        self._placement = placement
        self._queueing = queueing
        api = api_client or load_kube_config()
        self.batch = client.BatchV1Api(api)
        self.core = client.CoreV1Api(api)
        self.custom = client.CustomObjectsApi(api)

        self._lock = threading.RLock()
        self._dirty = threading.Event()
        self._stop = threading.Event()
        self._assumed: dict[str, str] = {}  # job name -> node, admitted but not yet observed
        self._platform_reasons: dict[str, str] = {}
        self._reserved: dict[str, str] = {}

        selector = f"{L_MANAGED}={MANAGER}"
        on_change = self._dirty.set
        self.jobs = Informer(
            "jobs",
            self.batch.list_namespaced_job,
            on_change,
            namespace=namespace,
            label_selector=selector,
        )
        self.pods = Informer(
            "pods",
            self.core.list_namespaced_pod,
            on_change,
            namespace=namespace,
            label_selector=selector,
        )
        # Only the platform's own pool: the scheduling lab's H800 nodes
        # (deploy/cluster/lab) belong to the lab tenants, not to these tasks.
        self.nodes_inf = Informer(
            "nodes", self.core.list_node, on_change, label_selector=node_selector
        )
        self._informers = [self.jobs, self.pods, self.nodes_inf]
        if mode is QueueMode.KUEUE:
            self.workloads = Informer(
                "workloads",
                self.custom.list_namespaced_custom_object,
                on_change,
                group=KUEUE_GROUP,
                version=kueue_version,
                namespace=namespace,
                plural="workloads",
            )
            self._informers.append(self.workloads)
        for inf in self._informers:
            inf.start()
        for inf in self._informers:
            if not inf.wait_synced(30):
                raise RuntimeError(f"informer {inf.name} did not sync; is the cluster reachable?")

        self._seq = time.time_ns() // 1000
        if mode is QueueMode.PLATFORM:
            self._loop = threading.Thread(target=self._platform_loop, daemon=True)
            self._loop.start()

    # ================================================================== reads
    @property
    def policy(self) -> tuple[str, str]:
        if self.mode is QueueMode.PLATFORM:
            return (self._placement.name if self._placement else "best-fit", self._queueing.value)
        if self.mode is QueueMode.KUEUE:
            return ("kube-scheduler", "Kueue")
        return ("kube-scheduler", "kube-scheduler")

    @property
    def nodes(self) -> tuple[Node, ...]:
        return tuple(gpu_nodes(self.nodes_inf.items()))

    def _queue_reasons(self) -> dict[str, str]:
        if self.mode is QueueMode.PLATFORM:
            return dict(self._platform_reasons)
        if self.mode is not QueueMode.KUEUE:
            return {}
        return queue_reasons(self.workloads.items())  # STEP 4: Workload conditions

    def _snapshot(self) -> list[Task]:
        pods_by_job: dict[str, list[dict[str, Any]]] = {}
        for p in self.pods.items():
            jn = (p["metadata"].get("labels") or {}).get("job-name")
            if jn:
                pods_by_job.setdefault(jn, []).append(p)
        reasons = self._queue_reasons()
        tasks = []
        for j in self.jobs.items():
            name = j["metadata"]["name"]
            try:
                tasks.append(task_from_job(j, pods_by_job.get(name, []), reasons.get(name)))
            except (KeyError, ValueError):
                log.warning("skipping malformed job %s", name)
        return sorted(tasks, key=lambda t: (t.created_at, t.seq))

    def list_tasks(self) -> list[Task]:
        return self._snapshot()

    def get_task(self, task_id: str) -> Task:
        for t in self._snapshot():
            if t.id == task_id:
                return t
        raise TaskNotFoundError(task_id)

    def queue_positions(self) -> dict[str, int]:
        queued = [t for t in self._snapshot() if t.status is TaskStatus.QUEUED]
        queued.sort(key=lambda t: (-t.priority, t.seq))
        return {t.id: i + 1 for i, t in enumerate(queued)}

    def usage(self) -> list[NodeUsage]:
        holders = [
            (t.node, t.id, t.gpus)
            for t in self._snapshot()
            if t.status is TaskStatus.RUNNING and t.node
        ]
        return node_usage(self.nodes, holders, self._reserved)

    # ================================================================= writes
    # STEP 2: submit = validate + create a Job. The informer sees it (read-your-writes).
    def submit(
        self, name: str, gpus: int, priority: int = 0, duration_s: float | None = None
    ) -> Task:
        nodes = self.nodes
        if not nodes:
            raise InvalidRequestError("the cluster has no GPU nodes")
        # Same up-front validation as the simulated backend (rejects > largest node).
        Scheduler(nodes).validate_request(name, gpus)
        with self._lock:
            self._seq += 1
            spec = JobSpec(
                uuid.uuid4().hex[:12], name.strip(), gpus, priority, duration_s, self._seq
            )
        body = build_job(
            spec, self.mode, self.namespace, self.image, self.local_queue, self.simulate
        )
        self.batch.create_namespaced_job(self.namespace, body)  # type: ignore[arg-type]
        return self._wait_for(spec.task_id, lambda t: True)

    # STEP 3: complete / cancel. Both are state-machine checked (409 on a repeat, STEP 5).
    def complete(self, task_id: str) -> Task:
        task = self.get_task(task_id)
        if task.status is not TaskStatus.RUNNING:
            raise InvalidTransitionError(task, TaskStatus.COMPLETED)
        # In a real cluster the workload finishes by itself. In the KWOK simulator a
        # Stage watches this annotation and moves the Pod to Succeeded; the Job
        # controller then marks the Job Complete, which releases the GPUs.
        for p in self.pods.items():
            labels = p["metadata"].get("labels") or {}
            if labels.get("job-name") == job_name(task_id) and pod_is_active(p):
                self.core.patch_namespaced_pod(
                    p["metadata"]["name"],
                    self.namespace,
                    {"metadata": {"annotations": {A_COMPLETE: "true"}}},
                )
        return self._wait_for(task_id, lambda t: t.status.is_terminal)

    def cancel(self, task_id: str) -> Task:
        task = self.get_task(task_id)
        if task.status.is_terminal:
            raise InvalidTransitionError(task, TaskStatus.CANCELED)
        patch: dict[str, Any] = {
            "metadata": {"annotations": {A_CANCELED: f"{time.time():.3f}"}},
        }
        job = next(j for j in self.jobs.items() if j["metadata"]["name"] == job_name(task_id))
        if job["spec"].get("suspend"):
            # Never admitted: keep it suspended forever as a record, and leave the
            # Kueue queue so it can't be admitted later (null deletes the label).
            patch["metadata"]["labels"] = {KUEUE_QUEUE: None}
        else:
            # Admitted (Running or Pending): a 1s deadline makes the Job controller
            # terminate its pods and mark the Job Failed/DeadlineExceeded, which
            # every queue (Kueue included) understands as "finished, free quota".
            patch["spec"] = {"activeDeadlineSeconds": 1}
        self.batch.patch_namespaced_job(job_name(task_id), self.namespace, patch)
        return self._wait_for(task_id, lambda t: t.status is TaskStatus.CANCELED)

    def tick(self, now: float | None = None) -> list[Task]:
        return []  # durations are simulated by KWOK stages, not by this process

    def close(self) -> None:
        self._stop.set()
        for inf in self._informers:
            inf.stop()

    def _wait_for(self, task_id: str, pred: Any, timeout: float = 3.0) -> Task:
        """Wait for the informer cache to reflect our own write (read-your-writes)."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                t = self.get_task(task_id)
                if pred(t) or time.monotonic() > deadline:
                    return t
            except TaskNotFoundError:
                if time.monotonic() > deadline:
                    raise
            time.sleep(0.05)

    # ============================================ STEP 4 (third impl): platform queueing
    def _platform_loop(self) -> None:
        while not self._stop.is_set():
            self._dirty.wait(timeout=5)  # event-driven, with a periodic resync
            self._dirty.clear()
            try:
                self.reconcile_platform()
            except Exception:
                log.exception("platform scheduling pass failed")

    def reconcile_platform(self) -> list[Task]:
        """One pass of the platform scheduler over suspended Jobs.

        Like kube-scheduler's "assume" cache: once we un-suspend a Job we count its
        GPUs as used on the chosen node immediately, before the informer has seen
        the change, so the next pass can't hand out the same GPUs twice.
        """
        with self._lock:
            nodes = gpu_nodes(self.nodes_inf.items())
            if not nodes:
                return []
            jobs = {j["metadata"]["name"]: j for j in self.jobs.items()}
            tasks = self._snapshot()
            next_free = {n.name: 0 for n in nodes}
            restored: list[Task] = []
            for t in tasks:
                jn = job_name(t.id)
                job = jobs.get(jn)
                if job is None or t.status.is_terminal:
                    continue
                suspended = bool(job["spec"].get("suspend"))
                selector = (job["spec"]["template"]["spec"].get("nodeSelector") or {}).get(HOSTNAME)
                if not suspended:
                    self._assumed.pop(jn, None)  # informer caught up
                node = t.node or self._assumed.get(jn) or (selector if not suspended else None)
                if not suspended and selector and selector not in next_free and not t.node:
                    # Node failure: we pinned this Job to a node that is gone. Suspend
                    # it; the Job controller deletes its pods and clears startTime, after
                    # which the nodeSelector becomes mutable again and the task is
                    # re-placed on the next pass (Kueue evicts the same way).
                    self._requeue_from_lost_node(jn, selector)
                    continue
                t = copy.copy(t)
                if node in next_free:
                    t.status, t.node = TaskStatus.RUNNING, node
                    t.gpu_ids = list(range(next_free[node], next_free[node] + t.gpus))
                    next_free[node] += t.gpus
                elif suspended:
                    t.status, t.node, t.gpu_ids = TaskStatus.QUEUED, None, []
                else:
                    continue  # admitted elsewhere / unknown node: not ours to place
                restored.append(t)

            sched = Scheduler(nodes, self._placement, self._queueing)
            started_ok: list[Task] = []
            sched.restore(restored)
            started = sched.schedule()
            for t in started:
                self.batch.patch_namespaced_job(
                    job_name(t.id),
                    self.namespace,
                    {
                        "spec": {
                            "suspend": False,
                            # Mutable while suspended (K8s >= 1.27): same as Kueue does.
                            "template": {"spec": {"nodeSelector": {HOSTNAME: t.node}}},
                        }
                    },
                )
                self._assumed[job_name(t.id)] = str(t.node)
                log.info("admitted %s to %s", t.id, t.node)
            self._platform_reasons = {
                job_name(t.id): f"platform scheduler: {t.reason}" for t in sched.queue() if t.reason
            }
            self._reserved = {u.name: u.reserved_for for u in sched.usage() if u.reserved_for}
            return started_ok

    def _requeue_from_lost_node(self, job: str, node: str) -> None:
        log.warning("node %s is gone; re-queueing %s", node, job)
        self._assumed.pop(job, None)
        self.batch.patch_namespaced_job(job, self.namespace, {"spec": {"suspend": True}})
