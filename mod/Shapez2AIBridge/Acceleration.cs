using System;
using System.Collections.Generic;
using Newtonsoft.Json.Linq;

/// <summary>
/// Simulation acceleration overlay (2x / 5x / 10x). The player's original speed is kept as
/// the baseline and restored when acceleration is turned off. Acceleration never unpauses
/// a paused game and never slows the game below its baseline speed.
/// </summary>
public static class Acceleration
{
    public static readonly float[] Multipliers = { 0f, 2f, 5f, 10f };
    public static readonly string[] Labels = { "》", "》", "》》", "》》》" };

    public static readonly object SyncRoot = new object();
    private static int _level;
    private static float _baseline = 1f;
    private static string _source = "none";

    public static int Level
    {
        get { lock (SyncRoot) return _level; }
    }

    public static string LabelFor(int level)
    {
        if (level < 1 || level >= Labels.Length) return Labels[0];
        return Labels[level];
    }

    public static Dictionary<string, object> Status(SimulationSpeedManager speed)
    {
        lock (SyncRoot)
        {
            float actual = speed != null ? (float)Math.Round(speed.Speed, 4) : 0f;
            bool paused = speed != null && speed.IsPaused;
            return new Dictionary<string, object>
            {
                ["enabled"] = _level > 0,
                ["level"] = _level,
                ["multiplier"] = _level > 0 ? Multipliers[_level] : 1f,
                ["label"] = LabelFor(_level),
                ["speed"] = actual,
                ["paused"] = paused,
                ["baseline_speed"] = Math.Round(_baseline, 4),
                ["source"] = _source,
                ["applied"] = _level > 0 && !paused
            };
        }
    }

    public static Dictionary<string, object> Set(SimulationSpeedManager speed, JObject p)
    {
        bool? enabled = p["enabled"]?.Value<bool?>();
        int? wantedLevel = p["level"]?.Value<int?>();
        float? wantedMultiplier = p["multiplier"]?.Value<float?>();

        if (enabled.HasValue && !enabled.Value)
        {
            return Disable(speed, "mcp");
        }
        if (!wantedLevel.HasValue && wantedMultiplier.HasValue)
        {
            for (int i = 1; i < Multipliers.Length; i++)
            {
                if (Math.Abs(Multipliers[i] - wantedMultiplier.Value) < 0.0001f) wantedLevel = i;
            }
            if (!wantedLevel.HasValue)
            {
                throw new ArgumentException("multiplier must be 2, 5 or 10");
            }
        }
        if (!wantedLevel.HasValue)
        {
            if (enabled.HasValue) throw new ArgumentException("enabled=true requires 'level' (1..3) or 'multiplier' (2, 5 or 10)");
            // Status-only query.
            return Status(speed);
        }
        if (wantedLevel.Value < 1 || wantedLevel.Value > 3)
        {
            throw new ArgumentException("level must be 1, 2 or 3");
        }
        return Enable(speed, wantedLevel.Value, "mcp");
    }

    public static Dictionary<string, object> Enable(SimulationSpeedManager speed, int level, string source)
    {
        if (level < 1 || level > 3) throw new ArgumentException("level must be 1, 2 or 3");
        lock (SyncRoot)
        {
            if (speed.IsPaused)
            {
                return new Dictionary<string, object>
                {
                    ["enabled"] = false,
                    ["level"] = 0,
                    ["multiplier"] = 1f,
                    ["label"] = Labels[0],
                    ["speed"] = 0f,
                    ["paused"] = true,
                    ["baseline_speed"] = Math.Round(speed.Speed, 4),
                    ["source"] = source,
                    ["applied"] = false,
                    ["reason"] = "simulation_paused"
                };
            }
            float current = speed.Speed;
            if (_level == 0) _baseline = current;
            _level = level;
            _source = source ?? "mcp";
            // Acceleration is an overlay on top of the player's speed. Never slow down.
            speed.Speed = Math.Max(_baseline, Multipliers[level]);
            var result = Status(speed);
            result["applied"] = true;
            return result;
        }
    }

    public static Dictionary<string, object> Disable(SimulationSpeedManager speed, string source)
    {
        lock (SyncRoot)
        {
            bool wasEnabled = _level > 0;
            float restore = _baseline;
            _level = 0;
            _source = source ?? "mcp";
            // Restore the stored speed even while paused; writing Speed does not unpause.
            // Otherwise a later native resume would re-use the accelerated value after HUD/MCP turned it off.
            if (wasEnabled)
            {
                speed.Speed = restore;
            }
            var result = Status(speed);
            result["restored"] = wasEnabled;
            return result;
        }
    }

    /// <summary>An explicit set_speed RPC replaces the speed and takes ownership from the overlay.</summary>
    public static void OnExternalSpeedChange()
    {
        lock (SyncRoot)
        {
            _level = 0;
            _source = "external";
        }
    }
}
