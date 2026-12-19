#!/usr/bin/env python3
"""Shapez 2 AI MCP server (stdio, standard library only).

Bridges any MCP client (WorkBuddy / Cursor / Claude Desktop / ...) to the
in-game `Shapez2AIBridge` mod via its loopback HTTP RPC endpoint.

Environment variables:
  SHAPEZ2_BRIDGE_URL   default http://127.0.0.1:8765
  SHAPEZ2_AI_TIMEOUT   seconds per HTTP call, default 30

The server is a single file with zero third-party dependencies so it can be
launched with any Python >= 3.8.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

SERVER_NAME = "shapez2-ai"
SERVER_VERSION = "0.0.2"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
BRIDGE_URL = os.environ.get("SHAPEZ2_BRIDGE_URL", "http://127.0.0.1:8765").rstrip("/")
HTTP_TIMEOUT = float(os.environ.get("SHAPEZ2_AI_TIMEOUT", "30"))
CLIENT_LABEL = os.environ.get("SHAPEZ2_AI_CLIENT", "MCP Client")
HEARTBEAT_INTERVAL = 4.0  # seconds; bridge counts a client as connected for 12s after a heartbeat

BRIDGE_DOWN_HINT = (
    "Shapez 2 bridge is unreachable. Start Shapez 2, load a savegame, and make sure the "
    "Shapez2AIBridge mod is installed (run install_mod.ps1, then restart the game)."
)

# --------------------------------------------------------------------------- #
# Bridge transport
# --------------------------------------------------------------------------- #


def _rpc(action: str, params: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None) -> Dict[str, Any]:
    """Call one bridge RPC action. Always returns a dict; failures use {"ok": False, "error": {...}}."""
    url = BRIDGE_URL + "/api/rpc"
    body = json.dumps({"action": action, "params": params or {}}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout or HTTP_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
    except socket.timeout:
        return {"ok": False, "error": {"code": "TIMEOUT", "message": f"bridge did not answer within {timeout or HTTP_TIMEOUT}s"}}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        return {"ok": False, "error": {"code": "HTTP_ERROR", "message": f"HTTP {exc.code}: {detail or exc.reason}"}}
    except (urllib.error.URLError, ConnectionError, OSError) as exc:
        return {"ok": False, "error": {"code": "BRIDGE_DOWN", "message": f"{exc}", "hint": BRIDGE_DOWN_HINT}}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        return {"ok": False, "error": {"code": "BAD_RESPONSE", "message": f"invalid JSON from bridge: {exc}"}}
    if not isinstance(data, dict):
        return {"ok": False, "error": {"code": "BAD_RESPONSE", "message": "bridge returned a non-object JSON value"}}
    return data


def _health() -> Dict[str, Any]:
    url = BRIDGE_URL + "/api/health"
    try:
        with urllib.request.urlopen(url, timeout=min(HTTP_TIMEOUT, 5)) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else {"ok": False, "error": {"code": "BAD_RESPONSE", "message": "invalid health payload"}}
    except Exception as exc:  # noqa: BLE001 - status probe reports any failure as down
        return {"ok": False, "error": {"code": "BRIDGE_DOWN", "message": str(exc), "hint": BRIDGE_DOWN_HINT}}


def _send_heartbeat() -> Optional[Dict[str, Any]]:
    """Tell the in-game HUD that an MCP client is alive. Returns the heartbeat result or None."""
    response = _rpc("client_heartbeat", {"client": CLIENT_LABEL, "version": SERVER_VERSION}, timeout=3)
    return response.get("result") if response.get("ok") else None


def _heartbeat_loop(stop_event: threading.Event) -> None:
    """Keeps the in-game HUD's connection badge green while this stdio server process lives."""
    while not stop_event.wait(HEARTBEAT_INTERVAL):
        _send_heartbeat()


# --------------------------------------------------------------------------- #
# Tool definitions
# --------------------------------------------------------------------------- #


def _tool(name: str, description: str, properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
    }


