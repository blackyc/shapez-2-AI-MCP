"""Build the auditable local release candidate; never publishes or deploys."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import mcp_server

LEVEL_LABELS = {
    "generic_only": "通用兜底（通用放/删/查，不代表仿真或业务配置已适配）",
    "dedicated_geometry_plus_generic": "专用几何规划 + 通用操作",
    "dedicated_recipe_model": "专用配方模型",
    "dedicated_route_plus_generic": "专用连接路线 + 通用操作",
    "dedicated_cutter_route_and_shape_oracle": "专用切割路线与产物模型",
    "dedicated_readback_only": "仅只读回读（不提供配置写入）",
    "dedicated_route_and_recipe_model": "专用连接路线与配方模型",
}


def _load(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def _cell(text):
    return " ".join(str(text or "").split()).replace("|", "\\|")


def render_matrix(catalog, audit, release):
    """Generate all 67 rows from the audited snapshots, preserving blockers."""
    summary = catalog["summary"]
    lines = [
        "# Shapez 2 AI MCP 能力矩阵",
        "",
        "> 由 `tools/build_release.py` 根据白盒审计与运行时能力目录快照生成。此处是支持级别与静态边界；每个存档的解锁、可造和当前运行状态以 MCP `find_game_tools` 的实时查询为准。",
        "",
        f"- 候选版本 `{release['version']}`；MCP `{release['implementations']['mcp_server']}`；桥接 `{release['implementations']['bridge_mod']}`；目标游戏 `{release['target_game_version']}`。",
        f"- 审计快照：{summary['groups']} 组 / {summary['definitions']} 定义 / {summary['configurable_definitions']} 个可配置定义；MCP 注册工具 {summary['mcp_tool_count']} 个；白盒工具仿真 {audit['summary']['whitebox_tool_simulations']} 类。",
        f"- 支持级别统计：{summary['dedicated_ready_groups']} 组有专用工具支持，其中 2 组仅只读回读；{summary['generic_only_groups']} 组为通用兜底。通用可放置不等于专用仿真或配置已适配。",
        "- **专用工具存在 ≠ 实机吞吐/产物已证明**：配方是模型候选，加工路线要进行端口、孤儿、出口预检并实测输出；只读能力永不伪装成可写配置。",
        "",
        "## 使用、状态与验证",
        "",
        "1. **状态/解锁**：调用 `find_game_tools(query=组名或用途, available_only=true, refresh=true)`；快照没有实时研究解锁资格，工具存在也不表示该存档可以建造。",
        "2. **几何验证**：`get_building_info` 核实 definition/端口/旋转；`check_connections` 核实连接和孤儿；`trace_flow` / `probe_flow` 核实流向。",
        "3. **专用方案**：机器入口/出口用 `plan_machine_connection` / `plan_extractor_connection`；切割用 `plan_cutter`；小型形状目标用 `query_shape_recipe` / `plan_shape_recipe` / `plan_goal_recipes`。先 dry-run，实铺后验证。",
        "4. 下表“边界”是快照记录的机器码原因；完整说明请用 `find_game_tools` 读取该组的 purpose/usage/blockers。",
        "",
        "## 全部 67 个运行时组",
        "",
        "| 组 / 定义数 | 用途 | 支持级别与状态 | 工具与验证方法 | 边界 / 阻塞项 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in catalog["tools"]:
        support = item["mcp_support"]
        level = support["level"]
        status = "★ 专用" if item.get("requested_dedicated") else ("专用" if level != "generic_only" else "通用")
        tools = ", ".join("`" + t + "`" for t in support.get("tools", []))
        blockers = ", ".join("`" + b + "`" for b in support.get("blockers", [])) or "—"
        config = f"；可配置定义 {len(item.get('configurable_definitions', []))} 个" if item.get("configurable") else ""
        left = f"**{item['group']}**<br>{item['label']}<br>{len(item['definitions'])} 定义{config}"
        kind = f"**{status}**：{LEVEL_LABELS.get(level, level)}"
        verify = f"{item.get('usage', '')}<br>工具：{tools}"
        lines.append("| " + " | ".join([left, _cell(item.get("purpose")), _cell(kind), _cell(verify), _cell(blockers)]) + " |")
    lines += [
        "",
        "## 可配置定义的已知缺口",
        "",
        "以下按游戏目录元数据可配置，但本候选没有为该定义提供受支持的专用配置读写工具。通用放置/删除不作为配置适配：",
        "",
    ]
    for name in audit["gaps"]["configurable_definitions_without_typed_config_tool"]:
        lines.append(f"- `{name}`")
    lines += [
        "",
        "白盒来源仅 C# 仿真类型与源码定位，不读取或使用游戏媒体资产。`audit_game_tools(refresh=true)` 可重新扫描源码；`find_game_tools(refresh=true)` 可重新读取实时状态。",
    ]
    return "\n".join(lines) + "\n"


def _validate_versions(release):
    version_file = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    manifest = _load("mod/Shapez2AIBridge/manifest.json")
    source = (ROOT / "mod/Shapez2AIBridge/AIBridgeMod.cs").read_text(encoding="utf-8")
    match = re.search(r'ModVersion\s*=\s*"([^"]+)"', source)
    if not match:
        raise SystemExit("cannot find ModVersion in mod/Shapez2AIBridge/AIBridgeMod.cs")
    expected = {
        "VERSION": version_file,
        "RELEASE.json": release["version"],
        "mcp_server RELEASE_VERSION": mcp_server.RELEASE_VERSION,
        "mcp_server SERVER_VERSION": release["implementations"]["mcp_server"],
        "mcp_server implementation constant": mcp_server.SERVER_VERSION,
        "manifest version": manifest["Version"],
        "manifest release": release["implementations"]["bridge_mod"],
        "AIBridgeMod.cs ModVersion": match.group(1),
    }
    if release["version"] != "0.0.1" or version_file != release["version"]:
        raise SystemExit(f"release version mismatch: {expected}")
    if release["implementations"]["mcp_server"] != mcp_server.SERVER_VERSION:
        raise SystemExit(f"MCP implementation mismatch: {expected}")
    if not (manifest["Version"] == release["implementations"]["bridge_mod"] == match.group(1)):
        raise SystemExit(f"bridge version mismatch: {expected}")


def collect_files(release):
    audit = _load("knowledge/audit/game_tools.json")
    catalog = _load("knowledge/capabilities/game_tools.json")
    registered = sorted(tool["name"] for tool in mcp_server.TOOLS)
    if len(registered) != release["tool_count"] or sorted(audit["mcp"]["tools"]) != registered:
        raise SystemExit("registered tools, RELEASE tool_count and audit snapshot disagree; regenerate snapshots")
    if audit["mcp"]["server_version"] != release["implementations"]["mcp_server"]:
        raise SystemExit("audit snapshot MCP version is stale")
    if catalog["summary"]["mcp_tool_count"] != len(registered) or catalog["summary"]["groups"] != len(catalog["tools"]):
        raise SystemExit("capability catalog counts disagree with snapshots")
    dll_rel = "mod/Shapez2AIBridge/bin/Release/netstandard2.1/Shapez2AIBridge.dll"
    if not (ROOT / dll_rel).is_file():
        raise SystemExit("bridge release DLL missing; build it first")
    fixed = ["README.md", "CHANGELOG.md", "TEST-REPORT.md", "LICENSE",
             "VERSION", "RELEASE.json", "mcp_config.example.json", "install_mod.ps1", "install_mod.bat", dll_rel]
    patterns = ["*.py", "tests/*.py", "tools/*.py", "mod/Shapez2AIBridge/*.cs", "mod/Shapez2AIBridge/*.csproj",
                "mod/Shapez2AIBridge/manifest.json", "knowledge/**/*.json", "knowledge/**/*.md"]
    found = set(fixed)
    for pattern in patterns:
        for path in ROOT.glob(pattern):
            if path.is_file() and "__pycache__" not in path.parts and "bin" not in path.parts and "obj" not in path.parts:
                found.add(path.relative_to(ROOT).as_posix())
    missing = [name for name in fixed if not (ROOT / name).is_file()]
    if missing:
        raise SystemExit("required release inputs missing: " + ", ".join(missing))
    return sorted(found), audit, catalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="dist/Shapez2-AI-MCP-v0.0.1.zip")
    parser.add_argument("--check-only", action="store_true", help="render and validate inputs without writing a zip")
    args = parser.parse_args()
    release = _load("RELEASE.json")
    _validate_versions(release)
    files, audit, catalog = collect_files(release)
    matrix = render_matrix(catalog, audit, release)
    if args.check_only:
        print(json.dumps({"ok": True, "versions": release["implementations"], "package_files": len(files),
                          "matrix_rows": len(catalog["tools"])}, ensure_ascii=False))
        return
    (ROOT / "CAPABILITY-MATRIX.md").write_text(matrix, encoding="utf-8", newline="\n")
    if "CAPABILITY-MATRIX.md" not in files:
        files = sorted(files + ["CAPABILITY-MATRIX.md"])
    payloads = {name: (ROOT / name).read_bytes() for name in files}
    manifest = {
        "schema": "shapez2-ai-package-manifest/v1",
        "product": release["product"], "version": release["version"], "channel": release["channel"],
        "implementations": release["implementations"], "target_game_version": release["target_game_version"],
        "files": [{"path": name, "bytes": len(payloads[name]), "sha256": hashlib.sha256(payloads[name]).hexdigest()}
                  for name in sorted(payloads)],
    }
    payloads["RELEASE-MANIFEST.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    prefix = f"Shapez2-AI-MCP-v{release['version']}"
    output = Path(args.output)
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(payloads):
            info = zipfile.ZipInfo(f"{prefix}/{name}", date_time=(2026, 12, 27, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, payloads[name])
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    checksum = output.with_name(output.name + ".sha256")
    checksum.write_text(f"{digest}  {output.name}\n", encoding="ascii", newline="\n")
    print(json.dumps({"ok": True, "archive": str(output), "bytes": output.stat().st_size, "sha256": digest,
                      "files": len(payloads), "matrix_rows": len(catalog["tools"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
