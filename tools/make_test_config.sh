#!/usr/bin/env bash
# Generate test_config.toml from retrace_mcp.toml, pointed at a snapshot copy.
# Usage: bash tools/make_test_config.sh /path/to/retrace-snapshot.db
set -euo pipefail
SNAP="${1:?usage: make_test_config.sh <snapshot.db>}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
sed "s|^path = .*|path = \"$SNAP\"|" "$ROOT/retrace_mcp.toml" > "$ROOT/test_config.toml"
echo "wrote $ROOT/test_config.toml -> $SNAP"
echo "run:  RETRACE_MCP_CONFIG=$ROOT/test_config.toml .venv/bin/python -m pytest tests/test_tools.py -q"
