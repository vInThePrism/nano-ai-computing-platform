"""Job trace from Kubernetes objects (no cluster needed)."""

from __future__ import annotations

from typing import Any

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from miniai_ext.lab.tracing import export, job_spans, provider, tree

T = "2026-12-09T10:00:{:02d}Z"


def job() -> dict[str, Any]:
    return {
        "metadata": {
            "name": "llm",
            "namespace": "team-quant",
            "creationTimestamp": T.format(0),
            "labels": {
                "miniai.io/job": "llm",
                "miniai.io/tenant": "quant",
                "kueue.x-k8s.io/priority-class": "miniai-high",
            },
        }
    }


def workload(checks: bool = False) -> dict[str, Any]:
    st: dict[str, Any] = {
        "admission": {"clusterQueue": "quant"},
        "conditions": [
            {"type": "QuotaReserved", "status": "True", "lastTransitionTime": T.format(5)},
            {
                "type": "Admitted",
                "status": "True",
                "lastTransitionTime": T.format(9 if checks else 5),
            },
            {
                "type": "Preempted",
                "status": "True",
                "reason": "InCohortReclamation",
                "lastTransitionTime": T.format(2),
            },
        ],
    }
    if checks:
        st["admissionChecks"] = [{"name": "atomic-scale-up", "state": "Ready"}]
    return {"status": st}


def pod(rank: int, node: str, done: int | None = None) -> dict[str, Any]:
    st: dict[str, Any] = {
        "startTime": T.format(11),
        "conditions": [
            {"type": "PodScheduled", "status": "True", "lastTransitionTime": T.format(10)}
        ],
    }
    if done is not None:
        st["containerStatuses"] = [{"state": {"terminated": {"finishedAt": T.format(done)}}}]
    return {
        "metadata": {
            "name": f"llm-{rank}",
            "creationTimestamp": T.format(9),
            "annotations": {"batch.kubernetes.io/job-completion-index": str(rank)},
        },
        "spec": {"nodeName": node},
        "status": st,
    }


def test_spans_follow_kueue_conditions_and_pod_timestamps() -> None:
    spans = job_spans(
        job(),
        workload(),
        [pod(1, "n2", 30), pod(0, "n1", 40)],
        {"llm-0": ["GPU-a"], "llm-1": ["GPU-b"]},
    )
    root, queue, p0, p1 = spans
    assert root.name == "training-job quant/llm" and root.parent is None
    assert root.attrs["kueue.cluster_queue"] == "quant"
    assert (queue.seconds, queue.parent) == (5.0, 0)
    assert queue.events[0][0] == "preempted: InCohortReclamation"
    assert [p0.attrs["miniai.rank"], p1.attrs["miniai.rank"]] == [0, 1]
    assert p0.attrs["gpu.uuid"] == ["GPU-a"] and p0.attrs["k8s.node.name"] == "n1"
    assert [e for e, _ in p0.events] == ["scheduled", "started"]
    assert root.end == max(s.end for s in spans) == root.start + 40


def test_admission_check_wait_is_its_own_span() -> None:
    spans = job_spans(job(), workload(checks=True), [], {}, now=0)
    names = [s.name for s in spans]
    assert "kueue.admission-checks atomic-scale-up" in names
    check = spans[names.index("kueue.admission-checks atomic-scale-up")]
    assert check.seconds == 4.0  # QuotaReserved -> Admitted: waiting for the nodes


def test_export_builds_one_otel_trace_with_parent_links() -> None:
    memory = InMemorySpanExporter()
    spans = job_spans(job(), workload(), [pod(0, "n1", 20)], {"llm-0": ["GPU-a"]})
    export(spans, provider(memory))
    out = {s.name: s for s in memory.get_finished_spans()}
    root = out["training-job quant/llm"]
    assert len(out) == 3
    assert {s.context.trace_id for s in out.values()} == {root.context.trace_id}
    for name, s in out.items():
        if s is not root:
            assert s.parent is not None and s.parent.span_id == root.context.span_id, name
    assert out["pod llm-0"].attributes is not None
    assert tuple(out["pod llm-0"].attributes["gpu.uuid"]) == ("GPU-a",)
    assert out["pod llm-0"].end_time - out["pod llm-0"].start_time == 11 * 10**9
    assert "pod llm-0" in tree(spans)
