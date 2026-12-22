# Shapez 2 AI MCP

面向 **shapez 2**（Unity，实测版本 `1.3.0-rc1`）的 AI 控制层：游戏内 C# mod（本地 HTTP RPC 桥 + 游戏内 AI 连接 HUD） + 零依赖 Python MCP stdio 服务器 + 二代专用知识库/工具。
本项目是 **shapez 2 独立仓库**：不包含、不引用一代（`shapez-ai`）的任何代码、数据或知识库；**只沿用其分层架构**（HUD ↔ bridge ↔ MCP ↔ knowledge/tools/tests）。

- **作者 / Author**：blackyc
- **许可 / License**：MIT（见 `LICENSE`）
- **版本 / Version**：`0.0.2`（桥接 mod、MCP 服务器、manifest 统一版本号）

```
MCP Client (WorkBuddy / Cursor / Claude ...)
        │  stdio JSON-RPC (MCP) + 每 4s 一次 client_heartbeat
        ▼
mcp_server.py                         ← 33 个 MCP 工具（含文本视图/设计库，少截图），纯标准库
        │  HTTP POST http://127.0.0.1:8765/api/rpc
        ▼
Shapez2AIBridge (游戏内 mod 0.0.2)     ← 仅监听 127.0.0.1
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
| 标题 | `SHAPEZ AI 2 v0.0.2` |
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
| `tests/` | 74 个单测：MCP 协议/工具映射/心跳/文本工具/设计工具（假桥）、文本世界模型（18）、设计库（11）、本地形状解析（9）、目录导出（4），不依赖游戏 |

## 快速开始

1. 安装 mod：双击 `install_mod.bat`（或 `install_mod.ps1 -Build` 重新编译安装）。
2. 启动 shapez 2 并进入存档。`Player.log` 应出现 `[Shapez2AIBridge] bridge listening on http://127.0.0.1:8765`；验证 `curl.exe http://127.0.0.1:8765/api/health` → `pump_attached:true`。
3. 按 `mcp_config.example.json` 在 MCP 客户端注册 `shapez2-ai`（`command: python`，`args: ["C:\\Users\\tabe\\Desktop\\shapez 2 AI MCP\\mcp_server.py"]`）。MCP 服务器启动即开始心跳，HUD 变绿显示 `已连接`。
4. （可选）实机导出二代建筑目录：`python tools\export_catalog.py`。

环境变量：`SHAPEZ2_BRIDGE_URL`（默认 `http://127.0.0.1:8765`）、`SHAPEZ2_AI_TIMEOUT`（秒，默认 15）、`SHAPEZ2_AI_CLIENT`（HUD 显示的客户端名，默认 `MCP Client`）；mod 端口可用 `SHAPEZ2_AI_PORT` 或 DLL 同目录 `bridge_config.json`（`{"port": 8765}`）覆盖。

## MCP 工具（33 个）

**少截图优先**：先用 `render_map`（ASCII 地图）/ `get_island_tiles` / `check_connections` / `trace_flow` 看状态，`capture_screenshot` 只在需要确认纯视觉疑点时使用。

