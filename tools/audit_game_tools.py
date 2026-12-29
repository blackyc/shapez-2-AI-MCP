#!/usr/bin/env python3
"""Whitebox audit of Shapez 2 gameplay tools and their MCP coverage.

The export (AssetRipper C#) is the authority for implemented tool simulations; the live
catalog snapshot supplies the registry-facing building groups/definition ids. No image or
audio assets are read. The report is deterministic apart from generated_at and lists gaps
explicitly instead of pretending a generic placement API is a dedicated configuration API.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

SCHEMA = "shapez2-whitebox-tools/v1"
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXPORT_ROOT = os.environ.get("SHAPEZ2_EXPORT_ROOT", r"E:\shapez 2\AssetRipper_export_20261223_173152")
DEFAULT_CATALOG = ROOT / "knowledge" / "catalog" / "buildings.json"
DEFAULT_OUT = ROOT / "knowledge" / "audit"

_CLASS_RE = re.compile(r"\bclass\s+(\w+)(?:<[^>{]*>)?\s*(?::\s*([^\{]+))?", re.MULTILINE)
_INFRA_SIM_NAMES = {
    "FluidNetworkSimulation", "SignalNetworkSimulation",
    "SpacePathInputBufferSimulation", "SpacePathOutputBufferSimulation",
    "FluidPackageLaunchSimulation",
}

FAMILY_LABELS = {
    "belts_transport": "传送带/升降/合流/分流/空间带",
    "shape_processing": "形状加工/切割/旋转/堆叠/虚拟机",
    "fluids": "泵/管道/流体存储/混合/空间流体端口",
    "signals_logic": "线网/逻辑门/显示/控制信号",
    "extraction_storage": "采掘与产物缓存",
    "trains_space": "列车/轨道与空间运输",
    "sandbox_sources": "沙箱生产源",
    "other": "其他/未归类（保留人工复核）",
}


def classify_tool_name(name: str) -> str:
    n = name.lower()
    if n.startswith("train") or "rail" in n or n.startswith("launch") or "wagon" in n or "station" in n:
        return "trains_space"
    if n.startswith("itemproducer") or n.startswith("fluidproducer"):
        return "sandbox_sources"
    if any(k in n for k in ("paint", "cutter", "rotator", "stacker", "swapper", "pinpusher", "crystal", "trash", "halves", "converter", "virtual")):
        return "shape_processing"
    if any(k in n for k in ("fluid", "pump", "pipe", "mixer", "storage")) and "spacebelt" not in n:
        return "fluids"
    if any(k in n for k in ("signal", "logicgate", "display", "button", "label", "controlled")):
        return "signals_logic"
    if any(k in n for k in ("belt", "conveyor", "merger", "splitter", "lift", "spaceport", "spaceconveyor")):
        return "belts_transport"
    if "extractor" in n:
        return "extraction_storage"
    return "other"


def _classify_runtime(group: str, definition: str) -> str:
    n = (group + " " + definition).lower()
    if n.startswith("sandbox") or "sandbox" in n or "producer" in n:
        return "sandbox_sources"
    if any(k in n for k in ("logicgate", "controlled signal", "constant signal", "button", "display", "label", "wire", "signal")):
        return "signals_logic"
    if any(k in n for k in ("fluid", "pump", "pipe", "mixer", "storage")):
        return "fluids"
    if any(k in n for k in ("extractor", "resource")):
        return "extraction_storage"
    if any(k in n for k in ("belt", "merger", "splitter", "lift", "conveyor")):
        return "belts_transport"
    if any(k in n for k in ("cutter", "painter", "rotator", "stacker", "unstacker", "swapper", "pinpusher", "crystal", "trash", "virtual", "halves")):
        return "shape_processing"
    return "other"


def _scripts_root(source_root: str) -> Path:
    p = Path(source_root)
    if (p / "Scripts").is_dir():
        p = p / "Scripts"
    if not (p / "Game.Content").is_dir():
        raise FileNotFoundError("Game.Content not found under %s (pass the exported Scripts directory or its parent)" % source_root)
    return p


def scan_whitebox(source_root: str) -> Dict[str, Any]:
    scripts = _scripts_root(source_root)
    entries: Dict[str, Dict[str, Any]] = {}
    scanned = 0
    for sub in ("Game.Content", "Game.Content.Features"):
        base = scripts / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.cs")):
            rel = path.relative_to(scripts)
            if any(part.startswith("Prediction") or part == "Predictions" for part in rel.parts):
                continue
            scanned += 1
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for m in _CLASS_RE.finditer(text):
                name = m.group(1)
                base_text = (m.group(2) or "").strip()
                base_name = base_text.split("<", 1)[0].strip().rstrip(".").split(".")[-1]
                if not name.endswith("Simulation") or name in _INFRA_SIM_NAMES:
                    continue
                if "Prediction" in name or name.startswith("Connectable"):
                    continue  # prediction mirrors / graph adapters, not player-facing tools
                if base_name in ("SimulationState", "") and base_text:
                    continue
                entries[name] = {
                    "name": name,
                    "base": base_name,
                    "abstract": bool(re.search(r"\babstract\s+class\s+" + re.escape(name) + r"\b", text)),
                    "family": classify_tool_name(name),
                    "source": rel.as_posix(),
                    "line": text.count("\n", 0, m.start()) + 1,
                }
    binary = "\n".join("%s:%s" % (v["source"], v["line"]) for v in sorted(entries.values(), key=lambda x: x["name"]))
    families: Dict[str, List[str]] = {}
    for e in sorted(entries.values(), key=lambda x: x["name"]):
        families.setdefault(e["family"], []).append(e["name"])
    return {
        "scanned_feature_files": scanned,
        "tool_simulations": [entries[k] for k in sorted(entries)],
        "tool_simulation_count": len(entries),
        "families": {k: {"count": len(v), "types": v} for k, v in sorted(families.items())},
        "locations_sha256": hashlib.sha256(binary.encode("utf-8")).hexdigest(),
    }


MCP_FAMILY_TOOLS = {
    "belts_transport": ["build_path", "plan_bus", "plan_merge", "plan_split", "plan_parallel_line", "plan_overpass", "plan_line_array", "adjust_lines", "cleanup_orphans", "place_design", "place_buildings", "delete_buildings", "get_building_info", "check_connections", "trace_flow", "probe_flow", "measure_throughput", "render_map"],
    "shape_processing": ["query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes", "plan_cutter", "plan_machine_connection", "plan_extractor_connection", "plan_line_array", "adjust_lines", "cleanup_orphans", "place_design", "place_buildings", "delete_buildings", "get_building_info", "get_shape_legend", "analyze_shape", "check_connections", "trace_flow", "probe_flow", "measure_throughput", "render_map"],
    "fluids": ["build_path", "plan_overpass", "place_design", "place_buildings", "delete_buildings", "get_building_info", "check_connections", "probe_flow", "measure_throughput", "render_map"],
    "signals_logic": ["inspect_display", "inspect_controlled_signal_receiver", "place_design", "place_buildings", "delete_buildings", "get_building_info", "check_connections", "probe_flow", "render_map"],
    "trains_space": ["get_island_catalog", "get_island_info", "get_island_tiles", "place_islands", "delete_islands", "probe_flow", "place_buildings", "check_connections"],
    "extraction_storage": ["plan_extractor_connection", "plan_machine_connection", "plan_shape_recipe", "plan_goal_recipes", "get_resources", "get_extraction_spots", "get_island_info", "get_hub_slots", "place_buildings", "delete_buildings", "get_building_info", "check_connections", "probe_flow", "measure_throughput"],
    "sandbox_sources": ["place_buildings", "delete_buildings", "get_building_info", "probe_flow"],
    "other": ["get_building_catalog", "get_building_info", "set_acceleration", "place_buildings", "delete_buildings", "check_connections", "probe_flow"],
}
DEDICATED_FAMILIES = {"belts_transport", "fluids"}
DEDICATED_TASK_TOOLS = {
    "shape_processing": {"query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes", "plan_cutter", "plan_machine_connection", "plan_extractor_connection"},
    "signals_logic": {"inspect_display", "inspect_controlled_signal_receiver"},
    "extraction_storage": {"plan_extractor_connection", "plan_machine_connection", "plan_shape_recipe", "plan_goal_recipes"},
}
FAMILY_GAPS = {
    "belts_transport": ["没有 BeltFilter/BeltReader/OverflowSplitter 的专用规则配置或吞吐模型；仅通用铺设与连接审计。", "plan_bus/merge/split/parallel_line 生成的是开口总线片段，必须用 orphan_count 检查首尾后再接机器。"],
    "shape_processing": ["recipe planner 只解一层或两层、有限步数/状态；语义是抽象步骤，不是自动搭建整厂。", "切割实机观测针对当前矿料的单路供料；混合象限、堵带、全转速吞吐没有求解保证。", "涂色模型仅支持均匀单层；Stacker/其他多处变体仍只有通用操作，不能把模型成功当作运行正确。"],
    "fluids": ["build_path 只生成开口管段；泵/混合器/阀门/存储的流体类型与阈值配置尚无专用 MCP 配置工具。", "空间管端口的 Hub 邻接映射尚未由通用规划器自动推导。"],
    "signals_logic": ["DisplayDefault 与受控接收器普通/镜像仅有窄只读回读；没有信号/频道写入、逻辑门求值或自动线网规划。", "受控接收器旧 ChannelId 不由该模拟读取；不要将配置回显误当作控制通道写入。", "其他显示器与信号发送/接收器仍仅有通用放置与连接几何。"],
    "trains_space": ["白盒存在列车/轨道/站台仿真，但当前 catalog 快照没有对应建筑定义；尚无列车调度、装卸配置或轨道规划器。"],
    "extraction_storage": ["已支持提取器到单条下游的定向布线及形状目标配方，但资源范围查询不等于落点一定生产。", "没有多矿点配额与采掘速率求解；完整目标的机器和流体配套须另行规划与实机核验。"],
    "sandbox_sources": ["仅通用放置；没有专用生产源配置/验证。", "沙箱源不是正常通关产能证据。"],
    "other": ["尚未归类，必须人工白盒复核或在映射表中登记。"],
}


def build_report(source_root: str, catalog_snapshot: Dict[str, Any], mcp_tool_names: Iterable[str], server_version: Optional[str] = None, generated_at: Optional[str] = None) -> Dict[str, Any]:
    whitebox = scan_whitebox(source_root)
    available = set(str(x) for x in mcp_tool_names)
    groups = []
    family_defs: Dict[str, List[str]] = {}
    configurable: List[str] = []
    for g in catalog_snapshot.get("groups") or []:
        defs = []
        for d in g.get("definitions") or []:
            did = str(d.get("id") or "")
            fam = _classify_runtime(str(g.get("group") or ""), did)
            defs.append({"id": did, "family": fam, "configurable": bool(d.get("configurable"))})
            family_defs.setdefault(fam, []).append(did)
            if d.get("configurable"):
                configurable.append(did)
        groups.append({"group": g.get("group"), "player_buildable": bool(g.get("player_buildable")), "definitions": defs})
    coverage = {}
    for fam in sorted(set(FAMILY_LABELS) | set(whitebox["families"]) | set(family_defs)):
        tools = [t for t in MCP_FAMILY_TOOLS.get(fam, []) if t in available]
        runtime_defs = sorted(set(family_defs.get(fam, [])))
        coverage[fam] = {
            "label": FAMILY_LABELS.get(fam, "未归类"),
            "whitebox_types": whitebox["families"].get(fam, {}).get("count", 0),
            "runtime_definitions": runtime_defs,
            "runtime_definition_count": len(runtime_defs),
            "coverage_level": ("dedicated_geometry_planners+generic" if fam in DEDICATED_FAMILIES and tools else ("dedicated_recipe_route_or_readback+generic" if tools and set(tools).intersection(DEDICATED_TASK_TOOLS.get(fam, set())) else "generic_only")),
            "mcp_tools": tools,
            "adapted": bool(tools),
            "gaps": FAMILY_GAPS.get(fam, ["未登记覆盖策略或缺口。"]),
        }
    unclassified_runtime = sorted(d["id"] for g in groups for d in g["definitions"] if d["family"] == "other")
    report = {
        "schema": SCHEMA,
        "generated_at": generated_at or _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat(),
        "authority": {
            "source_root": str(_scripts_root(source_root)),
            "whitebox": "exported C# simulation classes under Game.Content / Game.Content.Features (prediction excluded)",
            "runtime_catalog": "knowledge/catalog/buildings.json bridge snapshot",
            "media_used": False,
        },
        "catalog": {
            "schema": catalog_snapshot.get("schema"), "generated_at": catalog_snapshot.get("generated_at"),
            "game_version": catalog_snapshot.get("game_version"), "mod_version": catalog_snapshot.get("mod_version"),
            "group_count": len(groups), "definition_count": sum(len(g["definitions"]) for g in groups),
            "player_buildable_groups": sum(1 for g in groups if g["player_buildable"]),
            "configurable_definitions": sorted(configurable),
            "groups": groups,
        },
        "whitebox": whitebox,
        "mcp": {"server_version": server_version, "tool_count": len(available), "tools": sorted(available)},
        "coverage": coverage,
        "gaps": {
            "unclassified_runtime_definitions": unclassified_runtime,
            "configurable_definitions_without_typed_config_tool": sorted(configurable),
            "generic_only_families": [k for k, v in coverage.items() if v["adapted"] and v["coverage_level"] == "generic_only"],
            "unadapted_families": [k for k, v in coverage.items() if v["whitebox_types"] and not v["adapted"]],
        },
    }
    report["summary"] = {
        "whitebox_tool_simulations": whitebox["tool_simulation_count"],
        "runtime_groups": len(groups), "runtime_definitions": report["catalog"]["definition_count"],
        "mcp_tools": len(available),
        "families": len(coverage),
        "unclassified_runtime": len(unclassified_runtime),
    }
    return report


def render_markdown(report: Dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Shapez 2 白盒工具与 MCP 覆盖审计", "",
        "- schema: %s" % report["schema"],
        "- authority: %s" % report["authority"]["whitebox"],
        "- 不读取图片/音频，仅 C# 文本、运行时 catalog 与 MCP 注册表。", "",
        "## 汇总", "",
        "- 白盒工具仿真类型: %d" % s["whitebox_tool_simulations"],
        "- 运行时建筑组/定义: %d / %d" % (s["runtime_groups"], s["runtime_definitions"]),
        "- MCP 工具: %d；能力族: %d；未归类运行时定义: %d" % (s["mcp_tools"], s["families"], s["unclassified_runtime"]), "",
        "## 能力族与适配程度", "",
        "| 能力族 | 白盒类型 | 运行时定义 | 适配层级 | 缺口 |",
        "| --- | ---: | ---: | --- | --- |",
    ]
    for fam, c in sorted(report["coverage"].items()):
        if not c["whitebox_types"] and not c["runtime_definitions"]:
            continue
        lines.append("| %s / %s | %d | %d | %s | %s |" % (fam, c["label"], c["whitebox_types"], c["runtime_definition_count"], c["coverage_level"], "；".join(c["gaps"])))
    lines += ["", "## 白盒仿真类型（权威定位）", "", "| family | type | source:line | base |", "| --- | --- | --- | --- |"]
    for t in report["whitebox"]["tool_simulations"]:
        lines.append("| %s | %s | %s:%s | %s |" % (t["family"], t["name"], t["source"], t["line"], t["base"]))
    lines += ["", "## 运行时数据库定义 → 能力族", "", "| group | definition | family | configurable |", "| --- | --- | --- | --- |"]
    for g in report["catalog"]["groups"]:
        for d in g["definitions"]:
            lines.append("| %s | %s | %s | %s |" % (g["group"], d["id"], d["family"], "yes" if d["configurable"] else "no"))
    lines += ["", "## 待补适配（不把通用放置等同专用控制）", ""]
    for k, v in report["gaps"].items():
        lines.append("- %s: %s" % (k, v))
    return "\n".join(lines) + "\n"


def write_report(report: Dict[str, Any], out_dir: str) -> Dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    js = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    md = render_markdown(report)
    pj, pm = out / "game_tools.json", out / "game_tools.md"
    pj.write_text(js, encoding="utf-8", newline="\n")
    pm.write_text(md, encoding="utf-8", newline="\n")
    return {pj.name: str(pj), pm.name: str(pm)}


def mcp_tool_names() -> List[str]:
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import mcp_server
    return [str(t.get("name")) for t in mcp_server.TOOLS if isinstance(t, dict)]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Audit exported Shapez 2 tool simulations and MCP coverage.")
    ap.add_argument("--source-root", default=DEFAULT_EXPORT_ROOT)
    ap.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args(argv)
    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import mcp_server
    report = build_report(args.source_root, catalog, [t["name"] for t in mcp_server.TOOLS], mcp_server.SERVER_VERSION)
    paths = write_report(report, args.out)
    print(json.dumps({"summary": report["summary"], "outputs": paths}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