TOOLS: List[Dict[str, Any]] = [
    _tool(
        "shapez2_status",
        "Check whether the Shapez 2 loopback bridge is up, whether a game session (savegame) is loaded, and read the "
        "in-game AI HUD state (ai_paused, client_connected, client name, tool call count, last action). "
        "Use this first if other tools report that the bridge is down, the game is not ready, or AI_PAUSED.",
        {},
    ),
    _tool(
        "set_ai_paused",
        "Pause or resume AI control, same toggle as the [暂停 AI]/[恢复 AI] button in the in-game HUD. While paused, "
        "write tools (place_buildings, delete_buildings, set_simulation_speed) are rejected with AI_PAUSED; read tools "
        "still work. paused=true pauses, paused=false resumes.",
        {
            "paused": {"type": "boolean", "description": "True to pause AI writes (HUD shows 恢复 AI), false to resume."},
        },
        ["paused"],
    ),
    _tool(
        "get_game_state",
        "Read a live snapshot of the running Shapez 2 session: pause/simulation speed, camera, counts, current research "
        "milestone and player-level goals with hub storage, island list and (optionally) all placed buildings. "
        "Building fields: definition (building definition id), x/y/z (global tile coordinates, z = building layer), "
        "rotation (0=East/NoRotate, 1=South/CW, 2=West/180, 3=North/CCW), island (island id).",
        {
            "include_buildings": {"type": "boolean", "description": "Include the buildings array (default true)."},
            "include_islands": {"type": "boolean", "description": "Include the islands array (default true)."},
            "max_buildings": {"type": "integer", "description": "Cap on returned buildings (default 500)."},
        },
    ),
    _tool(
        "get_goals",
        "Read goals and progression: current research milestone lines (shape code, required and stored amounts), "
        "hub stored shapes (shape code -> amount), player-level goals with next costs, unlocked research ids and "
        "linear upgrade levels.",
        {},
    ),
    _tool(
        "list_buildings",
        "List placed buildings, optionally filtered by a center tile (x, y) + radius, z layer, definition substring or island id. "
        "Returns total match count and up to `limit` buildings.",
        {
            "x": {"type": "integer", "description": "Center tile x for a Manhattan-ish box filter (requires y)."},
            "y": {"type": "integer", "description": "Center tile y for a box filter."},
            "z": {"type": "integer", "description": "Exact building layer z."},
            "radius": {"type": "integer", "description": "Half-size of the square filter around (x, y); default 0 = exact tile."},
            "definition": {"type": "string", "description": "Case-insensitive substring of the building definition id."},
            "island": {"type": "string", "description": "Exact island id."},
            "limit": {"type": "integer", "description": "Maximum returned items (default 500)."},
        },
    ),
    _tool(
        "inspect_tile",
        "Inspect one global tile coordinate: the building standing on it (if any), the island covering it, the island-local "
        "coordinates, whether the tile is part of the island and whether it is buildable/empty.",
        {
            "x": {"type": "integer", "description": "Global tile x."},
            "y": {"type": "integer", "description": "Global tile y."},
            "z": {"type": "integer", "description": "Building layer (default 0)."},
        },
        ["x", "y"],
    ),
    _tool(
        "get_building_catalog",
        "List every building definition known to the current game session (groups with group id, player_buildable flag, "
        "and the concrete definition ids that `place_buildings` accepts). Call this before placing a building type the first time.",
        {},
    ),
    _tool(
        "get_building_info",
        "Describe one building definition: its group, player_buildable flag, the relative tiles it occupies (footprint), "
        "size (width/height/layers) and every connector (x, y, z relative to the building origin, direction E/S/W/N, and "
        "kind item_in / item_out / fluid_in / fluid_out / signal_in / signal_out / *_junction). Use this to work out how a "
        "machine must be rotated and where belts/pipes must attach. `definition` accepts a definition id or a group id.",
        {
            "definition": {"type": "string", "description": "Building definition id or group id."},
        },
        ["definition"],
    ),
    _tool(
        "get_shape_legend",
        "Return the live shape-code legend of the running session: available shape part codes (with names and whether they "
        "accept a color) and color codes (with names), plus the player-obtainable color codes. Shape hashes such as "
        "'CrCr----' or 'RbRbRbRb:CrCrCrCr' use these codes: layers separated by ':', each layer is N pairs of "
        "shape-part + color ('--' = empty quadrant), quadrants ordered TR, BR, BL, TL.",
        {},
    ),
    _tool(
        "get_resources",
        "List shape-resource and fluid-resource patches on the map (deterministic map generation; missing superchunks are "
        "generated on demand around the scan center). Each patch returns kind, shape code or fluid name, size (chunk count), "
        "center chunk + center tile coordinates, tile/chunk bounds and the list of patch chunks (1 chunk = 20x20 tiles). "
        "Scan center defaults to the first island (the Hub) unless x/y (global CHUNK coordinates) are given; "
        "radius_superchunks 0..3 (default 1; one superchunk = 64x64 chunks) controls the scanned area. Results are sorted "
        "by distance from the center. Use it to find where to place extractors on resource patches.",
        {
            "x": {"type": "integer", "description": "Center global chunk x (with y). Defaults to the Hub chunk."},
            "y": {"type": "integer", "description": "Center global chunk y (with x)."},
            "radius_superchunks": {"type": "integer", "description": "Scan radius in superchunks, 0..3 (default 1)."},
            "limit": {"type": "integer", "description": "Max patches returned per kind (default 200)."},
        },
    ),
    _tool(
        "get_island_catalog",
        "List every island (platform) definition available in this game mode, grouped by island group: definition id, "
        "relative chunk cells the island occupies (footprint), footprint size 'WxH' in chunks, chunk count and chunk cost. "
        "Use the definition id with `place_islands` to place new platforms on free chunks.",
        {},
    ),
    _tool(
        "get_island_tiles",
        "Return the buildable-tile map of one island as ASCII rows per building layer. Legend: '#' buildable and empty, "
        "'n' buildable tile flagged as notch (most buildings cannot be placed there), 'B' occupied by a building, "
        "'.' valid island tile but not buildable, space = not part of the island. "
        "Each layer gives x0/y0 (global tile coordinate of the first column/row); rows[i] corresponds to y = y0 + i and "
        "columns to x = x0 + column index. Use this to find free tiles before placing belts/machines.",
        {
            "island_id": {"type": "string", "description": "Island id from get_game_state.islands[].id."},
            "layers": {"type": "array", "items": {"type": "integer"}, "description": "Optional subset of building layers to return."},
        },
        ["island_id"],
    ),
    _tool(
        "place_islands",
        "Place one or more islands (platforms) on the map through the game's own island placement action. Positions are "
        "global CHUNK coordinates (chunk_x, chunk_y, z = island layer, default 0) and must not overlap any existing island "
        "chunk. `definition` is an island definition id from get_island_catalog. rotation: 0..3 (0 = no rotation). "
        "force=true (default) bypasses unlock/cost checks and retries directly if the normal placement is rejected. "
        "Returns per-item ok/error and the created island (id, bounds, definition).",
        {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "chunk_x": {"type": "integer"},
                        "chunk_y": {"type": "integer"},
                        "z": {"type": "integer", "description": "Island layer, default 0."},
                        "rotation": {"type": "integer", "description": "0..3, default 0."},
                        "definition": {"type": "string", "description": "Island definition id from get_island_catalog."},
                        "force": {"type": "boolean", "description": "Override the batch force flag for this item."},
                    },
                    "required": ["chunk_x", "chunk_y", "definition"],
                },
            },
            "force": {"type": "boolean", "description": "Bypass unlock/cost checks (default true)."},
        },
        ["items"],
    ),
    _tool(
        "delete_islands",
        "Delete islands (platforms) by island id in one game action. All buildings on those islands are removed with them. "
        "Returns deleted/requested counts and per-target results. Use get_game_state.islands[].id for ids.",
        {
            "ids": {"type": "array", "items": {"type": "string"}, "description": "Island ids to delete."},
            "force": {"type": "boolean", "description": "Bypass delete restrictions if the normal action is rejected (default true)."},
        },
        ["ids"],
    ),
    _tool(
        "analyze_shape",
        "Decode a Shapez 2 shape hash (e.g. 'CrCr----', 'RbRbRbRb:CrCrCrCr') locally without calling the game: returns each "
        "layer and quadrant (TR, BR, BL, TL) with shape-part code/name and color code/name, plus empty-quadrant and layer "
        "counts. Optional rotate applies (cw|ccw|180) to every layer and returns the transformed shape code. Part/color "
        "names are built in (C=Circle, R=Rectangle, S=Star, W=Diamond, P=Pin, c=Crystal; r/g/b/c/m/y/w/k/u colors); call "
        "get_shape_legend for the authoritative live names.",
        {
            "shape": {"type": "string", "description": "Shape hash, layers separated by ':'."},
            "rotate": {"type": "string", "enum": ["none", "cw", "ccw", "180"], "description": "Optional rotation applied to every layer."},
        },
        ["shape"],
    ),
    _tool(
        "place_buildings",
        "Place one or more buildings atomically through the game's own placement action system. Items are processed in order; "
        "positions are global tile coordinates on top of an existing island. rotation: 0=East, 1=South, 2=West, 3=North. "
        "`definition` accepts a definition id or a group id (e.g. 'BeltDefaultVariant'). force=true (default) bypasses research "
        "unlock checks but still requires a valid, empty island tile. Returns per-item ok/error and the created building.",
        {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "z": {"type": "integer", "description": "Building layer, default 0."},
                        "rotation": {"type": "integer", "description": "0=East, 1=South, 2=West, 3=North. Default 0."},
                        "definition": {"type": "string", "description": "Building definition id or group id."},
                        "force": {"type": "boolean", "description": "Override the batch force flag for this item."},
                    },
                    "required": ["x", "y", "definition"],
                },
            },
            "force": {"type": "boolean", "description": "Bypass research unlock checks (default true)."},
        },
        ["items"],
    ),
    _tool(
        "delete_buildings",
        "Delete buildings by tile coordinates (items: [{x,y,z}]) and/or by building id strings (ids: ['12', ...]). "
        "All resolved buildings are removed in one game action; results list each target.",
        {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "integer"},
                        "y": {"type": "integer"},
                        "z": {"type": "integer", "description": "Building layer, default 0."},
                    },
                    "required": ["x", "y"],
                },
            },
            "ids": {"type": "array", "items": {"type": "string"}},
            "force": {"type": "boolean", "description": "Bypass delete restrictions (default true)."},
        },
    ),
    _tool(
        "set_simulation_speed",
        "Pause/resume the simulation or change game speed (the game's time multiplier, 0..25). "
        "Provide paused and/or speed. speed=0 pauses; speed>0 resumes at that multiplier.",
        {
            "paused": {"type": "boolean"},
            "speed": {"type": "number", "description": "Simulation speed multiplier, 0..25."},
        },
    ),
    _tool(
        "set_camera",
        "Move/zoom/rotate the game camera. Give x+y together (global tile coordinates to center on) and/or zoom "
        "(clamped 10..4000), rotation (degrees), building_layer, island_layer. View-only: allowed while AI is paused. "
        "Returns the resulting camera state.",
        {
            "x": {"type": "integer", "description": "Global tile x to center the camera on (with y)."},
            "y": {"type": "integer", "description": "Global tile y to center the camera on (with x)."},
            "zoom": {"type": "number", "description": "Zoom level, clamped to 10..4000 (default view ~400)."},
            "rotation": {"type": "number", "description": "Camera rotation in degrees (0..360)."},
            "building_layer": {"type": "integer", "description": "Visible building layer index (0-based)."},
            "island_layer": {"type": "integer", "description": "Visible island layer index (0-based)."},
        },
    ),
    _tool(
        "undo",
        "Schedule one undo of the last building action (same stack as Ctrl+Z in game). Executed by the game on the next "
        "update tick. Rejected with AI_PAUSED while paused. Returns whether an undo was scheduled and stack flags.",
        {},
    ),
    _tool(
        "redo",
        "Schedule one redo of the last undone building action (same stack as Ctrl+Y in game). Executed by the game on the "
        "next update tick. Rejected with AI_PAUSED while paused. Returns whether a redo was scheduled and stack flags.",
        {},
    ),
    _tool(
        "capture_screenshot",
        "Capture the current game screen (including the in-game Shapez AI HUD) to a PNG file on the game machine. "
        "Returns the absolute file path; the file is written at the end of the current frame, so allow a moment before reading it.",
        {
            "path": {"type": "string", "description": "Optional absolute PNG path. Defaults to <game persistent data>/shapez2ai_screenshot.png."},
        },
    ),
]