| 工具 | 作用 | 主要参数 |
| --- | --- | --- |
| `shapez2_status` | 桥接在线、主线程泵就绪、`hud` 状态（ai_paused / client_connected / client / tool_calls / last_action） | — |
| `set_ai_paused` | 与 HUD `暂停 AI` 按钮等价；暂停时写工具返回 `AI_PAUSED`，只有玩家能在 HUD 恢复（传 false 返回 `PLAYER_ONLY`） | `paused` |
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
| `place_islands` | 批量放置岛屿/平台（走游戏 `ActionModifyIsland`，自动防重叠，`force` 时跳过解锁/成本校验） | `items[{chunk_x,chunk_y,z?,rotation?,definition,force?}] force`(false) |
| `delete_islands` | 按岛屿 id 批量删除岛屿（连同岛上建筑，一次游戏动作） | `ids[] force`(false) |
| `analyze_shape` | **本地工具**（不访问游戏）：解码形状码为逐层逐象限（TR/BR/BL/TL）的形状/颜色，支持 `rotate=cw||ccw||180` 返回旋转后形状码 | `shape rotate` |
| `place_buildings` | 批量放置（走游戏 `ActionModifyBuildings`），逐项返回结果 | `items[{x,y,z?,rotation?,definition,force?}] force`(false) |
| `delete_buildings` | 按坐标 `items[{x,y,z?}]` 或建筑 `ids[]` 批量删除 | `items ids force`(false) |
| `set_simulation_speed` | 暂停/恢复/调速（0..25） | `paused speed` |
| `set_camera` | 移动/缩放/旋转镜头（`x`+`y` 为全局瓦片坐标、`zoom` 10..4000、`rotation`、`building_layer`、`island_layer`）；只改视角，暂停时也可用 | `x y zoom rotation building_layer island_layer` |
| `undo` | 撤销上一步建筑操作（与游戏 Ctrl+Z 同一撤销栈，下一 tick 生效）；暂停时返回 `AI_PAUSED` | — |
| `redo` | 重做上一步已撤销操作（同一重做栈，下一 tick 生效）；暂停时返回 `AI_PAUSED` | — |
| `capture_screenshot` | 截取当前画面（含 HUD）为 PNG，返回路径（**最后手段**，优先文本工具）；保存位置固定 | — |
| `render_map` | **本地编排**：区域的 ASCII 文本视图（岛屿地形 `#`/`n`/`.`/空格 + 每建筑定义一个字形 + 图例 + 建筑列表含旋转），替代截图 | `island_id` 或 `x0 y0 x1 y1`，`z`(0) `max_cells`(20000) |
| `check_connections` | **本地编排**：范围内建筑连接口审计（匹配的连接 + 未匹配连接口及原因 `empty_tile` / `no_facing_connector` / `medium_mismatch` / `flow_conflict` …） | `island_id` 或 `x0 y0 x1 y1`，`z` |
| `trace_flow` | **本地编排**：从 (x,y,z) 建筑出发沿 输出→输入 连接追踪流路，报告每条路径终点（`empty_tile` / `terminal_no_output` / `loop` / `max_steps`） | `x y z max_steps`(200) |
| `list_designs` | **本地工具**：列出 `knowledge/designs/` 设计（可按分类/文本/tag 过滤） | `category query tag` |
| `get_design` | **本地工具**：读取单个设计（meta、layout、校验问题、默认附 ASCII 预览） | `id render`(true) |
| `export_design` | **本地编排**：把实时区域内建筑导出为设计（坐标为最小角归零；`anchor_world` 记原始位置） | `id island_id` 或 `x0 y0 x1 y1`，`title category description tags z overwrite` |
| `place_design` | **本地编排**：按锚点+旋转放置设计；先预检（地形/占用/可建/层）再调 `place_buildings`；`dry_run` 默认 true 只报告，有冲突时 `dry_run=false` 返回 `CONFLICT` 且不放置任何建筑 | `id x y z rotation dry_run force` |

**默认只读**：写工具（放置/删除/调速/撤销/重做/存档）返回 `READ_ONLY`。要允许写入，在 mod DLL 同目录的 `bridge_config.json` 写 `{"allow_writes": true}`（或设环境变量 `SHAPEZ2_AI_ALLOW_WRITES=1`）并重启游戏。

约定：
- 坐标：全局瓦片坐标 `(x, y, z)`，`z` 为建筑层（0 起）；1 区块 = 20×20 瓦片。
- 旋转：`0=East`、`1=South(CW)`、`2=West(180)`、`3=North(CCW)`。
- 形状码：如 `CuCuCuCu`、`CrCr----`、`RbRbRbRb:CrCrCrCr`。
- `definition` 可传 definition id 或组 id（组内取首个定义）；先查 `get_building_catalog` 或 `knowledge/catalog/buildings.json`。
- `force=true` 跳过研究解锁检查，但仍要求瓦片在岛屿上、可建且为空。

## HTTP RPC（调试直连）

