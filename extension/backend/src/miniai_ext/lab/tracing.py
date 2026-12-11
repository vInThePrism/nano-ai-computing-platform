"""Distributed-trace view of one training job, from Kubernetes objects.

Why derive spans from objects instead of instrumenting the code path: the
interesting waits happen in components we do not own (Kueue queueing, an
admission check talking to the autoscaler, kube-scheduler, kubelet). Each of
them already records *when* it did its part, as condition transition times
and pod timestamps. Turning those into OpenTelemetry spans gives a trace
without patching Kueue or the scheduler, and it can be rebuilt after the fact
for any job.

Every span carries the platform's identity model as attributes
(tenant -> job -> pod -> node -> gpu uuid), the same keys the fake
dcgm-exporter puts on GPU metrics, so a slow job in Tempo/Jaeger links to the
GPU series in Prometheus.

    spans = job_spans(job, workload, pods, gpus)   # pure, unit-tested
    export(spans, provider)                         # real OTel SDK spans

``OTEL_EXPORTER_OTLP_ENDPOINT`` set -> ``provider_from_env()`` ships them over
OTLP/HTTP to a collector; otherwise they stay in memory (tests, demo).
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter

from miniai_ext.workloads import L_JOB, L_TENANT

Attrs = dict[str, str | int | list[str]]


@dataclass
class SpanSpec:
    name: str
    start: float
    end: float
    attrs: Attrs = field(default_factory=dict)
    parent: int | None = None
    """Index of the parent span in the list (None: root)."""
    events: list[tuple[str, float]] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return self.end - self.start


def _ts(value: str | None) -> float | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _cond(obj: Mapping[str, Any], type_: str) -> dict[str, Any]:
    for c in (obj.get("status") or {}).get("conditions") or []:
        if c.get("type") == type_ and c.get("status") == "True":
            return dict(c)
    return {}


def job_spans(
    job: Mapping[str, Any],
    workload: Mapping[str, Any] | None,
    pods: Sequence[Mapping[str, Any]],
    gpus: Mapping[str, list[str]],
    now: float | None = None,
) -> list[SpanSpec]:
    """Spans for one job. ``gpus``: pod name -> GPU UUIDs it holds."""
    md = job["metadata"]
    labels = md.get("labels") or {}
    t0 = _ts(md["creationTimestamp"]) or 0.0
    now = now if now is not None else datetime.now().timestamp()
    root = SpanSpec(
        f"training-job {labels.get(L_TENANT, '?')}/{labels.get(L_JOB, md['name'])}",
        t0,
        t0,
        {
            "miniai.tenant": labels.get(L_TENANT, ""),
            "miniai.job": labels.get(L_JOB, md["name"]),
            "k8s.namespace.name": md["namespace"],
            "k8s.job.name": md["name"],
            "kueue.priority_class": labels.get("kueue.x-k8s.io/priority-class", ""),
        },
    )
    spans = [root]

    if workload:
        st = workload.get("status") or {}
        if cq := (st.get("admission") or {}).get("clusterQueue"):
            root.attrs["kueue.cluster_queue"] = cq
        reserved = _ts(_cond(workload, "QuotaReserved").get("lastTransitionTime"))
        admitted = _ts(_cond(workload, "Admitted").get("lastTransitionTime"))
        queue_end = reserved or admitted or now
        q = SpanSpec("kueue.queue (waiting for quota / topology)", t0, queue_end, parent=0)
        if pre := _cond(workload, "Preempted"):
            q.events.append(
                (f"preempted: {pre.get('reason')}", _ts(pre["lastTransitionTime"]) or t0)
            )
        spans.append(q)
        checks = st.get("admissionChecks") or []
        if reserved and checks:
            spans.append(
                SpanSpec(
                    "kueue.admission-checks " + ",".join(c["name"] for c in checks),
                    reserved,
                    admitted or now,
                    {"kueue.admission_checks": [c["name"] for c in checks]},
                    parent=0,
                )
            )

    for p in sorted(pods, key=lambda p: p["metadata"]["name"]):
        pmd, spec, pst = p["metadata"], p["spec"], p.get("status") or {}
        created = _ts(pmd["creationTimestamp"]) or t0
        finished = None
        for cs in pst.get("containerStatuses") or []:
            finished = _ts(((cs.get("state") or {}).get("terminated") or {}).get("finishedAt"))
        s = SpanSpec(
            f"pod {pmd['name']}",
            created,
            finished or now,
            {
                "k8s.pod.name": pmd["name"],
                "k8s.node.name": spec.get("nodeName", ""),
                "miniai.rank": int(
                    (pmd.get("annotations") or {}).get(
                        "batch.kubernetes.io/job-completion-index", 0
                    )
                ),
                "gpu.uuid": list(gpus.get(pmd["name"], [])),
            },
            parent=0,
        )
        sched = _ts(next(
            (c.get("lastTransitionTime") for c in pst.get("conditions") or []
             if c["type"] == "PodScheduled" and c["status"] == "True"),
            None,
        ))  # fmt: skip
        if sched:
            s.events.append(("scheduled", sched))
        if started := _ts(pst.get("startTime")):
            s.events.append(("started", started))
        spans.append(s)

    root.end = max(s.end for s in spans)
    return spans


def tree(spans: list[SpanSpec]) -> str:
    """Indented text rendering, seconds relative to the root start."""
    t0 = spans[0].start
    lines = []
    for s in spans:
        indent = "  " if s.parent is not None else ""
        extra = ""
        gpu = s.attrs.get("gpu.uuid")
        if isinstance(gpu, list) and gpu:
            ids = gpu
            shown = ids[0] if len(ids) == 1 else f"{ids[0]} .. {ids[-1]}"
            extra = f"  node={s.attrs['k8s.node.name']}  {len(ids)} GPU: {shown}"
        lines.append(f"{indent}{s.name:<52} {s.start - t0:6.1f}s -> {s.end - t0:6.1f}s{extra}")
        for name, t in s.events:
            lines.append(f"{indent}  · {name} @ {t - t0:.1f}s")
    return "\n".join(lines)


def provider(exporter: SpanExporter, service: str = "miniai-platform") -> TracerProvider:
    tp = TracerProvider(resource=Resource.create({"service.name": service}))
    tp.add_span_processor(SimpleSpanProcessor(exporter))
    return tp


def provider_from_env() -> TracerProvider | None:
    """OTLP/HTTP to $OTEL_EXPORTER_OTLP_ENDPOINT (Tempo, Jaeger, an OTel collector)."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return provider(OTLPSpanExporter())


def export(spans: list[SpanSpec], tp: TracerProvider) -> None:
    """Emit the spans as one OTel trace (explicit start/end times, parent links)."""
    tracer = tp.get_tracer("miniai_ext.lab.tracing")
    live: list[trace.Span] = []
    ns = 1_000_000_000
    for s in spans:
        ctx = trace.set_span_in_context(live[s.parent]) if s.parent is not None else None
        span = tracer.start_span(
            s.name, context=ctx, start_time=int(s.start * ns), attributes=dict(s.attrs)
        )
        for name, t in s.events:
            span.add_event(name, timestamp=int(t * ns))
        live.append(span)
    for span, s in zip(reversed(live), reversed(spans), strict=True):
        span.end(end_time=int(s.end * ns))
    tp.force_flush()