TOOL_ACTIONS = {
    "set_ai_paused": "set_ai_paused",
    "get_game_state": "state",
    "get_goals": "get_goals",
    "list_buildings": "list_buildings",
    "inspect_tile": "inspect_tile",
    "get_building_catalog": "catalog",
    "get_building_info": "building_info",
    "get_shape_legend": "shape_legend",
    "get_resources": "resources",
    "get_island_catalog": "island_catalog",
    "get_island_tiles": "island_tiles",
    "place_islands": "place_islands",
    "delete_islands": "delete_islands",
    "place_buildings": "place_buildings",
    "delete_buildings": "delete_buildings",
    "set_simulation_speed": "set_speed",
    "set_camera": "set_camera",
    "undo": "undo",
    "redo": "redo",
    "capture_screenshot": "screenshot",
}

TOOL_ARG_KEYS = {
    "set_ai_paused": ["paused"],
    "get_game_state": ["include_buildings", "include_islands", "max_buildings"],
    "list_buildings": ["x", "y", "z", "radius", "definition", "island", "limit"],
    "inspect_tile": ["x", "y", "z"],
    "get_building_info": ["definition"],
    "get_resources": ["x", "y", "radius_superchunks", "limit"],
    "get_island_tiles": ["island_id", "layers"],
    "place_islands": ["items", "force"],
    "delete_islands": ["ids", "force"],
    "place_buildings": ["items", "force"],
    "delete_buildings": ["items", "ids", "force"],
    "set_simulation_speed": ["paused", "speed"],
    "set_camera": ["x", "y", "zoom", "rotation", "building_layer", "island_layer"],
    "capture_screenshot": ["path"],
    "analyze_shape": ["shape", "rotate"],
}

