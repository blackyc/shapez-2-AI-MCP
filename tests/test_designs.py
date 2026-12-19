"""Unit tests for designs.py (pure design library, no bridge)."""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import designs  # noqa: E402


def _layout():
    return {
        "layout_version": "1.0",
        "id": "belt-line",
        "category": "routing",
        "size": {"width": 3, "height": 1},
        "buildings": [
            {"x": 0, "y": 0, "z": 0, "rotation": 0, "definition": "BeltDefaultForwardInternalVariant"},
            {"x": 1, "y": 0, "z": 0, "rotation": 0, "definition": "BeltDefaultForwardInternalVariant"},
            {"x": 2, "y": 0, "z": 0, "rotation": 0, "definition": "BeltDefaultForwardInternalVariant"},
        ],
    }


class SlugTests(unittest.TestCase):
    def test_normalize_slug_accepts_and_rejects(self):
        self.assertEqual(designs.normalize_slug("straight-belt-3"), "straight-belt-3")
        self.assertEqual(designs.normalize_slug("  a "), "a")
        for bad in ("../x", "a/b", "a\\b", "", "Bad", "-lead", "x" * 65, 5):
            with self.assertRaises(designs.DesignError):
                designs.normalize_slug(bad)

    def test_design_dir_rejects_traversal(self):
        root = tempfile.gettempdir()
        with self.assertRaises(designs.DesignError):
            designs.design_dir(root, "../etc")
        target = designs.design_dir(root, "ok-id")
        self.assertEqual(os.path.dirname(target), os.path.abspath(root))


class ValidateTests(unittest.TestCase):
    def test_valid_layout_has_no_issues(self):
        self.assertEqual(designs.validate_layout(_layout()), [])

    def test_invalid_layout_issues(self):
        layout = _layout()
        layout["layout_version"] = ""
        layout["buildings"].append({"x": 0, "y": 0, "z": 0, "rotation": 0, "definition": "X"})
        layout["buildings"].append({"x": 1, "y": 0, "z": 0, "rotation": 4, "definition": "X"})
        layout["buildings"].append({"x": -1, "y": 0, "z": 0, "rotation": 0, "definition": "X"})
        layout["buildings"].append({"x": 9, "y": 0, "z": 0, "rotation": 0, "definition": ""})
        issues = designs.validate_layout(layout)
        joined = "; ".join(issues)
        self.assertIn("layout_version", joined)
        self.assertIn("duplicates", joined)
        self.assertIn("rotation", joined)
        self.assertIn("outside size", joined)

    def test_not_a_dict_and_empty(self):
        self.assertEqual(designs.validate_layout([]), ["layout must be a JSON object"])
        issues = designs.validate_layout({"layout_version": "1.0", "buildings": []})
        self.assertTrue(any("non-empty" in i for i in issues))


