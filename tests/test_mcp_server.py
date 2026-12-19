"""Unit tests for mcp_server.py using a fake loopback bridge."""

import io
import json
import os
import sys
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

    def tearDown(self):
        mcp_server.BRIDGE_URL = self._old_url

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


if __name__ == "__main__":
    unittest.main()
