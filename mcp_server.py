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
import math
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

import designs
import world_view

SERVER_NAME = "shapez2-ai"
SERVER_VERSION = "0.0.5"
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
        "get_island_info",
        "Describe one island (platform) definition: footprint chunks, chunk cost, island-group, its chunk-edge connectors "
        "(chunk_x, chunk_y, side E/S/W/N, kind belt_in / belt_out / pipe_in / pipe_out - these link neighbouring islands) "
        "and placement connectors (e.g. the Shape Miner / Fluid Miner output side). Use it to plan which platform edges "
        "face each other and how items flow between adjacent islands.",
        {
            "definition": {"type": "string", "description": "Island definition id from get_island_catalog."},
        },
        ["definition"],
    ),
    _tool(
        "get_hub_slots",
        "List the Hub's active input slots: global tile coordinates (x, y, z), rotation (0..3) and the item flow direction "
        "at that slot. Place a `BeltPortSenderVariant` building on a slot tile with exactly that rotation; a conveyor belt "
        "must feed the port from the opposite side of `flow` (e.g. slot at (-20,10) rotation 0 flow East: belt runs east "
        "into the port). Use this to know where finished shapes enter the Hub.",
        {},
    ),
    _tool(
        "get_extraction_spots",
        "List the extraction spots of Shape Miner islands placed on shape resource patches: for every ShapeMiner island "
        "(optionally filtered by island_id) returns active_tiles (tiles where an Extractor building actually produces - the "
        "unlocked patch group) and inactive_tiles (extractable tiles that stay dormant until a Layout_ShapeMinerExtension "
        "island is chained onto the miner). Put ExtractorDefaultVariant buildings on active_tiles only.",
        {
            "island_id": {"type": "string", "description": "Optional ShapeMiner island id."},
        },
    ),
    _tool(
        "save_game",
        "Ask the game to write the current savegame to disk now (same as the game's own save). The game also autosaves "
        "periodically, but calling this after finishing a batch of island/building changes makes the progress durable "
        "across restarts. Returns saved=true when the game accepted the save. Rejected with AI_PAUSED while paused.",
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
        "Capture the current game screen to a PNG file on the game machine (LAST RESORT: prefer the text tools render_map, check_connections, "
        "trace_flow, get_island_tiles and get_game_state - screenshots are hard to read and should only confirm a visual suspicion). "
        "Returns the absolute file path; the file is written at the end of the current frame.",
        {
            "path": {"type": "string", "description": "Optional absolute PNG path. Defaults to <game persistent data>/shapez2ai_screenshot.png."},
        },
    ),
    _tool(
        "probe_flow",
        "LIVE transport probe: read what items / fluid are actually inside a building's simulation or a space-belt / space-pipe chunk. "
        "Give x,y (global tile, optional z layer) for a building tile, chunk_x,chunk_y (optional chunk_z) for a space-path chunk, or both. "
        "Returns sim_types (e.g. ExtractorSimulation, TopmostPainterSimulation, SpaceConveyorSimulation, ConveyorPathSimulation), "
        "item_counts (shape hash -> count, e.g. 'CrCrCrCr'), item_total, items_sample (up to 32 in traversal order) and fluids "
        "([{fluid, level_pct, liters, capacity_liters}]). Note: a belt tile reports the whole connected ConveyorPathSimulation, a chunk "
        "reports the whole space-path segment. Use it to tell whether goods really move after placing buildings (producer jammed, belt "
        "empty, painter out of fluid, wrong lane...) instead of guessing from static maps.",
        {
            "x": {"type": "integer", "description": "Global tile x (with y) of a building to probe."},
            "y": {"type": "integer", "description": "Global tile y."},
            "z": {"type": "integer", "description": "Building layer (default 0)."},
            "chunk_x": {"type": "integer", "description": "Global chunk x (with chunk_y) of a space-belt/space-pipe chunk to probe."},
            "chunk_y": {"type": "integer", "description": "Global chunk y."},
            "chunk_z": {"type": "integer", "description": "Chunk layer (default 0)."},
        },
    ),
    _tool(
        "render_map",
        "TEXT view of an area (replaces screenshots): ASCII rows built from island terrain ('#' buildable empty, 'n' notch, '.' valid not "
        "buildable, ' ' outside island) plus one glyph per building definition, with legend, building list (with rotation) and warnings. "
        "Scope = island_id (its bounds) or crop x0,y0,x1,y1; z = building layer (default 0). Columns grow +x (East), rows grow +y (South); "
        "the response echoes x0,y0,width,height in global tile coordinates.",
        {
            "island_id": {"type": "string", "description": "Island id to render (uses its bounds)."},
            "x0": {"type": "integer", "description": "Crop min x (global tile)."},
            "y0": {"type": "integer", "description": "Crop min y."},
            "x1": {"type": "integer", "description": "Crop max x (inclusive)."},
            "y1": {"type": "integer", "description": "Crop max y (inclusive)."},
            "z": {"type": "integer", "description": "Building layer (default 0)."},
            "max_cells": {"type": "integer", "description": "Area limit width*height (default 20000, capped 400000)."},
        },
    ),
    _tool(
        "check_connections",
        "Connector audit for buildings in scope (island_id, or crop x0,y0,x1,y1 with optional z layer): lists matched connections (facing sides, same "
        "medium, out<->in or junction) and unmatched connectors with reason (empty_tile, occupied_by_building, points_into_own_building, "
        "no_facing_connector, medium_mismatch, neighbor_taken, flow_conflict). Uses live state + building_info. Text only, no screenshot.",
        {
            "island_id": {"type": "string", "description": "Audit every building on this island."},
            "x0": {"type": "integer", "description": "Scope min x."},
            "y0": {"type": "integer", "description": "Scope min y."},
            "x1": {"type": "integer", "description": "Scope max x (inclusive)."},
            "y1": {"type": "integer", "description": "Scope max y (inclusive)."},
            "z": {"type": "integer", "description": "Only buildings on this layer (crop scope only)."},
        },
    ),
    _tool(
        "trace_flow",
        "From the building at tile (x,y,z), follow item/fluid/signal flow along matched output->input connectors and report every path to its end "
        "(empty_tile, no_facing_connector, terminal_no_output, loop, max_steps). Useful to check whether a line reaches its destination.",
        {
            "x": {"type": "integer", "description": "Global tile x of the start building."},
            "y": {"type": "integer", "description": "Global tile y of the start building."},
            "z": {"type": "integer", "description": "Layer of the start building (default 0)."},
            "max_steps": {"type": "integer", "description": "Hop limit per path (default 200, capped 2000)."},
        },
        required=["x", "y"],
    ),
    _tool(
        "list_designs",
        "List reusable layouts in the local design library (knowledge/designs/<id>/). Optional filters: category, free-text query, tag.",
        {
            "category": {"type": "string", "description": "Filter by category (e.g. routing, cutting, painting)."},
            "query": {"type": "string", "description": "Free-text search over id/title/description/tags."},
            "tag": {"type": "string", "description": "Filter by tag."},
        },
    ),
    _tool(
        "get_design",
        "Read one design from the local library: meta, layout (buildings with x,y,z,rotation,definition), validation issues and an ASCII preview "
        "by default. rotation 0=E,1=S,2=W,3=N.",
        {
            "id": {"type": "string", "description": "Design id (slug)."},
            "render": {"type": "boolean", "description": "Include ASCII preview (default true)."},
        },
        required=["id"],
    ),
    _tool(
        "export_design",
        "Save the buildings inside a live area (island_id, or crop x0,y0,x1,y1; optional z layer) as a reusable design in the local library "
        "(knowledge/designs/<id>/design.json + layout.json). Coordinates are normalized so the min corner is (0,0,0); anchor_world records the "
        "original global position. Set overwrite=true to replace an existing design.",
        {
            "id": {"type": "string", "description": "New design id (slug: a-z0-9_-)."},
            "title": {"type": "string", "description": "Human title."},
            "category": {"type": "string", "description": "Category slug (default general)."},
            "description": {"type": "string", "description": "What the design does."},
            "tags": {"type": "array", "items": {"type": "string"}},
            "island_id": {"type": "string", "description": "Export all buildings on this island."},
            "x0": {"type": "integer"}, "y0": {"type": "integer"}, "x1": {"type": "integer"}, "y1": {"type": "integer"},
            "z": {"type": "integer", "description": "Only buildings on this layer."},
            "overwrite": {"type": "boolean", "description": "Replace an existing design with the same id (default false)."},
        },
        required=["id"],
    ),
    _tool(
        "place_design",
        "Place a library design into the live game at anchor (x,y,z) with clockwise rotation 0..3 (anchor = min corner of the rotated layout). "
        "ALWAYS runs a preflight first: loads surface state + island_tiles and checks every footprint tile for occupancy/buildability (conflicts: "
        "occupied, not_on_island, not_buildable, notch_tile, design_overlap, layer_not_covered). dry_run default true only reports; set "
        "dry_run=false to actually place (refused with CONFLICT and nothing placed if the preflight finds conflicts).",
        {
            "id": {"type": "string", "description": "Design id."},
            "x": {"type": "integer", "description": "Anchor global tile x."},
            "y": {"type": "integer", "description": "Anchor global tile y."},
            "z": {"type": "integer", "description": "Anchor layer (default 0)."},
            "rotation": {"type": "integer", "description": "Clockwise rotation 0..3 (default 0)."},
            "dry_run": {"type": "boolean", "description": "Preflight only (default true)."},
            "force": {"type": "boolean", "description": "Passed to place_buildings (default true)."},
        },
        required=["id", "x", "y"],
    ),
    _tool(
        "build_path",
        "Plan (and optionally place) a conveyor-belt or pipe run along an orthogonal polyline of waypoints. kind='belt' emits "
        "BeltDefaultForward/Left/LeftMirrored buildings with the correct rotation so items travel from the first waypoint to the "
        "last; kind='pipe' emits PipeForward/PipeLeft/LeftMirrored junctions. Waypoints are global tile coordinates {x, y}; each "
        "segment must be horizontal or vertical; U-turns and self-crossing are rejected. Returns per-tile items "
        "{x, y, z, rotation, definition}. dry_run defaults to true (plan only); set dry_run=false to place the whole path via "
        "place_buildings (all-or-nothing per item, results listed). Existing buildings on the path make placement fail per tile.",
        {
            "kind": {"type": "string", "enum": ["belt", "pipe"], "description": "Which transport family to build (default belt)."},
            "points": {
                "type": "array",
                "items": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}}, "required": ["x", "y"]},
                "description": "Waypoints from start to end, e.g. [{x:10,y:20},{x:10,y:26},{x:5,y:26}] (axis-aligned segments).",
            },
            "z": {"type": "integer", "description": "Building layer (default 0)."},
            "dry_run": {"type": "boolean", "description": "Only plan and return the items (default true)."},
            "force": {"type": "boolean", "description": "Passed to place_buildings (default true)."},
        },
        required=["points"],
    ),
    _tool(
        "plan_bus",
        "PARALLEL planner: lay `lanes` parallel conveyor belts (kind='belt') or pipes (kind='pipe') along one orthogonal "
        "waypoint corridor. Lane 0 follows `points`; lane i is shifted i*spacing tiles to `side` ('left'/'right' of the travel "
        "direction of the first segment). Corners are offset correctly per lane (inner lanes turn earlier, outer later). With "
        "check=true (default) every lane is tested against live terrain / occupied tiles / other lanes; when the nominal spot "
        "is blocked it automatically tries lateral shifts 0, +1, -1, +2, -2 ... up to `search` and returns the first "
        "conflict-free candidate (`shift_used`, `candidates_tried`). dry_run defaults to true; dry_run=false places all lanes "
        "through one place_buildings call. Use it for N-wide production lines instead of N separate build_path calls. Pair "
        "with plan_merge / plan_split at the ends to fold or fan out the lanes.",
        {
            "kind": {"type": "string", "enum": ["belt", "pipe"], "description": "Transport family (default belt)."},
            "lanes": {"type": "integer", "description": "Number of parallel lanes (1..64)."},
            "points": {
                "type": "array",
                "items": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}}, "required": ["x", "y"]},
                "description": "Reference waypoints (lane 0), axis-aligned segments, ordered start -> end.",
            },
            "z": {"type": "integer", "description": "Building layer (default 0)."},
            "spacing": {"type": "integer", "description": "Tiles between lanes (default 1)."},
            "side": {"type": "string", "enum": ["left", "right"], "description": "Which side of the reference waypoints lanes grow on (default left)."},
            "shift": {"type": "integer", "description": "Explicit lateral shift of the whole bus (skips the automatic search)."},
            "search": {"type": "integer", "description": "Automatic shift search radius in tiles (default 3; 0 disables)."},
            "check": {"type": "boolean", "description": "Run the placement preflight against the live game state (default true)."},
            "dry_run": {"type": "boolean", "description": "Plan only (default true). false = place via place_buildings."},
            "force": {"type": "boolean", "description": "Passed to place_buildings (default true)."},
        },
        required=["lanes", "points"],
    ),
    _tool(
        "plan_merge",
        "MERGE cascade: fold `lanes` parallel belts flowing in `direction` into a single belt using Merger2To1L + corner "
        "belts. Lanes are 1 tile apart; anchor (x, y) is the first (upper/left-most) lane tile of the cascade. For direction "
        "'E' the lanes enter from the west on rows y..y+lanes-1; lanes are listed in `ports.lanes_enter` and the single merged "
        "output leaves at `ports.exit`. Other directions rotate the whole cascade clockwise (rotation = direction index: "
        "E=0, S=1, W=2, N=3). Runs the same preflight as plan_bus (check default true); dry_run=false places it.",
        {
            "lanes": {"type": "integer", "description": "Number of incoming lanes to merge (2..16)."},
            "x": {"type": "integer", "description": "Anchor tile x."},
            "y": {"type": "integer", "description": "Anchor tile y."},
            "z": {"type": "integer", "description": "Building layer (default 0)."},
            "direction": {"type": "string", "enum": ["E", "S", "W", "N"], "description": "Travel direction of the lanes (default E)."},
            "check": {"type": "boolean", "description": "Run the placement preflight (default true)."},
            "dry_run": {"type": "boolean", "description": "Plan only (default true). false = place via place_buildings."},
            "force": {"type": "boolean", "description": "Passed to place_buildings (default true)."},
        },
        required=["lanes", "x", "y"],
    ),
    _tool(
        "plan_split",
        "SPLIT cascade: fan one belt flowing in `direction` out into `lanes` parallel belts using Splitter1To2L + corner "
        "belts (the inverse of plan_merge). Anchor (x, y) is the first cascade tile of the top-most lane; for direction 'E' "
        "the single input enters from the west at `ports.entry` (row y+lanes-1) and the lanes leave east at "
        "`ports.lanes_exit` on rows y..y+lanes-1. Rotations for other directions are clockwise as in plan_merge. Preflight "
        "and dry_run behave the same.",
        {
            "lanes": {"type": "integer", "description": "Number of output lanes to fan out into (2..16)."},
            "x": {"type": "integer", "description": "Anchor tile x."},
            "y": {"type": "integer", "description": "Anchor tile y."},
            "z": {"type": "integer", "description": "Building layer (default 0)."},
            "direction": {"type": "string", "enum": ["E", "S", "W", "N"], "description": "Travel direction of the lanes (default E)."},
            "check": {"type": "boolean", "description": "Run the placement preflight (default true)."},
            "dry_run": {"type": "boolean", "description": "Plan only (default true). false = place via place_buildings."},
            "force": {"type": "boolean", "description": "Passed to place_buildings (default true)."},
        },
        required=["lanes", "x", "y"],
    ),
    _tool(
        "plan_parallel_line",
        "END-TO-END parallel line in one call: single input stream -> split cascade (Splitter1To2L) -> `lanes` straight "
        "parallel belts of `bus_length` tiles -> merge cascade (Merger2To1L) -> single output stream. Everything (split, bus, "
        "merge) is generated, rotated for `direction` (E/S/W/N) and conflict-checked against the live state; blocked spots are "
        "auto-shifted sideways (shift 0,+1,-1... up to `search`). Returns `entry` (tile where the incoming single stream must "
        "already arrive), `exit` (tile the merged stream leaves into), bounds and items. `lanes` may be replaced by `demand` + "
        "`lane_rate` (lanes = ceil(demand/lane_rate)). dry_run default true; false places everything with one place_buildings.",
        {
            "lanes": {"type": "integer", "description": "Parallel lanes 2..16 (or omit and give demand + lane_rate)."},
            "demand": {"type": "number", "description": "Required rate (same unit as lane_rate); lanes = ceil(demand/lane_rate)."},
            "lane_rate": {"type": "number", "description": "Rate one lane carries; use measure_throughput on an existing lane to calibrate."},
            "x": {"type": "integer", "description": "Anchor tile x of the split cascade (top lane, see plan_split)."},
            "y": {"type": "integer", "description": "Anchor tile y."},
            "bus_length": {"type": "integer", "description": "Straight lane tiles between split and merge (default 4, 1..200)."},
            "direction": {"type": "string", "enum": ["E", "S", "W", "N"], "description": "Travel direction (default E)."},
            "z": {"type": "integer", "description": "Building layer (default 0)."},
            "shift": {"type": "integer", "description": "Explicit sideways shift (skips the automatic search)."},
            "search": {"type": "integer", "description": "Auto-shift search radius (default 4; 0 disables)."},
            "check": {"type": "boolean", "description": "Run live placement preflight (default true)."},
            "dry_run": {"type": "boolean", "description": "Plan only (default true). false = place via place_buildings."},
            "force": {"type": "boolean", "description": "Passed to place_buildings (default true)."},
        },
        required=["x", "y"],
    ),
    _tool(
        "measure_throughput",
        "Measure live throughput over a time window by sampling twice `seconds` apart. Targets: nothing/hub -> get_goals "
        "hub_stored deltas (delivery rate per shape); x,y (+z) -> flow_probe of that building tile (e.g. a belt, extractor, "
        "painter, port); chunk_x,chunk_y -> flow_probe of a space-belt/pipe chunk. Returns item_delta, rates_per_sec, "
        "total_per_sec, before/after (and fluid before/after for chunks). Hub mode gives the true delivery rate; tile/chunk "
        "mode gives a QUEUE delta (positive = backing up / blocked downstream, negative = draining, ~0 = steady). Use hub "
        "delivery rate to calibrate `lane_rate` for plan_bus / plan_parallel_line and queue deltas to find bottlenecks.",
        {
            "seconds": {"type": "number", "description": "Sampling window in seconds (default 5, max 120)."},
            "x": {"type": "integer", "description": "Tile x to sample (with y)."},
            "y": {"type": "integer", "description": "Tile y."},
            "z": {"type": "integer", "description": "Layer (default 0)."},
            "chunk_x": {"type": "integer", "description": "Space chunk x to sample (with chunk_y)."},
            "chunk_y": {"type": "integer", "description": "Space chunk y."},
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
    "get_island_info": "island_info",
    "get_hub_slots": "hub_slots",
    "get_extraction_spots": "extraction_spots",
    "save_game": "save_game",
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
    "probe_flow": "flow_probe",
}

TOOL_ARG_KEYS = {
    "set_ai_paused": ["paused"],
    "get_game_state": ["include_buildings", "include_islands", "max_buildings"],
    "list_buildings": ["x", "y", "z", "radius", "definition", "island", "limit"],
    "inspect_tile": ["x", "y", "z"],
    "get_building_info": ["definition"],
    "get_resources": ["x", "y", "radius_superchunks", "limit"],
    "get_island_info": ["definition"],
    "get_extraction_spots": ["island_id"],
    "get_island_tiles": ["island_id", "layers"],
    "place_islands": ["items", "force"],
    "delete_islands": ["ids", "force"],
    "place_buildings": ["items", "force"],
    "delete_buildings": ["items", "ids", "force"],
    "set_simulation_speed": ["paused", "speed"],
    "set_camera": ["x", "y", "zoom", "rotation", "building_layer", "island_layer"],
    "capture_screenshot": ["path"],
    "probe_flow": ["x", "y", "z", "chunk_x", "chunk_y", "chunk_z"],
    "analyze_shape": ["shape", "rotate"],
    "render_map": ["island_id", "x0", "y0", "x1", "y1", "z", "max_cells"],
    "check_connections": ["island_id", "x0", "y0", "x1", "y1", "z"],
    "trace_flow": ["x", "y", "z", "max_steps"],
    "list_designs": ["category", "query", "tag"],
    "get_design": ["id", "render"],
    "export_design": ["id", "title", "category", "description", "tags", "island_id", "x0", "y0", "x1", "y1", "z", "overwrite"],
    "place_design": ["id", "x", "y", "z", "rotation", "dry_run", "force"],
    "build_path": ["kind", "points", "z", "dry_run", "force"],
    "plan_bus": ["kind", "lanes", "demand", "lane_rate", "points", "z", "spacing", "side", "shift", "search", "check", "dry_run", "force"],
    "plan_merge": ["lanes", "x", "y", "z", "direction", "check", "dry_run", "force"],
    "plan_split": ["lanes", "x", "y", "z", "direction", "check", "dry_run", "force"],
    "plan_parallel_line": ["lanes", "demand", "lane_rate", "x", "y", "bus_length", "direction", "z", "shift", "search", "check", "dry_run", "force"],
    "measure_throughput": ["seconds", "x", "y", "z", "chunk_x", "chunk_y"],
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


# --------------------------------------------------------------------------- #
# Text world view + design library tools (composed from bridge RPCs)
# --------------------------------------------------------------------------- #

DESIGNS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge", "designs")
_BUILDING_INFO_CACHE: Dict[str, Dict[str, Any]] = {}


def clear_caches() -> None:
    _BUILDING_INFO_CACHE.clear()


def _json_error(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"ok": False, "error": {"code": code, "message": message}}
    payload.update(extra)
    return _tool_text(payload, is_error=True)


def _dedupe_warnings(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out: List[Dict[str, Any]] = []
    for w in items:
        key = (str(w.get("definition", "")), str(w.get("message", "")))
        if key in seen:
            continue
        seen.add(key)
        out.append(w)
    return out


def _int_arg(args: Dict[str, Any], key: str, default: Any = None) -> Optional[int]:
    value = args.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("%s must be an integer" % key)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ValueError("%s must be an integer" % key)


def _building_info(definition: str) -> Dict[str, Any]:
    """Cached building_info RPC; returns the result dict or {'__error__': err}."""
    cached = _BUILDING_INFO_CACHE.get(definition)
    if cached is not None:
        return cached
    response = _rpc("building_info", {"definition": definition})
    if not response.get("ok"):
        err = response.get("error") or {"code": "INTERNAL", "message": "building_info failed"}
        return {"__error__": err}
    result = response.get("result")
    if not isinstance(result, dict):
        return {"__error__": {"code": "BAD_RESPONSE", "message": "building_info returned no object"}}
    _BUILDING_INFO_CACHE[definition] = result
    return result


def _collect_infos(definitions: Any) -> Any:
    infos: Dict[str, Dict[str, Any]] = {}
    warnings: List[Dict[str, Any]] = []
    for definition in sorted({str(d) for d in definitions if isinstance(d, str) and d}):
        info = _building_info(definition)
        if "__error__" in info:
            warnings.append({"definition": definition, "message": "building_info failed", "error": info["__error__"]})
            continue
        infos[definition] = info
    return infos, warnings


def _fetch_state(include_buildings: bool = True, include_islands: bool = False, max_buildings: int = 100000):
    response = _rpc("state", {
        "include_buildings": bool(include_buildings),
        "include_islands": bool(include_islands),
        "max_buildings": int(max_buildings),
    })
    if not response.get("ok"):
        return None, response.get("error") or {"code": "INTERNAL", "message": "state failed"}
    result = response.get("result")
    return (result if isinstance(result, dict) else {}), None


def _island_bounds(island: Any) -> Optional[Any]:
    b = island.get("bounds") if isinstance(island, dict) else None
    if not isinstance(b, dict):
        return None
    keys = ("min_tile_x", "min_tile_y", "max_tile_x", "max_tile_y")
    if not all(isinstance(b.get(k), int) and not isinstance(b.get(k), bool) for k in keys):
        return None
    return (int(b["min_tile_x"]), int(b["min_tile_y"]), int(b["max_tile_x"]), int(b["max_tile_y"]))


def _resolve_area(args: Dict[str, Any], islands: List[Dict[str, Any]]) -> Any:
    """Returns ((x0,y0,x1,y1), island_id, error_payload_or_None)."""
    island_id = args.get("island_id")
    bounds = None
    if island_id is not None:
        island = next((i for i in islands if str(i.get("id")) == str(island_id)), None)
        if island is None:
            return None, None, _json_error("NOT_FOUND", "island '%s' not found in state.islands" % island_id)
        bounds = _island_bounds(island)
    keys = ("x0", "y0", "x1", "y1")
    if any(args.get(k) is not None for k in keys):
        if not all(args.get(k) is not None for k in keys):
            return None, None, _tool_error("INVALID_ARGS", "x0, y0, x1, y1 must all be provided together")
        try:
            box = (_int_arg(args, "x0"), _int_arg(args, "y0"), _int_arg(args, "x1"), _int_arg(args, "y1"))
        except ValueError as exc:
            return None, None, _tool_error("INVALID_ARGS", str(exc))
    elif bounds is not None:
        box = bounds
    else:
        return None, None, _tool_error("INVALID_ARGS", "provide island_id or x0,y0,x1,y1")
    x0, y0, x1, y1 = box
    if x1 < x0 or y1 < y0:
        return None, None, _tool_error("INVALID_ARGS", "empty box: need x1>=x0 and y1>=y0")
    return box, island_id, None


def _call_render_map(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("render_map", arguments)
        z = _int_arg(args, "z", 0)
        max_cells = _int_arg(args, "max_cells", 20000)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    if max_cells is None or max_cells < 1:
        return _tool_error("INVALID_ARGS", "max_cells must be a positive integer")
    max_cells = min(max_cells, 400000)
    state, err = _fetch_state(True, True)
    if err is not None:
        return _tool_text({"ok": False, "error": err}, is_error=True)
    islands = [i for i in state.get("islands") or [] if isinstance(i, dict)]
    box, island_id, problem = _resolve_area(args, islands)
    if problem is not None:
        return problem
    x0, y0, x1, y1 = box
    width, height = x1 - x0 + 1, y1 - y0 + 1
    if width * height > max_cells:
        return _tool_error("INVALID_ARGS", "area %dx%d=%d cells exceeds max_cells=%d; crop with x0,y0,x1,y1 or raise max_cells" % (width, height, width * height, max_cells))
    grid = world_view.empty_grid(x0, y0, x1, y1)
    warnings: List[Dict[str, Any]] = []
    touched: List[Any] = []
    for isl in islands:
        b = _island_bounds(isl)
        if b is None:
            continue
        if b[2] < x0 or b[0] > x1 or b[3] < y0 or b[1] > y1:
            continue
        touched.append(isl.get("id"))
        response = _rpc("island_tiles", {"island_id": isl.get("id"), "layers": [z]})
        if not response.get("ok"):
            warnings.append({"island_id": isl.get("id"), "message": "island_tiles failed", "error": response.get("error")})
            continue
        result = response.get("result") or {}
        for layer in result.get("layers") or []:
            if isinstance(layer, dict) and int(layer.get("layer", -1)) == z:
                world_view.apply_terrain(grid, x0, y0, layer)
    if not touched and island_id is not None:
        warnings.append({"message": "island bounds did not intersect the requested box"})
    buildings = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
    infos, info_warnings = _collect_infos({b.get("definition") for b in buildings})
    area_buildings = []
    for b in buildings:
        info = infos.get(b.get("definition"))
        tiles = world_view.world_tiles(b, (info or {}).get("tiles") or [])
        if any(tz == z and x0 <= tx <= x1 and y0 <= ty <= y1 for tx, ty, tz in tiles):
            area_buildings.append(b)
    area_buildings.sort(key=lambda b: (int(b.get("y", 0)), int(b.get("x", 0)), int(b.get("z", 0)), str(b.get("id", ""))))
    rendered = world_view.render_map(grid, x0, y0, z, area_buildings, infos)
    payload = {
        "ok": True, "z": z, "x0": x0, "y0": y0, "width": width, "height": height,
        "rows": rendered["rows"], "legend": rendered["legend"],
        "terrain_legend": {" ": "not island / outside", "#": "buildable empty", "n": "notch (buildable, risky)", ".": "valid tile, not buildable", "B": "occupied tile without a glyph"},
        "buildings": [
            {"id": b.get("id"), "definition": b.get("definition"), "x": b.get("x"), "y": b.get("y"), "z": b.get("z"), "rotation": b.get("rotation")}
            for b in area_buildings
        ],
        "islands": touched, "clipped_tiles": rendered["clipped_tiles"],
        "warnings": _dedupe_warnings(info_warnings + warnings),
    }
    return _tool_text(payload)


def _call_check_connections(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("check_connections", arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    state, err = _fetch_state(True, False)
    if err is not None:
        return _tool_text({"ok": False, "error": err}, is_error=True)
    buildings = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
    island_id = args.get("island_id")
    scope_ids = set()
    scope: Dict[str, Any] = {}
    if island_id is not None:
        for b in buildings:
            if str(b.get("island")) == str(island_id):
                scope_ids.add(str(b.get("id")))
        scope = {"island_id": island_id}
    else:
        keys = ("x0", "y0", "x1", "y1")
        if not all(args.get(k) is not None for k in keys):
            return _tool_error("INVALID_ARGS", "provide island_id or x0,y0,x1,y1")
        try:
            x0, y0, x1, y1 = (_int_arg(args, "x0"), _int_arg(args, "y0"), _int_arg(args, "x1"), _int_arg(args, "y1"))
            zf = _int_arg(args, "z")
        except ValueError as exc:
            return _tool_error("INVALID_ARGS", str(exc))
        scope = {"x0": x0, "y0": y0, "x1": x1, "y1": y1}
        if zf is not None:
            scope["z"] = zf
        for b in buildings:
            bx, by, bz = int(b.get("x", 0)), int(b.get("y", 0)), int(b.get("z", 0))
            if x0 <= bx <= x1 and y0 <= by <= y1 and (zf is None or bz == zf):
                scope_ids.add(str(b.get("id")))
    infos, info_warnings = _collect_infos({b.get("definition") for b in buildings})
    audit = world_view.analyze_connections(buildings, infos)
    connections = []
    for c in audit["connections"]:
        f_id, t_id = str(c["from"]["id"]), str(c["to"]["id"])
        in_from, in_to = f_id in scope_ids, t_id in scope_ids
        if not (in_from or in_to):
            continue
        entry = dict(c)
        if not (in_from and in_to):
            entry["external"] = True
        connections.append(entry)
    unmatched = [u for u in audit["unmatched"] if str(u["id"]) in scope_ids]
    referenced = set()
    for c in connections:
        referenced.add(str(c["from"]["id"]))
        referenced.add(str(c["to"]["id"]))
    for u in unmatched:
        referenced.add(str(u["id"]))
    labels = {str(b.get("id")): world_view.building_label(b) for b in buildings if str(b.get("id")) in referenced}
    connector_count = 0
    for b in buildings:
        if str(b.get("id")) in scope_ids:
            info = infos.get(b.get("definition"))
            if info:
                connector_count += len(world_view.world_connectors(b, info.get("connectors") or []))
    payload = {
        "ok": True, "scope": scope, "scope_building_count": len(scope_ids),
        "connector_count": connector_count, "connection_count": len(connections),
        "connections": connections, "unmatched_count": len(unmatched), "unmatched": unmatched,
        "all_connected": len(unmatched) == 0, "nodes": labels,
        "warnings": _dedupe_warnings(info_warnings + audit["warnings"]),
    }
    return _tool_text(payload)


def _call_trace_flow(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("trace_flow", arguments)
        x = _int_arg(args, "x")
        y = _int_arg(args, "y")
        z = _int_arg(args, "z", 0)
        max_steps = _int_arg(args, "max_steps", 200)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    if x is None or y is None:
        return _tool_error("INVALID_ARGS", "x and y are required")
    if max_steps is None or max_steps < 1:
        return _tool_error("INVALID_ARGS", "max_steps must be positive")
    max_steps = min(max_steps, 2000)
    inspect = _rpc("inspect_tile", {"x": x, "y": y, "z": z})
    if not inspect.get("ok"):
        return _tool_text({"ok": False, "error": inspect.get("error") or {"code": "INTERNAL", "message": "inspect_tile failed"}}, is_error=True)
    tile = inspect.get("result") or {}
    start = tile.get("building")
    if not isinstance(start, dict):
        return _json_error("NOT_FOUND", "no building at (%d,%d,%d)" % (x, y, z))
    start_id = str(start.get("id", ""))
    state, err = _fetch_state(True, False)
    if err is not None:
        return _tool_text({"ok": False, "error": err}, is_error=True)
    buildings = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
    if not any(str(b.get("id")) == start_id for b in buildings):
        buildings.insert(0, start)
    infos, info_warnings = _collect_infos({b.get("definition") for b in buildings})
    trace = world_view.trace_flow(buildings, infos, start_id, max_steps=max_steps)
    payload = {
        "ok": True,
        "start": {"id": start_id, "definition": start.get("definition"), "x": start.get("x"), "y": start.get("y"), "z": start.get("z"), "rotation": start.get("rotation")},
        "paths": trace["paths"], "node_count": len(trace["nodes"]), "nodes": trace["nodes"],
        "warnings": _dedupe_warnings(info_warnings + trace["warnings"]),
    }
    return _tool_text(payload)


def _call_list_designs(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("list_designs", arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    entries = designs.list_designs(DESIGNS_DIR, args.get("category"), args.get("query"), args.get("tag"))
    return _tool_text({"ok": True, "root": "knowledge/designs", "count": len(entries), "designs": entries})


def _call_get_design(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("get_design", arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    design_id = args.get("id")
    if not isinstance(design_id, str) or not design_id.strip():
        return _tool_error("INVALID_ARGS", "id is required")
    try:
        loaded = designs.load_design(DESIGNS_DIR, design_id)
    except designs.DesignError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    except FileNotFoundError as exc:
        return _json_error("NOT_FOUND", str(exc))
    except (ValueError, OSError) as exc:
        return _json_error("BAD_DESIGN", "%s: %s" % (type(exc).__name__, exc))
    layout = loaded["layout"]
    issues = designs.validate_layout(layout)
    payload: Dict[str, Any] = {"ok": True, "id": loaded["id"], "meta": loaded["meta"], "layout": layout, "valid": not issues, "issues": issues}
    if args.get("render", True) is not False and isinstance(layout, dict):
        payload["render"] = designs.render_layout(layout)
    return _tool_text(payload)


def _call_export_design(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("export_design", arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    raw_id = args.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        return _tool_error("INVALID_ARGS", "id is required")
    try:
        design_id = designs.normalize_slug(raw_id, "id")
        category = designs.normalize_slug(args.get("category") or "general", "category")
    except designs.DesignError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    tags = args.get("tags") or []
    if not isinstance(tags, list) or any(not isinstance(t, str) for t in tags):
        return _tool_error("INVALID_ARGS", "tags must be an array of strings")
    try:
        zf = _int_arg(args, "z")
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    state, err = _fetch_state(True, True)
    if err is not None:
        return _tool_text({"ok": False, "error": err}, is_error=True)
    buildings = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
    island_id = args.get("island_id")
    source_island = None
    scope: List[Dict[str, Any]] = []
    if island_id is not None:
        source_island = str(island_id)
        scope = [b for b in buildings if str(b.get("island")) == source_island and (zf is None or int(b.get("z", 0)) == zf)]
    else:
        keys = ("x0", "y0", "x1", "y1")
        if not all(args.get(k) is not None for k in keys):
            return _tool_error("INVALID_ARGS", "provide island_id or x0,y0,x1,y1")
        try:
            x0, y0, x1, y1 = (_int_arg(args, "x0"), _int_arg(args, "y0"), _int_arg(args, "x1"), _int_arg(args, "y1"))
        except ValueError as exc:
            return _tool_error("INVALID_ARGS", str(exc))
        scope = [b for b in buildings if x0 <= int(b.get("x", 0)) <= x1 and y0 <= int(b.get("y", 0)) <= y1 and (zf is None or int(b.get("z", 0)) == zf)]
    local = []
    if scope:
        base_x = min(int(b.get("x", 0)) for b in scope)
        base_y = min(int(b.get("y", 0)) for b in scope)
        base_z = zf if zf is not None else min(int(b.get("z", 0)) for b in scope)
        for b in scope:
            definition = str(b.get("definition", ""))
            if not definition:
                continue
            local.append({
                "x": int(b.get("x", 0)) - base_x, "y": int(b.get("y", 0)) - base_y, "z": int(b.get("z", 0)) - base_z,
                "rotation": world_view.normalize_rotation(b.get("rotation", 0)), "definition": definition,
            })
    if not local:
        return _json_error("NOT_FOUND", "no buildings found in the export scope")
    local.sort(key=lambda e: (e["z"], e["y"], e["x"], e["definition"]))
    width = max(e["x"] for e in local) + 1
    height = max(e["y"] for e in local) + 1
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    source = {"origin": "exported_from_live", "game_version": state.get("game_version"), "exported_at": now, "island_id": source_island, "anchor_world": {"x": base_x, "y": base_y, "z": base_z}}
    layout = {"layout_version": designs.LAYOUT_VERSION, "id": design_id, "category": category, "size": {"width": width, "height": height}, "buildings": local, "source": source}
    meta = {"id": design_id, "title": str(args.get("title") or design_id), "category": category, "description": str(args.get("description") or ""), "tags": [str(t) for t in tags], "created_at": now, "layout_version": designs.LAYOUT_VERSION, "building_count": len(local), "size": {"width": width, "height": height}, "source": source}
    try:
        written = designs.write_design(DESIGNS_DIR, design_id, meta, layout, overwrite=bool(args.get("overwrite", False)))
    except designs.DesignError as exc:
        return _json_error("INVALID_DESIGN", str(exc))
    except FileExistsError as exc:
        return _json_error("EXISTS", str(exc))
    base_dir = os.path.dirname(os.path.abspath(__file__))
    payload = {
        "ok": True, "id": design_id,
        "files": {
            "design": os.path.relpath(written["design"], base_dir).replace(os.sep, "/"),
            "layout": os.path.relpath(written["layout"], base_dir).replace(os.sep, "/"),
        },
        "building_count": len(local), "size": {"width": width, "height": height},
        "anchor_world": {"x": base_x, "y": base_y, "z": base_z},
        "warnings": ["size covers building origins only; multi-tile footprints may extend past the origin span"],
    }
    return _tool_text(payload)


def _call_place_design(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("place_design", arguments)
        ax = _int_arg(args, "x")
        ay = _int_arg(args, "y")
        az = _int_arg(args, "z", 0)
        rot = _int_arg(args, "rotation", 0)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    design_id = args.get("id")
    if not isinstance(design_id, str) or not design_id.strip():
        return _tool_error("INVALID_ARGS", "id is required")
    if ax is None or ay is None:
        return _tool_error("INVALID_ARGS", "x and y (anchor tile) are required")
    if rot not in (0, 1, 2, 3):
        return _tool_error("INVALID_ARGS", "rotation must be 0..3 (0=E,1=S,2=W,3=N clockwise)")
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    force = args.get("force", True)
    force = True if force is None else bool(force)
    try:
        loaded = designs.load_design(DESIGNS_DIR, design_id)
    except designs.DesignError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    except FileNotFoundError as exc:
        return _json_error("NOT_FOUND", str(exc))
    except (ValueError, OSError) as exc:
        return _json_error("BAD_DESIGN", "%s: %s" % (type(exc).__name__, exc))
    layout = loaded["layout"]
    issues = designs.validate_layout(layout)
    if issues:
        return _json_error("INVALID_DESIGN", "layout has issues: " + "; ".join(issues[:5]), issues=issues)
    rotated = designs.rotate_layout(layout, rot)
    entities = []
    for b in rotated.get("buildings") or []:
        entities.append({
            "x": ax + int(b.get("x", 0)), "y": ay + int(b.get("y", 0)), "z": az + int(b.get("z", 0)),
            "rotation": world_view.normalize_rotation(b.get("rotation", 0)), "definition": str(b.get("definition", "")),
        })
    state, err = _fetch_state(True, True)
    if err is not None:
        return _tool_text({"ok": False, "error": err}, is_error=True)
    existing = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
    infos, info_warnings = _collect_infos({e["definition"] for e in entities} | {b.get("definition") for b in existing})
    footprints = []
    for e in entities:
        info = infos.get(e["definition"])
        footprints.append(world_view.world_tiles(e, (info or {}).get("tiles") or []))
    responses = []
    touched = []
    warnings = list(info_warnings)
    for isl in state.get("islands") or []:
        if not isinstance(isl, dict):
            continue
        b = _island_bounds(isl)
        if b is None:
            continue
        layer_needed = set()
        for tiles in footprints:
            for tx, ty, tz in tiles:
                if b[0] <= tx <= b[2] and b[1] <= ty <= b[3]:
                    layer_needed.add(tz)
        if not layer_needed:
            continue
        response = _rpc("island_tiles", {"island_id": isl.get("id"), "layers": sorted(layer_needed)})
        if not response.get("ok"):
            warnings.append({"island_id": isl.get("id"), "message": "island_tiles failed", "error": response.get("error")})
            continue
        responses.append(response.get("result") or {})
        touched.append({"island_id": isl.get("id"), "layers": sorted(layer_needed)})
    terrain, layers_available = world_view.terrain_lookup(responses)
    owner = world_view.tile_owners(existing, infos)
    check = world_view.placement_conflicts(entities, infos, terrain, layers_available, owner=owner)
    warnings = _dedupe_warnings(warnings + check["warnings"])
    preview = entities[:100]
    payload = {
        "ok": True, "dry_run": dry_run, "design": design_id, "rotation": rot,
        "anchor": {"x": ax, "y": ay, "z": az},
        "entity_count": len(entities), "entities": preview,
        "placement_ok": check["conflict_count"] == 0, "conflict_count": check["conflict_count"],
        "conflicts": check["conflicts"], "islands_checked": touched, "warnings": warnings,
    }
    if len(entities) > len(preview):
        payload["entities_truncated"] = True
    if dry_run:
        return _tool_text(payload)
    if check["conflict_count"] > 0:
        return _tool_text({
            "ok": False,
            "error": {"code": "CONFLICT", "message": "%d placement conflict(s); nothing was placed" % check["conflict_count"]},
            "dry_run": False, "conflict_count": check["conflict_count"], "conflicts": check["conflicts"],
            "islands_checked": touched, "warnings": warnings,
        }, is_error=True)
    response = _rpc("place_buildings", {"items": entities, "force": force})
    if not response.get("ok"):
        err2 = response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}
        return _tool_text({"ok": False, "error": err2, "dry_run": False, "warnings": warnings}, is_error=True)
    result = response.get("result") or {}
    return _tool_text({
        "ok": True, "dry_run": False, "design": design_id, "rotation": rot,
        "anchor": {"x": ax, "y": ay, "z": az},
        "succeeded": result.get("succeeded"), "failed": result.get("failed"), "results": result.get("results"),
        "warnings": warnings,
    })


# --------------------------------------------------------------------------- #
# Orthogonal path builder (belts / pipes from waypoints)
# --------------------------------------------------------------------------- #

_PATH_DIRS = {"E": (1, 0), "S": (0, 1), "W": (-1, 0), "N": (0, -1)}
_PATH_DELTA_TO_DIR = {v: k for k, v in _PATH_DIRS.items()}
_PATH_DIR_INDEX = {"E": 0, "S": 1, "W": 2, "N": 3}

# (travel_in, travel_out) -> (definition, rotation) for directional belts.
# travel_in = motion direction when arriving at the tile, travel_out = motion direction leaving it.
_BELT_CORNERS = {
    ("E", "N"): ("BeltDefaultLeftInternalVariant", 0),
    ("S", "E"): ("BeltDefaultLeftInternalVariant", 1),
    ("W", "S"): ("BeltDefaultLeftInternalVariant", 2),
    ("N", "W"): ("BeltDefaultLeftInternalVariant", 3),
    ("E", "S"): ("BeltDefaultLeftInternalVariantMirrored", 0),
    ("S", "W"): ("BeltDefaultLeftInternalVariantMirrored", 1),
    ("W", "N"): ("BeltDefaultLeftInternalVariantMirrored", 2),
    ("N", "E"): ("BeltDefaultLeftInternalVariantMirrored", 3),
}
# unordered pair of connected neighbor sides -> (definition, rotation) for pipe corners.
# Note: a pair and its reverse are the same frozenset, so only 4 corner pairs exist:
# {W,N}, {N,E}, {E,S}, {S,W}. (PipeLeft rot0..3 covers three of them; {W,S} uses the mirrored variant.)
_PIPE_CORNERS = {
    frozenset(("W", "N")): ("PipeLeftInternalVariant", 0),
    frozenset(("N", "E")): ("PipeLeftInternalVariant", 1),
    frozenset(("E", "S")): ("PipeLeftInternalVariant", 2),
    frozenset(("S", "W")): ("PipeLeftInternalVariantMirrored", 0),
}


def _expand_waypoints(points: Any) -> List[Any]:
    """Turn waypoints into a full tile list. Returns [path_list, error_or_None]."""
    if not isinstance(points, list) or len(points) < 2:
        return None, "points must be an array of at least 2 {x, y} waypoints"
    pts = []
    for p in points:
        if isinstance(p, dict):
            x, y = p.get("x"), p.get("y")
        elif isinstance(p, (list, tuple)) and len(p) == 2:
            x, y = p
        else:
            return None, "each waypoint must be {x, y}"
        if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, int) or not isinstance(y, int):
            return None, "waypoint coordinates must be integers"
        pts.append((x, y))
    path: List[Any] = [pts[0]]
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        if ax != bx and ay != by:
            return None, "waypoints must be axis-aligned (each segment shares x or y): (%d,%d) -> (%d,%d)" % (ax, ay, bx, by)
        if (ax, ay) == (bx, by):
            return None, "duplicate consecutive waypoint (%d,%d)" % (ax, ay)
        dx = (bx > ax) - (bx < ax)
        dy = (by > ay) - (by < ay)
        cx, cy = ax, ay
        while (cx, cy) != (bx, by):
            cx += dx
            cy += dy
            path.append((cx, cy))
    if len(set(path)) != len(path):
        return None, "path crosses or revisits the same tile"
    return path, None


def plan_path(kind: str, points: Any, z: int = 0) -> Dict[str, Any]:
    """Compute belt/pipe buildings (definition + rotation) for an orthogonal path. Raises ValueError."""
    if kind not in ("belt", "pipe"):
        raise ValueError("kind must be 'belt' or 'pipe'")
    path, err = _expand_waypoints(points)
    if err is not None:
        raise ValueError(err)
    items: List[Dict[str, Any]] = []
    turns = 0
    for i, (x, y) in enumerate(path):
        prev_dir = None      # motion direction arriving at this tile
        next_dir = None      # motion direction leaving this tile
        prev_side = None     # side of this tile facing the previous tile
        next_side = None     # side of this tile facing the next tile
        if i > 0:
            prev_dir = _PATH_DELTA_TO_DIR[(x - path[i - 1][0], y - path[i - 1][1])]
            prev_side = _PATH_DELTA_TO_DIR[(path[i - 1][0] - x, path[i - 1][1] - y)]
        if i < len(path) - 1:
            next_dir = _PATH_DELTA_TO_DIR[(path[i + 1][0] - x, path[i + 1][1] - y)]
            next_side = next_dir
        if prev_dir is not None and next_dir is not None and _PATH_DIRS[prev_dir] == (-_PATH_DIRS[next_dir][0], -_PATH_DIRS[next_dir][1]):
            raise ValueError("U-turn at (%d,%d) is not supported" % (x, y))
        fwd = "BeltDefaultForwardInternalVariant" if kind == "belt" else "PipeForwardInternalVariant"
        if prev_dir is None:
            definition, rotation = fwd, _PATH_DIR_INDEX[next_dir]
        elif next_dir is None:
            definition, rotation = fwd, _PATH_DIR_INDEX[prev_dir]
        elif prev_dir == next_dir:
            if kind == "belt":
                definition, rotation = fwd, _PATH_DIR_INDEX[prev_dir]
            else:
                axis = "W" if prev_dir in ("W", "E") else "N"
                definition, rotation = fwd, (0 if axis == "W" else 1)
        else:
            turns += 1
            if kind == "belt":
                definition, rotation = _BELT_CORNERS[(prev_dir, next_dir)]
            else:
                definition, rotation = _PIPE_CORNERS[frozenset((prev_side, next_side))]
        items.append({"x": x, "y": y, "z": z, "rotation": rotation, "definition": definition})
    return {"path_length": len(path), "turns": turns, "items": items}


def _call_build_path(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("build_path", arguments)
        z = _int_arg(args, "z", 0)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    kind = args.get("kind") or "belt"
    if kind not in ("belt", "pipe"):
        return _tool_error("INVALID_ARGS", "kind must be 'belt' or 'pipe'")
    try:
        plan = plan_path(kind, args.get("points"), z)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    payload: Dict[str, Any] = {
        "ok": True, "kind": kind, "z": z, "dry_run": dry_run,
        "path_length": plan["path_length"], "turns": plan["turns"],
        "items": plan["items"],
    }
    if dry_run:
        return _tool_text(payload)
    force = args.get("force", True)
    force = True if force is None else bool(force)
    response = _rpc("place_buildings", {"items": plan["items"], "force": force})
    if not response.get("ok"):
        err2 = response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}
        payload.update({"ok": False, "error": err2})
        return _tool_text(payload, is_error=True)
    result = response.get("result") or {}
    payload["succeeded"] = result.get("succeeded")
    payload["failed"] = result.get("failed")
    payload["results"] = result.get("results")
    return _tool_text(payload)


# --------------------------------------------------------------------------- #
# Parallel bus planner + merge / split networks (many parallel lanes at once)
# --------------------------------------------------------------------------- #

# normal (dx, dy) pointing to the LEFT of a travel direction (y grows south, so heading East -> left is North)
_LEFT_NORMALS = {"E": (0, -1), "S": (1, 0), "W": (0, 1), "N": (-1, 0)}
_DIR_INDEX = {"E": 0, "S": 1, "W": 2, "N": 3}
_BELT_FORWARD = "BeltDefaultForwardInternalVariant"
_BELT_CORNER_LEFT = "BeltDefaultLeftInternalVariant"
_BELT_CORNER_MIRRORED = "BeltDefaultLeftInternalVariantMirrored"
_MERGER_DEF = "Merger2To1LInternalVariant"
_SPLITTER_DEF = "Splitter1To2LInternalVariant"


def offset_polyline(points: Any, offset: int) -> List[Any]:
    """Offset an orthogonal polyline sideways (positive = to the LEFT of travel). Returns [(x, y), ...]."""
    if not isinstance(points, list) or len(points) < 2:
        raise ValueError("points must be an array of at least 2 {x, y} waypoints")
    pts: List[Any] = []
    for p in points:
        if isinstance(p, dict):
            x, y = p.get("x"), p.get("y")
        elif isinstance(p, (list, tuple)) and len(p) == 2:
            x, y = p
        else:
            raise ValueError("each waypoint must be {x, y}")
        if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, int) or not isinstance(y, int):
            raise ValueError("waypoint coordinates must be integers")
        if not pts or pts[-1] != (x, y):
            pts.append((x, y))
    if len(pts) < 2:
        raise ValueError("points must contain at least 2 distinct waypoints")
    dirs: List[str] = []
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        if ax != bx and ay != by:
            raise ValueError("waypoints must be axis-aligned: (%d,%d) -> (%d,%d)" % (ax, ay, bx, by))
        dirs.append("E" if bx > ax else ("W" if bx < ax else ("S" if by > ay else "N")))
    if offset == 0:
        return list(pts)
    norms = [(_LEFT_NORMALS[d][0] * offset, _LEFT_NORMALS[d][1] * offset) for d in dirs]
    out: List[Any] = []
    n = len(pts)
    for i, (vx, vy) in enumerate(pts):
        if i == 0:
            out.append((vx + norms[0][0], vy + norms[0][1]))
        elif i == n - 1:
            out.append((vx + norms[-1][0], vy + norms[-1][1]))
        else:
            # intersection of the shifted incoming segment (normal norms[i-1]) and shifted outgoing (norms[i])
            out.append((vx + norms[i][0], vy + norms[i - 1][1]))
    for i, d in enumerate(dirs):
        ax, ay = out[i]
        bx, by = out[i + 1]
        ok = (d == "E" and bx > ax and by == ay) or (d == "W" and bx < ax and by == ay) \
            or (d == "S" and by > ay and bx == ax) or (d == "N" and by < ay and bx == ax)
        if not ok:
            raise ValueError("lateral offset %d collapses segment %d (%s); reduce lanes/spacing or move the corridor" % (offset, i, d))
    return out


def plan_bus(kind: str, lanes: int, points: Any, z: int = 0, spacing: int = 1, side: str = "left", shift: int = 0) -> Dict[str, Any]:
    """Plan `lanes` parallel orthogonal paths. Lane 0 is the reference waypoints; lane i is offset i*spacing tiles to `side`."""
    if kind not in ("belt", "pipe"):
        raise ValueError("kind must be 'belt' or 'pipe'")
    if not isinstance(lanes, int) or isinstance(lanes, bool) or lanes < 1:
        raise ValueError("lanes must be a positive integer")
    if not isinstance(spacing, int) or isinstance(spacing, bool) or spacing < 1:
        raise ValueError("spacing must be a positive integer")
    if side not in ("left", "right"):
        raise ValueError("side must be 'left' or 'right'")
    sign = 1 if side == "left" else -1
    lane_list: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    xs: List[int] = []
    ys: List[int] = []
    for i in range(lanes):
        offset = shift + sign * i * spacing
        pts = offset_polyline(points, offset)
        path = plan_path(kind, [{"x": x, "y": y} for x, y in pts], z)
        lane_list.append({
            "lane": i, "offset": offset, "points": [{"x": x, "y": y} for x, y in pts],
            "path_length": path["path_length"], "turns": path["turns"], "items": path["items"],
        })
        for it in path["items"]:
            items.append(it)
            xs.append(it["x"])
            ys.append(it["y"])
    bounds = {"min_x": min(xs), "min_y": min(ys), "max_x": max(xs), "max_y": max(ys)} if xs else None
    return {"lanes": lane_list, "items": items, "bounds": bounds}


def _preflight_entities(entities: List[Dict[str, Any]]) -> Any:
    """Check planned placements against live terrain / occupied tiles / each other.

    Returns (check, warnings, touched) where check is None when the bridge state is
    unavailable. Mirrors the preflight done by place_design.
    """
    state, err = _fetch_state(True, True)
    if err is not None:
        return None, [{"message": "state unavailable; conflicts not checked", "error": err}], []
    existing = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
    infos, info_warnings = _collect_infos({e["definition"] for e in entities} | {b.get("definition") for b in existing})
    footprints = [world_view.world_tiles(e, (infos.get(e["definition"]) or {}).get("tiles") or []) for e in entities]
    responses: List[Any] = []
    touched: List[Any] = []
    warnings: List[Any] = list(info_warnings)
    for isl in state.get("islands") or []:
        if not isinstance(isl, dict):
            continue
        b = _island_bounds(isl)
        if b is None:
            continue
        layer_needed = set()
        for tiles in footprints:
            for tx, ty, tz in tiles:
                if b[0] <= tx <= b[2] and b[1] <= ty <= b[3]:
                    layer_needed.add(tz)
        if not layer_needed:
            continue
        response = _rpc("island_tiles", {"island_id": isl.get("id"), "layers": sorted(layer_needed)})
        if not response.get("ok"):
            warnings.append({"island_id": isl.get("id"), "message": "island_tiles failed", "error": response.get("error")})
            continue
        responses.append(response.get("result") or {})
        touched.append({"island_id": isl.get("id"), "layers": sorted(layer_needed)})
    terrain, layers_available = world_view.terrain_lookup(responses)
    owner = world_view.tile_owners(existing, infos)
    check = world_view.placement_conflicts(entities, infos, terrain, layers_available, owner=owner)
    warnings = _dedupe_warnings(warnings + check["warnings"])
    return check, warnings, touched


def _call_plan_bus(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_bus", arguments)
        z = _int_arg(args, "z", 0)
        lanes = _int_arg(args, "lanes", None)
        spacing = _int_arg(args, "spacing", 1)
        shift = _int_arg(args, "shift", None)
        search = _int_arg(args, "search", 3)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    if lanes is None:
        # demand-driven lane selection: lanes = ceil(demand / lane_rate)
        demand = args.get("demand")
        lane_rate = args.get("lane_rate")
        if demand is None or lane_rate is None:
            return _tool_error("INVALID_ARGS", "give lanes, or both demand and lane_rate (units/s; lanes = ceil(demand / lane_rate))")
        try:
            demand_v, rate_v = float(demand), float(lane_rate)
        except (TypeError, ValueError):
            return _tool_error("INVALID_ARGS", "demand and lane_rate must be numbers")
        if demand_v <= 0 or rate_v <= 0:
            return _tool_error("INVALID_ARGS", "demand and lane_rate must be > 0")
        lanes = int(math.ceil(demand_v / rate_v - 1e-9))
        lanes = max(1, min(64, lanes))
    kind = args.get("kind") or "belt"
    if kind not in ("belt", "pipe"):
        return _tool_error("INVALID_ARGS", "kind must be 'belt' or 'pipe'")
    side = args.get("side") or "left"
    if side not in ("left", "right"):
        return _tool_error("INVALID_ARGS", "side must be 'left' or 'right'")
    if lanes is None or lanes < 1 or lanes > 64:
        return _tool_error("INVALID_ARGS", "lanes must be 1..64")
    if spacing is None or spacing < 1 or spacing > 16:
        return _tool_error("INVALID_ARGS", "spacing must be 1..16")
    search = 0 if search is None or search < 0 else search
    check_enabled = args.get("check", True)
    check_enabled = True if check_enabled is None else bool(check_enabled)
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    force = args.get("force", True)
    force = True if force is None else bool(force)
    points = args.get("points")

    if shift is not None:
        candidates = [shift]
    else:
        candidates = [0]
        for k in range(1, search + 1):
            candidates.extend([k, -k])

    tried: List[Any] = []
    chosen = None
    first_error: Optional[str] = None
    for cand in candidates:
        try:
            plan = plan_bus(kind, lanes, points, z, spacing, side, cand)
        except ValueError as exc:
            if first_error is None:
                first_error = str(exc)
            tried.append({"shift": cand, "error": str(exc)})
            continue
        if not check_enabled:
            chosen = {"shift": cand, "plan": plan, "check": None, "warnings": [], "touched": []}
            tried.append({"shift": cand, "conflict_count": 0})
            break
        check, warnings, touched = _preflight_entities(plan["items"])
        conflict_count = 0 if check is None else int(check.get("conflict_count", 0))
        tried.append({"shift": cand, "conflict_count": conflict_count})
        if conflict_count == 0:
            chosen = {"shift": cand, "plan": plan, "check": check, "warnings": warnings, "touched": touched}
            break
        if chosen is None or (chosen.get("check") is not None and conflict_count < int(chosen["check"].get("conflict_count", 0))):
            chosen = {"shift": cand, "plan": plan, "check": check, "warnings": warnings, "touched": touched}
    if chosen is None:
        return _tool_error("INVALID_ARGS", first_error or "could not generate the bus for any candidate shift")
    plan = chosen["plan"]
    check = chosen["check"]
    conflict_count = 0 if check is None else int(check.get("conflict_count", 0))
    valid = check is None or conflict_count == 0
    payload: Dict[str, Any] = {
        "ok": True, "kind": kind, "lanes": lanes, "spacing": spacing, "side": side,
        "shift_used": chosen["shift"], "candidates_tried": tried, "valid": valid,
        "conflict_count": conflict_count, "conflicts": (check or {}).get("conflicts", []),
        "item_count": len(plan["items"]), "bounds": plan["bounds"],
        "lane_summary": [{"lane": ln["lane"], "offset": ln["offset"], "path_length": ln["path_length"], "turns": ln["turns"]} for ln in plan["lanes"]],
        "items": plan["items"], "warnings": chosen["warnings"], "islands_checked": chosen["touched"],
        "dry_run": dry_run,
    }
    if dry_run:
        return _tool_text(payload)
    if not valid:
        payload["ok"] = False
        payload["error"] = {"code": "CONFLICT", "message": "%d placement conflict(s); nothing was placed" % conflict_count}
        return _tool_text(payload, is_error=True)
    response = _rpc("place_buildings", {"items": plan["items"], "force": force})
    if not response.get("ok"):
        payload["ok"] = False
        payload["error"] = response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}
        return _tool_text(payload, is_error=True)
    result = response.get("result") or {}
    payload["succeeded"] = result.get("succeeded")
    payload["failed"] = result.get("failed")
    payload["results"] = result.get("results")
    return _tool_text(payload)


# ---- merge / split cascades -------------------------------------------------
# Base (unrotated) layouts assume lanes flowing EAST, spaced 1 tile apart:
#   merge: lanes at rows 0..n-1 enter from the west; a chain of Merger2To1L folds them into one
#          stream exiting east on the bottom row.
#   split: one stream enters from the west on row n-1; a chain of Splitter1To2L feeds n eastbound lanes.

def _merge_cells(n: int) -> Dict[Any, Any]:
    cells: Dict[Any, Any] = {}
    for i in range(n - 1):
        # upper lane turns south (travel E -> S = LeftMirrored rot0) into the merger below it
        cells[(2 * i, i)] = (_BELT_CORNER_MIRRORED, 0)
        cells[(2 * i, i + 1)] = (_MERGER_DEF, 0)
    for r in range(n):
        max_c = 2 * r if r < n - 1 else 2 * n - 4
        for c in range(0, max_c + 1):
            if (c, r) not in cells:
                cells[(c, r)] = (_BELT_FORWARD, 0)
    return cells


def _split_cells(n: int) -> Dict[Any, Any]:
    cells: Dict[Any, Any] = {}
    exit_col = 2 * n - 3
    for i in range(n - 1):
        row = n - 1 - i
        cells[(2 * i, row)] = (_SPLITTER_DEF, 0)
        # branch exits north of the splitter, turns east (travel N -> E = LeftMirrored rot3)
        cells[(2 * i, row - 1)] = (_BELT_CORNER_MIRRORED, 3)
    for r in range(n):
        if r == n - 1:
            start_col, split_col = 0, 0
        elif r == 0:
            start_col, split_col = 2 * (n - 2), None
        else:
            start_col, split_col = 2 * (n - 2 - r), 2 * (n - 1 - r)
        for c in range(start_col, exit_col + 1):
            if (c, r) in cells or c == split_col:
                continue
            cells[(c, r)] = (_BELT_FORWARD, 0)
    return cells


def plan_merge_split(mode: str, lanes: int, x: int, y: int, z: int = 0, direction: str = "E") -> Dict[str, Any]:
    """Build the belt items of a merge (N->1) or split (1->N) cascade anchored at tile (x, y).

    `direction` is the travel direction of the lanes; for E the lanes occupy rows y..y+n-1.
    """
    if mode not in ("merge", "split"):
        raise ValueError("mode must be 'merge' or 'split'")
    if not isinstance(lanes, int) or isinstance(lanes, bool) or lanes < 2 or lanes > 16:
        raise ValueError("lanes must be 2..16")
    if direction not in _DIR_INDEX:
        raise ValueError("direction must be one of E, S, W, N")
    rot = _DIR_INDEX[direction]
    cells = _merge_cells(lanes) if mode == "merge" else _split_cells(lanes)
    items: List[Dict[str, Any]] = []
    for (c, r), (definition, r0) in sorted(cells.items()):
        ox, oy = world_view.rotate_offset(c, r, rot)
        items.append({"x": x + ox, "y": y + oy, "z": z, "rotation": (r0 + rot) % 4, "definition": definition})
    n = lanes
    if mode == "merge":
        lane_in = []
        for r in range(n):
            ox, oy = world_view.rotate_offset(-1, r, rot)
            lane_in.append({"x": x + ox, "y": y + oy})
        ex, ey = world_view.rotate_offset(2 * n - 3, n - 1, rot)
        ports = {"lanes_enter": lane_in, "exit": {"x": x + ex, "y": y + ey, "direction": direction}}
    else:
        entry_ox, entry_oy = world_view.rotate_offset(-1, n - 1, rot)
        exits = []
        for r in range(n):
            ex, ey = world_view.rotate_offset(2 * n - 2, r, rot)
            exits.append({"x": x + ex, "y": y + ey, "direction": direction})
        ports = {"entry": {"x": x + entry_ox, "y": y + entry_oy, "direction": direction}, "lanes_exit": exits}
    xs = [i["x"] for i in items]
    ys = [i["y"] for i in items]
    return {"items": items, "ports": ports, "bounds": {"min_x": min(xs), "min_y": min(ys), "max_x": max(xs), "max_y": max(ys)}}


def _call_plan_merge_split(mode: str, arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    tool = "plan_" + mode
    try:
        args = _clean_args(tool, arguments)
        x = _int_arg(args, "x")
        y = _int_arg(args, "y")
        z = _int_arg(args, "z", 0)
        lanes = _int_arg(args, "lanes")
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    if x is None or y is None:
        return _tool_error("INVALID_ARGS", "x and y (anchor tile) are required")
    if lanes is None:
        return _tool_error("INVALID_ARGS", "lanes is required")
    direction = args.get("direction") or "E"
    try:
        plan = plan_merge_split(mode, lanes, x, y, z, direction)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    check_enabled = args.get("check", True)
    check_enabled = True if check_enabled is None else bool(check_enabled)
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    force = args.get("force", True)
    force = True if force is None else bool(force)
    check = None
    warnings: List[Any] = []
    touched: List[Any] = []
    if check_enabled:
        check, warnings, touched = _preflight_entities(plan["items"])
    conflict_count = 0 if check is None else int(check.get("conflict_count", 0))
    valid = check is None or conflict_count == 0
    payload: Dict[str, Any] = {
        "ok": True, "mode": mode, "lanes": lanes, "anchor": {"x": x, "y": y, "z": z}, "direction": direction,
        "valid": valid, "conflict_count": conflict_count, "conflicts": (check or {}).get("conflicts", []),
        "item_count": len(plan["items"]), "items": plan["items"], "ports": plan["ports"],
        "bounds": plan["bounds"], "dry_run": dry_run, "warnings": warnings, "islands_checked": touched,
    }
    if dry_run:
        return _tool_text(payload)
    if not valid:
        payload["ok"] = False
        payload["error"] = {"code": "CONFLICT", "message": "%d placement conflict(s); nothing was placed" % conflict_count}
        return _tool_text(payload, is_error=True)
    response = _rpc("place_buildings", {"items": plan["items"], "force": force})
    if not response.get("ok"):
        payload["ok"] = False
        payload["error"] = response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}
        return _tool_text(payload, is_error=True)
    result = response.get("result") or {}
    payload["succeeded"] = result.get("succeeded")
    payload["failed"] = result.get("failed")
    payload["results"] = result.get("results")
    return _tool_text(payload)


# --------------------------------------------------------------------------- #
# Throughput measurement + end-to-end parallel line (split -> bus -> merge)
# --------------------------------------------------------------------------- #


def _call_measure_throughput(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("measure_throughput", arguments)
        seconds = args.get("seconds", 5)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0 or seconds > 120:
            raise ValueError("seconds must be a number in (0, 120]")
        z = _int_arg(args, "z", 0)
        x = _int_arg(args, "x", None)
        y = _int_arg(args, "y", None)
        cx = _int_arg(args, "chunk_x", None)
        cy = _int_arg(args, "chunk_y", None)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    mode = "hub"
    probe_params: Any = None
    if x is not None or y is not None:
        if x is None or y is None:
            return _tool_error("INVALID_ARGS", "give both x and y for a tile sample")
        mode = "tile"
        probe_params = {"x": x, "y": y, "z": z}
    elif cx is not None or cy is not None:
        if cx is None or cy is None:
            return _tool_error("INVALID_ARGS", "give both chunk_x and chunk_y for a chunk sample")
        mode = "chunk"
        probe_params = {"chunk_x": cx, "chunk_y": cy, "chunk_z": z}

    def sample() -> Any:
        if mode == "hub":
            g = _rpc("get_goals", {})
            if not g.get("ok"):
                return None, g.get("error") or {"code": "INTERNAL", "message": "get_goals failed"}
            result = g.get("result") or {}
            counts: Dict[str, int] = {}
            for h in result.get("hub_stored") or []:
                if isinstance(h, dict):
                    key = str(h.get("shape"))
                    counts[key] = counts.get(key, 0) + int(h.get("amount") or 0)
            return {"stored": counts, "total": sum(counts.values())}, None
        f = _rpc("flow_probe", dict(probe_params or {}))
        if not f.get("ok"):
            return None, f.get("error") or {"code": "INTERNAL", "message": "flow_probe failed"}
        result = f.get("result") or {}
        counts = {str(k): int(v) for k, v in (result.get("item_counts") or {}).items()}
        fluids = [{"fluid": fl.get("fluid"), "liters": fl.get("liters")} for fl in (result.get("fluids") or []) if isinstance(fl, dict)]
        return {"items": counts, "total": sum(counts.values()), "fluids": fluids}, None

    before, err = sample()
    if err is not None:
        return _tool_text({"ok": False, "error": err}, is_error=True)
    t0 = time.time()
    time.sleep(float(seconds))
    after, err = sample()
    dt = time.time() - t0
    if err is not None:
        return _tool_text({"ok": False, "error": err}, is_error=True)

    if mode == "hub":
        b_map, a_map = before["stored"], after["stored"]
        delta = {k: a_map.get(k, 0) - b_map.get(k, 0) for k in sorted(set(b_map) | set(a_map))}
        total_delta = after["total"] - before["total"]
        return _tool_text({
            "ok": True, "mode": "hub", "seconds_requested": seconds, "elapsed": round(dt, 2),
            "item_delta": delta, "rates_per_sec": {k: round(v / dt, 3) for k, v in delta.items()},
            "total_delta": total_delta, "total_per_sec": round(total_delta / dt, 3),
            "before": before["stored"], "after": after["stored"],
            "note": "hub storage only grows for delivery rates; use a tile/chunk sample to watch intermediate flow",
        })
    b_map, a_map = before["items"], after["items"]
    delta = {k: a_map.get(k, 0) - b_map.get(k, 0) for k in sorted(set(b_map) | set(a_map))}
    total_delta = after["total"] - before["total"]
    payload: Dict[str, Any] = {
        "ok": True, "mode": mode, "seconds_requested": seconds, "elapsed": round(dt, 2),
        "item_delta": delta, "rates_per_sec": {k: round(v / dt, 3) for k, v in delta.items()},
        "total_delta": total_delta, "total_per_sec": round(total_delta / dt, 3),
        "before": before["items"], "after": after["items"],
        "note": "queue delta over the window: >0 = accumulating (downstream blocked/slow), <0 = draining, ~0 = steady queue (either flowing at constant rate or fully stalled). For delivery rate use the hub mode (nothing/seconds) or sample a sink accumulator.",
    }
    if mode == "chunk":
        payload["fluid_before"] = before.get("fluids") or []
        payload["fluid_after"] = after.get("fluids") or []
    return _tool_text(payload)


def plan_parallel_line(lanes: int, x: int, y: int, bus_length: int = 4, z: int = 0, direction: str = "E") -> Dict[str, Any]:
    """End-to-end straight parallel line: entry stream -> split cascade -> N lanes -> merge cascade -> exit stream.

    (x, y) is the anchor tile of the split cascade (top/first lane tile, same convention as plan_split).
    """
    if not isinstance(lanes, int) or isinstance(lanes, bool) or lanes < 2 or lanes > 16:
        raise ValueError("lanes must be 2..16")
    if not isinstance(bus_length, int) or isinstance(bus_length, bool) or bus_length < 1 or bus_length > 200:
        raise ValueError("bus_length must be 1..200")
    if direction not in _DIR_INDEX:
        raise ValueError("direction must be one of E, S, W, N")
    rot = _DIR_INDEX[direction]
    n = lanes
    cells: Dict[Any, Any] = {}
    for key, val in _split_cells(n).items():
        cells[key] = val
    bus_start = 2 * n - 2
    bus_end = bus_start + bus_length - 1
    for i in range(n):
        for c in range(bus_start, bus_end + 1):
            cells[(c, i)] = (_BELT_FORWARD, 0)
    merge_local_x = bus_end + 1
    for (c, r), val in _merge_cells(n).items():
        key = (merge_local_x + c, r)
        if key in cells:
            raise ValueError("internal overlap in parallel line layout at %r" % (key,))
        cells[key] = val
    items: List[Dict[str, Any]] = []
    for (c, r), (definition, r0) in sorted(cells.items()):
        ox, oy = world_view.rotate_offset(c, r, rot)
        items.append({"x": x + ox, "y": y + oy, "z": z, "rotation": (r0 + rot) % 4, "definition": definition})

    def to_global(c: int, r: int) -> Any:
        ox, oy = world_view.rotate_offset(c, r, rot)
        return x + ox, y + oy

    ex, ey = to_global(-1, n - 1)
    ox_, oy_ = to_global(merge_local_x + 2 * n - 3, n - 1)
    xs = [i["x"] for i in items]
    ys = [i["y"] for i in items]
    return {
        "items": items, "lanes": n, "bus_length": bus_length, "direction": direction,
        "entry": {"x": ex, "y": ey, "direction": direction},
        "exit": {"x": ox_, "y": oy_, "direction": direction},
        "bounds": {"min_x": min(xs), "min_y": min(ys), "max_x": max(xs), "max_y": max(ys)},
        "port_note": ("single stream flowing %s must already arrive INTO `entry` (an existing belt/port tile whose output feeds "
                      "the first splitter; not part of the generated items); the merged single stream leaves the last merger into "
                      "`exit` (place a belt or port sender there or let it feed the next machine)") % direction,
    }


def _call_plan_parallel_line(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_parallel_line", arguments)
        lanes = _int_arg(args, "lanes", None)
        x = _int_arg(args, "x")
        y = _int_arg(args, "y")
        bus_length = _int_arg(args, "bus_length", 4)
        z = _int_arg(args, "z", 0)
        shift = _int_arg(args, "shift", None)
        search = _int_arg(args, "search", 4)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    if lanes is None:
        demand = args.get("demand")
        lane_rate = args.get("lane_rate")
        if demand is None or lane_rate is None:
            return _tool_error("INVALID_ARGS", "give lanes, or both demand and lane_rate")
        try:
            demand_v, rate_v = float(demand), float(lane_rate)
        except (TypeError, ValueError):
            return _tool_error("INVALID_ARGS", "demand and lane_rate must be numbers")
        if demand_v <= 0 or rate_v <= 0:
            return _tool_error("INVALID_ARGS", "demand and lane_rate must be > 0")
        lanes = max(2, min(16, int(math.ceil(demand_v / rate_v - 1e-9))))
    if lanes < 2 or lanes > 16:
        return _tool_error("INVALID_ARGS", "lanes must be 2..16")
    if x is None or y is None:
        return _tool_error("INVALID_ARGS", "x and y (anchor tile) are required")
    direction = args.get("direction") or "E"
    if direction not in _DIR_INDEX:
        return _tool_error("INVALID_ARGS", "direction must be one of E, S, W, N")
    if bus_length is None or bus_length < 1 or bus_length > 200:
        return _tool_error("INVALID_ARGS", "bus_length must be 1..200")
    search = 0 if search is None or search < 0 else search
    check_enabled = args.get("check", True)
    check_enabled = True if check_enabled is None else bool(check_enabled)
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    force = args.get("force", True)
    force = True if force is None else bool(force)
    rot = _DIR_INDEX[direction]
    # shifting moves the whole line sideways toward the lane-spread side (base +y before rotation)
    if shift is not None:
        candidates = [shift]
    else:
        candidates = [0]
        for k in range(1, search + 1):
            candidates.extend([k, -k])
    tried: List[Any] = []
    chosen = None
    for cand in candidates:
        ox, oy = world_view.rotate_offset(0, cand, rot)
        plan = plan_parallel_line(lanes, x + ox, y + oy, bus_length, z, direction)
        if not check_enabled:
            tried.append({"shift": cand, "conflict_count": 0})
            chosen = {"shift": cand, "plan": plan, "check": None, "warnings": [], "touched": []}
            break
        check, warnings, touched = _preflight_entities(plan["items"])
        conflict_count = 0 if check is None else int(check.get("conflict_count", 0))
        tried.append({"shift": cand, "conflict_count": conflict_count})
        if conflict_count == 0:
            chosen = {"shift": cand, "plan": plan, "check": check, "warnings": warnings, "touched": touched}
            break
        if chosen is None or (chosen.get("check") is not None and conflict_count < int(chosen["check"].get("conflict_count", 0))):
            chosen = {"shift": cand, "plan": plan, "check": check, "warnings": warnings, "touched": touched}
    assert chosen is not None
    plan = chosen["plan"]
    check = chosen["check"]
    conflict_count = 0 if check is None else int(check.get("conflict_count", 0))
    valid = check is None or conflict_count == 0
    payload: Dict[str, Any] = {
        "ok": True, "lanes": lanes, "bus_length": bus_length, "direction": direction,
        "anchor": {"x": x, "y": y, "z": z}, "shift_used": chosen["shift"], "candidates_tried": tried,
        "valid": valid, "conflict_count": conflict_count, "conflicts": (check or {}).get("conflicts", []),
        "entry": plan["entry"], "exit": plan["exit"], "port_note": plan["port_note"],
        "item_count": len(plan["items"]), "items": plan["items"], "bounds": plan["bounds"],
        "warnings": chosen["warnings"], "islands_checked": chosen["touched"], "dry_run": dry_run,
    }
    if dry_run:
        return _tool_text(payload)
    if not valid:
        payload["ok"] = False
        payload["error"] = {"code": "CONFLICT", "message": "%d placement conflict(s); nothing was placed" % conflict_count}
        return _tool_text(payload, is_error=True)
    response = _rpc("place_buildings", {"items": plan["items"], "force": force})
    if not response.get("ok"):
        payload["ok"] = False
        payload["error"] = response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}
        return _tool_text(payload, is_error=True)
    result = response.get("result") or {}
    payload["succeeded"] = result.get("succeeded")
    payload["failed"] = result.get("failed")
    payload["results"] = result.get("results")
    return _tool_text(payload)


TEXT_TOOLS = (
    "render_map",
    "check_connections",
    "trace_flow",
    "list_designs",
    "get_design",
    "export_design",
    "place_design",
    "build_path",
    "plan_bus",
    "plan_merge",
    "plan_split",
    "measure_throughput",
    "plan_parallel_line",
)


def _call_text_tool(name: str, arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if name == "render_map":
        return _call_render_map(arguments)
    if name == "check_connections":
        return _call_check_connections(arguments)
    if name == "trace_flow":
        return _call_trace_flow(arguments)
    if name == "list_designs":
        return _call_list_designs(arguments)
    if name == "get_design":
        return _call_get_design(arguments)
    if name == "export_design":
        return _call_export_design(arguments)
    if name == "place_design":
        return _call_place_design(arguments)
    if name == "build_path":
        return _call_build_path(arguments)
    if name == "plan_bus":
        return _call_plan_bus(arguments)
    if name == "plan_merge":
        return _call_plan_merge_split("merge", arguments)
    if name == "plan_split":
        return _call_plan_merge_split("split", arguments)
    if name == "measure_throughput":
        return _call_measure_throughput(arguments)
    if name == "plan_parallel_line":
        return _call_plan_parallel_line(arguments)
    return _tool_error("UNKNOWN_TOOL", "unknown tool '%s'" % name)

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

    if name in TEXT_TOOLS:
        return _call_text_tool(name, arguments)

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
                    "Work from TEXT, not screenshots: the text tools give the same map, wiring and flow facts a screenshot would, "
                    "plus exact coordinates and connector data a screenshot cannot. Only call capture_screenshot as a last resort. "
                    "Recommended flow: shapez2_status -> get_game_state -> get_goals (target shapes) -> get_resources (shape/fluid "
                    "patches on the map) -> get_island_catalog + place_islands (platforms on free chunks) -> get_island_tiles or "
                    "render_map (ASCII view of an island/box at layer z: terrain # n . space + building glyphs with rotation arrows) -> "
                    "get_building_catalog + get_building_info (footprint/connectors/rotation) -> place_buildings / delete_buildings -> "
                    "check_connections (unmatched output connectors with reasons) and trace_flow (follow item flow from a tile) -> "
                    "probe_flow (LIVE contents: items and fluid actually inside a building or a space-belt/pipe chunk; use it to confirm a line "
                    "moves after you build it) -> #measure_throughput -> build_path / plan_bus (1 or N parallel lanes along waypoints, auto-shift to the first "
                    "conflict-free spot; demand-driven lanes = ceil(demand/lane_rate)) / plan_merge / plan_split (Merger2To1L / Splitter1To2L cascades) / "
                    "plan_parallel_line (split->N-lane bus->merge in one end-to-end call) -> "
                    "set_simulation_speed -> poll get_goals (hub stored shapes). Design library: list_designs / get_design (validate + "
                    "ASCII render) / place_design (dry_run default true, preflight against terrain then place_buildings) / export_design "
                    "(copy the live buildings in an island or box into knowledge/designs/<id>). Use analyze_shape to decode target shape "
                    "codes and get_shape_legend for live part/color codes, set_camera to aim the view, undo/redo to step the game's own "
                    "action history. Coordinates are global tile coordinates (x, y, z layer), chunks are 20x20 tiles (chunk = "
                    "floor(tile / 20)); rotation 0=East, 1=South, 2=West, 3=North (clockwise on screen, +x East, +y South). Shape codes "
                    "look like 'CuCuCuCu' or 'RbRbRbRb:CrCrCrCr' (layers split by ':', each layer = pairs of shape+color quadrants "
                    "TR,BR,BL,TL; '--' = empty; C=Circle, R=Rectangle, S=Star, W=Diamond, P=Pin, c=Crystal; u=uncolored, r=red, "
                    "g=green, b=blue, y=yellow, c=cyan, m=magenta, w=white, k=black). All tools return JSON text. An in-game HUD "
                    "(draggable, collapsible, top-center by default) shows the AI connection state: green dot = this server is sending "
                    "heartbeats, red = not connected, amber = paused. The player can press [暂停 AI]/[恢复 AI] in the HUD; while paused "
                    "every write tool fails with error code AI_PAUSED until set_ai_paused(false) or the player resumes."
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
