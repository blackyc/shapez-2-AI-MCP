# Shapez 2 白盒工具与 MCP 覆盖审计

- schema: shapez2-whitebox-tools/v1
- authority: exported C# simulation classes under Game.Content / Game.Content.Features (prediction excluded)
- 不读取图片/音频，仅 C# 文本、运行时 catalog 与 MCP 注册表。

## 汇总

- 白盒工具仿真类型: 77
- 运行时建筑组/定义: 67 / 131
- MCP 工具: 51；能力族: 8；未归类运行时定义: 0

## 能力族与适配程度

| 能力族 | 白盒类型 | 运行时定义 | 适配层级 | 缺口 |
| --- | ---: | ---: | --- | --- |
| belts_transport / 传送带/升降/合流/分流/空间带 | 24 | 35 | dedicated_geometry_planners+generic | 没有 BeltFilter/BeltReader/OverflowSplitter 的专用规则配置或吞吐模型；仅通用铺设与连接审计。；plan_bus/merge/split/parallel_line 生成的是开口总线片段，必须用 orphan_count 检查首尾后再接机器。 |
| extraction_storage / 采掘与产物缓存 | 0 | 1 | dedicated_recipe_route_or_readback+generic | 已支持提取器到单条下游的定向布线及形状目标配方，但资源范围查询不等于落点一定生产。；没有多矿点配额与采掘速率求解；完整目标的机器和流体配套须另行规划与实机核验。 |
| fluids / 泵/管道/流体存储/混合/空间流体端口 | 9 | 25 | dedicated_geometry_planners+generic | build_path 只生成开口管段；泵/混合器/阀门/存储的流体类型与阈值配置尚无专用 MCP 配置工具。；空间管端口的 Hub 邻接映射尚未由通用规划器自动推导。 |
| sandbox_sources / 沙箱生产源 | 2 | 2 | generic_only | 仅通用放置；没有专用生产源配置/验证。；沙箱源不是正常通关产能证据。 |
| shape_processing / 形状加工/切割/旋转/堆叠/虚拟机 | 19 | 31 | dedicated_recipe_route_or_readback+generic | recipe planner 只解一层或两层、有限步数/状态；语义是抽象步骤，不是自动搭建整厂。；切割实机观测针对当前矿料的单路供料；混合象限、堵带、全转速吞吐没有求解保证。；涂色模型仅支持均匀单层；Stacker/其他多处变体仍只有通用操作，不能把模型成功当作运行正确。 |
| signals_logic / 线网/逻辑门/显示/控制信号 | 18 | 37 | dedicated_recipe_route_or_readback+generic | DisplayDefault 与受控接收器普通/镜像仅有窄只读回读；没有信号/频道写入、逻辑门求值或自动线网规划。；受控接收器旧 ChannelId 不由该模拟读取；不要将配置回显误当作控制通道写入。；其他显示器与信号发送/接收器仍仅有通用放置与连接几何。 |
| trains_space / 列车/轨道与空间运输 | 5 | 0 | generic_only | 白盒存在列车/轨道/站台仿真，但当前 catalog 快照没有对应建筑定义；尚无列车调度、装卸配置或轨道规划器。 |

## 白盒仿真类型（权威定位）

