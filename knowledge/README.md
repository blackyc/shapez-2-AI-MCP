# Shapez 2 知识库（二代专用）

> 本目录只存放 **shapez 2** 的资产；一代（shapez 1 代的 `knowledge/`、`tools/`）的任何数据、布局或工具都不混入。
> 架构沿用一代的分层：`knowledge/`（事实数据） + `tools/`（生成/校验脚本） + `tests/`，但 schema 与内容独立定义。

## 目录

```text
knowledge/
├── catalog/                     # 实机导出的建筑目录快照（tools/export_catalog.py 生成，勿手改）
│   ├── buildings.json           # schema=shapez2-catalog/v1：game_version / groups / definitions / session
│   ├── buildings.md             # 同一快照的可读表
│   └── index.json               # 文件 sha256 索引
├── designs/                     # 二代产线设计（JSON 布局），一个设计一个目录 <id>/（id 为 a-z0-9_- 的 slug）
│   ├── design.json              # 元数据：id / title / category / description / tags / created_at / size / building_count / source
│   └── layout.json              # 可执行布局：layout_version / id / size{width,height} / buildings[{x,y,z,rotation,definition}] / source
├── audit/                       # 白盒工具覆盖审计（tools/audit_game_tools.py 生成，勿手改）
│   ├── game_tools.json          # schema=shapez2-whitebox-tools/v1：C# 仿真定位 / 运行时能力族 / MCP 工具映射 / 缺口
│   └── game_tools.md            # 同一审计的可读表
└── blueprints/                  # 预留：二代原生蓝图（游戏内 blueprint 字符串 / 导出文件），暂未使用
```

## 已有资产

| 资产 | 来源 | 说明 |
| --- | --- | --- |
| `catalog/buildings.json` | 实机 `catalog` RPC（shapez 2 `1.3.0-rc1` + mod `0.0.1`） | 当前会话可用的全部建筑组与 definition id（`place_buildings` 的 `definition` 取值来源） |
| `designs/straight-belt-3/` | 手写示例（`verified_in_game:false`） | 3 格向东直线传送带（`BeltDefaultForwardInternalVariant` ×3，rotation 0），`place_design` 的格式样例 |
| `audit/game_tools.json` | 导出 C# `Game.Content` / `Game.Content.Features` + `catalog/buildings.json` + MCP 注册表 | 77 个工具仿真类（源码路径/行号）、131 个运行时定义的能力族映射、42 个 MCP 工具覆盖与 10 个可配置定义缺口；不读取媒体资产 |

## 设计（designs/）

- 坐标：局部整数网格，原点在设计最小角，`x` 向东、`y` 向南、`z` 为建筑层；`rotation` 为顺时针 0=E 1=S 2=W 3=N（与游戏 `place_buildings` 相同）。
- `layout.json` 必填字段：`layout_version`（`"1.0"`）、`size{width,height}`、`buildings[]`（每项 `definition` 非空字符串、整数 `x y z`、`rotation` 0..3、不重复、坐标在 `size` 内）。`id`/`category`/`source` 可选。
- `design.json` 为元数据（`get_design`/`list_designs` 展示与过滤用）；缺省时设计仍可读，category 取 layout 的 `category` 或 `general`。
- 用手写或 `place_design` 落盘的布局在实机验证后把 `source.verified_in_game` 改为 `true` 并注明日期/游戏版本。
- MCP 工具：`list_designs` / `get_design` / `export_design`（从实时游戏导出）/ `place_design`（预检 + 放置，`dry_run` 默认 true）。

## 更新方式

```powershell
# 游戏已启动并加载存档（桥接 127.0.0.1:8765 在线）
python tools\export_catalog.py

# 校验 designs/（无需游戏）
python tools\validate_designs.py

# 白盒工具覆盖审计（无需游戏；默认读取 SHAPEZ2_EXPORT_ROOT 或当前导出目录）
python tools\audit_game_tools.py --source-root 'E:\shapez 2\AssetRipper_export_20261223_173152'
```

- 切换游戏版本或安装内容包后重新导出，`index.json` 的 sha256 会随之变化。
- 白盒审计只把 C# 仿真类看作“工具实现”，并不假定一个仿真类等于一个运行时 definition；`generic_only` 只表示可用通用放置/连接/探测，不表示已支持专用配方、逻辑参数或列车调度。运行中可由 MCP `audit_game_tools(refresh=true)` 重新扫描。
- 设计以 `designs/<id>/design.json`（元数据）+ `layout.json`（可执行布局）+ 来源/许可说明的形式沉淀，校验脚本放 `tools/`，不得引用一代文件。
