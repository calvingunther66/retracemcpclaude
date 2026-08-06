"""retrace-mcp — a strictly read-only MCP server over the Retrace database.

Six tools: search_text, list_segments, get_frame, app_usage, list_tags,
segments_by_tag. Every one applies the privacy deny-list inside its SQL and
clamps ``limit`` to [1, 100] (default 20). Timestamps cross the boundary as
ISO 8601 local time in both directions.

``processing_queue`` is never queried — it is the hot live OCR queue.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .config import Config, clamp_limit
from .db import RetraceDBError, read, rows_to_dicts

CFG = Config.load()
mcp = MCPServer(
    "retrace",
    title="Retrace screen history (read-only)",
    instructions=(
        "Read-only access to the local Retrace screen-history database. All "
        "timestamps are ISO 8601 local time. Results are filtered by a "
        "privacy deny-list configured in retrace_mcp.toml; excluded apps and "
        "URLs are invisible to every tool and this is intentional, not a bug."
    ),
    version="0.1.0",
)

# Every tool is a pure read. These hints are advisory to clients, not the
# enforcement mechanism — enforcement is mode=ro plus query_only in db.py.
READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


# --------------------------------------------------------------------- times
def to_ms(iso: str | None) -> int | None:
    """ISO 8601 local -> epoch milliseconds. Naive input is treated as local."""
    if iso in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(str(iso).strip())
    except ValueError as exc:
        raise ValueError(
            f"Could not parse {iso!r} as ISO 8601. Try '2026-08-05' or "
            "'2026-08-05T09:30:00'."
        ) from exc
    if dt.tzinfo is None:
        dt = dt.astimezone()          # attach the local zone
    return int(dt.timestamp() * 1000)


def to_iso(ms: int | float | None) -> str | None:
    """Epoch milliseconds -> ISO 8601 local."""
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")


def _dur(ms: int | float | None) -> str | None:
    if ms is None:
        return None
    s = int(ms) // 1000
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}h{m:02d}m{sec:02d}s" if h else (f"{m}m{sec:02d}s" if m else f"{sec}s")


def _range(start: str | None, end: str | None, col: str) -> tuple[str, list[Any]]:
    sql, params = "", []
    lo, hi = to_ms(start), to_ms(end)
    if lo is not None:
        sql += f" AND {col} >= ?"
        params.append(lo)
    if hi is not None:
        sql += f" AND {col} <= ?"
        params.append(hi)
    return sql, params


def _bundles(bundle_ids: list[str] | None, seg: str = "s") -> tuple[str, list[Any]]:
    if not bundle_ids:
        return "", []
    ph = ",".join("?" * len(bundle_ids))
    return f" AND {seg}.bundleID IN ({ph})", list(bundle_ids)


def _err(exc: Exception) -> dict[str, Any]:
    return {"error": f"{type(exc).__name__}: {exc}"}


# ------------------------------------------------------------------- tool 1
@mcp.tool(annotations=READ_ONLY)
def search_text(
    query: str,
    start: str | None = None,
    end: str | None = None,
    bundle_ids: list[str] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Full-text search across OCR'd screen content.

    Args:
        query: FTS5 match expression, e.g. ``invoice``, ``"exact phrase"``,
            ``budget NEAR/5 forecast``, ``sched*``.
        start: Optional ISO 8601 local lower bound on frame time.
        end: Optional ISO 8601 local upper bound on frame time.
        bundle_ids: Optional allow-list of app bundle IDs to search within.
        limit: 1-100, default 20.
    """
    n = clamp_limit(limit)
    priv_sql, priv_params = CFG.privacy_sql("s")
    try:
        rng_sql, rng_params = _range(start, end, "f.createdAt")
    except ValueError as exc:          # unparseable date -> clean tool error
        return _err(exc)
    bun_sql, bun_params = _bundles(bundle_ids, "s")

    # The MAX(docid) GROUP BY frameId subquery collapses multiple index docs
    # per frame down to one hit. On the reference database it is currently a
    # no-op (doc_segment is 1:1 with frame), but it is retained as specified:
    # it costs nothing and protects against re-OCR producing duplicates.
    sql = f"""
    WITH hits AS (
        SELECT searchRanking.rowid           AS doc_rowid,
               ds.frameId                    AS frame_id,
               f.createdAt                   AS created_ms,
               s.bundleID                    AS bundle_id,
               s.windowName                  AS window_name,
               s.browserUrl                  AS browser_url,
               bm25(searchRanking)           AS rank,
               f.videoId                     AS video_id,
               f.videoFrameIndex             AS video_frame_index,
               f.redactionReason             AS redaction_reason,
               snippet(searchRanking, -1, '<mark>', '</mark>', '...', 16) AS snippet
        FROM searchRanking
        JOIN (SELECT frameId, MAX(docid) AS docid
              FROM doc_segment GROUP BY frameId) ds
          ON searchRanking.rowid = ds.docid
        JOIN frame   f ON ds.frameId  = f.id
        JOIN segment s ON f.segmentId = s.id
        WHERE searchRanking MATCH ?
          {rng_sql}{bun_sql}{priv_sql}
    )
    SELECT * FROM hits
    WHERE {"snippet NOT LIKE 'rtx1.%'" if CFG.skip_redacted else "1=1"}
    ORDER BY rank
    LIMIT ?
    """
    params = [query, *rng_params, *bun_params, *priv_params, n]

    try:
        rows = read(CFG.db_path, lambda c: rows_to_dicts(c.execute(sql, params).fetchall()))
    except (RetraceDBError, ValueError) as exc:
        # read() wraps sqlite errors, so match on the message rather than type.
        msg = str(exc).lower()
        if any(k in msg for k in ("fts5", "syntax error", "unterminated",
                                  "malformed match", "no such column")):
            return {"error": (
                f"Invalid FTS5 query {query!r}: {exc}. Use a bare word, a "
                '"quoted phrase", prefix*, or an operator like NEAR/5, AND, OR.'
            )}
        return _err(exc)

    names = CFG.app_names()
    out = []
    for r in rows:
        snip = r.pop("snippet")
        out.append({
            "frame_id": r["frame_id"],
            "timestamp": to_iso(r.pop("created_ms")),
            "app": names.get(r["bundle_id"], r["bundle_id"]),
            "bundle_id": r["bundle_id"],
            "window_name": r["window_name"],
            "browser_url": r["browser_url"],
            "snippet": snip,
            "redacted": bool(r["redaction_reason"]) or str(snip or "").startswith("rtx1."),
            "rank": round(r["rank"], 4),
            "video_id": r["video_id"],
            "video_frame_index": r["video_frame_index"],
        })
    return {"query": query, "count": len(out), "limit": n, "results": out}