| family | type | source:line | base |
| --- | --- | --- | --- |
| belts_transport | BeltFilterSimulation | Game.Content/BeltFilterSimulation.cs:8 | SplitterSimulation |
| belts_transport | BeltLift1LayerSimulation | Game.Content/BeltLift1LayerSimulation.cs:3 | Simulation |
| belts_transport | BeltLift2LayerSimulation | Game.Content/BeltLift2LayerSimulation.cs:3 | Simulation |
| belts_transport | BeltPortReceiverDisabledSimulation | Game.Content/BeltPortReceiverDisabledSimulation.cs:3 | Simulation |
| belts_transport | BeltPortSenderBlockedSimulation | Game.Content/BeltPortSenderBlockedSimulation.cs:3 | Simulation |
| belts_transport | BeltPortSenderDiscardSimulation | Game.Content/BeltPortSenderDiscardSimulation.cs:4 | Simulation |
| belts_transport | BeltPortSenderToHubSimulation | Game.Content/BeltPortSenderToHubSimulation.cs:6 | Simulation |
| belts_transport | BeltPortTransferSimulation | Game.Content/BeltPortTransferSimulation.cs:4 | Simulation |
| belts_transport | BeltReaderSimulation | Game.Content/BeltReaderSimulation.cs:9 | Simulation |
| signals_logic | ButtonSimulation | Game.Content/ButtonSimulation.cs:9 | ISignalSimulation, ISimulation, IUpdatableSimulation |
| signals_logic | ConstantSignalSimulation | Game.Content/ConstantSignalSimulation.cs:9 | ISignalSimulation, ISimulation, IUpdatableSimulation |
| signals_logic | ControlledSignalReceiverSimulation | Game.Content/Game/Content/AtomicBuildings/WireGlobalTransmitters/Receiver/ControlledSignalReceiverSimulation.cs:11 | ISignalSimulation, ISimulation, IUpdatableSimulation |
| signals_logic | ControlledSignalTransmitterSimulation | Game.Content/ControlledSignalTransmitterSimulation.cs:9 | ISignalSimulation, ISimulation, IUpdatableSimulation |
| shape_processing | ConverterHubProducerSimulation | Game.Content/ConverterHubProducerSimulation.cs:4 | Simulation |
| shape_processing | ConverterSimulation | Game.Content/Game/Content/AtomicIslands/Converters/ConverterSimulation.cs:8 | Simulation |
| belts_transport | ConveyorPathSimulation | Game.Content/Game/Content/BuildingPath/Simulation/ConveyorPathSimulation.cs:5 | IUpdatableSimulation, ISimulation, IItemSimulation |
| belts_transport | ConveyorSimulation | Game.Content/Game/Content/BuildingPath/Simulation/ConveyorSimulation.cs:5 | Simulation |
| shape_processing | CrystalGeneratorSimulation | Game.Content/CrystalGeneratorSimulation.cs:6 | Simulation |
| signals_logic | DisplaySimulation | Game.Content/DisplaySimulation.cs:8 | Simulation |
| fluids | FluidPortBlockedSimulation | Game.Content/FluidPortBlockedSimulation.cs:4 | Simulation |
| fluids | FluidPortDiscardSimulation | Game.Content/FluidPortDiscardSimulation.cs:4 | Simulation |
| fluids | FluidPortReceiverDisabledSimulation | Game.Content/FluidPortReceiverDisabledSimulation.cs:4 | Simulation |
| fluids | FluidPortTransferSimulation | Game.Content/FluidPortTransferSimulation.cs:4 | Simulation |
| sandbox_sources | FluidProducerSimulation | Game.Content/FluidProducerSimulation.cs:7 | IUpdatableSimulation, ISimulation, IFluidSimulation, IFluidProvider |
| fluids | FluidStorageSimulation | Game.Content/FluidStorageSimulation.cs:4 | Simulation |
| shape_processing | FullCutterSimulation | Game.Content/FullCutterSimulation.cs:3 | Simulation |
| signals_logic | GlobalSignalReceiverSimulation | Game.Content/GlobalSignalReceiverSimulation.cs:10 | ISignalSimulation, ISimulation, IUpdatableSimulation |
| shape_processing | HalfCutterSimulation | Game.Content/HalfCutterSimulation.cs:3 | Simulation |
| shape_processing | HalvesSwapperSimulation | Game.Content/HalvesSwapperSimulation.cs:3 | Simulation |
| sandbox_sources | ItemProducerSimulation | Game.Content/ItemProducerSimulation.cs:5 | Simulation |
| signals_logic | LabelSimulation | Game.Content/LabelSimulation.cs:3 | ISimulation |
| signals_logic | LogicGate2In1OutSimulation | Game.Content/LogicGate2In1OutSimulation.cs:8 | Simulation |
| signals_logic | LogicGateAndSimulation | Game.Content/LogicGateAndSimulation.cs:3 | LogicGate2In1OutSimulation |
| signals_logic | LogicGateCompareSimulation | Game.Content/LogicGateCompareSimulation.cs:9 | ISignalSimulation, ISimulation, IUpdatableSimulation |
| signals_logic | LogicGateIfSimulation | Game.Content/LogicGateIfSimulation.cs:8 | Simulation |
| signals_logic | LogicGateNotSimulation | Game.Content/LogicGateNotSimulation.cs:8 | Simulation |
| signals_logic | LogicGateOrSimulation | Game.Content/LogicGateOrSimulation.cs:3 | LogicGate2In1OutSimulation |
| signals_logic | LogicGateXOrSimulation | Game.Content/LogicGateXOrSimulation.cs:3 | LogicGate2In1OutSimulation |
| belts_transport | MergerSimulation | Game.Content/MergerSimulation.cs:4 | Simulation |
| fluids | MixerSimulation | Game.Content/MixerSimulation.cs:6 | Simulation |
| belts_transport | OverflowSplitterSimulation | Game.Content/Game/Content/AtomicBuildings/Splitters/OverflowSplitterSimulation.cs:5 | SplitterSimulation |
| shape_processing | PainterSimulation | Game.Content/PainterSimulation.cs:4 | Simulation |
| belts_transport | PathMergerSimulation | Game.Content/Game/Content/AtomicIslands/Mergers/PathMergerSimulation.cs:8 | IItemSimulation, ISimulation, IUpdatableSimulation |
| belts_transport | PathSplitterSimulation | Game.Content/Game/Content/AtomicIslands/Splitter/PathSplitterSimulation.cs:8 | IItemSimulation, ISimulation, IUpdatableSimulation |
| shape_processing | PinPusherSimulation | Game.Content/PinPusherSimulation.cs:5 | Simulation |
| fluids | PipeGateSimulation | Game.Content/PipeGateSimulation.cs:9 | Simulation |
| shape_processing | RotatorSimulation | Game.Content/RotatorSimulation.cs:3 | Simulation |
| signals_logic | SignalPortBlockedSimulation | Game.Content/SignalPortBlockedSimulation.cs:6 | Simulation |
| signals_logic | SignalPortReceiverDisabledSimulation | Game.Content/SignalPortReceiverDisabledSimulation.cs:6 | ISignalSimulation, ISimulation, ISimulationComposedWithSignalPortReceiver |
| signals_logic | SignalPortTransferSimulation | Game.Content/SignalPortTransferSimulation.cs:7 | Simulation |
| signals_logic | SignalSimulation | Game.Content.Features/Game/Content/Features/Signals/Simulation/SignalSimulation.cs:5 |  |
| belts_transport | SpaceBeltPortReceiverSimulation | Game.Content/SpaceBeltPortReceiverSimulation.cs:5 | Simulation |
| belts_transport | SpaceBeltPortSenderSimulation | Game.Content/SpaceBeltPortSenderSimulation.cs:5 | Simulation |
| shape_processing | SpaceConverterHubSimulation | Game.Content/Game/Content/AtomicIslands/ConvertorHub/SpaceConverterHubSimulation.cs:8 | Simulation |
| shape_processing | SpaceConverterSimulation | Game.Content/Game/Content/AtomicIslands/Converters/SpaceConverterSimulation.cs:9 | Simulation |
| belts_transport | SpaceConveyorSimulation | Game.Content/Game/Content/AtomicIslands/Conveyors/SpaceConveyorSimulation.cs:7 | Simulation |
| fluids | SpaceFluidPortReceiverSimulation | Game.Content/SpaceFluidPortReceiverSimulation.cs:5 | Simulation |
| fluids | SpaceFluidPortSenderSimulation | Game.Content/SpaceFluidPortSenderSimulation.cs:5 | Simulation |
| belts_transport | SpaceMergerSimulation | Game.Content/Game/Content/AtomicIslands/Mergers/SpaceMergerSimulation.cs:7 | Simulation |
| trains_space | SpaceResearchStationSimulation | Game.Content/Game/Content/AtomicIslands/ResearchStation/SpaceResearchStationSimulation.cs:9 | IItemBundleSimulation, ISimulation, IUpdatableSimulation |
| belts_transport | SpaceSplitterSimulation | Game.Content/Game/Content/AtomicIslands/Splitter/SpaceSplitterSimulation.cs:6 | Simulation |
| shape_processing | SpaceTrashSimulation | Game.Content/Game/Content/AtomicIslands/ResearchStation/SpaceTrashSimulation.cs:9 | IItemBundleSimulation, ISimulation, IUpdatableSimulation, IItemReceiverBundle, IItemReceiver |
| belts_transport | Splitter1To2Simulation | Game.Content/Splitter1To2Simulation.cs:3 | SplitterSimulation |
| belts_transport | Splitter1To3Simulation | Game.Content/Splitter1To3Simulation.cs:3 | SplitterSimulation |
| belts_transport | SplitterSimulation | Game.Content/SplitterSimulation.cs:4 | Simulation |
| belts_transport | SplitterTShapeSimulation | Game.Content/SplitterTShapeSimulation.cs:3 | SplitterSimulation |
| shape_processing | StackerSimulation | Game.Content/StackerSimulation.cs:4 | Simulation |
| shape_processing | TopmostPainterSimulation | Game.Content/TopmostPainterSimulation.cs:1 | PainterSimulation |
| trains_space | TrainCargoLoaderSimulation | Game.Content/TrainCargoLoaderSimulation.cs:9 | ICargoExchanger |
| trains_space | TrainCargoTransferrerSimulation | Game.Content/TrainCargoTransferrerSimulation.cs:8 | IUpdatableSimulation, ISimulation, ICargoTransferrer |
| trains_space | TrainCargoUnloaderSimulation | Game.Content/TrainCargoUnloaderSimulation.cs:12 | ICargoExchanger |
| trains_space | TrainsSimulation | Game.Content/Game/Core/Trains/TrainsSimulation.cs:19 | ITrainLifetimeController, IUpdatableSimulation, ISimulation, IDisposable |
| shape_processing | TrashSimulation | Game.Content/TrashSimulation.cs:4 | Simulation |
| shape_processing | Virtual1In1OutSimulation | Game.Content/Virtual1In1OutSimulation.cs:10 | Simulation |
| shape_processing | Virtual1In2OutSimulation | Game.Content/Virtual1In2OutSimulation.cs:10 | Simulation |
| shape_processing | Virtual2In1OutSimulation | Game.Content/Virtual2In1OutSimulation.cs:10 | Simulation |
| shape_processing | Virtual2In2OutSimulation | Game.Content/Virtual2In2OutSimulation.cs:10 | Simulation |

