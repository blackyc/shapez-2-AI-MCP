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
import game_capabilities
import shape_recipes
import machine_routes
import signal_devices
import acceleration
import route_engine
import factory

SERVER_NAME = "shapez2-ai"
SERVER_VERSION = "0.0.9"
RELEASE_VERSION = "0.0.1"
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
        "set_acceleration",
        "Automatic/manual simulation acceleration overlay. HUD arrow cycles 》 (2x), 》》 (5x), 》》》 (10x); when off, the dim single arrow is an idle cue and a click starts at 2x. "
        "mode=auto (default) lets the AI pick a tier from workload and live map size; use workload=production while "
        "waiting for lines/hub goals, build or diagnose for construction checks, and measure/inspect to turn acceleration "
        "off so throughput readings match baseline speed. mode=off restores the player's original speed; mode=status only "
        "reads state; explicit 2x/5x/10x overrides auto. Never unpauses a paused game.",
        {
            "mode": {"type": "string", "enum": ["auto", "off", "status", "2x", "5x", "10x"], "description": "Default auto."},
            "workload": {"type": "string", "enum": ["production", "build", "measure", "inspect", "diagnose"], "description": "Workload hint used by mode=auto (default production)."},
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
        "place_buildings (all-or-nothing per item, results listed). Existing buildings on the path make placement fail per tile. "
        "Preflight reports dangling head/tail transport connectors (orphan_count/orphan_endpoints) and refuses an actual placement "
        "that would occupy another building's open exit without a compatible receiver (EXIT_BLOCKED) or leave an unconnected "
        "route end (ORPHANED_ROUTE; pass allow_open_ends=true only for an intentional stub).",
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
            "orphan_check": {"type": "boolean", "description": "Overlay with live buildings and check dangling transport ends / blocked exits (default true)."},
            "allow_open_ends": {"type": "boolean", "description": "Allow intentional dangling path ends when actually placing (default false)."},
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
        "plan_overpass",
        "Layered z-crossing (lift bridge) for 1..16 parallel lanes of belts or pipes in one call. Every lane climbs from base "
        "layer z to z+1, runs `span` straight deck tiles on z+1 directly above the base-layer obstacle(s), then descends back "
        "to z. (x,y) is lane 0's first bridged base-layer tile; lane i starts i*spacing tiles toward `side` (left default, "
        "relative to travel `direction` E/S/W/N). Belts use Lift1UpForward/Lift1DownForward; pipes use PipeUpForward for both "
        "directions (down lift placed on the base layer with rotation+2). Returns `top_z`, `lane_ports` (per-lane anchor, "
        "entry and exit), `entry` (base-layer tile 2 steps before the lane anchor where the incoming stream must arrive INTO), "
        "`exit` (base-layer tile just after the descending lift), bounds and items. The generated items leave the base-layer "
        "tiles under the deck free for a perpendicular line on layer z. Live placement preflight is on by default; dry_run "
        "default true, false places everything with one place_buildings.",
        {
            "kind": {"type": "string", "enum": ["belt", "pipe"], "description": "Lane medium (default belt)."},
            "lanes": {"type": "integer", "description": "Parallel lanes 1..16 (default 1)."},
            "span": {"type": "integer", "description": "Number of straight deck tiles on layer z+1, i.e. base-layer tiles bridged per lane (default 1, 1..64)."},
            "x": {"type": "integer", "description": "Anchor x of lane 0's first bridged base-layer tile."},
            "y": {"type": "integer", "description": "Anchor y of lane 0's first bridged base-layer tile."},
            "direction": {"type": "string", "enum": ["E", "S", "W", "N"], "description": "Travel direction of all lanes (default E)."},
            "z": {"type": "integer", "description": "Base building layer on the ground (default 0); deck sits on z+1."},
            "spacing": {"type": "integer", "description": "Tile gap between adjacent lane anchors (default 1, 1..16)."},
            "side": {"type": "string", "enum": ["left", "right"], "description": "Side from the travel direction toward which extra lanes extend (default left)."},
            "check": {"type": "boolean", "description": "Run live placement preflight across layer z and z+1 (default true)."},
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
    _tool(
        "plan_line_array",
        "Parallel factory deployment in ONE call: treat an already planned/validated production line (machine items plus any "
        "belts in one blueprint) as a template and clone it along lattice offsets into a preflighted batch. Decide the line "
        "count from resource/IO demand via demand + capacity_per_line (count = ceil(demand / capacity_per_line)), or pass "
        "count with step=[dx,dy] for evenly pitched copies, or explicit offsets. Returns every expanded item with copy index. "
        "dry_run defaults to true; false live-preflights against occupied terrain/exits and deploys the whole batch with one "
        "place_buildings. On conflicts nothing is placed. Cloning geometry does not synthesize missing IO/recipe connections: "
        "include complete self-contained source-to-sink lines in items. Use cleanup_orphans or adjust_lines to retire old lines.",
        {
            "items": {"type": "array", "description": "Base line blueprint: [{definition,x,y,z?,rotation?}]. Must be self-contained and not overlap its own copies.",
                      "items": {"type": "object", "properties": {"definition": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"}, "z": {"type": "integer"}, "rotation": {"type": "integer", "enum": [0, 1, 2, 3]}}, "required": ["definition", "x", "y"]}},
            "count": {"type": "integer", "description": "Copies, 1..64. Optional if demand + capacity_per_line given."},
            "demand": {"type": "number", "description": "Required rate; count = ceil(demand/capacity_per_line)."},
            "capacity_per_line": {"type": "number", "description": "Measured or nominal rate of one complete template line."},
            "step": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2, "description": "Copy k offset = k * [dx,dy], default [0,0] when explicit offsets used."},
            "offsets": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}, "description": "Explicit distinct [dx,dy] offsets (length must equal count)."},
            "check": {"type": "boolean", "description": "Live placement preflight (default true)."},
            "dry_run": {"type": "boolean", "description": "Plan only by default; false places the preflighted batch in one call."},
            "force": {"type": "boolean", "description": "Passed to place_buildings (default true)."},
        },
        required=["items"],
    ),
    _tool(
        "adjust_lines",
        "Retire outdated factory lines and deploy a replacement batch as one explicit adjustment. delete_ids removes old "
        "machines/belts; items is the full replacement blueprint or expanded batch. Checks replacement items while ignoring "
        "the tiles of delete_ids, so a redesigned line can reuse the old footprint. dry_run (default true) reports both phases "
        "without changing the game. Live: deletes first, then places all replacement items. Nothing is deleted if the planned "
        "replacement fails the simulated preflight. If deletion succeeds but placement transport fails, error includes "
        "deletion_completed=true; inspect live state before retrying. A delete response with the wrong actual deleted count stops before placement. "
        "After deletion/replacement, newly orphaned OLD remnants created by this adjustment are cascaded automatically "
        "under auto_cleanup; pre-existing stray orphans and newly deployed items are not swept. Use cleanup_orphans explicitly for unrelated leftovers.",
        {
            "delete_ids": {"type": "array", "items": {"type": "string"}, "description": "Distinct building ids of obsolete lines/modules to delete."},
            "items": {"type": "array", "description": "Replacement building placements [{definition,x,y,z?,rotation?}] (omit/empty for delete-only).",
                      "items": {"type": "object", "properties": {"definition": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"}, "z": {"type": "integer"}, "rotation": {"type": "integer", "enum": [0, 1, 2, 3]}}, "required": ["definition", "x", "y"]}},
            "dry_run": {"type": "boolean", "description": "Preview both phases without deleting/placing (default true); false executes."},
            "force": {"type": "boolean", "description": "Passed to delete_buildings and place_buildings (default true)."},
        },
    ),
    _tool(
        "cleanup_orphans",
        "Cascade-clean dangling passive transport (belts/pipes/lifts). Each round removes only tiles reported as unmatched by "
        "analyze_orphans, re-indexes remaining connectors, and repeats so removing a dangling tail also removes its newly "
        "orphaned predecessors. Never targets machines, only passive transport. dry_run defaults to true and simulates the "
        "full cascade without changing the game; false deletes round-by-round via delete_buildings, checking that every batch was actually deleted. "
        "max_delete caps total removed ids (default 1000) and refuses a batch that would exceed it; max_rounds (default 8) bounds work. "
        "For automatic cleanup limited to old remnants of a line adjustment, use adjust_lines instead.",
        {
            "dry_run": {"type": "boolean", "description": "Simulate cascade only (default true); false deletes live."},
            "max_rounds": {"type": "integer", "description": "Maximum analysis/deletion rounds 1..64 (default 8)."},
            "max_delete": {"type": "integer", "description": "Maximum total orphan tiles to remove 1..5000 (default 1000)."},
        },
    ),
    _tool(
        "audit_game_tools",
        "Whitebox coverage audit of gameplay tools: scanned C# tool simulation classes (authoritative source:line), the runtime building catalog mapped into capability families, and the exact MCP tools available for each family. Use refresh=true to re-scan the exported game source; otherwise reads knowledge/audit/game_tools.json. Returns coverage_level dedicated_geometry_planners+generic or generic_only, plus explicit configuration/verification gaps. Generic placement is never reported as a dedicated recipe, signal-logic or train control implementation.",
        {
            "refresh": {"type": "boolean", "description": "Re-scan exported C# and rebuild the checked-in audit report (default false: load snapshot)."},
            "source_root": {"type": "string", "description": "Exported Scripts directory or its parent (only with refresh; defaults to SHAPEZ2_EXPORT_ROOT)."},
            "family": {"type": "string", "description": "Optional capability family filter, e.g. belts_transport, fluids, signals_logic."},
            "include_types": {"type": "boolean", "description": "Include whitebox simulation type records with source:line evidence (default false)."},
            "include_definitions": {"type": "boolean", "description": "Include per-family runtime building definition ids (default false)."},
        },
    ),
    _tool(
        "find_game_tools",
        "Find gameplay tools/buildings by need, name, family or definition, with purpose, typical usage, explicit MCP support level and gaps. Covers every runtime building group, including tools not yet unlocked and virtual/internal variants. Generic placement is labelled generic_only, not dedicated recipe/configuration support. Set live=true to overlay current-save availability from the game's own AllowBuildingGroup rule; it is read-only and unavailable offline.",
        {
            "query": {"type": "string", "description": "Optional space-separated search words across Chinese/English labels, purpose, tags and definitions, e.g. '切割' or 'stacker'."},
            "family": {"type": "string", "description": "Optional family: belts_transport, shape_processing, fluids, signals_logic, extraction_storage, trains_space, sandbox_sources, other."},
            "group": {"type": "string", "description": "Exact runtime building group id (e.g. StackerDefaultVariant)."},
            "definition": {"type": "string", "description": "Exact runtime definition id (e.g. StackerDefaultInternalVariant)."},
            "support": {"type": "string", "enum": ["dedicated", "generic"], "description": "Filter by MCP support level prefix."},
            "requested_dedicated": {"type": "boolean", "description": "Filter groups the user explicitly requested for dedicated MCP support."},
            "unlocked": {"type": "boolean", "description": "With live=true, filter by current-save building-group availability (available vs locked/unavailable)."},
        },
    ),
     _tool(
         "plan_goal_recipes",
         "Read the active research goals (or a supplied offline goals snapshot), decode target shape codes and run the bounded basic recipe planner for each unfinished cost. Supports one/two-layer stack goals; complex shapes return UNSUPPORTED_COMPLEX_RECIPE. Read-only: never places buildings or claims unlock/port verification.",
         {
             "goals": {"type": "object", "description": "Optional fixed get_goals result or full {ok,result:{...}} envelope for offline reproducible planning."},
             "resources": {"type": "array", "items": {"type": "string"}, "description": "Available raw shapes; omitted = cached live_resources.json."},
             "colors": {"type": "array", "items": {"type": "string"}, "description": "Available fluid color letters."},
             "include_done": {"type": "boolean", "description": "Include already-completed research costs (default false)."},
             "max_targets": {"type": "integer", "description": "Target evaluation cap (default 20, max 100)."},
             "max_steps": {"type": "integer", "description": "Bounded recipe depth (default 8)."},
             "max_states": {"type": "integer", "description": "State cap (default 1500, max 10000)."},
         },
     ),
    _tool(
        "query_shape_recipe",
        "Offline shape algebra checked against the exported game scripts. action=analyze describes layers; rotate turns each quadrant clockwise by amount (-1, 0, 1, 2); cut returns full-cutter left/right (or HalfCutter right only) with original quadrant positions; stack appends upper above lower; paint applies a uniform fluid color to one layer. This is a recipe model, not a placement guarantee.",
        {
            "action": {"type": "string", "enum": ["analyze", "rotate", "cut", "stack", "paint"], "description": "Shape operation to query."},
            "shape": {"type": "string", "description": "Bottom-first shape code, layers separated by colon, e.g. RbRbRbRb:CrCrCrCr."},
            "upper": {"type": "string", "description": "Upper shape for action=stack."},
            "amount": {"type": "integer", "enum": [-1, 0, 1, 2], "description": "Clockwise quarter-turn count for rotate (default 1)."},
            "mode": {"type": "string", "enum": ["full", "half"], "description": "Cutter kind for cut (default full)."},
            "side": {"type": "string", "enum": ["left", "right"], "description": "Full cutter output half (default right); half cutter only permits right."},
            "color": {"type": "string", "description": "One fluid color letter for paint, e.g. r or b."},
        },
        required=["action", "shape"],
    ),
    _tool(
        "plan_shape_recipe",
        "Find a bounded offline recipe from raw one-layer shapes (and optional fluid colors) to a target shape. Returns an execution-ordered dataflow of extract/rotate/cut/stack/paint operations and machine definitions, or NO_RECIPE_PATH with limits and reached sample. Does not verify unlocks, orientation, port wiring, rates, or live availability.",
        {
            "target": {"type": "string", "description": "Desired bottom-first shape code."},
            "resources": {"type": "array", "items": {"type": "string"}, "description": "Available raw shapes; omitted = shapes in cached live_resources.json."},
            "colors": {"type": "array", "items": {"type": "string"}, "description": "Available fluid color letters for optional uniform one-layer painting."},
            "max_steps": {"type": "integer", "description": "Bounded transform depth (default 8)."},
            "max_states": {"type": "integer", "description": "State cap (default 1500, max 10000)."},
        },
        required=["target"],
    ),
    _tool(
        "plan_machine_connection",
        "Plan a short same-layer belt connection between two placed/planned machines using live typed ports (item_out -> item_in), directional flow tracing and collision/orphan preflight. Use explicit source_port/sink_port for cutter/stacker ports; via bends are checked for direction. Machine coordinates are read-only descriptors here. dry_run=false places the whole verified plan only when preflight is clean. Not a general routing solver; lifts/other layers and fluid/duct links are unsupported.",
        {
            "source": {"type": "object", "description": "Placed machine descriptor: {definition,x,y,z?,rotation?}. No RPC placement is done for the descriptors."},
            "sink": {"type": "object", "description": "Placed machine descriptor: {definition,x,y,z?,rotation?}."},
            "source_port": {"type": ["string", "integer"], "description": "Optional source item output role or raw connector index when ambiguous (e.g. cutter left/right, stacker output)."},
            "sink_port": {"type": ["string", "integer"], "description": "Optional sink item input role or raw connector index (e.g. cutter input, stacker lower/upper)."},
            "via": {"type": "array", "description": "Optional orthogonally connected intermediate {x,y,z?} points on the same belt layer.", "items": {"type": "object"}},
            "check": {"type": "boolean", "description": "Run collision/orphan preflight (default true)."},
            "dry_run": {"type": "boolean", "description": "Default true. false places endpoints + belts together after zero-conflict, zero-orphan preflight."},
            "force": {"type": "boolean", "description": "Passed to place_buildings after preflight passes (default true)."},
        },
        required=["source", "sink"],
    ),
    _tool(
        "plan_extractor_connection",
        "Plan an extractor on a shape resource patch and a typed directional belt to a consuming machine. Reads live resource patch bounds from get_resources for the anchor, then uses the same preflight/tracing as plan_machine_connection. Refuses NOT_ON_RESOURCE, wrong/missing ports and blocked or orphan routes. dry_run=false places extractor and belts together only after clean preflight. Does not claim live throughput.",
        {
            "x": {"type": "integer", "description": "Extractor anchor tile x."},
            "y": {"type": "integer", "description": "Extractor anchor tile y."},
            "z": {"type": "integer", "description": "Extractor/belt layer (default 0)."},
            "rotation": {"type": ["integer", "string"], "description": "Extractor rotation 0..3 or E,S,W,N (default 0)."},
            "resource": {"type": "string", "description": "Optional expected canonical resource shape to disambiguate overlapping resource patches."},
            "sink": {"type": "object", "description": "Placed consumer descriptor {definition,x,y,z?,rotation?}."},
            "sink_port": {"type": ["string", "integer"], "description": "Optional item input role/index when ambiguous (e.g. stacker lower/upper)."},
            "via": {"type": "array", "description": "Optional orthogonally connected same-layer waypoints.", "items": {"type": "object"}},
            "check": {"type": "boolean", "description": "Run collision/orphan preflight (default true)."},
            "dry_run": {"type": "boolean", "description": "Default true; false places verified plan together."},
            "force": {"type": "boolean", "description": "Passed to place_buildings after preflight passes (default true)."},
        },
        required=["x", "y", "sink"],
    ),
    _tool(
        "plan_cutter",
        "Dedicated full or half cutter planner. Returns live rotated item ports and optional shape effects (full: explicit left/right providers; half: right-only, left discarded). With optional feed_from and outputs, plans typed belt connections around one cutter, preflights shared graph and only places if all zero-conflict/zero-orphan. Without routes it plans (or places) just the cutter. Not general routing; live success/throughput is not implied.",
        {
            "mode": {"type": "string", "enum": ["full", "full_mirrored", "half"], "description": "Cutter variant (default full). full_mirrored is the rotated/mirrored footprint variant, not a recipe rotation."},
            "rotation": {"type": "integer", "description": "Rotation 0..3 E,S,W,N (default 0)."},
            "input_shape": {"type": "string", "description": "Optional shape code for predicted left/right shape effects."},
            "x": {"type": "integer", "description": "Cutter origin x (default 0)."},
            "y": {"type": "integer", "description": "Cutter origin y (default 0)."},
            "z": {"type": "integer", "description": "Cutter layer (default 0)."},
            "feed_from": {"type": "object", "description": "Optional upstream machine {machine:{definition,x,y,z?,rotation?},port?,via?}; connects into cutter input."},
            "outputs": {"type": "array", "description": "Optional [role,machine,port?,via?] objects. role=left/right for full; only right for half.", "items": {"type": "object"}},
            "check": {"type": "boolean", "description": "Run collision/orphan preflight (default true)."},
            "dry_run": {"type": "boolean", "description": "Default true; false places verified network together."},
            "force": {"type": "boolean", "description": "Passed to place_buildings after preflight passes (default true)."},
        },
        required=[],
    ),
    _tool(
        "inspect_display",
        "Read-only DisplayDefault single-tile readback at an occupied coordinate. Returns the runtime DisplaySimulation.LastInput signal (type, text, truthy, value when present). This device has no persistent writable configuration; instead of inventing a setting it explicitly reports that boundary. Wrong building, absent simulation or bridge errors return structured failures.",
        {"x": {"type": "integer", "description": "Global tile x of the placed display."}, "y": {"type": "integer", "description": "Global tile y."}, "z": {"type": "integer", "description": "Building layer (default 0)."}},
        required=["x", "y"],
    ),
    _tool(
        "inspect_controlled_signal_receiver",
        "Read-only ControlledSignalReceiver runtime readback (plain or Mirrored definition). Returns LastControlSignal and LastOutputSignal and the raw opaque GlobalSignalReceiverConfiguration.ChannelId.Uid (no inferred channel type/index). That legacy field is not used by this simulation: the control signal dynamically selects the output channel. No static write is offered because it would not retarget output. Requires the v0.0.6 bridge signal_probe; wrong definitions and absent fields return explicit errors.",
        {"x": {"type": "integer", "description": "Global tile x of the placed controlled receiver."}, "y": {"type": "integer", "description": "Global tile y."}, "z": {"type": "integer", "description": "Building layer (default 0)."}},
        required=["x", "y"],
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
    "build_path": ["kind", "points", "z", "dry_run", "force", "orphan_check", "allow_open_ends"],
    "plan_bus": ["kind", "lanes", "demand", "lane_rate", "points", "z", "spacing", "side", "shift", "search", "check", "dry_run", "force"],
    "plan_merge": ["lanes", "x", "y", "z", "direction", "check", "dry_run", "force"],
    "plan_split": ["lanes", "x", "y", "z", "direction", "check", "dry_run", "force"],
    "plan_parallel_line": ["lanes", "demand", "lane_rate", "x", "y", "bus_length", "direction", "z", "shift", "search", "check", "dry_run", "force"],
    "plan_overpass": ["kind", "lanes", "span", "x", "y", "direction", "z", "spacing", "side", "check", "dry_run", "force"],
    "measure_throughput": ["seconds", "x", "y", "z", "chunk_x", "chunk_y"],
    "set_acceleration": ["mode", "workload"],
    "plan_line_array": ["items", "count", "demand", "capacity_per_line", "step", "offsets", "check", "dry_run", "force"],
    "adjust_lines": ["delete_ids", "items", "dry_run", "force"],
    "cleanup_orphans": ["dry_run", "max_rounds", "max_delete"],
    "audit_game_tools": ["refresh", "source_root", "family", "include_types", "include_definitions"],
    "find_game_tools": ["query", "family", "group", "definition", "support", "requested_dedicated", "unlocked", "live"],
    "query_shape_recipe": ["action", "shape", "upper", "amount", "mode", "side", "color"],
    "plan_shape_recipe": ["target", "resources", "colors", "max_steps", "max_states"],
    "plan_goal_recipes": ["goals", "resources", "colors", "include_done", "max_targets", "max_steps", "max_states"],
    "plan_machine_connection": ["source", "sink", "source_port", "sink_port", "via", "check", "dry_run", "force"],
    "plan_extractor_connection": ["x", "y", "z", "rotation", "resource", "sink", "sink_port", "via", "check", "dry_run", "force"],
    "plan_cutter": ["mode", "rotation", "input_shape", "x", "y", "z", "feed_from", "outputs", "check", "dry_run", "force"],
    "inspect_display": ["x", "y", "z"],
    "inspect_controlled_signal_receiver": ["x", "y", "z"],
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
    orphan_report = world_view.analyze_orphans(buildings, infos, scope_ids)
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
        "orphan_count": orphan_report["orphan_count"],
        "orphan_building_count": orphan_report["orphan_building_count"],
        "orphan_roles": orphan_report["orphan_roles"],
        "orphan_free": orphan_report["orphan_free"],
        "orphan_endpoints": orphan_report["orphan_endpoints"],
        "warnings": _dedupe_warnings(info_warnings + audit["warnings"] + orphan_report["warnings"]),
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
    requested_items = plan["items"]
    auto_reroute = args.get("auto_reroute", True)
    auto_reroute = True if auto_reroute is None else bool(auto_reroute)
    reroute_note = None
    rerouted = False
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    orphan_check = args.get("orphan_check", True)
    orphan_check = True if orphan_check is None else bool(orphan_check)
    allow_open_ends = bool(args.get("allow_open_ends", False))
    payload: Dict[str, Any] = {
        "ok": True, "kind": kind, "z": z, "dry_run": dry_run,
        "path_length": plan["path_length"], "turns": plan["turns"],
        "items": plan["items"],
    }
    if orphan_check:
        check, warnings, touched = _preflight_entities(plan["items"])
        exit_conflicts = [c for c in (check or {}).get("conflicts", []) if c.get("reason") == "blocks_exit"]
        payload.update({
            "orphan_count": int((check or {}).get("orphan_count", 0)),
            "orphan_endpoints": (check or {}).get("orphan_endpoints", []),
            "orphan_free": (check or {}).get("orphan_free", None),
            "orphan_roles": (check or {}).get("orphan_roles", {"head": 0, "tail": 0, "junction": 0}),
            "exit_conflict_count": len(exit_conflicts), "exit_conflicts": exit_conflicts,
            "warnings": warnings, "islands_checked": touched,
        })
        # Pull the route forward instead of stopping at the first blocked tile:
        # search around modules/open exits while preserving both endpoint headings.
        if auto_reroute and check is not None and int(check.get("conflict_count", 0)) > 0 and len(plan["items"]) >= 2:
            original_conflicts = int(check.get("conflict_count", 0))
            p0, p1 = plan["items"][0], plan["items"][1]
            pa, pb = plan["items"][-2], plan["items"][-1]
            def _heading(dx, dy):
                return next((d for d, v in world_view.DIR_VECTORS.items() if v == (dx, dy)), None)
            first_dir = _heading(p1["x"] - p0["x"], p1["y"] - p0["y"])
            last_dir = _heading(pb["x"] - pa["x"], pb["y"] - pa["y"])
            bridge_defs = set(machine_routes.BELT_DEFINITIONS) | {_LIFT1_UP_FORWARD, _LIFT1_DOWN_FORWARD, _PIPE_FORWARD, _PIPE_UP_FORWARD}
            ctx = _fetch_route_context(bridge_defs, (p0["x"], p0["y"]), (pb["x"], pb["y"]), layers=(0, 1)) if z == 0 and first_dir and last_dir else None
            path = route_engine.astar_route((p0["x"], p0["y"]), (pb["x"], pb["y"]), first_dir or "E", last_dir or "E",
                                            (ctx["blocked"] | ctx["protected"]) if ctx else set(), ctx["allowed"] if ctx else None) if ctx else None
            if path and len(path) >= 2:
                try:
                    candidate = plan_path(kind, [{"x": x, "y": y} for x, y in path], z)
                    new_check, new_warnings, new_touched = _preflight_entities(candidate["items"])
                    if new_check is not None and int(new_check.get("conflict_count", 0)) < int(check.get("conflict_count", 0)):
                        rerouted = True
                        plan = candidate
                        check, warnings, touched = new_check, new_warnings, new_touched
                        conflict_count = int(check.get("conflict_count", 0))
                        exit_conflicts = [c for c in check.get("conflicts", []) if c.get("reason") == "blocks_exit"]
                        payload.update({"path_length": plan["path_length"], "turns": plan["turns"], "items": plan["items"],
                                        "orphan_count": int(check.get("orphan_count", 0)), "orphan_endpoints": check.get("orphan_endpoints", []),
                                        "orphan_free": check.get("orphan_free"), "orphan_roles": check.get("orphan_roles", {}),
                                        "exit_conflict_count": len(exit_conflicts), "exit_conflicts": exit_conflicts,
                                        "warnings": warnings, "islands_checked": touched, "conflict_count": conflict_count,
                                        "conflicts": check.get("conflicts", [])})
                        reroute_note = {"reason": "avoid_obstacles", "original_conflicts": original_conflicts, "original_length": len(requested_items), "new_length": len(plan["items"])}
                except ValueError as exc:
                    reroute_note = {"reason": "reroute_rejected", "detail": str(exc)}
            else:
                reroute_note = {"reason": "no_base_route", "blocked_tiles": len(ctx["blocked"]) if ctx else None, "protected_exits": len(ctx["protected"]) if ctx else None}
            # Still blocked after ground detouring? A straight flyover can cross a boxed-in
            # corridor. Offer it only when it actually removes conflicts; never adopt
            # a candidate that fails preflight or silently drops endpoint tiles.
            current_conflicts = int(check.get("conflict_count", 0))
            if ctx and current_conflicts > 0 and z == 0 and first_dir == last_dir:
                dvec = world_view.DIR_VECTORS[first_dir]
                delta = (pb["x"] - p0["x"], pb["y"] - p0["y"])
                steps = delta[0] // dvec[0] if dvec[0] and dvec[1] == 0 and delta[0] % dvec[0] == 0 else (delta[1] // dvec[1] if dvec[1] and dvec[0] == 0 and delta[1] % dvec[1] == 0 else -1)
                variants = []
                bridge_reason = "not_straight"
                if steps >= 0 and (delta[0] * dvec[0] + delta[1] * dvec[1]) > 0:
                    line = [(p0["x"] + dvec[0] * i, p0["y"] + dvec[1] * i) for i in range(steps + 1)]
                    variants, bridge_reason = _lift_bridge_variants(kind, line, first_dir, ctx)
                for variant in variants:
                    try:
                        new_check, new_warnings, new_touched = _preflight_entities(variant["items"])
                    except Exception as exc:
                        reroute_note = dict(reroute_note, bridge_reason="preflight_error:%s" % exc)
                        break
                    new_conflicts = int((new_check or {}).get("conflict_count", 0)) if new_check is not None else current_conflicts
                    if new_check is None or new_conflicts >= current_conflicts:
                        continue
                    rerouted = True
                    plan = {"items": variant["items"], "path_length": len(variant["items"]), "turns": 0}
                    check, warnings, touched = new_check, new_warnings, new_touched
                    current_conflicts = new_conflicts
                    exit_conflicts = [c for c in check.get("conflicts", []) if c.get("reason") == "blocks_exit"]
                    payload.update({"path_length": plan["path_length"], "turns": 0, "items": plan["items"],
                                    "orphan_count": int(check.get("orphan_count", 0)), "orphan_endpoints": check.get("orphan_endpoints", []),
                                    "orphan_free": check.get("orphan_free"), "orphan_roles": check.get("orphan_roles", {}),
                                    "exit_conflict_count": len(exit_conflicts), "exit_conflicts": exit_conflicts,
                                    "warnings": warnings, "islands_checked": touched, "conflict_count": current_conflicts,
                                    "conflicts": check.get("conflicts", []), "bridge": variant["bridges"], "routing": "lift_overpass"})
                    reroute_note = {"reason": "lift_overpass", "original_conflicts": original_conflicts, "original_length": len(requested_items), "new_length": len(plan["items"]), "span": variant["bridges"][0]["span"]}
                    if current_conflicts == 0:
                        break
                if reroute_note.get("reason") != "lift_overpass":
                    reroute_note["bridge_reason"] = bridge_reason
            payload["reroute"] = reroute_note
            payload["original_path_length"] = len(requested_items)
        if payload["exit_conflicts"] and not dry_run:
            payload.update({"ok": False, "error": {"code": "EXIT_BLOCKED", "message": "%d existing exit(s) would be blocked; nothing was placed" % len(payload["exit_conflicts"])}})
            return _tool_text(payload, is_error=True)
        if payload["orphan_count"] and not dry_run and not allow_open_ends:
            payload.update({"ok": False, "error": {"code": "ORPHANED_ROUTE", "message": "%d dangling transport endpoint(s); connect both ends or pass allow_open_ends=true" % payload["orphan_count"]}})
            return _tool_text(payload, is_error=True)
    if dry_run:
        payload.update({"rerouted": rerouted})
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
_LIFT1_UP_FORWARD = "Lift1UpForwardInternalVariant"
_LIFT1_DOWN_FORWARD = "Lift1DownForwardInternalVariant"
_PIPE_FORWARD = "PipeForwardInternalVariant"
_PIPE_UP_FORWARD = "PipeUpForwardInternalVariant"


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


def plan_overpass(kind: str, lanes: int, x: int, y: int, direction: str = "E", span: int = 1, z: int = 0,
                  spacing: int = 1, side: str = "left") -> Dict[str, Any]:
    """Plan a layered z-crossing: each lane climbs at anchor-d, runs `span` deck tiles on z+1, descends at anchor+span*d.

    (x, y) is lane 0's first bridged base-layer tile. Base-layer tiles under the deck stay free for another line.
    """
    if kind not in ("belt", "pipe"):
        raise ValueError("kind must be 'belt' or 'pipe'")
    for name, val, lo, hi in (("lanes", lanes, 1, 16), ("span", span, 1, 64), ("spacing", spacing, 1, 16)):
        if not isinstance(val, int) or isinstance(val, bool) or val < lo or val > hi:
            raise ValueError("%s must be %d..%d" % (name, lo, hi))
    for name, val in (("x", x), ("y", y)):
        if not isinstance(val, int) or isinstance(val, bool):
            raise ValueError("%s must be an integer" % name)
    if not isinstance(z, int) or isinstance(z, bool) or z < 0:
        raise ValueError("z must be a non-negative integer")
    if direction not in _DIR_INDEX:
        raise ValueError("direction must be one of E, S, W, N")
    if side not in ("left", "right"):
        raise ValueError("side must be 'left' or 'right'")
    rot = _DIR_INDEX[direction]
    dx, dy = _PATH_DIRS[direction]
    nx, ny = _LEFT_NORMALS[direction]
    sign = 1 if side == "left" else -1
    top_z = z + 1
    items: List[Dict[str, Any]] = []
    lane_ports: List[Dict[str, Any]] = []
    for i in range(lanes):
        offset = sign * i * spacing
        ax, ay = x + nx * offset, y + ny * offset
        if kind == "belt":
            items.append({"x": ax - dx, "y": ay - dy, "z": z, "rotation": rot, "definition": _LIFT1_UP_FORWARD})
            for step in range(span):
                items.append({"x": ax + dx * step, "y": ay + dy * step, "z": top_z, "rotation": rot, "definition": _BELT_FORWARD})
            items.append({"x": ax + dx * span, "y": ay + dy * span, "z": top_z, "rotation": rot, "definition": _LIFT1_DOWN_FORWARD})
        else:
            items.append({"x": ax - dx, "y": ay - dy, "z": z, "rotation": rot, "definition": _PIPE_UP_FORWARD})
            deck_rot = 0 if direction in ("E", "W") else 1
            for step in range(span):
                items.append({"x": ax + dx * step, "y": ay + dy * step, "z": top_z, "rotation": deck_rot, "definition": _PIPE_FORWARD})
            # PipeUpForward occupies local z 0..1, so the descending lift sits at base z rotated 180 degrees.
            items.append({"x": ax + dx * span, "y": ay + dy * span, "z": z, "rotation": (rot + 2) % 4, "definition": _PIPE_UP_FORWARD})
        lane_ports.append({
            "lane": i, "offset": offset, "anchor": {"x": ax, "y": ay, "z": z},
            "entry": {"x": ax - 2 * dx, "y": ay - 2 * dy, "z": z, "direction": direction},
            "exit": {"x": ax + (span + 1) * dx, "y": ay + (span + 1) * dy, "z": z, "direction": direction},
        })
    xs = [it["x"] for it in items]
    ys = [it["y"] for it in items]
    return {
        "kind": kind, "lanes": lanes, "span": span, "spacing": spacing, "side": side, "direction": direction,
        "z": z, "top_z": top_z, "anchor": {"x": x, "y": y, "z": z},
        "items": items, "lane_ports": lane_ports,
        "entry": dict(lane_ports[0]["entry"]), "exit": dict(lane_ports[0]["exit"]),
        "bounds": {"min_x": min(xs), "min_y": min(ys), "max_x": max(xs), "max_y": max(ys)},
        "port_note": ("each lane's `entry` is the base-layer (z) tile before its ascending lift where the incoming stream must "
                      "already arrive INTO (an existing belt/pipe tile whose output feeds the lift; not generated); its `exit` is "
                      "the base-layer tile right after the descending lift (place the next belt/pipe or consumer there); base-layer "
                      "tiles under the elevated deck are left unoccupied for a crossing line on layer z"),
    }


def _preflight_entities(entities: List[Dict[str, Any]], ignore_ids: Optional[set] = None) -> Any:
    """Check planned placements against live terrain / occupied tiles / each other.

    Returns (check, warnings, touched) where check is None when the bridge state is
    unavailable. Mirrors the preflight done by place_design.
    """
    state, err = _fetch_state(True, True)
    if err is not None:
        return None, [{"message": "state unavailable; conflicts not checked", "error": err}], []
    existing = [b for b in state.get("buildings") or [] if isinstance(b, dict) and str(b.get("id", "")) not in (ignore_ids or set())]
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
    # 1) Never let a new route sit on an open output of another building.
    exit_check = world_view.exit_block_conflicts(existing, entities, infos)
    check["conflicts"].extend(exit_check["conflicts"])
    check["conflict_count"] += exit_check["conflict_count"]
    # 2) Report dangling first/last transport connectors after overlaying existing links.
    tagged = [dict(e, id="__planned_%d__" % i) for i, e in enumerate(entities)]
    orphan_report = world_view.analyze_orphans(existing + tagged, infos, {e["id"] for e in tagged})
    check["orphan_endpoints"] = orphan_report["orphan_endpoints"]
    check["orphan_count"] = orphan_report["orphan_count"]
    check["orphan_building_count"] = orphan_report["orphan_building_count"]
    check["orphan_roles"] = orphan_report["orphan_roles"]
    check["orphan_free"] = orphan_report["orphan_free"]
    warnings = _dedupe_warnings(warnings + check["warnings"] + exit_check["warnings"] + orphan_report["warnings"])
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
        "orphan_count": int((check or {}).get("orphan_count", 0)),
        "orphan_endpoints": (check or {}).get("orphan_endpoints", []),
        "orphan_free": (check or {}).get("orphan_free", None),
        "orphan_roles": (check or {}).get("orphan_roles", {"head": 0, "tail": 0, "junction": 0}),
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
        "orphan_count": int((check or {}).get("orphan_count", 0)),
        "orphan_endpoints": (check or {}).get("orphan_endpoints", []),
        "orphan_free": (check or {}).get("orphan_free", None),
        "orphan_roles": (check or {}).get("orphan_roles", {"head": 0, "tail": 0, "junction": 0}),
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


def _call_set_acceleration(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("set_acceleration", arguments)
        mode = acceleration.normalize_mode(args.get("mode", "auto"))
        workload = acceleration.normalize_workload(args.get("workload", "production"))
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))

    policy: Optional[Dict[str, Any]] = None
    if mode == "status":
        response = _rpc("set_acceleration", {})
    elif mode == "off":
        response = _rpc("set_acceleration", {"enabled": False})
    elif mode in acceleration.MODE_LEVELS:
        response = _rpc("set_acceleration", {"level": acceleration.MODE_LEVELS[mode]})
    else:
        state = _rpc("state", {"include_buildings": False, "include_islands": False})
        if not state.get("ok"):
            return _tool_text({"ok": False, "mode": mode, "workload": workload, "error": state.get("error")}, is_error=True)
        snapshot = state.get("result") if isinstance(state.get("result"), dict) else {}
        counts = snapshot.get("counts") if isinstance(snapshot.get("counts"), dict) else {}
        policy = acceleration.decide(workload, counts.get("buildings", 0), bool(snapshot.get("paused", False)))
        params: Dict[str, Any] = {"level": policy["level"]} if policy["level"] else {"enabled": False}
        response = _rpc("set_acceleration", params)

    payload: Dict[str, Any] = {"ok": bool(response.get("ok")), "mode": mode, "workload": workload}
    if policy is not None:
        payload["policy"] = policy
    if response.get("ok"):
        payload["acceleration"] = response.get("result")
    else:
        payload["error"] = response.get("error")
    return _tool_text(payload, is_error=not bool(response.get("ok")))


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
        "orphan_count": int((check or {}).get("orphan_count", 0)),
        "orphan_endpoints": (check or {}).get("orphan_endpoints", []),
        "orphan_free": (check or {}).get("orphan_free", None),
        "orphan_roles": (check or {}).get("orphan_roles", {"head": 0, "tail": 0, "junction": 0}),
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


def _call_plan_overpass(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_overpass", arguments)
        x = _int_arg(args, "x")
        y = _int_arg(args, "y")
        lanes = _int_arg(args, "lanes", 1)
        span = _int_arg(args, "span", 1)
        z = _int_arg(args, "z", 0)
        spacing = _int_arg(args, "spacing", 1)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    if x is None or y is None:
        return _tool_error("INVALID_ARGS", "x and y (anchor tile) are required")
    kind = args.get("kind") or "belt"
    direction = args.get("direction") or "E"
    side = args.get("side") or "left"
    try:
        plan = plan_overpass(kind, lanes, x, y, direction, span, z, spacing, side)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    check_enabled = args.get("check", True)
    check_enabled = True if check_enabled is None else bool(check_enabled)
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    force = args.get("force", True)
    force = True if force is None else bool(force)
    if check_enabled:
        check, warnings, touched = _preflight_entities(plan["items"])
    else:
        check, warnings, touched = None, [], []
    conflict_count = 0 if check is None else int(check.get("conflict_count", 0))
    valid = check is None or conflict_count == 0
    payload: Dict[str, Any] = {
        "ok": True, "kind": kind, "lanes": lanes, "span": span, "spacing": spacing, "side": side,
        "direction": direction, "anchor": plan["anchor"], "z": z, "top_z": plan["top_z"],
        "lane_ports": plan["lane_ports"], "entry": plan["entry"], "exit": plan["exit"],
        "port_note": plan["port_note"], "valid": valid, "conflict_count": conflict_count,
        "conflicts": (check or {}).get("conflicts", []), "item_count": len(plan["items"]), "items": plan["items"],
        "orphan_count": int((check or {}).get("orphan_count", 0)),
        "orphan_endpoints": (check or {}).get("orphan_endpoints", []),
        "orphan_free": (check or {}).get("orphan_free", None),
        "orphan_roles": (check or {}).get("orphan_roles", {"head": 0, "tail": 0, "junction": 0}),
        "bounds": plan["bounds"], "warnings": warnings, "islands_checked": touched, "dry_run": dry_run,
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


def _call_audit_game_tools(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Read or refresh the whitebox gameplay-tool inventory and MCP coverage matrix."""
    try:
        args = _clean_args("audit_game_tools", arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    root = os.path.dirname(os.path.abspath(__file__))
    report_path = os.path.join(root, "knowledge", "audit", "game_tools.json")
    refresh = bool(args.get("refresh", False))
    from tools import audit_game_tools as audit_mod
    if refresh or not os.path.isfile(report_path):
        source_root = args.get("source_root") or os.environ.get("SHAPEZ2_EXPORT_ROOT") or audit_mod.DEFAULT_EXPORT_ROOT
        try:
            with open(os.path.join(root, "knowledge", "catalog", "buildings.json"), "r", encoding="utf-8") as fh:
                catalog_snapshot = json.load(fh)
            report = audit_mod.build_report(source_root, catalog_snapshot, [t["name"] for t in TOOLS], SERVER_VERSION)
        except FileNotFoundError as exc:
            return _tool_error("WHITEBOX_UNAVAILABLE", str(exc))
        if refresh:
            audit_mod.write_report(report, os.path.dirname(report_path))
    else:
        try:
            with open(report_path, "r", encoding="utf-8") as fh:
                report = json.load(fh)
        except (OSError, ValueError) as exc:
            return _tool_error("AUDIT_REPORT_INVALID", str(exc))
    coverage = report.get("coverage") or {}
    family = args.get("family")
    if family is not None and family not in coverage:
        return _tool_error("INVALID_ARGS", "unknown family %r; choose one of %s" % (family, ", ".join(sorted(coverage))))
    selected = {family: coverage[family]} if family is not None else coverage
    compact = {}
    for name, entry in selected.items():
        c = dict(entry)
        if not args.get("include_definitions", False):
            c.pop("runtime_definitions", None)
        compact[name] = c
    payload: Dict[str, Any] = {
        "ok": True, "schema": report.get("schema"), "generated_at": report.get("generated_at"),
        "release_version": RELEASE_VERSION, "server_version": SERVER_VERSION, "summary": report.get("summary"), "coverage": compact,
        "gaps": report.get("gaps"), "authority": report.get("authority"),
        "report_file": "knowledge/audit/game_tools.json",
        "note": "whitebox tool_simulations are implementation classes, not one-to-one runtime definitions; count/family coverage does not prove recipe or parameter fidelity.",
    }
    if args.get("include_types", False):
        types = (report.get("whitebox") or {}).get("tool_simulations") or []
        payload["tool_simulations"] = [t for t in types if family is None or t.get("family") == family]
    return _tool_text(payload)



def _call_find_game_tools(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Search the curated capability guide, optionally overlaying real save availability."""
    try:
        args = _clean_args("find_game_tools", arguments)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    for key in ("query", "family", "group", "definition"):
        if key in args and not isinstance(args[key], str):
            return _tool_error("INVALID_ARGS", key + " must be a string")
    for key in ("live", "unlocked", "requested_dedicated"):
        if key in args and not isinstance(args[key], bool):
            return _tool_error("INVALID_ARGS", key + " must be a boolean")
    support = args.get("support")
    if support is not None and support not in ("dedicated", "generic"):
        return _tool_error("INVALID_ARGS", "support must be dedicated or generic")
    try:
        report = game_capabilities.load()
    except (OSError, ValueError) as exc:
        return _tool_error("CAPABILITY_CATALOG_UNAVAILABLE", str(exc))
    families = sorted({e.get("family") for e in report.get("tools", [])})
    if args.get("family") is not None and args["family"] not in families:
        return _tool_error("INVALID_ARGS", "unknown family %r; choose one of %s" % (args["family"], ", ".join(families)))
    live_info = None
    if args.get("live") or args.get("unlocked") is not None:
        response = _rpc("tool_availability", {})
        if not response.get("ok"):
            err = response.get("error") or {"code": "LIVE_UNAVAILABLE", "message": "bridge unavailable"}
            return _tool_text({"ok": False, "error": err, "live": {"ok": False, "error": err}}, is_error=True)
        raw = response.get("result") or {}
        by_group = {g.get("group"): bool(g.get("available")) for g in raw.get("groups", []) if isinstance(g, dict)}
        for entry in report.get("tools", []):
            if entry.get("group") in by_group:
                entry["live"] = {"available": by_group[entry["group"]]}
            else:
                entry["live"] = {"available": None, "reason": "not present in live mode catalog"}
        live_info = {"ok": True, "available_count": raw.get("available_count"), "total": raw.get("total"),
                     "rule": raw.get("rule"), "scope": "building group availability for active player, not a placement guarantee"}
    result = game_capabilities.filter_catalog(report, query=args.get("query"), family=args.get("family"),
        group=args.get("group"), definition=args.get("definition"), support=support, unlocked=args.get("unlocked"),
        requested_dedicated=args.get("requested_dedicated"))
    payload = {"ok": True, **result, "source_file": "knowledge/capabilities/game_tools.json"}
    if live_info is not None:
        payload["live"] = live_info
    return _tool_text(payload)


def _call_query_shape_recipe(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("query_shape_recipe", arguments)
        action = args.get("action")
        shape = args.get("shape")
        if action == "analyze":
            out = shape_recipes.analyze_shape(shape)
        elif action == "rotate":
            amount = args.get("amount", 1)
            out = {"shape": shape_recipes.rotate_shape(shape, amount), "amount": amount}
        elif action == "cut":
            mode, side = args.get("mode", "full"), args.get("side", "right")
            out = {"shape": shape_recipes.cut_shape(shape, mode, side), "mode": mode, "side": side}
        elif action == "stack":
            out = {"shape": shape_recipes.stack_shapes(shape, args.get("upper"))}
        elif action == "paint":
            out = {"shape": shape_recipes._paint_uniform(shape, args.get("color"))}
        else:
            return _tool_error("INVALID_ARGS", "action must be analyze, rotate, cut, stack or paint")
        return _tool_text({"ok": True, "action": action, **out, "authority": shape_recipes.SOURCES})
    except (ValueError, TypeError) as exc:
        return _tool_error("INVALID_ARGS", str(exc))


def _call_signal_device(tool_name: str, arguments: Optional[Dict[str, Any]], normalizer) -> Dict[str, Any]:
    try:
        args = _clean_args(tool_name, arguments)
        for key in ("x", "y"):
            if key not in args:
                raise ValueError("%s is required" % key)
        for key in ("x", "y", "z"):
            if key in args and (not isinstance(args[key], int) or isinstance(args[key], bool)):
                raise ValueError("%s must be an integer" % key)
    except ValueError as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    params = {"x": args["x"], "y": args["y"], "z": args.get("z", 0)}
    response = _rpc("signal_probe", params)
    if not response.get("ok"):
        err = response.get("error") or {"code": "INTERNAL", "message": "signal_probe failed"}
        return _tool_text({"ok": False, "error": err}, is_error=True)
    try:
        return _tool_text(normalizer(response.get("result")))
    except signal_devices.SignalDeviceError as exc:
        return _tool_error(exc.code, exc.message)


def _call_inspect_display(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return _call_signal_device("inspect_display", arguments, signal_devices.normalize_display)


def _call_inspect_controlled_signal_receiver(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return _call_signal_device("inspect_controlled_signal_receiver", arguments, signal_devices.normalize_controlled)


def _call_plan_shape_recipe(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_shape_recipe", arguments)
        resources = args.get("resources")
        source = "caller"
        if resources is None:
            cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".workbuddy", "live_resources.json")
            try:
                with open(cache, "r", encoding="utf-8") as fh:
                    cached = json.load(fh)
                resources = sorted({p.get("shape") for p in cached.get("shape_patches", [])
                                    if isinstance(p, dict) and isinstance(p.get("shape"), str)})
                source = "cached live_resources.json shape_patches"
            except (OSError, ValueError) as exc:
                return _tool_error("INVALID_ARGS", "resources required (cached resource snapshot unavailable: %s)" % exc)
        if not isinstance(resources, list) or not all(isinstance(x, str) for x in resources):
            raise ValueError("resources must be a list of shape strings")
        colors = args.get("colors", [])
        if not isinstance(colors, list) or not all(isinstance(x, str) and len(x) == 1 for x in colors):
            raise ValueError("colors must be a list of single color letters")
        max_steps, max_states = args.get("max_steps", 8), args.get("max_states", 1500)
        if not isinstance(max_steps, int) or isinstance(max_steps, bool) or not 1 <= max_steps <= 16:
            raise ValueError("max_steps must be an integer in 1..16")
        if not isinstance(max_states, int) or isinstance(max_states, bool) or not 1 <= max_states <= 10000:
            raise ValueError("max_states must be an integer in 1..10000")
        result = shape_recipes.plan_shape(args.get("target"), resources, colors, max_steps, max_states)
        result["resource_source"] = source
        result["resources_used"] = resources
        result["authority"] = shape_recipes.SOURCES
        return _tool_text(result, is_error=not result.get("ok"))
    except (ValueError, TypeError) as exc:
        return _tool_error("INVALID_ARGS", str(exc))


def _call_plan_goal_recipes(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_goal_recipes", arguments)
        goals = args.get("goals")
        source = "supplied goals snapshot"
        if goals is None:
            response = _rpc("get_goals", {})
            if not response.get("ok"):
                return _tool_text({"ok": False, "error": response.get("error") or {"code": "INTERNAL", "message": "get_goals failed"}}, is_error=True)
            goals = response.get("result") or {}
            source = "live bridge get_goals"
        elif isinstance(goals, dict) and "result" in goals and isinstance(goals["result"], dict):
            if goals.get("ok") is False:
                return _tool_error("INVALID_ARGS", "supplied goals envelope is not ok")
            goals = goals["result"]
        if not isinstance(goals, dict):
            raise ValueError("goals must be an object")
        resources = args.get("resources")
        if resources is None:
            cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".workbuddy", "live_resources.json")
            with open(cache, "r", encoding="utf-8") as fh:
                cached = json.load(fh)
            resources = sorted({p.get("shape") for p in cached.get("shape_patches", []) if isinstance(p, dict) and isinstance(p.get("shape"), str)})
        if not isinstance(resources, list) or not all(isinstance(x, str) for x in resources):
            raise ValueError("resources must be a list of shape strings")
        colors = args.get("colors", [])
        if not isinstance(colors, list) or not all(isinstance(x, str) and len(x) == 1 for x in colors):
            raise ValueError("colors must be a list of single color letters")
        max_targets = args.get("max_targets", 20)
        if not isinstance(max_targets, int) or isinstance(max_targets, bool) or not 1 <= max_targets <= 100:
            raise ValueError("max_targets must be an integer in 1..100")
        max_steps, max_states = args.get("max_steps", 8), args.get("max_states", 1500)
        if not isinstance(max_steps, int) or isinstance(max_steps, bool) or not 1 <= max_steps <= 16:
            raise ValueError("max_steps must be an integer in 1..16")
        if not isinstance(max_states, int) or isinstance(max_states, bool) or not 1 <= max_states <= 10000:
            raise ValueError("max_states must be an integer in 1..10000")
        targets = []
        research = goals.get("research_level") or {}
        for li, line in enumerate(research.get("lines") or []):
            for ci, cost in enumerate(line.get("costs") or []):
                if isinstance(cost, dict) and isinstance(cost.get("shape"), str):
                    targets.append({"source": "research_line_%d_cost_%d" % (li, ci), **cost})
        for gi, goal in enumerate(goals.get("player_level_goals") or []):
            for ci, cost in enumerate(goal.get("next_costs") or []):
                if isinstance(cost, dict) and isinstance(cost.get("shape"), str):
                    targets.append({"source": "player_goal_%s_cost_%d" % (goal.get("id", gi), ci), **cost})
        include_done = bool(args.get("include_done", False))
        active = [t for t in targets if include_done or not t.get("done")]
        results = []
        for target in active[:max_targets]:
            shape = target["shape"]
            try:
                analysis = shape_recipes.analyze_shape(shape)
            except (ValueError, TypeError) as exc:
                results.append({"shape": shape, "source": target["source"], "status": "unsupported", "reason": "invalid_or_unknown_shape_code", "detail": str(exc)})
                continue
            plan = shape_recipes.plan_shape(shape, resources, colors, max_steps, max_states)
            if plan.get("ok"):
                status = "planned"
            elif (plan.get("error") or {}).get("code") == "UNSUPPORTED_COMPLEX_RECIPE":
                status = "unsupported"
            else:
                status = "no_recipe_path"
            results.append({"shape": shape, "source": target["source"], "amount": target.get("amount"), "stored": target.get("stored"),
                            "status": status, "analysis": analysis, "plan": plan})
        return _tool_text({"ok": True, "goal_source": source, "resource_source": "caller" if args.get("resources") is not None else "cached live_resources.json shape_patches",
                           "targets_total": len(targets), "active_targets": len(active), "evaluated": len(results), "results": results,
                           "note": "read-only abstraction; placements and complex routing are outside this planner"})
    except (OSError, ValueError, TypeError) as exc:
        return _tool_error("INVALID_ARGS", str(exc))


def _fetch_route_context(extra_defs, start=None, goal=None, layers=(0,)):
    """Read live occupancy/terrain once for adaptive routing.

    Occupied tiles and every existing open item exit are hard obstacles, except the
    two tiles at which this route is allowed to attach. Only buildable terrain on
    the requested layers is enterable; absent state returns None for legacy callers.
    """
    state, err = _fetch_state(True, True)
    if err is not None:
        return None
    existing = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
    infos, _ = _collect_infos(set(extra_defs) | {b.get("definition") for b in existing if isinstance(b.get("definition"), str)})
    owner = world_view.tile_owners(existing, infos)
    blocked_layers = set(owner)
    blocked = {(x, y) for (x, y, z) in blocked_layers if z == 0}
    protected = set()
    protected_layers = set()
    for b in existing:
        info = infos.get(b.get("definition"))
        if not info:
            continue
        for c in world_view.world_connectors(b, info.get("connectors") or []):
            if c.get("medium") != "item" or c.get("flow") != "out":
                continue
            target = tuple(world_view.connector_target(c))
            protected_layers.add(target)
            if target[2] == 0 and target[:2] not in (start, goal):
                protected.add(target[:2])
    responses = []
    for isl in state.get("islands") or []:
        if isinstance(isl, dict):
            r = _rpc("island_tiles", {"island_id": isl.get("id"), "layers": list(layers)})
            if r.get("ok"):
                responses.append(r.get("result") or {})
    terrain, _available = world_view.terrain_lookup(responses)
    allowed_layers = {pos for pos, ch in terrain.items() if pos[2] in layers and ch == "#"}
    allowed = {(x, y) for (x, y, z) in allowed_layers if z == 0}
    # An occupied tile is not an allowed tile even if a bridge reports stale terrain.
    def _free_layers(layer):
        return {(x, y, layer) for x, y, layer in allowed_layers if (x, y, layer) not in blocked_layers}
    return {"existing": existing, "infos": infos, "blocked": blocked, "protected": protected,
            "protected_layers": protected_layers,
            "allowed": allowed, "terrain_read": bool(responses),
            "free_layers": {layer: _free_layers(layer) for layer in layers}}


def _lift_bridge_variants(kind, line, direction, ctx):
    """Replace a straight ground run with entry belt, lift up, deck, lift down, exit belt.

    Ground occupancy beneath the elevated deck is intentional. Every new footprint
    (both lift columns and the whole top deck) must be free buildable terrain, and
    no new footprint may sit on another building's item exit.
    """
    if kind not in ("belt", "pipe") or direction not in world_view.DIR_VECTORS:
        return [], "unsupported_transport"
    if len(line) < 5:
        return [], "too_short_for_two_lifts"
    free = ctx.get("free_layers") or {}
    if not free.get(0) or not free.get(1):
        return [], "two_layers_unavailable"
    infos, protected = ctx["infos"], ctx.get("protected_layers") or set()
    blocked = (ctx.get("blocked") or set()) | (ctx.get("protected") or set())
    obstacles = {i for i, p in enumerate(line) if p in blocked}
    obstacles |= {i for i, p in enumerate(line) if (p[0], p[1], 0) in protected}
    if not obstacles:
        return [], "no_straight_ground_obstacle"
    try:
        base_items = plan_path(kind, [{"x": x, "y": y} for x, y in line], 0)["items"]
    except (ValueError, KeyError, TypeError) as exc:
        return [], "base_geometry:%s" % exc
    base_at = {(it["x"], it["y"]): it for it in base_items}
    if len(base_at) != len(line) or len(base_items) != len(line):
        return [], "base_geometry_not_straight"
    def _fits(item):
        info = infos.get(item["definition"])
        if not isinstance(info, dict) or "__error__" in info or not isinstance(info.get("tiles"), list):
            return False
        for tile in world_view.world_tiles(item, info.get("tiles") or []):
            if tile in protected or tile not in free.get(tile[2], set()):
                return False
        return True
    base_ok = [_fits(base_at[p]) for p in line]
    def _prefix(i): return i < 0 or all(base_ok[: i + 1])
    def _suffix(i): return i >= len(line) or all(base_ok[i:])
    found = []
    for up in range(1, len(line) - 3):
        if not _prefix(up - 1):
            continue
        for span in range(1, min(64, len(line) - up - 3) + 1):
            down = up + span + 1
            exit_idx = down + 1
            if not _suffix(exit_idx):
                continue
            # Only the top deck may span ground obstacles; both lift columns remain buildable.
            if not obstacles <= set(range(up + 1, down)):
                continue
            plan = plan_overpass(kind, 1, line[up + 1][0], line[up + 1][1], direction, span=span)
            if not all(_fits(item) for item in plan["items"]):
                continue
            items = [base_at[p] for p in line[:up]] + plan["items"] + [base_at[p] for p in line[down + 1:]]
            bridge = {"direction": direction, "span": span, "entry": {"x": line[up - 1][0], "y": line[up - 1][1], "z": 0},
                      "up_lift": {"x": line[up][0], "y": line[up][1], "z": 0},
                      "deck": [{"x": p[0], "y": p[1], "z": 1} for p in line[up + 1:down]],
                      "down_lift": {"x": line[down][0], "y": line[down][1], "z": 1},
                      "exit": {"x": line[exit_idx][0], "y": line[exit_idx][1], "z": 0},
                      "crossed_ground_tiles": [{"x": line[i][0], "y": line[i][1], "z": 0} for i in sorted(obstacles)]}
            found.append((span, up, {"items": items, "bridges": [bridge], "lift_count": 2, "deck_tiles": span}))
    found.sort(key=lambda t: (t[0], t[1]))
    return [v for _, _, v in found[:64]], ("ok" if found else "no_free_lift_bridge")


def _adaptive_route_candidates(source, sink, infos, source_port, sink_port, start, end, z=0, first_dir=None, last_dir=None, extra_defs=()):
    """Find a ground detour or, if boxed in, an elevated straight bridge over obstacles."""
    if z != 0 or first_dir is None or last_dir is None:
        return [], None
    # Port targets carry (x, y, z); this search operates on the already-verified z=0 layer.
    start, end = tuple(start[:2]), tuple(end[:2])
    bridge_defs = set(extra_defs) | set(machine_routes.BELT_DEFINITIONS) | {_LIFT1_UP_FORWARD, _LIFT1_DOWN_FORWARD, _PIPE_FORWARD, _PIPE_UP_FORWARD}
    ctx = _fetch_route_context(bridge_defs, tuple(start), tuple(end), layers=(0, 1))
    if ctx is None:
        return [], {"reason": "state_unavailable"}
    infos.update({k: v for k, v in ctx["infos"].items() if isinstance(v, dict) and "__error__" not in v})
    path = route_engine.astar_route(tuple(start), tuple(end), first_dir, last_dir,
                                    ctx["blocked"] | ctx["protected"], ctx["allowed"])
    out = []
    detail = {"reason": "no_route", "blocked_tiles": len(ctx["blocked"]), "protected_exits": len(ctx["protected"]), "buildable_tiles": len(ctx["allowed"])}
    geoms = []
    if path is not None:
        via = [{"x": x, "y": y} for x, y in path[1:-1]]
        try:
            route_geoms = machine_routes.belt_geometry(source, sink, source_port, sink_port, via)
        except ValueError:
            detail = {"reason": "direction_mismatch", "path": [list(p) for p in path]}
            route_geoms = []
        for geom in route_geoms:
            geom["search"] = "astar"
            geoms.append(geom)
    # A* only moves straight ground belts. A blocked corridor may still be crossed
    # overhead. Keep this additive: every normal ground candidate is tried first.
    bridge_reason = None
    if first_dir == last_dir:
        dvec = world_view.DIR_VECTORS[first_dir]
        delta = (end[0] - start[0], end[1] - start[1])
        if dvec[0] and delta[1] == 0 and delta[0] % dvec[0] == 0 and delta[0] * dvec[0] >= 0:
            steps = abs(delta[0])
        elif dvec[1] and delta[0] == 0 and delta[1] % dvec[1] == 0 and delta[1] * dvec[1] >= 0:
            steps = abs(delta[1])
        else:
            steps = -1
        if steps >= 0:
            line = [(start[0] + dvec[0] * i, start[1] + dvec[1] * i) for i in range(steps + 1)]
            variants, bridge_reason = _lift_bridge_variants("belt", line, first_dir, ctx)
            for variant in variants:
                geom = {"points": [[list(start)[0], list(start)[1]], [list(end)[0], list(end)[1]]], "items": variant["items"],
                        "turns": 0, "start": list(start), "end": list(end), "belt_count": sum(1 for i in variant["items"] if i["definition"].startswith("BeltDefault")),
                        "search": "lift_bridge", "bridges": variant["bridges"], "lift_count": variant["lift_count"], "deck_tiles": variant["deck_tiles"]}
                geoms.append(geom)
    for geom in geoms:
        entities, sid, tid = machine_routes.make_entities(source, sink, None, geom["items"], source_port, sink_port)
        flow = machine_routes.trace_to_sink(entities, infos, sid, tid)
        if flow["ok"]:
            out.append({"source_ports": [source_port], "sink_ports": [sink_port], "source_port": source_port,
                        "sink_port": sink_port, "geometry": geom, "entities": entities, "flow": flow,
                        "source_id": sid, "sink_id": tid})
    detail.update({"reason": "ok" if out else "flow_rejected", "path": [list(p) for p in path] if path is not None else None,
                   "bridge_reason": bridge_reason})
    return out, detail


def _route_candidates(source, sink, infos, source_port=None, sink_port=None, via=None):
    """Typed ports, direct/one-bend candidates, then obstacle-aware detours."""
    sp = machine_routes.machine_ports(source["definition"], source["x"], source["y"], source["z"], source["rotation"], infos)
    tp = machine_routes.machine_ports(sink["definition"], sink["x"], sink["y"], sink["z"], sink["rotation"], infos)
    out = machine_routes.choose_port(sp, "out", source_port)
    incoming = machine_routes.choose_port(tp, "in", sink_port)
    result = []
    try:
        geoms = machine_routes.belt_geometry(source, sink, out, incoming, via)
    except ValueError as exc:
        if via is not None or not str(exc).startswith("ROUTE_DIRECTION_MISMATCH"):
            raise
        geoms = []
    for geom in geoms:
        entities, sid, tid = machine_routes.make_entities(source, sink, None, geom["items"], out, incoming)
        flow = machine_routes.trace_to_sink(entities, infos, sid, tid)
        if not flow["ok"]:
            continue
        result.append({"source_ports": sp, "sink_ports": tp, "source_port": out, "sink_port": incoming,
                       "geometry": geom, "entities": entities, "flow": flow,
                       "source_id": sid, "sink_id": tid})
    if via is None and out["z"] == incoming["z"] == 0:
        start, end = tuple(out["target"]), tuple(incoming["target"])
        last_dir = world_view.opposite_direction(incoming["direction"])
        adaptive, _ = _adaptive_route_candidates(source, sink, infos, out, incoming, start, end,
                                                 0, out["direction"], last_dir,
                                                 (source["definition"], sink["definition"]))
        seen = {tuple(tuple(p) for p in c["geometry"]["points"]) for c in result}
        result.extend(c for c in adaptive if tuple(tuple(p) for p in c["geometry"]["points"]) not in seen)
    return result, sp, tp


def _choose_route_preflight(candidates, check_enabled=True):
    tried = []
    chosen = None
    for cand in candidates:
        if not check_enabled:
            entry = {"candidate": cand, "check": None, "warnings": [], "touched": []}
            tried.append({"points": cand["geometry"]["points"], "conflict_count": 0, "orphan_count": 0})
            return entry, tried
        check, warnings, touched = _preflight_entities(cand["entities"])
        conflicts = 0 if check is None else int(check.get("conflict_count", 0))
        orphans = 0 if check is None else int(check.get("orphan_count", 0))
        tried.append({"points": cand["geometry"]["points"], "conflict_count": conflicts, "orphan_count": orphans})
        entry = {"candidate": cand, "check": check, "warnings": warnings, "touched": touched}
        if chosen is None or (conflicts, orphans) < (0 if chosen["check"] is None else int(chosen["check"].get("conflict_count", 0)), 0 if chosen["check"] is None else int(chosen["check"].get("orphan_count", 0))):
            chosen = entry
        if conflicts == 0 and orphans == 0 and check is not None:
            return entry, tried
    return chosen, tried


def _route_payload(route, check, warnings, tried, dry_run):
    cand = route["candidate"]
    geom, flow = cand["geometry"], cand["flow"]
    audit = flow["audit"]
    conflicts = 0 if check is None else int(check.get("conflict_count", 0))
    orphans = 0 if check is None else int(check.get("orphan_count", 0))
    payload = {
        "ok": True, "dry_run": dry_run,
        "source": cand["entities"][0], "sink": cand["entities"][-1],
        "source_ports": cand["source_ports"], "sink_ports": cand["sink_ports"],
        "source_port": cand["source_port"], "sink_port": cand["sink_port"],
        "route": geom, "items": cand["entities"],
        "flow_verified": flow["ok"], "directed_connections": flow["connections"],
        "matched_connector_count": audit["connection_count"],
        "valid": check is not None and conflicts == 0 and orphans == 0,
        "preflight_checked": check is not None,
        "conflict_count": conflicts, "conflicts": (check or {}).get("conflicts", []),
        "orphan_count": orphans, "orphan_endpoints": (check or {}).get("orphan_endpoints", []),
        "orphan_free": (check or {}).get("orphan_free"),
        "candidates_tried": tried, "warnings": warnings,
        "islands_checked": route["touched"],
    }
    return payload


def _execute_route_payload(payload, dry_run, force, code_if_invalid="ROUTE_PREFLIGHT_FAILED"):
    if dry_run:
        return _tool_text(payload)
    if payload.get("preflight_checked") is not True:
        payload["ok"] = False
        payload["error"] = {"code": "PREFLIGHT_REQUIRED", "message": "nothing placed: live collision/orphan preflight is required for placement"}
        return _tool_text(payload, is_error=True)
    if not payload["valid"]:
        payload["ok"] = False
        payload["error"] = {"code": code_if_invalid, "message": "nothing placed: conflicts=%d orphans=%d" % (payload["conflict_count"], payload["orphan_count"])}
        return _tool_text(payload, is_error=True)
    response = _rpc("place_buildings", {"items": payload["items"], "force": force})
    if not response.get("ok"):
        payload["ok"] = False
        payload["error"] = response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}
        return _tool_text(payload, is_error=True)
    result = response.get("result") or {}
    payload.update({"succeeded": result.get("succeeded"), "failed": result.get("failed"), "results": result.get("results")})
    failed = result.get("failed")
    if isinstance(failed, int) and not isinstance(failed, bool) and failed > 0:
        payload["ok"] = False
        payload["error"] = {"code": "PLACEMENT_PARTIAL", "message": "%d planned building(s) were not placed; inspect results and live state before retrying" % failed}
        return _tool_text(payload, is_error=True)
    return _tool_text(payload)


def _machine_connection_plan(source, sink, infos, source_port, sink_port, via, check_enabled, dry_run, force):
    candidates, _, _ = _route_candidates(source, sink, infos, source_port, sink_port, via)
    if not candidates:
        return _json_error("FLOW_NOT_CONNECTED", "no geometrically and directionally valid typed connector route found")
    chosen, tried = _choose_route_preflight(candidates, check_enabled)
    if chosen is None:
        return _json_error("ROUTE_PREFLIGHT_FAILED", "all route candidates failed preflight")
    payload = _route_payload(chosen, chosen["check"], chosen["warnings"], tried, dry_run)
    return _execute_route_payload(payload, dry_run, force)


def _call_plan_machine_connection(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_machine_connection", arguments)
        source = machine_routes.machine_descriptor(args.get("source"), "source")
        sink = machine_routes.machine_descriptor(args.get("sink"), "sink")
        dry_run = bool(args.get("dry_run", True)); force = bool(args.get("force", True)); check_enabled = bool(args.get("check", True))
        infos, iw = _collect_infos({source["definition"], sink["definition"]} | set(machine_routes.BELT_DEFINITIONS))
        routed = _machine_connection_plan(source, sink, infos, args.get("source_port"), args.get("sink_port"), args.get("via"), check_enabled, dry_run, force)
        if iw and not routed.get("isError"):
            data = json.loads(routed["content"][0]["text"]); data["info_warnings"] = iw; routed = _tool_text(data)
        return routed
    except (ValueError, TypeError) as exc:
        msg = str(exc)
        code = "UNSUPPORTED_Z_LAYER" if msg.startswith("UNSUPPORTED_Z_LAYER") else ("UNKNOWN_PORT" if "port" in msg.lower() else "INVALID_ARGS")
        return _tool_error(code, msg)


def _call_plan_extractor_connection(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_extractor_connection", arguments)
        x, y, z = _int_arg(args, "x"), _int_arg(args, "y"), _int_arg(args, "z", 0)
        if x is None or y is None: raise ValueError("x and y (extractor anchor) are required")
        rotation = args.get("rotation", 0)
        if isinstance(rotation, str) and rotation in world_view.DIR_NAMES: rotation = world_view.DIR_NAMES.index(rotation)
        if not isinstance(rotation, int) or isinstance(rotation, bool) or rotation not in (0,1,2,3): raise ValueError("rotation must be 0..3 or E,S,W,N")
        sink = machine_routes.machine_descriptor(args.get("sink"), "sink")
        if sink["definition"] == machine_routes.EXTRACTOR: raise ValueError("sink must consume items, not another extractor")
        rargs = {"x": x // 20, "y": y // 20, "radius_superchunks": 0, "limit": 1000}
        response = _rpc("resources", rargs)
        if not response.get("ok"):
            return _tool_text({"ok": False, "error": response.get("error") or {"code": "RESOURCE_LOOKUP_FAILED", "message": "resources failed"}}, is_error=True)
        resources = response.get("result") or {}
        patch = machine_routes.extractor_patch(resources, x, y, z, args.get("resource"))
        source = machine_routes.placement(machine_routes.EXTRACTOR, x, y, z, rotation)
        infos, _ = _collect_infos({source["definition"], sink["definition"]} | set(machine_routes.BELT_DEFINITIONS))
        out = _machine_connection_plan(source, sink, infos, None, args.get("sink_port"), args.get("via"), bool(args.get("check", True)), bool(args.get("dry_run", True)), bool(args.get("force", True)))
        if not out.get("isError"):
            data = json.loads(out["content"][0]["text"])
            data["resource_check"] = patch
            data["source"]["role"] = "extractor"
            out = _tool_text(data)
        return out
    except (ValueError, TypeError) as exc:
        msg = str(exc)
        code = "NOT_ON_RESOURCE" if msg.startswith("NOT_ON_RESOURCE") else ("UNSUPPORTED_Z_LAYER" if msg.startswith("UNSUPPORTED_Z_LAYER") else ("UNKNOWN_PORT" if "port" in msg.lower() else "INVALID_ARGS"))
        return _tool_error(code, msg)


def _cutter_network_candidates(args, mode, cutter, infos):
    routes = []
    feed = args.get("feed_from")
    if feed is not None:
        if not isinstance(feed, dict): raise ValueError("feed_from must be an object {machine,port?,via?}")
        src = machine_routes.machine_descriptor(feed.get("machine"), "feed_from.machine")
        cands, _, _ = _route_candidates(src, cutter, infos, feed.get("port"), "input", feed.get("via"))
        if not cands: raise ValueError("FLOW_NOT_CONNECTED: upstream feed has no valid directed route to cutter")
        routes.append(("feed", cands))
    for item in args.get("outputs") or []:
        if not isinstance(item, dict): raise ValueError("each outputs entry must be {role,machine,port?,via?}")
        role = item.get("role")
        allowed = ("right",) if mode == "half" else ("left", "right")
        if role not in allowed: raise ValueError("outputs.role must be one of %s for mode=%s" % (", ".join(allowed), mode))
        if any(r == role for r, _ in routes): raise ValueError("duplicate connection for cutter output role %s" % role)
        dst = machine_routes.machine_descriptor(item.get("machine"), "outputs.%s.machine" % role)
        if dst["definition"] == machine_routes.EXTRACTOR: raise ValueError("cutters cannot route items into an extractor")
        cands, _, _ = _route_candidates(cutter, dst, infos, role, item.get("port"), item.get("via"))
        if not cands: raise ValueError("FLOW_NOT_CONNECTED: cutter %s output has no valid directed route" % role)
        routes.append((role, cands))
    # Cartesian combinations are bounded: at most two candidates per route and
    # at most one feed + two outputs. No general maze search or exponential fanout.
    combos = [[]]
    for role, cands in routes:
        combos = [prior + [(role, cand)] for prior in combos for cand in cands[:2]]
    unique, index = [], {}
    for combo in combos:
        by_id = {"__cutter__": dict(cutter, id="__cutter__")}
        for role, cand in combo:
            for e in cand["entities"]:
                item = dict(e); oid = e["id"]
                if oid == "__route_source__":
                    item["id"] = "__upstream__" if role == "feed" else "__cutter__"
                elif oid == "__route_sink__":
                    item["id"] = "__cutter__" if role == "feed" else "__output_" + role + "__"
                elif oid.startswith("__route_belt_"):
                    item["id"] = "__belt_" + role + "_" + oid[len("__route_belt_"):]
                nid = item["id"]
                # The shared cutter endpoint must agree on definition and pose.
                if nid in by_id and by_id[nid] != item: continue
                by_id[nid] = item
        entities = list(by_id.values())
        key = json.dumps(entities, sort_keys=True)
        if key not in index:
            index[key] = len(unique); unique.append({"entities": entities, "routes": {role: cand for role, cand in combo}})
    return unique


def _call_plan_cutter(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        args = _clean_args("plan_cutter", arguments)
        mode = args.get("mode", "full")
        rotation = args.get("rotation", 0)
        plan = machine_routes.cutter_plan(mode, rotation, args.get("input_shape"))
        x, y, z = _int_arg(args, "x", 0), _int_arg(args, "y", 0), _int_arg(args, "z", 0)
        cutter = machine_routes.placement(plan["definition"], x, y, z, rotation, "__cutter__")
        descriptors = []
        if isinstance(args.get("feed_from"), dict): descriptors.append(args["feed_from"].get("machine"))
        if isinstance(args.get("outputs"), list):
            descriptors.extend(o.get("machine") for o in args["outputs"] if isinstance(o, dict))
        infos, _ = _collect_infos({cutter["definition"]} | set(machine_routes.BELT_DEFINITIONS) | {d["definition"] for d in descriptors if isinstance(d, dict) and isinstance(d.get("definition"), str)})
        plan["machine"] = dict(cutter, id=None)
        plan["ports"] = machine_routes.machine_ports(cutter["definition"], x, y, z, rotation, infos)
        plan["anchor_note"] = "x,y is the machine origin tile; local footprint/ports are rotated by rotation"
        dry_run = bool(args.get("dry_run", True))
        if args.get("feed_from") is None and not args.get("outputs"):
            plan["ok"] = True; plan["dry_run"] = dry_run; plan["items"] = [cutter]
            if dry_run: return _tool_text(plan)
            # Machine-only placement is still preflighted; network placement is preferred.
            check, warnings, touched = _preflight_entities([cutter])
            plan.update({"ok": True, "dry_run": False, "items": [cutter], "flow_verified": False,
                         "preflight_checked": check is not None, "valid": check is not None and check["conflict_count"] == 0,
                         "conflict_count": 0 if check is None else check["conflict_count"], "conflicts": (check or {}).get("conflicts", []),
                         "orphan_count": 0 if check is None else check.get("orphan_count", 0), "orphan_endpoints": (check or {}).get("orphan_endpoints", []), "warnings": warnings})
            payload = plan
            return _execute_route_payload(payload, False, bool(args.get("force", True)))
        combos = _cutter_network_candidates(args, mode, cutter, infos)
        if not combos: return _json_error("FLOW_NOT_CONNECTED", "no directionally valid cutter network")
        check_enabled = bool(args.get("check", True))
        tried, chosen = [], None
        for combo in combos[:8]:
            if check_enabled:
                check, warnings, touched = _preflight_entities(combo["entities"])
            else:
                check, warnings, touched = None, [], []
            c = 999999 if check is None else int(check.get("conflict_count", 0)); o = 999999 if check is None else int(check.get("orphan_count", 0))
            tried.append({"conflict_count": c, "orphan_count": o})
            candidate = {"combo": combo, "check": check, "warnings": warnings, "touched": touched}
            if chosen is None or (c, o) < chosen["rank"]: chosen = dict(candidate, rank=(c, o))
            if c == 0 and o == 0 and check is not None: break
        check = chosen["check"]
        plan.update({"ok": True, "dry_run": dry_run, "items": chosen["combo"]["entities"], "routes": chosen["combo"]["routes"], "candidates_tried": tried,
                     "flow_verified": all(c["flow"].get("ok") for c in chosen["combo"]["routes"].values()),
                     "preflight_checked": check is not None,
                     "valid": check is not None and chosen["rank"] == (0, 0), "conflict_count": 0 if check is None else check["conflict_count"], "conflicts": (check or {}).get("conflicts", []),
                     "orphan_count": 0 if check is None else check["orphan_count"], "orphan_endpoints": (check or {}).get("orphan_endpoints", []), "warnings": chosen["warnings"], "islands_checked": chosen["touched"]})
        return _execute_route_payload(plan, dry_run, bool(args.get("force", True)))
    except (ValueError, TypeError) as exc:
        msg = str(exc); code = "UNSUPPORTED_Z_LAYER" if msg.startswith("UNSUPPORTED_Z_LAYER") else ("UNKNOWN_PORT" if "port" in msg.lower() else ("FLOW_NOT_CONNECTED" if msg.startswith("FLOW_NOT_CONNECTED") or msg.startswith("ROUTE_DIRECTION_MISMATCH") else "INVALID_ARGS"))
        return _tool_error(code, msg)


# --------------------------------------------------------------------------- #
# Batch factory deployment, adjustment, and cascading orphan cleanup
# --------------------------------------------------------------------------- #


def _call_plan_line_array(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Clone a complete validated production line into one preflighted batch."""
    try:
        args = _clean_args("plan_line_array", arguments)
        count = args.get("count")
        offsets = args.get("offsets")
        step = args.get("step", [0, 0])
        if offsets is None and step == [0, 0] and count is None:
            raise ValueError("give count with step/offsets, or demand with capacity_per_line")
        expanded = factory.expand_array(args.get("items"), count, offsets, step,
                                        args.get("demand"), args.get("capacity_per_line"))
    except (ValueError, TypeError) as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    dry_run = args.get("dry_run", True)
    dry_run = True if dry_run is None else bool(dry_run)
    force = args.get("force", True)
    force = True if force is None else bool(force)
    check_enabled = args.get("check", True)
    check_enabled = True if check_enabled is None else bool(check_enabled)
    payload: Dict[str, Any] = {"ok": True, "dry_run": dry_run, **expanded}
    if check_enabled:
        check, warnings, touched = _preflight_entities(expanded["items"])
        conflicts = int((check or {}).get("conflict_count", 0))
        payload.update({"preflight_checked": check is not None, "conflict_count": conflicts,
                        "conflicts": (check or {}).get("conflicts", [])[:50],
                        "orphan_count": int((check or {}).get("orphan_count", 0)),
                        "valid": check is not None and conflicts == 0, "warnings": warnings, "islands_checked": touched})
    else:
        payload.update({"preflight_checked": False, "valid": None, "conflict_count": None})
    if dry_run:
        return _tool_text(payload)
    if payload.get("preflight_checked") is not True or payload.get("valid") is not True:
        payload.update({"ok": False, "error": {"code": "ROUTE_PREFLIGHT_FAILED", "message": "batch not deployed: live preflight must confirm zero placement conflicts"}})
        return _tool_text(payload, is_error=True)
    response = _rpc("place_buildings", {"items": expanded["items"], "force": force})
    if not response.get("ok"):
        payload.update({"ok": False, "error": response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}})
        return _tool_text(payload, is_error=True)
    result = response.get("result") or {}
    payload.update({"succeeded": result.get("succeeded"), "failed": result.get("failed"), "results": result.get("results")})
    failed = result.get("failed")
    if isinstance(failed, int) and not isinstance(failed, bool) and failed > 0:
        payload.update({"ok": False, "error": {"code": "PLACEMENT_PARTIAL", "message": "%d batch item(s) were not placed; inspect live state" % failed}})
        return _tool_text(payload, is_error=True)
    return _tool_text(payload)


def _orphan_report_for(buildings, infos):
    return world_view.analyze_orphans(buildings, infos)


def _call_cleanup_orphans(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Cascade-delete only passive transport tiles with unmatched connectors.

    Each round removes tiles reported by analyze_orphans, then re-indexes the
    remaining world. Removing a dangling tail exposes its predecessor as the next
    orphan, so an abandoned branch is removed completely without touching machines
    or a different connected branch.
    """
    try:
        args = _clean_args("cleanup_orphans", arguments)
        dry_run = args.get("dry_run", True)
        dry_run = True if dry_run is None else bool(dry_run)
        max_rounds = args.get("max_rounds", 8)
        max_delete = args.get("max_delete", 1000)
        for name, v, lo, hi in (("max_rounds", max_rounds, 1, 64), ("max_delete", max_delete, 1, 5000)):
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise ValueError("%s must be an integer in %d..%d" % (name, lo, hi))
    except (ValueError, TypeError) as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    removed, rounds = [], []
    if dry_run:
        state, err = _fetch_state(True, False)
        buildings = [b for b in (state.get("buildings") or []) if isinstance(b, dict)] if err is None else []
        infos, _ = _collect_infos({b.get("definition") for b in buildings if isinstance(b.get("definition"), str)}) if err is None else ({}, [])
        report = None
        for _ in range(max_rounds):
            report = _orphan_report_for(buildings, infos)
            ids = sorted({str(e["id"]) for e in report["orphan_endpoints"]})
            if not ids:
                break
            if len(removed) + len(ids) > max_delete:
                return _tool_text({"ok": False, "dry_run": True, "removed_ids": removed, "rounds": rounds,
                                   "error": {"code": "DELETE_LIMIT_EXCEEDED", "message": "cleanup would delete more than max_delete=%d; nothing was deleted" % max_delete}}, is_error=True)
            rounds.append({"round": len(rounds) + 1, "removed_count": len(ids), "removed_ids": ids})
            removed.extend(ids)
            gone = set(ids)
            buildings = [b for b in buildings if str(b.get("id")) not in gone]
        return _tool_text({"ok": err is None, "dry_run": True, "removed_count": len(removed), "removed_ids": removed,
                           "rounds": rounds, "remaining_orphan_count": None if report is None else report["orphan_count"],
                           **({"error": err} if err else {})}, is_error=err is not None)
    # Live: delete one analysis batch at a time, refetching the authoritative state.
    for _ in range(max_rounds):
        state, err = _fetch_state(True, False)
        if err is not None:
            return _tool_text({"ok": False, "dry_run": False, "removed_ids": removed, "rounds": rounds, "error": err}, is_error=True)
        buildings = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
        infos, _ = _collect_infos({b.get("definition") for b in buildings if isinstance(b.get("definition"), str)})
        report = _orphan_report_for(buildings, infos)
        ids = sorted({str(e["id"]) for e in report["orphan_endpoints"]})
        if not ids:
            return _tool_text({"ok": True, "dry_run": False, "removed_count": len(removed), "removed_ids": removed,
                               "rounds": rounds, "remaining_orphan_count": report["orphan_count"]})
        if len(removed) + len(ids) > max_delete:
            return _tool_text({"ok": False, "dry_run": False, "removed_ids": removed, "rounds": rounds,
                               "error": {"code": "DELETE_LIMIT_EXCEEDED", "message": "further orphan batch exceeds max_delete=%d; remaining state kept" % max_delete}}, is_error=True)
        response = _rpc("delete_buildings", {"ids": ids, "force": True})
        if not response.get("ok"):
            return _tool_text({"ok": False, "dry_run": False, "removed_ids": removed, "rounds": rounds,
                               "error": response.get("error") or {"code": "INTERNAL", "message": "delete_buildings failed"}}, is_error=True)
        result = response.get("result") or {}
        deleted = result.get("deleted")
        if isinstance(deleted, bool) or not isinstance(deleted, int) or deleted != len(ids):
            return _tool_text({"ok": False, "dry_run": False, "removed_count": len(removed), "removed_ids": removed,
                               "rounds": rounds, "delete_result": result,
                               "error": {"code": "DELETE_INCOMPLETE", "message": "bridge reported %r deleted for %d requested orphan ids; stopping and requiring a live state check" % (deleted, len(ids))}}, is_error=True)
        removed.extend(ids)
        rounds.append({"round": len(rounds) + 1, "removed_count": len(ids), "removed_ids": ids, "delete_result": result})
    return _tool_text({"ok": True, "dry_run": False, "removed_count": len(removed), "removed_ids": removed,
                       "rounds": rounds, "remaining_orphan_count": None, "truncated": True,
                       "note": "max_rounds reached; call cleanup_orphans again to continue"})


def _cascade_old_orphans(eligible_ids, max_rounds=8, max_delete=1000):
    """Delete ONLY newly orphaned remnants of an adjusted batch, one verified round at a time."""
    removed, rounds = [], []
    for _ in range(max_rounds):
        state, err = _fetch_state(True, False)
        if err is not None:
            return {"ok": False, "removed_ids": removed, "removed_count": len(removed), "rounds": rounds, "error": err}
        buildings = [b for b in state.get("buildings") or [] if isinstance(b, dict)]
        infos, _ = _collect_infos({b.get("definition") for b in buildings if isinstance(b.get("definition"), str)})
        report = _orphan_report_for(buildings, infos)
        ids = sorted({str(e["id"]) for e in report["orphan_endpoints"] if str(e["id"]) in eligible_ids})
        if not ids:
            return {"ok": True, "removed_ids": removed, "removed_count": len(removed), "rounds": rounds, "remaining_eligible_orphans": 0}
        if len(removed) + len(ids) > max_delete:
            return {"ok": False, "removed_ids": removed, "removed_count": len(removed), "rounds": rounds,
                    "error": {"code": "DELETE_LIMIT_EXCEEDED", "message": "automatic cleanup would exceed max_delete=%d; remaining old orphans kept" % max_delete}}
        response = _rpc("delete_buildings", {"ids": ids, "force": True})
        if not response.get("ok"):
            return {"ok": False, "removed_ids": removed, "removed_count": len(removed), "rounds": rounds,
                    "error": response.get("error") or {"code": "INTERNAL", "message": "delete_buildings failed"}}
        result = response.get("result") or {}
        deleted = result.get("deleted")
        if isinstance(deleted, bool) or not isinstance(deleted, int) or deleted != len(ids):
            return {"ok": False, "removed_ids": removed, "removed_count": len(removed), "rounds": rounds, "delete_result": result,
                    "error": {"code": "DELETE_INCOMPLETE", "message": "bridge reported %r deleted for %d old orphan ids; inspect live state" % (deleted, len(ids))}}
        removed.extend(ids)
        rounds.append({"round": len(rounds) + 1, "removed_count": len(ids), "removed_ids": ids, "delete_result": result})
    return {"ok": False, "removed_ids": removed, "removed_count": len(removed), "rounds": rounds, "truncated": True,
            "error": {"code": "AUTO_CLEANUP_INCOMPLETE", "message": "automatic cleanup reached max_rounds=%d; call cleanup_orphans to continue" % max_rounds}}


def _call_adjust_lines(arguments: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Delete obsolete lines then deploy a replacement batch as two explicit phases."""
    try:
        args = _clean_args("adjust_lines", arguments)
        dry_run = args.get("dry_run", True)
        dry_run = True if dry_run is None else bool(dry_run)
        delete_ids = args.get("delete_ids", [])
        if not isinstance(delete_ids, list) or not all(isinstance(x, str) and x for x in delete_ids) or len(set(delete_ids)) != len(delete_ids):
            raise ValueError("delete_ids must be an array of distinct non-empty building id strings")
        raw_items = args.get("items")
        if raw_items:
            validated = factory.validate_items(raw_items)
            expanded = {"items": validated, "copies": 1, "item_count": len(validated)}
        else:
            expanded = {"items": [], "copies": 0, "item_count": 0}
        if not delete_ids and not expanded["items"]:
            raise ValueError("give at least one of delete_ids or items")
        force = args.get("force", True)
        force = True if force is None else bool(force)
    except (ValueError, TypeError) as exc:
        return _tool_error("INVALID_ARGS", str(exc))
    payload: Dict[str, Any] = {"ok": True, "dry_run": dry_run, "delete_ids": delete_ids, "deleted_count": 0,
                               "item_count": expanded["item_count"], "copies": expanded.get("copies", 0), "items": expanded["items"]}
    prior_check = None
    if expanded["items"]:
        check, warnings, touched = _preflight_entities(expanded["items"], ignore_ids=set(delete_ids))
        conflicts = int((check or {}).get("conflict_count", 0))
        prior_check = check
        payload.update({"preflight_checked": check is not None, "valid": check is not None and conflicts == 0,
                        "conflict_count": conflicts, "conflicts": (check or {}).get("conflicts", [])[:50],
                        "orphan_count": int((check or {}).get("orphan_count", 0)), "orphan_endpoints": (check or {}).get("orphan_endpoints", []),
                        "warnings": warnings, "islands_checked": touched})
        if not payload["valid"]:
            payload.update({"ok": False, "error": {"code": "ROUTE_PREFLIGHT_FAILED", "message": "nothing deleted or placed: replacement fails preflight after planned deletions"}})
            return _tool_text(payload, is_error=True)
    if dry_run:
        payload["would_delete_count"] = len(delete_ids)
        return _tool_text(payload)
    # Snapshot which existing passive connections were already healthy before the change.
    # Automatic cleanup is scoped to OLD ids that become orphaned by this adjustment:
    # freshly deployed stubs and unrelated pre-existing lines are never swept implicitly.
    eligible_old = set()
    if delete_ids:
        old_state, old_err = _fetch_state(True, False)
        if old_err is not None:
            payload.update({"ok": False, "error": old_err})
            return _tool_text(payload, is_error=True)
        old_buildings = [b for b in old_state.get("buildings") or [] if isinstance(b, dict)]
        old_infos, _ = _collect_infos({b.get("definition") for b in old_buildings if isinstance(b.get("definition"), str)})
        old_report = _orphan_report_for(old_buildings, old_infos)
        already_orphan = {str(e["id"]) for e in old_report["orphan_endpoints"]}
        eligible_old = {str(b.get("id")) for b in old_buildings if b.get("id") is not None} - already_orphan - set(delete_ids)

    def _auto_cleanup():
        if not delete_ids:
            return
        report = _cascade_old_orphans(eligible_old)
        report["scope"] = "old_buildings_newly_orphaned_by_this_adjustment"
        payload["auto_cleanup"] = report
        if not report.get("ok") and payload.get("ok"):
            payload["ok"] = False
            payload["error"] = report.get("error") or {"code": "AUTO_CLEANUP_INCOMPLETE", "message": "automatic cleanup needs a live state check"}
    if delete_ids:
        response = _rpc("delete_buildings", {"ids": delete_ids, "force": force})
        if not response.get("ok"):
            payload.update({"ok": False, "error": response.get("error") or {"code": "INTERNAL", "message": "delete_buildings failed"}})
            return _tool_text(payload, is_error=True)
        payload["delete_result"] = response.get("result")
        deleted = (response.get("result") or {}).get("deleted")
        if isinstance(deleted, bool) or not isinstance(deleted, int) or deleted != len(delete_ids):
            payload["deletion_completed"] = False
            payload["deleted_count"] = deleted if isinstance(deleted, int) and not isinstance(deleted, bool) else 0
            payload.update({"ok": False, "error": {"code": "DELETE_INCOMPLETE", "message": "bridge deleted %r of %d requested ids; replacement was not attempted; inspect live state before retrying" % (deleted, len(delete_ids))}})
            return _tool_text(payload, is_error=True)
        payload["deleted_count"] = deleted
    if not expanded["items"]:
        _auto_cleanup()
        return _tool_text(payload, is_error=not payload["ok"])
    response = _rpc("place_buildings", {"items": expanded["items"], "force": force})
    if not response.get("ok"):
        payload.update({"ok": False, "deletion_completed": bool(delete_ids), "error": response.get("error") or {"code": "INTERNAL", "message": "place_buildings failed"}})
        _auto_cleanup()
        return _tool_text(payload, is_error=True)
    result = response.get("result") or {}
    payload.update({"succeeded": result.get("succeeded"), "failed": result.get("failed"), "results": result.get("results"), "deletion_completed": bool(delete_ids)})
    failed = result.get("failed")
    if isinstance(failed, int) and not isinstance(failed, bool) and failed > 0:
        payload.update({"ok": False, "error": {"code": "PLACEMENT_PARTIAL", "message": "%d replacement item(s) were not placed; inspect live state" % failed}})
        _auto_cleanup()
        return _tool_text(payload, is_error=True)
    _auto_cleanup()
    return _tool_text(payload, is_error=not payload["ok"])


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
    "set_acceleration",
    "plan_line_array",
    "adjust_lines",
    "cleanup_orphans",
    "plan_parallel_line",
    "plan_overpass",
    "audit_game_tools",
    "find_game_tools",
    "query_shape_recipe",
    "plan_shape_recipe",
    "plan_goal_recipes",
    "plan_machine_connection",
    "plan_extractor_connection",
    "plan_cutter",
    "inspect_display",
    "inspect_controlled_signal_receiver",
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
    if name == "set_acceleration":
        return _call_set_acceleration(arguments)
    if name == "plan_line_array":
        return _call_plan_line_array(arguments)
    if name == "adjust_lines":
        return _call_adjust_lines(arguments)
    if name == "cleanup_orphans":
        return _call_cleanup_orphans(arguments)
    if name == "plan_parallel_line":
        return _call_plan_parallel_line(arguments)
    if name == "plan_overpass":
        return _call_plan_overpass(arguments)
    if name == "audit_game_tools":
        return _call_audit_game_tools(arguments)
    if name == "find_game_tools":
        return _call_find_game_tools(arguments)
    if name == "query_shape_recipe":
        return _call_query_shape_recipe(arguments)
    if name == "plan_shape_recipe":
        return _call_plan_shape_recipe(arguments)
    if name == "plan_goal_recipes":
        return _call_plan_goal_recipes(arguments)
    if name == "plan_machine_connection":
        return _call_plan_machine_connection(arguments)
    if name == "plan_extractor_connection":
        return _call_plan_extractor_connection(arguments)
    if name == "plan_cutter":
        return _call_plan_cutter(arguments)
    if name == "inspect_display":
        return _call_inspect_display(arguments)
    if name == "inspect_controlled_signal_receiver":
        return _call_inspect_controlled_signal_receiver(arguments)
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
                "serverInfo": {"name": SERVER_NAME, "version": RELEASE_VERSION,
                               "implementationVersion": SERVER_VERSION},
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
