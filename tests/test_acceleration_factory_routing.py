"""End-to-end tests for acceleration policy, batch factory tools and lift bridges."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import acceleration
import factory
import mcp_server


def _belt(defn, in_dir="West", out_dir="East"):
    return {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": in_dir, "kind": "item_in"},
        {"x": 0, "y": 0, "z": 0, "direction": out_dir, "kind": "item_out"}]}


INFOS = {
    "BeltDefaultForwardInternalVariant": _belt("belt"),
    "BeltDefaultLeftInternalVariant": _belt("corner", out_dir="North"),
    "BeltDefaultLeftInternalVariantMirrored": _belt("corner2", out_dir="South"),
    "ExtractorDefaultInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out"}]},
    "RotatorOneQuadInternalVariant": _belt("rotator"),
    "Lift1UpForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}, {"x": 0, "y": 0, "z": 1}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in"},
        {"x": 0, "y": 0, "z": 1, "direction": "East", "kind": "item_out"}]},
    "Lift1DownForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": -1}, {"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in"},
        {"x": 0, "y": 0, "z": -1, "direction": "East", "kind": "item_out"}]},
}


class Bridge:
    def __init__(self, width=24, height=20):
        self.width, self.height = width, height
        self.rows = ["#" * width for _ in range(height)]
        self.top_rows = ["#" * width for _ in range(height)]
        self.buildings, self.calls, self.next_id = [], [], 1
        self.building_count_override = None
        self.accel = {"enabled": False, "level": 0, "multiplier": 1, "label": "》", "applied": False}
        self.place_failed = 0
        self.delete_rejected = False

    def handle(self, action, params):
        self.calls.append({"action": action, "params": params})
        if action == "state":
            count = len(self.buildings) if self.building_count_override is None else self.building_count_override
            return {"in_game": True, "paused": False, "buildings": self.buildings, "counts": {"buildings": count},
                    "islands": [{"id": "isl", "bounds": {"min_tile_x": 0, "min_tile_y": 0, "max_tile_x": self.width - 1, "max_tile_y": self.height - 1}}]}
        if action == "building_info":
            return INFOS.get(params.get("definition"), {"__error__": "unknown fixture definition"})
        if action == "island_tiles":
            layers = []
            for layer in params.get("layers", [0]):
                layers.append({"layer": layer, "x0": 0, "y0": 0, "width": self.width, "height": self.height,
                               "rows": self.rows if layer == 0 else self.top_rows})
            return {"layers": layers}
        if action == "resources":
            return {"shape_patches": [{"kind": "shape", "shape": "CrCuCuCu", "bounds": {"min_tile_x": 0, "min_tile_y": 0, "max_tile_x": self.width - 1, "max_tile_y": self.height - 1}}]}
        if action == "place_buildings":
            failed = self.place_failed
            added = 0
            results = []
            for index, item in enumerate(params["items"]):
                if index >= len(params["items"]) - failed:
                    results.append({"ok": False})
                    continue
                stored = dict(item)
                stored["id"] = "new%d" % self.next_id
                self.next_id += 1
                self.buildings.append(stored)
                added += 1
                results.append({"ok": True})
            return {"succeeded": added, "failed": len(params["items"]) - added, "results": results}
        if action == "delete_buildings":
            gone = set(params.get("ids", []))
            if self.delete_rejected:
                return {"deleted": 0, "requested": len(gone), "results": [{"ok": False, "error": "delete_rejected"}]}
            before = len(self.buildings)
            self.buildings = [b for b in self.buildings if str(b.get("id")) not in gone]
            return {"deleted": before - len(self.buildings), "requested": len(gone), "results": []}
        if action == "set_acceleration":
            if "level" in params:
                level = params["level"]
                mult = {1: 2, 2: 5, 3: 10}[level]
                self.accel = {"enabled": True, "level": level, "multiplier": mult,
                              "label": {1: "》", 2: "》》", 3: "》》》"}[level], "applied": True, "speed": max(1, mult)}
            elif params.get("enabled") is False:
                self.accel = {"enabled": False, "level": 0, "multiplier": 1, "label": "》", "applied": False, "speed": 1, "restored": True}
            return dict(self.accel)
        raise RuntimeError("unexpected fake bridge action: %s" % action)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length).decode("utf-8"))
        owner = self.server.owner
        try:
            payload = {"ok": True, "result": owner.handle(request["action"], request.get("params") or {})}
        except Exception as exc:
            payload = {"ok": False, "error": {"code": "FAKE_ERROR", "message": str(exc)}}
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class AccelerationPolicyTests(unittest.TestCase):
    def test_tiers_labels_workloads_pause_and_baseline_inspection(self):
        self.assertEqual(acceleration.TIERS, {1: 2, 2: 5, 3: 10})
        self.assertEqual(acceleration.LABELS, {0: "》", 1: "》", 2: "》》", 3: "》》》"})
        self.assertEqual(acceleration.decide("production", 20)["multiplier"], 10)
        self.assertEqual(acceleration.decide("production", 400)["multiplier"], 5)
        self.assertEqual(acceleration.decide("production", 900)["multiplier"], 2)
        self.assertEqual(acceleration.decide("build", 20)["multiplier"], 5)
        self.assertEqual(acceleration.decide("diagnose", 900)["multiplier"], 2)
        self.assertEqual(acceleration.decide("measure", 20)["level"], 0)
        self.assertEqual(acceleration.decide("inspect", 20)["level"], 0)
        self.assertEqual(acceleration.decide("production", 20, paused=True)["reason"], "simulation_paused")
        self.assertEqual(acceleration.normalize_mode(None), "auto")
        self.assertEqual(acceleration.normalize_workload("routing"), "build")
        with self.assertRaises(ValueError):
            acceleration.normalize_mode("20x")
        with self.assertRaises(ValueError):
            acceleration.normalize_workload("unknown")


class BridgeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.bridge = Bridge()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.owner = self.bridge
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.old_url = mcp_server.BRIDGE_URL
        mcp_server.BRIDGE_URL = "http://127.0.0.1:%d" % self.server.server_address[1]
        mcp_server.clear_caches()

    def tearDown(self):
        mcp_server.BRIDGE_URL = self.old_url
        mcp_server.clear_caches()
        self.server.shutdown()
        self.server.server_close()

    def call(self, name, args):
        out = mcp_server.call_tool(name, args)
        return out, json.loads(out["content"][0]["text"])

    def actions(self, name):
        return [c for c in self.bridge.calls if c["action"] == name]

    def test_acceleration_auto_explicit_status_and_off(self):
        out, data = self.call("set_acceleration", {})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(data["mode"], "auto")
        self.assertEqual(data["policy"]["level"], acceleration.decide("production", 0)["level"])
        self.assertEqual(self.actions("set_acceleration")[-1]["params"], {"level": 3})
        self.assertEqual(data["acceleration"]["multiplier"], 10)
        for mode, level, mult in (("2x", 1, 2), ("5x", 2, 5), ("10x", 3, 10)):
            out, data = self.call("set_acceleration", {"mode": mode})
            self.assertFalse(out.get("isError"), data)
            self.assertEqual(self.actions("set_acceleration")[-1]["params"], {"level": level})
            self.assertEqual(data["acceleration"]["multiplier"], mult)
        self.call("set_acceleration", {"mode": "status"})
        self.assertEqual(self.actions("set_acceleration")[-1]["params"], {})
        self.call("set_acceleration", {"mode": "off"})
        self.assertEqual(self.actions("set_acceleration")[-1]["params"], {"enabled": False})
        self.bridge.building_count_override = 500
        out, data = self.call("set_acceleration", {"mode": "auto", "workload": "build"})
        self.assertEqual(data["policy"]["level"], 2)
        self.call("set_acceleration", {"mode": "auto", "workload": "measure"})
        self.assertEqual(self.actions("set_acceleration")[-1]["params"], {"enabled": False})
        self.bridge.building_count_override = 0
        out, data = self.call("set_acceleration", {"mode": "bogus"})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "INVALID_ARGS")

    def test_line_array_expands_from_demand_and_deploys_eight_lines_in_one_rpc(self):
        template = [{"definition": "BeltDefaultForwardInternalVariant", "x": 2, "y": 1},
                    {"definition": "BeltDefaultForwardInternalVariant", "x": 3, "y": 1}]
        out, data = self.call("plan_line_array", {"items": template, "count": 8, "step": [0, 2]})
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["dry_run"] and data["valid"] and data["preflight_checked"])
        self.assertEqual((data["copies"], data["item_count"], data["base_item_count"]), (8, 16, 2))
        self.assertEqual(sorted({(i["x"], i["y"]) for i in data["items"]}),
                         sorted((x, y) for y in range(1, 16, 2) for x in (2, 3)))
        self.assertEqual({i["copy"] for i in data["items"]}, set(range(8)))
        self.assertEqual(self.actions("place_buildings"), [])
        out, data = self.call("plan_line_array", {"items": template, "demand": 24, "capacity_per_line": 3, "step": [0, 2], "dry_run": False})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual((data["copies"], data["item_count"], data["succeeded"], data["failed"]), (8, 16, 16, 0))
        placed = self.actions("place_buildings")
        self.assertEqual(len(placed), 1)
        self.assertEqual(len(placed[0]["params"]["items"]), 16)
        self.assertEqual(self.call("plan_line_array", {"items": template, "count": 8, "step": [0, 2], "check": False, "dry_run": False})[0].get("isError"), True)
        self.assertEqual(len(self.actions("place_buildings")), 1)

    def test_array_limits_validate_inputs_and_partial_failures_are_errors(self):
        item = {"definition": "BeltDefaultForwardInternalVariant", "x": 0, "y": 0}
        for args in ({"items": [item], "count": 0, "step": [0, 1]}, {"items": [item], "count": 2},
                     {"items": [item], "count": 2, "step": [0, 0]}, {"items": [item], "count": 2, "offsets": [[0, 0], [0, 0]]},
                     {"items": [item], "count": 65, "step": [0, 1]}, {"items": [], "count": 1, "step": [0, 1]},
                     {"items": [{"definition": "X", "x": True, "y": 0}], "count": 1, "step": [0, 1]}):
            with self.assertRaises(ValueError):
                factory.expand_array(args["items"], args.get("count"), args.get("offsets"), args.get("step", [0, 0]))
        template = [{"definition": "BeltDefaultForwardInternalVariant", "x": 2, "y": 1}]
        self.bridge.place_failed = 1
        out, data = self.call("plan_line_array", {"items": template, "count": 8, "step": [0, 2], "dry_run": False})
        self.assertTrue(out.get("isError"))
        self.assertEqual((data["succeeded"], data["failed"], data["error"]["code"]), (7, 1, "PLACEMENT_PARTIAL"))
        self.assertEqual(len(self.actions("place_buildings")), 1)

    def test_cleanup_orphans_dry_run_then_cascade_live_without_touching_source(self):
        self.bridge.buildings = [
            {"id": "source", "definition": "ExtractorDefaultInternalVariant", "x": 0, "y": 2, "z": 0, "rotation": 0},
            {"id": "b1", "definition": "BeltDefaultForwardInternalVariant", "x": 1, "y": 2, "z": 0, "rotation": 0},
            {"id": "b2", "definition": "BeltDefaultForwardInternalVariant", "x": 2, "y": 2, "z": 0, "rotation": 0},
            {"id": "b3", "definition": "BeltDefaultForwardInternalVariant", "x": 3, "y": 2, "z": 0, "rotation": 0},
        ]
        out, data = self.call("cleanup_orphans", {})
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["dry_run"] and data["ok"])
        self.assertEqual(data["removed_ids"], ["b3", "b2", "b1"])
        self.assertEqual([len(r["removed_ids"]) for r in data["rounds"]], [1, 1, 1])
        self.assertEqual(data["remaining_orphan_count"], 0)
        self.assertEqual(self.actions("delete_buildings"), [])
        out, data = self.call("cleanup_orphans", {"dry_run": False})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(data["removed_ids"], ["b3", "b2", "b1"])
        self.assertEqual([r["removed_ids"] for r in data["rounds"]], [["b3"], ["b2"], ["b1"]])
        self.assertEqual([b["id"] for b in self.bridge.buildings], ["source"])
        self.assertEqual(len(self.actions("delete_buildings")), 3)
        out, data = self.call("cleanup_orphans", {"dry_run": False})
        self.assertTrue(data["ok"] and data["removed_count"] == 0)
        self.assertEqual(len(self.actions("delete_buildings")), 3)
        out, data = self.call("cleanup_orphans", {"max_rounds": 0})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "INVALID_ARGS")

    def test_cleanup_respects_delete_limit_before_mutating(self):
        self.bridge.buildings = [{"id": "b%d" % i, "definition": "BeltDefaultForwardInternalVariant", "x": i, "y": 2, "z": 0, "rotation": 0} for i in range(5)]
        out, data = self.call("cleanup_orphans", {"dry_run": False, "max_delete": 1})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "DELETE_LIMIT_EXCEEDED")
        self.assertEqual(self.actions("delete_buildings"), [])
        self.assertEqual(len(self.bridge.buildings), 5)

    def test_cleanup_detects_soft_delete_failure_and_does_not_claim_removal(self):
        self.bridge.buildings = [{"id": "b1", "definition": "BeltDefaultForwardInternalVariant", "x": 1, "y": 2, "z": 0, "rotation": 0},
                                  {"id": "b2", "definition": "BeltDefaultForwardInternalVariant", "x": 2, "y": 2, "z": 0, "rotation": 0}]
        self.bridge.delete_rejected = True
        out, data = self.call("cleanup_orphans", {"dry_run": False})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "DELETE_INCOMPLETE")
        self.assertEqual((data["removed_count"], data["removed_ids"], data["rounds"]), (0, [], []))
        self.assertEqual(len(self.bridge.buildings), 2)

    def test_adjust_lines_preflights_ignoring_old_ids_then_deletes_before_replacement(self):
        self.bridge.buildings = [
            {"id": "old1", "definition": "BeltDefaultForwardInternalVariant", "x": 5, "y": 4, "z": 0, "rotation": 0},
            {"id": "old2", "definition": "BeltDefaultForwardInternalVariant", "x": 6, "y": 4, "z": 0, "rotation": 0},
        ]
        replacement = [{"definition": "RotatorOneQuadInternalVariant", "x": 5, "y": 4, "rotation": 0},
                       {"definition": "BeltDefaultForwardInternalVariant", "x": 6, "y": 5, "rotation": 0}]
        out, data = self.call("adjust_lines", {"delete_ids": ["old1", "old2"], "items": replacement})
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["dry_run"] and data["ok"] and data["valid"])
        self.assertEqual((data["would_delete_count"], data["item_count"]), (2, 2))
        self.assertEqual(self.actions("delete_buildings"), [])
        out, data = self.call("adjust_lines", {"delete_ids": ["old1", "old2"], "items": replacement, "dry_run": False})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual((data["deleted_count"], data["succeeded"], data["failed"], data["deletion_completed"]), (2, 2, 0, True))
        mutations = [c["action"] for c in self.bridge.calls if c["action"] in ("delete_buildings", "place_buildings")]
        self.assertEqual(mutations, ["delete_buildings", "place_buildings"])
        self.assertEqual(len(self.bridge.buildings), 2)
        self.assertTrue(all(b["definition"] != "BeltDefaultForwardInternalVariant" or b["y"] == 5 for b in self.bridge.buildings))
        before = len([c for c in self.bridge.calls if c["action"] in ("delete_buildings", "place_buildings")])
        invalid = [dict(replacement[0]), dict(replacement[0])]
        out, data = self.call("adjust_lines", {"delete_ids": ["new1"], "items": invalid, "dry_run": False})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "ROUTE_PREFLIGHT_FAILED")
        self.assertEqual(len([c for c in self.bridge.calls if c["action"] in ("delete_buildings", "place_buildings")]), before)
        self.assertEqual(len(self.bridge.buildings), 2)
        out, data = self.call("adjust_lines", {})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "INVALID_ARGS")

    def test_adjust_lines_auto_cleans_only_newly_orphaned_old_remnants(self):
        self.bridge.buildings = [
            {"id": "src", "definition": "ExtractorDefaultInternalVariant", "x": 0, "y": 3, "z": 0, "rotation": 0},
            {"id": "b1", "definition": "BeltDefaultForwardInternalVariant", "x": 1, "y": 3, "z": 0, "rotation": 0},
            {"id": "b2", "definition": "BeltDefaultForwardInternalVariant", "x": 2, "y": 3, "z": 0, "rotation": 0},
            {"id": "b3", "definition": "BeltDefaultForwardInternalVariant", "x": 3, "y": 3, "z": 0, "rotation": 0},
            {"id": "sink", "definition": "RotatorOneQuadInternalVariant", "x": 4, "y": 3, "z": 0, "rotation": 0},
            {"id": "stray", "definition": "BeltDefaultForwardInternalVariant", "x": 10, "y": 6, "z": 0, "rotation": 0},
        ]
        replacement = [{"definition": "RotatorOneQuadInternalVariant", "x": 8, "y": 3, "rotation": 0}]
        out, data = self.call("adjust_lines", {"delete_ids": ["src"], "items": replacement, "dry_run": False})
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["ok"] and data["deletion_completed"])
        cleanup = data["auto_cleanup"]
        self.assertTrue(cleanup["ok"])
        self.assertEqual(cleanup["removed_ids"], ["b1", "b2", "b3"])
        self.assertEqual([r["removed_ids"] for r in cleanup["rounds"]], [["b1"], ["b2"], ["b3"]])
        self.assertEqual(sorted(b["id"] for b in self.bridge.buildings if b["id"] != "new1"), ["sink", "stray"])
        self.assertEqual(sorted(b["definition"] for b in self.bridge.buildings if b["id"] == "new1"), ["RotatorOneQuadInternalVariant"])
        deletions = [c["params"]["ids"] for c in self.actions("delete_buildings")]
        self.assertEqual(deletions, [["src"], ["b1"], ["b2"], ["b3"]])
        placed = [c["params"]["items"] for c in self.actions("place_buildings")]
        self.assertEqual(placed, [[dict(replacement[0], z=0)]])

    def test_adjust_lines_reports_rejected_delete_and_does_not_attempt_replacement(self):
        self.bridge.buildings = [
            {"id": "old1", "definition": "BeltDefaultForwardInternalVariant", "x": 5, "y": 4, "z": 0, "rotation": 0},
            {"id": "old2", "definition": "BeltDefaultForwardInternalVariant", "x": 6, "y": 4, "z": 0, "rotation": 0},
        ]
        self.bridge.delete_rejected = True
        replacement = [{"definition": "RotatorOneQuadInternalVariant", "x": 8, "y": 4, "rotation": 0}]
        out, data = self.call("adjust_lines", {"delete_ids": ["old1", "old2"], "items": replacement, "dry_run": False})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "DELETE_INCOMPLETE")
        self.assertEqual((data["deleted_count"], data["deletion_completed"]), (0, False))
        self.assertEqual(self.actions("place_buildings"), [])
        self.assertEqual(len(self.bridge.buildings), 2)

    def test_machine_route_uses_lift_bridge_when_ground_is_boxed_in(self):
        rows = ["." * self.bridge.width for _ in range(self.bridge.height)]
        rows[3] = "#" * self.bridge.width
        self.bridge.rows = rows
        self.bridge.buildings = [{"id": "obs", "definition": "BeltDefaultForwardInternalVariant", "x": 5, "y": 3, "z": 0, "rotation": 0}]
        args = {"x": 0, "y": 3, "rotation": 0, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 10, "y": 3}, "dry_run": True}
        out, data = self.call("plan_extractor_connection", args)
        self.assertFalse(out.get("isError"), json.dumps(data, ensure_ascii=False)[:3000])
        self.assertTrue(data["ok"] and data["valid"] and data["flow_verified"] and data["preflight_checked"], data)
        route = data["route"]
        self.assertEqual(route["search"], "lift_bridge")
        self.assertEqual((route["lift_count"], route["deck_tiles"]), (2, 2))
        bridge = route["bridges"][0]
        self.assertEqual(bridge["up_lift"], {"x": 4, "y": 3, "z": 0})
        self.assertEqual([(p["x"], p["y"], p["z"]) for p in bridge["deck"]], [(5, 3, 1), (6, 3, 1)])
        self.assertEqual(bridge["down_lift"], {"x": 7, "y": 3, "z": 1})
        self.assertEqual((bridge["entry"]["x"], bridge["entry"]["y"], bridge["exit"]["x"], bridge["exit"]["y"]), (3, 3, 8, 3))
        by = {(e["x"], e["y"], e["z"]): e["definition"] for e in route["items"] if "Belt" in e["definition"] or "Lift" in e["definition"]}
        self.assertEqual(by[(4, 3, 0)], "Lift1UpForwardInternalVariant")
        self.assertEqual(by[(7, 3, 1)], "Lift1DownForwardInternalVariant")
        self.assertEqual([(p[0], p[1]) for p, d in by.items() if p[2] == 1 and d.startswith("BeltDefault")], [(5, 3), (6, 3)])
        self.assertTrue(all((x, 3, 0) not in by for x in (5, 6)))
        self.assertEqual(self.actions("place_buildings"), [])
        out, data = self.call("plan_extractor_connection", dict(args, dry_run=False))
        self.assertFalse(out.get("isError"), data)
        placed = self.actions("place_buildings")
        self.assertEqual(len(placed), 1)
        self.assertEqual(data["succeeded"], len(data["items"]))
        self.assertTrue(any(i["definition"] == "Lift1UpForwardInternalVariant" for i in placed[0]["params"]["items"]))

    def test_roof_obstacle_blocks_bridge_and_never_places_partial_route(self):
        rows = ["." * self.bridge.width for _ in range(self.bridge.height)]
        rows[3] = "#" * self.bridge.width
        self.bridge.rows = rows
        self.bridge.top_rows = [list("#" * self.bridge.width) for _ in range(self.bridge.height)]
        for x in (3, 4, 5, 6, 7):
            self.bridge.top_rows[3][x] = "B"
        self.bridge.top_rows = ["".join(r) for r in self.bridge.top_rows]
        self.bridge.buildings = [{"id": "obs", "definition": "BeltDefaultForwardInternalVariant", "x": 5, "y": 3, "z": 0, "rotation": 0}]
        args = {"x": 0, "y": 3, "rotation": 0, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 10, "y": 3}, "dry_run": False}
        out, data = self.call("plan_extractor_connection", args)
        self.assertTrue(out.get("isError"), data)
        self.assertEqual(data["error"]["code"], "ROUTE_PREFLIGHT_FAILED")
        self.assertFalse(data["valid"])
        self.assertEqual(self.actions("place_buildings"), [])

    def test_open_ground_prefers_ground_detour_not_expensive_overpass(self):
        self.bridge.buildings = [{"id": "obs", "definition": "BeltDefaultForwardInternalVariant", "x": 5, "y": 3, "z": 0, "rotation": 0}]
        args = {"x": 0, "y": 3, "rotation": 0, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 10, "y": 3}, "dry_run": True}
        out, data = self.call("plan_extractor_connection", args)
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["valid"] and data["flow_verified"], data)
        self.assertEqual(data["route"]["search"], "astar")
        self.assertEqual(data["route"]["points"][0], [1, 3, 0])
        self.assertEqual(data["route"]["points"][-1], [9, 3, 0])
        self.assertEqual(len(data["route"]["points"]), len(data["route"]["items"]))
        self.assertTrue(all("Lift" not in i["definition"] for i in data["items"]))
        self.assertGreater(len(data["items"]), 12)

    def test_build_path_auto_overpasses_boxed_in_obstacle_and_places_in_one_batch(self):
        self.bridge.rows = ["." * self.bridge.width for _ in range(self.bridge.height)]
        self.bridge.rows[3] = "#" * self.bridge.width
        self.bridge.buildings = [{"id": "obs", "definition": "BeltDefaultForwardInternalVariant", "x": 5, "y": 3, "z": 0, "rotation": 0}]
        args = {"points": [{"x": 1, "y": 3}, {"x": 9, "y": 3}]}
        out, data = self.call("build_path", args)
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["ok"] and data["rerouted"])
        self.assertEqual(data["conflict_count"], 0)
        self.assertEqual(data["reroute"]["reason"], "lift_overpass")
        self.assertEqual([(b["up_lift"]["x"], b["span"], b["down_lift"]["x"]) for b in data["bridge"]], [(4, 2, 7)])
        placed = {(i["x"], i["y"], i["z"]): i["definition"] for i in data["items"]}
        self.assertEqual(placed[(4, 3, 0)], "Lift1UpForwardInternalVariant")
        self.assertEqual(placed[(7, 3, 1)], "Lift1DownForwardInternalVariant")
        self.assertEqual([placed[(x, 3, 1)] for x in (5, 6)], ["BeltDefaultForwardInternalVariant"] * 2)
        self.assertEqual(self.actions("place_buildings"), [])
        out, data = self.call("build_path", dict(args, dry_run=False, allow_open_ends=True))
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(len(self.actions("place_buildings")), 1)
        self.assertEqual(data["failed"], 0)


if __name__ == "__main__":
    unittest.main()
