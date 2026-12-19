#!/usr/bin/env python3
"""Export a Shapez 2 building-catalog snapshot from the live bridge into knowledge/catalog/.

Usage:
  python tools/export_catalog.py                 # uses http://127.0.0.1:8765, writes ../knowledge/catalog
  python tools/export_catalog.py --bridge-url http://127.0.0.1:8765 --out ../knowledge/catalog

The snapshot is gen-2 only (knowledge/): game version, mod version, every building group
and definition id the current session knows about, plus the mod-side SHA-256 index entry.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

SCHEMA = "shapez2-catalog/v1"


def rpc(bridge_url: str, action: str, params: Optional[Dict[str, Any]] = None, timeout: float = 20.0) -> Dict[str, Any]:
    url = bridge_url.rstrip("/") + "/api/rpc"
    body = json.dumps({"action": action, "params": params or {}}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "error": {"code": "BRIDGE_DOWN", "message": str(exc)}}


def build_snapshot(catalog: Dict[str, Any], ping: Optional[Dict[str, Any]] = None, state: Optional[Dict[str, Any]] = None,
                   generated_at: Optional[str] = None) -> Dict[str, Any]:
    """Pure transform: catalog/ping/state RPC results -> snapshot dict."""
    groups: List[Dict[str, Any]] = []
    definition_count = 0
    for g in catalog.get("groups", []):
        defs = [{"id": d.get("id"), "configurable": bool(d.get("configurable"))} for d in g.get("definitions", [])]
        definition_count += len(defs)
        groups.append({"group": g.get("group"), "player_buildable": bool(g.get("player_buildable")), "definitions": defs})

    snapshot: Dict[str, Any] = {
        "schema": SCHEMA,
        "generated_at": generated_at or _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "source": {"bridge_action": "catalog"},
        "game_version": None,
        "mod_version": (ping or {}).get("mod_version"),
        "counts": {"groups": len(groups), "definitions": definition_count},
        "groups": groups,
    }
    if state:
        snapshot["game_version"] = state.get("game_version")
        snapshot["session"] = {
            "counts": state.get("counts"),
            "max_building_layer": state.get("max_building_layer"),
            "islands": state.get("islands"),
        }
    return snapshot


def render_markdown(snapshot: Dict[str, Any]) -> str:
    lines = [
        "# Shapez 2 Building Catalog",
        "",
        f"- schema: `{snapshot.get('schema')}`",
        f"- generated_at: `{snapshot.get('generated_at')}`",
        f"- game_version: `{snapshot.get('game_version')}`",
        f"- mod_version: `{snapshot.get('mod_version')}`",
        f"- groups: {snapshot.get('counts', {}).get('groups')} / definitions: {snapshot.get('counts', {}).get('definitions')}",
        "",
        "| group | buildable | definitions |",
        "| --- | --- | --- |",
    ]
    for g in snapshot.get("groups", []):
        defs = ", ".join(f"`{d['id']}`" + ("" if d.get("configurable") else "") for d in g.get("definitions", []))
        lines.append(f"| `{g['group']}` | {'yes' if g.get('player_buildable') else 'no'} | {defs} |")
    lines.append("")
    return "\n".join(lines)


def write_snapshot(out_dir: str, snapshot: Dict[str, Any]) -> Dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    buildings_json = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    buildings_md = render_markdown(snapshot)
    paths = {
        "buildings.json": os.path.join(out_dir, "buildings.json"),
        "buildings.md": os.path.join(out_dir, "buildings.md"),
        "index.json": os.path.join(out_dir, "index.json"),
    }
    with open(paths["buildings.json"], "w", encoding="utf-8", newline="\n") as fh:
        fh.write(buildings_json)
    with open(paths["buildings.md"], "w", encoding="utf-8", newline="\n") as fh:
        fh.write(buildings_md)
    index = {
        "schema": SCHEMA,
        "generated_at": snapshot.get("generated_at"),
        "files": {
            "buildings.json": {"sha256": hashlib.sha256(buildings_json.encode("utf-8")).hexdigest()},
            "buildings.md": {"sha256": hashlib.sha256(buildings_md.encode("utf-8")).hexdigest()},
        },
    }
    with open(paths["index.json"], "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(index, ensure_ascii=False, indent=2) + "\n")
    return paths


def main(argv: Optional[List[str]] = None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(description="Export Shapez 2 building catalog snapshot from the live bridge.")
    parser.add_argument("--bridge-url", default=os.environ.get("SHAPEZ2_BRIDGE_URL", "http://127.0.0.1:8765"))
    parser.add_argument("--out", default=os.path.join(here, "..", "knowledge", "catalog"))
    args = parser.parse_args(argv)

    catalog = rpc(args.bridge_url, "catalog")
    if not catalog.get("ok"):
        print("catalog failed:", json.dumps(catalog.get("error"), ensure_ascii=False), file=sys.stderr)
        return 1
    ping = rpc(args.bridge_url, "ping")
    state = rpc(args.bridge_url, "state", {"include_buildings": False, "include_islands": True})
    snapshot = build_snapshot(
        catalog["result"],
        ping.get("result") if ping.get("ok") else None,
        state.get("result") if state.get("ok") else None,
    )
    paths = write_snapshot(os.path.abspath(args.out), snapshot)
    print("exported", snapshot["counts"]["groups"], "groups /", snapshot["counts"]["definitions"], "definitions")
    for name, path in paths.items():
        print(" -", name, "->", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
