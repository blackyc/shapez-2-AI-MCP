# Shapez 2 AI MCP

面向 **shapez 2**（Unity，实测版本 `1.3.0-rc1`）的 AI 控制层：游戏内 C# mod（本地 HTTP RPC 桥 + 游戏内 AI 连接 HUD） + 零依赖 Python MCP stdio 服务器 + 二代专用知识库/工具。
本项目是 **shapez 2 独立仓库**：不包含、不引用一代（`shapez-ai`）的任何代码、数据或知识库；**只沿用其分层架构**（HUD ↔ bridge ↔ MCP ↔ knowledge/tools/tests）。

- **作者 / Author**：blackyc
- **许可 / License**：[MITNC-1.0](https://github.com/the-shop/mitnc)（MIT + NO CLAUDE，source-available；见 [`LICENSE`](LICENSE)）
- **版本 / Version**：`0.0.5`（桥接 mod 仍 0.0.3；MCP 服务器 0.0.5：+`measure_throughput`/`plan_parallel_line`/按需车道数）

```
MCP Client (WorkBuddy / Cursor / Claude ...)
        │  stdio JSON-RPC (MCP) + 每 4s 一次 client_heartbeat
        ▼
mcp_server.py                         ← 40 个 MCP 工具（含文本视图/设计库/流量探测/吞吐测量/路径与并行线路编排，少截图），纯标准库
        │  HTTP POST http://127.0.0.1:8765/api/rpc
        ▼
Shapez2AIBridge (游戏内 mod 0.0.3)     ← 仅监听 127.0.0.1
        ├─ AIBridgeHud (OnGUI)        ← 游戏内 HUD：连接状态 / 暂停恢复 / FPS / 提示 / 拖动 / 折叠
        │       ▲ BridgeState（心跳、暂停、最近操作）
        └─ BridgePump.Update → 主线程队列 → 会话类 RPC 转成 PlayerAction 交给
           PlayerActions.ExecuteScheduledActions（Tick 内仿真更新收尾后的安全窗口）→ GameSessionOrchestrator / MapModel / ResearchManager
```

## 游戏内 HUD（AI 连接界面）

默认位于屏幕顶部居中，可拖动（左侧 6 点手柄）、可折叠（右侧 `─` / `□`，位置与折叠状态用 `PlayerPrefs` 持久化）。

| 元素 | 表现 |
| --- | --- |
| 状态圆点 | 绿 = MCP 客户端在线（12s 内收到心跳）；红 = 未连接；琥珀 = 已暂停 |
| 标题 | `SHAPEZ AI 2 v0.0.3` |
| 按钮 | 运行中显示 `暂停 AI`（紫）；暂停后显示 `恢复 AI`（琥珀）。暂停时 `place_buildings` / `delete_buildings` / `set_simulation_speed` 返回 `AI_PAUSED`，只读工具不受影响 |
| 状态徽标 | `已连接` / `未连接` / `已暂停` |
| FPS | 实时帧率（青色） |
| 提示条 | `等待 AI 连接 · MCP → 127.0.0.1:8765` → `AI 已连接：<client> · 最近操作 <action> · N 次调用` → 断开后 `连接断开，正在重连…` → 暂停时 `AI 已被玩家暂停 · 点击 [恢复 AI] 继续` |

实现：`mod/Shapez2AIBridge/AIBridgeHud.cs`（Unity IMGUI，程序化圆角纹理 + 动态 OS 字体，按屏幕高度缩放）+ `BridgeState.cs`（跨线程共享状态）。
连接语义：`mcp_server.py` 进程存活期间每 4s 调 `client_heartbeat`；超过 12s 无心跳即视为断开（MCP 客户端退出 → stdio 进程结束 → 心跳停止 → HUD 自动变红）。

## 目录

| 路径 | 说明 |
| --- | --- |
| `mcp_server.py` | MCP stdio 服务器（零第三方依赖，Python ≥ 3.8） |
| `world_view.py` | 文本世界模型（零依赖）：旋转/连接口几何、连接审计、流路追踪、ASCII 地图渲染、放置冲突检查 |
| `designs.py` | 本地设计库（零依赖）：`knowledge/designs/<id>/` 的 layout 校验/旋转/ASCII 渲染/读写/列举 |
| `mod/Shapez2AIBridge/` | C# 桥接 mod 源码（`AIBridgeMod` / `BridgePump` / `BridgeHttpServer` / `BridgeState` / `AIBridgeHud` / `GameBridge`）与 `manifest.json` |
| `install_mod.ps1` / `install_mod.bat` | 构建（`-Build` 或 DLL 缺失时）并安装 mod 到 `%USERPROFILE%\AppData\LocalLow\Tobspr Games\shapez 2\mods\Shapez2AIBridge`；游戏运行中会拒绝覆盖并提示先关闭 |
| `mcp_config.example.json` | MCP 客户端配置示例 |
| `knowledge/` | **二代专用**知识库：`catalog/buildings.json|md|index.json`（实机导出）+ `designs/<id>/{design.json,layout.json}`（可复用设计，见 `knowledge/README.md`） |
| `tools/export_catalog.py` | 从实机桥接导出建筑目录快照到 `knowledge/catalog/`（含 sha256 索引） |
| `tools/validate_designs.py` | 校验 `knowledge/designs/` 下全部设计（`--root` 可改目录），退出码 1 表示有无效设计 |
| `tests/` | 90 个单测：MCP 协议/工具映射/心跳/文本工具/设计工具/路径与并行线路规划（假桥）、文本世界模型、设计库、本地形状解析、目录导出，不依赖游戏 |

## 快速开始

1. 安装 mod：双击 `install_mod.bat`（或 `install_mod.ps1 -Build` 重新编译安装）。
2. 启动 shapez 2 并进入存档。`Player.log` 应出现 `[Shapez2AIBridge] bridge listening on http://127.0.0.1:8765`；验证 `curl.exe http://127.0.0.1:8765/api/health` → `pump_attached:true`。
3. 按 `mcp_config.example.json` 在 MCP 客户端注册 `shapez2-ai`（`command: python`，`args: ["C:\\Users\\tabe\\Desktop\\shapez 2 AI MCP\\mcp_server.py"]`）。MCP 服务器启动即开始心跳，HUD 变绿显示 `已连接`。
4. （可选）实机导出二代建筑目录：`python tools\export_catalog.py`。

环境变量：`SHAPEZ2_BRIDGE_URL`（默认 `http://127.0.0.1:8765`）、`SHAPEZ2_AI_TIMEOUT`（秒，默认 15）、`SHAPEZ2_AI_CLIENT`（HUD 显示的客户端名，默认 `MCP Client`）；mod 端口可用 `SHAPEZ2_AI_PORT` 或 DLL 同目录 `bridge_config.json`（`{"port": 8765}`）覆盖。

## MCP 工具（40 个）

**少截图优先**：先用 `render_map`（ASCII 地图）/ `get_island_tiles` / `check_connections` / `trace_flow` 看状态，`capture_screenshot` 只在需要确认纯视觉疑点时使用。

| 工具 | 作用 | 主要参数 |
| --- | --- | --- |
| `shapez2_status` | 桥接在线、主线程泵就绪、`hud` 状态（ai_paused / client_connected / client / tool_calls / last_action） | — |
| `set_ai_paused` | 与 HUD `暂停 AI/恢复 AI` 按钮等价；暂停时写工具返回 `AI_PAUSED` | `paused` |
| `get_game_state` | 实时快照：暂停/倍速、镜头、计数、研究里程碑 + 玩家等级目标 + Hub 库存、岛屿、建筑 | `include_buildings`(true) `include_islands`(true) `max_buildings`(500) |
| `get_goals` | 目标与进度：研究里程碑各线成本/已存、Hub 库存、玩家等级目标、已解锁研究、线性升级等级 | — |
| `list_buildings` | 按坐标盒/层/定义子串/岛屿过滤建筑 | `x y z radius definition island limit` |
| `inspect_tile` | 单格详情：建筑、所属岛屿、岛内局部坐标、是否可建、是否 notch 瓦片、所在区块坐标与区块资源（shape/fluid） | `x y z` |
| `get_building_catalog` | 全部建筑组与 definition id、`player_buildable` | — |
| `get_building_info` | 单个建筑详情：所属组、占用瓦片 footprint、尺寸、全部连接口（相对坐标/朝向/`item_in·item_out·fluid_in·fluid_out·signal_*`） | `definition` |
| `get_shape_legend` | 当前会话的形状部件/颜色码表（code+name、是否可着色、玩家可得颜色码） | — |
| `get_resources` | 扫描并列出地图上的形状/流体资源矿脉：形状码或流体名+颜色码、规模（区块数）、中心区块/瓦片坐标、边界、全部矿脉区块；按距中心排序 | `x y`(全局区块坐标) `radius_superchunks`(0..3, 默认1) `limit` |
| `get_island_catalog` | 全部岛屿（平台）定义按组列出：id、占用区块 footprint、尺寸、区块成本 | — |
| `get_island_tiles` | 某岛屿各层可建瓦片 ASCII 图（`#` 可建空位、`n` notch 瓦片（多数建筑不可放）、`B` 已占、`.` 不可建、空格非岛屿） | `island_id layers` |
| `place_islands` | 批量放置岛屿/平台（走游戏 `ActionModifyIsland`，自动防重叠，`force` 时跳过解锁/成本校验） | `items[{chunk_x,chunk_y,z?,rotation?,definition,force?}] force`(true) |
| `delete_islands` | 按岛屿 id 批量删除岛屿（连同岛上建筑，一次游戏动作） | `ids[] force`(true) |
| `analyze_shape` | **本地工具**（不访问游戏）：解码形状码为逐层逐象限（TR/BR/BL/TL）的形状/颜色，支持 `rotate=cw||ccw||180` 返回旋转后形状码 | `shape rotate` |
| `place_buildings` | 批量放置（走游戏 `ActionModifyBuildings`），逐项返回结果 | `items[{x,y,z?,rotation?,definition,force?}] force`(true) |
| `delete_buildings` | 按坐标 `items[{x,y,z?}]` 或建筑 `ids[]` 批量删除 | `items ids force`(true) |
| `set_simulation_speed` | 暂停/恢复/调速（0..25） | `paused speed` |
| `set_camera` | 移动/缩放/旋转镜头（`x`+`y` 为全局瓦片坐标、`zoom` 10..4000、`rotation`、`building_layer`、`island_layer`）；只改视角，暂停时也可用 | `x y zoom rotation building_layer island_layer` |
| `undo` | 撤销上一步建筑操作（与游戏 Ctrl+Z 同一撤销栈，下一 tick 生效）；暂停时返回 `AI_PAUSED` | — |
| `redo` | 重做上一步已撤销操作（同一重做栈，下一 tick 生效）；暂停时返回 `AI_PAUSED` | — |
| `capture_screenshot` | 截取当前画面（含 HUD）为 PNG，返回路径（**最后手段**，优先文本工具） | `path` |
| `render_map` | **本地编排**：区域的 ASCII 文本视图（岛屿地形 `#`/`n`/`.`/空格 + 每建筑定义一个字形 + 图例 + 建筑列表含旋转），替代截图 | `island_id` 或 `x0 y0 x1 y1`，`z`(0) `max_cells`(20000) |
| `check_connections` | **本地编排**：范围内建筑连接口审计（匹配的连接 + 未匹配连接口及原因 `empty_tile` / `no_facing_connector` / `medium_mismatch` / `flow_conflict` …） | `island_id` 或 `x0 y0 x1 y1`，`z` |
| `trace_flow` | **本地编排**：从 (x,y,z) 建筑出发沿 输出→输入 连接追踪流路，报告每条路径终点（`empty_tile` / `terminal_no_output` / `loop` / `max_steps`） | `x y z max_steps`(200) |
| `probe_flow` | **实时流量探测**：读取建筑模拟或空间传送带/管道区块里实际存在的物品与流体：`sim_types`、`item_counts`（形状码→数量）、`item_total`、`items_sample`、`fluids[{fluid,level_pct,liters,capacity_liters}]`。用于确认产线真的在流动 / 定位堵塞（一条传送带返回整条连通 `ConveyorPathSimulation`） | `x y z` 或 `chunk_x chunk_y chunk_z` |
| `list_designs` | **本地工具**：列出 `knowledge/designs/` 设计（可按分类/文本/tag 过滤） | `category query tag` |
| `get_design` | **本地工具**：读取单个设计（meta、layout、校验问题、默认附 ASCII 预览） | `id render`(true) |
| `export_design` | **本地编排**：把实时区域内建筑导出为设计（坐标为最小角归零；`anchor_world` 记原始位置） | `id island_id` 或 `x0 y0 x1 y1`，`title category description tags z overwrite` |
| `place_design` | **本地编排**：按锚点+旋转放置设计；先预检（地形/占用/可建/层）再调 `place_buildings`；`dry_run` 默认 true 只报告，有冲突时 `dry_run=false` 返回 `CONFLICT` 且不放置任何建筑 | `id x y z rotation dry_run force` |
| `build_path` | **本地编排**：按正交折线路径规划/铺设传送带（`kind=belt`，从首点流向末点）或管道（`kind=pipe`）：直段 `Forward` + 拐角（`Left`/`LeftMirrored`）自动配旋转并逐格给出 `{x,y,z,rotation,definition}`；`dry_run` 默认 true 仅规划，false 调 `place_buildings` 实铺 | `kind points[{x,y}...] z dry_run force` |
| `plan_bus` | **并行/多车道规划**：沿一条正交走廊一次生成 `lanes` 条平行带（或管），第 i 条向 `side`（left/right）偏移 `i*spacing`（拐角逐车道外扩/内缩）；`check` 默认 true 时对实时地形/占用/车道互叠做预检，被挡时自动尝试横向偏移 0,+1,-1,+2,-2…（`search` 半径）返回首个无冲突方案（`shift_used`/`candidates_tried`）；`lanes` 可省略改传 `demand`+`lane_rate`；`dry_run=false` 一次性 `place_buildings` | `kind lanes demand lane_rate points z spacing side shift search check dry_run force` |
| `plan_merge` | **合流网络**：`lanes` 条同向平行带经 `Merger2To1L` + 拐角带级联合成 1 条；`direction` 支持 E/S/W/N 整体旋转；返回 `ports.lanes_enter`（各入口）与 `ports.exit`（合并出口）；同一预检 | `lanes x y z direction check dry_run force` |
| `plan_split` | **分流网络**：1 条带经 `Splitter1To2L` + 拐角带级联扇出为 `lanes` 条；返回 `ports.entry` 与 `ports.lanes_exit`；同一预检 | `lanes x y z direction check dry_run force` |
| `measure_throughput` | **吞吐/队列测量**：间隔 `seconds` 采两次样求差。hub 模式（不传坐标）读 `get_goals` 入 Hub 增量=真实交付速率；tile（x,y,z）/chunk（chunk_x,chunk_y）模式读 `flow_probe` 队列增量（>0 堵在下游、<0 排空、≈0 稳态/完全停滞）。用于校准 `lane_rate` 与定位瓶颈 | `seconds x y z chunk_x chunk_y` |
| `plan_parallel_line` | **端到端并行线编排**：单线进 → split 级联 → `lanes` 条 `bus_length` 直平行带 → merge 级联 → 单线出，一次生成并整体旋转（E/S/W/N）+ 预检 + 自动侧移避障；返回 `entry/exit/bounds/items`。`lanes` 可省略改传 `demand`+`lane_rate`（=ceil(demand/lane_rate)）；`dry_run=false` 一次铺满 | `lanes demand lane_rate x y bus_length direction z shift search check dry_run force` |

约定：
- 坐标：全局瓦片坐标 `(x, y, z)`，`z` 为建筑层（0 起）；1 区块 = 20×20 瓦片。
- 旋转：`0=East`、`1=South(CW)`、`2=West(180)`、`3=North(CCW)`。
- 形状码：如 `CuCuCuCu`、`CrCr----`、`RbRbRbRb:CrCrCrCr`。
- `definition` 可传 definition id 或组 id（组内取首个定义）；先查 `get_building_catalog` 或 `knowledge/catalog/buildings.json`。
- `force=true` 跳过研究解锁检查，但仍要求瓦片在岛屿上、可建且为空。

## HTTP RPC（调试直连）

`POST /api/rpc`，body `{"action":"<name>","params":{...}}`，回复 `{"ok":true,"result":...}` 或 `{"ok":false,"error":{"code","message"}}`。
动作：`ping` `client_heartbeat` `hud_status` `set_ai_paused` `state` `get_goals` `list_buildings` `inspect_tile` `catalog` `building_info` `shape_legend` `resources` `island_catalog` `island_info` `hub_slots` `extraction_spots` `save_game` `flow_probe` `debug_tile` `island_tiles` `place_islands` `delete_islands` `place_buildings` `delete_buildings` `set_speed` `set_camera` `undo` `redo` `screenshot` `job_poll`。`GET /api/health` 不需要游戏会话，`ping`/`client_heartbeat`/`hud_status`/`set_ai_paused`/`set_camera`/`screenshot`/`job_poll` 不需要游戏会话。

**安全调度（0.0.2 修复）**：游戏的仿真是后台线程异步更新的（`Simulator.StartAsynchronousUpdate` → `CurrentUpdate` 置位直到下一帧 `FinalizeLogicUpdate`），此前在 Unity `Update` 里直接执行 `ActionModifyBuildings` 会间歇性抛 `InvalidOperationException: SimulationGraph is currently updating`。0.0.2 起所有涉及会话的读/写 RPC 都包装成 `BridgeAction`（`PlayerActionMode.Ignored`）通过 `PlayerActionManager.TryScheduleAction` 入队，在游戏自己的 `ExecuteScheduledActions()` 安全窗口执行；HTTP 工作线程阻塞等待任务完成信号后返回，对外仍是同步响应（可选的 `job_poll` 供异步调试）。

```bash
curl.exe -s http://127.0.0.1:8765/api/rpc -H "Content-Type: application/json" -d "{\"action\":\"hud_status\",\"params\":{}}"
```

错误码：`BRIDGE_DOWN`(MCP 侧) `TIMEOUT` `GAME_NOT_READY` `NO_SESSION` `AI_PAUSED` `UNKNOWN_ACTION` `MISSING_PARAM` `NOT_FOUND` `INTERNAL`；MCP 侧文本/设计工具另有 `INVALID_ARGS` `INVALID_DESIGN` `CONFLICT` `EXISTS` `BAD_DESIGN`。

## 从源码构建

```powershell
cd mod\Shapez2AIBridge
dotnet build -c Release            # 默认引用 E:\shapez 2\shapez 2_Data\Managed
# 或指定： dotnet build -c Release -p:GameManagedDir="<shapez 2>\shapez 2_Data\Managed"
```

依赖 .NET SDK（目标框架 `netstandard2.1`）与游戏程序集（`Game.Orchestration` / `SPZGameAssembly` / `Game.Core.*` / `Game.Content.Features` / `Newtonsoft.Json` / `UnityEngine.*`，均 `Private=false`）。
架构要点：`IMod` 入口 → 同一 `DontDestroyOnLoad` 对象挂 `BridgePump`（主线程队列）与 `AIBridgeHud`（OnGUI）→ `TcpListener` 线程收 HTTP → `BridgePump.RunSync` 切主线程 → 反射 `GameBootstrapper.GameOrchestrator` → `CurrentSubOrchestrator` → `GameSessionOrchestrator` 私有字段。

## 测试与实机验证

```powershell
python -m unittest discover -s tests -t .      # 90 tests OK
python tools\validate_designs.py              # 校验 knowledge/designs/
```

实机（2026-12-19，shapez 2 `1.3.0-rc1`，mod `0.0.2` 复验）：
- 安全调度：25 倍速下连续 `place_buildings` / `delete_buildings` 全部成功，`Player.log` 中 `SimulationGraph is currently updating` 异常计数为 0；会话类 RPC 延迟 11–56 ms。
- `resources`（radius 0）：返回 13 条形状矿脉（`CuCuCuCu`、`RuRuRuRu`、`CrCuCuCu`、`RbRuRbRu` 等）与 2 条流体矿脉（Red 147 区块 @ 区块 (-13,20)、Blue 162 区块 @ (20,12)）；`island_catalog` 返回 62 组 / 160 个岛屿定义（含 `Foundation_*` 平台、`Layout_ShapeMiner`、`Layout_FluidMiner`、`Layout_HUB`）。
- `place_islands(Foundation_1x2 @ 区块 4,4)` → 成功创建岛屿 id 2（bounds 80..119 × 80..99 瓦片），`island_tiles` 返回 40×20 ASCII 图，`delete_islands([2])` 后岛屿列表恢复仅 Hub。
- `building_info(BeltDefaultVariant)`：1×1、`item_in` West / `item_out` East；`shape_legend` 返回实机部件码 `C/R/S/W/P/c/X/Y` 与颜色码 `r/g/b/c/m/y/w/k/u`。
- `inspect_tile(-10,-10)` 新增 `chunk` 与 `resource` 字段，Hub 实心区域放置/删除成功。

实机（2026-12-19，shapez 2 `1.3.0-rc1`，mod 1.1.0 HUD 复验，全部版本号统一为 `0.0.1` 后复验）：
- mod 被原版加载器识别并监听 8765；`state` 返回 `Milestone_FluidPainting`、Hub 库存、`Layout_HUB` 60×60 瓦片图。
- 放置/占用拒绝/`inspect_tile`/`list_buildings`/删除/调速全通过，测试建筑清理回 0。
- HUD 截图验证（`capture_screenshot` + 裁剪）：已连接（绿点/`已连接`/`AI 已连接：MCP Client · 最近操作 screenshot · 1 次调用`）、暂停（琥珀点/`恢复 AI`/`已暂停`/`AI 已被玩家暂停 · 点击 [恢复 AI] 继续`）、离线（红点/`未连接`/`连接断开，正在重连…`）三种状态与参考样式一致。
- 暂停态 `place_buildings`/`set_speed` 返回 `AI_PAUSED`；`set_ai_paused(false)` 恢复后写入成功。
- MCP 服务器启动即发心跳 → `hud_status.client_connected=true`；进程退出 12s 后超时为 `false`。MCP stdio 全链路（initialize → tools/list → tools/call）通过。
- `tools/export_catalog.py` 实机导出 `knowledge/catalog/`：67 组 / 131 个 definition id（`mod_version=0.0.1`）。
- 0.0.1：`set_camera(x=0,y=24,zoom=260)` 将镜头定位到目标瓦片（截图确认）；`place_buildings(10,24)` → `undo` 后建筑数 0 → `redo` 后恢复 1 → `delete_buildings` 清理回 0；`ping.mod_version=0.0.1`，HUD 标题 `SHAPEZ AI 2 v0.0.1`。

## v0.0.3 实机验证（2026-12-23，shapez 2 `1.3.0-rc1`）

- **`island_info`**：160 个岛屿定义全部返回（0 失败）；输出新增 `custom_data_types`（`IslandConnectorData` → `connectors`，`ExtraPlacementConnectorData` → `placement_connectors`）。
- **`hub_slots`**：48 个 Hub 输入槽（z=0/1/2 各 16 个，每条边 4 个）+ 96 个 unavailable 槽。
- **`extraction_spots`**：返回已放置矿机的活跃/未激活瓦片（流体矿机 4 活跃 + 12 未激活，形状矿机 4 + 12）。
- **`save_game`**：`saved:true`；写盘后关闭重启可恢复（117 建筑 / 43 岛屿 / 3 种储存形状）。
- **`probe_flow`**（新增 RPC `flow_probe`）：读取建筑模拟或空间区块内真实存在的物品/流体，用于定位产线断点（一条传送带返回整条连通 `ConveyorPathSimulation`；空间区块返回 `SpaceConveyorSimulation` 的 12 条 lane）。
- **空间传送带 / 管道 ↔ 建筑端口的连接规则**（逆向 `SpacePathPortSystem` / `NotchDefinition` + 实测）：
  - 每个区块每条边有 4 个 notch 位置（东边 `(17, 8..11)`，其余方向旋转得到）× 3 个 z 层 = 12 条空间通道；端口建筑（`BeltPort*/FluidPort*` 的 Sender/Receiver）必须放在 notch 瓦片上且朝向正确（Hub 东边：`(17, 8..11)` 旋转 2；Hub 西边：`(-38, 8..11)` 旋转 0）。
  - 端口建筑只接通**对应 lane index** 的通道：一条通道对应一个端口，其余通道会积压（`probe_flow` 可见区块堆满而接收端为空）。
  - Hub 实测落点：空间带经 `(1,0)` LeftTurn 进入 Hub 东侧落在 index 1（`(17,9)`）；空间管经 `(-3,0)` RightTurn 进入 Hub 西侧落在 index 0（`(-38,8)`）；放错行的接收端永远收不到货。
  - Hub 内流体管网按接头方向接：直管 `PipeForward` 只有 W/E（rot0）或 N/S（rot1），拐弯用 `PipeLeftInternalVariant`（rot0=W+N）/ `PipeLeftInternalVariantMirrored`（rot0=W+S）。
- **首条可运转产线**（全部用 MCP 工具修复/搭建）：
  - 形状：矿机(0,18) → 空间带 (0,17)RightTurn → **(1,17)LeftTurn（原存档缺失，已补）** → (1,16..1)Forward → (1,0)LeftTurn → Hub 接收端 `(17,9)` rot2 → 传送带 → Painter `(8,10)` rot2（红液）→ 传送带 → 切割机 `(4,10)` rot2（副产物 `----CrCr` 进垃圾桶）→ 传送带 → Hub 发送端 `(-1,10)` rot2 → Hub。
  - 红液：流体矿机(35) → 空间管链 → Hub 西侧接收端 `(-38,8)` rot0 → 弯管 `(-37,8)W+S` → `(-37,9)N+S` → `(-37,10)N+E` → 主管线 → Painter。
  - 产出：`CrCrCrCr`（红圆）+ `CrCr----`（红半圆）持续入 Hub，25 倍速约 1 个/秒；`Milestone_FluidPainting` 开始累积（CrCr---- 33+/1250，CrCrCrCr 67/2000）。
- **修复 `check_connections`/`trace_flow` 实机失效**：`building_info` 返回的方向是全名（`East/South/West/North`），而 `world_view` 原来只认短名（`E/S/W/N`），导致实机审计时旋转被忽略、所有连接都被判 `no_facing_connector`。新增 `normalize_direction` 在入口归一化（短名/全名都接受），Hub 审计恢复：99 连接 / 16 未匹配（端口外发等）；新增回归单测。
- **v0.0.5（`measure_throughput` / `plan_parallel_line` / 按需车道数）实机验证**：
  - `measure_throughput`：hub 模式 8s → `CrCr----` 增量 8（`total_per_sec 0.997`）；tile `(-1,10)` 与 chunk `(1,10)` 队列增量 0（稳态饱和）；提示队列增量仅表示积压/排空，真实速率看 hub。
  - `plan_parallel_line`（4 车道 E，`bus_length=3`，锚点 (-30,29)）：44 建筑一次铺成，审计 46 连接 / 94 连接口 / 仅 2 未匹配（入口 splitter West-in 与出口 merger East-out），清理 44/44。`demand=30, lane_rate=8` → 自动 4 车道 40 建筑。
  - 单测：E/S/W/N × 2/4/8 车道 split→bus→merge 全连通（仅 entry/exit 两个 `empty_tile`）；`plan_bus`/`plan_parallel_line` 需求车道数、自动侧移、冲突拒绝不落子。
- **`plan_bus` / `plan_merge` / `plan_split`（v0.0.4 新增，本地编排）**：解决“只会单线 start→end”的问题——
  - `plan_bus` 实机：8 条并行带（56 建筑）一次铺成，`check_connections` 审计 48 连接 / 仅 16 个端口端点未匹配；自动避障：名义走廊压到已有带行时返回 `tried=[{0:5},{1:0}]`、`shift_used=+1` 落到无冲突行。
  - `plan_merge`/`plan_split` 实机：4 路 E/S 两种朝向各 14/18 建筑全部放置成功，审计除 5 个外部端口外 0 未匹配（全连接），单测另对 E/S/W/N 四向做连通性断言。
- **`build_path`**（新增本地工具）：拐角旋转表用实机已验证的边（(9,9) Left rot2、(9,10) LeftMirrored rot1；(-37,8) PipeLeftMirrored rot0、(-37,9) Forward rot1、(-37,10) PipeLeft rot1）做单测；实机在 Hub 空白区铺设 8 格带（含 1 个拐角）全部成功并清理。
- 调试脚本（不进版本库，位于 `.workbuddy/`）：`ui.py`（SendInput 键鼠）、`enter_game.py`（启动游戏 → 关掉「模组禁用成就」弹窗 → 主菜单「继续」→ 等会话就绪）。

## 已知边界 / 后续

- `place_islands` / `delete_islands` 的 `force` 回退路径通过 `skipChecks_INTERNAL` 绕过解锁/区块货币检查，仍要求 footprint 不与其他岛屿重叠且地图可创建。
- HUD 的拖动与折叠为指针交互，逻辑已实现但未做自动化点击测试（位置/折叠已用 `PlayerPrefs` 持久化）；窗口分辨率变化时按 `height/1080` 缩放并自动夹回屏幕内。
- 未实现：原生蓝图字符串导入导出、存档读写（设计库为 JSON 布局，见 `knowledge/designs/`）；`undo`/`redo` 对 `force` 回退路径的岛屿放置不入撤销栈（正常路径入栈）。`undo`/`redo` 为调度式（下一 tick 生效），返回的 `can_undo/can_redo` 是调度前的栈状态；`set_camera` 以整瓦片坐标定位（世界坐标由 `GlobalTileCoordinate.ToCenter_W()` 换算）。
- mod 通过反射读游戏私有字段，游戏大版本更新后字段名可能变化；`GameVersionSupportRange` 限定 `>=1.3.0`。
- 只监听 `127.0.0.1`、无鉴权（本机任意进程可调用，等同本地作弊工具）；`DisablesAchievements=true`。
- `place_buildings` 逐项执行，建筑配置使用 `definition.CreateConfiguration()` 默认值。
- 二代知识库目前有 `catalog/`（实机导出）与 `designs/`（`straight-belt-3` 示例，`verified_in_game:false` 未经实机确认）；`blueprints/` 留待后续按 `knowledge/README.md` 约定沉淀，严禁引用一代资产。
- 新增的 7 个文本/设计工具全部在 MCP 侧编排（复用既有 HTTP RPC），mod 与 HTTP RPC 列表未变；多格建筑的本地 offset 旋转假设“绕原点顺时针旋转、以锚点瓦片为轴”，游戏未运行时无法实机复核。
- 空间传送带/管道单端口=单 lane：目前整条线只用一个矿机出口 lane，25 倍速约 1 个/秒；提产需在缺口处铺满 4 notch × 3 层的端口建筑与并行线。
- `debug_tile` 保留为原始反射转储调试 RPC，未暴露为 MCP 工具。
- 存档中已有 5 个遗留 `CuCuCuCu` 与 `CrCrCrCr` 67 个（切割机接入前产出）。
