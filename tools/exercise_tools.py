"""Exercise all six tools over real MCP stdio against the LIVE database.

Speaks raw JSON-RPC to the server subprocess — no SDK client in the loop — so
what you see is what an actual MCP client would receive.

    .venv/bin/python tools/exercise_tools.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "bin" / "python"


class Client:
    def __init__(self) -> None:
        self.p = subprocess.Popen(
            [str(PY), "-m", "retrace_mcp.server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, cwd=str(ROOT), env=dict(os.environ),
        )
        self.id = 0

    def _send(self, obj: dict) -> None:
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()

    def _recv(self) -> dict:
        while True:
            line = self.p.stdout.readline()
            if not line:
                sys.stderr.write("server died:\n" + self.p.stderr.read()[:4000])
                sys.exit(1)
            line = line.strip()
            if line.startswith("{"):
                return json.loads(line)

    def call(self, method: str, params: dict | None = None) -> dict:
        self.id += 1
        self._send({"jsonrpc": "2.0", "id": self.id, "method": method,
                    "params": params or {}})
        return self._recv()

    def notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    def tool(self, name: str, args: dict) -> tuple[dict, float]:
        t0 = time.perf_counter()
        r = self.call("tools/call", {"name": name, "arguments": args})
        dt = time.perf_counter() - t0
        res = r.get("result", {})
        if res.get("structuredContent") is not None:
            return res["structuredContent"], dt
        if res.get("content"):
            return json.loads(res["content"][0]["text"]), dt
        return r, dt

    def close(self) -> None:
        try:
            self.p.stdin.close()
            self.p.terminate()
        except Exception:
            pass


def rule(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def main() -> None:
    c = Client()
    init = c.call("initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "exercise", "version": "0"}})
    si = init["result"]["serverInfo"]
    c.notify("notifications/initialized")

    rule("HANDSHAKE")
    print(f"  server      : {si['name']} v{si.get('version')}")
    print(f"  protocol    : {init['result']['protocolVersion']}")

    tools = c.call("tools/list")["result"]["tools"]
    print(f"  tools listed: {len(tools)}")
    for t in tools:
        a = t.get("annotations") or {}
        print(f"    - {t['name']:<17} readOnly={a.get('readOnlyHint')}")

    today = datetime.now().strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")

    # ---------------------------------------------------------------- tool 1
    rule("1. search_text(query='the', limit=3)")
    r, dt = c.tool("search_text", {"query": "the", "limit": 3})
    print(f"  {dt*1000:.0f}ms  count={r.get('count')}")
    for h in r.get("results", []):
        print(f"    {h['timestamp']}  {h['app']:<16} rank={h['rank']}")
        print(f"      {h['snippet'][:96]}")

    rule("1b. search_text with date range + bundle filter")
    r, dt = c.tool("search_text", {
        "query": "the", "start": today, "end": tomorrow,
        "bundle_ids": ["com.google.Chrome"], "limit": 2})
    print(f"  {dt*1000:.0f}ms  count={r.get('count')}  "
          f"(all Chrome: {all(h['bundle_id']=='com.google.Chrome' for h in r.get('results',[]))})")
    for h in r.get("results", []):
        print(f"    {h['timestamp']}  {str(h['window_name'])[:50]}")

    rule("1c. search_text limit clamping (asked 9999)")
    r, _ = c.tool("search_text", {"query": "the", "limit": 9999})
    print(f"  limit echoed back: {r.get('limit')}  (expect 100)")

    rule("1d. search_text with invalid FTS5 syntax")
    r, _ = c.tool("search_text", {"query": 'bad "unbalanced AND'})
    print(f"  {str(r.get('error'))[:150]}")

    # ---------------------------------------------------------------- tool 2
    rule("2. list_segments(limit=5)")
    r, dt = c.tool("list_segments", {"limit": 5})
    print(f"  {dt*1000:.0f}ms  count={r.get('count')}")
    for s in r.get("segments", []):
        print(f"    {s['start']}  {s['duration']:>8}  {s['app']:<16} "
              f"{str(s['window_name'])[:40]}")

    rule("2b. list_segments with a bad date")
    r, _ = c.tool("list_segments", {"start": "yesterday"})
    print(f"  {str(r.get('error'))[:150]}")

    # ---------------------------------------------------------------- tool 3
    first = None
    hits, _ = c.tool("search_text", {"query": "the", "limit": 1})
    if hits.get("results"):
        first = hits["results"][0]["frame_id"]
    rule(f"3. get_frame(frame_id={first}, limit=4)")
    if first:
        r, dt = c.tool("get_frame", {"frame_id": first, "limit": 4})
        print(f"  {dt*1000:.0f}ms")
        print(f"    timestamp : {r.get('timestamp')}")
        print(f"    app       : {r.get('segment',{}).get('app')}")
        print(f"    window    : {r.get('segment',{}).get('window_name')}")
        print(f"    video     : id={r.get('video',{}).get('video_id')} "
              f"frame={r.get('video',{}).get('video_frame_index')}")
        print(f"    OCR boxes : {r.get('ocr_nodes_returned')} of {r.get('ocr_nodes_total')}")
        for n in r.get("ocr_nodes", [])[:4]:
            print(f"      off={n['textOffset']:<5} len={n['textLength']:<4} "
                  f"x={n['leftX']:.4f} y={n['topY']:.4f} "
                  f"w={n['width']:.4f} h={n['height']:.4f}   (0-1 normalised)")

    rule("3b. get_frame with a nonexistent id")
    r, _ = c.tool("get_frame", {"frame_id": 999999999})
    print(f"  {str(r.get('error'))[:150]}")

    # ---------------------------------------------------------------- tool 4
    rule(f"4. app_usage('{today}' -> '{tomorrow}')")
    r, dt = c.tool("app_usage", {"start": today, "end": tomorrow, "limit": 10})
    print(f"  {dt*1000:.0f}ms  total={r.get('total')}  apps={r.get('count')}")
    for a in r.get("apps", []):
        print(f"    {a['duration']:>10}  {a['share_pct']:>5}%  {a['app']:<18} "
              f"({a['segments']} segments)")

    # ------------------------------------------------------------- tools 5,6
    rule("5. list_tags()")
    r, dt = c.tool("list_tags", {})
    print(f"  {dt*1000:.0f}ms  count={r.get('count')}")
    for t in r.get("tags", []):
        print(f"    {t['name']!r}: {t['segment_count']} segments")

    rule("6. segments_by_tag('hidden')")
    r, dt = c.tool("segments_by_tag", {"tag": "hidden"})
    print(f"  {dt*1000:.0f}ms  count={r.get('count')}")
    for s in r.get("segments", [])[:5]:
        print(f"    {s['start']}  {s['app']}")

    # ------------------------------------------------------------- deny-list
    rule("PRIVACY: deny-list is live")
    import tomllib
    cfg = tomllib.loads((ROOT / "retrace_mcp.toml").read_text())
    pv = cfg.get("privacy", {})
    print(f"  excluded bundles        : {len(pv.get('exclude_bundles', []))}")
    print(f"  excluded URL patterns   : {len(pv.get('exclude_url_patterns', []))}")
    print(f"  excluded window patterns: {len(pv.get('exclude_window_patterns', []))}")
    seen = set()
    r, _ = c.tool("list_segments", {"limit": 100})
    for s in r.get("segments", []):
        seen.add(s["bundle_id"])
    leaked = seen & set(pv.get("exclude_bundles", []))
    print(f"  distinct bundles visible: {len(seen)}")
    print(f"  excluded bundles leaked : {len(leaked)} {sorted(leaked) if leaked else ''}")
    assert not leaked, "DENY-LIST LEAK"

    c.close()
    rule("DONE — all six tools exercised over stdio against the live database")


if __name__ == "__main__":
    main()