class RotateRenderTests(unittest.TestCase):
    def test_rotate_layout_shifts_to_origin(self):
        r1 = designs.rotate_layout(_layout(), 1)
        positions = sorted((b["x"], b["y"], b["rotation"]) for b in r1["buildings"])
        self.assertEqual(positions, [(0, 0, 1), (0, 1, 1), (0, 2, 1)])
        self.assertEqual(r1["size"], {"width": 1, "height": 3})
        r2 = designs.rotate_layout(_layout(), 2)
        positions = sorted((b["x"], b["y"], b["rotation"]) for b in r2["buildings"])
        self.assertEqual(positions, [(0, 0, 2), (1, 0, 2), (2, 0, 2)])
        self.assertEqual(r2["size"], {"width": 3, "height": 1})
        r3 = designs.rotate_layout(_layout(), 3)
        positions = sorted((b["x"], b["y"], b["rotation"]) for b in r3["buildings"])
        self.assertEqual(positions, [(0, 0, 3), (0, 1, 3), (0, 2, 3)])
        r4 = designs.rotate_layout(_layout(), 4)
        self.assertEqual(r4["size"], {"width": 3, "height": 1})
        self.assertEqual(r4["buildings"][0]["rotation"], 0)
        self.assertEqual(_layout()["size"], {"width": 3, "height": 1})

    def test_render_layout_rows_and_legend(self):
        rendered = designs.render_layout(_layout())
        self.assertEqual(len(rendered["rows"]), 1)
        self.assertEqual(len(rendered["rows"][0]), 3)
        self.assertEqual(rendered["legend"][rendered["rows"][0][0]], "BeltDefaultForwardInternalVariant")
        self.assertEqual(rendered["rows"][0], rendered["rows"][0][0] * 3)
        self.assertEqual(rendered["empty_char"], ".")
        self.assertEqual(rendered["clipped"], 0)

    def test_render_layout_empty_cells(self):
        layout = {"size": {"width": 2, "height": 2}, "buildings": [{"x": 1, "y": 1, "definition": "X"}]}
        rendered = designs.render_layout(layout)
        g = next(k for k, v in rendered["legend"].items() if v == "X")
        self.assertEqual(rendered["rows"], ["..", "." + g])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="shapez_designs_")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_write_load_list_roundtrip(self):
        meta = {"title": "Belt line", "category": "routing", "description": "three belts", "tags": ["belt", "routing"]}
        written = designs.write_design(self.root, "belt-line", meta, _layout())
        self.assertTrue(os.path.isfile(written["layout"]))
        self.assertTrue(os.path.isfile(written["design"]))
        loaded = designs.load_design(self.root, "belt-line")
        self.assertEqual(loaded["meta"]["title"], "Belt line")
        self.assertEqual(len(loaded["layout"]["buildings"]), 3)
        entries = designs.list_designs(self.root)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["id"], "belt-line")
        self.assertEqual(entry["building_count"], 3)
        self.assertEqual(entry["issues"], [])
        self.assertEqual(len(designs.list_designs(self.root, category="routing")), 1)
        self.assertEqual(len(designs.list_designs(self.root, category="painting")), 0)
        self.assertEqual(len(designs.list_designs(self.root, tag="belt")), 1)
        self.assertEqual(len(designs.list_designs(self.root, tag="nope")), 0)
        self.assertEqual(len(designs.list_designs(self.root, query="three")), 1)
        self.assertEqual(len(designs.list_designs(self.root, query="zzz")), 0)

    def test_write_design_rejects_invalid_and_existing(self):
        with self.assertRaises(designs.DesignError):
            designs.write_design(self.root, "bad", {}, {"layout_version": "1.0", "buildings": []})
        designs.write_design(self.root, "belt-line", {}, _layout())
        with self.assertRaises(FileExistsError):
            designs.write_design(self.root, "belt-line", {}, _layout())
        designs.write_design(self.root, "belt-line", {"title": "v2"}, _layout(), overwrite=True)
        self.assertEqual(designs.load_design(self.root, "belt-line")["meta"]["title"], "v2")

    def test_load_design_missing_and_meta_optional(self):
        with self.assertRaises(FileNotFoundError):
            designs.load_design(self.root, "absent")
        os.makedirs(os.path.join(self.root, "only-layout"))
        with open(os.path.join(self.root, "only-layout", "layout.json"), "w", encoding="utf-8") as fh:
            json.dump(_layout(), fh)
        loaded = designs.load_design(self.root, "only-layout")
        self.assertEqual(loaded["meta"], {})
        entries = designs.list_designs(self.root)
        self.assertEqual(entries[0]["category"], "routing")

    def test_broken_design_is_reported_in_list(self):
        os.makedirs(os.path.join(self.root, "broken"))
        with open(os.path.join(self.root, "broken", "layout.json"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        entries = designs.list_designs(self.root)
        self.assertEqual(entries[0]["id"], "broken")
        self.assertIn("error", entries[0])
