"""The dashboard and alert rules only query series that something exports.

promtool (CI job "observability rules") checks PromQL syntax and runs the
rule unit tests; this test catches the other classic failure: a panel or rule
that is syntactically fine but asks for a metric nobody emits.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3] / "deploy" / "observability"
RULES = yaml.safe_load((ROOT / "prometheus" / "rules.yaml").read_text())
DASHBOARD = json.loads((ROOT / "grafana" / "miniai-gpu.json").read_text())

RECORDED = {r["record"] for g in RULES["groups"] for r in g["rules"] if "record" in r}
EXPORTED = {
    # FakeDcgm in the lab, dcgm-exporter in production
    "DCGM_FI_DEV_GPU_UTIL",
    "DCGM_FI_DEV_FB_USED",
    "DCGM_FI_DEV_GPU_TEMP",
    "DCGM_FI_DEV_XID_ERRORS",
    # kube-state-metrics
    "kube_pod_labels",
    # Kueue v0.21 (pkg/metrics/metrics.go)
    "kueue_pending_workloads",
    "kueue_admission_wait_time_seconds_bucket",
    "kueue_cluster_queue_resource_usage",
    "kueue_cluster_queue_nominal_quota",
    "kueue_evicted_workloads_total",
    # prometheus-fastapi-instrumentator (the platform API)
    "http_request_duration_seconds_bucket",
}
PROMQL_WORDS = {
    "sum", "avg", "max", "min", "count", "rate", "histogram_quantile", "label_replace",
    "and", "or", "unless", "bool", "by", "on", "without", "ignoring", "group_left", "group_right",
}  # fmt: skip


def metrics_in(expr: str) -> set[str]:
    expr = re.sub(r'"[^"]*"', "", expr)  # string literals
    expr = re.sub(r"\{[^}]*\}", "", expr)  # label matchers
    expr = re.sub(r"\b(by|on|without|ignoring|group_left|group_right)\s*\([^)]*\)", "", expr)
    expr = re.sub(r"\[[^\]]*\]", "", expr)  # range selectors
    tokens = set(re.findall(r"[A-Za-z_:][A-Za-z0-9_:]*", expr))
    return tokens - PROMQL_WORDS


def exprs() -> list[tuple[str, str]]:
    out = [(r.get("record") or r["alert"], r["expr"]) for g in RULES["groups"] for r in g["rules"]]
    out += [(p["title"], t["expr"]) for p in DASHBOARD["panels"] for t in p["targets"]]
    return out


def test_every_query_uses_exported_or_recorded_series() -> None:
    known = RECORDED | EXPORTED
    for where, expr in exprs():
        unknown = metrics_in(expr) - known
        assert not unknown, f"{where}: {unknown}"


def test_identity_join_keys_match_the_dcgm_labels() -> None:
    # dcgm-exporter (and FakeDcgm) label GPUs with namespace/pod/Hostname/UUID;
    # the join must use exactly those, plus the tenant/job pod labels.
    by_gpu = next(
        r
        for g in RULES["groups"]
        for r in g["rules"]
        if r.get("record") == "miniai:gpu_util:by_gpu"
    )
    assert "on (namespace, pod)" in by_gpu["expr"]
    assert "group_left (tenant, miniai_job)" in by_gpu["expr"]
    source = (
        Path(__file__).resolve().parents[2] / "src/miniai_ext/lab/observability.py"
    ).read_text()
    for label in ("UUID", "Hostname", "namespace", "pod"):
        assert f'"{label}":' in source


def test_alerts_have_runbook_text() -> None:
    for g in RULES["groups"]:
        for r in g["rules"]:
            if "alert" in r:
                assert r["labels"]["severity"] in {"warning", "critical"}
                assert r["annotations"]["summary"] and r["annotations"]["description"]


def test_dashboard_panels_have_unique_ids_and_a_datasource_variable() -> None:
    ids = [p["id"] for p in DASHBOARD["panels"]]
    assert len(ids) == len(set(ids))
    assert any(v["type"] == "datasource" for v in DASHBOARD["templating"]["list"])