# ------------------------------------------------------------------- tool 2
@mcp.tool(annotations=READ_ONLY)
def list_segments(
    start: str | None = None,
    end: str | None = None,
    bundle_id: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """List capture segments (one contiguous stretch in one app window).

    Args:
        start: Optional ISO 8601 local lower bound on segment start.
        end: Optional ISO 8601 local upper bound on segment start.
        bundle_id: Optional single app bundle ID to filter to.
        limit: 1-100, default 20.
    """
    n = clamp_limit(limit)
    priv_sql, priv_params = CFG.privacy_sql("s")
    try:
        rng_sql, rng_params = _range(start, end, "s.startDate")
    except ValueError as exc:          # unparseable date -> clean tool error
        return _err(exc)
    bun_sql, bun_params = _bundles([bundle_id] if bundle_id else None, "s")

    sql = f"""
    SELECT s.id, s.bundleID, s.windowName, s.browserUrl,
           s.startDate, s.endDate, (s.endDate - s.startDate) AS duration_ms
    FROM segment s
    WHERE 1=1 {rng_sql}{bun_sql}{priv_sql}
    ORDER BY s.startDate DESC
    LIMIT ?
    """
    params = [*rng_params, *bun_params, *priv_params, n]

    try:
        rows = read(CFG.db_path, lambda c: rows_to_dicts(c.execute(sql, params).fetchall()))
    except (RetraceDBError, ValueError) as exc:
        return _err(exc)

    names = CFG.app_names()
    return {
        "count": len(rows),
        "limit": n,
        "segments": [{
            "segment_id": r["id"],
            "app": names.get(r["bundleID"], r["bundleID"]),
            "bundle_id": r["bundleID"],
            "window_name": r["windowName"],
            "browser_url": r["browserUrl"],
            "start": to_iso(r["startDate"]),
            "end": to_iso(r["endDate"]),
            "duration_ms": r["duration_ms"],
            "duration": _dur(r["duration_ms"]),
        } for r in rows],
    }


# ------------------------------------------------------------------- tool 3
@mcp.tool(annotations=READ_ONLY)
def get_frame(frame_id: int, limit: int | None = None) -> dict[str, Any]:
    """Fetch one frame with its OCR text boxes and parent segment context.

    Box geometry (leftX, topY, width, height) is expressed as **normalised
    fractions of the frame, in the range 0.0-1.0** — not pixels. Multiply by
    the video's width/height to get pixel coordinates.

    Args:
        frame_id: The frame's numeric id.
        limit: Max OCR node boxes to return, 1-100, default 20.
    """
    n = clamp_limit(limit)
    priv_sql, priv_params = CFG.privacy_sql("s")

    frame_sql = f"""
    SELECT f.id, f.createdAt, f.imageFileName, f.segmentId, f.videoId,
           f.videoFrameIndex, f.isStarred, f.redactionReason, f.capture_trigger,
           f.processedAt, f.videoCurrentTime,
           s.id AS seg_id, s.bundleID, s.windowName, s.browserUrl,
           s.startDate, s.endDate
    FROM frame f
    JOIN segment s ON f.segmentId = s.id
    WHERE f.id = ? {priv_sql}
    """
    node_sql = """
    SELECT id, nodeOrder, textOffset, textLength, leftX, topY, width, height,
           windowIndex
    FROM node
    WHERE frameId = ?
    ORDER BY nodeOrder
    LIMIT ?
    """

    def work(c: sqlite3.Connection) -> dict[str, Any] | None:
        row = c.execute(frame_sql, [frame_id, *priv_params]).fetchone()
        if row is None:
            return None
        nodes = rows_to_dicts(c.execute(node_sql, [frame_id, n]).fetchall())
        total = c.execute("SELECT COUNT(*) FROM node WHERE frameId = ?",
                          [frame_id]).fetchone()[0]
        return {"frame": dict(row), "nodes": nodes, "node_total": total}

    try:
        res = read(CFG.db_path, work)
    except (RetraceDBError, ValueError) as exc:
        return _err(exc)

    if res is None:
        return {"error": f"Frame {frame_id} not found, or it belongs to an "
                         "app excluded by the privacy deny-list."}

    f, names = res["frame"], CFG.app_names()
    return {
        "frame_id": f["id"],
        "timestamp": to_iso(f["createdAt"]),
        "is_starred": bool(f["isStarred"]),
        "redaction_reason": f["redactionReason"],
        "capture_trigger": f["capture_trigger"],
        "image_file_name": f["imageFileName"],
        "video": {
            "video_id": f["videoId"],
            "video_frame_index": f["videoFrameIndex"],
            "video_current_time": f["videoCurrentTime"],
        },
        "segment": {
            "segment_id": f["seg_id"],
            "app": names.get(f["bundleID"], f["bundleID"]),
            "bundle_id": f["bundleID"],
            "window_name": f["windowName"],
            "browser_url": f["browserUrl"],
            "start": to_iso(f["startDate"]),
            "end": to_iso(f["endDate"]),
        },
        "ocr_nodes_returned": len(res["nodes"]),
        "ocr_nodes_total": res["node_total"],
        "ocr_nodes": res["nodes"],
    }


# ------------------------------------------------------------------- tool 4
@mcp.tool(annotations=READ_ONLY)
def app_usage(start: str, end: str, limit: int | None = None) -> dict[str, Any]:
    """Time spent per app over a window, from summed segment durations.

    Args:
        start: ISO 8601 local start of the window.
        end: ISO 8601 local end of the window.
        limit: 1-100, default 20.
    """
    n = clamp_limit(limit)
    priv_sql, priv_params = CFG.privacy_sql("s")

    sql = f"""
    SELECT s.bundleID,
           SUM(s.endDate - s.startDate) AS total_ms,
           COUNT(*)                     AS segments,
           MIN(s.startDate)             AS first_ms,
           MAX(s.endDate)               AS last_ms
    FROM segment s
    WHERE s.startDate >= ? AND s.startDate <= ? {priv_sql}
    GROUP BY s.bundleID
    ORDER BY total_ms DESC
    LIMIT ?
    """
    try:
        lo, hi = to_ms(start), to_ms(end)
        rows = read(CFG.db_path,
                    lambda c: rows_to_dicts(
                        c.execute(sql, [lo, hi, *priv_params, n]).fetchall()))
    except (RetraceDBError, ValueError) as exc:
        return _err(exc)

    names = CFG.app_names()
    grand = sum(r["total_ms"] or 0 for r in rows) or 1
    return {
        "start": to_iso(lo),
        "end": to_iso(hi),
        "count": len(rows),
        "total": _dur(sum(r["total_ms"] or 0 for r in rows)),
        "apps": [{
            "app": names.get(r["bundleID"], r["bundleID"]),
            "bundle_id": r["bundleID"],
            "duration": _dur(r["total_ms"]),
            "duration_ms": r["total_ms"],
            "share_pct": round(100 * (r["total_ms"] or 0) / grand, 1),
            "segments": r["segments"],
            "first_seen": to_iso(r["first_ms"]),
            "last_seen": to_iso(r["last_ms"]),
        } for r in rows],
    }


# ---------------------------------------------------------------- tools 5, 6
@mcp.tool(annotations=READ_ONLY)
def list_tags(limit: int | None = None) -> dict[str, Any]:
    """List segment tags and how many (visible) segments carry each.

    Args:
        limit: 1-100, default 20.
    """
    n = clamp_limit(limit)
    priv_sql, priv_params = CFG.privacy_sql("s")
    sql = f"""
    SELECT t.id, t.name,
           (SELECT COUNT(*) FROM segment_tag st
            JOIN segment s ON st.segmentId = s.id
            WHERE st.tagId = t.id {priv_sql}) AS segment_count
    FROM tag t
    ORDER BY segment_count DESC, t.name
    LIMIT ?
    """
    try:
        rows = read(CFG.db_path,
                    lambda c: rows_to_dicts(c.execute(sql, [*priv_params, n]).fetchall()))
    except (RetraceDBError, ValueError) as exc:
        return _err(exc)
    return {"count": len(rows),
            "tags": [{"tag_id": r["id"], "name": r["name"],
                      "segment_count": r["segment_count"]} for r in rows]}


@mcp.tool(annotations=READ_ONLY)
def segments_by_tag(tag: str, limit: int | None = None) -> dict[str, Any]:
    """List segments carrying a given tag name.

    Args:
        tag: Exact tag name, as returned by list_tags.
        limit: 1-100, default 20.
    """
    n = clamp_limit(limit)
    priv_sql, priv_params = CFG.privacy_sql("s")
    sql = f"""
    SELECT s.id, s.bundleID, s.windowName, s.browserUrl,
           s.startDate, s.endDate, (s.endDate - s.startDate) AS duration_ms,
           st.createdAt AS tagged_ms
    FROM segment_tag st
    JOIN tag     t ON st.tagId     = t.id
    JOIN segment s ON st.segmentId = s.id
    WHERE t.name = ? {priv_sql}
    ORDER BY s.startDate DESC
    LIMIT ?
    """
    try:
        rows = read(CFG.db_path,
                    lambda c: rows_to_dicts(c.execute(sql, [tag, *priv_params, n]).fetchall()))
    except (RetraceDBError, ValueError) as exc:
        return _err(exc)

    names = CFG.app_names()
    return {
        "tag": tag,
        "count": len(rows),
        "segments": [{
            "segment_id": r["id"],
            "app": names.get(r["bundleID"], r["bundleID"]),
            "bundle_id": r["bundleID"],
            "window_name": r["windowName"],
            "browser_url": r["browserUrl"],
            "start": to_iso(r["startDate"]),
            "end": to_iso(r["endDate"]),
            "duration": _dur(r["duration_ms"]),
            "tagged_at": to_iso(r["tagged_ms"]),
        } for r in rows],
    }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
