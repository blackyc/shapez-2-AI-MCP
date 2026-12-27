"""Narrow, source-checked readback for the two signal building families."""

class SignalDeviceError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message

DISPLAY_DEFINITIONS = ("DisplayDefaultInternalVariant",)
CONTROLLED_DEFINITIONS = ("ControlledSignalReceiverInternalVariant", "ControlledSignalReceiverInternalVariantMirrored")

SOURCES = {
    "display": ["Game.Content/Game/Content/AtomicBuildings/Display/DisplaySimulation.cs (LastInput updated by TryPopSignal; default NullSignal)", "SPZGameAssembly/DisplayBuildingModuleDataProvider.cs (wire input only)"],
    "controlled": ["Game.Content/Game/Content/AtomicBuildings/WireGlobalTransmitters/Receiver/ControlledSignalReceiverSimulation.cs (channel read from control signal each update)", "Game.Content/Game/Content/AtomicBuildings/WireGlobalTransmitters/Receiver/ControlledSignalReceiverFactory.cs (factory consumes state, not configuration)", "Game.Content/SignalChannelIdGenerator.cs (TryCreateChannelId)", "SPZGameAssembly/ControlledSignalReceiverMetaBuildingDefinition.cs + ControlledSignalReceiverBuildingModuleDataProvider.cs"],
}

def read_channel_id(uid):
    """Return the opaque SignalChannelId.Uid; the game exposes no official decoder.

    SignalChannelId is a readonly int key. Generator.From packs a channel type in
    the high bits, but masks the value with int.MaxValue (overlapping those bits),
    so arbitrary Uids cannot safely be split back into type and index here.
    """
    if isinstance(uid, bool) or not isinstance(uid, int):
        raise SignalDeviceError("CONFIG_READBACK_ERROR", "SignalChannelId.Uid was not an integer")
    return {"uid": uid, "hex": "0x%08X" % (uid & 0xFFFFFFFF)}

def _reading(raw, definitions, expected_sim, kind):
    if not isinstance(raw, dict):
        raise SignalDeviceError("BAD_RESPONSE", "bridge returned no signal_probe result")
    definition = raw.get("definition")
    if definition not in definitions:
        raise SignalDeviceError("WRONG_DEFINITION", "%s probe requires definition in %s; got %r" % (kind, list(definitions), definition))
    if raw.get("configuration_error"):
        raise SignalDeviceError("CONFIG_READBACK_ERROR", str(raw["configuration_error"]))
    if not raw.get("simulation_found"):
        raise SignalDeviceError("SIMULATION_UNAVAILABLE", "building exists but has no tile simulation at this coordinate")
    if raw.get("simulation_error"):
        raise SignalDeviceError("SIMULATION_ERROR", str(raw["simulation_error"]))
    if raw.get("simulation_type") != expected_sim:
        raise SignalDeviceError("UNSUPPORTED_SIMULATION", "expected %s, got %r" % (expected_sim, raw.get("simulation_type")))
    signals = raw.get("signals")
    if not isinstance(signals, dict):
        raise SignalDeviceError("SIGNAL_READBACK_UNAVAILABLE", "simulation was found but signal fields were not returned")
    return definition, signals

def _signal(value, field, kind):
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        raise SignalDeviceError("SIGNAL_READBACK_UNAVAILABLE", "%s readback for %s is missing" % (field, kind))
    out = {"type": value["type"], "raw": value.get("raw"), "truthy": value.get("truthy")}
    if "value" in value:
        out["value"] = value["value"]
    return out

def normalize_display(raw):
    definition, signals = _reading(raw, DISPLAY_DEFINITIONS, "DisplaySimulation", "display")
    if raw.get("configuration") is not None:
        raise SignalDeviceError("CONFIG_READBACK_ERROR", "DisplayDefault unexpectedly exposed a configuration")
    return {"ok": True, "device": "display", "definition": definition, "building_id": raw.get("building_id"), "position": {"x": raw.get("x"), "y": raw.get("y"), "z": raw.get("z")}, "simulation_type": "DisplaySimulation", "last_input": _signal(signals.get("LastInput"), "LastInput", "display"), "configuration": None, "configurable_fields": [], "config_write_supported": False, "capabilities": {"runtime_readback": True, "static_configuration": False, "transport_write": False}, "limitations": ["The display has no building configuration or static writable field; LastInput is observed from its signal input conductor."], "authority": SOURCES["display"]}

def normalize_controlled(raw):
    definition, signals = _reading(raw, CONTROLLED_DEFINITIONS, "ControlledSignalReceiverSimulation", "controlled receiver")
    cfg = raw.get("configuration")
    if not isinstance(cfg, dict) or cfg.get("type") != "GlobalSignalReceiverConfiguration":
        raise SignalDeviceError("CONFIG_READBACK_ERROR", "controlled receiver did not expose GlobalSignalReceiverConfiguration")
    ch = cfg.get("ChannelId")
    uid = ch.get("Uid") if isinstance(ch, dict) else None
    channel = read_channel_id(uid)
    return {"ok": True, "device": "controlled_signal_receiver", "definition": definition, "building_id": raw.get("building_id"), "position": {"x": raw.get("x"), "y": raw.get("y"), "z": raw.get("z")}, "simulation_type": "ControlledSignalReceiverSimulation", "last_control_signal": _signal(signals.get("LastControlSignal"), "LastControlSignal", "controlled receiver"), "last_output_signal": _signal(signals.get("LastOutputSignal"), "LastOutputSignal", "controlled receiver"), "configuration": {"type": cfg["type"], "ChannelId": channel, "used_by_simulation": False}, "configurable_fields": [], "config_write_supported": False, "capabilities": {"runtime_readback": True, "legacy_configuration_readback": True, "dynamic_control_signal_selects_channel": True, "static_configuration": False, "transport_write": False}, "limitations": ["ControlledSignalReceiverSimulation reads its channel from the control signal, not from GlobalSignalReceiverConfiguration.ChannelId; changing that field would not retarget the simulation, so it is readback-only."], "authority": SOURCES["controlled"]}
