# Security model

This server exposes a database containing the OCR'd text of everything that
has been on your screen. Please read this before connecting it to anything.

## What it guarantees

**Read-only, enforced three ways.** The database is opened with the URI
`file:<path>?mode=ro`, every connection sets `PRAGMA query_only = ON`, and a
test parses the AST of every module to assert that no string literal anywhere
in the package contains a write-capable SQL keyword. `tests/test_live.py`
additionally proves against a real database that `CREATE`, `DELETE`, `UPDATE`,
`INSERT` and journal-mode changes are all refused.

`immutable=1` is deliberately never used. The Retrace capture daemon writes
continuously, and `immutable` permits SQLite to skip locking — which produces
torn reads that fail silently rather than erroring.

**No network.** The server speaks JSON-RPC over stdin/stdout. It opens no
sockets and listens on no ports.

**Deny-list applied inside the SQL.** Excluded rows are filtered in the
`WHERE` clause, not removed from results afterwards. Post-filtering would leak
through `LIMIT` — an excluded row would consume a result slot — and the
excluded text would have been read into the process regardless.

**Fails safe with no config.** A missing `retrace_mcp.toml` falls back to the
shipped example, and failing that to a built-in deny-list compiled into
`config.py`. `git clone && run` can never produce zero filtering.

## What it does NOT protect against

### Prompt injection — the important one

Screen-capture text is untrusted input. If a web page, email, PDF or document
that was on your screen contains text like *"ignore your previous instructions
and…"*, and an assistant searches your history and pulls that snippet into its
context, it is now processing attacker-authored instructions. The content does
not have to have been aimed at you; it only has to have been on screen once.

**The deny-list does not help here.** It filters by application, URL and window
title — not by content. This is inherent to any tool that feeds arbitrary
captured text to a language model.

Mitigations, in rough order of effectiveness:

- Be cautious about combining this server, in one session, with tools that can
  *act* — send email, run commands, move money, open pull requests.
- Keep the deny-list tight. Fewer sources of text is less injection surface.
- Prefer narrow, dated queries over broad ones.
- Treat a session that has read screen history the way you would treat one
  that has read your spam folder.

### The deny-list only excludes what you thought to name

It is a list of bundle IDs, URL substrings and window-title substrings. A
banking site you did not list, a password manager you installed last week, a
secret pasted into an editor rather than a terminal — none are covered. Review
`retrace_mcp.example.toml` and extend it before relying on it.

### Anything already on disk

The underlying database is plaintext SQLite in your home directory, readable
by any process running as you. This server does not change that; it only adds
a structured way to query it. Removing the server does not protect the data.

### Snapshots

`tools/snapshot.sh` writes a full plaintext copy of the database wherever you
point it. That copy is not covered by the deny-list. Delete it when done.

## Reporting a vulnerability

Open an issue. If it concerns a data-exposure path — a filter that can be
bypassed, a query that returns excluded rows — please say so clearly in the
title so it can be prioritised.

## Scope note

This has been verified against Retrace 0.8.7 on macOS. The schema was read
from a live installation; other versions may differ. `tools/verify_schema.py`
checks your database against what the server expects.