## 运行时数据库定义 → 能力族

| group | definition | family | configurable |
| --- | --- | --- | --- |
| BeltDefaultVariant | BeltDefaultForwardInternalVariant | belts_transport | no |
| BeltDefaultVariant | BeltDefaultLeftInternalVariant | belts_transport | no |
| BeltDefaultVariant | BeltDefaultLeftInternalVariantMirrored | belts_transport | no |
| BeltFilterDefaultVariant | BeltFilterDefaultInternalVariant | belts_transport | no |
| BeltFilterDefaultVariant | BeltFilterDefaultInternalVariantMirrored | belts_transport | no |
| BeltPortReceiverVariant | BeltPortReceiverInternalVariant | belts_transport | no |
| BeltPortSenderVariant | BeltPortSenderInternalVariant | belts_transport | no |
| BeltReaderDefaultVariant | BeltReaderDefaultInternalVariant | belts_transport | no |
| BeltReaderDefaultVariant | BeltReaderDefaultInternalVariantMirrored | belts_transport | no |
| ButtonDefaultVariant | ButtonDefaultInternalVariant | signals_logic | yes |
| ConstantSignalDefaultVariant | ConstantSignalDefaultInternalVariant | signals_logic | yes |
| CrystalGeneratorDefaultVariant | CrystalGeneratorDefaultInternalVariant | shape_processing | no |
| CrystalGeneratorDefaultVariant | CrystalGeneratorDefaultInternalVariantMirrored | shape_processing | no |
| CutterDefaultVariant | CutterDefaultInternalVariant | shape_processing | no |
| CutterDefaultVariant | CutterDefaultInternalVariantMirrored | shape_processing | no |
| CutterHalfVariant | CutterHalfInternalVariant | shape_processing | no |
| DisplayDefaultVariant | DisplayDefaultInternalVariant | signals_logic | no |
| Display2x2Variant | Display2x2InternalVariant | signals_logic | no |
| Display2x2Variant | Display2x2InternalVariantMirrored | signals_logic | no |
| Display3x3Variant | Display3x3InternalVariant | signals_logic | no |
| Display3x3Variant | Display3x3InternalVariantMirrored | signals_logic | no |
| ExtractorDefaultVariant | ExtractorDefaultInternalVariant | extraction_storage | no |
| FluidPortReceiverVariant | FluidPortReceiverInternalVariant | fluids | no |
| FluidPortSenderVariant | FluidPortSenderInternalVariant | fluids | no |
| FluidStorageDefaultVariant | FluidStorageDefaultInternalVariant | fluids | no |
| FluidStorageDefaultVariant | FluidStorageDefaultInternalVariantMirrored | fluids | no |
| HalvesSwapperDefaultVariant | HalvesSwapperDefaultInternalVariant | shape_processing | no |
| LabelDefaultVariant | LabelDefaultInternalVariant | signals_logic | yes |
| Lift1LayerVariant | Lift1DownBackwardInternalVariant | belts_transport | no |
| Lift1LayerVariant | Lift1DownForwardInternalVariant | belts_transport | no |
| Lift1LayerVariant | Lift1DownLeftInternalVariant | belts_transport | no |
| Lift1LayerVariant | Lift1DownLeftInternalVariantMirrored | belts_transport | no |
| Lift1LayerVariant | Lift1UpBackwardInternalVariant | belts_transport | no |
| Lift1LayerVariant | Lift1UpForwardInternalVariant | belts_transport | no |
| Lift1LayerVariant | Lift1UpLeftInternalVariant | belts_transport | no |
| Lift1LayerVariant | Lift1UpLeftInternalVariantMirrored | belts_transport | no |
| Lift2LayerVariant | Lift2DownBackwardInternalVariant | belts_transport | no |
| Lift2LayerVariant | Lift2DownForwardInternalVariant | belts_transport | no |
| Lift2LayerVariant | Lift2DownLeftInternalVariant | belts_transport | no |
| Lift2LayerVariant | Lift2DownLeftInternalVariantMirrored | belts_transport | no |
| Lift2LayerVariant | Lift2UpBackwardInternalVariant | belts_transport | no |
| Lift2LayerVariant | Lift2UpForwardInternalVariant | belts_transport | no |
| Lift2LayerVariant | Lift2UpLeftInternalVariant | belts_transport | no |
| Lift2LayerVariant | Lift2UpLeftInternalVariantMirrored | belts_transport | no |
| LogicGateAndVariant | LogicGateAndInternalVariant | signals_logic | no |
| LogicGateCompareVariant | LogicGateCompareInternalVariant | signals_logic | yes |
| LogicGateCompareVariant | LogicGateCompareInternalVariantMirrored | signals_logic | yes |
| LogicGateIfVariant | LogicGateIfInternalVariant | signals_logic | no |
| LogicGateIfVariant | LogicGateIfInternalVariantMirrored | signals_logic | no |
| LogicGateNotVariant | LogicGateNotInternalVariant | signals_logic | no |
| LogicGateOrVariant | LogicGateOrInternalVariant | signals_logic | no |
| LogicGateXOrVariant | LogicGateXOrInternalVariant | signals_logic | no |
| Merger2To1Variant | Merger2To1LInternalVariant | belts_transport | no |
| Merger2To1Variant | Merger2To1LInternalVariantMirrored | belts_transport | no |
| Merger3To1Variant | Merger3To1InternalVariant | belts_transport | no |
| MergerTShapeVariant | MergerTShapeInternalVariant | belts_transport | no |
| MixerDefaultVariant | MixerDefaultInternalVariant | fluids | no |
| MixerDefaultVariant | MixerDefaultInternalVariantMirrored | fluids | no |
| PainterDefaultVariant | PainterDefaultInternalVariant | shape_processing | no |
| PainterDefaultVariant | PainterDefaultInternalVariantMirrored | shape_processing | no |
| PinPusherDefaultVariant | PinPusherDefaultInternalVariant | shape_processing | no |
| Pipe1LayerVariant | PipeUpBackwardInternalVariant | fluids | no |
| Pipe1LayerVariant | PipeUpForwardInternalVariant | fluids | no |
| Pipe1LayerVariant | PipeUpLeftInternalVariant | fluids | no |
| Pipe1LayerVariant | PipeUpLeftInternalVariantMirrored | fluids | no |
| Pipe2LayerVariant | Pipe2UpBackwardInternalVariant | fluids | no |
| Pipe2LayerVariant | Pipe2UpForwardInternalVariant | fluids | no |
| Pipe2LayerVariant | Pipe2UpLeftInternalVariant | fluids | no |
| Pipe2LayerVariant | Pipe2UpLeftInternalVariantMirrored | fluids | no |
| PipeDefaultVariant | PipeForwardInternalVariant | fluids | no |
| PipeDefaultVariant | PipeLeftInternalVariant | fluids | no |
| PipeDefaultVariant | PipeLeftInternalVariantMirrored | fluids | no |
| PipeDefaultVariant | PipeLift | fluids | no |
| PipeDefaultVariant | PipeLiftInverter | fluids | no |
| PipeDefaultVariant | PipeUp | fluids | no |
| PipeDefaultVariant | PipeJunctionInternalVariant | fluids | no |
| PipeDefaultVariant | PipeCrossInternalVariant | fluids | no |
| PipeGateDefaultVariant | PipeGateDefaultInternalVariant | fluids | no |
| PipeGateDefaultVariant | PipeGateDefaultInternalVariantMirrored | fluids | no |
| PumpDefaultVariant | PumpDefaultInternalVariant | fluids | no |
| RotatorHalfVariant | RotatorHalfInternalVariant | shape_processing | no |
| RotatorOneQuadCCWVariant | RotatorOneQuadCCWInternalVariant | shape_processing | no |
| RotatorOneQuadVariant | RotatorOneQuadInternalVariant | shape_processing | no |
| SandboxFluidProducerDefaultVariant | SandboxFluidProducerDefaultInternalVariant | sandbox_sources | yes |
| SandboxItemProducerDefaultVariant | SandboxItemProducerDefaultInternalVariant | sandbox_sources | yes |
| Splitter1To2Variant | Splitter1To2LInternalVariant | belts_transport | no |
| Splitter1To2Variant | Splitter1To2LInternalVariantMirrored | belts_transport | no |
| Splitter1To3Variant | Splitter1To3InternalVariant | belts_transport | no |
| SplitterTShapeVariant | SplitterTShapeInternalVariant | belts_transport | no |
| StackerDefaultVariant | StackerDefaultInternalVariant | shape_processing | no |
| StackerDefaultVariant | StackerDefaultInternalVariantMirrored | shape_processing | no |
| StackerStraightVariant | StackerStraightInternalVariant | shape_processing | no |
| TrashDefaultVariant | TrashDefaultInternalVariant | shape_processing | no |
| VirtualAnalyzerDefaultVariant | VirtualAnalyzerDefaultInternalVariant | shape_processing | no |
| VirtualAnalyzerDefaultVariant | VirtualAnalyzerDefaultInternalVariantMirrored | shape_processing | no |
| VirtualHalfCutterDefaultVariant | VirtualHalfCutterDefaultInternalVariant | shape_processing | no |
| VirtualPainterDefaultVariant | VirtualPainterDefaultInternalVariant | shape_processing | no |
| VirtualPainterDefaultVariant | VirtualPainterDefaultInternalVariantMirrored | shape_processing | no |
| VirtualPinPusherDefaultVariant | VirtualPinPusherDefaultInternalVariant | shape_processing | no |
| VirtualRotatorDefaultVariant | VirtualRotatorDefaultInternalVariant | shape_processing | no |
| VirtualRotatorCCWVariant | VirtualRotatorCCWInternalVariant | shape_processing | no |
| VirtualStackerDefaultVariant | VirtualStackerDefaultInternalVariant | shape_processing | no |
| VirtualStackerDefaultVariant | VirtualStackerDefaultInternalVariantMirrored | shape_processing | no |
| VirtualUnstackerDefaultVariant | VirtualUnstackerDefaultInternalVariant | shape_processing | no |
| VirtualUnstackerDefaultVariant | VirtualUnstackerDefaultInternalVariantMirrored | shape_processing | no |
| VirtualCrystalGeneratorDefaultVariant | VirtualCrystalGeneratorDefaultInternalVariant | shape_processing | no |
| VirtualCrystalGeneratorDefaultVariant | VirtualCrystalGeneratorDefaultInternalVariantMirrored | shape_processing | no |
| VirtualHalvesSwapperDefaultVariant | VirtualHalvesSwapperDefaultInternalVariant | shape_processing | no |
| WireBridgeVariant | WireDefaultBridgeInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefaultForwardInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefaultLeftInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefaultLeftInternalVariantMirrored | signals_logic | no |
| WireDefaultVariant | WireDefaultJunctionInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefaultCrossInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefault1UpBackwardInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefault1UpForwardInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefault1UpLeftInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefault1UpLeftInternalVariantMirrored | signals_logic | no |
| WireDefaultVariant | WireDefault2UpBackwardInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefault2UpForwardInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefault2UpLeftInternalVariant | signals_logic | no |
| WireDefaultVariant | WireDefault2UpLeftInternalVariantMirrored | signals_logic | no |
| WireGlobalTransmitterReceiverVariant | WireGlobalTransmitterReceiverInternalVariant | signals_logic | yes |
| ControlledSignalTransmitterVariant | ControlledSignalTransmitterInternalVariant | signals_logic | no |
| ControlledSignalTransmitterVariant | ControlledSignalTransmitterInternalVariantMirrored | signals_logic | no |
| WireTransmitterReceiverVariant | WireTransmitterReceiverInternalVariant | signals_logic | no |
| WireTransmitterSenderVariant | WireTransmitterSenderInternalVariant | signals_logic | no |
| SplitterOverflowVariant | SplitterOverflowLInternalVariant | belts_transport | no |
| SplitterOverflowVariant | SplitterOverflowLInternalVariantMirrored | belts_transport | no |
| ControlledSignalReceiverVariant | ControlledSignalReceiverInternalVariant | signals_logic | yes |
| ControlledSignalReceiverVariant | ControlledSignalReceiverInternalVariantMirrored | signals_logic | yes |

## 待补适配（不把通用放置等同专用控制）

- unclassified_runtime_definitions: []
- configurable_definitions_without_typed_config_tool: ['ButtonDefaultInternalVariant', 'ConstantSignalDefaultInternalVariant', 'ControlledSignalReceiverInternalVariant', 'ControlledSignalReceiverInternalVariantMirrored', 'LabelDefaultInternalVariant', 'LogicGateCompareInternalVariant', 'LogicGateCompareInternalVariantMirrored', 'SandboxFluidProducerDefaultInternalVariant', 'SandboxItemProducerDefaultInternalVariant', 'WireGlobalTransmitterReceiverInternalVariant']
- generic_only_families: ['other', 'sandbox_sources', 'trains_space']
- unadapted_families: []
