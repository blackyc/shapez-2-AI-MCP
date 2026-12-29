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
from tools import audit_game_tools  # noqa: E402


class _BridgeState:
    def __init__(self):
        self.calls = []
        self.overrides = {}
        self.infos = {}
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
        if action == "building_info":
            definition = (body.get("params") or {}).get("definition")
            if definition in STATE.infos:
                self._send({"ok": True, "result": STATE.infos[definition]})
                return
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
        STATE.infos.clear()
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
        self.assertEqual(resp["result"]["serverInfo"]["version"], mcp_server.RELEASE_VERSION)
        self.assertEqual(resp["result"]["serverInfo"]["implementationVersion"], mcp_server.SERVER_VERSION)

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
            "plan_overpass",
            "plan_line_array",
            "adjust_lines",
            "cleanup_orphans",
            "measure_throughput",
            "set_acceleration",
            "audit_game_tools",
            "find_game_tools",
            "query_shape_recipe",
            "plan_shape_recipe",
            "plan_goal_recipes",
            "plan_machine_connection",
            "plan_extractor_connection",
            "plan_cutter",
            "inspect_display",
            "inspect_controlled_signal_receiver",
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

    def _set_world(self, buildings, terrain_rows=("######",) * 4, islands=None, x0=0, y0=0, layer_rows=None, infos=None):
        width = len(terrain_rows[0])
        height = len(terrain_rows)
        if islands is None:
            islands = [{"id": "isl1", "bounds": {
                "min_tile_x": x0, "min_tile_y": y0,
                "max_tile_x": x0 + width - 1, "max_tile_y": y0 + height - 1}}]
        layers = [{"layer": 0, "x0": x0, "y0": y0, "width": width, "height": height, "rows": list(terrain_rows)}]
        for layer, rows in sorted((layer_rows or {}).items()):
            layers.append({"layer": layer, "x0": x0, "y0": y0, "width": len(rows[0]), "height": len(rows), "rows": list(rows)})
        STATE.overrides["state"] = {"ok": True, "result": {
            "in_game": True, "game_version": "1.3.0", "islands": islands, "buildings": buildings}}
        STATE.overrides["island_tiles"] = {"ok": True, "result": {"layers": layers}}
        STATE.overrides["building_info"] = {"ok": True, "result": self.BELT_INFO}
        if infos:
            STATE.infos.update(infos)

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

    def test_check_connections_reports_orphan_heads_and_tails(self):
        buildings = [
            {"id": "b1", "definition": "BeltDefaultVariant", "x": 0, "y": 0, "z": 0, "rotation": 0},
            {"id": "b2", "definition": "BeltDefaultVariant", "x": 1, "y": 0, "z": 0, "rotation": 0},
            {"id": "b3", "definition": "BeltDefaultVariant", "x": 5, "y": 0, "z": 0, "rotation": 0},
        ]
        self._set_world(buildings)
        payload = self._payload(mcp_server.call_tool("check_connections", {"x0": 0, "y0": 0, "x1": 1, "y1": 0}))
        self.assertEqual(payload["orphan_count"], 2)
        self.assertEqual(payload["orphan_roles"], {"head": 1, "tail": 1, "junction": 0})
        self.assertFalse(payload["orphan_free"])
        self.assertEqual([(e["id"], e["role"], e["reason"]) for e in payload["orphan_endpoints"]],
                         [("b1", "head", "empty_tile"), ("b2", "tail", "empty_tile")])
        whole = self._payload(mcp_server.call_tool("check_connections", {"x0": 0, "y0": 0, "x1": 5, "y1": 0}))
        self.assertEqual(whole["orphan_count"], 4)
        self.assertEqual(whole["orphan_building_count"], 3)
        pipe = mcp_server.world_view.analyze_orphans(
            [{"id": "p1", "definition": "PipeForwardInternalVariant", "x": 0, "y": 0, "z": 0, "rotation": 0}], self._OVERPASS_INFOS)
        self.assertEqual(pipe["orphan_count"], 2)
        self.assertEqual(pipe["orphan_roles"], {"head": 0, "tail": 0, "junction": 2})
        self.assertEqual(pipe["orphan_endpoints"][0]["role"], "junction")

    def test_build_path_reports_and_blocks_orphaned_route(self):
        self._set_world([], terrain_rows=("####",) * 4, infos=self._CASCADE_INFOS)
        STATE.overrides["place_buildings"] = {"ok": True, "result": {"succeeded": 2, "failed": 0, "results": []}}
        plan = self._payload(mcp_server.call_tool("build_path", {"points": [{"x": 0, "y": 0}, {"x": 1, "y": 0}]}))
        self.assertEqual(plan["orphan_count"], 2)
        self.assertEqual(plan["orphan_roles"], {"head": 1, "tail": 1, "junction": 0})
        refused = mcp_server.call_tool("build_path", {"points": [{"x": 0, "y": 0}, {"x": 1, "y": 0}], "dry_run": False})
        self.assertTrue(refused["isError"])
        self.assertEqual(self._payload(refused)["error"]["code"], "ORPHANED_ROUTE")
        self.assertEqual([c for c in STATE.calls if c["body"]["action"] == "place_buildings"], [])
        allowed = mcp_server.call_tool("build_path", {"points": [{"x": 0, "y": 0}, {"x": 1, "y": 0}], "dry_run": False, "allow_open_ends": True})
        self.assertFalse(allowed["isError"])
        self.assertEqual(self._payload(allowed)["succeeded"], 2)

    def test_build_path_connected_between_machines_has_no_orphan(self):
        existing = [
            {"id": "feeder", "definition": "BeltDefaultForwardInternalVariant", "x": -1, "y": 0, "z": 0, "rotation": 0},
            {"id": "sink", "definition": "BeltDefaultForwardInternalVariant", "x": 2, "y": 0, "z": 0, "rotation": 0},
        ]
        self._set_world(existing, terrain_rows=("####", "####"), infos=self._CASCADE_INFOS)
        STATE.overrides["place_buildings"] = {"ok": True, "result": {"succeeded": 2, "failed": 0, "results": []}}
        result = mcp_server.call_tool("build_path", {"points": [{"x": 0, "y": 0}, {"x": 1, "y": 0}], "dry_run": False})
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertEqual(payload["orphan_count"], 0)
        self.assertTrue(payload["orphan_free"])
        self.assertEqual(payload["succeeded"], 2)

    def test_build_path_refuses_to_block_another_buildings_exit(self):
        existing = [{"id": "m1", "definition": "BeltDefaultForwardInternalVariant", "x": 0, "y": 1, "z": 0, "rotation": 0}]
        self._set_world(existing, terrain_rows=("####",) * 4, infos=self._CASCADE_INFOS)
        STATE.overrides["place_buildings"] = {"ok": True, "result": {"succeeded": 3, "failed": 0, "results": []}}
        args = {"points": [{"x": 1, "y": 0}, {"x": 1, "y": 2}]}
        plan = self._payload(mcp_server.call_tool("build_path", args))
        self.assertEqual(plan["exit_conflict_count"], 1)
        self.assertEqual(plan["exit_conflicts"][0]["reason"], "blocks_exit")
        self.assertEqual(plan["exit_conflicts"][0]["at"], [1, 1, 0])
        self.assertEqual(plan["exit_conflicts"][0]["blocked_source"]["id"], "m1")
        refused = mcp_server.call_tool("build_path", dict(args, dry_run=False))
        self.assertTrue(refused["isError"])
        self.assertEqual(self._payload(refused)["error"]["code"], "EXIT_BLOCKED")
        self.assertEqual([c for c in STATE.calls if c["body"]["action"] == "place_buildings"], [])
        still_refused = mcp_server.call_tool("build_path", dict(args, dry_run=False, allow_open_ends=True))
        self.assertEqual(self._payload(still_refused)["error"]["code"], "EXIT_BLOCKED")

    def test_plan_bus_auto_shift_avoids_other_buildings_exit(self):
        rows = [list("######") for _ in range(4)]
        rows[0][2] = "B"
        existing = [{"id": "m1", "definition": "BeltDefaultForwardInternalVariant", "x": 2, "y": 0, "z": 0, "rotation": 1}]
        self._set_world(existing, terrain_rows=tuple("".join(r) for r in rows), infos=self._CASCADE_INFOS)
        res = self._payload(mcp_server.call_tool("plan_bus", {"lanes": 1, "points": [{"x": 1, "y": 1}, {"x": 4, "y": 1}], "search": 2}))
        self.assertTrue(res["valid"], res)
        self.assertEqual(res["shift_used"], -1)
        self.assertEqual(res["conflict_count"], 0)
        self.assertGreaterEqual(res["candidates_tried"][0]["conflict_count"], 1)
        rerouted = res["items"]
        self.assertNotIn((2, 1, 0), [(b["x"], b["y"], b.get("z", 0)) for b in rerouted])
        layout = mcp_server.world_view._index_world(existing + rerouted, self._CASCADE_INFOS)
        pairs = mcp_server.world_view._match_connectors(layout["connectors"], layout["by_pos"])
        source_out = next(c for c in layout["connectors"] if c["building"] == "m1" and c["flow"] == "out")
        self.assertNotIn(mcp_server.world_view._connector_key(source_out), pairs)
        self.assertEqual(mcp_server.world_view.exit_block_conflicts(existing, rerouted, self._CASCADE_INFOS)["conflict_count"], 0)
        self.assertTrue(any(c.get("reason") == "blocks_exit" for c in mcp_server._preflight_entities(mcp_server.plan_bus("belt", 1, [{"x": 1, "y": 1}, {"x": 4, "y": 1}], shift=0)["items"])[0]["conflicts"]))

    def test_plan_parallel_line_reports_open_entry_and_exit_as_or_orphans(self):
        self._set_world([], terrain_rows=("########",) * 8, infos=self._CASCADE_INFOS)
        payload = self._payload(mcp_server.call_tool("plan_parallel_line", {"lanes": 2, "x": 1, "y": 1, "bus_length": 2, "direction": "E"}))
        self.assertTrue(payload["valid"], payload)
        self.assertEqual(payload["conflict_count"], 0)
        self.assertEqual(payload["orphan_count"], 2)
        self.assertEqual(payload["orphan_roles"], {"head": 1, "tail": 1, "junction": 0})
        self.assertEqual({e["role"] for e in payload["orphan_endpoints"]}, {"head", "tail"})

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

    # ---- layered z-overpass planner ----------------------------------------

    _OVERPASS_INFOS = {
        "BeltDefaultForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in"},
            {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out"}]},
        "Lift1UpForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}, {"x": 0, "y": 0, "z": 1}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in"},
            {"x": 0, "y": 0, "z": 1, "direction": "East", "kind": "item_out"}]},
        "Lift1DownForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": -1}, {"x": 0, "y": 0, "z": 0}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in"},
            {"x": 0, "y": 0, "z": -1, "direction": "East", "kind": "item_out"}]},
        "PipeForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "fluid_junction"},
            {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "fluid_junction"}]},
        "PipeUpForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}, {"x": 0, "y": 0, "z": 1}], "connectors": [
            {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "fluid_junction"},
            {"x": 0, "y": 0, "z": 1, "direction": "East", "kind": "fluid_junction"}]},
    }

    def test_plan_overpass_belt_layout_and_ports(self):
        plan = mcp_server.plan_overpass("belt", 2, 5, 3, "E", span=2, z=0, spacing=2, side="left")
        self.assertEqual(plan["top_z"], 1)
        self.assertEqual(len(plan["items"]), 8)
        self.assertEqual(plan["bounds"], {"min_x": 4, "min_y": 1, "max_x": 7, "max_y": 3})
        self.assertEqual(plan["entry"], {"x": 3, "y": 3, "z": 0, "direction": "E"})
        self.assertEqual(plan["exit"], {"x": 8, "y": 3, "z": 0, "direction": "E"})
        self.assertEqual([p["anchor"] for p in plan["lane_ports"]], [{"x": 5, "y": 3, "z": 0}, {"x": 5, "y": 1, "z": 0}])
        self.assertEqual(plan["lane_ports"][1]["entry"], {"x": 3, "y": 1, "z": 0, "direction": "E"})
        self.assertEqual(plan["lane_ports"][1]["exit"], {"x": 8, "y": 1, "z": 0, "direction": "E"})
        by = {(i["x"], i["y"], i["z"]): (i["definition"], i["rotation"]) for i in plan["items"]}
        self.assertEqual(by[(4, 3, 0)], ("Lift1UpForwardInternalVariant", 0))
        self.assertEqual(by[(5, 3, 1)], ("BeltDefaultForwardInternalVariant", 0))
        self.assertEqual(by[(6, 3, 1)], ("BeltDefaultForwardInternalVariant", 0))
        self.assertEqual(by[(7, 3, 1)], ("Lift1DownForwardInternalVariant", 0))
        self.assertEqual(by[(4, 1, 0)], ("Lift1UpForwardInternalVariant", 0))
        self.assertEqual(by[(7, 1, 1)], ("Lift1DownForwardInternalVariant", 0))
        # the deck tiles on base z (5,y,0)/(6,y,0) are deliberately not occupied by generated items
        self.assertFalse(any(z == 0 and 5 <= x <= 6 for (x, y, z) in by))

    def test_plan_overpass_pipe_down_lift_uses_base_layer_and_half_turn(self):
        plan = mcp_server.plan_overpass("pipe", 1, 4, 2, "S", span=2, z=0)
        self.assertEqual([(i["x"], i["y"], i["z"], i["definition"], i["rotation"]) for i in plan["items"]], [
            (4, 1, 0, "PipeUpForwardInternalVariant", 1),
            (4, 2, 1, "PipeForwardInternalVariant", 1),
            (4, 3, 1, "PipeForwardInternalVariant", 1),
            (4, 4, 0, "PipeUpForwardInternalVariant", 3),
        ])
        self.assertEqual(plan["entry"], {"x": 4, "y": 0, "z": 0, "direction": "S"})
        self.assertEqual(plan["exit"], {"x": 4, "y": 5, "z": 0, "direction": "S"})
        self.assertEqual(plan["top_z"], 1)

    def test_plan_overpass_fully_connected_all_directions_and_kinds(self):
        for kind in ("belt", "pipe"):
            for direction in ("E", "S", "W", "N"):
                plan = mcp_server.plan_overpass(kind, 3, 0, 0, direction, span=2, z=0, spacing=1, side="left")
                entities = [dict(it, id=str(i)) for i, it in enumerate(plan["items"])]
                audit = mcp_server.world_view.analyze_connections(entities, self._OVERPASS_INFOS)
                bad = [u for u in audit["unmatched"] if u["reason"] != "empty_tile"]
                self.assertEqual(bad, [], (kind, direction, audit["unmatched"]))
                self.assertEqual(audit["unmatched_count"], 6, (kind, direction))  # 2 open ports per lane

    def test_plan_overpass_tool_preflights_both_layers_and_allows_base_obstacle_under_deck(self):
        rows = tuple("#" * 12 for _ in range(8))
        # a north-south belt line on the ground crosses all three lanes exactly under the z+1 deck
        obstacles = [{"id": "cross%d" % y, "definition": "BeltDefaultForwardInternalVariant", "x": 3, "y": y, "z": 0, "rotation": 1}
                     for y in (0, 1, 2)]
        ground = [list(row) for row in rows]
        for y in (0, 1, 2):
            ground[y][3] = "B"  # island_tiles reports existing buildings as occupied
        self._set_world(obstacles, terrain_rows=tuple("".join(row) for row in ground), x0=0, y0=0, layer_rows={1: rows}, infos=self._OVERPASS_INFOS)
        result = mcp_server.call_tool("plan_overpass", {"kind": "belt", "lanes": 3, "span": 1, "x": 3, "y": 2, "direction": "E", "dry_run": False})
        payload = self._payload(result)
        self.assertFalse(result["isError"], payload)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["conflict_count"], 0)
        self.assertEqual(payload["top_z"], 1)
        self.assertEqual(payload["item_count"], 9)
        self.assertEqual(payload["entry"], {"x": 1, "y": 2, "z": 0, "direction": "E"})
        self.assertEqual(payload["exit"], {"x": 5, "y": 2, "z": 0, "direction": "E"})
        self.assertEqual(len(payload["lane_ports"]), 3)
        tile_calls = [c["body"]["params"] for c in STATE.calls if c["body"]["action"] == "island_tiles"]
        self.assertEqual(tile_calls[-1], {"island_id": "isl1", "layers": [0, 1]})
        placed = [c["body"]["params"] for c in STATE.calls if c["body"]["action"] == "place_buildings"]
        self.assertEqual(len(placed), 1)
        self.assertEqual(len(placed[0]["items"]), 9)
        self.assertEqual(sorted((i["x"], i["y"], i["z"], i["rotation"]) for i in placed[0]["items"] if i["definition"].startswith("BeltDefault")),
                         [(3, 0, 1, 0), (3, 1, 1, 0), (3, 2, 1, 0)])
        self.assertEqual(sorted((i["x"], i["y"], i["z"], i["rotation"]) for i in placed[0]["items"] if i["definition"].startswith("Lift1")),
                         [(2, 0, 0, 0), (2, 1, 0, 0), (2, 2, 0, 0), (4, 0, 1, 0), (4, 1, 1, 0), (4, 2, 1, 0)])

    def test_plan_overpass_preflight_rejects_top_layer_obstacle_without_placing(self):
        rows = tuple("######" for _ in range(5))
        blocker = [{"id": "b1", "definition": "BeltDefaultForwardInternalVariant", "x": 3, "y": 2, "z": 1, "rotation": 0}]
        top = [list(row) for row in rows]
        top[2][3] = "B"
        self._set_world(blocker, terrain_rows=rows, x0=0, y0=0, layer_rows={1: tuple("".join(row) for row in top)}, infos=self._OVERPASS_INFOS)
        result = mcp_server.call_tool("plan_overpass", {"x": 3, "y": 2, "span": 1, "dry_run": False})
        self.assertTrue(result["isError"])
        payload = self._payload(result)
        self.assertEqual(payload["error"]["code"], "CONFLICT")
        self.assertFalse(payload["valid"])
        self.assertGreaterEqual(payload["conflict_count"], 1)
        self.assertEqual([c for c in STATE.calls if c["body"]["action"] == "place_buildings"], [])

    def test_plan_overpass_tool_defaults_and_validation(self):
        result = mcp_server.call_tool("plan_overpass", {"x": 0, "y": 0, "check": False})
        payload = self._payload(result)
        self.assertFalse(result["isError"], payload)
        self.assertEqual((payload["kind"], payload["lanes"], payload["span"], payload["top_z"], payload["item_count"]), ("belt", 1, 1, 1, 3))
        self.assertTrue(payload["dry_run"])
        self.assertEqual([c for c in STATE.calls if c["body"]["action"] in ("state", "place_buildings", "island_tiles")], [])
        bad_inputs = [
            {}, {"x": 0, "y": 0, "kind": "train"}, {"x": 0, "y": 0, "lanes": 17}, {"x": 0, "y": 0, "lanes": 0},
            {"x": 0, "y": 0, "span": 0}, {"x": 0, "y": 0, "span": 65}, {"x": 0, "y": 0, "spacing": 0},
            {"x": 0, "y": 0, "direction": "Up"}, {"x": 0, "y": 0, "side": "middle"}, {"x": 0, "y": 0, "z": -1},
            {"x": 0, "y": 0, "bogus": 1}, {"x": 0, "y": 0, "lanes": True},
        ]
        for args in bad_inputs:
            res = mcp_server.call_tool("plan_overpass", args)
            self.assertTrue(res["isError"], args)
            self.assertEqual(self._payload(res)["error"]["code"], "INVALID_ARGS", args)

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


    def test_audit_game_tools_reads_snapshot_without_bridge(self):
        result = mcp_server.call_tool("audit_game_tools", {})
        self.assertFalse(result["isError"], result)
        payload = self._payload(result)
        self.assertEqual(payload["server_version"], mcp_server.SERVER_VERSION)
        self.assertEqual(payload["release_version"], mcp_server.RELEASE_VERSION)
        self.assertEqual(payload["summary"]["whitebox_tool_simulations"], 77)
        self.assertEqual(payload["summary"]["runtime_definitions"], 131)
        self.assertEqual(payload["summary"]["mcp_tools"], len(mcp_server.TOOLS))
        self.assertEqual(payload["summary"]["families"], 8)
        self.assertEqual(payload["summary"]["unclassified_runtime"], 0)
        self.assertIn("build_path", payload["coverage"]["belts_transport"]["mcp_tools"])
        self.assertEqual(payload["coverage"]["belts_transport"]["coverage_level"], "dedicated_geometry_planners+generic")
        self.assertEqual(payload["coverage"]["signals_logic"]["coverage_level"], "dedicated_recipe_route_or_readback+generic")
        self.assertNotIn("signals_logic", payload["gaps"]["generic_only_families"])
        self.assertIn("sandbox_sources", payload["gaps"]["generic_only_families"])
        self.assertTrue(any("只读" in note for note in payload["coverage"]["signals_logic"]["gaps"]))
        self.assertEqual(len(payload["gaps"]["configurable_definitions_without_typed_config_tool"]), 10)
        self.assertEqual(STATE.calls, [])
        filtered = self._payload(mcp_server.call_tool("audit_game_tools", {"family": "belts_transport", "include_types": True, "include_definitions": True}))
        self.assertEqual(list(filtered["coverage"]), ["belts_transport"])
        self.assertEqual(len(filtered["tool_simulations"]), 24)
        self.assertTrue(all(t["family"] == "belts_transport" for t in filtered["tool_simulations"]))
        self.assertIn("BeltReaderDefaultInternalVariant", filtered["coverage"]["belts_transport"]["runtime_definitions"])
        bad = mcp_server.call_tool("audit_game_tools", {"family": "not_a_family"})
        self.assertTrue(bad["isError"])
        self.assertEqual(self._payload(bad)["error"]["code"], "INVALID_ARGS")
        missing = mcp_server.call_tool("audit_game_tools", {"refresh": True, "source_root": os.path.join(self._tmp_designs, "absent")})
        self.assertEqual(self._payload(missing)["error"]["code"], "WHITEBOX_UNAVAILABLE")

    def test_audit_game_tools_scans_whitebox_and_reports_generic_only_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "Scripts", "Game.Content")
            os.makedirs(src)
            with open(os.path.join(src, "FixtureTools.cs"), "w", encoding="utf-8") as fh:
                fh.write("class PainterSimulation : Simulation<PainterState> { }\nclass LogicGateAndSimulation : Simulation<State> { }\nclass PainterPredictionSimulation : Simulation<State> { }\nclass ConnectableFixtureSimulation : Simulation<State> { }\n")
            catalog = {"schema": "shapez2-catalog/v1", "groups": [
                {"group": "PainterDefaultVariant", "player_buildable": True, "definitions": [{"id": "PainterDefaultInternalVariant", "configurable": False}]},
                {"group": "LogicGateAndVariant", "player_buildable": True, "definitions": [{"id": "LogicGateAndInternalVariant", "configurable": True}]},
                {"group": "BeltDefaultVariant", "player_buildable": True, "definitions": [{"id": "BeltDefaultForwardInternalVariant", "configurable": False}]},
            ]}
            report = audit_game_tools.build_report(tmp, catalog, ["build_path", "place_buildings"], "test", "2026-01-01T00:00:00+00:00")
        self.assertEqual(sorted(t["name"] for t in report["whitebox"]["tool_simulations"]), ["LogicGateAndSimulation", "PainterSimulation"])
        self.assertEqual(report["summary"]["runtime_definitions"], 3)
        self.assertEqual(report["coverage"]["shape_processing"]["whitebox_types"], 1)
        self.assertEqual(report["coverage"]["shape_processing"]["runtime_definition_count"], 1)
        self.assertEqual(report["coverage"]["shape_processing"]["coverage_level"], "generic_only")
        self.assertTrue(report["coverage"]["shape_processing"]["gaps"])
        self.assertEqual(report["coverage"]["signals_logic"]["runtime_definitions"], ["LogicGateAndInternalVariant"])
        self.assertEqual(report["gaps"]["configurable_definitions_without_typed_config_tool"], ["LogicGateAndInternalVariant"])
        rec = next(t for t in report["whitebox"]["tool_simulations"] if t["name"] == "PainterSimulation")
        self.assertEqual((rec["source"], rec["line"]), ("Game.Content/FixtureTools.cs", 1))
        md = audit_game_tools.render_markdown(report)
        self.assertIn("PainterSimulation", md)
        self.assertIn("generic_only", md)

    def test_find_game_tools_catalog_distinguishes_dedicated_and_generic(self):
        out = mcp_server.call_tool("find_game_tools", {"group": "CutterDefaultVariant"})
        self.assertFalse(out["isError"])
        payload = json.loads(out["content"][0]["text"])
        self.assertEqual(payload["matched"], 1)
        entry = payload["tools"][0]
        self.assertEqual(entry["label"], "完整切割器")
        self.assertEqual(entry["mcp_support"]["level"], "dedicated_cutter_route_and_shape_oracle")
        self.assertTrue(entry["requested_dedicated"])
        self.assertIn("plan_cutter", entry["mcp_support"]["tools"])
        self.assertIn("mixed_feed_quadrants_not_solver_inputs", entry["mcp_support"]["blockers"])
        self.assertIn("recipe_steps_do_not_route_full_factory", entry["mcp_support"]["blockers"])
        self.assertNotIn("live", entry)
        self.assertFalse(any(c["body"].get("action") == "tool_availability" for c in STATE.calls))
        with open(mcp_server.os.path.join(mcp_server.os.path.dirname(mcp_server.__file__), "knowledge", "capabilities", "game_tools.json"), encoding="utf-8") as fh:
            snap = json.load(fh)
        self.assertEqual(snap["summary"]["groups"], 67)
        self.assertEqual(snap["summary"]["definitions"], 131)
        self.assertEqual(snap["summary"]["families"], 6)
        self.assertEqual(snap["summary"]["requested_dedicated_groups"], 6)
        self.assertTrue(all(e["family"] != "other" for e in snap["tools"]))

    def test_find_game_tools_query_family_and_live_unlock_overlay(self):
        out = mcp_server.call_tool("find_game_tools", {"query": "stacker"})
        self.assertFalse(out["isError"])
        names = [e["group"] for e in json.loads(out["content"][0]["text"])["tools"]]
        self.assertIn("StackerDefaultVariant", names)
        self.assertIn("StackerStraightVariant", names)
        STATE.overrides["tool_availability"] = {"ok": True, "result": {"groups": [{"group": "BeltDefaultVariant", "available": True}, {"group": "StackerDefaultVariant", "available": False}], "total": 2, "available_count": 1, "rule": "test-game-rule"}}
        out = mcp_server.call_tool("find_game_tools", {"group": "StackerDefaultVariant", "live": True})
        pay = json.loads(out["content"][0]["text"])
        self.assertFalse(pay["tools"][0]["live"]["available"])
        self.assertEqual(pay["live"]["rule"], "test-game-rule")
        out = mcp_server.call_tool("find_game_tools", {"unlocked": False, "family": "shape_processing"})
        pay = json.loads(out["content"][0]["text"])
        self.assertEqual(pay["matched"], 1)
        self.assertEqual(pay["tools"][0]["group"], "StackerDefaultVariant")
        self.assertIn("tool_availability", [c["body"].get("action") for c in STATE.calls])

    def test_find_game_tools_reports_live_failure_and_invalid_filters(self):
        STATE.overrides["tool_availability"] = {"ok": False, "error": {"code": "UNAVAILABLE", "message": "no live mode"}}
        out = mcp_server.call_tool("find_game_tools", {"live": True})
        self.assertTrue(out["isError"])
        self.assertEqual(json.loads(out["content"][0]["text"])["error"]["code"], "UNAVAILABLE")
        STATE.overrides.clear()
        for args in ({"family": "bogus"}, {"support": "maybe"}, {"query": 1}, {"live": "yes"}):
            self.assertTrue(mcp_server.call_tool("find_game_tools", args)["isError"])


