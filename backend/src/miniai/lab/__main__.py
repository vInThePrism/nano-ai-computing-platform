"""Interview demo: `python -m miniai.lab [list | run NAME... | all] [--pause]`.

Each scenario narrates what it does, prints the live state of the lab pool
(per-gang: running ranks, racks, preemption reason) and the point it makes.
The checks inside are the same ones CI runs, so a demo that finishes is a
demo that proved its claim on a real API server + Kueue.
"""

from __future__ import annotations

import argparse
import sys
import time

from .cluster import Lab, ScenarioFailed, Snapshot
from .scenarios import REGISTRY, run

LINES = {1: "资源治理", 2: "硬件拓扑透传", 3: "工程闭环与可观测"}
BOLD, DIM, CYAN, GREEN, YELLOW, RED, RESET = (
    "\033[1m",
    "\033[2m",
    "\033[36m",
    "\033[32m",
    "\033[33m",
    "\033[31m",
    "\033[0m",
)


class Console:
    def __init__(self, pause: bool) -> None:
        self.pause = pause
        self.n = 0

    def _wait(self) -> None:
        if self.pause:
            input(f"{DIM}  ⏎ 继续{RESET}")

    def step(self, text: str) -> None:
        self.n += 1
        print(f"\n{CYAN}[{self.n}] {text}{RESET}")

    def show(self, snap: Snapshot | str) -> None:
        text = snap if isinstance(snap, str) else snap.table()
        for line in text.splitlines():
            color = RED if "PARTIAL" in line else (YELLOW if "Queued" in line else "")
            print(f"    {color}{line}{RESET}")
        self._wait()

    def point(self, text: str) -> None:
        print(f"  {GREEN}➜ {text}{RESET}")
        self._wait()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m miniai.lab")
    p.add_argument("command", choices=["list", "run", "all"])
    p.add_argument("names", nargs="*")
    p.add_argument("--pause", action="store_true", help="wait for Enter after each result")
    a = p.parse_args(argv)

    if a.command == "list":
        for s in REGISTRY.values():
            print(f"  {s.name:<20} 线{s.line}·{LINES[s.line]}  {s.title}")
        return 0

    names = list(REGISTRY) if a.command == "all" else a.names
    lab: Lab | None = None
    if any(REGISTRY[x].cluster for x in names):
        lab = Lab()
        if not lab.installed():
            print("lab pool not found: run `make lab-up` (or deploy/cluster/lab/up.sh) first")
            return 2
    failed = 0
    for name in names:
        s = REGISTRY[name]
        print(f"\n{BOLD}━━ 线{s.line}·{LINES[s.line]} ━━ {s.title}{RESET}")
        print(f"{DIM}面试官可能问：{s.question}{RESET}")
        t0 = time.monotonic()
        try:
            run(name, lab, Console(a.pause))
            print(f"{GREEN}✔ {name} 通过（{time.monotonic() - t0:.0f}s）{RESET}")
        except ScenarioFailed as e:
            failed += 1
            print(f"{RED}✘ {name} 失败：{e}{RESET}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
