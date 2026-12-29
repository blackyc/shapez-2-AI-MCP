"""Batch deployment and honest line replacement over live bridge primitives."""
from __future__ import annotations
import math

MAX_COPIES = 64
MAX_ITEMS = 4096


def _validate_items(items):
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty array of building placements")
    out = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError("items[%d] must be an object" % i)
        definition = item.get("definition")
        if not isinstance(definition, str) or not definition:
            raise ValueError("items[%d].definition must be a non-empty string" % i)
        clean = {"definition": definition}
        for k in ("x", "y", "z", "rotation"):
            v = item.get(k, 0)
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError("items[%d].%s must be an integer" % (i, k))
            clean[k] = v
        if clean["z"] < 0:
            raise ValueError("items[%d].z must be >= 0" % i)
        if clean["rotation"] not in (0, 1, 2, 3):
            raise ValueError("items[%d].rotation must be 0..3" % i)
        out.append(clean)
    return out


def expand_array(items, count=None, offsets=None, step=(0, 0), demand=None, capacity_per_line=None):
    """Clone one validated production line along lattice offsets, never mutating input."""
    base = _validate_items(items)
    if count is None:
        if demand is None or capacity_per_line is None:
            raise ValueError("give count, or both demand and capacity_per_line")
        for v in (demand, capacity_per_line):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                raise ValueError("demand and capacity_per_line must be positive numbers")
        count = int(math.ceil(float(demand) / float(capacity_per_line) - 1e-9))
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_COPIES:
        raise ValueError("count must be an integer in 1..%d" % MAX_COPIES)
    if offsets is None:
        if not isinstance(step, (list, tuple)) or len(step) != 2 or any(isinstance(v, bool) or not isinstance(v, int) for v in step):
            raise ValueError("step must be two integers [dx, dy]")
        if tuple(step) == (0, 0):
            raise ValueError("step must not be [0,0]")
        offsets = [[k * step[0], k * step[1]] for k in range(count)]
    if not isinstance(offsets, list) or len(offsets) != count:
        raise ValueError("offsets must contain exactly count [dx,dy] pairs")
    clean_offsets = []
    for i, off in enumerate(offsets):
        if not isinstance(off, (list, tuple)) or len(off) != 2 or any(isinstance(v, bool) or not isinstance(v, int) for v in off):
            raise ValueError("offsets[%d] must be two integers" % i)
        clean_offsets.append((off[0], off[1]))
    if len(set(clean_offsets)) != count:
        raise ValueError("offsets must be distinct so lines never overlap exactly")
    if len(base) * count > MAX_ITEMS:
        raise ValueError("expanded plan exceeds %d items" % MAX_ITEMS)
    expanded = []
    for k, (dx, dy) in enumerate(clean_offsets):
        for item in base:
            expanded.append(dict(item, x=item["x"] + dx, y=item["y"] + dy, copy=k))
    return {"items": expanded, "copies": count, "base_item_count": len(base),
            "item_count": len(expanded), "offsets": [list(o) for o in clean_offsets], "capacity_per_line": capacity_per_line}


def validate_items(items):
    """Validate an existing-placement list without cloning or moving anything."""
    return _validate_items(items)
