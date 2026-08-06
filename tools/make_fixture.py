"""Generate a synthetic Retrace-shaped database for tests and development.

Nobody but a Retrace user has a real database, and even they should not point
a test suite at live capture data. This builds a small database with the real
schema (transcribed from a Retrace 0.8.7 install) and synthetic content, so the
test suite and CI run anywhere.

The fixture deliberately includes rows that MUST be filtered — a terminal
session containing a fake API key, a password manager window, and a banking
URL inside a browser — so the deny-list tests assert real behaviour instead of
passing vacuously against data that never had anything to hide.

    python tools/make_fixture.py [output.db]
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

# Schema as it exists in Retrace 0.8.7. Only the objects the server touches are
# reproduced; column names, types and nullability match the real thing.
SCHEMA = """
CREATE TABLE segment (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    bundleID    TEXT NOT NULL,
    startDate   INTEGER NOT NULL,
    endDate     INTEGER NOT NULL,
    windowName  TEXT,
    browserUrl  TEXT,
    type        INTEGER NOT NULL
);
CREATE TABLE video (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    height          INTEGER NOT NULL,
    width           INTEGER NOT NULL,
    path            TEXT NOT NULL,
    fileSize        INTEGER,
    frameRate       REAL NOT NULL,
    uploadedAt      INTEGER,
    xid             TEXT,
    processingState INTEGER NOT NULL,
    frameCount      INTEGER NOT NULL DEFAULT 150
);
CREATE TABLE frame (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    createdAt        INTEGER NOT NULL,
    imageFileName    TEXT NOT NULL,
    segmentId        INTEGER,
    videoId          INTEGER,
    videoFrameIndex  INTEGER,
    isStarred        INTEGER NOT NULL DEFAULT 0,
    encodingStatus   TEXT,
    processingStatus INTEGER DEFAULT 0,
    capture_trigger  TEXT,
    processedAt      INTEGER,
    redactionReason  TEXT,
    metadata         TEXT,
    mousePosition    TEXT,
    scrollPosition   TEXT,
    videoCurrentTime REAL,
    rewritePurpose   TEXT,
    rewrittenAt      INTEGER,
    encodedAt        INTEGER,
    FOREIGN KEY (segmentId) REFERENCES segment(id) ON DELETE CASCADE,
    FOREIGN KEY (videoId)   REFERENCES video(id)   ON DELETE SET NULL
);
CREATE TABLE node (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    frameId     INTEGER NOT NULL,
    nodeOrder   INTEGER NOT NULL,
    textOffset  INTEGER NOT NULL,
    textLength  INTEGER NOT NULL,
    leftX       REAL NOT NULL,
    topY        REAL NOT NULL,
    width       REAL NOT NULL,
    height      REAL NOT NULL,
    windowIndex INTEGER,
    encryptedText TEXT,
    FOREIGN KEY (frameId) REFERENCES frame(id) ON DELETE CASCADE
);
CREATE TABLE doc_segment (
    docid     INTEGER NOT NULL,
    segmentId INTEGER NOT NULL,
    frameId   INTEGER
);
CREATE TABLE tag (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE segment_tag (
    segmentId INTEGER NOT NULL,
    tagId     INTEGER NOT NULL,
    createdAt INTEGER NOT NULL DEFAULT (strftime('%s','now') * 1000),
    PRIMARY KEY (segmentId, tagId),
    FOREIGN KEY (segmentId) REFERENCES segment(id) ON DELETE CASCADE,
    FOREIGN KEY (tagId)     REFERENCES tag(id)     ON DELETE CASCADE
);
CREATE TABLE processing_queue (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    frameId    INTEGER NOT NULL,
    enqueuedAt REAL NOT NULL,
    priority   INTEGER DEFAULT 0,
    retryCount INTEGER DEFAULT 0,
    lastError  TEXT,
    FOREIGN KEY (frameId) REFERENCES frame(id) ON DELETE CASCADE
);
CREATE TABLE schema_migrations (
    version    INTEGER PRIMARY KEY,
    applied_at INTEGER DEFAULT (strftime('%s','now') * 1000)
);
CREATE VIRTUAL TABLE searchRanking USING fts5(
    text, otherText, title, tokenize = 'unicode61'
);
CREATE INDEX index_frame_on_createdat ON frame(createdAt);
CREATE INDEX index_frame_on_segmentid_createdat ON frame(segmentId, createdAt);
CREATE INDEX index_segment_on_bundleid_startdate ON segment(bundleID, startDate);
CREATE INDEX index_doc_segment_on_frameid_docid ON doc_segment(frameId, docid);
"""

# (bundle, window, url, [screen text per frame])
SEGMENTS = [
    ("com.google.Chrome", "Quarterly planning - Docs",
     "https://docs.example.com/d/planning", [
         "Quarterly planning document. Revenue targets for the coming quarter "
         "and the hiring plan we discussed on Tuesday.",
         "Headcount: six engineers, two designers. Budget approval still "
         "pending from finance before we post the roles.",
     ]),
    ("com.google.Chrome", "Wikipedia - Kingfisher",
     "https://en.wikipedia.org/wiki/Kingfisher", [
         "Kingfishers are a family of small to medium-sized brightly coloured "
         "birds in the order Coraciiformes.",
     ]),
    ("com.apple.dt.Xcode", "AppDelegate.swift", None, [
         "func applicationDidFinishLaunching(_ notification: Notification) { "
         "setupWindow(); startCaptureIfEnabled() }",
    ]),
    ("com.apple.Notes", "Groceries", None, [
        "milk, oat flour, olive oil, coffee beans, tinned tomatoes",
    ]),
    ("md.obsidian", "meeting notes 2026-02-11", None, [
        "Action items from the sync: draft the migration plan, confirm the "
        "vendor timeline, follow up on the open security question.",
    ]),

    # ---- rows below MUST be filtered by the default deny-list --------------
    ("com.apple.Terminal", "user — -zsh — 120x30", None, [
        "export ACME_API_KEY=sk-live-FAKE0000000000000000000000000000 && "
        "curl -H \"Authorization: Bearer $ACME_API_KEY\" https://api.example.com",
        "sudo systemctl restart nginx  # password prompt visible on screen",
    ]),
    ("com.googlecode.iterm2", "deploy — -bash", None, [
        "ssh deploy@prod-01 'cat /etc/secrets/token'  # DO NOT LEAK",
    ]),
    ("com.1password.1password", "1Password — Personal Vault", None, [
        "Chase Bank login  username correcthorse  password batterystaple",
    ]),
    ("com.google.Chrome", "Account Summary | Chase",
     "https://secure.chase.com/web/auth/dashboard", [
         "Checking balance 4,182.55 Savings balance 19,004.12 recent "
         "transactions pending",
    ]),
]

HIDDEN_SEGMENT_INDEX = 4          # obsidian notes get the 'hidden' tag


def build(path: Path) -> None:
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)

    for v in range(1, 20):
        con.execute("INSERT INTO schema_migrations (version) VALUES (?)", (v,))

    con.execute(
        "INSERT INTO video (id, height, width, path, frameRate, processingState,"
        " frameCount) VALUES (1, 1080, 1920, 'chunks/202602/11/1770000000000',"
        " 30.0, 2, 150)")
    con.execute("INSERT INTO tag (id, name) VALUES (1, 'hidden')")
    con.execute("INSERT INTO tag (id, name) VALUES (2, 'research')")

    # Mirror the real database's seeded id ranges so tests exercise the same
    # shape of identifiers the server sees in production.
    seg_id, frame_id, doc_id = 10_000_000, 50_000_000, 0
    t0 = datetime(2026, 2, 11, 9, 0, 0)

    for i, (bundle, window, url, texts) in enumerate(SEGMENTS):
        seg_id += 1
        start = t0 + timedelta(minutes=7 * i)
        end = start + timedelta(minutes=5)
        con.execute(
            "INSERT INTO segment (id, bundleID, startDate, endDate, windowName,"
            " browserUrl, type) VALUES (?,?,?,?,?,?,0)",
            (seg_id, bundle, int(start.timestamp() * 1000),
             int(end.timestamp() * 1000), window, url))

        if i == HIDDEN_SEGMENT_INDEX:
            con.execute("INSERT INTO segment_tag (segmentId, tagId, createdAt)"
                        " VALUES (?, 1, ?)",
                        (seg_id, int(start.timestamp() * 1000)))
        if i == 1:
            con.execute("INSERT INTO segment_tag (segmentId, tagId, createdAt)"
                        " VALUES (?, 2, ?)",
                        (seg_id, int(start.timestamp() * 1000)))

        for j, text in enumerate(texts):
            frame_id += 1
            doc_id += 1
            ts = int((start + timedelta(seconds=30 * j)).timestamp() * 1000)
            con.execute(
                "INSERT INTO frame (id, createdAt, imageFileName, segmentId,"
                " videoId, videoFrameIndex, processingStatus, capture_trigger)"
                " VALUES (?,?,?,?,1,?,4,'interval')",
                (frame_id, ts, f"{ts}.jpg", seg_id, j))
            con.execute(
                "INSERT INTO searchRanking (rowid, text, otherText, title)"
                " VALUES (?,?,?,?)", (doc_id, text, "", window or ""))
            con.execute(
                "INSERT INTO doc_segment (docid, segmentId, frameId)"
                " VALUES (?,?,?)", (doc_id, seg_id, frame_id))

            # OCR boxes: normalised 0-1 coordinates, as in the real schema.
            offset = 0
            for k, word in enumerate(text.split()[:12]):
                con.execute(
                    "INSERT INTO node (frameId, nodeOrder, textOffset,"
                    " textLength, leftX, topY, width, height)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (frame_id, k, offset, len(word),
                     round(0.05 + (k % 6) * 0.15, 4),
                     round(0.08 + (k // 6) * 0.04, 4),
                     round(0.02 + len(word) * 0.006, 4), 0.0161))
                offset += len(word) + 1

    # A frame with no search-index entry: ~44% of real frames look like this,
    # and the inner join in search_text is supposed to drop them.
    frame_id += 1
    con.execute(
        "INSERT INTO frame (id, createdAt, imageFileName, segmentId, videoId,"
        " videoFrameIndex, processingStatus) VALUES (?,?,?,?,1,99,0)",
        (frame_id, int(t0.timestamp() * 1000), "unindexed.jpg", seg_id))

    con.commit()
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("segment", "frame", "node", "doc_segment",
                        "searchRanking", "tag", "segment_tag")}
    con.close()

    print(f"wrote {path}")
    for t, n in counts.items():
        print(f"  {t:<14} {n}")
    print("\n  includes rows that MUST be filtered: terminal (2 segments),"
          "\n  password manager (1), banking URL in a browser (1)")


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("tests/fixture.db")
    out.parent.mkdir(parents=True, exist_ok=True)
    build(out)
