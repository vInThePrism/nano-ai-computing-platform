"""`miniai`: submit and inspect distributed training jobs from a terminal.

Every call goes through miniai_client, which is generated from the platform's
OpenAPI document (`make sdk`), so the CLI cannot drift from the server's
contract: a renamed field breaks the type check here, not a user's job.

    export MINIAI_URL=http://localhost:8000
    miniai submit llama-sft --tenant research --replicas 4 --gpus 8 --topology required:rack
    miniai ls --tenant research
    miniai why research/llama-sft          # root-cause report
    miniai timeline research/llama-sft
    miniai cancel research/llama-sft
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from miniai_client import Client
from miniai_client.api.training_jobs import (
    cancel_training_job,
    complete_training_job,
    diagnose_training_job,
    get_training_job,
    list_training_jobs,
    submit_training_job,
    training_job_timeline,
)
from miniai_client.models import (
    TopologyIn,
    TopologyInLevel,
    TopologyInMode,
    TrainingJobCreate,
    TrainingJobCreatePriority,
    TrainingJobCreateTenant,
    TrainingJobOut,
)
from miniai_client.types import UNSET


def _client() -> Client:
    return Client(base_url=os.environ.get("MINIAI_URL", "http://localhost:8000"))


def _ref(value: str) -> tuple[str, str]:
    tenant, _, name = value.partition("/")
    if not name:
        raise argparse.ArgumentTypeError("use TENANT/NAME, e.g. research/llama-sft")
    return tenant, name


def _fail(resp: Any) -> int:
    body = resp.content.decode(errors="replace")
    print(f"error {resp.status_code}: {body}", file=sys.stderr)
    return 1


def _rows(jobs: list[TrainingJobOut]) -> None:
    print(f"{'TENANT/NAME':<28} {'SHAPE':<6} {'PRIO':<14} {'STATE':<9} {'RUN':<6} REASON")
    for j in jobs:
        reason = j.preempted or j.reason or ""
        if isinstance(reason, str) and len(reason) > 70:
            reason = reason[:67] + "..."
        print(
            f"{j.tenant + '/' + j.name:<28} {f'{j.replicas}x{j.gpus_per_replica}':<6} "
            f"{str(j.priority or '-'):<14} {j.state.value:<9} {f'{j.running}/{j.replicas}':<6} "
            f"{reason if reason is not UNSET else ''}"
        )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="miniai", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit", help="submit a training job (a gang)")
    s.add_argument("name")
    s.add_argument("--tenant", required=True, choices=["research", "quant"])
    s.add_argument("--replicas", type=int, default=1)
    s.add_argument("--gpus", type=int, default=8, help="GPUs per replica")
    s.add_argument("--priority", choices=["low", "normal", "high"], default="normal")
    s.add_argument("--topology", help="required|preferred:block|rack|host")
    s.add_argument("--duration", type=float, help="simulated run time in seconds")
    ls = sub.add_parser("ls", help="list training jobs")
    ls.add_argument("--tenant")
    for cmd, help_ in (
        ("get", "show one job"),
        ("why", "root-cause report: queueing, preemption, GPU faults"),
        ("timeline", "how long it queued and started"),
        ("complete", "(simulation) finish a running job"),
        ("cancel", "cancel a job"),
    ):
        sub.add_parser(cmd, help=help_).add_argument("ref", type=_ref, metavar="TENANT/NAME")
    a = p.parse_args(argv)
    c = _client()

    if a.cmd == "submit":
        topo = UNSET
        if a.topology:
            mode, _, level = a.topology.partition(":")
            topo = TopologyIn(mode=TopologyInMode(mode), level=TopologyInLevel(level or "rack"))
        body = TrainingJobCreate(
            name=a.name,
            tenant=TrainingJobCreateTenant(a.tenant),
            replicas=a.replicas,
            gpus_per_replica=a.gpus,
            priority=TrainingJobCreatePriority(a.priority),
            topology=topo,
            duration_s=a.duration if a.duration else UNSET,
        )
        r = submit_training_job.sync_detailed(client=c, body=body)
        if r.status_code != 201 or not isinstance(r.parsed, TrainingJobOut):
            return _fail(r)
        _rows([r.parsed])
        return 0
    if a.cmd == "ls":
        r = list_training_jobs.sync_detailed(client=c, tenant=a.tenant or UNSET)
        if r.status_code != 200 or r.parsed is None:
            return _fail(r)
        _rows([j for j in r.parsed if isinstance(j, TrainingJobOut)])
        return 0

    tenant, name = a.ref
    if a.cmd == "get":
        r = get_training_job.sync_detailed(tenant, name, client=c)
        if not isinstance(r.parsed, TrainingJobOut):
            return _fail(r)
        _rows([r.parsed])
    elif a.cmd == "why":
        r = diagnose_training_job.sync_detailed(tenant, name, client=c)
        if r.status_code != 200 or r.parsed is None:
            return _fail(r)
        d = r.parsed
        print(f"diagnosis {d.tenant}/{d.job}")
        for f in d.findings:
            ev = f"   [{f.evidence}]" if f.evidence else ""
            print(f"  {f.level:<6} {f.subject:<28} {f.fact}{ev}")
        if d.root_cause:
            print(f"ROOT CAUSE: {d.root_cause}")
    elif a.cmd == "timeline":
        r = training_job_timeline.sync_detailed(tenant, name, client=c)
        if r.status_code != 200 or r.parsed is None:
            return _fail(r)
        for sp in r.parsed:
            print(f"  {sp.name:<45} {sp.start_s:7.1f}s -> {sp.end_s:7.1f}s")
    elif a.cmd == "complete":
        r = complete_training_job.sync_detailed(tenant, name, client=c)
        if r.status_code != 200:
            return _fail(r)
        print(f"{tenant}/{name} completing")
    elif a.cmd == "cancel":
        r = cancel_training_job.sync_detailed(tenant, name, client=c)
        if r.status_code != 204:
            return _fail(r)
        print(f"{tenant}/{name} canceled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
