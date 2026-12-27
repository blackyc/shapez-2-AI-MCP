"""Shape recipe algebra and small offline production planner.

Shape layers are stored bottom-first, each layer has four part positions in
clockwise order. Verified against ShapeOperationRotate.cs, ShapeOperationCut.cs,
ShapeOperationStack.cs and ShapeLogic.Collapse in the exported game scripts.
This is a planning model, not a runtime placement primitive.
"""

import heapq

MAX_LAYERS = 4
SHAPES = "CRSWP?"
COLORS = "urgbpyw"
EMPTY = "----"
MACHINES = {
    "extract": ["ExtractorDefaultInternalVariant"],
    "paint": ["PainterDefaultInternalVariant"],
    "cut_full": ["CutterDefaultInternalVariant"],
    "cut_half": ["CutterHalfInternalVariant"],
    "stack": ["StackerStraightInternalVariant", "StackerDefaultInternalVariant"],
    "rotate_cw": ["RotatorOneQuadInternalVariant"],
    "rotate_ccw": ["RotatorOneQuadCCWInternalVariant"],
}
SOURCES = [
    "Game.Content.Features/ShapeOperationRotate.cs:27-33",
    "Game.Content.Features/ShapeOperationCut.cs:35-43",
    "Game.Content.Features/ShapeOperationStack.cs:28-45",
    "Game.Content.Features/ShapeLogic.cs:360-548",
    "Game.Content/FullCutterSimulation.cs:74-105",
    "Game.Content/HalfCutterSimulation.cs:65-75",
]


def _canon_layer(raw):
    if isinstance(raw, (list, tuple)):
        if len(raw) != 4:
            raise ValueError("each layer needs exactly four parts")
        return "".join(raw)
    if raw == "":
        return EMPTY
    if len(raw) != 8:
        raise ValueError("each layer must be 8 characters, got %r" % raw)
    # Accept literal codes such as CuCuCuCu, CrCr----, RbRbRbRb.
    pairs = [raw[i:i + 2] for i in range(0, 8, 2)]
    for pair in pairs:
        if pair == "--":
            continue
        if len(pair) != 2 or pair[0] not in SHAPES or pair[1] not in COLORS + "uU":
            raise ValueError("invalid shape part %r (expected one of %r plus color)" % (pair, SHAPES))
    return raw


def parse_shape(shape):
    """Return compact bottom-first layers and reject malformed/ambient layers."""
    if not isinstance(shape, str) or not shape.strip():
        raise ValueError("shape must be a non-empty string")
    # Do not lowercase shape symbols: C/R/S/W/P are geometry, colors are lowercase.
    raw = [x.strip() for x in shape.strip().split(":")]
    if len(raw) > MAX_LAYERS:
        raise ValueError("shape exceeds %d layers" % MAX_LAYERS)
    layers = tuple(_canon_layer(x) for x in raw)
    if any(x == EMPTY for x in layers):
        raise ValueError("empty layer is not a valid stacked recipe")
    return layers


def canonical_shape(shape):
    return ":".join(parse_shape(shape))


def rotate_shape(shape, amount=1):
    """Quarter-turn clockwise per quadrant: each part index increases by amount."""
    amount = int(amount)
    if amount not in (-1, 0, 1, 2):
        raise ValueError("rotate amount must be -1, 0, 1 or 2")
    layers = parse_shape(shape)
    if amount == 0:
        return ":".join(layers)
    result = []
    for layer in layers:
        parts = [layer[i:i + 2] for i in range(0, 8, 2)]
        out = [None] * 4
        for i, part in enumerate(parts):
            out[(i + amount) % 4] = part
        result.append("".join(out))
    return ":".join(result)


def cut_shape(shape, mode="full", side="right"):
    """Return a half-cut result using game indices; half cutter keeps RightSide only."""
    mode = mode.lower()
    if mode not in ("full", "half"):
        raise ValueError("cut mode must be full or half")
    side = side.lower()
    if mode == "half" and side != "right":
        raise ValueError("HalfCutter discards LeftSide and outputs only RightSide")
    if side not in ("left", "right"):
        raise ValueError("side must be left or right")
    indices = (0, 1) if side == "right" else (2, 3)
    result = []
    for layer in parse_shape(shape):
        parts = [layer[i:i + 2] for i in range(0, 8, 2)]
        out = ["--"] * 4
        for i in indices:
            out[i] = parts[i]
        if any(p != "--" for p in out):
            result.append("".join(out))
    return ":".join(result)


def stack_shapes(lower, upper, max_layers=MAX_LAYERS):
    lo, hi = parse_shape(lower), parse_shape(upper)
    if len(lo) + len(hi) > max_layers:
        raise ValueError("stacked shape exceeds %d layers" % max_layers)
    return ":".join(lo + hi)


def _paint_uniform(shape, color):
    if color not in COLORS:
        raise ValueError("unknown color %r" % color)
    layers = parse_shape(shape)
    if len(layers) != 1:
        raise ValueError("basic uniform paint model handles one layer only")
    parts = [layers[0][i:i + 2] for i in range(0, 8, 2)]
    out = []
    for part in parts:
        if part == "--":
            out.append(part)
        elif part[0] == "P":
            raise ValueError("pin parts are not paintable by this model")
        else:
            out.append(part[0] + color)
    return "".join(out)


def analyze_shape(shape):
    layers = parse_shape(shape)
    info = []
    for n, layer in enumerate(layers, 1):
        parts = [layer[i:i + 2] for i in range(0, 8, 2)]
        info.append({"layer": n, "code": layer, "parts": parts,
                     "painted": any(p != "--" and p[1].lower() != "u" for p in parts),
                     "empty_parts": [i for i, p in enumerate(parts) if p == "--"]})
    return {"shape": ":".join(layers), "layer_count": len(layers),
            "layers": info, "uniform_color_per_layer": all(
                len({p[1] for p in l["parts"] if p != "--"}) <= 1 for l in info)}


