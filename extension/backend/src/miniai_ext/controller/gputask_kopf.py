"""GPUTask controller written with kopf (Kubernetes Operator Pythonic Framework).

Same contract as the Go/controller-runtime implementation in
controllers/go-gputask (same CRD, same labels, same status), so the two can be
compared line by line. Run ONE of them at a time:

    uv run --extra controller kopf run -m miniai_ext.controller.gputask_kopf -n miniai

kopf vs controller-runtime, in short (details in docs/adr/0007):
* kopf is *event/handler* oriented (on.create, on.event); controller-runtime is
  *level-triggered reconcile* (one Reconcile(req) that converges from scratch).
  Here we deliberately write one idempotent ``reconcile`` and call it from every
  handler, to get level-triggered behaviour on top of kopf.
* kopf has no shared informer cache: we read Jobs/Pods with API calls.
"""

from __future__ import annotations

import logging
from typing import Any, cast

import kopf
from kubernetes import client, config

GROUP, VERSION, PLURAL = "miniai.io", "v1alpha1", "gputasks"
GPU = "nvidia.com/gpu"
L_MANAGED = "app.kubernetes.io/managed-by"
MANAGER = "gputask-controller"
L_TASK = "miniai.io/gputask"
KUEUE_QUEUE = "kueue.x-k8s.io/queue-name"
TAS = "kueue.x-k8s.io/podset-required-topology"
SIMULATE = True


@kopf.on.startup()
def _startup(settings: kopf.OperatorSettings, **_: Any) -> None:
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    settings.posting.level = logging.WARNING
    # Keep kopf's bookkeeping in annotations, not in our CRD's status.
    settings.persistence.progress_storage = kopf.AnnotationsProgressStorage(prefix="kopf.miniai.io")
    settings.persistence.diffbase_storage = kopf.AnnotationsDiffBaseStorage(prefix="kopf.miniai.io")


def job_name(task_name: str) -> str:
    return f"gputask-{task_name}"


def build_job(name: str, namespace: str, spec: dict[str, Any]) -> dict[str, Any]:
    labels = {L_MANAGED: MANAGER, L_TASK: name}
    pod_ann: dict[str, str] = {}
    if spec.get("durationSeconds"):
        pod_ann["miniai.io/duration"] = f"{spec['durationSeconds']}s"
    suspend = False
    if spec.get("queueName"):
        labels[KUEUE_QUEUE] = spec["queueName"]
        pod_ann[TAS] = "kubernetes.io/hostname"
        suspend = True
    pod: dict[str, Any] = {
        "restartPolicy": "Never",
        "containers": [
            {
                "name": "main",
                "image": spec.get("image", "busybox:1.36"),
                "command": ["sh", "-c", "echo simulated GPU task; sleep infinity"],
                "resources": {"limits": {GPU: str(spec["gpus"])}},
            }
        ],
    }
    if SIMULATE:
        pod["tolerations"] = [
            {"key": "kwok.x-k8s.io/node", "operator": "Exists", "effect": "NoSchedule"}
        ]
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": job_name(name), "namespace": namespace, "labels": labels},
        "spec": {
            "suspend": suspend,
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": 86400,
            "template": {"metadata": {"labels": labels, "annotations": pod_ann}, "spec": pod},
        },
    }


