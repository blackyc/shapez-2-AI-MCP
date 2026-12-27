#!/usr/bin/env python3
"""Machine-readable guide to Shapez 2 gameplay tools and their MCP support.

The runtime catalog decides which building groups/definitions exist. Curated
plain-language notes explain purpose and usage; explicit support levels prevent
generic placement from being mistaken for a recipe or configuration API.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parent
DEFAULT_PATH = ROOT / "knowledge" / "capabilities" / "game_tools.json"
SCHEMA = "shapez2-capability-guide/v1"

GENERIC_TOOLS = ["get_building_info", "place_buildings", "delete_buildings", "check_connections", "probe_flow"]
DIRECT_TOOLS = {
    "BeltDefaultVariant": ("dedicated_geometry_plus_generic", ["build_path", "plan_bus"]),
    "BeltPortSenderVariant": ("dedicated_route_plus_generic", ["build_path"]),
    "BeltPortReceiverVariant": ("dedicated_route_plus_generic", ["build_path"]),
    "Lift1LayerVariant": ("dedicated_geometry_plus_generic", ["build_path"]),
    "Lift2LayerVariant": ("dedicated_geometry_plus_generic", ["build_path"]),
    "Merger2To1Variant": ("dedicated_geometry_plus_generic", ["plan_merge", "plan_parallel_line"]),
    "Merger3To1Variant": ("dedicated_geometry_plus_generic", ["plan_merge"]),
    "MergerTShapeVariant": ("dedicated_geometry_plus_generic", ["plan_merge"]),
    "Splitter1To2Variant": ("dedicated_geometry_plus_generic", ["plan_split", "plan_parallel_line"]),
    "Splitter1To3Variant": ("dedicated_geometry_plus_generic", ["plan_split"]),
    "SplitterTShapeVariant": ("dedicated_geometry_plus_generic", ["plan_split"]),
    "SplitterOverflowVariant": ("dedicated_geometry_plus_generic", ["plan_split"]),
    "PipeDefaultVariant": ("dedicated_geometry_plus_generic", ["build_path", "plan_bus"]),
    "Pipe1LayerVariant": ("dedicated_geometry_plus_generic", ["plan_overpass"]),
    "Pipe2LayerVariant": ("dedicated_geometry_plus_generic", ["plan_overpass"]),
    "ExtractorDefaultVariant": ("dedicated_route_and_recipe_model", ["plan_extractor_connection", "plan_machine_connection", "plan_shape_recipe", "plan_goal_recipes", "query_shape_recipe"]),
    "CutterDefaultVariant": ("dedicated_cutter_route_and_shape_oracle", ["plan_cutter", "plan_machine_connection", "query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes"]),
    "CutterHalfVariant": ("dedicated_cutter_route_and_shape_oracle", ["plan_cutter", "plan_machine_connection", "query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes"]),
    "RotatorOneQuadVariant": ("dedicated_recipe_model", ["query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes", "plan_machine_connection"]),
    "RotatorOneQuadCCWVariant": ("dedicated_recipe_model", ["query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes", "plan_machine_connection"]),
    "PainterDefaultVariant": ("dedicated_recipe_model", ["query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes"]),
    "StackerStraightVariant": ("dedicated_recipe_model", ["query_shape_recipe", "plan_shape_recipe", "plan_goal_recipes", "plan_machine_connection"]),
    "DisplayDefaultVariant": ("dedicated_readback_only", ["inspect_display"]),
    "ControlledSignalReceiverVariant": ("dedicated_readback_only", ["inspect_controlled_signal_receiver"]),
}
SUPPORT_BLOCKERS = {
    "ExtractorDefaultVariant": ["resource_patch_lookup_is_not_runtime_production_proof", "recipe_steps_do_not_route_full_factory"],
    "CutterDefaultVariant": ["mixed_feed_quadrants_not_solver_inputs", "recipe_steps_do_not_route_full_factory"],
    "CutterHalfVariant": ["left_half_is_discarded_only_right_output_is_routed", "recipe_steps_do_not_route_full_factory"],
    "RotatorOneQuadVariant": ["recipe_model_is_separate_from_runtime_output_verification"],
    "RotatorOneQuadCCWVariant": ["recipe_model_is_separate_from_runtime_output_verification"],
    "PainterDefaultVariant": ["recipe_model_covers_uniform_single_layer_paint_only", "fluid_connection_not_planned_by_recipe_model"],
    "StackerStraightVariant": ["recipe_model_and_routing_are_not_runtime_product_verification"],
    "DisplayDefaultVariant": ["readback_only_no_supported_configuration_or_signal_write"],
    "ControlledSignalReceiverVariant": ["readback_only_legacy_ChannelId_does_not_retarget_simulation", "no_signal_or_channel_write_tool"],
}
ANNOTATION = {
    "BeltDefaultVariant": (True, "基础传送带；批注：传送带还要连接切割、合成等上下游工具，不只是铺线。"),
    "CutterDefaultVariant": (True, "已适配完整/镜像切割的定向布线、形状代数与目标配方；实机输出验证范围见使用说明。"),
    "CutterHalfVariant": (True, "已适配半切割定向布线；丢弃左半，仅规划右侧物品输出。"),
    "DisplayDefaultVariant": (True, "已适配 DisplayDefault 的运行信号只读回读；无受支持的可写配置，不能承诺配置写入。"),
    "ExtractorDefaultVariant": (True, "已适配形状目标配方与提取器到下游的定向布线；矿脉查询不保证落点有效生产。"),
    "ControlledSignalReceiverVariant": (True, "已适配普通/镜像变体只读回读；旧 ChannelId 不控制模拟，不提供写入。"),
}

# group id, Chinese label, purpose, typical operation, tags
_GUIDES = [
("BeltDefaultVariant","基础传送带","在物品输入端和输出端之间搬运一个物品；Forward 直行、Left 左弯、Mirrored 镜像左弯。","先用 get_building_info 核对端口和旋转，再用 build_path 规划运送路线；连接加工机前后用 check_connections/trace_flow 核对。","item transport belt merge split"),
("BeltFilterDefaultVariant","传送带过滤器","按过滤条件放行或拦截经过的物品，是传送带上的分类分流节点。","先查看定义和配置字段；当前仅能放置、删除和探测，过滤条件配置须走游戏内界面。","item filter sorter"),
("BeltPortReceiverVariant","空间带接收端","把空间带上的物品包接回本平台，输出到相邻传送带。","先确认 Hub/平台的真实端口方向，再用通用放置；空间路径规划和交付不能由普通 build_path 保证。","space belt receiver hub"),
("BeltPortSenderVariant","空间带发送端","把本平台传送带上的物品送入空间带，需要上游带尾和可用空间出口。","用 build_path 布置到发送端的上游带，核对真實出口后通用放置；空间轨道须另行确认。","space belt sender hub"),
("BeltReaderDefaultVariant","传送带读取器","读取经过物品的形状或数量并产生信号，属于物品到信号的桥。","放置并核对接线与朝向；当前不能写入筛选或读取目标信号。","belt signal reader sensor"),
("ButtonDefaultVariant","按钮","玩家手动输入信号，是可配置的逻辑输入源。","使用通用放置；按钮值/行为参数的读写目前没有专用工具。","button input signal"),
("ConstantSignalDefaultVariant","常量信号","持续输出一个固定信号值，是可配置的逻辑常量源。","使用通用放置；常量值的读取与设置目前没有专用工具。","constant signal logic input"),
("CrystalGeneratorDefaultVariant","晶体生成器","在形状加工中形成晶体部件的工具，是按输入形状产生新部件的加工节点。","先确认输入输出端与所需形状，再放置；形状/配方正确性须游戏内验证。","shape processing crystal"),
("CutterDefaultVariant","完整切割器","输入形状切成完整左右半片，两个输出同时送出；rotation 改变占地和端口方向，不改变象限切法。","用 query_shape_recipe 的 cut/full 查询产物；plan_cutter 指定 mode=full/full_mirrored、rotation、feed_from 与 outputs 角色 left/right，先 dry_run 再实铺。","shape processing cutter split mirrored"),
("CutterHalfVariant","半切割器","仍按固定象限切分，但丢弃左半并只输出右侧半片，不产生第二个物品输出。","用 query_shape_recipe 的 cut/half 查询；plan_cutter mode=half 只允许右侧输出，rotation 用于定向。","shape processing cutter half discard right"),
("DisplayDefaultVariant","单格显示器","一格信号显示器；DisplaySimulation.LastInput 来自输入 conductor，无独立建筑配置。","inspect_display 只读回读 LastInput、类型和真实值；无受支持的写配置或发信号工具，不把旧配置或显示颜色当作已适配。","signal display screen 1x1"),
("Display2x2Variant","2x2 显示器","占 2x2 格的信号显示阵列，用于显示多位或多灯信息。","通用放置与连接探测；多位信号含义、颜色和显示配置尚未适配。","signal display screen"),
("Display3x3Variant","3x3 显示器","占 3x3 格的信号显示阵列，用于更大或更复杂的信息显示。","通用放置与连接探测；显示配置和信号编码尚未适配。","signal display screen"),
("ExtractorDefaultVariant","形状提取器","从有效矿脉提取原矿形状；资源范围命中不等于该格可生产。","plan_shape_recipe / plan_goal_recipes 生成抽象配方；plan_extractor_connection 检查资源范围与单条定向输送，支持 dry_run 实铺。实机确认生产仍需 probe_flow。","extract miner resource shape recipe"),
("FluidPortReceiverVariant","空间流体接收端","把空间流体包接回当前平台的流体网络。","确认平台端口与网络后用通用放置；需要真实端点和网络验证，普通管道规划不保证跨岛交付。","fluid space receiver hub"),
("FluidPortSenderVariant","空间流体发送端","把平台流体网络中的流体送入空间管道。","先确认泵/管网络及可用出口再通用放置；空间路径须按真实连接器核实。","fluid space sender hub"),
("FluidStorageDefaultVariant","流体存储罐","缓存一种流体并平衡输入输出流量，是多段流体管线的缓冲节点。","通用放置并接管道；储罐容量、当前流体和内部控制配置当前不能回读/写入。","fluid tank buffer storage"),
("HalvesSwapperDefaultVariant","半片交换器","把形状两侧半片交换位置，用于调整形状排布而不只是旋转。","核对输入输出与方向后通用放置；结果形状须用游戏内产物或专用分析验证。","shape halves swap mirror"),
("LabelDefaultVariant","标签","显示玩家自定义文字，用于地图说明；文字是玩家配置数据。","通用放置；目前不能读写标签文字和样式。","sign label text display"),
("Lift1LayerVariant","跨一层升降带","把物品向相邻建筑层升高或降低一层，含直行、倒向和转弯镜像变体。","用 build_path 选择 lift 或 plan_merge 的多层连接规划；先用 inspect_tile 核对层号和端口。","belt lift layer vertical"),
("Lift2LayerVariant","跨两层升降带","把物品跨两层升高或降低，跨线时比连续单层升降更直接。","用 build_path 的 lift2 或相关多层规划；确认起落层和端点连接后才能实铺。","belt lift layer vertical"),
("LogicGateAndVariant","逻辑与门","两个输入都为真才输出真，处理布尔的与运算。","通用放置并接线；目前没有逻辑值设置、真值验证或信号网络求解。","signal logic boolean and"),
("LogicGateCompareVariant","逻辑比较门","比较两个信号并输出真假，可配置比较条件。","通用放置；比较条件不可通过专用工具读写，结果需游戏内验证。","signal logic compare"),
("LogicGateIfVariant","条件门/If","按控制信号选择其中一个输入通过，类似选择器。","通用放置并接线；选择的语义和信号值没有专用配置/验证。","signal logic mux select"),
("LogicGateNotVariant","逻辑非门","对布尔输入取反。","通用放置并接线；信号求值不在当前 MCP 能力内。","signal logic boolean not"),
("LogicGateOrVariant","逻辑或门","任一输入为真就输出真。","通用放置并接线；尚无逻辑求值工具。","signal logic boolean or"),
("LogicGateXOrVariant","逻辑异或门","两个输入不同才输出真。","通用放置并接线；尚无逻辑求值工具。","signal logic boolean xor"),
("Merger2To1Variant","二合一合流器","把两条输入带合到一条输出带，带内部轮转/择优。","用 get_building_info 确认方向，再用 plan_merge 或 plan_parallel_line 规划；普通铺线不能代替合流规划。","item belt merge"),
("Merger3To1Variant","三合一合流器","把三路输入合到一路，适合并线前的汇聚。","用 plan_merge 核对端口与规划结果后实铺；若规划器不支持该外形则退回通用放置。","item belt merge"),
("MergerTShapeVariant","T 形合流器","三方向 T 形节点，用于一侧汇入或支路的物品合流。","用 plan_merge 生成；核对端口端口角色后通用方式验证。","item belt merge t shape"),
("MixerDefaultVariant","流体混合器","按比例混合输入流体形成新流体，配比与颜色是加工配方数据。","通用放置并接管道；混合配方、比例和输出流体无法由当前工具设置或验证。","fluid mix recipe color"),
("PainterDefaultVariant","涂色机","给形状的一层涂上流体颜色；本配方模型仅覆盖均匀单层染色，不规划实际供液网络。","query_shape_recipe 的 paint 或 plan_shape_recipe 支持颜色字母；实际连接、供液、方向与运行产物仍需单独验证，不承诺自动接入。","shape paint color fluid recipe"),
("PinPusherDefaultVariant","图钉推入器","把形状上的图钉状态改变/推出，是形状部件加工工具。","核对输入输出后通用放置；变换结果需实测，尚无专用配方校验。","shape processing pin"),
("Pipe1LayerVariant","跨一层管道","将流体管道升/降一层，包含直行与弯道镜像。","用 plan_overpass 或 build_path 规划普通路径；阀/流量控制仍需游戏内验证。","fluid pipe lift layer"),
("Pipe2LayerVariant","跨两层管道","将流体管道跨两层升高或降低。","用 plan_overpass 核对过线；实际连通需 check_connections/flow 探针。","fluid pipe lift layer"),
("PipeDefaultVariant","基础管道","运输流体并支持直管、弯管、三通、交叉及升降部件；网络连接由真实接头决定。","普通直/弯段用 build_path，成组与过线用 plan_bus/plan_overpass；不得用同名流体混成一种。","fluid pipe transport junction cross"),
("PipeGateDefaultVariant","管道阀门","控制流体是否通过，可带信号或配置开关。","通用放置；阀值/开关读写和流量验证不完整，复杂流体配置须显式补齐。","fluid valve gate control"),
("PumpDefaultVariant","流体泵","从资源矿提取流体并推入管道网络，是流体线起点。","用 get_resources/get_extraction_spots 确认流体矿，再通用放置泵和管；资源自动接入当前靠实机验证。","fluid extract pump resource"),
("RotatorHalfVariant","半旋转器","把形状的一半旋转一个直角，用于改变半片朝向。","通用放置；当前没有旋转结果预测或专用验证。","shape rotate half"),
("RotatorOneQuadCCWVariant","逆时针 90° 旋转器","将整个形状逆时针旋转一个象限。","query_shape_recipe rotate amount=-1 预测形状，plan_shape_recipe 生成抽象步骤；端口定向另行 plan_machine_connection，运行产物由 probe_flow 核对。","shape rotate ccw recipe"),
("RotatorOneQuadVariant","顺时针 90° 旋转器","将整个形状顺时针旋转一个象限。","query_shape_recipe rotate amount=1 预测形状，plan_shape_recipe 生成抽象步骤；端口定向另行 plan_machine_connection，运行产物由 probe_flow 核对。","shape rotate cw recipe"),
("SandboxFluidProducerDefaultVariant","沙箱流体生产源","沙箱/测试模式下直接产生一种流体，可配置流体种类。","通用放置；需要专用参数写入和只读回显才能仅由 AI 独立配置。","sandbox creative source fluid"),
("SandboxItemProducerDefaultVariant","沙箱物品生产源","沙箱/测试模式下直接产生指定形状，可配置形状码/定义。","通用放置；形状参数、产量设置与回读尚无专用接口。","sandbox creative source shape"),
("Splitter1To2Variant","一分二分流器","一条输入轮流分到两个输出，是持续并行线的基础。","用 plan_split/plan_parallel_line 规划经过入口和出口；RoundRobin 分流后仍须测吞吐和连接。","item belt split round robin"),
("Splitter1To3Variant","一分三分流器","一条输入轮流分到三个输出，用于三路并行。","用 plan_split 核对三输出；当前支持端口形状有限，不能保证所有变体。","item belt split"),
("SplitterTShapeVariant","T 形分流器","T 形三方向节点，用于主路出支路或并扩。","用 plan_split 规划；方向/端口不符时通用放置并检查。","item belt split t shape"),
("StackerDefaultVariant","堆叠器","把下层和上层两份形状叠成一个多层形状；两输入不在同一层。","先解码目标形状与层数，再读取堆叠器端口（下层 receiver0、上层 receiver1）；当前通用放置可建，专用构建与产物验证尚未完成。","shape processing stack layers"),
("StackerStraightVariant","直线堆叠器","下层先放、上层后叠；直线堆叠器是本配方模型选择的机器。","用 query_shape_recipe action=stack 或 plan_shape_recipe 预测层序；plan_machine_connection 可定向连接已核实的下层/上层端口，跨 z 预检仍须显式支持。","shape processing stack layers straight recipe"),
("TrashDefaultVariant","垃圾桶","销毁送入的产物或多余物品、流体，是清理节点。","通用放置并接入要清理的输出；只能确认连接，无法保证运行时确实销毁期望物品。","trash void delete"),
("VirtualAnalyzerDefaultVariant","虚拟分析器","加工机虚拟输出侧的读取/分析变体，用于内部形状流而非普通独立建筑。","只通过目录说明与只读查询暴露；尝试通用放置可能被游戏拒绝。","virtual shape analyzer internal"),
("VirtualHalfCutterDefaultVariant","虚拟半切割输出","半切割加工的虚拟内部输出变体。","不把虚拟变体当作玩家可直接调用的独立切割机；需要时从真实玩家的 CutterHalf 变体操作。","virtual shape cutter internal"),
("VirtualPainterDefaultVariant","虚拟涂色输出","涂色加工的虚拟内部输出变体。","保留目录解释；独立涂色请查真实 Painter 组。","virtual shape painter internal"),
("VirtualPinPusherDefaultVariant","虚拟图钉推入输出","图钉加工的虚拟内部输出变体。","保留目录解释；实际放置以游戏准入为准。","virtual shape pin internal"),
("VirtualRotatorDefaultVariant","虚拟顺时针旋转输出","旋转加工的虚拟内部输出变体。","保留目录解释；独立旋转请查真实 RotatorOneQuad 组。","virtual shape rotate internal"),
("VirtualRotatorCCWVariant","虚拟逆时针旋转输出","逆时针旋转加工的虚拟内部输出变体。","保留目录解释；独立旋转请查真实 CCW 组。","virtual shape rotate internal"),
("VirtualStackerDefaultVariant","虚拟堆叠输出","堆叠加工的虚拟内部输出变体。","保留目录解释；独立堆叠请查真实 Stacker 组。","virtual shape stack internal"),
("VirtualUnstackerDefaultVariant","虚拟拆分输出","把多层形状拆开的虚拟内部输出变体。","保留目录解释；尚无语义解码和专用拆分验证。","virtual shape unstack internal"),
("VirtualCrystalGeneratorDefaultVariant","虚拟晶体生成输出","晶体生成加工的虚拟内部输出变体。","保留目录解释；不要当作独立晶体机。","virtual shape crystal internal"),
("VirtualHalvesSwapperDefaultVariant","虚拟半片交换输出","交换两半的虚拟内部输出变体。","保留目录解释；独立操作请查真实 HalvesSwapper 组。","virtual shape swap internal"),
("WireBridgeVariant","线桥","让线网跨过另一条线或路段而不相接，用于信号布线。","通用放置并按端口接线；当前无自动线网规划或信号求值。","signal wire bridge cross"),
("WireDefaultVariant","信号线","搬运信号，支持直行、弯道、三通、交叉及跨层结构。","通用放置并探测连接；本工具尚不提供专用信号路径规划、赋值或求值。","signal wire network logic"),
("WireGlobalTransmitterReceiverVariant","全局线发送/接收端","跨平台传递信号的可配置无线端，配对/通道是关键参数。","通用放置；全局通道、配对对象与信号值均需专用配置和回读。","signal wireless global"),
("ControlledSignalTransmitterVariant","受控信号发送端","按控制关系发送信号的节点，用于把控制值送到接收端。","通用放置并连接；当前不知道其配置语义与回显是否完整，须白盒确认后适配。","signal controlled transmitter"),
("WireTransmitterReceiverVariant","线发送/接收端（合并类型）","目录中的收发一体变体，用于信号线远距或跨平台传输。","通用放置与连接检查；具体收发角色和通道配置需运行时验证。","signal transmitter receiver"),
("WireTransmitterSenderVariant","线发送端","把当前线网信号送入对应的接收端。","通用放置；信道/配置和求值未专用适配。","signal transmitter sender"),
("SplitterOverflowVariant","溢出分流器","平时优先走主输出，主输出堵塞后溢出到另一输出，与轮转分流不同。","需专用规划并验证优先级与堵塞行为；当前只有通用放置，不能承诺溢出逻辑。","item belt split overflow priority"),
("ControlledSignalReceiverVariant","受控信号接收器","普通/镜像变体均读取控制信号并动态选择频道；旧 GlobalSignalReceiverConfiguration.ChannelId 不驱动该模拟。","inspect_controlled_signal_receiver 只读回读 LastControlSignal、LastOutputSignal 与旧配置原始 Uid；不提供信号、频道或目标写入工具。","signal controlled receiver readback legacy channel"),
]
if len(_GUIDES) != 67:
    raise RuntimeError("expected 67 curated group notes, got %d" % len(_GUIDES))

def build_catalog(catalog: Dict[str, Any], audit: Dict[str, Any], registered_tools: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    registered = set(registered_tools or [])
    guides = {row[0]: row for row in _GUIDES}
    runtime_groups = {g["group"]: g for g in catalog.get("groups", [])}
    if set(runtime_groups) != set(guides):
        raise ValueError("curated guide groups differ from runtime catalog")
    coverage_by_family = audit.get("coverage", {})
    entries = []
    for group_id, label, purpose, usage, tags in _GUIDES:
        rg = runtime_groups[group_id]
        definitions = [d["id"] for d in rg.get("definitions", [])]
        configurable = [d["id"] for d in rg.get("definitions", []) if d.get("configurable")]
        family = next((name for name, e in coverage_by_family.items() if set(definitions).intersection(e.get("runtime_definitions") or [])), "other")
        planned_level, direct = DIRECT_TOOLS.get(group_id, ("generic_only", []))
        usable_direct = [t for t in direct if not registered or t in registered]
        if usable_direct:
            level = planned_level
            tools = usable_direct + [t for t in GENERIC_TOOLS if t not in usable_direct]
            blockers = []
            if group_id in SUPPORT_BLOCKERS:
                blockers.extend(SUPPORT_BLOCKERS[group_id])
            else:
                if configurable:
                    blockers.append("configuration_get_set_not_implemented")
                if level.startswith("dedicated") and not configurable:
                    blockers.append("dedicated_builder_does_not_validate_simulation_result")
        else:
            level = "generic_only"
            tools = list(GENERIC_TOOLS)
            blockers = list(SUPPORT_BLOCKERS[group_id]) if group_id in SUPPORT_BLOCKERS else (["configuration_get_set_not_implemented"] if configurable else ["no_dedicated_build_validate_or_recipe_api"])
        requested, note = ANNOTATION.get(group_id, (False, "用户仅核对基本目录/通用操作，未要求专用控制。"))
        entries.append({"group": group_id, "label": label, "family": family, "purpose": purpose,
                        "usage": usage, "tags": tags, "definitions": definitions,
                        "configurable": bool(configurable), "configurable_definitions": configurable,
                        "annotation": note, "requested_dedicated": requested,
                        "mcp_support": {"level": level, "tools": tools, "blockers": blockers,
                                        "dedicated_ready": bool(usable_direct)}})
    summary = {"groups": len(entries), "definitions": sum(len(e["definitions"]) for e in entries),
               "configurable_definitions": sum(len(e["configurable_definitions"]) for e in entries),
               "families": len({e["family"] for e in entries}),
               "dedicated_ready_groups": sum(1 for e in entries if e["mcp_support"]["dedicated_ready"]),
               "generic_only_groups": sum(1 for e in entries if e["mcp_support"]["level"] == "generic_only"),
               "requested_dedicated_groups": sum(1 for e in entries if e["requested_dedicated"]),
               "mcp_tool_count": len(registered) if registered else audit.get("mcp", {}).get("tool_count")}
    return {"schema": SCHEMA, "runtime_catalog_schema": catalog.get("schema"),
            "game_version": catalog.get("game_version"), "summary": summary, "tools": entries,
            "legend": {"mcp_support.level": "dedicated_* means task-specific planning, modelling or readback exists; inspect blockers for its limits. generic_only means no such support for this group.",
                       "unlock": "Catalog entries list definitions; current-save availability comes only from live tool_availability, not inferred from names."}}

def load(path: Optional[str] = None) -> Dict[str, Any]:
    return json.loads(Path(path or DEFAULT_PATH).read_text(encoding="utf-8"))

def filter_catalog(report: Dict[str, Any], query: Optional[str] = None, family: Optional[str] = None,
                   group: Optional[str] = None, definition: Optional[str] = None,
                   support: Optional[str] = None, unlocked: Optional[bool] = None,
                   requested_dedicated: Optional[bool] = None) -> Dict[str, Any]:
    tokens = [t.lower() for t in (query or "").split() if t.strip()]
    selected = []
    for original in report.get("tools", []):
        e = original
        if family and e.get("family") != family: continue
        if group and e.get("group", "").lower() != group.lower(): continue
        if definition and definition not in e.get("definitions", []): continue
        if support and not e.get("mcp_support", {}).get("level", "").startswith(support): continue
        if requested_dedicated is not None and bool(e.get("requested_dedicated")) != requested_dedicated: continue
        if unlocked is not None and e.get("live", {}).get("available") is not unlocked: continue
        if tokens:
            hay = " ".join([e.get("group", ""), e.get("label", ""), e.get("purpose", ""), e.get("usage", ""), e.get("tags", "")] + e.get("definitions", [])).lower()
            if not all(t in hay for t in tokens): continue
        selected.append(e)
    return {"schema": report.get("schema"), "summary": report.get("summary"),
            "matched": len(selected), "total": len(report.get("tools", [])), "tools": selected,
            "legend": report.get("legend")}