# --------------------------------------------------------------------------- #
# Local shape-code analysis (no game round-trip needed)
# --------------------------------------------------------------------------- #

QUADRANT_LABELS = ["TR", "BR", "BL", "TL"]
SHAPE_PART_NAMES = {
    "C": "Circle",
    "R": "Rectangle",
    "S": "Star",
    "W": "Diamond",
    "P": "Pin",
    "c": "Crystal",
    "X": "ConverterX",
    "Y": "ConverterY",
}
COLOR_NAMES = {
    "u": "Uncolored",
    "r": "Red",
    "g": "Green",
    "b": "Blue",
    "c": "Cyan",
    "m": "Magenta",
    "y": "Yellow",
    "w": "White",
    "k": "Black",
}
_ROTATIONS = {
    "cw": [3, 0, 1, 2],
    "ccw": [1, 2, 3, 0],
    "180": [2, 3, 0, 1],
}


def _parse_shape(shape: str) -> List[List[List[str]]]:
    """Parse a shape hash into layers -> parts -> [shape_code, color_code]; raises ValueError."""
    if not isinstance(shape, str) or not shape:
        raise ValueError("shape must be a non-empty string")
    layers: List[List[List[str]]] = []
    expected_parts: Optional[int] = None
    for layer_index, layer in enumerate(shape.split(":")):
        if len(layer) < 2 or len(layer) % 2 != 0:
            raise ValueError(f"invalid layer {layer_index + 1}: '{layer}' (must be pairs of shape+color characters)")
        part_count = len(layer) // 2
        if expected_parts is None:
            expected_parts = part_count
        elif part_count != expected_parts:
            raise ValueError(f"layer {layer_index + 1} has {part_count} parts, expected {expected_parts}")
        parts: List[List[str]] = []
        for i in range(part_count):
            shape_code = layer[i * 2]
            color_code = layer[i * 2 + 1]
            if shape_code == "-" and color_code != "-":
                raise ValueError(f"invalid part '{shape_code}{color_code}' in layer {layer_index + 1}: '-' must pair with '-'")
            parts.append([shape_code, color_code])
        layers.append(parts)
    if not any(p[0] != "-" for layer in layers for p in layer):
        raise ValueError("shape is entirely empty")
    return layers