class ShapeRecipeTests(unittest.TestCase):
    @staticmethod
    def payload(name, args):
        out = mcp_server.call_tool(name, args)
        return out, json.loads(out["content"][0]["text"])

    def test_rotate_quadrants_and_errors(self):
        from shape_recipes import rotate_shape
        self.assertEqual(rotate_shape("CuCuCrCr", 1), "CrCuCuCr")
        self.assertEqual(rotate_shape(rotate_shape("RbRbRbRb:CrCuCuCu", 1), -1), "RbRbRbRb:CrCuCuCu")
        self.assertEqual(rotate_shape("CrCu----", 2), "----CrCu")
        with self.assertRaises(ValueError):
            rotate_shape("bad", 1)
        with self.assertRaises(ValueError):
            rotate_shape("CuCuCuCu", 5)

    def test_full_and_half_cut_keep_source_quadrant_positions(self):
        from shape_recipes import cut_shape
        self.assertEqual(cut_shape("CrCuCuCr", "full", "right"), "CrCu----")
        self.assertEqual(cut_shape("CrCuCuCr", "full", "left"), "----CuCr")
        self.assertEqual(cut_shape("CrCuCuCr", "half", "right"), "CrCu----")
        with self.assertRaises(ValueError):
            cut_shape("CrCuCuCr", "half", "left")

    def test_stack_appends_upper_layers_and_enforces_limits(self):
        from shape_recipes import stack_shapes
        self.assertEqual(stack_shapes("RbRbRbRb", "CrCrCrCr"), "RbRbRbRb:CrCrCrCr")
        with self.assertRaises(ValueError):
            stack_shapes("RbRbRbRb:CrCrCrCr", "RbRbRbRb:CrCrCrCr", max_layers=3)

    def test_mcp_query_and_validation(self):
        out, data = self.payload("query_shape_recipe", {"action": "stack", "shape": "RbRbRbRb", "upper": "CrCrCrCr"})
        self.assertFalse(out.get("isError"))
        self.assertEqual(data["shape"], "RbRbRbRb:CrCrCrCr")
        out, data = self.payload("query_shape_recipe", {"action": "cut", "shape": "CrCuCuCu", "mode": "half", "side": "left"})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "INVALID_ARGS")

    def test_plan_complete_dataflow_for_stacked_hub_goal(self):
        out, data = self.payload("plan_shape_recipe", {"target": "RbRbRbRb:CrCrCrCr", "resources": ["RbRbRbRb", "CuCuCuCu"], "colors": ["r"], "max_states": 300})
        self.assertFalse(out.get("isError"))
        ops = [s["op"] for s in data["steps"]]
        self.assertEqual(ops[-1], "stack")
        self.assertEqual(data["steps"][-1]["inputs"], ["RbRbRbRb", "CrCrCrCr"])
        self.assertIn("paint", ops)
        self.assertTrue(any(s["machine"] == "ExtractorDefaultInternalVariant" for s in data["steps"]))

    def test_plan_two_raw_shapes_does_not_require_transform(self):
        _, data = self.payload("plan_shape_recipe", {"target": "RbRbRbRb:CuCuCuCu", "resources": ["RbRbRbRb", "CuCuCuCu"]})
        self.assertTrue(data["reachable"])
        self.assertEqual([s["op"] for s in data["steps"]], ["extract", "extract", "stack"])

    def test_plan_no_path_is_explicit_and_bounded(self):
        out, data = self.payload("plan_shape_recipe", {"target": "WgWgWgWg:SpSpSpSp", "resources": ["CuCuCuCu"], "max_steps": 2, "max_states": 12})
        self.assertTrue(out.get("isError"))
        self.assertEqual(data["error"]["code"], "NO_RECIPE_PATH")
        self.assertFalse(data["reachable"])
        self.assertLessEqual(data["reached_states"], 12)
        self.assertIn("sample_reachable", data)


    def test_goal_snapshot_decodes_real_shape_codes_and_marks_complex_unsupported(self):
        goals = {"research_level": {"lines": [{"costs": [
            {"shape": "RbRbRbRb:CrCrCrCr", "amount": 8000, "stored": 0, "done": False},
            {"shape": "WgWgWgWg:SpSpSpSp:RbRbRbRb:CuCuCuCu", "amount": 1, "stored": 0, "done": False},
            {"shape": "CrCrCrCr", "amount": 2000, "stored": 3000, "done": True},
        ]}]}, "hub_stored": []}
        out, data = self.payload("plan_goal_recipes", {"goals": goals, "resources": ["RbRbRbRb", "CuCuCuCu"], "colors": ["r"]})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(data["targets_total"], 3)
        self.assertEqual(data["active_targets"], 2)
        by_shape = {r["shape"]: r for r in data["results"]}
        self.assertEqual(by_shape["RbRbRbRb:CrCrCrCr"]["status"], "planned")
        self.assertEqual(by_shape["RbRbRbRb:CrCrCrCr"]["analysis"]["layer_count"], 2)
        self.assertEqual(by_shape["RbRbRbRb:CrCrCrCr"]["plan"]["steps"][-1]["machine"], "StackerStraightInternalVariant")
        complex_row = by_shape["WgWgWgWg:SpSpSpSp:RbRbRbRb:CuCuCuCu"]
        self.assertEqual(complex_row["status"], "unsupported")
        self.assertEqual(complex_row["plan"]["error"]["code"], "UNSUPPORTED_COMPLEX_RECIPE")
        out, data = self.payload("plan_goal_recipes", {"goals": goals, "resources": ["RbRbRbRb", "CuCuCuCu"], "colors": ["r"], "include_done": True})
        self.assertEqual(data["evaluated"], 3)
        self.assertEqual({r["shape"]: r for r in data["results"]}["CrCrCrCr"]["status"], "planned")

