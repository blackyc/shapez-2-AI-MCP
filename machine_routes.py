"""Single-layer machine ports and short belt interconnects.

Uses live building_info footprints/connectors through world_view transforms.
This plans registered machines and simple orthogonal belts; it is not a
general routing solver. Actual placement is delegated by mcp_server.py.
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple
import shape_recipes
import world_view

EXTRACTOR = "ExtractorDefaultInternalVariant"
PAINTER = "PainterDefaultInternalVariant"
CUTTER_MODES = {
    "full": "CutterDefaultInternalVariant",
    "full_mirrored": "CutterDefaultInternalVariantMirrored",
    "half": "CutterHalfInternalVariant",
}
STACKER_STRAIGHT = "StackerStraightInternalVariant"
STACKER_DEFAULT = "StackerDefaultInternalVariant"
STACKER_MIRRORED = "StackerDefaultInternalVariantMirrored"
ROTATORS = {
    "cw": "RotatorOneQuadInternalVariant", "ccw": "RotatorOneQuadCCWInternalVariant",
    "half": "RotatorHalfInternalVariant",
}
SOURCES = [
    "Game.Content/FullCutterSimulation.cs:113-125 (input; provider 0 Left, 1 Right)",
    "Game.Content/HalfCutterSimulation.cs:65-75 (HalfCutter emits RightSide only)",
    "Game.Content/BeltLift1LayerSimulation.cs (provider/receiver boundary; lifts not planned here)",
]
BELT_DEFINITIONS = (
    "BeltDefaultForwardInternalVariant",
    "BeltDefaultLeftInternalVariant",
    "BeltDefaultLeftInternalVariantMirrored",
)


def _require_info(definition, infos):
    info = (infos or {}).get(definition)
    if not isinstance(info, dict) or "__error__" in info:
        raise ValueError("no building_info for %s; machine ports cannot be inferred" % definition)
    if not isinstance(info.get("tiles"), list) or not isinstance(info.get("connectors"), list):
        raise ValueError("building_info for %s lacks tiles/connectors" % definition)
    return info


def placement(definition, x, y, z=0, rotation=0, id="planned_machine"):
    return {"id": id, "definition": definition, "x": int(x), "y": int(y), "z": int(z),
            "rotation": int(rotation) % 4}


def machine_ports(definition, x, y, z, rotation, infos):
    """Return typed item ports, retaining raw connector indices and world positions."""
    info = _require_info(definition, infos)
    b = placement(definition, x, y, z, rotation)
    raw = world_view.world_connectors(b, info["connectors"])
    ins = [c for c in raw if c["medium"] == "item" and c["flow"] == "in"]
    outs = [c for c in raw if c["medium"] == "item" and c["flow"] == "out"]
    roles = {}
    if definition == EXTRACTOR:
        if len(outs) != 1:
            raise ValueError("ExtractorDefault must expose exactly one item output")
        roles[outs[0]["index"]] = "output"
    elif definition in CUTTER_MODES.values():
        if len(ins) != 1:
            raise ValueError("cutter must expose exactly one item input")
        roles[ins[0]["index"]] = "input"
        if definition == CUTTER_MODES["half"]:
            if len(outs) != 1:
                raise ValueError("CutterHalf must expose exactly one item output")
            roles[outs[0]["index"]] = "right"
        else:
            if len(outs) != 2:
                raise ValueError("full cutter must expose exactly two item outputs")
            # Game item-provider order is 0 Left, 1 Right. Confirm raw connector order
            # in live building_info; provider index is reported explicitly.
            for provider, c in enumerate(outs):
                roles[c["index"]] = "left" if provider == 0 else "right"
    elif definition in (STACKER_STRAIGHT, STACKER_DEFAULT, STACKER_MIRRORED):
        if len(ins) != 2 or len(outs) != 1:
            raise ValueError("stacker must expose two item inputs and one output")
        for c, role in zip(sorted(ins, key=lambda c: (c["z"], c["index"])), ("lower", "upper")):
            roles[c["index"]] = role
        roles[outs[0]["index"]] = "output"
    elif definition == PAINTER or definition in ROTATORS.values():
        if len(ins) != 1 or len(outs) != 1:
            raise ValueError("machine must expose one item input and one output")
        roles[ins[0]["index"]] = "input"
        roles[outs[0]["index"]] = "output"
    else:
        for i, c in enumerate(ins):
            roles[c["index"]] = "input_%d" % i if len(ins) > 1 else "input"
        for i, c in enumerate(outs):
            roles[c["index"]] = "output_%d" % i if len(outs) > 1 else "output"
    result = []
    for c in raw:
        if c["medium"] != "item" or c["flow"] not in ("in", "out"):
            continue
        entry = {k: c[k] for k in ("index", "x", "y", "z", "direction", "flow", "kind", "io_type")}
        entry["role"] = roles.get(c["index"], c["flow"])
        entry["target"] = list(world_view.connector_target(c))
        result.append(entry)
    return result


def ports_sorted(ports, flow):
    """Keep raw order for providers; stacker roles are already spatial."""
    return [p for p in ports if p["flow"] == flow]


def choose_port(ports, flow, selector=None):
    """selector accepts a role or the raw connector index. Ambiguity is an error."""
    choices = ports_sorted(ports, flow)
    if not choices:
        raise ValueError("machine has no item %s port" % flow)
    if selector is None:
        if len(choices) != 1:
            raise ValueError("ambiguous %s ports: choose one of %s by role or index" % (
                flow, ", ".join("%s/index=%d" % (p["role"], p["index"]) for p in choices)))
        return choices[0]
    if isinstance(selector, bool):
        raise ValueError("port selector must be a role name or connector index")
    if isinstance(selector, int):
        matches = [p for p in choices if p["index"] == selector]
    elif isinstance(selector, str):
        matches = [p for p in choices if p["role"] == selector]
        if not matches and selector.isdigit():
            matches = [p for p in choices if p["index"] == int(selector)]
        if not matches and selector in ("in", "out"):
            matches = choices if len(choices) == 1 else []
    else:
        raise ValueError("port selector must be a role name or connector index")
    if not matches:
        raise ValueError("unknown %s port %r; available: %s" % (flow, selector, [
            {"role": p["role"], "index": p["index"]} for p in choices]))
    if len(matches) > 1:
        raise ValueError("port selector %r is ambiguous" % selector)
    return matches[0]


def belt_geometry(source, sink, source_port, sink_port, via=None):
    """Return candidate (points, items, start, end); source/sink are planned dicts."""
    s, t = source_port, sink_port
    if s["flow"] != "out" or t["flow"] != "in" or s["kind"] != "item_out" or t["kind"] != "item_in":
        raise ValueError("route needs an item_out source and item_in sink")
    if s["z"] != t["z"]:
        raise ValueError("UNSUPPORTED_Z_LAYER: belt interconnect requires equal port layers; use lifts explicitly (not planned)")
    start, end = tuple(s["target"]), tuple(t["target"])
    first_motion = s["direction"]
    last_motion = world_view.opposite_direction(t["direction"])
    if via is not None:
        if not isinstance(via, list):
            raise ValueError("via must be a list of intermediate {x,y} points")
        pts = []
        for p in via:
            if isinstance(p, dict) and isinstance(p.get("x"), int) and isinstance(p.get("y"), int) and not isinstance(p.get("x"), bool) and not isinstance(p.get("y"), bool):
                pts.append((p["x"], p["y"], s["z"]))
            elif isinstance(p, list) and len(p) in (2, 3) and all(isinstance(v, int) and not isinstance(v, bool) for v in p):
                if len(p) == 3 and p[2] != s["z"]:
                    raise ValueError("via points must stay on belt layer %d; lifts are not planned" % s["z"])
                pts.append((p[0], p[1], s["z"]))
            else:
                raise ValueError("via entries must be {x,y} integer points")
        candidates = [[start] + pts + [end]]
    else:
        candidates = []
        if start == end:
            candidates.append([start])
        else:
            # One-bend candidates, including straight runs. A corner is never duplicated
            # as an endpoint; zero-length segments are collapsed only when at an endpoint.
            for corner in ((end[0], start[1], s["z"]), (start[0], end[1], s["z"])):
                if corner == start or corner == end:
                    pts = [start, end]
                elif (corner[0] == start[0] and corner[1] == start[1]):
                    pts = [start, end]
                else:
                    pts = [start, corner, end]
                # drop duplicate adjacent points unlike _expand_waypoints, because a bend
                # at an endpoint is really just a straight run.
                compact = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
                if compact not in candidates:
                    candidates.append(compact)
    plans = []
    for pts in candidates:
        if len(pts) == 1:
            if first_motion != last_motion:
                continue
            x, y, z = pts[0]
            item = {"x": x, "y": y, "z": z, "rotation": world_view.DIR_NAMES.index(first_motion),
                    "definition": "BeltDefaultForwardInternalVariant"}
            items, turns = [item], 0
        else:
            try:
                planned = shape_plan_belt(pts)
            except ValueError:
                continue
            items, turns = planned["items"], planned["turns"]
            first = (items[1]["x"] - items[0]["x"], items[1]["y"] - items[0]["y"])
            last = (items[-1]["x"] - items[-2]["x"], items[-1]["y"] - items[-2]["y"])
            if first != world_view.DIR_VECTORS[first_motion] or last != world_view.DIR_VECTORS[last_motion]:
                continue
        plans.append({"points": [list(p) for p in pts], "items": items, "turns": turns,
                      "start": list(start), "end": list(end), "belt_count": len(items)})
    if not plans:
        raise ValueError("ROUTE_DIRECTION_MISMATCH: no simple route leaves source toward %s and enters sink toward %s; supply via waypoints" % (first_motion, last_motion))
    return plans


def shape_plan_belt(points):
    # Late import avoids duplicating the verified belt-turn table in mcp_server.py.
    import mcp_server
    # plan_path expands {x,y} waypoints; pass only x/y and the layer separately.
    return mcp_server.plan_path("belt", [{"x": p[0], "y": p[1]} for p in points], points[0][2] if len(points[0]) == 3 else 0)


def make_entities(source, sink, ports, belt_items, source_port, sink_port):
    """Combine planned endpoints/belts with deterministic IDs for flow checking."""
    src = dict(source, id="__route_source__")
    dst = dict(sink, id="__route_sink__")
    belts = [dict(e, id="__route_belt_%d__" % i) for i, e in enumerate(belt_items)]
    return [src] + belts + [dst], src["id"], dst["id"]


def trace_to_sink(entities, infos, source_id, sink_id):
    """Follow matched directed item links; report structured failures, never assume flow."""
    report = world_view.analyze_connections(entities, infos)
    adjacency = {}
    for edge in report["connections"]:
        if edge["medium"] != "item":
            continue
        adjacency.setdefault(edge["from"]["id"], []).append(edge["to"])
    visited, edges, current = set(), [], source_id
    while current != sink_id:
        if current in visited:
            return {"ok": False, "error": {"code": "FLOW_CYCLE", "message": "directed flow entered a cycle before reaching sink"}, "connections": edges, "audit": report}
        visited.add(current)
        choices = adjacency.get(current, [])
        if len(choices) != 1:
            return {"ok": False, "error": {"code": "FLOW_NOT_CONNECTED", "message": "expected one outgoing matched link from %s, found %d" % (current, len(choices))}, "connections": edges, "audit": report}
        nxt = choices[0]
        edges.append({"from": current, "to": nxt["id"], "kind": nxt["kind"], "at": nxt["at"]})
        current = nxt["id"]
        if len(edges) > len(entities) + 1:
            return {"ok": False, "error": {"code": "FLOW_CYCLE", "message": "flow did not terminate"}, "connections": edges, "audit": report}
    return {"ok": True, "connections": edges, "audit": report}


def cutter_plan(mode, rotation=0, input_shape=None):
    if mode not in CUTTER_MODES:
        raise ValueError("cutter mode must be full, full_mirrored or half")
    if not isinstance(rotation, int) or isinstance(rotation, bool) or rotation not in (0, 1, 2, 3):
        raise ValueError("rotation must be an integer 0..3")
    definition = CUTTER_MODES[mode]
    result = {"mode": mode, "definition": definition, "rotation": rotation,
              "mirrors": mode == "full_mirrored", "source": SOURCES[:2]}
    if input_shape is not None:
        canonical = shape_recipes.canonical_shape(input_shape)
        right = shape_recipes.cut_shape(canonical, "full", "right")
        left = shape_recipes.cut_shape(canonical, "full", "left")
        right = right if right else None
        left = left if left else None
        result["input_shape"] = canonical
        result["oracle_model"] = "ShapeOperationCut: RightSide quadrants 0,1; LeftSide quadrants 2,3 preserved"
        if mode == "half":
            result["expected_outputs"] = {"right": right}
            result["discarded"] = {"left": left}
            result["provider_indices"] = {"right": 0}
            result["output_note"] = "HalfCutter has one physical output wired to RightOutputLane; LeftSide is discarded."
        else:
            result["expected_outputs"] = {"left": left, "right": right}
            result["provider_indices"] = {"left": 0, "right": 1}
            result["output_note"] = "Provider 0 carries LeftSide, provider 1 carries RightSide; null means empty and the game drops it."
        if right is None and mode == "half":
            result["warning"] = "input has no right-side pieces; half cutter produces no output item"
        result["rotation_effect"] = "rotation changes footprint/ports only; ShapeOperationCut uses shape quadrants and does not rotate the recipe"
        result["live_oracle_verified"] = False
    return result


def extractor_patch(resources_payload, x, y, z=0, shape=None):
    """Require a resource patch of the requested shape containing the extractor anchor."""
    patches = (resources_payload or {}).get("shape_patches") or []
    found, errors = [], []
    for p in patches:
        if not isinstance(p, dict) or p.get("kind") != "shape":
            continue
        if shape is not None and p.get("shape") != shape_recipes.canonical_shape(shape):
            continue
        b = p.get("bounds") or {}
        try:
            inside = b["min_tile_x"] <= x <= b["max_tile_x"] and b["min_tile_y"] <= y <= b["max_tile_y"]
        except (KeyError, TypeError):
            errors.append({"message": "resource patch lacks tile bounds"})
            continue
        if inside:
            found.append({"shape": p.get("shape"), "bounds": b, "center": p.get("center")})
    if not found:
        raise ValueError("NOT_ON_RESOURCE: (%d,%d) is outside every matching shape-resource patch bounds" % (x, y))
    shapes = sorted({p["shape"] for p in found})
    if len(shapes) != 1:
        raise ValueError("resource shape ambiguous at (%d,%d): %s; pass resource shape explicitly" % (x, y, ", ".join(shapes)))
    return {"shape": shapes[0], "patches_containing_tile": found,
            "boundary_note": "bounds are a necessary condition; placement preflight checks terrain/buildability and obstruction"}


def machine_descriptor(value, name="machine"):
    if not isinstance(value, dict):
        raise ValueError("%s must be an object with definition,x,y,rotation" % name)
    required = ("definition", "x", "y")
    for k in required:
        if k not in value: raise ValueError("%s.%s is required" % (name, k))
    for k in ("x", "y", "z", "rotation"):
        v = value.get(k, 0)
        if not isinstance(v, int) or isinstance(v, bool):
            raise ValueError("%s.%s must be an integer" % (name, k))
    if not isinstance(value["definition"], str) or not value["definition"]:
        raise ValueError("%s.definition must be a non-empty string" % name)
    if value.get("rotation", 0) not in (0,1,2,3): raise ValueError("%s.rotation must be 0..3" % name)
    return placement(value["definition"], value["x"], value["y"], value.get("z",0), value.get("rotation",0))