def analyze_shape(shape: str, rotate: str = "none") -> Dict[str, Any]:
    """Decode a shape hash; optionally rotate every layer (cw|ccw|180) and return the new hash."""
    layers = _parse_shape(shape)
    parts_per_layer = len(layers[0])
    if rotate not in _ROTATIONS and rotate != "none":
        raise ValueError(f"rotate must be one of none, cw, ccw, 180 (got '{rotate}')")

    def label_for(index: int) -> str:
        if parts_per_layer == 4:
            return QUADRANT_LABELS[index]
        if parts_per_layer == 1:
            return "WHOLE"
        return f"P{index}"

    def rotated(parts: List[List[str]]) -> List[List[str]]:
        if rotate == "none" or parts_per_layer != 4:
            return [list(p) for p in parts]
        order = _ROTATIONS[rotate]
        return [list(parts[i]) for i in order]

    out_layers = []
    for layer_index, parts in enumerate(layers):
        rotated_parts = rotated(parts)
        out_parts = []
        for i, (shape_code, color_code) in enumerate(rotated_parts):
            empty = shape_code == "-"
            out_parts.append(
                {
                    "quadrant": label_for(i),
                    "code": shape_code + color_code,
                    "empty": empty,
                    "shape_code": None if empty else shape_code,
                    "shape_name": None if empty else SHAPE_PART_NAMES.get(shape_code, f"Unknown({shape_code})"),
                    "color_code": None if empty or color_code == "-" else color_code,
                    "color_name": None if empty or color_code == "-" else COLOR_NAMES.get(color_code, f"Unknown({color_code})"),
                }
            )
        out_layers.append(
            {
                "layer": layer_index + 1,
                "code": "".join(p["code"] for p in out_parts),
                "parts": out_parts,
                "filled_quadrants": sum(0 if p["empty"] else 1 for p in out_parts),
            }
        )

    result_code = ":".join(layer["code"] for layer in out_layers)
    return {
        "ok": True,
        "input": shape,
        "rotate": rotate,
        "shape": result_code,
        "part_count": parts_per_layer,
        "layer_count": len(out_layers),
        "quadrant_order": QUADRANT_LABELS if parts_per_layer == 4 else [label_for(i) for i in range(parts_per_layer)],
        "layers": out_layers,
    }


