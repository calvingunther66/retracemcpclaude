#!/usr/bin/env bash
# snapshot.sh — take a consistent, read-only snapshot of retrace.db plus the
# static side-files Claude needs, into the Cowork outputs folder.
#
# Safety properties:
#   * source opened  file:<path>?mode=ro   (never immutable=1)
#   * PRAGMA query_only = ON on the source connection
#   * uses SQLite's backup API, which takes a proper read lock and produces a
#     transactionally consistent copy even while the daemon is writing.
#     A plain `cp` of a live WAL database does NOT give you this.
#   * writes NOTHING into the Retrace directory
#
# Usage:  bash snapshot.sh
#
# PRIVACY: the resulting .db is a full plaintext copy of your screen OCR,
# audio transcripts, calendar events and URLs. Delete it when the build is
# done:  rm outputs/retrace-snapshot.db

set -uo pipefail

DB="$HOME/Library/Application Support/Retrace/retrace.db"
ROOT="$(dirname "$DB")"
OUT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SNAP="$OUT/retrace-snapshot.db"
LOG="$OUT/snapshot-log.txt"

exec > >(tee "$LOG") 2>&1

echo "=== Retrace snapshot ==="
echo "date:   $(date '+%Y-%m-%dT%H:%M:%S %Z')"
echo "source: $DB"
echo "dest:   $SNAP"
echo

[ -f "$DB" ] || { echo "FATAL: source DB not found."; exit 1; }
rm -f "$SNAP"

# ---------------------------------------------------------------- 1. snapshot
RETRACE_DB="$DB" SNAP_PATH="$SNAP" python3 - <<'PYEOF'
import os, sqlite3, sys, time
from urllib.request import pathname2url

src_path, dst_path = os.environ["RETRACE_DB"], os.environ["SNAP_PATH"]
uri = "file:" + pathname2url(src_path) + "?mode=ro"     # never immutable=1

t0 = time.time()
src = sqlite3.connect(uri, uri=True, timeout=15.0)
src.execute("PRAGMA query_only = ON")
src.execute("PRAGMA busy_timeout = 15000")

dst = sqlite3.connect(dst_path)

pages_done = [0]
def progress(status, remaining, total):
    pages_done[0] = total - remaining
    if total:
        print(f"\r  copying: {100*(total-remaining)//total:3d}%  "
              f"({total-remaining}/{total} pages)", end="", flush=True)

try:
    # sleep=0.25 yields between batches so we never starve the capture daemon
    src.backup(dst, pages=256, progress=progress, sleep=0.25)
    print()
except sqlite3.Error as e:
    print("\nFATAL: backup failed:", type(e).__name__, e)
    sys.exit(1)

dst.close(); src.close()
print(f"  done in {time.time()-t0:.1f}s")

# ---- verify the copy is sane and self-consistent ---------------------------
v = sqlite3.connect("file:" + pathname2url(dst_path) + "?mode=ro", uri=True)
print("  snapshot integrity_check:", v.execute("PRAGMA integrity_check").fetchone()[0])
print("  snapshot foreign_key_check:",
      "clean" if not v.execute("PRAGMA foreign_key_check").fetchall() else "ISSUES")
for t in ("frame","segment","node","doc_segment"):
    print(f"    {t}: {v.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]} rows")
print("  searchRanking usable:",
      v.execute("SELECT COUNT(*) FROM searchRanking WHERE searchRanking MATCH 'the'").fetchone()[0],
      "rows match 'the'")
v.close()
PYEOF

echo
echo "=== 2. static side-files ==="
for f in app_names.json app_icon_colors.json; do
  if [ -f "$ROOT/$f" ]; then cp "$ROOT/$f" "$OUT/$f" && echo "  copied $f"; fi
done

echo
echo "=== 3. Retrace's own exclusion settings (Phase 3 seed) ==="
{
  for d in io.retrace.app com.retrace.app retrace io.retrace; do
    if defaults read "$d" >/dev/null 2>&1; then
      echo "--- defaults domain: $d ---"
      defaults read "$d" 2>/dev/null
    fi
  done
  echo "--- preference files on disk ---"
  ls -la "$HOME/Library/Preferences/"*etrace* 2>/dev/null
  echo "--- non-DB config in the storage root ---"
  ls -la "$ROOT"/*.json "$ROOT"/*.plist 2>/dev/null
} > "$OUT/retrace-defaults.txt" 2>&1
echo "  wrote retrace-defaults.txt ($(wc -l < "$OUT/retrace-defaults.txt" | tr -d ' ') lines)"
grep -icE 'exclud|ignor|denylist|blocklist|private' "$OUT/retrace-defaults.txt" \
  | xargs -I{} echo "  exclusion-related keys found: {}"

echo
echo "=== 4. keychain probe (metadata only, will NOT prompt) ==="
for s in io.retrace.app Retrace retrace; do
  echo "  service=$s -> $(security find-generic-password -s "$s" 2>&1 | head -1)"
done

echo
echo "=== 5. verify the chunks/ layout claim ==="
echo "  tree (2 levels):"
find "$ROOT/chunks" -maxdepth 2 -type d 2>/dev/null | head -10 | sed 's/^/    /'
SAMPLE="$(find "$ROOT/chunks" -type f -not -name '.*' 2>/dev/null | head -1)"
if [ -n "$SAMPLE" ]; then
  echo "  sample: ${SAMPLE#$ROOT/}"
  echo "  basename: $(basename "$SAMPLE")  (expect 13-digit epoch-ms, no extension)"
  echo "  file(1): $(file -b "$SAMPLE")"
  echo "  ftyp box: $(xxd -s 4 -l 12 "$SAMPLE" | cut -d' ' -f7-)"
else
  echo "  no chunk files found yet"
fi

echo
echo "=== done ==="
echo "Snapshot: $SNAP  ($(du -h "$SNAP" 2>/dev/null | cut -f1))"
echo "Nothing was written to the Retrace directory."
echo
echo "When the build is finished, delete the copy:"
echo "  rm \"$SNAP\""
