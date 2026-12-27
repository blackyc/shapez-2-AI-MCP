"""Client-side text world model for Shapez 2 (standard library only).

Turns bridge payloads (state / building_info / island_tiles) into text maps,
connector audits and flow traces so an agent can verify a factory without
screenshots. Nothing in this module talks to the game; mcp_server.py feeds it.

Conventions (same as the in-game bridge):
  * global tile coordinates (x, y, z): x grows East, y grows South, z = layer
  * rotation 0=East, 1=South, 2=West, 3=North; each step turns 90 degrees
    clockwise on screen (x right, y down). Local tiles and connector offsets of
    a building are rotated clockwise about the building origin tile:
      r=0 (x,y)  r=1 (-y,x)  r=2 (-x,-y)  r=3 (y,-x)
  * a connector "faces" a side of its tile: an item_out facing E links to the
    tile east of it, whose facing connector must face W. item_in faces the
    neighbour it accepts from (BeltDefaultVariant r0: in West, out East).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

DIR_NAMES = ("E", "S", "W", "N")
_DIR_ALIASES = {
    "e": "E", "east": "E",
    "s": "S", "south": "S",
    "w": "W", "west": "W",
    "n": "N", "north": "N",
    "up": "Up", "down": "Down",
}
DIR_VECTORS = {"E": (1, 0), "S": (0, 1), "W": (-1, 0), "N": (0, -1)}
DIR_ARROWS = {"E": ">", "S": "v", "W": "<", "N": "^"}
OPPOSITE = {"E": "W", "W": "E", "S": "N", "N": "S", "Up": "Down", "Down": "Up"}

RESERVED_GLYPHS = set(" #n.B")
_GLYPH_POOL = [ch for ch in ("ABCDEFGHIJKLMNOPQRSTUVWXYZ" "abcdefghijklmnopqrstuvwxyz" "0123456789" "!@$%&*+=~^:;<>-") if ch not in RESERVED_GLYPHS]
_GLYPH_HINTS = (
    ("Virtual", "V"), ("Sandbox", "z"), ("BeltPortSender", "o"), ("BeltPortReceiver", "O"),
    ("BeltFilter", "f"), ("BeltReader", "q"), ("Belt", "b"), ("Extractor", "e"),
    ("Cutter", "c"), ("Rotator", "r"), ("Painter", "p"), ("Stacker", "s"), ("Mixer", "m"),
    ("Trash", "t"), ("Merger", "M"), ("Splitter", "S"), ("CrystalGenerator", "k"),
    ("PinPusher", "P"), ("HalvesSwapper", "H"), ("Pump", "u"), ("PipeGate", "G"), ("Pipe", "i"),
    ("Lift", "L"), ("WireBridge", "w"), ("WireGlobal", "W"), ("WireTransmitter", "T"),
    ("ControlledSignal", "C"), ("Wire", "y"), ("LogicGate", "g"), ("Display", "d"),
    ("FluidStorage", "F"), ("FluidPortSender", "Y"), ("FluidPortReceiver", "Z"),
    ("ConstantSignal", "!"), ("Button", "?"), ("Label", "@"),
)


# --------------------------------------------------------------------------- #
# Rotation helpers
# --------------------------------------------------------------------------- #


def normalize_rotation(rotation: Any) -> int:
    try:
        return int(rotation) % 4
    except (TypeError, ValueError):
        return 0


def rotate_offset(x: Any, y: Any, rotation: Any) -> Tuple[int, int]:
    """Rotate a local tile offset clockwise by `rotation` quarter turns about the origin tile."""
    ix, iy = int(x), int(y)
    r = normalize_rotation(rotation)
    if r == 0:
        return ix, iy
    if r == 1:
        return -iy, ix
    if r == 2:
        return -ix, -iy
    return iy, -ix


def normalize_direction(direction: Any) -> str:
    """Accept short ('E','S','W','N','Up','Down') and long ('East','South','West','North') names.

    The live bridge emits full names in building_info, while unit tests and the
    world model use the short form; everything is normalised to the short form.
    """
    if not isinstance(direction, str):
        return ""
    return _DIR_ALIASES.get(direction.strip().lower(), "")


def rotate_direction(direction: Any, rotation: Any) -> str:
    """E/S/W/N turn clockwise; Up/Down (vertical connectors) stay unchanged."""
    d = normalize_direction(direction)
    if d in DIR_NAMES:
        return DIR_NAMES[(DIR_NAMES.index(d) + normalize_rotation(rotation)) % 4]
    return d


def opposite_direction(direction: Any) -> str:
    return OPPOSITE.get(str(direction), "")


def split_kind(kind: Any) -> Tuple[str, str]:
    """'item_out' -> ('item', 'out'); 'fluid_junction' -> ('fluid', 'junction')."""
    if not isinstance(kind, str) or not kind:
        return "", "junction"
    for suffix in ("_junction", "_out", "_in"):
        if kind.endswith(suffix):
            return kind[: -len(suffix)], suffix[1:]
    return kind, "junction"


def flows_compatible(a: str, b: str) -> bool:
    if a == "junction" or b == "junction":
        return True
    return (a == "out" and b == "in") or (a == "in" and b == "out")


# --------------------------------------------------------------------------- #
# World-space tiles and connectors
# --------------------------------------------------------------------------- #


def building_label(building: Dict[str, Any]) -> str:
    return "{}@({},{},{})r{}".format(
        building.get("definition", "?"),
        building.get("x", 0), building.get("y", 0), building.get("z", 0),
        normalize_rotation(building.get("rotation", 0)),
    )


def world_tiles(building: Dict[str, Any], tiles: Optional[Sequence[Dict[str, Any]]] = None) -> List[Tuple[int, int, int]]:
    """World (x, y, z) tiles occupied by a building, given its local footprint tiles."""
    bx, by, bz = int(building.get("x", 0)), int(building.get("y", 0)), int(building.get("z", 0))
    rot = normalize_rotation(building.get("rotation", 0))
    result: List[Tuple[int, int, int]] = []
    for t in tiles or []:
        if not isinstance(t, dict):
            continue
        lx, ly = t.get("x"), t.get("y")
        if lx is None or ly is None:
            continue
        ox, oy = rotate_offset(lx, ly, rot)
        result.append((bx + ox, by + oy, bz + int(t.get("z") or 0)))
    if not result:
        result.append((bx, by, bz))
    return result


def world_connectors(building: Dict[str, Any], connectors: Optional[Sequence[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Connectors of a placed building in world coordinates (rotated)."""
    bx, by, bz = int(building.get("x", 0)), int(building.get("y", 0)), int(building.get("z", 0))
    rot = normalize_rotation(building.get("rotation", 0))
    bid = str(building.get("id", ""))
    definition = str(building.get("definition", ""))
    out: List[Dict[str, Any]] = []
    for idx, c in enumerate(connectors or []):
        if not isinstance(c, dict) or "error" in c:
            continue
        direction, kind = normalize_direction(c.get("direction")), c.get("kind")
        if not direction or not isinstance(kind, str) or not kind:
            continue
        lx, ly = c.get("x"), c.get("y")
        if lx is None or ly is None:
            continue
        ox, oy = rotate_offset(lx, ly, rot)
        medium, flow = split_kind(kind)
        out.append({
            "building": bid, "index": idx, "definition": definition,
            "x": bx + ox, "y": by + oy, "z": bz + int(c.get("z") or 0),
            "direction": rotate_direction(direction, rot),
            "kind": kind, "medium": medium, "flow": flow,
            "io_type": c.get("io_type", ""),
        })
    return out


