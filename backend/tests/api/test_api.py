"""End-to-end HTTP tests: the required scenarios through the real API."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from miniai.api.app import create_app
from miniai.settings import Settings


@pytest.fixture(params=["lock", "transaction"])
def client(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        db_path=str(tmp_path / "t.db"), consistency=request.param, executor_interval_s=3600
    )
    with TestClient(create_app(settings)) as c:
        yield c


def submit(c: TestClient, name: str, gpus: object, **kw: object) -> dict:  # type: ignore[type-arg]
    r = c.post("/api/v1/tasks", json={"name": name, "gpus": gpus, **kw})
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def test_required_flow_over_http(client: TestClient) -> None:
    t1 = submit(client, "train-4", 4)
    assert (t1["status"], t1["node"]) == ("RUNNING", "node-a")
    t2 = submit(client, "train-2", 2)
    assert (t2["status"], t2["node"]) == ("RUNNING", "node-b")
    t3 = submit(client, "train-1", 1)
    assert t3["status"] == "QUEUED"
    assert t3["queue_position"] == 1
    assert "waiting" in t3["reason"]

    r = client.post(f"/api/v1/tasks/{t1['id']}/complete")
    assert r.status_code == 200 and r.json()["status"] == "COMPLETED"
    t3 = client.get(f"/api/v1/tasks/{t3['id']}").json()
    assert (t3["status"], t3["node"]) == ("RUNNING", "node-a")

    nodes = {n["name"]: n for n in client.get("/api/v1/nodes").json()}
    assert nodes["node-a"]["used"] == 1 and nodes["node-b"]["used"] == 2
    assert [g["task_id"] for g in nodes["node-a"]["gpus"]] == [t3["id"], None, None, None]


@pytest.mark.parametrize("op", ["complete", "cancel"])
def test_repeat_operation_returns_409_and_changes_nothing(client: TestClient, op: str) -> None:
    t = submit(client, "x", 2)
    assert client.post(f"/api/v1/tasks/{t['id']}/{op}").status_code == 200
    before = client.get("/api/v1/nodes").json()
    r = client.post(f"/api/v1/tasks/{t['id']}/{op}")
    assert r.status_code == 409
    assert r.headers["content-type"] == "application/problem+json"
    assert r.json()["current_status"] in {"COMPLETED", "CANCELED"}
    assert client.get("/api/v1/nodes").json() == before


@pytest.mark.parametrize(
    "body",
    [
        {"name": "x", "gpus": 0},
        {"name": "x", "gpus": -1},
        {"name": "x", "gpus": 5},
        {"name": "x", "gpus": 1.5},
        {"name": "x", "gpus": "2"},
        {"name": "x", "gpus": True},
        {"name": "", "gpus": 1},
        {"gpus": 1},
        {"name": "x"},
        {"name": "x", "gpus": 1, "unexpected": 1},
    ],
)
def test_invalid_requests_return_422_problem(client: TestClient, body: dict) -> None:  # type: ignore[type-arg]
    r = client.post("/api/v1/tasks", json=body)
    assert r.status_code == 422, r.text
    assert r.json()["title"] == "Invalid task request"
    assert client.get("/api/v1/tasks").json() == []


def test_over_capacity_message_explains_why(client: TestClient) -> None:
    r = client.post("/api/v1/tasks", json={"name": "x", "gpus": 8})
    assert r.status_code == 422
    assert "largest node has 4" in r.json()["detail"]


@pytest.mark.parametrize("op", ["complete", "cancel"])
def test_unknown_task_returns_404(client: TestClient, op: str) -> None:
    r = client.post(f"/api/v1/tasks/does-not-exist/{op}")
    assert r.status_code == 404
    assert r.json()["task_id"] == "does-not-exist"
    assert client.get("/api/v1/tasks/does-not-exist").status_code == 404


def test_filter_by_status_and_cluster_summary(client: TestClient) -> None:
    submit(client, "a", 4)
    submit(client, "b", 4)
    queued = client.get("/api/v1/tasks", params={"status": "QUEUED"}).json()
    assert [t["name"] for t in queued] == ["b"]
    s = client.get("/api/v1/cluster").json()
    assert s["total_gpus"] == 6 and s["used_gpus"] == 4
    assert s["tasks_by_status"]["RUNNING"] == 1 and s["tasks_by_status"]["QUEUED"] == 1


def test_health_probes(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}


def test_prometheus_metrics(client: TestClient) -> None:
    submit(client, "a", 4)
    submit(client, "b", 4)
    client.get("/api/v1/tasks")
    body = client.get("/metrics").text
    assert 'miniai_node_gpus{gpu_model="generic",node="node-a"} 4.0' in body
    assert 'miniai_node_gpus_allocated{node="node-a"} 4.0' in body
    assert 'miniai_tasks{status="QUEUED"} 1.0' in body
    assert 'miniai_node_reserved{node="node-a"} 1.0' in body
    assert "http_requests_total" in body  # from prometheus-fastapi-instrumentator
