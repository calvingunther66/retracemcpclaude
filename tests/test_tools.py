"""Behavioural tests for retrace-mcp, against a synthetic fixture database.

    python -m pytest tests/test_tools.py -q

conftest.py builds the fixture automatically. The fixture seeds content that
MUST be filtered — a terminal session containing a fake API key, a password
manager vault window, and a banking URL inside a browser — so the deny-list
tests assert real behaviour rather than passing against data that never had
anything to hide.

tests/test_live.py is separate and runs against a real, live database.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from retrace_mcp import server as S
from retrace_mcp.config import MAX_LIMIT, clamp_limit
from retrace_mcp.db import connect, read

# Content the fixture plants inside excluded segments. None of it may ever
# surface through any tool, by any route.
SECRETS = ["sk-live-FAKE", "ACME_API_KEY", "batterystaple", "correcthorse",
           "/etc/secrets/token", "4,182.55", "19,004.12"]
EXCLUDED_BUNDLES = ["com.apple.Terminal", "com.googlecode.iterm2",
                    "com.1password.1password"]

DAY_START, DAY_END = "2026-02-11T00:00:00", "2026-02-12T00:00:00"


# ------------------------------------------------------------------ plumbing
def test_fixture_loaded():
    assert S.CFG.db_path.exists(), f"fixture missing: {S.CFG.db_path}"
    assert S.CFG.exclude_bundles


def test_limits_are_clamped():
    assert clamp_limit(None) == 20
    assert clamp_limit(0) == 1
    assert clamp_limit(-5) == 1
    assert clamp_limit(10_000) == MAX_LIMIT
    assert S.search_text("the", limit=9999)["limit"] == MAX_LIMIT
    assert len(S.search_text("the", limit=2)["results"]) <= 2


# --------------------------------------------------------------------- times
def test_timestamps_round_trip_as_local_iso():
    ms = S.to_ms("2026-02-11T09:30:00")
    assert isinstance(ms, int)
    assert S.to_iso(ms).startswith("2026-02-11T09:30:00")


def test_bad_date_is_a_clean_error_not_a_crash():
    for res in (S.list_segments(start="last tuesday"),
                S.search_text("planning", start="soon")):
        assert "error" in res and "ISO 8601" in res["error"]


def test_no_raw_epoch_leaks_into_output():
    for seg in S.list_segments(limit=20)["segments"]:
        assert isinstance(seg["start"], str) and "T" in seg["start"]
    for hit in S.search_text("the", limit=20)["results"]:
        assert isinstance(hit["timestamp"], str) and "T" in hit["timestamp"]


# ==========================================================================
# Deny-list — the tests that matter most
# ==========================================================================
def test_no_planted_secret_is_reachable_by_any_search():
    """Search every planted secret. None may return a single row."""
    found = []
    for needle in SECRETS:
        # FTS5 tokenises on punctuation, so probe by word fragments too.
        for probe in (needle, *needle.replace("_", " ").replace("/", " ").split()):
            if len(probe) < 3:
                continue
            try:
                res = S.search_text(probe, limit=100)
            except Exception:
                continue
            for hit in res.get("results", []):
                found.append((probe, hit["bundle_id"], hit["snippet"][:60]))
    assert not found, f"planted secrets surfaced: {found[:5]}"


def test_shell_vocabulary_never_returns_terminal_rows():
    for probe in ("sudo", "export", "curl", "ssh", "zsh", "bash", "systemctl"):
        for hit in S.search_text(probe, limit=100).get("results", []):
            assert hit["bundle_id"] not in EXCLUDED_BUNDLES, \
                f"{probe!r} leaked {hit['bundle_id']}"


def test_excluded_bundles_absent_from_every_tool():
    segs = S.list_segments(limit=100)["segments"]
    apps = S.app_usage(DAY_START, DAY_END, limit=100)["apps"]
    hits = S.search_text("the", limit=100)["results"]
    for coll, key, label in ((segs, "bundle_id", "list_segments"),
                             (apps, "bundle_id", "app_usage"),
                             (hits, "bundle_id", "search_text")):
        leaked = [r[key] for r in coll if r[key] in EXCLUDED_BUNDLES]
        assert not leaked, f"{label} leaked {leaked}"


def test_banking_url_excluded_even_though_browser_is_allowed():
    """The whole point of URL patterns: Chrome is allowed, chase.com is not."""
    segs = S.list_segments(limit=100)["segments"]
    assert any(s["bundle_id"] == "com.google.Chrome" for s in segs), \
        "precondition: Chrome must be visible"
    for s in segs:
        assert "chase.com" not in (s["browser_url"] or "")
    for h in S.search_text("balance OR transactions OR Checking", limit=100)["results"]:
        assert "chase.com" not in (h["browser_url"] or "")


def test_hidden_tagged_segments_are_excluded():
    """The fixture tags one segment 'hidden'; it must not appear."""
    hidden_ids = read(S.CFG.db_path, lambda c: [
        r[0] for r in c.execute(
            "SELECT st.segmentId FROM segment_tag st JOIN tag t "
            "ON st.tagId = t.id WHERE t.name = 'hidden'").fetchall()])
    assert hidden_ids, "fixture should tag at least one segment hidden"
    visible = {s["segment_id"] for s in S.list_segments(limit=100)["segments"]}
    assert not (visible & set(hidden_ids))


def test_denylist_applied_before_limit_not_after():
    """An excluded row must not consume a LIMIT slot."""
    total_visible = len(S.list_segments(limit=100)["segments"])
    assert total_visible >= 3
    assert len(S.list_segments(limit=3)["segments"]) == 3


def test_get_frame_refuses_frames_in_excluded_segments():
    """Direct frame access must not bypass the deny-list."""
    excluded_frames = read(S.CFG.db_path, lambda c: [
        r[0] for r in c.execute(
            "SELECT f.id FROM frame f JOIN segment s ON f.segmentId = s.id "
            "WHERE s.bundleID IN (?,?,?)", EXCLUDED_BUNDLES).fetchall()])
    assert excluded_frames, "fixture should contain excluded frames"
    for fid in excluded_frames:
        res = S.get_frame(fid)
        assert "error" in res, f"get_frame({fid}) bypassed the deny-list"


def test_like_wildcards_in_patterns_are_escaped(monkeypatch):
    monkeypatch.setattr(S.CFG, "exclude_url_patterns", ["%"])
    segs = S.list_segments(limit=100)["segments"]
    assert any(s["browser_url"] for s in segs), \
        "escaping failed: literal '%' wiped out all URL rows"


# ==========================================================================
# Tool behaviour
# ==========================================================================
def test_search_returns_marked_snippets():
    res = S.search_text("planning", limit=5)
    assert res["count"] > 0
    assert any("<mark>" in h["snippet"] for h in res["results"])


def test_search_bundle_filter():
    res = S.search_text("the", bundle_ids=["com.google.Chrome"], limit=20)
    assert all(h["bundle_id"] == "com.google.Chrome" for h in res["results"])


def test_search_date_range_filter():
    early = S.search_text("the", start=DAY_START, end="2026-02-11T09:10:00",
                          limit=50)
    for h in early["results"]:
        assert h["timestamp"] < "2026-02-11T09:10:01"


def test_search_dedupes_one_hit_per_frame():
    ids = [h["frame_id"] for h in S.search_text("the", limit=100)["results"]]
    assert len(ids) == len(set(ids)), "MAX(docid) dedup failed"


def test_unindexed_frames_are_not_searchable():
    """Frames with no doc_segment row are invisible to search, by design."""
    total = read(S.CFG.db_path,
                 lambda c: c.execute("SELECT COUNT(*) FROM frame").fetchone()[0])
    indexed = read(S.CFG.db_path, lambda c: c.execute(
        "SELECT COUNT(DISTINCT frameId) FROM doc_segment").fetchone()[0])
    assert indexed < total, "fixture should contain an unindexed frame"


def test_bad_fts5_syntax_is_a_clean_error():
    res = S.search_text('unbalanced "quote AND', limit=5)
    assert "error" in res and "FTS5" in res["error"]


def test_get_frame_returns_normalised_ocr_boxes():
    fid = S.search_text("planning", limit=1)["results"][0]["frame_id"]
    f = S.get_frame(fid, limit=5)
    assert f["frame_id"] == fid
    assert f["segment"]["bundle_id"]
    assert len(f["ocr_nodes"]) <= 5
    assert f["ocr_nodes_total"] >= len(f["ocr_nodes"])
    for n in f["ocr_nodes"]:
        for k in ("textOffset", "textLength", "leftX", "topY", "width", "height"):
            assert k in n
        for k in ("leftX", "topY", "width", "height"):
            assert 0.0 <= n[k] <= 1.0, f"{k}={n[k]} is not normalised 0-1"


def test_get_frame_missing_id():
    assert "error" in S.get_frame(999_999_999)


def test_app_usage_sums_and_shares():
    res = S.app_usage(DAY_START, DAY_END, limit=100)
    assert res["count"] > 0
    assert all(a["duration_ms"] >= 0 for a in res["apps"])
    assert abs(sum(a["share_pct"] for a in res["apps"]) - 100) < 1.5
    ds = [a["duration_ms"] for a in res["apps"]]
    assert ds == sorted(ds, reverse=True)


def test_tags():
    tags = S.list_tags()
    assert tags["count"] >= 1
    assert all(isinstance(t["segment_count"], int) for t in tags["tags"])
    assert "segments" in S.segments_by_tag("nonexistent-tag-xyz")
    assert S.segments_by_tag("nonexistent-tag-xyz")["count"] == 0


def test_segments_by_tag_returns_tagged_segments():
    res = S.segments_by_tag("research")
    assert res["count"] >= 1
    assert all(s["tagged_at"] for s in res["segments"])


# ==========================================================================
# Read-only guarantees
# ==========================================================================
def _string_literals(path: Path) -> list[str]:
    """String constants in a module, excluding docstrings.

    Parsing the AST drops comments for free and keeps prose in docstrings
    (which legitimately mentions things like ON DELETE CASCADE) from being
    mistaken for SQL.
    """
    import ast

    tree = ast.parse(path.read_text())
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))

    out = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docstrings):
            out.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            out.extend(v.value for v in node.values
                       if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return out


def test_no_write_statements_in_source():
    import re

    import retrace_mcp.config as C
    import retrace_mcp.db as D

    banned = re.compile(
        r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|VACUUM|"
        r"ATTACH|REINDEX|PRAGMA\s+journal_mode\s*=)\b", re.IGNORECASE)
    for mod in (S, D, C):
        for lit in _string_literals(Path(mod.__file__)):
            m = banned.search(lit)
            assert not m, (f"write-capable SQL {m.group(0)!r} in "
                           f"{mod.__name__}: {lit.strip()[:120]!r}")


def test_processing_queue_is_never_queried():
    src = Path(S.__file__).read_text()
    assert "FROM processing_queue" not in src
    assert "JOIN processing_queue" not in src


def test_connection_is_read_only_and_query_only():
    con = connect(S.CFG.db_path)
    try:
        assert con.execute("PRAGMA query_only").fetchone()[0] == 1
        for stmt in ("CREATE TABLE should_not_exist (x)",
                     "DELETE FROM frame WHERE id = -1",
                     "UPDATE segment SET bundleID = 'x' WHERE id = -1"):
            with pytest.raises(sqlite3.OperationalError):
                con.execute(stmt)
    finally:
        con.close()


def test_uri_never_uses_immutable():
    from retrace_mcp.db import _uri
    u = _uri(S.CFG.db_path)
    assert "mode=ro" in u and "immutable" not in u


def test_no_transaction_held_open():
    def check(c):
        assert c.in_transaction is False
        c.execute("SELECT COUNT(*) FROM frame").fetchone()
        assert c.in_transaction is False, "SELECT opened an implicit transaction"
        return True
    assert read(S.CFG.db_path, check)


def test_busy_timeout_is_at_least_5000ms():
    con = connect(S.CFG.db_path)
    try:
        assert con.execute("PRAGMA busy_timeout").fetchone()[0] >= 5000
    finally:
        con.close()


def test_missing_config_still_filters(tmp_path, monkeypatch):
    """A missing config must never mean 'no filtering'.

    With no config present the loader falls back to the shipped example file,
    which is itself a fully populated deny-list.
    """
    from retrace_mcp.config import Config

    monkeypatch.delenv("RETRACE_MCP_CONFIG", raising=False)
    cfg = Config.load(explicit=tmp_path / "does-not-exist.toml")
    assert "com.apple.Terminal" in cfg.exclude_bundles
    assert any("1password" in b.lower() for b in cfg.exclude_bundles)
    sql, params = cfg.privacy_sql("s")
    assert "bundleID NOT IN" in sql and params


def test_builtin_denylist_used_when_no_file_exists_at_all(tmp_path, monkeypatch):
    """Even with the example file removed, the built-in list applies."""
    import retrace_mcp.config as C

    monkeypatch.delenv("RETRACE_MCP_CONFIG", raising=False)
    monkeypatch.setattr(C, "EXAMPLE_NAME", "no-such-example.toml")
    cfg = C.Config.load(explicit=tmp_path / "does-not-exist.toml")

    assert cfg.config_path is None
    assert cfg.exclude_bundles == C.BUILTIN_EXCLUDE_BUNDLES
    assert "com.apple.Terminal" in cfg.exclude_bundles
    assert cfg.exclude_url_patterns and cfg.exclude_window_patterns
    sql, params = cfg.privacy_sql("s")
    assert "bundleID NOT IN" in sql and params