`POST /api/rpc`，body `{"action":"<name>","params":{...}}`，回复 `{"ok":true,"result":...}` 或 `{"ok":false,"error":{"code","message"}}`。
动作：`ping` `client_heartbeat` `hud_status` `set_ai_paused` `state` `get_goals` `list_buildings` `inspect_tile` `catalog` `building_info` `shape_legend` `resources` `island_catalog` `island_tiles` `place_islands` `delete_islands` `place_buildings` `delete_buildings` `set_speed` `set_camera` `undo` `redo` `screenshot` `job_poll`。`GET /api/health` 不需要游戏会话，`ping`/`client_heartbeat`/`hud_status`/`set_ai_paused`/`set_camera`/`screenshot`/`job_poll` 不需要游戏会话。

**安全调度（0.0.2 修复）**：游戏的仿真是后台线程异步更新的（`Simulator.StartAsynchronousUpdate` → `CurrentUpdate` 置位直到下一帧 `FinalizeLogicUpdate`），此前在 Unity `Update` 里直接执行 `ActionModifyBuildings` 会间歇性抛 `InvalidOperationException: SimulationGraph is currently updating`。0.0.2 起所有涉及会话的读/写 RPC 都包装成 `BridgeAction`（`PlayerActionMode.Ignored`）通过 `PlayerActionManager.TryScheduleAction` 入队，在游戏自己的 `ExecuteScheduledActions()` 安全窗口执行；HTTP 工作线程阻塞等待任务完成信号后返回，对外仍是同步响应（可选的 `job_poll` 供异步调试）。

```bash
curl.exe -s http://127.0.0.1:8765/api/rpc -H "Content-Type: application/json" -d "{\"action\":\"hud_status\",\"params\":{}}"
```

错误码：`BRIDGE_DOWN`(MCP 侧) `FORBIDDEN`(网页来源) `BAD_CONTENT_TYPE` `READ_ONLY` `PLAYER_ONLY` `INVALID_PARAM` `STILL_RUNNING` `TIMEOUT`(已取消) `GAME_NOT_READY` `NO_SESSION` `AI_PAUSED` `UNKNOWN_ACTION` `MISSING_PARAM` `NOT_FOUND` `INTERNAL`；MCP 侧文本/设计工具另有 `INVALID_ARGS` `INVALID_DESIGN` `CONFLICT` `EXISTS` `BAD_DESIGN`。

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
python -m unittest discover -s tests -t .      # 74 tests OK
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

## 已知边界 / 后续

- `place_islands` / `delete_islands` 的 `force` 回退路径通过 `skipChecks_INTERNAL` 绕过解锁/区块货币检查，仍要求 footprint 不与其他岛屿重叠且地图可创建。
- HUD 的拖动与折叠为指针交互，逻辑已实现但未做自动化点击测试（位置/折叠已用 `PlayerPrefs` 持久化）；窗口分辨率变化时按 `height/1080` 缩放并自动夹回屏幕内。
- 未实现：原生蓝图字符串导入导出、存档读写（设计库为 JSON 布局，见 `knowledge/designs/`）；`undo`/`redo` 对 `force` 回退路径的岛屿放置不入撤销栈（正常路径入栈）。`undo`/`redo` 为调度式（下一 tick 生效），返回的 `can_undo/can_redo` 是调度前的栈状态；`set_camera` 以整瓦片坐标定位（世界坐标由 `GlobalTileCoordinate.ToCenter_W()` 换算）。
- mod 通过反射读游戏私有字段，游戏大版本更新后字段名可能变化；`GameVersionSupportRange` 限定 `>=1.3.0`。
- 只监听 `127.0.0.1`、拒绝网页来源的请求，但无鉴权（本机任意进程可调用）；`DisablesAchievements=true`。
- `place_buildings` 逐项执行，建筑配置使用 `definition.CreateConfiguration()` 默认值。
- 二代知识库目前有 `catalog/`（实机导出）与 `designs/`（`straight-belt-3` 示例，`verified_in_game:false` 未经实机确认）；`blueprints/` 留待后续按 `knowledge/README.md` 约定沉淀，严禁引用一代资产。
- 新增的 7 个文本/设计工具全部在 MCP 侧编排（复用既有 HTTP RPC），mod 与 HTTP RPC 列表未变；多格建筑的本地 offset 旋转假设“绕原点顺时针旋转、以锚点瓦片为轴”，游戏未运行时无法实机复核。
