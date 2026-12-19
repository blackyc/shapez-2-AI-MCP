# Shapez 2 知识库（二代专用）

> 本目录只存放 **shapez 2** 的资产；一代（shapez 1 代的 `knowledge/`、`tools/`）的任何数据、布局或工具都不混入。
> 架构沿用一代的分层：`knowledge/`（事实数据） + `tools/`（生成/校验脚本） + `tests/`，但 schema 与内容独立定义。

## 目录

```text
knowledge/
└── catalog/                     # 实机导出的建筑目录快照（tools/export_catalog.py 生成，勿手改）
    ├── buildings.json           # schema=shapez2-catalog/v1：game_version / groups / definitions / session
    ├── buildings.md             # 同一快照的可读表
    └── index.json               # 文件 sha256 索引

（后续按需新增，同样只放二代内容）
knowledge/designs/       # 二代产线设计（布局 JSON），一个设计一个目录
knowledge/blueprints/    # 二代原生蓝图（游戏内 blueprint 字符串 / 导出文件）
```

## 已有资产

| 资产 | 来源 | 说明 |
| --- | --- | --- |
| `catalog/buildings.json` | 实机 `catalog` RPC（shapez 2 `1.3.0-rc1` + mod `0.0.1`） | 当前会话可用的全部建筑组与 definition id（`place_buildings` 的 `definition` 取值来源） |

## 更新方式

```powershell
# 游戏已启动并加载存档（桥接 127.0.0.1:8765 在线）
python tools\export_catalog.py
```

- 切换游戏版本或安装内容包后重新导出，`index.json` 的 sha256 会随之变化。
- 设计/蓝图类资产后续以 `designs/<id>/design.json`（元数据）+ `layout.json`（可执行布局）+ 来源/许可说明的形式沉淀，校验脚本放 `tools/`，不得引用一代文件。
