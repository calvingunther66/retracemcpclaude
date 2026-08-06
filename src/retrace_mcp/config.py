"""Configuration and the privacy deny-list.

The deny-list is compiled into a SQL fragment and applied *inside* every query,
never as a post-filter on results. Post-filtering leaks through LIMIT: an
excluded row would consume a slot and silently shrink the result set, and an
excluded row's text would still have been read into the process.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_DB = Path("~/Library/Application Support/Retrace/retrace.db").expanduser()
CONFIG_NAME = "retrace_mcp.toml"
EXAMPLE_NAME = "retrace_mcp.example.toml"

DEFAULT_LIMIT = 20
MAX_LIMIT = 100

# Fail-safe baseline.
#
# If no config file is found, these apply anyway. A missing config must never
# mean "no filtering" — that would make `git clone && run` expose a user's
# entire screen history, which is the exact failure this project exists to
# avoid. A config file replaces these; it does not merge with them.
BUILTIN_EXCLUDE_BUNDLES = [
    "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable",
    "com.mitchellh.ghostty", "io.alacritty", "net.kovidgoyal.kitty",
    "com.github.wez.wezterm", "co.zeit.hyper",
    "com.1password.1password", "com.1password.browser-helper",
    "com.agilebits.onepassword7", "com.bitwarden.desktop",
    "com.lastpass.LastPass", "com.dashlane.Dashlane",
    "org.keepassxc.keepassxc", "me.proton.pass.electron",
    "com.nordsecurity.nordpass", "com.apple.Passwords",
    "com.apple.keychainaccess",
]
BUILTIN_EXCLUDE_URL_PATTERNS = [
    "chase.com", "bankofamerica.com", "wellsfargo.com", "citi.com",
    "capitalone.com", "schwab.com", "fidelity.com", "vanguard.com",
    "coinbase.com", "paypal.com", "venmo.com",
    "1password.com", "bitwarden.com", "lastpass.com",
]
BUILTIN_EXCLUDE_WINDOW_PATTERNS = [
    "1Password", "Bitwarden", "KeePass", "Keychain Access",
    "— -zsh", "— -bash", "— fish",
]


@dataclass
class Config:
    db_path: Path = DEFAULT_DB
    exclude_bundles: list[str] = field(default_factory=list)
    exclude_url_patterns: list[str] = field(default_factory=list)
    exclude_window_patterns: list[str] = field(default_factory=list)
    exclude_hidden_segments: bool = True
    skip_redacted: bool = True
    config_path: Path | None = None

    # ---------------------------------------------------------------- loading
    @classmethod
    def load(cls, explicit: Path | None = None) -> "Config":
        env = os.environ.get("RETRACE_MCP_CONFIG")
        root = Path(__file__).resolve().parents[2]
        path = (explicit
                or (Path(env).expanduser() if env else None)
                or (root / CONFIG_NAME))
        if not path.exists() and (root / EXAMPLE_NAME).exists():
            path = root / EXAMPLE_NAME
        if not path.exists():
            # No config anywhere: fall back to the built-in deny-list rather
            # than running with no filtering at all.
            print(
                f"retrace-mcp: no {CONFIG_NAME} found; using built-in "
                f"exclusions ({len(BUILTIN_EXCLUDE_BUNDLES)} bundles, "
                f"{len(BUILTIN_EXCLUDE_URL_PATTERNS)} URL patterns). "
                f"Copy {EXAMPLE_NAME} to {CONFIG_NAME} to customise.",
                file=sys.stderr,
            )
            return cls(
                exclude_bundles=list(BUILTIN_EXCLUDE_BUNDLES),
                exclude_url_patterns=list(BUILTIN_EXCLUDE_URL_PATTERNS),
                exclude_window_patterns=list(BUILTIN_EXCLUDE_WINDOW_PATTERNS),
                config_path=None,
            )

        with path.open("rb") as fh:
            raw: dict[str, Any] = tomllib.load(fh)

        db = raw.get("database", {})
        pv = raw.get("privacy", {})
        return cls(
            db_path=Path(db.get("path", str(DEFAULT_DB))).expanduser(),
            exclude_bundles=list(pv.get("exclude_bundles", [])),
            exclude_url_patterns=list(pv.get("exclude_url_patterns", [])),
            exclude_window_patterns=list(pv.get("exclude_window_patterns", [])),
            exclude_hidden_segments=bool(pv.get("exclude_hidden_segments", True)),
            skip_redacted=bool(pv.get("skip_redacted", True)),
            config_path=path,
        )

    # ------------------------------------------------------------ app names
    def app_names(self) -> dict[str, str]:
        """bundleID -> display name, from app_names.json in the storage root."""
        f = self.db_path.parent / "app_names.json"
        try:
            data = json.loads(f.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    # --------------------------------------------------------- deny-list SQL
    def privacy_sql(self, seg: str = "s") -> tuple[str, list[Any]]:
        """Return (sql_fragment, params) to AND into any query joining segment.

        ``seg`` is the table alias for ``segment``.
        """
        parts: list[str] = []
        params: list[Any] = []

        if self.exclude_bundles:
            ph = ",".join("?" * len(self.exclude_bundles))
            parts.append(f"{seg}.bundleID NOT IN ({ph})")
            params.extend(self.exclude_bundles)

        # Bundle exclusion alone does not cover banking or webmail, which
        # happen inside a browser under an allowed bundleID. URL and window
        # patterns are what actually close that gap.
        for pat in self.exclude_url_patterns:
            parts.append(f"COALESCE({seg}.browserUrl, '') NOT LIKE ? ESCAPE '\\'")
            params.append(f"%{_esc(pat)}%")

        for pat in self.exclude_window_patterns:
            parts.append(f"COALESCE({seg}.windowName, '') NOT LIKE ? ESCAPE '\\'")
            params.append(f"%{_esc(pat)}%")

        if self.exclude_hidden_segments:
            # Retrace ships a 'hidden' tag; segments carrying it were hidden
            # deliberately in its UI, so honour that here too.
            parts.append(
                f"{seg}.id NOT IN (SELECT st.segmentId FROM segment_tag st "
                "JOIN tag t ON st.tagId = t.id WHERE t.name = 'hidden')"
            )

        if not parts:
            return "", []
        return " AND " + " AND ".join(parts), params

    def describe(self) -> dict[str, Any]:
        return {
            "config_path": str(self.config_path) if self.config_path else None,
            "db_path": str(self.db_path),
            "excluded_bundles": len(self.exclude_bundles),
            "excluded_url_patterns": len(self.exclude_url_patterns),
            "excluded_window_patterns": len(self.exclude_window_patterns),
            "exclude_hidden_segments": self.exclude_hidden_segments,
            "skip_redacted": self.skip_redacted,
        }


def _esc(s: str) -> str:
    """Escape LIKE wildcards so a pattern means what it looks like."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    return max(1, min(int(limit), MAX_LIMIT))
