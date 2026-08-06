# Contributing

Experiments and refinements welcome. A few things specific to this project.

## Never commit capture data

The single rule that matters. This project reads a database containing the
OCR'd text of everything that was on someone's screen. Do not commit:

- any `.db` / `.sqlite` file, or `-wal` / `-shm` / `-journal` sidecars
- snapshots, install logs, `app_names.json`
- test output, issue reports or screenshots containing real captured text

`.gitignore` covers the known cases and CI has a job that fails the build if a
database or capture log becomes tracked. Neither is a substitute for looking
at your diff.

When reporting a bug, **redact snippets**. `search_text` output contains
whatever was on your screen. Prefer the synthetic fixture to reproduce.

## Setup

```bash
uv venv --python 3.12
uv pip install -e . pytest
python -m pytest tests/test_tools.py -q
```

`tests/conftest.py` builds a synthetic database automatically — you do not
need Retrace installed, or even a Mac, to work on this.

## Tests

| Suite | Needs | Purpose |
|---|---|---|
| `tests/test_tools.py` | nothing | Behaviour, deny-list, read-only guarantees. Runs in CI. |
| `tests/test_live.py` | a real database, Retrace capturing | Concurrency, torn reads, WAL, write refusal. Cannot run in CI. |

To run the suite against a snapshot of a real database instead of the fixture:

```bash
bash tools/snapshot.sh                       # consistent copy, read-only
bash tools/make_test_config.sh /path/to/snapshot.db
RETRACE_MCP_CONFIG=$PWD/test_config.toml python -m pytest tests/test_tools.py -q
```

Delete the snapshot afterwards. It is a full plaintext copy.

## Rules the code must keep

These are not style preferences; each one has a specific failure behind it.

1. **No write path.** Not a disabled one — none. `frame` and `segment` carry
   `ON DELETE CASCADE`, so a stray `DELETE` cascades into `node` and `event`.
   A test parses the AST to enforce this.
2. **`mode=ro`, never `immutable=1`.** The capture daemon writes continuously;
   `immutable` lets SQLite skip locking, producing silent torn reads.
3. **`PRAGMA query_only = ON`** on every connection, alongside `mode=ro`.
4. **Fresh connection per call, no transaction held across calls.** A
   long-lived read transaction blocks the WAL checkpointer and the WAL grows
   without bound. This is why `isolation_level=None` is set.
5. **`busy_timeout` ≥ 5000 ms with retry.** FTS5 index writes hold locks
   during capture.
6. **Never query `processing_queue`.** It is the hot live OCR queue.
7. **Deny-list filters inside the SQL, never after.** Post-filtering leaks
   through `LIMIT` and means excluded text was read into the process anyway.

## Adding a tool

Any new tool must apply `CFG.privacy_sql()` inside its query and clamp `limit`
via `clamp_limit()`. If it reads a table the current tools do not — `audio`,
`transcript_word`, `event`, `segment_comment` all exist in the schema and
contain more sensitive material than screen OCR — say so explicitly in the PR,
and add a config flag to disable it.

## Schema differences

Built against **Retrace 0.8.7, macOS**. If a tool breaks on your version, run
`python tools/verify_schema.py` and paste the output into the issue. It reports
column mismatches, index coverage, and whether the search join still works,
without printing any of your captured text.
