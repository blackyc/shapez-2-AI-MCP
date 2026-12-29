# Shapez 2 AI MCP

面向 shapez 2 `1.3.0-rc1` 的本地 AI 控制层：游戏内 C# 桥接 mod、仅监听回环地址的 HTTP RPC、零第三方依赖的 Python MCP stdio 服务器，以及二代专用形状/机器能力目录。

- 作者：blackyc
- 许可：[MITNC-1.0](LICENSE)（source-available，不是 OSI 开源许可）
- 当前状态：**v0.0.1 发布候选（仅本地验收，未发布）**
- 版本关系：对外候选版 `0.0.1`；本工作区 MCP 实现 `0.0.9`（55 个工具）、桥接 mod `0.0.7`。三个编号用途不同，不表示实现版本回退。
- 安装包命名：`Shapez2-AI-MCP-v0.0.1.zip`。

## 它能做什么

默认用文本和结构化数据观察、规划、放置和检查工厂，截图只用于纯视觉疑点。桥接只绑定 `127.0.0.1`，不需要外部账号或云端服务。

| 领域 | 能力与入口 |
| --- | --- |
| 世界与库存 | `shapez2_status`、`get_game_state`、`list_buildings`、`inspect_tile`、`render_map`、`get_goals`、`get_hub_slots`、`get_resources`、`capture_screenshot` |
| 放置与设计库 | `place_buildings`、`delete_buildings`、`place_islands`、`delete_islands`、`list_designs`、`get_design`、`export_design`、`place_design`；保存与撤销 `save_game`、`undo`、`redo` |
| 布线规划 | `build_path`、`plan_bus`、`plan_merge`、`plan_split`、`plan_parallel_line`、`plan_overpass`；同层传送带/管道、转弯、汇流/分流、出口保护及自动升降跨线 |
| 并行产线与调整 | `plan_line_array`、`adjust_lines`、`cleanup_orphans`；按需求/单线产能复制完整蓝图并一次批量部署，删旧线后部署新线并自动清理由此产生的旧残余 |
| 模拟加速 | `set_acceleration`；AI 按生产/搭建/诊断/测量负载自动或明确选择 2x/5x/10x，HUD 箭头手动循环，关闭时恢复玩家原速度 |
| 连接与诊断 | `check_connections`、`probe_flow`、`measure_throughput`、`trace_flow`、`analyze_shape`；孤儿端点、出口旁路冲突、断流定位和实测吞吐 |
| 形状配方 | `get_shape_legend`、`query_shape_recipe`、`plan_shape_recipe`、`plan_goal_recipes`；根据库存部件和可用颜色规划小型生产步骤 |
| 加工机器 | `plan_machine_connection`、`plan_extractor_connection`、`plan_cutter`；提取器/加工机端口路线与完整、镜像、半切专用方案 |
| 信号设备只读 | `inspect_display`、`inspect_controlled_signal_receiver`；回读真实运行时信号，不能改配置 |
| 自审计 | `audit_game_tools`、`find_game_tools`；查询白盒仿真、运行时目录与 MCP 覆盖矩阵，可按本机解锁状态筛选 |

完整工具入口、用法、状态、限制和验证方法见 [CAPABILITY-MATRIX.md](CAPABILITY-MATRIX.md)。机器可读快照位于 `knowledge/capabilities/game_tools.json` 和 `knowledge/audit/game_tools.json`。

## 安装与快速开始（Windows）

环境：Windows、Python 3.8+（只用标准库，无需 pip 安装）。游戏内 mod 针对 shapez 2 `1.3.0-rc1`；其他版本请先核对 API 兼容性。

1. 解压 `Shapez2-AI-MCP-v0.0.1.zip`，在 PowerShell 进入解压后的目录。
2. 确认游戏已关闭，运行 `powershell -ExecutionPolicy Bypass -File .\install_mod.ps1`。发行包带已构建的 `Shapez2AIBridge.dll` 和同版本 manifest；脚本会复制到 `%USERPROFILE%\AppData\LocalLow\Tobspr Games\shapez 2\mods\Shapez2AIBridge`。只有从源码重编才加 `-Build`，并确保游戏 Managed 目录路径正确。
3. 启动 shapez 2 并进入一个存档。用浏览器或 `curl.exe http://127.0.0.1:8765/api/health` 检查 `ok` 和 `pump_attached`。
4. 将 `mcp_config.example.json` 的路径改为实际解压位置，在 MCP 客户端注册 `shapez2-ai`。例如命令 `python`、参数为 `<解压目录>\mcp_server.py`。
5. 先调 `shapez2_status`，再调 `find_game_tools({"query":"切割"})` 或 `get_game_state`。MCP 启动后定时发心跳，游戏 HUD 显示连接状态。

