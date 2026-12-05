"""A minimal informer: list + watch + local cache, the client-go pattern in Python.

Why not poll with LIST every second: LIST is the most expensive API-server call;
every controller in Kubernetes instead does one LIST, remembers the
``resourceVersion``, then WATCHes for changes from that version. If the watch
falls too far behind (HTTP 410 Gone, the version was compacted away) it re-lists.
That is exactly what client-go's Reflector + Store do; this class is the
smallest faithful copy of it, using the official ``kubernetes`` Python client.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from kubernetes import watch
from kubernetes.client.exceptions import ApiException

log = logging.getLogger("miniai.k8s.informer")

ListFn = Callable[..., Any]


class Informer:
    def __init__(
        self,
        name: str,
        list_fn: ListFn,
        on_change: Callable[[], None] = lambda: None,
        **list_kwargs: Any,
    ) -> None:
        self.name = name
        self._list_fn = list_fn
        self._kwargs = list_kwargs
        self._on_change = on_change
        self._items: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._synced = threading.Event()
        self._stop = threading.Event()
        self._watch: watch.Watch | None = None
        self._thread = threading.Thread(target=self._run, name=f"informer-{name}", daemon=True)

    # ------------------------------------------------------------------ public
    def start(self) -> Informer:
        self._thread.start()
        return self

    def wait_synced(self, timeout: float = 30) -> bool:
        return self._synced.wait(timeout)

    def stop(self) -> None:
        self._stop.set()
        if self._watch is not None:
            self._watch.stop()

    def items(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._items.values())

    # ---------------------------------------------------------------- internals
    @staticmethod
    def _key(obj: dict[str, Any]) -> str:
        md = obj["metadata"]
        return f"{md.get('namespace', '')}/{md['name']}"

    def _relist(self) -> str:
        resp = self._list_fn(_preload_content=False, **self._kwargs)
        body = json.loads(resp.data)
        with self._lock:
            self._items = {self._key(o): o for o in body.get("items", [])}
        self._synced.set()
        self._on_change()
        return str(body["metadata"]["resourceVersion"])

    def _run(self) -> None:
        backoff = 0.5
        rv: str | None = None
        while not self._stop.is_set():
            try:
                if rv is None:
                    rv = self._relist()
                self._watch = watch.Watch()
                for ev in self._watch.stream(
                    self._list_fn,
                    resource_version=rv,
                    timeout_seconds=300,
                    allow_watch_bookmarks=True,
                    **self._kwargs,
                ):
                    obj = ev["raw_object"]
                    typ = ev["type"]
                    if typ == "ERROR":
                        if obj.get("code") == 410:  # too old: re-list
                            rv = None
                            break
                        raise RuntimeError(obj)
                    rv = obj["metadata"]["resourceVersion"]
                    if typ == "BOOKMARK":
                        continue
                    with self._lock:
                        if typ == "DELETED":
                            self._items.pop(self._key(obj), None)
                        else:
                            self._items[self._key(obj)] = obj
                    self._on_change()
                backoff = 0.5
            except ApiException as e:
                if e.status == 410:
                    rv = None
                    continue
                log.warning("%s watch failed (%s), retrying in %.1fs", self.name, e.status, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 10)
                rv = None
            except Exception:
                if self._stop.is_set():
                    return
                log.exception("%s informer error, re-listing in %.1fs", self.name, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 10)
                rv = None
