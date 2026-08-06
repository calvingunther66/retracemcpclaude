#!/usr/bin/env bash
# install.sh — set up retrace-mcp and register it with Claude.
#
# Run from the repository root:
#     bash install.sh
#
# Installs systemwide (claude mcp --scope user), so the server is available in
# every Claude session on this machine. No flags needed.
#
# Never writes to the Retrace directory. Never needs sudo.

set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PY_VERSION="${RETRACE_PY:-3.12}"
SERVER_NAME="${RETRACE_MCP_NAME:-retrace}"

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

echo "retrace-mcp installer"
echo "repo : $ROOT"
echo "scope: systemwide (--scope user)"

# ------------------------------------------------------------------ 0. checks
step "0. Prerequisites"
command -v uv >/dev/null || die "uv is not installed.
  Install it with:  curl -LsSf https://astral.sh/uv/install.sh | sh"
echo "  uv      $(uv --version)"
command -v claude >/dev/null \
  && echo "  claude  $(claude --version 2>/dev/null || echo present)" \
  || echo "  claude  NOT FOUND — will build and test, but skip registration"

DB="$HOME/Library/Application Support/Retrace/retrace.db"
if [ -f "$DB" ]; then
  echo "  Retrace database found"
else
  echo "  Retrace database NOT found at the default path."
  echo "  Build and tests will still run against the synthetic fixture."
fi

# ------------------------------------------------------------------ 1. config
step "1. Configuration"
if [ -f retrace_mcp.toml ]; then
  echo "  retrace_mcp.toml already exists — leaving it alone."
else
  cp retrace_mcp.example.toml retrace_mcp.toml
  echo "  created retrace_mcp.toml from the example."
fi
echo
echo "  Excluded by default: terminals, password managers, banking."
echo "  Review before connecting anything:  $ROOT/retrace_mcp.toml"

# ------------------------------------------------------------- 2. environment
step "2. Build environment (Python $PY_VERSION via uv)"
# --clear makes re-running safe, and replaces a .venv copied from another
# machine whose interpreter symlinks do not resolve here.
uv venv --clear --python "$PY_VERSION" || die "uv venv failed"
uv pip install -e . pytest || die "install failed"
.venv/bin/python - <<'PY'
import sqlite3, sys, importlib.metadata as md
c = sqlite3.connect(":memory:")
fts5 = c.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]
print(f"  python {sys.version.split()[0]} | sqlite {sqlite3.sqlite_version} "
      f"| FTS5 {fts5} | mcp {md.version('mcp')}")
if not fts5:
    sys.exit("  FTS5 missing — search_text cannot work. Try a different Python.")
PY
[ $? -eq 0 ] || die "runtime check failed"

# ----------------------------------------------------------------- 3. schema
if [ -f "$DB" ]; then
  step "3. Verify your database matches what the server expects"
  .venv/bin/python tools/verify_schema.py || {
    echo
    echo "  Schema check failed. Your Retrace version may differ from the one"
    echo "  this was built against (0.8.7). Please open an issue with the"
    echo "  output above. Not registering the server."
    exit 1
  }
else
  step "3. Schema check skipped (no Retrace database)"
fi

# ------------------------------------------------------------------ 4. tests
step "4. Test suite (synthetic fixture — never touches live data)"
.venv/bin/python -m pytest tests/test_tools.py -q || die "tests failed"

if [ -f "$DB" ]; then
  step "5. Live-database tests (run Retrace now for a meaningful result)"
  .venv/bin/python -m pytest tests/test_live.py -q 2>&1 | tail -25
fi

# --------------------------------------------------------------- 6. register
if command -v claude >/dev/null; then
  step "6. Register with Claude"
  claude mcp remove "$SERVER_NAME" 2>/dev/null \
    && echo "  (replaced existing '$SERVER_NAME' registration)"
  claude mcp add --scope user "$SERVER_NAME" -- \
    "$ROOT/.venv/bin/python" -m retrace_mcp.server || die "registration failed"
  echo
  claude mcp list
else
  step "6. Registration skipped (claude CLI not found)"
  echo "  Register later with:"
  echo "    claude mcp add --scope user $SERVER_NAME -- $ROOT/.venv/bin/python -m retrace_mcp.server"
fi

step "Done"
cat <<EOF
  Config  : $ROOT/retrace_mcp.toml
  Disable : claude mcp remove $SERVER_NAME

  Before you use it, please read SECURITY.md — in particular the section on
  prompt injection, which the deny-list does not protect against.
EOF
