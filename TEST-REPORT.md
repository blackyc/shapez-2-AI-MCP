# 测试与验收报告 — Shapez2-AI-MCP v0.0.1-rc

## 最新本地验证 — 2026-12-29（MCP 0.0.9 / 桥接 0.0.7，未发布）

- `python -m unittest discover -s tests -q`：**Ran 141 tests in 17.932s — OK**，退出码 0；其中新增策略/集成测试位于 `tests/test_acceleration_factory_routing.py`。
- `python mcp_server.py --self-test`：退出码 0。
- `dotnet build mod/Shapez2AIBridge/Shapez2AIBridge.csproj -c Release --no-restore -t:Rebuild -v minimal`：强制重编译成功，0 警告、0 错误，输出 `mod/Shapez2AIBridge/bin/Release/netstandard2.1/Shapez2AIBridge.dll`。
- `python tools/build_release.py`：重新生成能力矩阵与本地候选 zip（51 个包内条目，对应摘要写入包外相邻的 `.sha256` 文件）。将重建的包解压到独立临时目录后，打包的 `mcp_server.py --self-test` 退出 0，打包的离线测试 **Ran 141 tests in 19.050s — OK**、退出 0；未部署到游戏。
- 本轮由假桥及固定实时格式样本验证：加速倍率映射与自动负载策略、显式/关闭/状态 RPC 转发、八份产线一次部署、部分放置报错、孤儿级联预演/实删、删除失败不继续替换、换线后只清理本次新孤儿、A* 地面绕行、升降桥完整连通/上层占用拒绝/实铺。
- 运行目录与导出定义中没有确认到可独立调用的传送带发射器 ID，故自动回退使用升降桥并列为限制；没有把未确认的设备写入工具或交付。
- **未覆盖**：本轮未部署新 DLL 到运行中的游戏，127.0.0.1:8765 无可用桥接；未做实机 UI 点击/速度效果/游戏帧率、实际批量建厂吞吐、旧存档回归或任意三维布线最优性验证。C# 编译通过不等于实机行为通过。下方为 2026-12-27 历史基线记录，不冒作本轮结果。

## 历史基线 — 2026-12-27 本地验证

日期：2026-12-27（Asia/Shanghai）。候选版 `0.0.1`；MCP 实现 `0.0.8`；桥接 `0.0.6`。仅记录实际执行过的检查；本报告不是公开发布或许可变更记录。

## 离线自动验证

- 命令：`$env:PYTHONIOENCODING="utf-8"; python -m unittest discover -s tests -v`。结果：**Ran 127 tests in 9.577s — OK**，退出码 0。
- 命令：`python -m py_compile mcp_server.py world_view.py designs.py game_capabilities.py machine_routes.py shape_recipes.py signal_devices.py tools/build_release.py`。结果：退出码 0。
- 单元测试覆盖：MCP 协议/注册表、规划器、孤儿/出口预检、能力目录、形状配方、机器和切割器路线、只读信号证据、版本元数据及其错误分支。这些使用假桥或固定样本，不等同实机验证。
- 白盒/运行快照：67 组、131 定义、77 个白盒工具仿真类；MCP 51 工具。分类计数由生成脚本和构建脚本交叉核对。
- 桥接：`dotnet build mod/Shapez2AIBridge/Shapez2AIBridge.csproj -c Release --no-restore -v minimal`，0 警告 0 错误，输出 `Shapez2AIBridge.dll`（90624 字节）。

## 发行包与安装验证

- 发行构建从白名单收集源码、桥接 Release DLL、知识快照、许可与文档，在包内写入 `RELEASE-MANIFEST.json`（SHA-256），包外写对应 zip 的 `.sha256`；确定性校验以最终包实际摘要为准。
- 将最终 zip 解压到独立临时目录，逐项核对包内清单摘要与文件大小；在解压目录运行打包的 `mcp_server.py --self-test` 和离线测试，不依赖工作区。
- 安装脚本在游戏运行时拒绝覆盖已加载 DLL；停止本次启动的游戏后，从最终解压目录运行 `install_mod.ps1`，安装的 DLL 与 manifest 版本可由重新启动后的桥接回报核对。

