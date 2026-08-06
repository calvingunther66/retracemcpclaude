"""Read-only SQLite access to the Retrace database.

Connection policy (non-negotiable, per the build brief):

  * Opened via URI ``file:<path>?mode=ro``. Never ``immutable=1`` — the capture
    daemon writes continuously, and ``immutable`` licenses SQLite to skip
    locking, producing torn reads that fail silently.
  * ``PRAGMA query_only = ON`` on every connection, as belt-and-braces
    alongside mode=ro.
  * ``busy_timeout`` of at least 5000 ms, plus a bounded retry on SQLITE_BUSY.
    FTS5 index writes take locks during active capture.
  * ``isolation_level=None`` (autocommit). The sqlite3 module would otherwise
    open implicit transactions; a long-lived read transaction blocks the WAL
    checkpointer and lets the WAL grow unbounded.
  * A fresh connection per tool call, closed in a ``finally``. Nothing is held
    across calls.

There is no write path in this module. Not a disabled one — none. ``frame`` and
``segment`` carry ON DELETE CASCADE into ``node``, ``event`` and
``processing_queue``, so a stray DELETE would cascade destructively.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.request import pathname2url

BUSY_TIMEOUT_MS = 5000
RETRY_ATTEMPTS = 3          # 1 initial + 2 retries
RETRY_BACKOFF_S = (0.15, 0.4)

T = TypeVar("T")


class RetraceDBError(RuntimeError):
    """Raised for database problems worth surfacing to the MCP client."""


def _uri(path: Path) -> str:
    # pathname2url percent-encodes spaces ("Application Support"), which the
    # SQLite URI parser decodes. mode=ro only; never immutable.
    return "file:" + pathname2url(str(path)) + "?mode=ro"


def connect(path: Path) -> sqlite3.Connection:
    """Open one read-only connection. Caller is responsible for closing it."""
    if not path.exists():
        raise RetraceDBError(f"Retrace database not found at {path}")

    con = sqlite3.connect(
        _uri(path),
        uri=True,
        timeout=BUSY_TIMEOUT_MS / 1000,
        isolation_level=None,          # autocommit: no implicit transactions
        check_same_thread=False,
    )
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    con.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return con


def _is_busy(exc: sqlite3.Error) -> bool:
    if isinstance(exc, sqlite3.OperationalError):
        msg = str(exc).lower()
        return "locked" in msg or "busy" in msg
    return False


def read(path: Path, fn: Callable[[sqlite3.Connection], T]) -> T:
    """Run ``fn`` against a fresh read-only connection, with SQLITE_BUSY retry.

    The connection is opened and closed inside this call. Each retry gets a
    brand-new connection rather than reusing a wedged one.
    """
    last: Exception | None = None
    for attempt in range(RETRY_ATTEMPTS):
        try:
            with closing(connect(path)) as con:
                return fn(con)
        except sqlite3.Error as exc:
            last = exc
            if _is_busy(exc) and attempt < RETRY_ATTEMPTS - 1:
                time.sleep(RETRY_BACKOFF_S[attempt])
                continue
            if _is_busy(exc):
                raise RetraceDBError(
                    "Retrace database stayed locked across "
                    f"{RETRY_ATTEMPTS} attempts. The capture daemon may be "
                    "mid-checkpoint; try again in a moment."
                ) from exc
            raise RetraceDBError(f"{type(exc).__name__}: {exc}") from exc
    raise RetraceDBError(str(last))


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(r) for r in rows]
