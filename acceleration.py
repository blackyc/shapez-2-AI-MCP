"""Automatic simulation-acceleration policy for the Shapez 2 AI bridge.

The HUD arrow is the manual control: 》 = 2x, 》》 = 5x, 》》》 = 10x.
This module lets the AI choose a tier from the current workload and map size,
without ever unpausing a paused game or slowing below the player's baseline.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

TIERS = {1: 2, 2: 5, 3: 10}
LABELS = {0: "》", 1: "》", 2: "》》", 3: "》》》"}
MODE_LEVELS = {"2x": 1, "5x": 2, "10x": 3}


def normalize_mode(value: Any) -> str:
    mode = str(value if value is not None else "auto").strip().lower()
    mode = {"2": "2x", "5": "5x", "10": "10x", "enable": "auto", "on": "auto"}.get(mode, mode)
    if mode not in {"auto", "off", "status", "2x", "5x", "10x"}:
        raise ValueError("mode must be one of: auto, off, status, 2x, 5x, 10x")
    return mode


def normalize_workload(value: Any) -> str:
    workload = str(value if value is not None else "production").strip().lower()
    aliases = {
        "wait": "production",
        "produce": "production",
        "routing": "build",
        "construct": "build",
        "placing": "build",
        "inspect": "inspect",
        "diagnose": "diagnose",
        "measurement": "measure",
    }
    workload = aliases.get(workload, workload)
    if workload not in {"production", "build", "measure", "inspect", "diagnose"}:
        raise ValueError("workload must be one of: production, build, measure, inspect, diagnose")
    return workload


def decide(workload: Any = "production", building_count: Any = 0, paused: bool = False) -> Dict[str, Any]:
    """Choose an acceleration level from workload and simulation load.

    production: 10x on small maps, 5x on medium maps, 2x on large maps.
    build/diagnose: capped at 5x, 2x on large maps.
    measure/inspect: no acceleration, so readings stay comparable to baseline.
    """
    work = normalize_workload(workload)
    try:
        count = max(0, int(building_count or 0))
    except (TypeError, ValueError):
        count = 0
    if paused:
        return {"level": 0, "multiplier": 1, "label": LABELS[0], "workload": work, "reason": "simulation_paused"}
    if work in ("measure", "inspect"):
        return {"level": 0, "multiplier": 1, "label": LABELS[0], "workload": work,
                "reason": "measurements_need_baseline_speed"}
    if count < 120:
        level, band = 3, "small"
    elif count < 600:
        level, band = 2, "medium"
    else:
        level, band = 1, "large"
    if work in ("build", "diagnose"):
        level = min(level, 2)
    return {
        "level": level,
        "multiplier": TIERS[level],
        "label": LABELS[level],
        "workload": work,
        "building_count": count,
        "size": band,
        "reason": "workload_and_map_size",
    }
