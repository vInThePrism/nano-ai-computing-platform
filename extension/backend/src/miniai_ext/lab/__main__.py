"""Interview demo: `python -m miniai_ext.lab [list | run NAME... | all | story] [--pause]`.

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
from .story import ACTS, BY_KEY, CLOSING, OPENING, ledger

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
    p = argparse.ArgumentParser(prog="python -m miniai_ext.lab")
    p.add_argument("command", choices=["list", "run", "all", "story"])
    p.add_argument("names", nargs="*")
    p.add_argument("--pause", action="store_true", help="wait for Enter after each result")
    p.add_argument("--act", action="append", default=[], help="story: only this act (0900 ...)")
    p.add_argument("--deep", action="store_true", help="story: also run follow-up scenarios")
    p.add_argument("--offline", action="store_true", help="story: no cluster, offline parts only")
    a = p.parse_args(argv)

    if a.command == "story":
        return story(a.act, a.pause, a.deep, a.offline)

    if a.command == "list":
        for s in REGISTRY.values():
            print(f"  {s.name:<20} 线{s.line}·{LINES[s.line]}  {s.title}")
        return 0

    names = list(REGISTRY) if a.command == "all" else a.names
    lab: Lab | None = None
    if any(REGISTRY[x].cluster for x in names):
        lab = _lab()
        if lab is None:
            return 2
    failed = sum(not _run_one(name, lab, a.pause) for name in names)
    return 1 if failed else 0


def _lab() -> Lab | None:
    lab = Lab()
    if not lab.installed():
        print("lab pool not found: run `make lab-up` (or deploy/cluster/lab/up.sh) first")
        return None
    return lab


def _run_one(name: str, lab: Lab | None, pause: bool) -> bool:
    s = REGISTRY[name]
    print(f"\n{BOLD}━━ 线{s.line}·{LINES[s.line]} ━━ {s.title}{RESET}")
    print(f"{DIM}面试官可能问：{s.question}{RESET}")
    t0 = time.monotonic()
    try:
        run(name, lab, Console(pause))
        print(f"{GREEN}✔ {name} 通过（{time.monotonic() - t0:.0f}s）{RESET}")
        return True
    except ScenarioFailed as e:
        print(f"{RED}✘ {name} 失败：{e}{RESET}")
        return False


def story(acts: list[str], pause: bool, deep: bool, offline: bool) -> int:
    """docs/story.md: one day, five incidents, disaster first, then the rescue."""
    unknown = [k for k in acts if k not in BY_KEY]
    if unknown:
        print(f"unknown act {unknown}; choose from {', '.join(BY_KEY)}")
        return 2
    lab = None if offline else _lab()
    if lab is None and not offline:
        print("或者先用 --offline 只跑不需要集群的部分。")
        return 2
    con = Console(pause)
    failed = 0
    if not acts:
        print(f"\n{BOLD}{'═' * 70}\n  序章 · K8s 原生粒度：节点上的整数卡台账\n{'═' * 70}{RESET}")
        print(OPENING)
        con.show(ledger(lab) if lab else "（离线模式：跳过现场读取）")
    for act in ACTS if not acts else [BY_KEY[k] for k in acts]:
        print(f"\n{BOLD}{'═' * 70}\n  {act.clock}  {act.title}\n{'═' * 70}{RESET}")
        print(f"  {BOLD}真实场景{RESET}  {act.scene}")
        print(f"  {RED}不加中间件{RESET}  {act.disaster}")
        print(f"  {GREEN}谁来救场{RESET}  {act.rescue}")
        con._wait()
        for name in act.scenarios + (act.deep if deep else ()):
            if lab is None and REGISTRY[name].cluster:
                print(f"{DIM}  （离线模式：跳过 {name}，需要集群）{RESET}")
                continue
            failed += not _run_one(name, lab, pause)
        for line in act.explain:
            print(f"  {YELLOW}{line}{RESET}")
    if not acts:
        print(f"\n{BOLD}{'═' * 70}\n  收尾\n{'═' * 70}{RESET}")
        print(CLOSING)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
