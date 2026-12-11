"""One process pool for the whole MCP server, so CPU-heavy scans use every core of the Mac.

The pool starts on first use and stays up while the server runs (a worker takes about 0.5-1 s to start, since
spawn imports the server's main module again); later scans reuse the warm workers. Functions sent to the pool
must live at module level in an importable module (not in server.py's tool bodies).
"""

from __future__ import annotations

import atexit
import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Callable, Iterable

WORKERS = max(2, int(os.environ.get("CAPCUT_MCP_WORKERS") or os.cpu_count() or 4))
_POOL: ProcessPoolExecutor | None = None
_LOCK = threading.Lock()


def pool() -> ProcessPoolExecutor:
    global _POOL
    with _LOCK:
        if _POOL is None:
            # spawn, not fork: the server runs threads (anyio), and forking a threaded process is unsafe on macOS
            _POOL = ProcessPoolExecutor(max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"))
        return _POOL


def pmap(fn: Callable[[Any], Any], items: Iterable[Any], chunksize: int = 1) -> list[Any]:
    """Ordered parallel map. Falls back to a plain loop when there is little work or the pool breaks."""
    items = list(items)
    if len(items) < 2:
        return [fn(x) for x in items]
    global _POOL
    try:
        return list(pool().map(fn, items, chunksize=chunksize))
    except Exception:  # noqa: BLE001 - a broken pool (e.g. killed worker) must not break the tool
        with _LOCK:
            if _POOL is not None:
                _POOL.shutdown(wait=False, cancel_futures=True)
            _POOL = None
        return [fn(x) for x in items]


@atexit.register
def _shutdown() -> None:
    if _POOL is not None:
        _POOL.shutdown(wait=False, cancel_futures=True)