## 本地实机 MCP 验证

环境：Windows；shapez 2 `1.3.0-rc1`；MCP 客户端通过真实子进程 stdio 启动**解压的发行包**服务器，`PYTHONIOENCODING=utf-8`、`SHAPEZ2_AI_CLIENT=ReleaseSmoke`；桥接只监听 `127.0.0.1:8765`。此轮只做观察、查询和规划，不放置/删除建筑、不保存改动。

| 检查 | 实际结果 |
| --- | --- |
| 初始化与发现 | `initialize` 返回 `name=shapez2-ai, version=0.0.1, implementationVersion=0.0.8`；`tools/list` 返回 51 个工具。 |
| 实时桥接 | `shapez2_status`：`bridge.ok=true`、`version=0.0.6`、`pump_attached=true`；游戏 `pong=true`、`mod_version=0.0.6`、`client_connected=true`、`client=ReleaseSmoke`；HUD 已连接。 |
| 白盒审计 | `audit_game_tools`：`release_version=0.0.1`、`server_version=0.0.8`；77 白盒工具仿真、67 组、131 定义、51 MCP 工具、8 类、未归类运行组 0。 |
| 实时解锁叠加 | `find_game_tools({"group":"CutterDefaultVariant","live":true})` 命中 1 组；当前档位 `available=false`、共 14/67 组可用。静态专用模型仍可查，但这不表示该档位能直接建造切割器。 |
| 形状查询 | `query_shape_recipe`：四部件 `RbRuRbRu` 顺时针 `amount=1` 得到 `RuRbRuRb`；完整切割 `CrCrCrCu` 取右侧得到 `CrCr----`。这些是白盒算术结果，不是放置或产量结果。 |
| 小型配方 | `plan_shape_recipe` 指定目标 `CrCr----`、调用方提供实际地图缓存中存在的资源形状 `CrCrCrCu`、`colors=[]`：`ok=true, reachable=true`，用 2 步（提取 `CrCrCrCu` → `cut_full_right`）到达；返回明确标注抽象配方，解锁、端口、放置和速率另检。 |
| 实时目标与边界 | `plan_goal_recipes` 省略 `goals`，`goal_source` 为实时桥接 `get_goals`；返回活动目标 3/总计 5，`resource_source=caller`，使用 `CrCrCrCu`、`CuCuCuCu`、`RbRuRbRu`、`RuRuRuRu`、无颜色、最多 4 步/300 状态。三个目标均为 `no_recipe_path`；`get_goals` 仍能读到 `Milestone_FluidPainting` 未完成目标。这是有界搜索未找到配方，不是游戏无解或已通关结论。 |

本轮真实 stdio 冒烟共检查 8 个业务调用（status、audit、find、rotate、cut、plan_shape_recipe、plan_goal_recipes、get_goals；另加协议初始化/发现），全部工具调用 `isError=false`，无 JSON-RPC 错误，进程正常回收。原始返回保存在开发目录 `.workbuddy/release_mcp_smoke_result.json`，不属于发行包。游戏存档与运行中的工厂未由测试改写。

## 未覆盖与解释边界

- 自动化测试不证明每个矿格都会实际生产、每种工厂产能或任意组合都可加工；实际结果需按 `CAPABILITY-MATRIX.md` 的边界与游戏运行反馈核对。白盒审计与 MCP 冒烟不等于逐机器实机铺建验收。
- 本轮实机冒烟仅覆盖查询与规划，不包含通过发行包实铺完整、镜像、半切工厂或达到新里程碑；专用路线有离线测试与实时端口读回，几何/仿真正确性仍应按目标版本反馈核对。
- Display / Controlled Signal Receiver 只验证回读，不包含配置写入或发信号；其运行时值缺失或旧配置不写回游戏。
- 规划器不支持任意多层多色复杂形状、剥漆/混色比例、复杂分层和完整工厂布线；`no_recipe_path` 表示有界模型没有找到步骤，不是对全游戏可达性的证明。
- 桥接目标为游戏 `1.3.0-rc1` 环境，未验证其他游戏版本。
- 本候选未提交到公共仓库、未 push、未发布到发行页。
