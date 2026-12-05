"""SQLite repository using only the standard library.

Why plain ``sqlite3`` instead of an ORM: there is a single table and the important
part is *transaction control* (one transaction per scheduling decision). Writing
the SQL explicitly makes that visible. See docs/adr/0004.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from miniai.core import Task, TaskStatus

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    seq         INTEGER NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    gpus        INTEGER NOT NULL CHECK (gpus > 0),
    priority    INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL
                CHECK (status IN ('QUEUED','RUNNING','COMPLETED','CANCELED','FAILED')),
    node        TEXT,
    gpu_ids     TEXT NOT NULL DEFAULT '[]',
    created_at  REAL NOT NULL,
    started_at  REAL,
    finished_at REAL,
    reason      TEXT,
    duration_s  REAL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
"""

COLUMNS = (
    "id, seq, name, gpus, priority, status, node, gpu_ids, "
    "created_at, started_at, finished_at, reason, duration_s"
)


class SqliteTaskRepository:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None -> we issue BEGIN/COMMIT ourselves.
        self._conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        # One connection shared across threads; RLock so atomic() can nest load/save.
        self._lock = threading.RLock()
        self._in_tx = False

    @contextmanager
    def atomic(self) -> Iterator[None]:
        """One write transaction spanning several load/save calls.

        ``BEGIN IMMEDIATE`` takes SQLite's RESERVED lock at the start, so two
        processes (two API replicas) sharing the file are serialised: the second
        one waits (busy_timeout) instead of reading stale state.
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            self._in_tx = True
            try:
                yield
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            finally:
                self._in_tx = False

    def load_all(self) -> list[Task]:
        with self._lock:
            rows = self._conn.execute(f"SELECT {COLUMNS} FROM tasks ORDER BY seq").fetchall()
        return [_row_to_task(r) for r in rows]

    def save(self, tasks: Iterable[Task]) -> None:
        rows = [_task_to_row(t) for t in tasks]
        if not rows:
            return
        with self._lock:
            if self._in_tx:
                self._upsert(rows)
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._upsert(rows)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def _upsert(self, rows: list[tuple[object, ...]]) -> None:
        self._conn.executemany(
            f"INSERT INTO tasks ({COLUMNS}) VALUES ({','.join('?' * 13)}) "
            "ON CONFLICT(id) DO UPDATE SET "
            "status=excluded.status, node=excluded.node, gpu_ids=excluded.gpu_ids, "
            "started_at=excluded.started_at, finished_at=excluded.finished_at, "
            "reason=excluded.reason, priority=excluded.priority",
            rows,
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _task_to_row(t: Task) -> tuple[object, ...]:
    return (
        t.id,
        t.seq,
        t.name,
        t.gpus,
        t.priority,
        t.status.value,
        t.node,
        json.dumps(t.gpu_ids),
        t.created_at,
        t.started_at,
        t.finished_at,
        t.reason,
        t.duration_s,
    )


def _row_to_task(r: tuple[object, ...]) -> Task:
    (id_, seq, name, gpus, prio, status, node, gpu_ids, created, started, finished, reason, dur) = r
    return Task(
        id=str(id_),
        seq=int(seq),  # type: ignore[call-overload]
        name=str(name),
        gpus=int(gpus),  # type: ignore[call-overload]
        priority=int(prio),  # type: ignore[call-overload]
        status=TaskStatus(str(status)),
        node=node if node is None else str(node),
        gpu_ids=list(json.loads(str(gpu_ids))),
        created_at=float(created),  # type: ignore[arg-type]
        started_at=None if started is None else float(started),  # type: ignore[arg-type]
        finished_at=None if finished is None else float(finished),  # type: ignore[arg-type]
        reason=None if reason is None else str(reason),
        duration_s=None if dur is None else float(dur),  # type: ignore[arg-type]
    )