def connector_target(conn: Dict[str, Any]) -> Tuple[int, int, int]:
    """The neighbouring tile this connector faces (Up/Down move one layer)."""
    direction = conn.get("direction")
    dx, dy = DIR_VECTORS.get(direction, (0, 0))
    dz = 1 if direction == "Up" else (-1 if direction == "Down" else 0)
    return (conn["x"] + dx, conn["y"] + dy, conn["z"] + dz)


def _connector_key(conn: Dict[str, Any]) -> Tuple[str, int]:
    return (str(conn.get("building", "")), int(conn.get("index", 0)))


def _conn_ref(conn: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": conn["building"], "def": conn["definition"], "kind": conn["kind"],
        "dir": conn["direction"], "at": [conn["x"], conn["y"], conn["z"]],
    }


def _index_world(buildings: Sequence[Dict[str, Any]], info_by_definition: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    connectors: List[Dict[str, Any]] = []
    by_pos: Dict[Tuple[int, int, int], List[Dict[str, Any]]] = {}
    tile_owner: Dict[Tuple[int, int, int], str] = {}
    by_building: Dict[str, List[Dict[str, Any]]] = {}
    warnings: List[Dict[str, Any]] = []
    missing_defs: Set[str] = set()
    infos = info_by_definition if isinstance(info_by_definition, dict) else {}
    for b in buildings or []:
        if not isinstance(b, dict):
            continue
        bid = str(b.get("id", ""))
        definition = str(b.get("definition", ""))
        info = infos.get(definition)
        if info is None:
            if definition not in missing_defs:
                missing_defs.add(definition)
                warnings.append({"definition": definition, "message": "no building_info; footprint/connectors not modelled"})
            tile_owner.setdefault((int(b.get("x", 0)), int(b.get("y", 0)), int(b.get("z", 0))), "{}:{}".format(bid, definition))
            continue
        for t in world_tiles(b, info.get("tiles") or []):
            tile_owner.setdefault(t, "{}:{}".format(bid, definition))
        conns = world_connectors(b, info.get("connectors") or [])
        for c in conns:
            connectors.append(c)
            by_pos.setdefault((c["x"], c["y"], c["z"]), []).append(c)
        by_building[bid] = conns
    return {"connectors": connectors, "by_pos": by_pos, "tile_owner": tile_owner, "by_building": by_building, "warnings": warnings}


def _match_connectors(connectors: Sequence[Dict[str, Any]], by_pos: Dict[Tuple[int, int, int], List[Dict[str, Any]]]) -> Dict[Tuple[str, int], Tuple[str, int]]:
    """Greedy symmetric matching: explicit out<->in pairs first, junctions afterwards."""
    match: Dict[Tuple[str, int], Tuple[str, int]] = {}
    ordered = sorted(
        connectors,
        key=lambda c: (
            0 if c["flow"] == "out" else (1 if c["flow"] == "in" else 2),
            c["x"], c["y"], c["z"], str(c["building"]), int(c["index"]),
        ),
    )
    for c in ordered:
        key = _connector_key(c)
        if key in match:
            continue
        want = opposite_direction(c["direction"])
        if not want:
            continue
        best = None
        best_rank = None
        for o in by_pos.get(connector_target(c), []):
            okey = _connector_key(o)
            if okey == key or okey in match:
                continue
            if o["direction"] != want or o["medium"] != c["medium"]:
                continue
            if not flows_compatible(c["flow"], o["flow"]):
                continue
            rank = (0 if (c["flow"] != "junction" and o["flow"] != "junction") else 1, o["x"], o["y"], o["z"], str(o["building"]), int(o["index"]))
            if best_rank is None or rank < best_rank:
                best, best_rank = o, rank
        if best is not None:
            okey = _connector_key(best)
            match[key] = okey
            match[okey] = key
    return match


def _classify_unmatched(c: Dict[str, Any], by_pos: Dict[Tuple[int, int, int], List[Dict[str, Any]]], tile_owner: Dict[Tuple[int, int, int], str]) -> Tuple[str, str]:
    target = connector_target(c)
    candidates = by_pos.get(target, [])
    want = opposite_direction(c["direction"])
    facing = [o for o in candidates if o["direction"] == want]
    if not candidates:
        owner = tile_owner.get(target)
        if owner:
            owner_id = owner.split(":", 1)[0]
            if owner_id == str(c["building"]):
                return "points_into_own_building", owner
            return "occupied_by_building", owner
        return "empty_tile", ""
    if not facing:
        present = ",".join(sorted({o["kind"] + "@" + o["direction"] for o in candidates}))
        return "no_facing_connector", present
    same_medium = [o for o in facing if o["medium"] == c["medium"]]
    if not same_medium:
        present = ",".join(sorted({o["kind"] for o in facing}))
        return "medium_mismatch", present
    if any(flows_compatible(c["flow"], o["flow"]) for o in same_medium):
        present = ",".join(sorted({o["kind"] for o in same_medium}))
        return "neighbor_taken", present
    present = ",".join(sorted({o["kind"] for o in same_medium}))
    return "flow_conflict", present


# --------------------------------------------------------------------------- #
# Connection audit
# --------------------------------------------------------------------------- #


def analyze_connections(buildings: Sequence[Dict[str, Any]], info_by_definition: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    world = _index_world(buildings, info_by_definition)
    connectors = world["connectors"]
    match = _match_connectors(connectors, world["by_pos"])
    conn_by_key = {_connector_key(c): c for c in connectors}
    connections: List[Dict[str, Any]] = []
    seen_pairs: Set[Tuple[Tuple[str, int], Tuple[str, int]]] = set()
    for key, okey in match.items():
        pair = (key, okey) if key <= okey else (okey, key)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        a, b = conn_by_key[key], conn_by_key[okey]
        if a["flow"] == "in" and b["flow"] != "in":
            src, dst = b, a
        elif b["flow"] == "in" and a["flow"] != "in":
            src, dst = a, b
        elif a["flow"] == "out" and b["flow"] != "out":
            src, dst = a, b
        elif b["flow"] == "out" and a["flow"] != "out":
            src, dst = b, a
        else:
            src, dst = (a, b) if key <= okey else (b, a)
        connections.append({"medium": src["medium"], "from": _conn_ref(src), "to": _conn_ref(dst)})
    connections.sort(key=lambda e: (e["from"]["at"][1], e["from"]["at"][0], e["from"]["at"][2], str(e["from"]["id"]), e["from"]["kind"]))
    unmatched: List[Dict[str, Any]] = []
    for c in connectors:
        if _connector_key(c) in match:
            continue
        reason, detail = _classify_unmatched(c, world["by_pos"], world["tile_owner"])
        unmatched.append({
            "id": c["building"], "def": c["definition"], "kind": c["kind"], "dir": c["direction"],
            "at": [c["x"], c["y"], c["z"]], "target": list(connector_target(c)),
            "reason": reason, "detail": detail,
        })
    unmatched.sort(key=lambda u: (u["at"][1], u["at"][0], u["at"][2], str(u["id"]), u["kind"]))
    return {
        "connector_count": len(connectors),
        "connection_count": len(connections),
        "connections": connections,
        "unmatched": unmatched,
        "unmatched_count": len(unmatched),
        "all_connected": len(unmatched) == 0,
        "warnings": world["warnings"],
    }


_TRANSPORT_MARKERS = (
    "BeltDefault", "Merger", "Splitter", "PipeForward", "PipeLeft", "PipeJunction", "PipeCross",
    "PipeUpForward", "Lift1UpForward", "Lift1DownForward",
)


def is_transport_definition(definition: Any) -> bool:
    """True for passive conveyor/pipe segments whose open ports are dangling links."""
    name = str(definition or "")
    return any(name.startswith(marker) or marker in name for marker in _TRANSPORT_MARKERS)


def analyze_orphans(
    buildings: Sequence[Dict[str, Any]],
    info_by_definition: Dict[str, Dict[str, Any]],
    scope_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Find conveyor/pipe endpoints with no valid peer (head, tail or open junction).

    A connector counts as linked only when the opposite facing connector on the adjacent
    tile is matched (same medium and compatible flow). Legitimate machine ports are not
    reported; only passive transport segments with dangling ends are.
    """
    world = _index_world(buildings, info_by_definition)
    match = _match_connectors(world["connectors"], world["by_pos"])
    labels = {str(b.get("id", "")): b for b in buildings or [] if isinstance(b, dict)}
    scope = {str(x) for x in scope_ids} if scope_ids is not None else None
    endpoints: List[Dict[str, Any]] = []
    role_counts = {"head": 0, "tail": 0, "junction": 0}
    for c in world["connectors"]:
        if scope is not None and c["building"] not in scope:
            continue
        if not is_transport_definition(c["definition"]):
            continue
        if _connector_key(c) in match:
            continue
        reason, detail = _classify_unmatched(c, world["by_pos"], world["tile_owner"])
        role = {"in": "head", "out": "tail"}.get(c["flow"], "junction")
        role_counts[role] += 1
        b = labels.get(c["building"], {})
        endpoints.append({
            "id": c["building"], "definition": c["definition"], "label": building_label(b),
            "role": role, "kind": c["kind"], "dir": c["direction"],
            "at": [c["x"], c["y"], c["z"]], "target": list(connector_target(c)),
            "reason": reason, "detail": detail,
        })
    endpoints.sort(key=lambda e: (e["at"][1], e["at"][0], e["at"][2], str(e["id"]), e["kind"]))
    return {
        "orphan_count": len(endpoints), "orphan_endpoints": endpoints,
        "orphan_building_count": len({e["id"] for e in endpoints}),
        "orphan_roles": role_counts, "orphan_free": len(endpoints) == 0,
        "warnings": list(world["warnings"]),
    }


def exit_block_conflicts(
    existing: Sequence[Dict[str, Any]],
    planned: Sequence[Dict[str, Any]],
    info_by_definition: Dict[str, Dict[str, Any]],
    max_conflicts: int = 100,
) -> Dict[str, Any]:
    """Report planned tiles that sit on another building's open exit without receiving it.

    Overlay existing + planned buildings, match physical connectors, and flag any outgoing
    connector whose target tile belongs to a planned building but has no valid peer there.
    A route that plugs into the exit with the correctly facing receiver is allowed.
    """
    tagged_existing = [dict(b, id=str(b.get("id", "__existing_%d__" % i))) for i, b in enumerate(existing or []) if isinstance(b, dict)]
    tagged_planned = [dict(e, id="__planned_%d__" % i) for i, e in enumerate(planned or []) if isinstance(e, dict)]
    combined = tagged_existing + tagged_planned
    world = _index_world(combined, info_by_definition)
    match = _match_connectors(world["connectors"], world["by_pos"])
    conflicts: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    truncated = 0
    for c in world["connectors"]:
        if c["flow"] == "in" or _connector_key(c) in match:
            continue
        target = connector_target(c)
        owner = world["tile_owner"].get(target)
        if not owner:
            continue
        owner_id = owner.split(":", 1)[0]
        if owner_id == c["building"] or not owner_id.startswith("__planned_"):
            continue
        if not owner_id.endswith("__"):
            continue
        try:
            idx = int(owner_id[len("__planned_"):-2])
        except ValueError:
            continue
        if len(conflicts) >= max_conflicts:
            truncated += 1
            continue
        conflicts.append({
            "entity": idx, "definition": tagged_planned[idx].get("definition"),
            "at": list(target), "reason": "blocks_exit",
            "detail": "planned %s occupies the open %s exit from %s" % (owner, c["medium"], building_label(next((b for b in combined if str(b.get("id")) == c["building"]), {"id": c["building"], "definition": c["definition"], "x": c["x"], "y": c["y"], "z": c["z"]}))),
            "blocked_source": {"id": c["building"], "definition": c["definition"], "kind": c["kind"], "dir": c["direction"], "at": [c["x"], c["y"], c["z"]], "target": list(target)},
        })
    if truncated:
        warnings.append({"message": "%d more exit-block conflicts omitted" % truncated})
    return {"conflicts": conflicts, "conflict_count": len(conflicts) + truncated, "warnings": warnings}


def trace_flow(
    buildings: Sequence[Dict[str, Any]],
    info_by_definition: Dict[str, Dict[str, Any]],
    start_building_id: str,
    max_steps: int = 200,
) -> Dict[str, Any]:
    world = _index_world(buildings, info_by_definition)
    connectors = world["connectors"]
    match = _match_connectors(connectors, world["by_pos"])
    conn_by_key = {_connector_key(c): c for c in connectors}
    by_building = world["by_building"]
    start_id = str(start_building_id)
    labels = {str(b.get("id", "")): building_label(b) for b in buildings or [] if isinstance(b, dict)}
    warnings = list(world["warnings"])
    paths: List[Dict[str, Any]] = []

    def end_for(c: Dict[str, Any], path: List[str], reason: str, detail: str) -> Dict[str, Any]:
        return {
            "nodes": list(path),
            "end": {
                "from": c["building"], "kind": c["kind"], "dir": c["direction"],
                "at": [c["x"], c["y"], c["z"]], "target": list(connector_target(c)),
                "reason": reason, "detail": detail,
            },
        }

    start_conns = by_building.get(start_id, [])
    start_outs = [c for c in start_conns if c["flow"] in ("out", "junction")]
    if not start_outs:
        paths.append({"nodes": [start_id], "end": {"from": start_id, "reason": "no_output", "detail": "building has no output/junction connector"}})
        return {"start": start_id, "paths": paths, "warnings": warnings, "nodes": labels}

    stack: List[Tuple[Tuple[str, int], List[str], int]] = []
    for c in start_outs:
        key = _connector_key(c)
        m = match.get(key)
        if m is None:
            reason, detail = _classify_unmatched(c, world["by_pos"], world["tile_owner"])
            paths.append(end_for(c, [start_id], reason, detail))
            continue
        o = conn_by_key[m]
        stack.append((m, [start_id, o["building"]], 1))

    steps = 0
    max_expansions = 5000
    while stack and steps < max_expansions:
        steps += 1
        entry_key, path, hops = stack.pop()
        entry = conn_by_key[entry_key]
        bid = entry["building"]
        medium = entry["medium"]
        if hops > max_steps:
            paths.append({"nodes": path, "end": {"from": bid, "reason": "max_steps", "detail": "stopped after %d hops" % max_steps}})
            continue
        outs = [
            c for c in by_building.get(bid, [])
            if _connector_key(c) != entry_key and c["medium"] == medium and c["flow"] in ("out", "junction")
        ]
        if not outs:
            paths.append({"nodes": path, "end": {"from": bid, "kind": entry["kind"], "dir": entry["direction"], "at": [entry["x"], entry["y"], entry["z"]], "reason": "terminal_no_output", "detail": "no outgoing connector of medium " + medium}})
            continue
        for c in outs:
            key = _connector_key(c)
            m = match.get(key)
            if m is None:
                reason, detail = _classify_unmatched(c, world["by_pos"], world["tile_owner"])
                paths.append(end_for(c, path, reason, detail))
                continue
            o = conn_by_key[m]
            nbid = o["building"]
            if nbid in path:
                paths.append({
                    "nodes": list(path) + [nbid],
                    "end": {
                        "from": c["building"], "kind": c["kind"], "dir": c["direction"],
                        "at": [c["x"], c["y"], c["z"]], "target": [o["x"], o["y"], o["z"]],
                        "reason": "loop", "detail": "re-enters building " + nbid,
                    },
                })
                continue
            stack.append((m, path + [nbid], hops + 1))
    if stack:
        warnings.append({"message": "trace truncated after %d expansions (%d branches pending)" % (steps, len(stack))})
    return {"start": start_id, "paths": paths, "warnings": warnings, "nodes": labels}


# --------------------------------------------------------------------------- #
# Terrain + placement preflight + ASCII map
# --------------------------------------------------------------------------- #


def empty_grid(x0: int, y0: int, x1: int, y1: int, fill: str = " ") -> List[List[str]]:
    return [[fill] * (x1 - x0 + 1) for _ in range(y1 - y0 + 1)]


def apply_terrain(grid: List[List[str]], x0: int, y0: int, layer: Dict[str, Any]) -> None:
    """Overlay one island_tiles layer ({x0,y0,rows}) onto the grid; spaces are skipped."""
    if not isinstance(layer, dict):
        return
    lx0 = int(layer.get("x0", 0))
    ly0 = int(layer.get("y0", 0))
    height = len(grid)
    width = len(grid[0]) if height else 0
    for i, row in enumerate(layer.get("rows") or []):
        if not isinstance(row, str):
            continue
        r = ly0 + i - y0
        if r < 0 or r >= height:
            continue
        for j, ch in enumerate(row):
            c = lx0 + j - x0
            if 0 <= c < width and ch != " ":
                grid[r][c] = ch


def terrain_lookup(responses: Sequence[Dict[str, Any]]) -> Tuple[Dict[Tuple[int, int, int], str], Set[int]]:
    """Flatten island_tiles responses into {(x,y,z): char} plus the set of layers seen."""
    lookup: Dict[Tuple[int, int, int], str] = {}
    layers: Set[int] = set()
    for resp in responses or []:
        if not isinstance(resp, dict):
            continue
        for layer in resp.get("layers") or []:
            if not isinstance(layer, dict):
                continue
            try:
                z = int(layer.get("layer", 0))
                x0 = int(layer.get("x0", 0))
                y0 = int(layer.get("y0", 0))
            except (TypeError, ValueError):
                continue
            layers.add(z)
            for i, row in enumerate(layer.get("rows") or []):
                if not isinstance(row, str):
                    continue
                for j, ch in enumerate(row):
                    if ch != " ":
                        lookup[(x0 + j, y0 + i, z)] = ch
    return lookup, layers


def tile_owners(buildings: Sequence[Dict[str, Any]], info_by_definition: Dict[str, Dict[str, Any]]) -> Dict[Tuple[int, int, int], str]:
    """Map occupied world tiles to 'id:definition' labels."""
    owner: Dict[Tuple[int, int, int], str] = {}
    infos = info_by_definition if isinstance(info_by_definition, dict) else {}
    for b in buildings or []:
        if not isinstance(b, dict):
            continue
        definition = str(b.get("definition", ""))
        info = infos.get(definition)
        label = "{}:{}".format(b.get("id", "?"), definition)
        for t in world_tiles(b, (info or {}).get("tiles") or []):
            owner.setdefault(t, label)
    return owner


def placement_conflicts(
    entities: Sequence[Dict[str, Any]],
    info_by_definition: Dict[str, Dict[str, Any]],
    terrain: Dict[Tuple[int, int, int], str],
    layers_available: Set[int],
    owner: Optional[Dict[Tuple[int, int, int], str]] = None,
    max_conflicts: int = 100,
) -> Dict[str, Any]:
    """Check planned building placements against terrain chars and each other."""
    conflicts: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    infos = info_by_definition if isinstance(info_by_definition, dict) else {}
    seen: Dict[Tuple[int, int, int], int] = {}
    missing_defs: Set[str] = set()
    truncated = 0
    for idx, e in enumerate(entities or []):
        if not isinstance(e, dict):
            continue
        definition = str(e.get("definition", ""))
        info = infos.get(definition)
        if info is None and definition not in missing_defs:
            missing_defs.add(definition)
            warnings.append({"definition": definition, "message": "no building_info; footprint check used origin tile only"})
        tiles = world_tiles(e, (info or {}).get("tiles") or [])
        conflict: Optional[Tuple[str, Tuple[int, int, int], str]] = None
        for t in tiles:
            prev = seen.get(t)
            if prev is not None and prev != idx:
                if conflict is None:
                    conflict = ("design_overlap", t, "also placed by entity %d" % prev)
                continue
            seen.setdefault(t, idx)
        if conflict is None:
            for t in tiles:
                ch = terrain.get(t)
                if ch is None or ch == " ":
                    conflict = ("not_on_island", t, "")
                    break
                if t[2] not in layers_available:
                    conflict = ("layer_not_covered", t, "island_tiles did not return layer %d" % t[2])
                    break
                if ch == ".":
                    conflict = ("not_buildable", t, "valid island tile but not buildable")
                    break
                if ch == "n":
                    conflict = ("notch_tile", t, "notch tile; most buildings cannot be placed on it")
                    break
                if ch == "B":
                    conflict = ("occupied", t, (owner or {}).get(t, ""))
                    break
                if ch != "#":
                    conflict = ("unknown_tile", t, "unexpected terrain char %r" % ch)
                    break
        if conflict is not None:
            if len(conflicts) < max_conflicts:
                conflicts.append({
                    "entity": idx, "definition": definition, "at": list(conflict[1]),
                    "reason": conflict[0], "detail": conflict[2],
                })
            else:
                truncated += 1
    if truncated:
        warnings.append({"message": "%d more conflicts omitted" % truncated})
    return {"conflicts": conflicts, "conflict_count": len(conflicts) + truncated, "warnings": warnings}


def glyph_map(definitions: Sequence[str]) -> Dict[str, str]:
    """Assign one printable glyph per definition (unique, never a terrain char)."""
    defs: List[str] = []
    seen_defs: Set[str] = set()
    for d in definitions or []:
        if not isinstance(d, str) or d in seen_defs:
            continue
        seen_defs.add(d)
        defs.append(d)
    out: Dict[str, str] = {}
    used: Set[str] = set()
    for d in defs:
        for prefix, hint in _GLYPH_HINTS:
            if prefix in d and hint not in used and hint not in RESERVED_GLYPHS:
                out[d] = hint
                used.add(hint)
                break
    for d in defs:
        if d in out:
            continue
        for ch in _GLYPH_POOL:
            if ch not in used:
                out[d] = ch
                used.add(ch)
                break
        else:
            out[d] = "?"
    return out


def render_map(
    terrain: List[List[str]],
    x0: int,
    y0: int,
    z: int,
    buildings: Sequence[Dict[str, Any]],
    info_by_definition: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    """Overlay building glyphs onto a terrain grid (mutates terrain) and return rows + legend."""
    height = len(terrain)
    width = len(terrain[0]) if height else 0
    infos = info_by_definition if isinstance(info_by_definition, dict) else {}
    defs = sorted({str(b.get("definition", "")) for b in buildings or [] if isinstance(b, dict)})
    glyphs = glyph_map(defs)
    clipped = 0
    for b in buildings or []:
        if not isinstance(b, dict):
            continue
        definition = str(b.get("definition", ""))
        info = infos.get(definition)
        glyph = glyphs.get(definition, "?")
        for tx, ty, tz in world_tiles(b, (info or {}).get("tiles") or []):
            if tz != z:
                continue
            row, col = ty - y0, tx - x0
            if 0 <= row < height and 0 <= col < width:
                terrain[row][col] = glyph
            else:
                clipped += 1
    return {
        "rows": ["".join(r) for r in terrain],
        "legend": {g: d for d, g in glyphs.items()},
        "clipped_tiles": clipped,
    }
