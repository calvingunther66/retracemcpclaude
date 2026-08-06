"""Test bootstrap.

Builds a synthetic fixture database and points the server at it before the
server module is imported (it reads config at import time). Set
RETRACE_MCP_CONFIG yourself to run the suite against a snapshot instead.

Nothing here ever touches a live Retrace database.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

FIXTURE_DB = ROOT / "tests" / "fixture.db"
FIXTURE_CFG = ROOT / "tests" / "fixture_config.toml"

# Deny-list used by the fixture suite. Deliberately mirrors the shipped
# defaults for the categories the fixture seeds sensitive rows into.
FIXTURE_CONFIG = """
[database]
path = "{db}"

[privacy]
exclude_bundles = [
  "com.apple.Terminal",
  "com.googlecode.iterm2",
  "com.1password.1password",
]
exclude_url_patterns = ["chase.com"]
exclude_window_patterns = ["1Password", "— -zsh"]
exclude_hidden_segments = true
skip_redacted = true
"""


def pytest_configure(config):
    if os.environ.get("RETRACE_MCP_CONFIG"):
        return                      # caller supplied their own config

    from make_fixture import build

    build(FIXTURE_DB)
    FIXTURE_CFG.write_text(FIXTURE_CONFIG.format(db=FIXTURE_DB))
    os.environ["RETRACE_MCP_CONFIG"] = str(FIXTURE_CFG)
