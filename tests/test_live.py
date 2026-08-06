"""Live-capture test — run against the REAL database while Retrace is recording.

This is the test that cannot be faked with a snapshot. It exists to prove three
things under concurrent write load from the capture daemon:

  1. No SQLITE_BUSY escapes to the caller.
  2. No torn reads: every row we hand back is referentially intact.
  3. We never hold a read transaction open, which would block the WAL
     checkpointer and let the WAL grow without bound.

It first asserts that capture is genuinely active. Without that check the whole
suite is vacuous — "no lock contention" proves nothing if nothing was writing.

Run it with the REAL config (not test_config.toml):

    cd ~/dev/retrace-mcp
    .venv/bin/python -m pytest tests/test_live.py -v -s
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from retrace_mcp import server as S
from retrace_mcp.db import connect, read

WARMUP_S = 6.0        # long enough for the 2s capture interval to add frames
THREADS = 8
ITERATIONS = 25


def _count(table: str) -> int:
    return read(S.CFG.db_path, lambda c: c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


@pytest.fixture(scope="module")
def live_db():
    p = S.CFG.db_path
    if not p.exists():
        pytest.skip(f"live database not present at {p}")
    if "snap" in p.name:
        pytest.fail(f"pointed at a snapshot ({p}); this test needs the live DB")
    return p


# --------------------------------------------------------------- preconditions
def test_capture_is_actually_running(live_db):
    """Without active writes the rest of this file proves nothing."""
    before = _count("frame")
    wal = live_db.with_name(live_db.name + "-wal")
    wal_before = wal.stat().st_size if wal.exists() else 0
    time.sleep(WARMUP_S)
    after = _count("frame")
    print(f"\n  frames {before} -> {after} over {WARMUP_S}s; "
          f"WAL {wal_before} -> {wal.stat().st_size if wal.exists() else 0} bytes")
    if after == before:
        pytest.skip(
            "no new frames during warm-up — Retrace appears paused or idle. "
            "Start capture and re-run, or this proves nothing."
        )
    assert after > before


# ------------------------------------------------------------- concurrency
def test_no_sqlite_busy_under_concurrent_load(live_db):
    """Hammer every tool from several threads while the daemon writes."""
    errors: list[str] = []
    latencies: list[float] = []
    lock = threading.Lock()

    def worker(n: int):
        for i in range(ITERATIONS):
            t0 = time.perf_counter()
            try:
                calls = (
                    lambda: S.search_text("the", limit=10),
                    lambda: S.list_segments(limit=10),
                    lambda: S.app_usage("2026-01-01", "2030-01-01", limit=10),
                    lambda: S.list_tags(),
                )
                res = calls[i % len(calls)]()
                if isinstance(res, dict) and "error" in res:
                    with lock:
                        errors.append(f"thread {n} iter {i}: {res['error']}")
            except Exception as exc:                      # noqa: BLE001
                with lock:
                    errors.append(f"thread {n} iter {i}: {type(exc).__name__}: {exc}")
            with lock:
                latencies.append(time.perf_counter() - t0)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(THREADS)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    total = THREADS * ITERATIONS
    latencies.sort()
    print(f"\n  {total} calls across {THREADS} threads in {time.time()-t0:.1f}s")
    print(f"  latency p50={latencies[len(latencies)//2]*1000:.1f}ms "
          f"p95={latencies[int(len(latencies)*.95)]*1000:.1f}ms "
          f"max={latencies[-1]*1000:.1f}ms")
    print(f"  errors: {len(errors)}")
    for e in errors[:10]:
        print("   ", e)
    assert not errors, f"{len(errors)}/{total} calls failed under live load"


# --------------------------------------------------------------- torn reads
def test_reads_are_referentially_intact(live_db):
    """Every frame we return must resolve to a real segment, repeatedly.

    A torn read across a concurrent write would show up as a frame whose
    segment has vanished, or an OCR node count that disagrees with itself
    inside a single connection.
    """
    for round_ in range(6):
        def check(c: sqlite3.Connection):
            rows = c.execute("""
                SELECT f.id, f.segmentId, s.id AS sid,
                       (SELECT COUNT(*) FROM node n WHERE n.frameId = f.id) AS n1
                FROM frame f JOIN segment s ON f.segmentId = s.id
                ORDER BY f.id DESC LIMIT 25
            """).fetchall()
            for r in rows:
                assert r["sid"] == r["segmentId"], "frame/segment join inconsistent"
                n2 = c.execute("SELECT COUNT(*) FROM node WHERE frameId = ?",
                               [r["id"]]).fetchone()[0]
                assert n1_stable(r["n1"], n2), (
                    f"node count for frame {r['id']} changed within one "
                    f"connection: {r['n1']} then {n2} — torn read"
                )
            return len(rows)
        got = read(S.CFG.db_path, check)
        assert got > 0
        time.sleep(0.4)
    print(f"\n  6 rounds x 25 newest frames: all referentially intact")


def n1_stable(a: int, b: int) -> bool:
    # Within a single connection in autocommit mode each statement sees a
    # consistent snapshot; across statements the daemon may legitimately add
    # nodes to the newest frame. Shrinkage would indicate a torn read.
    return b >= a


# ---------------------------------------------------------- WAL / transactions
def test_connection_leaves_no_transaction_open(live_db):
    def check(c):
        assert c.in_transaction is False
        c.execute("SELECT COUNT(*) FROM frame").fetchone()
        c.execute("SELECT COUNT(*) FROM segment").fetchone()
        assert c.in_transaction is False, "implicit transaction left open"
        return True
    assert read(S.CFG.db_path, check)


def test_wal_is_not_pinned_by_our_reads(live_db):
    """Our reads must not prevent the daemon from checkpointing.

    We cannot force a checkpoint (that would be a write). Instead: hold a
    burst of reads, then confirm the WAL is still able to shrink or hold
    steady rather than only ever growing because we pinned an old snapshot.
    """
    wal = live_db.with_name(live_db.name + "-wal")
    if not wal.exists():
        pytest.skip("no -wal file present")
    sizes = []
    for _ in range(10):
        S.search_text("the", limit=5)
        S.list_segments(limit=5)
        sizes.append(wal.stat().st_size)
        time.sleep(0.8)
    print(f"\n  WAL sizes over 10 read bursts: {[s//1024 for s in sizes]} KiB")
    # A pinned snapshot shows up as strictly monotonic growth with no
    # checkpoint ever landing. Allow growth, but flag never-shrinking runs.
    if all(b >= a for a, b in zip(sizes, sizes[1:])) and sizes[-1] > sizes[0] * 3:
        pytest.fail(
            f"WAL grew monotonically {sizes[0]} -> {sizes[-1]} bytes during "
            "reads; a long-lived read transaction may be blocking checkpoints"
        )


# ------------------------------------------------------------- write refusal
def test_live_db_rejects_writes(live_db):
    """The strongest guarantee: prove the live connection cannot mutate."""
    con = connect(live_db)
    try:
        for stmt in (
            "CREATE TABLE claude_should_not_exist (x)",
            "DELETE FROM frame WHERE id = -1",
            "UPDATE segment SET bundleID = 'x' WHERE id = -1",
            "INSERT INTO tag (name) VALUES ('nope')",
            "PRAGMA journal_mode = DELETE",
        ):
            with pytest.raises(sqlite3.OperationalError) as ei:
                con.execute(stmt)
            print(f"\n  refused: {stmt[:44]:<44} -> {ei.value}")
    finally:
        con.close()

    # And confirm nothing landed.
    names = read(live_db, lambda c: [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()])
    assert "claude_should_not_exist" not in names