直接自检（不需要 MCP 客户端或游戏）：

```powershell
$env:PYTHONIOENCODING = "utf-8"
python mcp_server.py --self-test
python -m unittest discover -s tests -q
```

环境变量：`SHAPEZ2_BRIDGE_URL`（默认 `http://127.0.0.1:8765`）、`SHAPEZ2_AI_TIMEOUT`（秒，默认 15）、`SHAPEZ2_AI_CLIENT`（HUD 客户端名）。游戏内可用 `SHAPEZ2_AI_PORT` 或 DLL 同目录 `bridge_config.json` 的 `{"port":8765}` 修改桥接端口。

## 常用工作流

1. **查能力再放置**：`find_game_tools` 查询组名/用途/解锁情况，`get_building_info` 确认 definition、端口和方向，`inspect_tile` 或 `get_island_tiles` 查地形。
2. **先规划后实铺**：`build_path` / `plan_*` 默认试算；`plan_cutter`、`plan_extractor_connection`、`plan_machine_connection` 提供机器入口到出口的路线。规划结果含实体、端口与冲突；实铺前会检查孤儿和出口占位。体量大的步骤先 `dry_run:true`，确认后给 `dry_run:false`。
2. **先规划后实铺**：`build_path` / `plan_*` 默认试算；`plan_cutter`、`plan_extractor_connection`、`plan_machine_connection` 提供机器入口到出口的路线。普通地面布线先按端口朝向绕开模块和占用出口；被困住时自动尝试升降桥，不会为绕开一个出口而堵住另一个出口。规划结果含实体、端口与冲突；实铺前会检查孤儿和出口占位。体量大的步骤先 `dry_run:true`，确认后给 `dry_run:false`。
3. **检查真实连接**：`check_connections` 区分有向连接、开口方向和孤儿端点；`trace_flow` / `probe_flow` / `measure_throughput` 检查运行中输送与产量。规划和几何预检不能替代成品吞吐验证。
3. **并行起线与换型**：先建立并验证一条完整产线蓝图，再以 `plan_line_array` 的 `demand + capacity_per_line`（或 `count + step`）一次预检并部署多份，例如 `count:8`。需求形状改变时用 `adjust_lines` 指定旧机器/传送带 ID 和新蓝图；预检先忽略旧占位，实铺先删后建。删除/替换后，只对原本连通、因本次调整才失去连接的旧残余自动级联清理；既有孤儿、其他产线和本次新部署均保留。大范围遗留垃圾由 `cleanup_orphans` 明确清理，默认只预览。
4. **检查真实连接**：`check_connections` 区分有向连接、开口方向和孤儿端点；`trace_flow` / `probe_flow` / `measure_throughput` 检查运行中输送与产量。规划和几何预检不能替代成品吞吐验证。
5. **速度与保存**：生产等待或大图运算可用 `set_acceleration`；测量吞吐前切 `mode=measure` 或 `off`，关闭会恢复加速前基准速度。保存用 `save_game`；撤销用 `undo` / `redo`。独立试验不要占用既有产线端口或让临时原件遮住出口。

`place_buildings` 是底层逐个放置函数：可能部分成功，成功后也不证明输入完整、端口连通或产物正确。需要可验证连接时使用专用规划器及其默认保护，不要用 `allow_open_ends` 或 `force` 掩盖缺口。

## 能力边界（请按用途选择）

