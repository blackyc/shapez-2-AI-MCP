"""Unit tests for tools/export_catalog.py (pure snapshot transform, no live game)."""

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import export_catalog  # noqa: E402

CATALOG = {
    "groups": [
        {
            "group": "BeltDefaultVariant",
            "player_buildable": True,
            "definitions": [
                {"id": "BeltDefaultForwardInternalVariant", "configurable": False},
                {"id": "BeltDefaultLeftInternalVariant", "configurable": False},
            ],
        },
        {"group": "StackerDefaultVariant", "player_buildable": True, "definitions": [{"id": "StackerDefaultInternalVariant", "configurable": True}]},
    ]
}
PING = {"pong": True, "mod_version": "1.0.0"}
STATE = {"game_version": "1.3.0-rc1", "counts": {"buildings": 0, "islands": 1}, "max_building_layer": 2, "islands": [{"id": "1"}]}


class ExportCatalogTests(unittest.TestCase):
    def test_build_snapshot_shape_and_counts(self):
        snap = export_catalog.build_snapshot(CATALOG, PING, STATE, generated_at="2026-12-19T00:00:00+00:00")
        self.assertEqual(snap["schema"], "shapez2-catalog/v1")
        self.assertEqual(snap["game_version"], "1.3.0-rc1")
        self.assertEqual(snap["mod_version"], "1.0.0")
        self.assertEqual(snap["counts"], {"groups": 2, "definitions": 3})
        self.assertEqual(snap["groups"][0]["group"], "BeltDefaultVariant")
        self.assertTrue(snap["groups"][1]["definitions"][0]["configurable"])
        self.assertEqual(snap["session"]["islands"], [{"id": "1"}])

    def test_build_snapshot_without_ping_or_state(self):
        snap = export_catalog.build_snapshot(CATALOG)
        self.assertIsNone(snap["game_version"])
        self.assertIsNone(snap["mod_version"])
        self.assertNotIn("session", snap)
        self.assertEqual(snap["counts"]["definitions"], 3)

    def test_render_markdown_lists_groups_and_definition_ids(self):
        snap = export_catalog.build_snapshot(CATALOG, PING, STATE, generated_at="2026-12-19T00:00:00+00:00")
        md = export_catalog.render_markdown(snap)
        self.assertIn("| `BeltDefaultVariant` | yes |", md)
        self.assertIn("`BeltDefaultLeftInternalVariant`", md)
        self.assertIn("groups: 2 / definitions: 3", md)

    def test_write_snapshot_creates_index_with_sha256(self):
        snap = export_catalog.build_snapshot(CATALOG, PING, STATE, generated_at="2026-12-19T00:00:00+00:00")
        with tempfile.TemporaryDirectory() as tmp:
            paths = export_catalog.write_snapshot(tmp, snap)
            for name in ("buildings.json", "buildings.md", "index.json"):
                self.assertTrue(os.path.isfile(paths[name]))
                self.assertGreater(os.path.getsize(paths[name]), 0)
            with open(paths["buildings.json"], encoding="utf-8") as fh:
                loaded = json.load(fh)
            self.assertEqual(loaded["counts"]["groups"], 2)
            with open(paths["index.json"], encoding="utf-8") as fh:
                index = json.load(fh)
            self.assertEqual(len(index["files"]["buildings.json"]["sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
