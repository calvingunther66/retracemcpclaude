"""Check a Retrace database against what this server expects.

This project was built against Retrace 0.8.7. Other versions may rename
columns, move tables, or change how the search index is joined. Run this
before filing a bug — and paste its output into the issue.

    python tools/verify_schema.py
    python tools/verify_schema.py /path/to/retrace.db

Strictly read-only: mode=ro, query_only, and processing_queue is never read.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from urllib.request import pathname2url

DEFAULT_DB = Path("~/Library/Application Support/Retrace/retrace.db").expanduser()

REQUIRED_COLUMNS = {
    "segment": {"id", "bundleID", "startDate", "endDate", "windowName",
                "browserUrl"},
    "frame": {"id", "createdAt", "segmentId", "videoId", "videoFrameIndex",
              "redactionReason"},
    "node": {"id", "frameId", "nodeOrder", "textOffset", "textLength",
             "leftX", "topY", "width", "height"},
    "doc_segment": {"docid", "segmentId", "frameId"},
    "tag": {"id", "name"},
    "segment_tag": {"segmentId", "tagId"},
}

ok = True


def check(label: str, passed: bool, detail: str = "") -> None:
    global ok
    ok = ok and passed
    print(f"  [{'PASS' if passed else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))


def main() -> int:
    db = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else DEFAULT_DB
    print(f"database: {db}\n")

    if not db.exists():
        print("  [FAIL] file not found")
        return 1

    header = db.open("rb").read(15)
    check("plaintext SQLite header", header == b"SQLite format 3",
          header[:15].decode("latin-1", "replace"))
    if header != b"SQLite format 3":
        print("\nDatabase is not plaintext SQLite. This server cannot read it.")
        return 1

    uri = "file:" + pathname2url(str(db)) + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        print(f"  [FAIL] read-only open: {exc}")
        print("\n  If this says 'unable to open database file', the -shm file")
        print("  may be missing (Retrace stopped) or the terminal may need")
        print("  Full Disk Access.")
        return 1
    con.execute("PRAGMA query_only = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    q = lambda s, *a: con.execute(s, a).fetchall()

    # Informational, not a failure: WAL matters for reading concurrently with
    # the capture daemon, but a non-WAL database still reads correctly. Test
    # fixtures are not WAL.
    jm = q("PRAGMA journal_mode")[0][0]
    print(f"  [INFO] journal_mode = {jm}"
          + ("" if jm == "wal" else "  (a live Retrace database should be 'wal')"))

    check("FTS5 available",
          q("SELECT sqlite_compileoption_used('ENABLE_FTS5')")[0][0] == 1,
          f"sqlite {sqlite3.sqlite_version}")

    tables = {r[0] for r in q("SELECT name FROM sqlite_master WHERE type='table'")}
    for t, cols in REQUIRED_COLUMNS.items():
        if t not in tables:
            check(f"table {t}", False, "missing")
            continue
        actual = {r[1] for r in q(f"PRAGMA table_info({t})")}
        missing = cols - actual
        check(f"table {t}", not missing,
              f"missing columns: {sorted(missing)}" if missing else f"{len(actual)} columns")

    # searchRanking must be a content-ful FTS5 table, or snippet() raises.
    sr = q("SELECT sql FROM sqlite_master WHERE name='searchRanking'")
    check("searchRanking exists", bool(sr))
    if sr:
        check("searchRanking is content-ful FTS5",
              "searchRanking_content" in tables,
              "contentless tables break snippet()")

    # Migration version — recorded in schema_migrations, NOT user_version.
    uv = q("PRAGMA user_version")[0][0]
    if "schema_migrations" in tables:
        rows = q("SELECT MAX(version), COUNT(*) FROM schema_migrations")[0]
        print(f"\n  schema_migrations: max={rows[0]} count={rows[1]} "
              f"(built against 19)   [PRAGMA user_version reads {uv}]")
    else:
        print(f"\n  no schema_migrations table; PRAGMA user_version = {uv}")

    # The join search_text depends on.
    try:
        q("""SELECT searchRanking.rowid FROM searchRanking
             JOIN (SELECT frameId, MAX(docid) AS docid
                   FROM doc_segment GROUP BY frameId) ds
               ON searchRanking.rowid = ds.docid
             JOIN frame f   ON ds.frameId = f.id
             JOIN segment s ON f.segmentId = s.id
             WHERE searchRanking MATCH ? LIMIT 1""", "test")
        check("search_text join executes", True)
    except sqlite3.Error as exc:
        check("search_text join executes", False, str(exc))

    # Coverage and scale, useful context for a bug report.
    try:
        frames = q("SELECT COUNT(*) FROM frame")[0][0]
        indexed = q("SELECT COUNT(DISTINCT frameId) FROM doc_segment "
                    "WHERE frameId IS NOT NULL")[0][0]
        print(f"\n  frames={frames}  searchable={indexed} "
              f"({100*indexed/frames:.0f}%)" if frames else "")
        enc = q("SELECT COUNT(*) FROM node WHERE encryptedText IS NOT NULL")[0][0]
        print(f"  encrypted OCR nodes: {enc}"
              + ("  <-- encryption is ACTIVE; this server cannot decrypt it"
                 if enc else ""))
    except sqlite3.Error:
        pass

    con.close()
    print(f"\n{'ALL CHECKS PASSED' if ok else 'SOME CHECKS FAILED — please open an issue with this output'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