# Minimal machine connector fixtures captured from the shipped building_info RPC.
# Local tile offsets, raw connector order and item kinds are the contract under test.
MACHINE_INFOS = {
    "BeltDefaultForwardInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "BeltDefaultLeftInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "North", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "BeltDefaultLeftInternalVariantMirrored": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "South", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "ExtractorDefaultInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "RotatorOneQuadInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "CutterDefaultInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}, {"x": 0, "y": -1, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": -1, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"},
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "CutterDefaultInternalVariantMirrored": {"tiles": [{"x": 0, "y": 0, "z": 0}, {"x": 0, "y": 1, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 1, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"},
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "CutterHalfInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
    "StackerStraightInternalVariant": {"tiles": [{"x": 0, "y": 0, "z": 0}, {"x": 0, "y": 0, "z": 1}], "connectors": [
        {"x": 0, "y": 0, "z": 0, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 0, "z": 1, "direction": "West", "kind": "item_in", "io_type": "BuildingItemInput"},
        {"x": 0, "y": 0, "z": 0, "direction": "East", "kind": "item_out", "io_type": "BuildingItemOutput"}]},
}


class MachineRouteTests(unittest.TestCase):
    """Machine-route tools against a fake bridge with real game connector fixtures."""

    def setUp(self):
        from http.server import ThreadingHTTPServer
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        STATE.calls.clear(); STATE.overrides.clear(); STATE.infos.clear()
        STATE.infos.update(MACHINE_INFOS)
        self._url = mcp_server.BRIDGE_URL
        mcp_server.BRIDGE_URL = "http://127.0.0.1:%d" % self.port
        mcp_server.clear_caches()
        self.set_world([])

    def tearDown(self):
        mcp_server.BRIDGE_URL = self._url
        mcp_server.clear_caches()
        STATE.infos.clear(); STATE.overrides.clear(); STATE.calls.clear()
        self.httpd.shutdown(); self.httpd.server_close()

    def set_world(self, buildings):
        rows = ["########"] * 5
        STATE.overrides["state"] = {"ok": True, "result": {"in_game": True, "islands": [
            {"id": "test", "bounds": {"min_tile_x": 0, "min_tile_y": 0, "max_tile_x": 7, "max_tile_y": 4}}], "buildings": buildings}}
        STATE.overrides["island_tiles"] = {"ok": True, "result": {"layers": [{"layer": 0, "x0": 0, "y0": 0, "width": 8, "height": 5, "rows": rows}]}}
        STATE.overrides["resources"] = {"ok": True, "result": {"shape_patches": [{"kind": "shape", "shape": "CrCuCuCu", "bounds": {"min_tile_x": 0, "min_tile_y": 0, "max_tile_x": 7, "max_tile_y": 4}}]}}

    @staticmethod
    def call(name, args):
        out = mcp_server.call_tool(name, args)
        return out, json.loads(out["content"][0]["text"])

    def places(self):
        return [c for c in STATE.calls if c["body"].get("action") == "place_buildings"]

    def test_typed_ports_roles_footprints_and_rotations(self):
        import machine_routes as mr
        full = mr.machine_ports("CutterDefaultInternalVariant", 3, 1, 0, 0, STATE.infos)
        self.assertEqual([(p["role"], p["target"]) for p in full if p["flow"] == "out"], [("left", [4, 0, 0]), ("right", [4, 1, 0])])
        mirrored = mr.machine_ports("CutterDefaultInternalVariantMirrored", 3, 1, 0, 0, STATE.infos)
        self.assertEqual([(p["role"], p["target"]) for p in mirrored if p["flow"] == "out"], [("left", [4, 2, 0]), ("right", [4, 1, 0])])
        half = mr.machine_ports("CutterHalfInternalVariant", 3, 1, 0, 0, STATE.infos)
        self.assertEqual([p["role"] for p in half], ["input", "right"])
        rotated = mr.machine_ports("ExtractorDefaultInternalVariant", 2, 2, 0, 1, STATE.infos)
        self.assertEqual((rotated[0]["direction"], rotated[0]["target"]), ("S", [2, 3, 0]))
        stacker = mr.machine_ports("StackerStraightInternalVariant", 4, 2, 0, 0, STATE.infos)
        self.assertEqual({p["role"]: p["z"] for p in stacker}, {"lower": 0, "upper": 1, "output": 0})

    def test_extractor_to_two_kinds_of_machine_dryrun_and_actual(self):
        out, data = self.call("plan_extractor_connection", {"x": 0, "y": 2, "rotation": 0, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 3, "y": 2}})
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["ok"] and data["dry_run"] and data["flow_verified"] and data["valid"])
        self.assertEqual([(e["definition"], e["x"], e["y"]) for e in data["items"]], [("ExtractorDefaultInternalVariant", 0, 2), ("BeltDefaultForwardInternalVariant", 1, 2), ("BeltDefaultForwardInternalVariant", 2, 2), ("RotatorOneQuadInternalVariant", 3, 2)])
        self.assertEqual(data["resource_check"]["shape"], "CrCuCuCu")
        self.assertEqual(data["matched_connector_count"], 3)
        self.assertEqual(self.places(), [])
        out, data = self.call("plan_extractor_connection", {"x": 0, "y": 2, "sink": {"definition": "CutterDefaultInternalVariant", "x": 3, "y": 2}, "dry_run": False})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(len(data["items"]), 4)
        self.assertEqual(data["sink_port"]["role"], "input")
        self.assertEqual(len(self.places()), 1)
        self.assertEqual(len(self.places()[0]["body"]["params"]["items"]), 4)

    def test_extractor_requires_resource_and_stacker_port_choice(self):
        out, data = self.call("plan_extractor_connection", {"x": 9, "y": 2, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 12, "y": 2}})
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "NOT_ON_RESOURCE")
        sink = {"definition": "StackerStraightInternalVariant", "x": 3, "y": 2}
        out, data = self.call("plan_extractor_connection", {"x": 0, "y": 2, "sink": sink})
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "UNKNOWN_PORT")
        out, data = self.call("plan_extractor_connection", {"x": 0, "y": 2, "sink": sink, "sink_port": "upper"})
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "UNSUPPORTED_Z_LAYER")
        out, data = self.call("plan_extractor_connection", {"x": 0, "y": 2, "sink": sink, "sink_port": "lower"})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(data["sink_port"]["z"], 0)
        self.assertEqual(data["sink_port"]["role"], "lower")
        self.assertEqual(self.places(), [])

    def test_blocked_route_is_never_placed_and_skipped_preflight_refuses_actual(self):
        self.set_world([{"id": "obstacle", "definition": "BeltDefaultForwardInternalVariant", "x": 1, "y": 2, "z": 0, "rotation": 0}])
        args = {"x": 0, "y": 2, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 3, "y": 2}, "dry_run": False}
        out, data = self.call("plan_extractor_connection", args)
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "ROUTE_PREFLIGHT_FAILED")
        self.assertEqual(self.places(), [])
        self.set_world([])
        args = {"source": {"definition": "ExtractorDefaultInternalVariant", "x": 0, "y": 2}, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 3, "y": 2}, "check": False, "dry_run": False}
        out, data = self.call("plan_machine_connection", args)
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "PREFLIGHT_REQUIRED")
        self.assertEqual(self.places(), [])
        STATE.overrides["place_buildings"] = {"ok": True, "result": {"succeeded": 1, "failed": 2, "results": []}}
        out, data = self.call("plan_extractor_connection", {"x": 0, "y": 2, "sink": {"definition": "RotatorOneQuadInternalVariant", "x": 3, "y": 2}, "dry_run": False})
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "PLACEMENT_PARTIAL")
        self.assertEqual((data["succeeded"], data["failed"]), (1, 2))

    def test_cutter_modes_shape_oracle_and_errors(self):
        expected = {"full": ("CutterDefaultInternalVariant", {"left": "----CuCr", "right": "CrCu----"}), "full_mirrored": ("CutterDefaultInternalVariantMirrored", {"left": "----CuCr", "right": "CrCu----"}), "half": ("CutterHalfInternalVariant", {"right": "CrCu----"})}
        for mode, (definition, shapes) in expected.items():
            out, data = self.call("plan_cutter", {"mode": mode, "rotation": 0, "x": 3, "y": 2, "input_shape": "CrCuCuCr", "dry_run": False})
            self.assertFalse(out.get("isError"), data)
            self.assertTrue(data["ok"] and data["preflight_checked"] and data["valid"])
            self.assertEqual(data["machine"]["definition"], definition)
            self.assertEqual(data["expected_outputs"], shapes)
            self.assertFalse(data["flow_verified"])
            if mode == "half":
                self.assertEqual(data["discarded"], {"left": "----CuCr"})
                self.assertEqual(data["provider_indices"], {"right": 0})
            else:
                self.assertEqual(data["provider_indices"], {"left": 0, "right": 1})
        self.assertEqual(len(self.places()), 3)
        for args in ({"mode": "bogus"}, {"rotation": 4}, {"rotation": True}, {"input_shape": "bad"}):
            out, data = self.call("plan_cutter", args)
            self.assertTrue(out.get("isError"), args); self.assertEqual(data["error"]["code"], "INVALID_ARGS")
        out, data = self.call("plan_cutter", {"mode": "half", "input_shape": "----CuCr"})
        self.assertIn("warning", data)
        self.assertEqual(data["expected_outputs"]["right"], None)

    def test_full_cutter_network_directed_outputs_and_half_role_validation(self):
        args = {"mode": "full", "x": 3, "y": 1, "input_shape": "CrCuCuCr", "feed_from": {"machine": {"definition": "RotatorOneQuadInternalVariant", "x": 0, "y": 1}}, "outputs": [
            {"role": "left", "machine": {"definition": "RotatorOneQuadInternalVariant", "x": 6, "y": 0}},
            {"role": "right", "machine": {"definition": "RotatorOneQuadInternalVariant", "x": 6, "y": 1}}]}
        out, data = self.call("plan_cutter", args)
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["ok"] and data["dry_run"] and data["flow_verified"] and data["valid"] and data["preflight_checked"])
        by_xy = {(e["x"], e["y"]): e for e in data["items"]}
        self.assertEqual(by_xy[(3, 1)]["definition"], "CutterDefaultInternalVariant")
        self.assertEqual((by_xy[(4, 0)]["rotation"], by_xy[(4, 1)]["rotation"]), (0, 0))
        self.assertEqual(len([e for e in data["items"] if e["definition"].startswith("Belt")]), 6)
        self.assertEqual(sorted((x, y) for (x, y), e in by_xy.items() if e["definition"].startswith("Belt")), [(1, 1), (2, 1), (4, 0), (4, 1), (5, 0), (5, 1)])
        self.assertEqual(self.places(), [])
        out, data = self.call("plan_cutter", dict(args, dry_run=False))
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(data["succeeded"], None)  # default fake RPC has no placement result counters
        self.assertEqual(len(self.places()), 1)
        bad = dict(args, mode="half")
        out, data = self.call("plan_cutter", bad)
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "INVALID_ARGS")
        no_check = dict(args, check=False, dry_run=False)
        out, data = self.call("plan_cutter", no_check)
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "PREFLIGHT_REQUIRED")
        self.assertEqual(len(self.places()), 1)


