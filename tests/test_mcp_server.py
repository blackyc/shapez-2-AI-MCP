"""Unit tests for mcp_server.py using a fake loopback bridge."""

import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mcp_server  # noqa: E402


class _BridgeState:
    def __init__(self):
        self.calls = []
        self.overrides = {}
        self.health = {"ok": True, "mod": "Shapez2AIBridge", "version": "1.0.0", "pump_attached": True}


STATE = _BridgeState()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # silence test output
        pass

    def _send(self, payload, status=200):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        if self.path == "/api/health":
            self._send(STATE.health)
        else:
            self._send({"ok": False, "error": {"code": "NOT_FOUND", "message": self.path}}, 404)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        STATE.calls.append({"path": self.path, "body": body})
        action = body.get("action")
        if action in STATE.overrides:
            self._send(STATE.overrides[action])
        elif action == "ping":
            self._send({"ok": True, "result": {"pong": True, "mod_version": "1.0.0"}})
        else:
            self._send({"ok": True, "result": {"action": action, "echo": body.get("params", {})}})


class McpServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        STATE.calls.clear()
        STATE.overrides.clear()
        STATE.health = {"ok": True, "mod": "Shapez2AIBridge", "version": "1.0.0", "pump_attached": True}
        self._old_url = mcp_server.BRIDGE_URL
        mcp_server.BRIDGE_URL = f"http://127.0.0.1:{self.port}"
        self._old_designs_dir = mcp_server.DESIGNS_DIR
        self._tmp_designs = tempfile.mkdtemp(prefix="shapez_test_designs_")
        mcp_server.DESIGNS_DIR = self._tmp_designs
        mcp_server.clear_caches()

    def tearDown(self):
        mcp_server.BRIDGE_URL = self._old_url
        mcp_server.DESIGNS_DIR = self._old_designs_dir
        mcp_server.clear_caches()
        shutil.rmtree(self._tmp_designs, ignore_errors=True)

    # ---- protocol ---------------------------------------------------------

    def test_initialize_returns_protocol_and_capabilities(self):
        resp = mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", resp["result"]["capabilities"])
        self.assertEqual(resp["result"]["serverInfo"]["name"], "shapez2-ai")

    def test_notification_has_no_response(self):
        self.assertIsNone(mcp_server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method_returns_jsonrpc_error(self):
        resp = mcp_server.handle_message({"jsonrpc": "2.0", "id": 7, "method": "no/such"})
        self.assertEqual(resp["error"]["code"], -32601)

    def test_tools_list_exposes_expected_tools(self):
        resp = mcp_server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = {t["name"]: t for t in resp["result"]["tools"]}
        expected = {
            "shapez2_status",
            "set_ai_paused",
            "get_game_state",
            "get_goals",
            "list_buildings",
            "inspect_tile",
            "get_building_catalog",
            "get_building_info",
            "get_shape_legend",
            "get_resources",
            "get_island_catalog",
            "get_island_info",
            "get_hub_slots",
            "get_extraction_spots",
            "save_game",
            "get_island_tiles",
            "place_islands",
            "delete_islands",
            "analyze_shape",
            "place_buildings",
            "delete_buildings",
            "set_simulation_speed",
            "set_camera",
            "undo",
            "redo",
            "capture_screenshot",
            "probe_flow",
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
            "plan_parallel_line",
            "measure_throughput",
        }
        self.assertEqual(set(tools), expected)
        for tool in tools.values():
            self.assertIn("inputSchema", tool)
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_serve_loop_reads_newline_delimited_messages(self):
        stdin = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            + "\n"
        )
        stdout = io.StringIO()
        mcp_server.serve(stdin, stdout)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual([line["id"] for line in lines], [1, 2])

    # ---- tools / bridge mapping ------------------------------------------

    def test_get_game_state_maps_to_state_action(self):
        STATE.overrides["state"] = {"ok": True, "result": {"in_game": True, "counts": {"buildings": 3}}}
        result = mcp_server.call_tool("get_game_state", {"include_buildings": True, "max_buildings": 10})
        self.assertFalse(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["counts"]["buildings"], 3)
        self.assertEqual(payload["meta"]["action"], "state")
        call = STATE.calls[-1]
        self.assertEqual(call["path"], "/api/rpc")
        self.assertEqual(call["body"], {"action": "state", "params": {"include_buildings": True, "max_buildings": 10}})

    def test_place_buildings_forwards_items(self):
        items = [{"x": 1, "y": 2, "definition": "BeltDefaultVariant", "rotation": 1}]
        result = mcp_server.call_tool("place_buildings", {"items": items})
        self.assertFalse(result["isError"])
        call = STATE.calls[-1]
        self.assertEqual(call["body"]["action"], "place_buildings")
        self.assertEqual(call["body"]["params"]["items"], items)

    def test_delete_buildings_and_speed_mapping(self):
        mcp_server.call_tool("delete_buildings", {"ids": ["12"]})
        self.assertEqual(STATE.calls[-1]["body"]["action"], "delete_buildings")
        mcp_server.call_tool("set_simulation_speed", {"speed": 4, "paused": False})
        self.assertEqual(STATE.calls[-1]["body"]["action"], "set_speed")
        self.assertEqual(STATE.calls[-1]["body"]["params"], {"speed": 4, "paused": False})

    def test_all_tool_names_have_valid_actions(self):
        for name in mcp_server.TOOL_ACTIONS:
            STATE.overrides.clear()
            result = mcp_server.call_tool(name, {})
            self.assertFalse(result["isError"], name)
            self.assertEqual(STATE.calls[-1]["body"]["action"], mcp_server.TOOL_ACTIONS[name])

    def test_unknown_argument_is_rejected_before_bridge_call(self):
        result = mcp_server.call_tool("inspect_tile", {"x": 1, "y": 2, "bogus": 1})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "INVALID_ARGS")
        self.assertEqual(STATE.calls, [])

    def test_bridge_error_propagates_as_tool_error(self):
        STATE.overrides["state"] = {"ok": False, "error": {"code": "NO_SESSION", "message": "main menu"}}
        result = mcp_server.call_tool("get_game_state", {})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "NO_SESSION")

    def test_unknown_tool_returns_error(self):
        result = mcp_server.call_tool("nope", {})
        self.assertTrue(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["error"]["code"], "UNKNOWN_TOOL")

    def test_bridge_down_reports_hint(self):
        mcp_server.BRIDGE_URL = "http://127.0.0.1:1"
        result = mcp_server.call_tool("get_game_state", {})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "BRIDGE_DOWN")
        self.assertIn("install_mod", payload["error"]["hint"])

    def test_status_tool_combines_health_and_ping(self):
        result = mcp_server.call_tool("shapez2_status", {})
        self.assertFalse(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertTrue(payload["bridge"]["ok"])
        self.assertTrue(payload["game"]["pong"])
        self.assertEqual(payload["hud"]["action"], "hud_status")
        self.assertEqual([c["body"]["action"] for c in STATE.calls], ["ping", "hud_status"])

    def test_set_ai_paused_maps_and_returns_state(self):
        STATE.overrides["set_ai_paused"] = {"ok": True, "result": {"ai_paused": True}}
        result = mcp_server.call_tool("set_ai_paused", {"paused": True})
        self.assertFalse(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertTrue(payload["ai_paused"])
        self.assertEqual(STATE.calls[-1]["body"], {"action": "set_ai_paused", "params": {"paused": True}})

    def test_paused_write_error_propagates(self):
        STATE.overrides["place_buildings"] = {"ok": False, "error": {"code": "AI_PAUSED", "message": "paused in HUD"}}
        result = mcp_server.call_tool("place_buildings", {"items": [{"x": 0, "y": 0, "definition": "BeltDefaultVariant"}]})
        self.assertTrue(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["error"]["code"], "AI_PAUSED")

    # ---- new tools (0.0.2): resources / islands / metadata / local shape analysis ----

    def test_get_building_info_maps_to_building_info(self):
        result = mcp_server.call_tool("get_building_info", {"definition": "BeltDefaultVariant"})
        self.assertFalse(result["isError"])
        call = STATE.calls[-1]["body"]
        self.assertEqual(call, {"action": "building_info", "params": {"definition": "BeltDefaultVariant"}})

    def test_get_shape_legend_and_island_catalog_mapping(self):
        mcp_server.call_tool("get_shape_legend", {})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "shape_legend", "params": {}})
        mcp_server.call_tool("get_island_catalog", {})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "island_catalog", "params": {}})
        mcp_server.call_tool("get_island_info", {"definition": "Foundation_2x2"})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "island_info", "params": {"definition": "Foundation_2x2"}})
        mcp_server.call_tool("get_hub_slots", {})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "hub_slots", "params": {}})
        mcp_server.call_tool("save_game", {})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "save_game", "params": {}})
        mcp_server.call_tool("get_extraction_spots", {"island_id": "4"})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "extraction_spots", "params": {"island_id": "4"}})

    def test_probe_flow_maps_tile_and_chunk_params(self):
        result = mcp_server.call_tool("probe_flow", {"x": 4, "y": 10, "z": 0})
        self.assertFalse(result["isError"])
        call = STATE.calls[-1]["body"]
        self.assertEqual(call, {"action": "flow_probe", "params": {"x": 4, "y": 10, "z": 0}})
        mcp_server.call_tool("probe_flow", {"chunk_x": 1, "chunk_y": 10})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "flow_probe", "params": {"chunk_x": 1, "chunk_y": 10}})

    def test_build_path_belt_plan_matches_game_rotations(self):
        # the exact layout verified in game: (16..10,9) forward rot2, (9,9) Left rot2 (W->S), (9,10) LeftMirrored rot1 (S->W)
        result = mcp_server.call_tool("build_path", {"kind": "belt", "points": [{"x": 16, "y": 9}, {"x": 9, "y": 9}, {"x": 9, "y": 10}, {"x": 8, "y": 10}]})
        self.assertFalse(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["path_length"], 10)
        self.assertEqual(payload["turns"], 2)
        by_xy = {(i["x"], i["y"]): (i["definition"], i["rotation"]) for i in payload["items"]}
        self.assertEqual(by_xy[(16, 9)], ("BeltDefaultForwardInternalVariant", 2))
        self.assertEqual(by_xy[(9, 9)], ("BeltDefaultLeftInternalVariant", 2))
        self.assertEqual(by_xy[(9, 10)], ("BeltDefaultLeftInternalVariantMirrored", 1))
        self.assertEqual(by_xy[(8, 10)], ("BeltDefaultForwardInternalVariant", 2))
        self.assertNotIn("place_buildings", [c["body"]["action"] for c in STATE.calls])

    def test_build_path_pipe_plan_matches_game_rotations(self):
        # the exact layout verified in game: (-37,8) W+S mirrored rot0, (-37,9) N+S forward rot1, (-37,10) N+E left rot1
        result = mcp_server.call_tool("build_path", {"kind": "pipe", "points": [{"x": -38, "y": 8}, {"x": -37, "y": 8}, {"x": -37, "y": 10}, {"x": -36, "y": 10}]})
        payload = json.loads(result["content"][0]["text"])
        by_xy = {(i["x"], i["y"]): (i["definition"], i["rotation"]) for i in payload["items"]}
        self.assertEqual(by_xy[(-38, 8)], ("PipeForwardInternalVariant", 0))
        self.assertEqual(by_xy[(-37, 8)], ("PipeLeftInternalVariantMirrored", 0))
        self.assertEqual(by_xy[(-37, 9)], ("PipeForwardInternalVariant", 1))
        self.assertEqual(by_xy[(-37, 10)], ("PipeLeftInternalVariant", 1))
        self.assertEqual(by_xy[(-36, 10)], ("PipeForwardInternalVariant", 0))

    def test_build_path_places_when_dry_run_false(self):
        STATE.overrides["place_buildings"] = {"ok": True, "result": {"succeeded": 2, "failed": 0, "results": []}}
        result = mcp_server.call_tool("build_path", {"kind": "belt", "points": [{"x": 0, "y": 0}, {"x": 1, "y": 0}], "dry_run": False})
        payload = json.loads(result["content"][0]["text"])
        self.assertFalse(payload["dry_run"])
        self.assertEqual(payload["succeeded"], 2)
        call = STATE.calls[-1]["body"]
        self.assertEqual(call["action"], "place_buildings")
        self.assertEqual(len(call["params"]["items"]), 2)

    def test_build_path_rejects_invalid_waypoints(self):
        for points in ([{"x": 0, "y": 0}, {"x": 1, "y": 1}], [{"x": 0, "y": 0}], [{"x": 0, "y": 0}, {"x": 2, "y": 0}, {"x": 0, "y": 0}]):
            result = mcp_server.call_tool("build_path", {"kind": "belt", "points": points})
            self.assertTrue(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"])["error"]["code"], "INVALID_ARGS")
        bad_kind = mcp_server.call_tool("build_path", {"kind": "wire", "points": [{"x": 0, "y": 0}, {"x": 1, "y": 0}]})
        self.assertTrue(bad_kind["isError"])

    def test_get_resources_forwards_scan_args(self):
        mcp_server.call_tool("get_resources", {"x": 3, "y": -2, "radius_superchunks": 2, "limit": 50})
        self.assertEqual(
            STATE.calls[-1]["body"],
            {"action": "resources", "params": {"x": 3, "y": -2, "radius_superchunks": 2, "limit": 50}},
        )

    def test_place_and_delete_islands_mapping(self):
        items = [{"chunk_x": 4, "chunk_y": 0, "definition": "Foundation_4x4", "rotation": 1}]
        mcp_server.call_tool("place_islands", {"items": items})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "place_islands", "params": {"items": items}})
        mcp_server.call_tool("delete_islands", {"ids": ["7"]})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "delete_islands", "params": {"ids": ["7"]}})

    def test_analyze_shape_decodes_layers_and_quadrants(self):
        result = mcp_server.call_tool("analyze_shape", {"shape": "RbRbRbRb:CrCrCrCr"})
        self.assertFalse(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["layer_count"], 2)
        self.assertEqual(payload["part_count"], 4)
        top = payload["layers"][0]["parts"]
        self.assertEqual([p["quadrant"] for p in top], ["TR", "BR", "BL", "TL"])
        self.assertEqual(top[0]["shape_code"], "R")
        self.assertEqual(top[0]["color_code"], "b")
        self.assertEqual(top[0]["color_name"], "Blue")
        bottom = payload["layers"][1]["parts"]
        self.assertEqual(bottom[0]["shape_name"], "Circle")
        self.assertEqual(bottom[0]["color_name"], "Red")

    def test_analyze_shape_handles_empty_quadrants(self):
        result = mcp_server.call_tool("analyze_shape", {"shape": "CrCr----"})
        payload = json.loads(result["content"][0]["text"])
        parts = payload["layers"][0]["parts"]
        self.assertEqual([p["empty"] for p in parts], [False, False, True, True])
        self.assertIsNone(parts[3]["shape_code"])
        self.assertEqual(payload["layers"][0]["filled_quadrants"], 2)

    def test_analyze_shape_rotates_every_layer(self):
        cw = json.loads(mcp_server.call_tool("analyze_shape", {"shape": "CrCr----", "rotate": "cw"})["content"][0]["text"])
        # TR+BR (right half) rotated clockwise becomes BR+BL (bottom half)
        self.assertEqual(cw["shape"], "--CrCr--")
        ccw = json.loads(mcp_server.call_tool("analyze_shape", {"shape": "CrCr----", "rotate": "ccw"})["content"][0]["text"])
        self.assertEqual(ccw["shape"], "Cr----Cr")
        twice = json.loads(mcp_server.call_tool("analyze_shape", {"shape": "CrCr----", "rotate": "180"})["content"][0]["text"])
        self.assertEqual(twice["shape"], "----CrCr")

    def test_analyze_shape_rejects_bad_input(self):
        bad = mcp_server.call_tool("analyze_shape", {"shape": "CrC"})
        self.assertTrue(bad["isError"])
        self.assertEqual(json.loads(bad["content"][0]["text"])["error"]["code"], "INVALID_SHAPE")
        empty = mcp_server.call_tool("analyze_shape", {"shape": "--------"})
        self.assertEqual(json.loads(empty["content"][0]["text"])["error"]["code"], "INVALID_SHAPE")
        bad_rot = mcp_server.call_tool("analyze_shape", {"shape": "CuCuCuCu", "rotate": "up"})
        self.assertEqual(json.loads(bad_rot["content"][0]["text"])["error"]["code"], "INVALID_SHAPE")
        bad_arg = mcp_server.call_tool("analyze_shape", {"shape": "CuCuCuCu", "bogus": 1})
        self.assertEqual(json.loads(bad_arg["content"][0]["text"])["error"]["code"], "INVALID_ARGS")
        self.assertEqual(STATE.calls, [])

    def test_analyze_shape_does_not_call_bridge(self):
        mcp_server.call_tool("analyze_shape", {"shape": "CuCuCuCu"})
        self.assertEqual(STATE.calls, [])

    def test_serve_loop_survives_bad_messages(self):
        stdin = io.StringIO(
            "not json\n"
            + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            + "\n"
            + json.dumps([])
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "analyze_shape", "arguments": {"shape": "CrCr----"}}})
            + "\n"
        )
        stdout = io.StringIO()
        mcp_server.serve(stdin, stdout)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[1]["id"], 1)
        self.assertEqual(lines[2]["error"]["code"], -32600)
        self.assertEqual(lines[3]["id"], 2)
        self.assertFalse(lines[3]["result"]["isError"])

    def test_heartbeat_helper_sends_client_heartbeat(self):
        result = mcp_server._send_heartbeat()
        self.assertIsNotNone(result)
        body = STATE.calls[-1]["body"]
        self.assertEqual(body["action"], "client_heartbeat")
        self.assertEqual(body["params"]["client"], mcp_server.CLIENT_LABEL)

    # ---- text world view tools -------------------------------------------

    BELT_INFO = {
        "id": "BeltDefaultVariant",
        "tiles": [{"x": 0, "y": 0, "z": 0}],
        "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "W", "kind": "item_in", "io_type": "BeltItemInput"},
            {"x": 0, "y": 0, "z": 0, "direction": "E", "kind": "item_out", "io_type": "BeltItemOutput"},
        ],
    }

    def _set_world(self, buildings, terrain_rows=("######",) * 4, islands=None, x0=0, y0=0):
        width = len(terrain_rows[0])
        height = len(terrain_rows)
        if islands is None:
            islands = [{"id": "isl1", "bounds": {
                "min_tile_x": x0, "min_tile_y": y0,
                "max_tile_x": x0 + width - 1, "max_tile_y": y0 + height - 1}}]
        STATE.overrides["state"] = {"ok": True, "result": {
            "in_game": True, "game_version": "1.3.0", "islands": islands, "buildings": buildings}}
        STATE.overrides["island_tiles"] = {"ok": True, "result": {"layers": [{
            "layer": 0, "x0": x0, "y0": y0, "width": width, "height": height, "rows": list(terrain_rows)}]}}
        STATE.overrides["building_info"] = {"ok": True, "result": self.BELT_INFO}

    @staticmethod
    def _payload(result):
        return json.loads(result["content"][0]["text"])

    def test_render_map_composes_terrain_and_glyphs(self):
        buildings = [{"id": "b1", "definition": "BeltDefaultVariant", "x": 1, "y": 0, "z": 0, "rotation": 0}]
        self._set_world(buildings, terrain_rows=("###", "#n."))
        result = mcp_server.call_tool("render_map", {"island_id": "isl1"})
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertEqual((payload["x0"], payload["y0"], payload["width"], payload["height"]), (0, 0, 3, 2))
        glyph = next(g for g, d in payload["legend"].items() if d == "BeltDefaultVariant")
        self.assertEqual(payload["rows"], ["#" + glyph + "#", "#n."])
        self.assertEqual(payload["z"], 0)
        self.assertEqual([b["id"] for b in payload["buildings"]], ["b1"])
        self.assertEqual(payload["islands"], ["isl1"])

    def test_render_map_validation_errors(self):
        self._set_world([], terrain_rows=("######", "######"))
        r1 = mcp_server.call_tool("render_map", {"island_id": "isl1", "max_cells": 4})
        self.assertTrue(r1["isError"])
        self.assertEqual(self._payload(r1)["error"]["code"], "INVALID_ARGS")
        r2 = mcp_server.call_tool("render_map", {"island_id": "nope"})
        self.assertEqual(self._payload(r2)["error"]["code"], "NOT_FOUND")
        r3 = mcp_server.call_tool("render_map", {})
        self.assertEqual(self._payload(r3)["error"]["code"], "INVALID_ARGS")

    def test_render_map_bbox_crop(self):
        buildings = [{"id": "b1", "definition": "BeltDefaultVariant", "x": 2, "y": 1, "z": 0, "rotation": 0}]
        self._set_world(buildings, terrain_rows=("######",) * 4)
        result = mcp_server.call_tool("render_map", {"x0": 1, "y0": 1, "x1": 3, "y1": 1})
        payload = self._payload(result)
        self.assertEqual((payload["width"], payload["height"]), (3, 1))
        glyph = next(g for g, d in payload["legend"].items() if d == "BeltDefaultVariant")
        self.assertEqual(payload["rows"], ["#" + glyph + "#"])

    def test_check_connections_reports_scope_in_bbox(self):
        buildings = [
            {"id": "b1", "definition": "BeltDefaultVariant", "x": 0, "y": 0, "z": 0, "rotation": 0},
            {"id": "b2", "definition": "BeltDefaultVariant", "x": 1, "y": 0, "z": 0, "rotation": 0},
            {"id": "b9", "definition": "BeltDefaultVariant", "x": 5, "y": 5, "z": 0, "rotation": 0},
        ]
        self._set_world(buildings)
        result = mcp_server.call_tool("check_connections", {"x0": 0, "y0": 0, "x1": 1, "y1": 0})
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertEqual(payload["scope_building_count"], 2)
        self.assertEqual(payload["connector_count"], 4)
        self.assertEqual(payload["connection_count"], 1)
        conn = payload["connections"][0]
        self.assertEqual((conn["from"]["id"], conn["to"]["id"]), ("b1", "b2"))
        self.assertNotIn("external", conn)
        self.assertEqual(payload["unmatched_count"], 2)
        self.assertEqual({u["id"] for u in payload["unmatched"]}, {"b1", "b2"})
        self.assertIn("b1", payload["nodes"])
        self.assertNotIn("b9", payload["nodes"])

    def test_check_connections_island_scope_marks_external(self):
        buildings = [
            {"id": "b1", "definition": "BeltDefaultVariant", "x": 0, "y": 0, "z": 0, "rotation": 0, "island": "isl1"},
            {"id": "b2", "definition": "BeltDefaultVariant", "x": 1, "y": 0, "z": 0, "rotation": 0, "island": "isl2"},
        ]
        self._set_world(buildings)
        result = mcp_server.call_tool("check_connections", {"island_id": "isl1"})
        payload = self._payload(result)
        self.assertEqual(payload["scope_building_count"], 1)
        self.assertEqual(payload["connection_count"], 1)
        self.assertTrue(payload["connections"][0].get("external"))
        self.assertEqual(payload["unmatched_count"], 1)
        self.assertEqual(payload["unmatched"][0]["id"], "b1")
        self.assertIn("b2", payload["nodes"])

    def test_trace_flow_walks_belt_chain(self):
        buildings = [
            {"id": "b1", "definition": "BeltDefaultVariant", "x": 0, "y": 0, "z": 0, "rotation": 0},
            {"id": "b2", "definition": "BeltDefaultVariant", "x": 1, "y": 0, "z": 0, "rotation": 0},
        ]
        self._set_world(buildings)
        STATE.overrides["inspect_tile"] = {"ok": True, "result": {"x": 0, "y": 0, "z": 0, "building": buildings[0]}}
        result = mcp_server.call_tool("trace_flow", {"x": 0, "y": 0})
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertEqual(payload["start"]["id"], "b1")
        self.assertEqual(payload["paths"][0]["nodes"], ["b1", "b2"])
        self.assertEqual(payload["paths"][0]["end"]["reason"], "empty_tile")
        self.assertEqual(payload["paths"][0]["end"]["target"], [2, 0, 0])

    def test_trace_flow_no_building_at_tile(self):
        self._set_world([])
        STATE.overrides["inspect_tile"] = {"ok": True, "result": {"x": 0, "y": 0, "z": 0}}
        result = mcp_server.call_tool("trace_flow", {"x": 0, "y": 0})
        self.assertTrue(result["isError"])
        self.assertEqual(self._payload(result)["error"]["code"], "NOT_FOUND")

    # ---- design library tools --------------------------------------------

    PAIR_LAYOUT = {
        "layout_version": "1.0",
        "size": {"width": 2, "height": 1},
        "buildings": [
            {"x": 0, "y": 0, "z": 0, "rotation": 0, "definition": "BeltDefaultVariant"},
            {"x": 1, "y": 0, "z": 0, "rotation": 0, "definition": "BeltDefaultVariant"},
        ],
    }

    def _write_pair(self, design_id="pair"):
        mcp_server.designs.write_design(mcp_server.DESIGNS_DIR, design_id, {"title": "pair", "category": "routing", "tags": ["t"]}, self.PAIR_LAYOUT)

    def test_list_and_get_design_tools(self):
        self._write_pair()
        result = mcp_server.call_tool("list_designs", {})
        payload = self._payload(result)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["designs"][0]["id"], "pair")
        self.assertEqual(payload["designs"][0]["issues"], [])
        got = self._payload(mcp_server.call_tool("get_design", {"id": "pair"}))
        self.assertTrue(got["valid"])
        self.assertEqual(got["issues"], [])
        self.assertEqual(got["render"]["rows"], [next(k for k, v in got["render"]["legend"].items() if v == "BeltDefaultVariant") * 2])
        plain = self._payload(mcp_server.call_tool("get_design", {"id": "pair", "render": False}))
        self.assertNotIn("render", plain)
        missing = mcp_server.call_tool("get_design", {"id": "missing"})
        self.assertTrue(missing["isError"])
        self.assertEqual(self._payload(missing)["error"]["code"], "NOT_FOUND")
        bad = mcp_server.call_tool("get_design", {"id": "../escape"})
        self.assertEqual(self._payload(bad)["error"]["code"], "INVALID_ARGS")

    def test_get_design_reports_invalid_layout(self):
        os.makedirs(os.path.join(mcp_server.DESIGNS_DIR, "broken"))
        with open(os.path.join(mcp_server.DESIGNS_DIR, "broken", "layout.json"), "w", encoding="utf-8") as fh:
            json.dump({"layout_version": "1.0", "size": {"width": 2, "height": 1}, "buildings": [{"x": 0, "y": 0, "definition": "X", "rotation": 5}]}, fh)
        got = self._payload(mcp_server.call_tool("get_design", {"id": "broken"}))
        self.assertFalse(got["valid"])
        self.assertIn("rotation", "; ".join(got["issues"]))

    def test_export_design_writes_normalized_layout(self):
        buildings = [
            {"id": "b1", "definition": "BeltDefaultVariant", "x": 10, "y": 20, "z": 0, "rotation": 0, "island": "isl1"},
            {"id": "b2", "definition": "BeltDefaultVariant", "x": 11, "y": 20, "z": 0, "rotation": 1, "island": "isl1"},
        ]
        self._set_world(buildings)
        result = mcp_server.call_tool("export_design", {"id": "my-line", "island_id": "isl1", "tags": ["x"]})
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertEqual(payload["building_count"], 2)
        self.assertEqual(payload["anchor_world"], {"x": 10, "y": 20, "z": 0})
        loaded = mcp_server.designs.load_design(mcp_server.DESIGNS_DIR, "my-line")
        self.assertEqual(loaded["layout"]["buildings"], [
            {"x": 0, "y": 0, "z": 0, "rotation": 0, "definition": "BeltDefaultVariant"},
            {"x": 1, "y": 0, "z": 0, "rotation": 1, "definition": "BeltDefaultVariant"},
        ])
        self.assertEqual(loaded["meta"]["source"]["origin"], "exported_from_live")
        again = mcp_server.call_tool("export_design", {"id": "my-line", "island_id": "isl1"})
        self.assertTrue(again["isError"])
        self.assertEqual(self._payload(again)["error"]["code"], "EXISTS")

    def test_export_design_requires_area_and_buildings(self):
        self._set_world([])
        r1 = mcp_server.call_tool("export_design", {"id": "x"})
        self.assertEqual(self._payload(r1)["error"]["code"], "INVALID_ARGS")
        r2 = mcp_server.call_tool("export_design", {"id": "x", "island_id": "isl1"})
        self.assertEqual(self._payload(r2)["error"]["code"], "NOT_FOUND")

    def test_place_design_dry_run_apply_and_conflict(self):
        self._write_pair()
        self._set_world([])
        dry = mcp_server.call_tool("place_design", {"id": "pair", "x": 0, "y": 0})
        self.assertFalse(dry["isError"], dry)
        payload = self._payload(dry)
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["placement_ok"])
        self.assertEqual(payload["entity_count"], 2)
        self.assertEqual([(e["x"], e["y"], e["rotation"]) for e in payload["entities"]], [(0, 0, 0), (1, 0, 0)])
        self.assertEqual([c for c in STATE.calls if c["body"]["action"] == "place_buildings"], [])
        applied = mcp_server.call_tool("place_design", {"id": "pair", "x": 0, "y": 0, "dry_run": False})
        self.assertFalse(applied["isError"], applied)
        applied_payload = self._payload(applied)
        self.assertFalse(applied_payload["dry_run"])
        placed = [c for c in STATE.calls if c["body"]["action"] == "place_buildings"]
        self.assertEqual(len(placed), 1)
        self.assertEqual(len(placed[0]["body"]["params"]["items"]), 2)
        self.assertEqual(placed[0]["body"]["params"]["force"], True)
        STATE.overrides["island_tiles"] = {"ok": True, "result": {"layers": [{
            "layer": 0, "x0": 0, "y0": 0, "width": 6, "height": 4, "rows": ["..####"] + ["######"] * 3}]}}
        blocked = mcp_server.call_tool("place_design", {"id": "pair", "x": 0, "y": 0, "dry_run": False})
        self.assertTrue(blocked["isError"])
        blocked_payload = self._payload(blocked)
        self.assertEqual(blocked_payload["error"]["code"], "CONFLICT")
        self.assertEqual(blocked_payload["conflict_count"], 2)
        self.assertEqual(blocked_payload["conflicts"][0]["reason"], "not_buildable")
        self.assertEqual(len([c for c in STATE.calls if c["body"]["action"] == "place_buildings"]), 1)

    def test_place_design_rotation_and_missing_design(self):
        self._write_pair()
        self._set_world([])
        dry = self._payload(mcp_server.call_tool("place_design", {"id": "pair", "x": 2, "y": 1, "rotation": 1}))
        self.assertTrue(dry["placement_ok"])
        self.assertEqual([(e["x"], e["y"], e["rotation"]) for e in dry["entities"]], [(2, 1, 1), (2, 2, 1)])
        missing = mcp_server.call_tool("place_design", {"id": "nope", "x": 0, "y": 0})
        self.assertTrue(missing["isError"])
        self.assertEqual(self._payload(missing)["error"]["code"], "NOT_FOUND")
        bad_rot = mcp_server.call_tool("place_design", {"id": "pair", "x": 0, "y": 0, "rotation": 9})
        self.assertEqual(self._payload(bad_rot)["error"]["code"], "INVALID_ARGS")
        unknown = mcp_server.call_tool("place_design", {"id": "pair", "x": 0, "y": 0, "bogus": 1})
        self.assertEqual(self._payload(unknown)["error"]["code"], "INVALID_ARGS")

    # ---- parallel bus / merge / split planners ----------------------------

    _CASCADE_INFOS = {
        "BeltDefaultForwardInternalVariant": {"tiles": [{"x": 0, "y": 0}], "connectors": [
            {"x": 0, "y": 0, "direction": "W", "kind": "item_in"}, {"x": 0, "y": 0, "direction": "E", "kind": "item_out"}]},
        "BeltDefaultLeftInternalVariantMirrored": {"tiles": [{"x": 0, "y": 0}], "connectors": [
            {"x": 0, "y": 0, "direction": "W", "kind": "item_in"}, {"x": 0, "y": 0, "direction": "S", "kind": "item_out"}]},
        "Merger2To1LInternalVariant": {"tiles": [{"x": 0, "y": 0}], "connectors": [
            {"x": 0, "y": 0, "direction": "W", "kind": "item_in"}, {"x": 0, "y": 0, "direction": "N", "kind": "item_in"},
            {"x": 0, "y": 0, "direction": "E", "kind": "item_out"}]},
        "Splitter1To2LInternalVariant": {"tiles": [{"x": 0, "y": 0}], "connectors": [
            {"x": 0, "y": 0, "direction": "W", "kind": "item_in"}, {"x": 0, "y": 0, "direction": "E", "kind": "item_out"},
            {"x": 0, "y": 0, "direction": "N", "kind": "item_out"}]},
    }

    def test_offset_polyline_shifts_corners_per_side(self):
        pts = [{"x": 0, "y": 0}, {"x": 6, "y": 0}, {"x": 6, "y": 4}]
        self.assertEqual(mcp_server.offset_polyline(pts, 1), [(0, -1), (7, -1), (7, 4)])
        self.assertEqual(mcp_server.offset_polyline(pts, -1), [(0, 1), (5, 1), (5, 4)])
        with self.assertRaises(ValueError):
            mcp_server.offset_polyline([{"x": 0, "y": 0}, {"x": 5, "y": 0}, {"x": 5, "y": -1}], 2)

    def test_plan_bus_builds_parallel_lanes_with_corners(self):
        result = mcp_server.call_tool("plan_bus", {"kind": "belt", "lanes": 3, "points": [{"x": 0, "y": 0}, {"x": 6, "y": 0}, {"x": 6, "y": 4}], "side": "left", "spacing": 1, "check": False})
        payload = self._payload(result)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual([l["offset"] for l in payload["lane_summary"]], [0, 1, 2])
        self.assertEqual([l["path_length"] for l in payload["lane_summary"]], [11, 13, 15])
        self.assertEqual(payload["item_count"], 39)
        self.assertEqual(payload["bounds"], {"min_x": 0, "min_y": -2, "max_x": 8, "max_y": 4})
        by = {(i["x"], i["y"]): i for i in payload["items"]}
        # lane 0 turns E->S at (6,0) with the mirrored-left corner; lane 0 straight tiles at y=0
        self.assertEqual((by[(6, 0)]["definition"], by[(6, 0)]["rotation"]), ("BeltDefaultLeftInternalVariantMirrored", 0))
        self.assertEqual(sorted(y for (x, y) in by if x == 0), [-2, -1, 0])
        # outer lanes extend further on the turn: lane 1 turns at (7,-1), lane 2 at (8,-2)
        self.assertEqual(sorted(y for (x, y) in by if x == 8), [-2, -1, 0, 1, 2, 3, 4])
        self.assertEqual((by[(7, -1)]["definition"], by[(7, -1)]["rotation"]), ("BeltDefaultLeftInternalVariantMirrored", 0))
        no_place = [c for c in STATE.calls if c["body"]["action"] == "place_buildings"]
        self.assertEqual(no_place, [])
        bad = mcp_server.call_tool("plan_bus", {"kind": "belt", "lanes": 0, "points": [{"x": 0, "y": 0}, {"x": 1, "y": 0}]})
        self.assertEqual(self._payload(bad)["error"]["code"], "INVALID_ARGS")
        collapsed = mcp_server.call_tool("plan_bus", {"kind": "belt", "lanes": 2, "points": [{"x": 0, "y": 0}, {"x": 5, "y": 0}, {"x": 5, "y": -1}], "search": 0, "check": False})
        self.assertTrue(collapsed["isError"])
        self.assertEqual(self._payload(collapsed)["error"]["code"], "INVALID_ARGS")

    def test_plan_bus_auto_shifts_to_conflict_free_candidate(self):
        self._set_world([], terrain_rows=("....", "####", "####", "####"))
        result = mcp_server.call_tool("plan_bus", {"kind": "belt", "lanes": 2, "points": [{"x": 0, "y": 0}, {"x": 3, "y": 0}], "side": "left"})
        payload = self._payload(result)
        self.assertTrue(payload["ok"], payload)
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["shift_used"], -2)
        self.assertEqual(payload["candidates_tried"], [
            {"shift": 0, "conflict_count": 8}, {"shift": 1, "conflict_count": 8}, {"shift": -1, "conflict_count": 4},
            {"shift": 2, "conflict_count": 8}, {"shift": -2, "conflict_count": 0}])
        self.assertEqual(sorted({i["y"] for i in payload["items"]}), [1, 2])
        self.assertEqual(payload["item_count"], 8)

    def test_plan_bus_blocked_placement_is_rejected_without_placing(self):
        self._set_world([], terrain_rows=("####",))
        result = mcp_server.call_tool("plan_bus", {"kind": "belt", "lanes": 2, "points": [{"x": 0, "y": 0}, {"x": 3, "y": 0}], "search": 0, "dry_run": False})
        self.assertTrue(result["isError"])
        payload = self._payload(result)
        self.assertEqual(payload["error"]["code"], "CONFLICT")
        self.assertEqual([c for c in STATE.calls if c["body"]["action"] == "place_buildings"], [])

    def test_plan_merge_split_networks_are_fully_connected(self):
        for mode in ("merge", "split"):
            for direction in ("E", "S", "W", "N"):
                plan = mcp_server.plan_merge_split(mode, 4, 0, 0, 0, direction)
                entities = [dict(it, id=str(i)) for i, it in enumerate(plan["items"])]
                audit = mcp_server.world_view.analyze_connections(entities, self._CASCADE_INFOS)
                bad = [u for u in audit["unmatched"] if u["reason"] != "empty_tile"]
                self.assertEqual(bad, [], (mode, direction))
        merge = mcp_server.plan_merge_split("merge", 4, 0, 0)
        self.assertEqual(len(merge["items"]), 14)
        self.assertEqual(len(merge["ports"]["lanes_enter"]), 4)
        self.assertEqual(merge["ports"]["exit"], {"x": 5, "y": 3, "direction": "E"})
        split = mcp_server.plan_merge_split("split", 4, 0, 0)
        self.assertEqual(len(split["items"]), 18)
        self.assertEqual(split["ports"]["entry"], {"x": -1, "y": 3, "direction": "E"})
        self.assertEqual([e["x"] for e in split["ports"]["lanes_exit"]], [6, 6, 6, 6])

    def test_plan_merge_tool_maps_and_validates(self):
        result = mcp_server.call_tool("plan_merge", {"lanes": 3, "x": 2, "y": 1, "check": False})
        payload = self._payload(result)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["item_count"], 7)
        self.assertEqual(payload["anchor"], {"x": 2, "y": 1, "z": 0})
        bad = mcp_server.call_tool("plan_split", {"lanes": 1, "x": 0, "y": 0, "check": False})
        self.assertEqual(self._payload(bad)["error"]["code"], "INVALID_ARGS")
        unknown = mcp_server.call_tool("plan_merge", {"lanes": 2, "x": 0, "y": 0, "bogus": 1})
        self.assertEqual(self._payload(unknown)["error"]["code"], "INVALID_ARGS")

    def test_plan_parallel_line_end_to_end_connected_all_directions(self):
        for direction in ("E", "S", "W", "N"):
            for lanes in (2, 4):
                plan = mcp_server.plan_parallel_line(lanes, 0, 0, 3, 0, direction)
                entities = [dict(it, id=str(i)) for i, it in enumerate(plan["items"])]
                audit = mcp_server.world_view.analyze_connections(entities, self._CASCADE_INFOS)
                bad = [u for u in audit["unmatched"] if u["reason"] != "empty_tile"]
                self.assertEqual(bad, [], (direction, lanes))
                self.assertEqual(audit["unmatched_count"], 2)  # exactly entry + exit stay open
                self.assertEqual(plan["entry"]["direction"], direction)
                self.assertEqual(plan["exit"]["direction"], direction)
        e2 = mcp_server.plan_parallel_line(2, 0, 0, 3, 0, "E")
        self.assertEqual(len(e2["items"]), 12)
        self.assertEqual(e2["entry"], {"x": -1, "y": 1, "direction": "E"})
        self.assertEqual(e2["exit"], {"x": 6, "y": 1, "direction": "E"})
        big = mcp_server.plan_parallel_line(8, 0, 0, 3, 0, "E")
        self.assertEqual(len(big["items"]), 156)

    def test_demand_driven_lane_count(self):
        p = self._payload(mcp_server.call_tool("plan_bus", {"kind": "belt", "demand": 25, "lane_rate": 5, "points": [{"x": 0, "y": 0}, {"x": 4, "y": 0}], "check": False}))
        self.assertEqual(p["lanes"], 5)
        self.assertEqual(p["item_count"], 25)
        p2 = self._payload(mcp_server.call_tool("plan_parallel_line", {"demand": 30, "lane_rate": 7.5, "x": 0, "y": 0, "check": False}))
        self.assertEqual(p2["lanes"], 4)
        self.assertEqual(p2["item_count"], 48)
        bad = mcp_server.call_tool("plan_bus", {"kind": "belt", "points": [{"x": 0, "y": 0}, {"x": 4, "y": 0}], "check": False})
        self.assertEqual(self._payload(bad)["error"]["code"], "INVALID_ARGS")
        bad2 = mcp_server.call_tool("plan_parallel_line", {"x": 0, "y": 0})
        self.assertEqual(self._payload(bad2)["error"]["code"], "INVALID_ARGS")

    def test_plan_parallel_line_auto_shift_on_conflict(self):
        # row 0 is non-buildable, rows 1..5 are buildable: a 2-lane line anchored at y=0 clashes on row 0 and shifts to row 1
        self._set_world([], terrain_rows=("......",) + ("######",) * 5)
        res = self._payload(mcp_server.call_tool("plan_parallel_line", {"lanes": 2, "x": 1, "y": 0, "bus_length": 2, "direction": "E"}))
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["valid"])
        self.assertEqual(res["shift_used"], 1)
        self.assertEqual(res["candidates_tried"][0], {"shift": 0, "conflict_count": 5})
        self.assertEqual(res["candidates_tried"][-1], {"shift": 1, "conflict_count": 0})

    def test_measure_throughput_modes_and_validation(self):
        STATE.overrides["get_goals"] = {"ok": True, "result": {"hub_stored": [{"shape": "CrCr----", "amount": 10}]}}
        p = self._payload(mcp_server.call_tool("measure_throughput", {"seconds": 0.01}))
        self.assertTrue(p["ok"])
        self.assertEqual(p["mode"], "hub")
        self.assertEqual(p["before"], {"CrCr----": 10})
        self.assertIn("rates_per_sec", p)
        STATE.overrides["flow_probe"] = {"ok": True, "result": {"item_counts": {"CrCuCuCu": 7}, "fluids": []}}
        t = self._payload(mcp_server.call_tool("measure_throughput", {"seconds": 0.01, "x": 3, "y": 4}))
        self.assertEqual((t["mode"], t["before"], t["total_per_sec"]), ("tile", {"CrCuCuCu": 7}, 0.0))
        c = self._payload(mcp_server.call_tool("measure_throughput", {"seconds": 0.01, "chunk_x": 1, "chunk_y": 10}))
        self.assertEqual(c["mode"], "chunk")
        self.assertIn("fluid_before", c)
        bad = mcp_server.call_tool("measure_throughput", {"seconds": 0})
        self.assertEqual(self._payload(bad)["error"]["code"], "INVALID_ARGS")
        half = mcp_server.call_tool("measure_throughput", {"x": 3})
        self.assertEqual(self._payload(half)["error"]["code"], "INVALID_ARGS")


if __name__ == "__main__":
    unittest.main()