def _call_analyze_shape(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("analyze_shape", arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    shape = args.get("shape")
    if not isinstance(shape, str) or not shape.strip():
        return _tool_error("INVALID_ARGS", "shape (non-empty string) is required")
    rotate = args.get("rotate") or "none"
    try:
        payload = analyze_shape(shape.strip(), rotate)
    except ValueError as exc:
        return _tool_error("INVALID_SHAPE", str(exc))
    return _tool_text(payload, is_error=False)


def _clean_args(tool_name: str, arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    args = arguments or {}
    if not isinstance(args, dict):
        raise ValueError("tool arguments must be an object")
    allowed = TOOL_ARG_KEYS.get(tool_name)
    if allowed is None:
        return args
    unknown = [k for k in args if k not in allowed]
    if unknown:
        raise ValueError(f"unknown argument(s) for {tool_name}: {', '.join(sorted(unknown))}")
    return {k: v for k, v in args.items() if v is not None}


def call_tool(name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Execute a tool call and return an MCP CallToolResult dict."""
    try:
        return _call_tool(name, arguments)
    except Exception as exc:  # noqa: BLE001 - a tool bug must never kill the stdio server
        return _tool_error("INTERNAL", f"{type(exc).__name__}: {exc}")


def _call_tool(name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if name == "shapez2_status":
        health = _health()
        if health.get("ok"):
            ping = _rpc("ping", {})
            hud = _rpc("hud_status", {})
            result: Dict[str, Any] = {
                "bridge": health,
                "game": ping.get("result") if ping.get("ok") else None,
                "hud": hud.get("result") if hud.get("ok") else None,
                "game_error": None if ping.get("ok") else ping.get("error"),
                "hud_error": None if hud.get("ok") else hud.get("error"),
            }
        else:
            result = {"bridge": health, "game": None, "hud": None, "game_error": None, "hud_error": None}
        return _tool_text(result, is_error=not bool(health.get("ok")))

    if name == "analyze_shape":
        return _call_analyze_shape(arguments)

    action = TOOL_ACTIONS.get(name)
    if action is None:
        return _tool_error("UNKNOWN_TOOL", f"unknown tool '{name}'")

    try:
        params = _clean_args(name, arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))

    started = time.time()
    response = _rpc(action, params)
    elapsed_ms = int((time.time() - started) * 1000)

    if not response.get("ok"):
        err = response.get("error") or {"code": "INTERNAL", "message": "unknown bridge error"}
        return _tool_text({"ok": False, "error": err, "meta": {"action": action, "elapsed_ms": elapsed_ms}}, is_error=True)

    payload = response.get("result")
    if isinstance(payload, dict):
        payload = {"ok": True, **payload}
    else:
        payload = {"ok": True, "result": payload}
    payload["meta"] = {"action": action, "elapsed_ms": elapsed_ms}
    return _tool_text(payload, is_error=False)


def _tool_text(payload: Any, is_error: bool = False) -> Dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}],
        "isError": bool(is_error),
    }


def _tool_error(code: str, message: str) -> Dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps({"ok": False, "error": {"code": code, "message": message}}, ensure_ascii=False)}],
        "isError": True,
    }


# --------------------------------------------------------------------------- #
# JSON-RPC / MCP protocol handling
# --------------------------------------------------------------------------- #


def _result(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle_message(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Handle one JSON-RPC message. Returns a response dict, or None for notifications."""
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid Request")

    method = message.get("method")
    msg_id = message.get("id")
    is_notification = "id" not in message

    if method is None:
        # A response from the client to a server->client request; nothing to do.
        return None

    if is_notification:
        # notifications/initialized, notifications/cancelled, ... need no reply.
        return None

    params = message.get("params") or {}

    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        protocol = requested if isinstance(requested, str) and requested else DEFAULT_PROTOCOL_VERSION
        return _result(
            msg_id,
            {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": (
                    "Tools drive a running Shapez 2 game session through the local Shapez2AIBridge mod. "
                    "Recommended flow: shapez2_status -> get_game_state -> get_goals (target shapes) -> get_resources (shape/fluid "
                    "patches on the map) -> get_island_catalog + place_islands (platforms on free chunks) -> get_island_tiles -> "
                    "get_building_catalog + get_building_info (footprint/connectors/rotation) -> place_buildings / delete_buildings "
                    "-> set_simulation_speed -> poll get_goals (hub stored shapes) . Use analyze_shape to decode target shape codes "
                    "and get_shape_legend for live part/color codes, set_camera to look at a tile region, undo/redo to step the "
                    "game's own action history, and capture_screenshot to see the screen. Coordinates are global tile coordinates "
                    "(x, y, z layer), chunks are 20x20 tiles (chunk = floor(tile / 20)); rotation 0=East, 1=South, 2=West, "
                    "3=North. Shape codes look like 'CuCuCuCu' or 'RbRbRbRb:CrCrCrCr' (layers split by ':', each layer = pairs of "
                    "shape+color quadrants TR,BR,BL,TL; '--' = empty; C=Circle, R=Rectangle, S=Star, W=Diamond, P=Pin, c=Crystal; "
                    "u=uncolored, r=red, g=green, b=blue, y=yellow, c=cyan, m=magenta, w=white, k=black). All tools return JSON text. "
                    "An in-game HUD (draggable, collapsible, top-center by default) shows the AI connection state: green dot = "
                    "this server is sending heartbeats, red = not connected, amber = paused. The player can press [暂停 AI]/[恢复 AI] "
                    "in the HUD; while paused every write tool fails with error code AI_PAUSED until set_ai_paused(false) or the player resumes."
                ),
            },
        )

    if method == "ping":
        return _result(msg_id, {})

    if method == "tools/list":
        return _result(msg_id, {"tools": TOOLS})

    if method == "tools/call":
        if not isinstance(params, dict):
            return _error(msg_id, -32602, "Invalid params")
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str):
            return _error(msg_id, -32602, "Invalid params: missing tool name")
        return _result(msg_id, call_tool(name, arguments))

    if method == "resources/list":
        return _result(msg_id, {"resources": []})

    if method == "prompts/list":
        return _result(msg_id, {"prompts": []})

    return _error(msg_id, -32601, f"Method not found: {method}")


def serve(stdin=None, stdout=None) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    # Heartbeat thread: keeps the in-game HUD "connected" while this process is alive.
    stop_event = threading.Event()
    try:
        _send_heartbeat()
    except Exception:  # noqa: BLE001 - bridge may be down at startup; the thread keeps retrying
        pass
    threading.Thread(target=_heartbeat_loop, args=(stop_event,), name="shapez2-heartbeat", daemon=True).start()
    try:
        _serve_loop(stdin, stdout)
    finally:
        stop_event.set()


def _serve_loop(stdin, stdout) -> None:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError as exc:
            response = _error(None, -32700, f"Parse error: {exc}")
        else:
            try:
                if isinstance(message, list):
                    # JSON-RPC batch (MCP 2025-03-26 and earlier)
                    if not message:
                        response = _error(None, -32600, "Invalid Request: empty batch")
                    else:
                        responses = [r for r in (handle_message(m) for m in message) if r is not None]
                        response = responses or None
                else:
                    response = handle_message(message)
            except Exception as exc:  # noqa: BLE001 - never let one bad message kill the stdio loop
                msg_id = message.get("id") if isinstance(message, dict) else None
                response = _error(msg_id, -32603, f"Internal error: {type(exc).__name__}: {exc}")
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
            stdout.flush()


if __name__ == "__main__":
    serve()