def _state(s):
    return parse_shape(s)


def _key(layers):
    return tuple(layers)


def _shape(layers):
    return ":".join(layers)


def plan_shape(target, resources, colors=None, max_steps=8, max_states=1500):
    """Bounded BFS from available raw shape outputs to target.

    resources are raw one-layer shape strings, not assumed machine inputs.
    colors are available fluid color letters for optional uniform painting.
    Returns proof steps in execution order, or an explicit no_path plus reached
    count. This does not check unlock status, orientation, ports or throughput.
    """
    tgt = _state(target)
    if len(tgt) > 2:
        return {"ok": False, "error": {"code": "UNSUPPORTED_COMPLEX_RECIPE", "message": "recipe planner is limited to one or two layers; complex shapes are not solved"}, "target": _shape(tgt), "reachable": False}
    colors = set(colors or [])
    goal = _key(tgt)
    seen = {}
    q = []
    seq = 0
    for raw in resources or []:
        try:
            st = _state(raw)
        except ValueError:
            continue
        if len(st) != 1:
            continue
        k = _key(st)
        if k not in seen:
            seen[k] = {"shape": _shape(st), "op": "extract", "inputs": [], "depth": 0, "machine": MACHINES["extract"][0]}
            heapq.heappush(q, (0, len(st), seq, k)); seq += 1
    if goal in seen:
        node = seen[goal]
        return {"ok": True, "target": _shape(tgt), "resource_count": len(resources or []),
                "steps": [], "reachable": True, "reached_states": len(seen),
                "note": "target already supplied by an extracted raw resource"}

    def add(out, op, ins, depth, machine):
        nonlocal seq
        k = _key(out)
        if len(out) <= MAX_LAYERS and len(seen) < max_states and k not in seen:
            seen[k] = {"shape": _shape(out), "op": op, "inputs": [_shape(i) for i in ins],
                       "depth": depth, "machine": machine}
            heapq.heappush(q, (depth, len(out), seq, k)); seq += 1
            return True
        return False

    while q and len(seen) < max_states:
        _, _, _, k = heapq.heappop(q)
        node = seen[k]
        if node["depth"] >= max_steps:
            continue
        d = node["depth"] + 1
        # rotations, full cuts and half-cuts of newly reached states
        # Whole-shape quarter-turn machines only. RotatorHalfVariant handles
        # half of the shape and is not a 180-degree whole-shape turn; it is
        # deliberately excluded instead of emitting an incorrect recipe.
        for amt, op, machine in [(1, "rotate_cw", "rotate_cw"), (-1, "rotate_ccw", "rotate_ccw")]:
            try:
                out = _state(rotate_shape(node["shape"], amt))
            except ValueError:
                continue
            add(out, op, [k], d, MACHINES[machine][0])
        try:
            cut_full = _state(cut_shape(node["shape"], "full", "left"))
            cut_other = _state(cut_shape(node["shape"], "full", "right"))
        except ValueError:
            cut_full = cut_other = None
        if cut_full is not None and cut_other is not None:
            # Both sides are emitted by one machine pass; model independent outputs.
            add(cut_full, "cut_full_left", [k], d, MACHINES["cut_full"][0])
            add(cut_other, "cut_full_right", [k], d, MACHINES["cut_full"][0])
        try:
            half = _state(cut_shape(node["shape"], "half", "right"))
        except ValueError:
            half = None
        if half is not None:
            add(half, "cut_half", [k], d, MACHINES["cut_half"][0])
        if len(k) == 1 and colors:
            for c in sorted(colors):
                try:
                    out = _state(_paint_uniform(node["shape"], c))
                except ValueError:
                    continue
                add(out, "paint", [k], d, MACHINES["paint"][0])
        # stacking: only lower states produced at an earlier depth (keeps finite DAG)
        for lk, ln in list(seen.items()):
            if lk == k or ln["depth"] > node["depth"]:
                continue
            if len(ln["shape"].split(":")) + len(k) > MAX_LAYERS:
                continue
            out = _key(ln["shape"].split(":") + list(k))
            add(out, "stack", [lk, k], d, MACHINES["stack"][0])
        if goal in seen:
            break

    if goal not in seen:
        return {"ok": False, "error": {"code": "NO_RECIPE_PATH", "message": "bounded search did not reach the target"},
                "target": _shape(tgt), "reachable": False, "reached_states": len(seen),
                "sample_reachable": sorted([v["shape"] for v in seen.values()])[:32],
                "limits": {"max_steps": max_steps, "max_states": max_states},
                "hint": "supply the missing raw shape or fluid color; this search is not a game-wide completion claim"}
    # reconstruct a dataflow DAG in execution order
    chain = []
    emitted = set()
    active = set()
    def emit(key):
        if key in active:
            raise RuntimeError("recipe cycle")
        nd = seen[key]
        if nd["op"] == "extract":
            if key not in emitted:
                emitted.add(key)
                chain.append({"shape": nd["shape"], "op": nd["op"], "inputs": [], "machine": nd["machine"]})
            return
        active.add(key)
        for inp in nd["inputs"]:
            emit(_key(_state(inp)))
        active.remove(key)
        chain.append({"shape": nd["shape"], "op": nd["op"], "inputs": nd["inputs"], "machine": nd["machine"]})
    emit(goal)
    return {"ok": True, "target": _shape(tgt), "reachable": True, "reached_states": len(seen),
            "steps": chain, "colors": sorted(colors),
            "note": "abstract recipe path; placement, unlocks, ports and rates are separate checks"}
