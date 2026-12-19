"""Shapez 2 design library (standard library only).

A design is a folder under knowledge/designs/<id>/ holding:
  * layout.json  (required) executable building list: layout_version, size, buildings[]
  * design.json  (optional) human metadata: title, category, description, tags, source

Layout schema (layout_version 1.0):
  {
    "layout_version": "1.0",
    "id": "<slug>",
    "category": "routing",
    "size": {"width": 3, "height": 1},
    "buildings": [{"x": 0, "y": 0, "z": 0, "rotation": 0, "definition": "..."}],
    "source": {...}
  }
  * x/y are local tile offsets from the anchor corner (min corner after rotation)
  * z is a layer offset from the anchor z
  * rotation 0=E, 1=S, 2=W, 3=N (clockwise quarter turns)
  * size spans building origins (multi-tile footprints may extend past the origin span)
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import world_view

LAYOUT_VERSION = "1.0"
LAYOUT_FILE = "layout.json"
META_FILE = "design.json"

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class DesignError(ValueError):
    """Raised for invalid ids, schemas or unsafe paths."""


def normalize_slug(value: Any, field: str = "id") -> str:
    if not isinstance(value, str):
        raise DesignError("%s must be a string matching ^[a-z0-9][a-z0-9_-]{0,63}$ (got %r)" % (field, value))
    slug = value.strip()
    if not _SLUG_RE.match(slug):
        raise DesignError("%s must match ^[a-z0-9][a-z0-9_-]{0,63}$ (got %r)" % (field, value))
    return slug


def design_dir(root: str, design_id: str) -> str:
    """Absolute path of knowledge/designs/<id>; refuses any traversal."""
    slug = normalize_slug(design_id, "id")
    root_abs = os.path.abspath(root)
    target = os.path.abspath(os.path.join(root_abs, slug))
    if os.path.dirname(target) != root_abs:
        raise DesignError("path traversal rejected for id %r" % (design_id,))
    return target


def _read_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def validate_layout(layout: Any) -> List[str]:
    """Return a list of issues (empty = valid)."""
    issues: List[str] = []
    if not isinstance(layout, dict):
        return ["layout must be a JSON object"]
    version = layout.get("layout_version")
    if not isinstance(version, str) or not version:
        issues.append("layout_version missing (expected %r)" % LAYOUT_VERSION)
    buildings = layout.get("buildings")
    if not isinstance(buildings, list) or not buildings:
        issues.append("buildings must be a non-empty array")
        buildings = []
    size = layout.get("size")
    width = height = None
    if size is not None:
        if not isinstance(size, dict):
            issues.append("size must be an object {width,height}")
        else:
            width, height = size.get("width"), size.get("height")
            if not isinstance(width, int) or isinstance(width, bool) or width < 1:
                issues.append("size.width must be a positive integer")
                width = None
            if not isinstance(height, int) or isinstance(height, bool) or height < 1:
                issues.append("size.height must be a positive integer")
                height = None
    seen: Dict[Tuple[int, int, int], int] = {}
    for idx, b in enumerate(buildings):
        label = "buildings[%d]" % idx
        if not isinstance(b, dict):
            issues.append(label + " must be an object")
            continue
        definition = b.get("definition")
        if not isinstance(definition, str) or not definition.strip():
            issues.append(label + ".definition must be a non-empty string")
        for field in ("x", "y", "z"):
            val = b.get(field, 0)
            if not isinstance(val, int) or isinstance(val, bool):
                issues.append("%s.%s must be an integer" % (label, field))
        rotation = b.get("rotation", 0)
        if not isinstance(rotation, int) or isinstance(rotation, bool) or rotation not in (0, 1, 2, 3):
            issues.append(label + ".rotation must be an integer 0..3")
        x, y, z = b.get("x", 0), b.get("y", 0), b.get("z", 0)
        if all(isinstance(v, int) and not isinstance(v, bool) for v in (x, y, z)):
            if (x, y, z) in seen:
                issues.append("%s duplicates buildings[%d] at (%d,%d,%d)" % (label, seen[(x, y, z)], x, y, z))
            else:
                seen[(x, y, z)] = idx
            if x < 0 or y < 0:
                issues.append("%s has a negative x/y (%d,%d); layouts are anchored at 0,0" % (label, x, y))
            if width is not None and x >= width:
                issues.append("%s.x=%d is outside size.width=%d" % (label, x, width))
            if height is not None and y >= height:
                issues.append("%s.y=%d is outside size.height=%d" % (label, y, height))
    return issues


def layout_bounds(layout: Dict[str, Any]) -> Tuple[int, int]:
    """Origin span (width, height) derived from the building positions."""
    buildings = [b for b in layout.get("buildings") or [] if isinstance(b, dict)]
    if not buildings:
        return 0, 0
    max_x = max(int(b.get("x", 0)) for b in buildings)
    max_y = max(int(b.get("y", 0)) for b in buildings)
    return max_x + 1, max_y + 1


def rotate_layout(layout: Dict[str, Any], rotation: Any = 0) -> Dict[str, Any]:
    """Rotate the layout clockwise, re-anchored so the min corner is (0,0)."""
    r = world_view.normalize_rotation(rotation)
    items: List[Dict[str, Any]] = []
    for b in layout.get("buildings") or []:
        if not isinstance(b, dict):
            continue
        ox, oy = world_view.rotate_offset(b.get("x", 0), b.get("y", 0), r)
        item = dict(b)
        item["x"] = ox
        item["y"] = oy
        item["z"] = int(b.get("z", 0) or 0)
        item["rotation"] = (world_view.normalize_rotation(b.get("rotation", 0)) + r) % 4
        items.append(item)
    out = dict(layout)
    out["buildings"] = items
    if items:
        min_x = min(int(i["x"]) for i in items)
        min_y = min(int(i["y"]) for i in items)
        for i in items:
            i["x"] = int(i["x"]) - min_x
            i["y"] = int(i["y"]) - min_y
        out["size"] = {
            "width": max(int(i["x"]) for i in items) + 1,
            "height": max(int(i["y"]) for i in items) + 1,
        }
    return out


def render_layout(layout: Dict[str, Any]) -> Dict[str, Any]:
    """ASCII preview of the layout (building origins; '.' = empty cell)."""
    empty_char = "."
    buildings = [b for b in layout.get("buildings") or [] if isinstance(b, dict)]
    size = layout.get("size") if isinstance(layout.get("size"), dict) else None
    bound_w, bound_h = layout_bounds(layout)
    width = int(size.get("width") or bound_w) if isinstance(size, dict) else bound_w
    height = int(size.get("height") or bound_h) if isinstance(size, dict) else bound_h
    for b in buildings:
        width = max(width, int(b.get("x", 0)) + 1)
        height = max(height, int(b.get("y", 0)) + 1)
    width = max(width, 1)
    height = max(height, 1)
    defs = sorted({str(b.get("definition", "")) for b in buildings})
    glyphs = world_view.glyph_map(defs)
    grid = [[empty_char] * width for _ in range(height)]
    clipped = 0
    for b in buildings:
        x, y = int(b.get("x", 0)), int(b.get("y", 0))
        if 0 <= y < height and 0 <= x < width:
            grid[y][x] = glyphs.get(str(b.get("definition", "")), "?")
        else:
            clipped += 1
    return {
        "rows": ["".join(row) for row in grid],
        "legend": {g: d for d, g in glyphs.items()},
        "empty_char": empty_char,
        "clipped": clipped,
    }


def load_design(root: str, design_id: str) -> Dict[str, Any]:
    folder = design_dir(root, design_id)
    layout_path = os.path.join(folder, LAYOUT_FILE)
    meta_path = os.path.join(folder, META_FILE)
    if not os.path.isfile(layout_path):
        raise FileNotFoundError("design '%s' has no %s" % (design_id, LAYOUT_FILE))
    layout = _read_json(layout_path)
    meta: Dict[str, Any] = {}
    if os.path.isfile(meta_path):
        try:
            loaded = _read_json(meta_path)
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, ValueError):
            meta = {}
    return {"id": design_id, "meta": meta, "layout": layout}


def list_designs(
    root: str,
    category: Optional[str] = None,
    query: Optional[str] = None,
    tag: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Summaries of every design under root (broken entries are reported with an error)."""
    out: List[Dict[str, Any]] = []
    if not os.path.isdir(root):
        return out
    want_category = category.strip().lower() if isinstance(category, str) and category.strip() else None
    want_tag = tag.strip().lower() if isinstance(tag, str) and tag.strip() else None
    needle = query.strip().lower() if isinstance(query, str) and query.strip() else None
    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        if not os.path.isdir(folder) or not _SLUG_RE.match(name):
            continue
        try:
            loaded = load_design(root, name)
        except Exception as exc:  # noqa: BLE001 - report broken entry instead of crashing
            out.append({"id": name, "error": str(exc)})
            continue
        meta = loaded["meta"]
        layout = loaded["layout"] if isinstance(loaded["layout"], dict) else {}
        cat = str(meta.get("category") or layout.get("category") or "general")
        tags = meta.get("tags") if isinstance(meta.get("tags"), list) else []
        if want_category and cat.lower() != want_category:
            continue
        if want_tag and want_tag not in [str(t).lower() for t in tags]:
            continue
        if needle:
            haystack = " ".join([name, str(meta.get("title", "")), str(meta.get("description", "")), cat] + [str(t) for t in tags]).lower()
            if needle not in haystack:
                continue
        buildings = layout.get("buildings") if isinstance(layout.get("buildings"), list) else []
        out.append({
            "id": name,
            "title": meta.get("title", name),
            "category": cat,
            "description": meta.get("description", ""),
            "tags": tags,
            "size": layout.get("size"),
            "building_count": len(buildings),
            "issues": validate_layout(layout),
        })
    return out


def write_design(
    root: str,
    design_id: str,
    meta: Dict[str, Any],
    layout: Dict[str, Any],
    overwrite: bool = False,
) -> Dict[str, str]:
    """Persist design.json + layout.json. Raises DesignError on invalid data, FileExistsError on collision."""
    folder = design_dir(root, design_id)
    issues = validate_layout(layout)
    if issues:
        raise DesignError("invalid layout: " + "; ".join(issues[:8]))
    if os.path.exists(folder) and not overwrite:
        raise FileExistsError("design '%s' already exists (pass overwrite=true to replace it)" % design_id)
    os.makedirs(folder, exist_ok=True)
    layout_path = os.path.join(folder, LAYOUT_FILE)
    meta_path = os.path.join(folder, META_FILE)
    with open(layout_path, "w", encoding="utf-8") as handle:
        json.dump(layout, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with open(meta_path, "w", encoding="utf-8") as handle:
        json.dump(meta, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"dir": folder, "design": meta_path, "layout": layout_path}

