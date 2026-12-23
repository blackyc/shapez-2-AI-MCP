"""Unit tests for world_view.py (pure text world model, no bridge)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import world_view as wv  # noqa: E402

BELT_INFO = {
    "id": "BeltDefaultVariant",
    "tiles": [{"x": 0, "y": 0, "z": 0}],
    "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "W", "kind": "item_in", "io_type": "BeltItemInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "E", "kind": "item_out", "io_type": "BeltItemOutput"},
    ],
}
PIPE_INFO = {
    "id": "PipeDefaultVariant",
    "tiles": [{"x": 0, "y": 0, "z": 0}],
    "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "W", "kind": "fluid_in", "io_type": "PipeFluidInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "E", "kind": "fluid_out", "io_type": "PipeFluidOutput"},
    ],
}
INFOS = {"BeltDefaultVariant": BELT_INFO, "PipeDefaultVariant": PIPE_INFO}


def _belt(bid, x, y, rot=0, z=0, definition="BeltDefaultVariant"):
    return {"id": bid, "definition": definition, "x": x, "y": y, "z": z, "rotation": rot}


class RotationTests(unittest.TestCase):
    def test_rotate_offset_clockwise_on_screen(self):
        self.assertEqual(wv.rotate_offset(2, 0, 0), (2, 0))
        self.assertEqual(wv.rotate_offset(2, 0, 1), (0, 2))
        self.assertEqual(wv.rotate_offset(2, 0, 2), (-2, 0))
        self.assertEqual(wv.rotate_offset(2, 0, 3), (0, -2))
        self.assertEqual(wv.rotate_offset(1, 2, 1), (-2, 1))
        self.assertEqual(wv.rotate_offset("1", "2", 1), (-2, 1))

    def test_rotate_direction_turns_cardinal_only(self):
        self.assertEqual(wv.rotate_direction("E", 1), "S")
        self.assertEqual(wv.rotate_direction("W", 1), "N")
        self.assertEqual(wv.rotate_direction("N", 2), "S")
        self.assertEqual(wv.rotate_direction("Up", 2), "Up")
        self.assertEqual(wv.rotate_direction("Down", 3), "Down")

    def test_long_direction_names_from_live_bridge_are_normalised(self):
        # the live bridge emits "East"/"South"/"West"/"North" in building_info; rotation and
        # matching must still work (regression: check_connections silently saw rotation 0)
        self.assertEqual(wv.normalize_direction("East"), "E")
        self.assertEqual(wv.normalize_direction("west"), "W")
        self.assertEqual(wv.normalize_direction("Up"), "Up")
        self.assertEqual(wv.rotate_direction("West", 2), "E")
        self.assertEqual(wv.rotate_direction("South", 3), "E")
        belt = {"id": "1", "definition": "BeltDefaultLeftInternalVariant", "x": 5, "y": 5, "z": 0, "rotation": 2}
        info = {"tiles": [{"x": 0, "y": 0}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in"},
            {"x": 0, "y": 0, "z": 0, "direction": "North", "kind": "item_out"},
        ]}
        conns = wv.world_connectors(belt, info["connectors"])
        self.assertEqual([(c["direction"], c["kind"]) for c in conns], [("E", "item_in"), ("S", "item_out")])
        sink = {"id": "2", "definition": "SinkVariant", "x": 5, "y": 6, "z": 0, "rotation": 0}
        infos = {"BeltDefaultLeftInternalVariant": info, "SinkVariant": {"tiles": [{"x": 0, "y": 0}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "North", "kind": "item_in"}]}}
        audit = wv.analyze_connections([belt, sink], infos)
        self.assertEqual(audit["connection_count"], 1)
        self.assertEqual(audit["unmatched_count"], 1)

    def test_opposite_and_kind_helpers(self):
        self.assertEqual(wv.opposite_direction("E"), "W")
        self.assertEqual(wv.opposite_direction("Up"), "Down")
        self.assertEqual(wv.split_kind("item_out"), ("item", "out"))
        self.assertEqual(wv.split_kind("fluid_junction"), ("fluid", "junction"))
        self.assertEqual(wv.split_kind("signal_in"), ("signal", "in"))
        self.assertTrue(wv.flows_compatible("out", "in"))
        self.assertTrue(wv.flows_compatible("junction", "out"))
        self.assertFalse(wv.flows_compatible("out", "out"))


class ConnectorTests(unittest.TestCase):
    def test_world_connectors_rotate_with_building(self):
        conns = wv.world_connectors(_belt("b1", 5, 5, 1), BELT_INFO["connectors"])
        dirs = sorted(c["direction"] for c in conns)
        self.assertEqual(dirs, ["N", "S"])
        targets = sorted(wv.connector_target(c) for c in conns)
        self.assertEqual(targets, [(5, 4, 0), (5, 6, 0)])
        kinds = sorted(c["kind"] for c in conns)
        self.assertEqual(kinds, ["item_in", "item_out"])

    def test_connected_pair(self):
        buildings = [_belt("b1", 0, 0, 0), _belt("b2", 1, 0, 0)]
        audit = wv.analyze_connections(buildings, INFOS)
        self.assertEqual(audit["connector_count"], 4)
        self.assertEqual(audit["connection_count"], 1)
        conn = audit["connections"][0]
        self.assertEqual(conn["medium"], "item")
        self.assertEqual((conn["from"]["id"], conn["to"]["id"]), ("b1", "b2"))
        self.assertEqual(audit["unmatched_count"], 2)
        reasons = sorted(u["reason"] for u in audit["unmatched"])
        self.assertEqual(reasons, ["empty_tile", "empty_tile"])
        self.assertFalse(audit["all_connected"])

    def test_rotated_turn_connects(self):
        # b1 faces East into b2 at (1,0) whose input faces S; that does not line up.
        buildings = [_belt("b1", 0, 0, 0), _belt("b2", 1, 0, 3)]
        audit = wv.analyze_connections(buildings, INFOS)
        self.assertEqual(audit["connection_count"], 0)
        reasons = {u["reason"] for u in audit["unmatched"]}
        self.assertIn("no_facing_connector", reasons)

    def test_medium_mismatch_is_classified(self):
        buildings = [_belt("b1", 0, 0, 0), _belt("p1", 1, 0, 0, definition="PipeDefaultVariant")]
        audit = wv.analyze_connections(buildings, INFOS)
        self.assertEqual(audit["connection_count"], 0)
        belt_out = [u for u in audit["unmatched"] if u["id"] == "b1" and u["kind"] == "item_out"][0]
        self.assertEqual(belt_out["reason"], "medium_mismatch")

    def test_point_into_own_building(self):
        info = {
            "id": "BigVariant",
            "tiles": [{"x": 0, "y": 0, "z": 0}, {"x": 1, "y": 0, "z": 0}],
            "connectors": [{"x": 0, "y": 0, "z": 0, "direction": "E", "kind": "item_out"}],
        }
        buildings = [{"id": "big", "definition": "BigVariant", "x": 0, "y": 0, "z": 0, "rotation": 0}]
        audit = wv.analyze_connections(buildings, {"BigVariant": info})
        self.assertEqual(audit["unmatched_count"], 1)
        self.assertEqual(audit["unmatched"][0]["reason"], "points_into_own_building")
        self.assertEqual(audit["unmatched"][0]["target"], [1, 0, 0])

    def test_trace_flow_follows_chain_east(self):
        buildings = [_belt("b1", 0, 0, 0), _belt("b2", 1, 0, 0), _belt("b3", 2, 0, 0)]
        trace = wv.trace_flow(buildings, INFOS, "b1")
        self.assertEqual(len(trace["paths"]), 1)
        path = trace["paths"][0]
        self.assertEqual(path["nodes"], ["b1", "b2", "b3"])
        self.assertEqual(path["end"]["from"], "b3")
        self.assertEqual(path["end"]["reason"], "empty_tile")
        self.assertEqual(path["end"]["target"], [3, 0, 0])
        self.assertIn("b1", trace["nodes"])

    def test_trace_flow_terminal_no_output(self):
        buildings = [_belt("b1", 0, 0, 0), {"id": "c1", "definition": "SinkVariant", "x": 1, "y": 0, "z": 0, "rotation": 0}]
        infos = dict(INFOS)
        infos["SinkVariant"] = {"id": "SinkVariant", "tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [{"x": 0, "y": 0, "z": 0, "direction": "W", "kind": "item_in"}]}
        trace = wv.trace_flow(buildings, infos, "b1")
        path = trace["paths"][0]
        self.assertEqual(path["nodes"], ["b1", "c1"])
        self.assertEqual(path["end"]["reason"], "terminal_no_output")

    def test_trace_flow_loop_detected(self):
        # Two facing buildings whose out/in both point across the same edge.
        east = {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "E", "kind": "item_out"},
            {"x": 0, "y": 0, "z": 0, "direction": "E", "kind": "item_in"}]}
        west = {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "W", "kind": "item_in"},
            {"x": 0, "y": 0, "z": 0, "direction": "W", "kind": "item_out"}]}
        infos = {"EastVariant": east, "WestVariant": west}
        buildings = [
            {"id": "a", "definition": "EastVariant", "x": 0, "y": 0, "z": 0, "rotation": 0},
            {"id": "b", "definition": "WestVariant", "x": 1, "y": 0, "z": 0, "rotation": 0},
        ]
        trace = wv.trace_flow(buildings, infos, "a")
        self.assertEqual(len(trace["paths"]), 1)
        self.assertEqual(trace["paths"][0]["end"]["reason"], "loop")
        self.assertEqual(trace["paths"][0]["nodes"], ["a", "b", "a"])

    def test_missing_info_warns(self):
        buildings = [{"id": "x1", "definition": "Mystery", "x": 0, "y": 0, "z": 0, "rotation": 0}]
        audit = wv.analyze_connections(buildings, {})
        self.assertEqual(audit["connector_count"], 0)
        self.assertTrue(audit["warnings"])


ISLAND_LAYER = {"layer": 0, "x0": 10, "y0": 20, "width": 3, "height": 2, "rows": ["###", "#n."]}


class MapTests(unittest.TestCase):
    def test_terrain_lookup_flattens_layers(self):
        lookup, layers = wv.terrain_lookup([{"layers": [ISLAND_LAYER]}])
        self.assertEqual(layers, {0})
        self.assertEqual(lookup[(10, 20, 0)], "#")
        self.assertEqual(lookup[(11, 21, 0)], "n")
        self.assertEqual(lookup[(12, 21, 0)], ".")
        self.assertNotIn((9, 20, 0), lookup)

    def test_render_map_overlays_buildings(self):
        grid = wv.empty_grid(10, 20, 12, 21)
        wv.apply_terrain(grid, 10, 20, ISLAND_LAYER)
        buildings = [_belt("b1", 10, 20, 0), _belt("b2", 11, 20, 1)]
        rendered = wv.render_map(grid, 10, 20, 0, buildings, INFOS)
        glyphs = {v: k for k, v in rendered["legend"].items()}
        g = glyphs["BeltDefaultVariant"]
        self.assertNotIn(g, wv.RESERVED_GLYPHS)
        self.assertEqual(rendered["rows"], [g + g + "#", "#n."])
        self.assertEqual(rendered["clipped_tiles"], 0)

    def test_render_map_clips_outside_grid(self):
        grid = wv.empty_grid(0, 0, 0, 0, "#")
        rendered = wv.render_map(grid, 0, 0, 0, [_belt("b1", 5, 5, 0)], INFOS)
        self.assertEqual(rendered["clipped_tiles"], 1)
        self.assertEqual(rendered["rows"], ["#"])

    def test_glyph_map_unique_and_not_reserved(self):
        defs = ["BeltDefaultVariant", "BeltDefaultLeftVariant", "VirtualProducer"]
        glyphs = wv.glyph_map(defs)
        self.assertEqual(len(set(glyphs.values())), len(defs))
        for ch in glyphs.values():
            self.assertNotIn(ch, wv.RESERVED_GLYPHS)
            self.assertEqual(len(ch), 1)

    def test_placement_conflicts_reasons(self):
        terrain, layers = wv.terrain_lookup([{"layers": [ISLAND_LAYER]}])
        cases = [
            (10, 20, None),
            (11, 21, "notch_tile"),
            (12, 21, "not_buildable"),
            (0, 0, "not_on_island"),
        ]
        for x, y, want in cases:
            res = wv.placement_conflicts([{"x": x, "y": y, "z": 0, "rotation": 0, "definition": "BeltDefaultVariant"}], INFOS, terrain, layers)
            if want is None:
                self.assertEqual(res["conflict_count"], 0, res)
            else:
                self.assertEqual(res["conflict_count"], 1, res)
                self.assertEqual(res["conflicts"][0]["reason"], want)

    def test_placement_conflicts_occupied_and_overlap(self):
        terrain, layers = wv.terrain_lookup([{"layers": [ISLAND_LAYER]}])
        terrain[(10, 20, 0)] = "B"
        res = wv.placement_conflicts([{"x": 10, "y": 20, "z": 0, "rotation": 0, "definition": "BeltDefaultVariant"}], INFOS, terrain, layers, owner={(10, 20, 0): "old:BeltDefaultVariant"})
        self.assertEqual(res["conflicts"][0]["reason"], "occupied")
        self.assertEqual(res["conflicts"][0]["detail"], "old:BeltDefaultVariant")
        terrain[(10, 20, 0)] = "#"
        entities = [{"x": 10, "y": 20, "z": 0, "rotation": 0, "definition": "BeltDefaultVariant"}] * 2
        res2 = wv.placement_conflicts(entities, INFOS, terrain, layers)
        self.assertEqual(res2["conflict_count"], 1)
        self.assertEqual(res2["conflicts"][0]["reason"], "design_overlap")