- **切割器**：`plan_cutter` 支持 `full`、`full_mirrored`、`half`，以实时建筑信息决定左/右输出和旋转。完整切割产物方向由 `ShapeOperationCut` 白盒模型给出；半切只保留右侧输出，左侧丢弃；静态结果是模型预期，不是实机吞吐保证。
- **形状配方**：适用于小型、少量步骤、可查询库存颜色的形状；纯旋转在四部件库存形状上是整形状 CW/CCW；半部分旋转器不是整形状翻转。发行包不携带开发目录的临时资源缓存，调用 `plan_shape_recipe` / `plan_goal_recipes` 请显式传入 `resources` 和要使用的 `colors`；`plan_goal_recipes` 省略 `goals` 时会从在线桥接读取当前目标。配方不承诺任意多层/多色复杂形状最优解，也不替工厂布总管。
- **提取器与机器连接**：矿格结果来自实时资源扫描与端口几何，资源边界内不等于该格确实会被提取器采集；必须核对运行时反馈或产量。
- **Display / Controlled Signal Receiver**：游戏没有持久、可写且可默认重试的配置接口，因此只提供带源码依据的只读回读。不能改频道、显示内容或把“读取某频道信号”当作改写控制配置。
- **均匀涂色**：当前专用配方只对允许着色的单层均匀部件建模；剥漆、混色比例、复杂分层不承诺。
- **未适配能力**：通用放置/删除可操作很多机器，不代表自带其业务配置或仿真求解器。`find_game_tools` 返回中的缺口、阻塞项和解锁标记优先于工具名推断。
- **桥接原生入口**：底层 HTTP RPC 仍可直接调用；其参数不是 MCP 稳定接口。客户端应优先用 `mcp_server.py`。
- **加速语义**：加速是桥接层覆盖倍率，不修改存档或游戏基础设置；不会取消暂停，也不会把玩家原本高于倍率的速度降下来。`mode=auto/workload` 是 AI 显式发起的策略选择，不是后台无人值守插件。HUD 箭头循环三个加速档：`》`=2x、`》》`=5x、`》》》`=10x；尚未开启时单箭头显示为较暗的待机状态，点击后进入 2x。测量/检查负载选择关闭以保证读数可比。
- **自动布线边界**：A* 地面绕行与升降桥只改写本次工具调用请求的路线，默认 `dry_run:true`；它不自动搬迁机器或改端口。升降桥回退用于 z=0 的同向直线无法从地面绕开时，桥面在 z=1；两端的入口/出口格、升降柱和桥面都必须在实时预检中可建造且不占用其他设备出口。任一端格被占、目标端口层不同或没有空闲地形时仍会安全拒绝。当前导出白盒与运行目录没有可确认的“传送带发射器”建筑定义，因此没有捏造其 ID；使用的是已确认的 `Lift1UpForwardInternalVariant` / `Lift1DownForwardInternalVariant` 升降跨线。
- **批量克隆边界**：`plan_line_array` 复制调用者提供的完整建筑模板（最多 64 份、4096 个放置项，单次 `place_buildings`），不从工艺需求自动求解机器配比或凭空生成 IO 连接。`capacity_per_line` 应由实测或明确名义值提供；若任一项放置失败会报告 `PLACEMENT_PARTIAL`，调用者须检查现场。`adjust_lines` 是显式两阶段操作，不提供事务回滚。

## 验证与限制

本次候选的自动化验证、安装包校验、实机 MCP 验证及未覆盖项统一记录在 [TEST-REPORT.md](TEST-REPORT.md)。没有运行过的检查不会标成通过。该报告描述本地证据，不表示游戏/模组对所有版本兼容。

## 发布资料与维护

- `VERSION`、`RELEASE.json`：产品候选版与实现版本。
- `CHANGELOG.md`：按用户可见能力列变更；历史版本实现编号不等于产品发布编号。
- `CAPABILITY-MATRIX.md`：由已保存快照生成，逐组列出专用支持、通用兜底、配置与解锁边界。
- `tests/`：离线单元测试；实机部署后用 MCP 调真实游戏进行冒烟。
- `tools/audit_game_tools.py`：读取 C# 导出仿真，生成白盒审计；不读取媒体、不执行外部代码。
- `tools/build_capability_catalog.py`：合并注册工具、白盒证据与运行目录，生成能力目录。
- `tools/build_release.py`：核对版本、生成能力矩阵并打出可校验 zip。

## 目录

```text
mcp_server.py              MCP stdio 与工具路由
world_view.py              端口几何、连接/孤儿/出口冲突、文本地图
designs.py                 本地设计库
game_capabilities.py       工具说明、阻塞项、能力目录生成
machine_routes.py          加工机端口、切割器与连接路线
route_engine.py            带朝向的障碍感知 A* 地面绕行
factory.py                 批量克隆、放置项校验与安全上限
acceleration.py            AI 模拟倍率策略与工作量分类
shape_recipes.py           形状解码、库存配方搜索与规划
signal_devices.py          信号设备只读证据
mod/Shapez2AIBridge/       桥接源码、manifest、Release DLL
knowledge/                 目录、设计、白盒审计与能力矩阵快照
tools/                     快照生成、审计与发行构建脚本
tests/                     离线测试
```

MITNC-1.0 的完整条款以随包 `LICENSE` 为准。此候选只用于本地安装与验收，尚未发布到任何公共仓库或发行页。