class SignalDeviceTests(unittest.TestCase):
    """Dedicated signal readback against fixed live-shaped probe payloads."""

    DISPLAY = {"x": 5, "y": 373, "z": 0, "definition": "DisplayDefaultInternalVariant", "building_id": "131", "simulation_found": True, "configuration": None, "simulation_type": "DisplaySimulation", "signals": {"LastInput": {"present": True, "type": "NullSignal", "raw": "[null]", "truthy": False}}}

    CONTROLLED = {"x": 5, "y": 370, "z": 0, "definition": "ControlledSignalReceiverInternalVariant", "building_id": "132", "simulation_found": True, "configuration": {"type": "GlobalSignalReceiverConfiguration", "ChannelId": {"raw": "Game.Content.Features.Signals.Channels.SignalChannelId", "Uid": 33554432}}, "simulation_type": "ControlledSignalReceiverSimulation", "signals": {"LastControlSignal": {"present": True, "type": "NullSignal", "raw": "[null]", "truthy": False}, "LastOutputSignal": {"present": True, "type": "NullSignal", "raw": "[null]", "truthy": False}}}

    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        STATE.calls.clear(); STATE.overrides.clear(); STATE.infos.clear()
        self._url = mcp_server.BRIDGE_URL
        mcp_server.BRIDGE_URL = "http://127.0.0.1:%d" % self.port
        mcp_server.clear_caches()

    def tearDown(self):
        mcp_server.BRIDGE_URL = self._url
        mcp_server.clear_caches()
        STATE.overrides.clear(); STATE.calls.clear()
        self.httpd.shutdown(); self.httpd.server_close()

    @staticmethod
    def call(name, args):
        out = mcp_server.call_tool(name, args)
        return out, json.loads(out["content"][0]["text"])

    def respond(self, result):
        STATE.overrides["signal_probe"] = {"ok": True, "result": result}

    def test_both_tools_have_distinct_readback_schemas(self):
        resp = mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        by_name = {t["name"]: t for t in resp["result"]["tools"]}
        for name in ("inspect_display", "inspect_controlled_signal_receiver"):
            schema = by_name[name]["inputSchema"]
            self.assertEqual(set(schema["properties"]), {"x", "y", "z"})
            self.assertEqual(set(schema["required"]), {"x", "y"})
        self.assertNotEqual(by_name["inspect_display"]["description"], by_name["inspect_controlled_signal_receiver"]["description"])
        self.assertIn("no persistent writable configuration", by_name["inspect_display"]["description"])
        self.assertIn("would not retarget", by_name["inspect_controlled_signal_receiver"]["description"].lower())

    def test_display_live_null_and_non_null_readback(self):
        self.respond(dict(self.DISPLAY))
        out, data = self.call("inspect_display", {"x": 5, "y": 373})
        self.assertFalse(out.get("isError"), data)
        self.assertTrue(data["ok"]); self.assertEqual(data["device"], "display")
        self.assertEqual(data["building_id"], "131")
        self.assertEqual(data["position"], {"x": 5, "y": 373, "z": 0})
        self.assertEqual(data["last_input"], {"type": "NullSignal", "raw": "[null]", "truthy": False})
        self.assertIsNone(data["configuration"]); self.assertEqual(data["configurable_fields"], [])
        self.assertFalse(data["config_write_supported"])
        self.assertEqual(data["capabilities"], {"runtime_readback": True, "static_configuration": False, "transport_write": False})
        self.assertEqual(STATE.calls[-1]["body"], {"action": "signal_probe", "params": {"x": 5, "y": 373, "z": 0}})
        changed = dict(self.DISPLAY, signals={"LastInput": {"present": True, "type": "IntegerSignal", "raw": "[int:42]", "truthy": True, "value": 42}})
        self.respond(changed)
        out, data = self.call("inspect_display", {"x": 5, "y": 373, "z": 0})
        self.assertFalse(out.get("isError"), data)
        self.assertEqual(data["last_input"]["value"], 42); self.assertTrue(data["last_input"]["truthy"])

    def test_display_failures_and_invalid_arguments(self):
        bad_payloads = [(dict(self.DISPLAY, definition="BeltDefaultForwardInternalVariant"), "WRONG_DEFINITION"), (dict(self.DISPLAY, simulation_found=False), "SIMULATION_UNAVAILABLE"), (dict(self.DISPLAY, simulation_error="unsupported_signal_simulation"), "SIMULATION_ERROR"), (dict(self.DISPLAY, simulation_type="RotatorSimulation"), "UNSUPPORTED_SIMULATION"), (dict(self.DISPLAY, signals={}), "SIGNAL_READBACK_UNAVAILABLE"), (dict(self.DISPLAY, configuration={"type": "Unexpected"}), "CONFIG_READBACK_ERROR"), (dict(self.DISPLAY, configuration_error="denied"), "CONFIG_READBACK_ERROR")]
        for payload, code in bad_payloads:
            self.respond(payload)
            out, data = self.call("inspect_display", {"x": 5, "y": 373})
            self.assertTrue(out.get("isError"), code); self.assertEqual(data["error"]["code"], code)
        STATE.overrides["signal_probe"] = {"ok": False, "error": {"code": "UNKNOWN_ACTION", "message": "old bridge"}}
        out, data = self.call("inspect_display", {"x": 5, "y": 373})
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "UNKNOWN_ACTION")
        for args in ({}, {"x": 5}, {"y": 373}, {"x": "5", "y": 373}, {"x": True, "y": 373}, {"x": 5, "y": 373, "z": 0.5}, {"x": 5, "y": 373, "write": True}):
            out, data = self.call("inspect_display", args)
            self.assertTrue(out.get("isError"), args); self.assertEqual(data["error"]["code"], "INVALID_ARGS")

    def test_controlled_plain_mirrored_and_dynamic_signal_readback(self):
        for i, definition in enumerate(("ControlledSignalReceiverInternalVariant", "ControlledSignalReceiverInternalVariantMirrored")):
            fresh = json.loads(json.dumps(self.CONTROLLED))
            fresh.update(definition=definition, building_id=str(132 + i), x=5 + 3 * i)
            fresh["signals"] = {"LastControlSignal": {"present": True, "type": "IntegerSignal", "raw": "[int:42]", "truthy": True, "value": 42}, "LastOutputSignal": {"present": True, "type": "FluidSignal", "raw": "Fluid", "truthy": True, "value": {"type": "ColorFluid", "raw": "blue", "Code": "b"}}}
            self.respond(fresh)
            out, data = self.call("inspect_controlled_signal_receiver", {"x": 5 + 3 * i, "y": 370})
            self.assertFalse(out.get("isError"), data)
            self.assertTrue(data["ok"]); self.assertEqual(data["definition"], definition)
            self.assertEqual(data["last_control_signal"]["value"], 42); self.assertTrue(data["last_control_signal"]["truthy"])
            self.assertEqual(data["last_output_signal"]["type"], "FluidSignal"); self.assertEqual(data["last_output_signal"]["value"]["Code"], "b")
            cfg = data["configuration"]
            self.assertEqual(cfg["type"], "GlobalSignalReceiverConfiguration"); self.assertFalse(cfg["used_by_simulation"])
            self.assertEqual(cfg["ChannelId"], {"uid": 33554432, "hex": "0x02000000"})
            self.assertEqual(data["configurable_fields"], []); self.assertFalse(data["config_write_supported"])
            self.assertTrue(data["capabilities"]["dynamic_control_signal_selects_channel"]); self.assertTrue(data["capabilities"]["legacy_configuration_readback"])
            self.assertTrue(data["limitations"])

    def test_channel_id_opaque_readback(self):
        import signal_devices
        self.assertEqual(signal_devices.read_channel_id(33554432), {"uid": 33554432, "hex": "0x02000000"})
        self.assertEqual(signal_devices.read_channel_id(-1), {"uid": -1, "hex": "0xFFFFFFFF"})
        self.assertEqual(signal_devices.read_channel_id(0), {"uid": 0, "hex": "0x00000000"})
        self.assertNotIn("decoded", signal_devices.read_channel_id(33554432))
        for uid in (None, True, "33554432", 1.5):
            with self.assertRaises(signal_devices.SignalDeviceError) as ctx:
                signal_devices.read_channel_id(uid)
            self.assertEqual(ctx.exception.code, "CONFIG_READBACK_ERROR")

    def test_controlled_failures_are_explicit(self):
        bad_payloads = []
        p = json.loads(json.dumps(self.CONTROLLED)); p["definition"] = "DisplayDefaultInternalVariant"; bad_payloads.append((p, "WRONG_DEFINITION"))
        p = json.loads(json.dumps(self.CONTROLLED)); p["simulation_found"] = False; bad_payloads.append((p, "SIMULATION_UNAVAILABLE"))
        p = json.loads(json.dumps(self.CONTROLLED)); p["simulation_type"] = "DisplaySimulation"; bad_payloads.append((p, "UNSUPPORTED_SIMULATION"))
        p = json.loads(json.dumps(self.CONTROLLED)); p["simulation_error"] = "read denied"; bad_payloads.append((p, "SIMULATION_ERROR"))
        p = json.loads(json.dumps(self.CONTROLLED)); p["configuration"] = None; bad_payloads.append((p, "CONFIG_READBACK_ERROR"))
        p = json.loads(json.dumps(self.CONTROLLED)); p["configuration"]["ChannelId"] = {"Uid": "bad"}; bad_payloads.append((p, "CONFIG_READBACK_ERROR"))
        p = json.loads(json.dumps(self.CONTROLLED)); del p["signals"]["LastOutputSignal"]; bad_payloads.append((p, "SIGNAL_READBACK_UNAVAILABLE"))
        for payload, code in bad_payloads:
            self.respond(payload)
            out, data = self.call("inspect_controlled_signal_receiver", {"x": 5, "y": 370})
            self.assertTrue(out.get("isError"), code); self.assertEqual(data["error"]["code"], code)
        STATE.overrides["signal_probe"] = {"ok": False, "error": {"code": "UNKNOWN_ACTION", "message": "bridge too old"}}
        out, data = self.call("inspect_controlled_signal_receiver", {"x": 5, "y": 370})
        self.assertTrue(out.get("isError")); self.assertEqual(data["error"]["code"], "UNKNOWN_ACTION")
        self.assertTrue(all(c["body"].get("action") == "signal_probe" for c in STATE.calls))


if __name__ == "__main__":
        unittest.main()