def derive_status(job: dict[str, Any], pods: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure Job/Pod -> GPUTask.status mapping (mirrors Go deriveStatus)."""
    st: dict[str, Any] = {"jobName": job["metadata"]["name"], "node": "", "reason": ""}
    status = job.get("status") or {}
    if status.get("startTime"):
        st["startTime"] = status["startTime"]
    pod = max(pods, key=lambda p: p["metadata"].get("creationTimestamp") or "", default=None)
    if pod:
        st["node"] = (pod.get("spec") or {}).get("nodeName") or ""
    for c in status.get("conditions") or []:
        if c.get("status") != "True":
            continue
        if c["type"] == "Complete":
            return {**st, "phase": "Completed", "completionTime": status.get("completionTime")}
        if c["type"] == "Failed":
            return {
                **st,
                "phase": "Failed",
                "reason": f"{c.get('reason')}: {c.get('message')}",
                "completionTime": c.get("lastTransitionTime"),
            }
    if (job.get("spec") or {}).get("suspend"):
        return {
            **st,
            "phase": "Queued",
            "node": "",
            "reason": "suspended: waiting for Kueue to admit the workload",
        }
    if pod and st["node"] and (pod.get("status") or {}).get("phase") == "Running":
        return {**st, "phase": "Running"}
    reason = "Pending: waiting for the pod to be created"
    for c in ((pod or {}).get("status") or {}).get("conditions") or []:
        if c["type"] == "PodScheduled" and c["status"] == "False":
            reason = f"Pending (kube-scheduler): {c.get('message')}"
    return {**st, "phase": "Queued", "node": "", "reason": reason}


def reconcile(name: str, namespace: str, spec: dict[str, Any], body: dict[str, Any]) -> None:
    """Level-triggered: ensure the Job exists, then recompute status from scratch."""
    batch, core = client.BatchV1Api(), client.CoreV1Api()
    api = client.ApiClient()
    try:
        job = api.sanitize_for_serialization(batch.read_namespaced_job(job_name(name), namespace))
    except client.ApiException as e:
        if e.status != 404:
            raise
        manifest = build_job(name, namespace, spec)
        kopf.adopt(manifest, owner=body)  # ownerReference -> GC on GPUTask delete
        try:
            job = api.sanitize_for_serialization(batch.create_namespaced_job(namespace, manifest))
        except client.ApiException as e2:
            if e2.status != 409:
                raise
            job = api.sanitize_for_serialization(
                batch.read_namespaced_job(job_name(name), namespace)
            )
    pods = [
        api.sanitize_for_serialization(p)
        for p in core.list_namespaced_pod(namespace, label_selector=f"{L_TASK}={name}").items
    ]
    new = derive_status(job, pods)
    new["observedGeneration"] = body["metadata"].get("generation", 0)
    old = body.get("status") or {}
    if all(old.get(k) == v for k, v in new.items()):
        return  # no-op write avoidance
    client.CustomObjectsApi().patch_namespaced_custom_object_status(
        GROUP, VERSION, namespace, PLURAL, name, {"status": new}
    )


@kopf.on.create(GROUP, VERSION, PLURAL)
@kopf.on.resume(GROUP, VERSION, PLURAL)
def on_task(name: str, namespace: str, spec: kopf.Spec, body: kopf.Body, **_: Any) -> None:
    reconcile(name, namespace, dict(spec), dict(body))


def _owner_changed(namespace: str, labels: dict[str, str], **_: Any) -> None:
    task = labels.get(L_TASK)
    if not task:
        return
    try:
        body = cast(
            dict[str, Any],
            client.CustomObjectsApi().get_namespaced_custom_object(
                GROUP, VERSION, namespace, PLURAL, task
            ),
        )
    except client.ApiException as e:
        if e.status == 404:
            return  # task deleted; GC removes the Job
        raise
    reconcile(task, namespace, body["spec"], body)


@kopf.on.event("batch", "v1", "jobs", labels={L_MANAGED: MANAGER})
def on_job(namespace: str, labels: dict[str, str], **kw: Any) -> None:
    _owner_changed(namespace, labels)


@kopf.on.event("", "v1", "pods", labels={L_MANAGED: MANAGER})
def on_pod(namespace: str, labels: dict[str, str], **kw: Any) -> None:
    _owner_changed(namespace, labels)


# No @kopf.timer resync on purpose: kopf puts a finalizer on every object that has
# a timer or daemon (so it can stop them on deletion). With the operator stopped,
# `kubectl delete gputask` would then hang forever. Re-sync instead comes from
# @kopf.on.resume (operator restart) and the Job/Pod event handlers above.
