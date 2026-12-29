using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Text;
using Game.Core.Blueprint;
using Game.Core.Content.Buildings;
using Game.Core.Map.Simulation;
using Game.Core.Coordinates;
using Game.Core.Belts.BeltPath;
using Game.Content.Features.Fluids;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using Unity.Mathematics;

/// <summary>
/// Main-thread implementation of the bridge RPC actions. Every method here is invoked
/// through <see cref="BridgePump.RunSync{T}"/>, so touching the game API is safe.
/// </summary>
public static class GameBridge
{
    private const BindingFlags InstanceFlags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;

    private class RpcException : Exception
    {
        public string Code { get; }
        public RpcException(string code, string message) : base(message) { Code = code; }
    }

    // ------------------------------------------------------------------ scheduled execution (safe window)

    /// <summary>
    /// Wraps an RPC body into a game PlayerAction. The game executes scheduled actions in
    /// <c>GameSessionOrchestrator.Tick</c> right after the background simulation update has been
    /// finalized, which is the only window where the map / simulation graph may be mutated
    /// without hitting "SimulationGraph is currently updating".
    /// </summary>
    private sealed class BridgeAction : PlayerAction
    {
        private readonly Action _run;

        public BridgeAction(IMapModel map, Player executor, Action run) : base(map, executor)
        {
            _run = run;
        }

        public override PlayerActionMode Mode => PlayerActionMode.Ignored;

        public override bool IsPossible(IInteractionMode interactionMode) => true;

        protected override void ExecuteInternal(IInteractionMode interactionMode, out IPlayerAction reverseAction)
        {
            reverseAction = null;
            _run();
        }
    }

    private sealed class RpcJob
    {
        public string Id;
        public string Action;
        public volatile string Response;
        public volatile bool Finished;
        public readonly System.Threading.ManualResetEventSlim Done = new System.Threading.ManualResetEventSlim(false);
    }

    private static readonly object JobsLock = new object();
    private static readonly Dictionary<string, RpcJob> Jobs = new Dictionary<string, RpcJob>();
    private static long _jobCounter;

    /// <summary>Actions that never touch the map or simulation graph and can run directly on the pump.</summary>
    private static bool IsImmediateAction(string key)
    {
        switch (key)
        {
            case "ping":
            case "hud_status":
            case "client_heartbeat":
            case "set_ai_paused":
            case "screenshot":
            case "set_camera":
            case "job_poll":
                return true;
            default:
                return false;
        }
    }

    private static bool IsWriteAction(string key)
    {
        switch (key)
        {
            case "place_buildings":
            case "delete_buildings":
            case "set_speed":
            case "set_acceleration":
            case "undo":
            case "redo":
            case "place_islands":
            case "delete_islands":
            case "save_game":
                return true;
            default:
                return false;
        }
    }

    private static string Ok(object result)
    {
        return JsonConvert.SerializeObject(new Dictionary<string, object> { ["ok"] = true, ["result"] = result });
    }

    public static string HandleRpc(string action, JObject p)
    {
        string key = (action ?? "").ToLowerInvariant();
        try
        {
            if (key == "client_heartbeat")
            {
                return Ok(Heartbeat(p));
            }
            if (key == "job_poll")
            {
                return PollJob(p);
            }
            if (IsImmediateAction(key))
            {
                BridgeState.RecordRpc(key);
                return Ok(Dispatch(key, p));
            }
            return BeginScheduledRpc(key, p);
        }
        catch (RpcException rex)
        {
            return Error(rex.Code, rex.Message);
        }
        catch (Exception ex)
        {
            return Error("INTERNAL", ex.GetType().Name + ": " + ex.Message);
        }
    }

    private static string BeginScheduledRpc(string key, JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        if (IsWriteAction(key)) EnsureNotPaused();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        Player player = session.LocalPlayer;
        PlayerActionManager actions = Field<PlayerActionManager>(session, "PlayerActions");

        RpcJob job = new RpcJob { Id = System.Threading.Interlocked.Increment(ref _jobCounter).ToString(), Action = key };
        lock (JobsLock)
        {
            if (Jobs.Count > 64)
            {
                var stale = new List<string>();
                foreach (KeyValuePair<string, RpcJob> kv in Jobs)
                {
                    if (kv.Value.Finished) stale.Add(kv.Key);
                }
                foreach (string id in stale) Jobs.Remove(id);
            }
            Jobs[job.Id] = job;
        }

        BridgeState.RecordRpc(key);
        var bridgeAction = new BridgeAction(map, player, () =>
        {
            string response;
            try
            {
                response = Ok(Dispatch(key, p));
            }
            catch (RpcException rex)
            {
                response = Error(rex.Code, rex.Message);
            }
            catch (Exception ex)
            {
                response = Error("INTERNAL", ex.GetType().Name + ": " + ex.Message);
            }
            job.Response = response;
            job.Finished = true;
            try { job.Done.Set(); } catch { }
        });

        bool scheduled;
        try
        {
            scheduled = actions.TryScheduleAction(bridgeAction);
        }
        catch (Exception ex)
        {
            RemoveJob(job.Id);
            throw new RpcException("INTERNAL", "failed to schedule '" + key + "': " + ex.Message);
        }
        if (!scheduled)
        {
            RemoveJob(job.Id);
            throw new RpcException("ACTION_REJECTED", "the game's action manager rejected scheduling '" + key + "'");
        }
        return Ok(new Dictionary<string, object> { ["pending"] = true, ["job_id"] = job.Id });
    }

    private static void RemoveJob(string jobId)
    {
        lock (JobsLock)
        {
            RpcJob old;
            if (Jobs.TryGetValue(jobId, out old))
            {
                Jobs.Remove(jobId);
                try { old.Done.Dispose(); } catch { }
            }
        }
    }

    /// <summary>Returns the job id when <paramref name="response"/> is a pending-job envelope, else null.</summary>
    public static string TryGetPendingJobId(string response)
    {
        if (string.IsNullOrEmpty(response) || response.IndexOf("\"pending\":true", StringComparison.Ordinal) < 0) return null;
        try
        {
            JObject jo = JObject.Parse(response);
            return jo["result"]?["job_id"]?.Value<string>();
        }
        catch
        {
            return null;
        }
    }

    /// <summary>Blocks the HTTP worker thread until the scheduled game action produced its response.</summary>
    public static string WaitForJob(string jobId, int timeoutMs)
    {
        RpcJob job;
        lock (JobsLock)
        {
            Jobs.TryGetValue(jobId, out job);
        }
        if (job == null) return Error("NOT_FOUND", "unknown or expired job '" + jobId + "'");
        bool done;
        try
        {
            done = job.Done.Wait(timeoutMs);
        }
        catch (ObjectDisposedException)
        {
            return Error("INTERNAL", "job '" + jobId + "' was disposed before completion");
        }
        if (!done)
        {
            return Error("TIMEOUT", "the game did not run scheduled action '" + job.Action + "' within " + timeoutMs + "ms (is the game window frozen or minimizing?)");
        }
        RemoveJob(jobId);
        return job.Response ?? Error("INTERNAL", "scheduled action '" + job.Action + "' finished without a response");
    }

    private static string PollJob(JObject p)
    {
        string jobId = p["job_id"]?.Value<string>();
        if (string.IsNullOrEmpty(jobId)) return Error("MISSING_PARAM", "job_id is required");
        RpcJob job;
        lock (JobsLock)
        {
            Jobs.TryGetValue(jobId, out job);
        }
        if (job == null) return Error("NOT_FOUND", "unknown or expired job '" + jobId + "'");
        if (!job.Finished) return Ok(new Dictionary<string, object> { ["pending"] = true, ["job_id"] = jobId });
        RemoveJob(jobId);
        return job.Response ?? Error("INTERNAL", "job finished without a response");
    }

    private static string Error(string code, string message)
    {
        return JsonConvert.SerializeObject(new Dictionary<string, object>
        {
            ["ok"] = false,
            ["error"] = new Dictionary<string, object> { ["code"] = code, ["message"] = message }
        });
    }

    private static object Dispatch(string action, JObject p)
    {
        switch ((action ?? "").ToLowerInvariant())
        {
            case "ping":
                return new Dictionary<string, object>
                {
                    ["pong"] = true,
                    ["mod_version"] = AIBridgeMod.ModVersion,
                    ["ai_paused"] = BridgeState.AiPaused,
                    ["client_connected"] = BridgeState.ClientConnected,
                    ["client"] = BridgeState.ClientName,
                    ["tool_calls"] = BridgeState.ToolCalls,
                    ["acceleration"] = AccelerationSummary()
                };

            case "hud_status":
                return HudStatus();

            case "set_ai_paused":
                return SetAiPaused(p);

            case "state":
                return State(p);

            case "list_buildings":
                return ListBuildings(p);

            case "inspect_tile":
                return InspectTile(p);

            case "catalog":
                return Catalog();

            case "building_info":
                return BuildingInfo(p);

            case "tool_availability":
                return ToolAvailability(p);

            case "shape_legend":
                return ShapeLegend();

            case "resources":
                return Resources(p);

            case "island_catalog":
                return IslandCatalog();

            case "island_info":
                return IslandInfo(p);

            case "hub_slots":
                return HubSlotsInfo();

            case "save_game":
                return SaveGame();

            case "debug_tile":
                return DebugTile(p);

            case "extraction_spots":
                return ExtractionSpots(p);

            case "flow_probe":
                return FlowProbe(p);

            case "signal_probe":
                return SignalProbe(p);

            case "place_islands":
                EnsureNotPaused();
                return PlaceIslands(p);

            case "delete_islands":
                EnsureNotPaused();
                return DeleteIslands(p);

            case "place_buildings":
                EnsureNotPaused();
                return PlaceBuildings(p);

            case "delete_buildings":
                EnsureNotPaused();
                return DeleteBuildings(p);

            case "set_speed":
                EnsureNotPaused();
                return SetSpeed(p);

            case "set_acceleration":
                EnsureNotPaused();
                return SetAcceleration(p);

            case "set_camera":
                return SetCamera(p);

            case "undo":
                EnsureNotPaused();
                return ScheduleUndoRedo(true);

            case "redo":
                EnsureNotPaused();
                return ScheduleUndoRedo(false);

            case "get_goals":
                return GetGoals(p);

            case "island_tiles":
                return IslandTiles(p);

            case "screenshot":
                return Screenshot(p);

            default:
                throw new RpcException("UNKNOWN_ACTION", "unknown action '" + action + "'");
        }
    }

    // ------------------------------------------------------------------ HUD / AI control state

    private static object Screenshot(JObject p)
    {
        string path = p["path"]?.Value<string>();
        if (string.IsNullOrWhiteSpace(path))
        {
            path = System.IO.Path.Combine(UnityEngine.Application.persistentDataPath, "shapez2ai_screenshot.png");
        }
        string dir = System.IO.Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir) && !System.IO.Directory.Exists(dir)) System.IO.Directory.CreateDirectory(dir);
        if (System.IO.File.Exists(path)) System.IO.File.Delete(path);
        UnityEngine.ScreenCapture.CaptureScreenshot(path);
        return new Dictionary<string, object> { ["path"] = path, ["captured"] = true };
    }

    private static object Heartbeat(JObject p)
    {
        string client = p["client"]?.Value<string>() ?? "mcp";
        BridgeState.Heartbeat(client);
        return new Dictionary<string, object>
        {
            ["pong"] = true,
            ["ai_paused"] = BridgeState.AiPaused,
            ["tool_calls"] = BridgeState.ToolCalls
        };
    }

    private static object SetAiPaused(JObject p)
    {
        bool? paused = p["paused"]?.Value<bool?>();
        if (!paused.HasValue)
        {
            throw new RpcException("MISSING_PARAM", "provide 'paused' (bool)");
        }
        BridgeState.AiPaused = paused.Value;
        return new Dictionary<string, object> { ["ai_paused"] = BridgeState.AiPaused };
    }

    private static object HudStatus()
    {
        return new Dictionary<string, object>
        {
            ["ai_paused"] = BridgeState.AiPaused,
            ["client_connected"] = BridgeState.ClientConnected,
            ["client"] = BridgeState.ClientName,
            ["ever_connected"] = BridgeState.EverConnected,
            ["tool_calls"] = BridgeState.ToolCalls,
            ["last_action"] = BridgeState.LastAction,
            ["acceleration"] = AccelerationSummary()
        };
    }

    private static void EnsureNotPaused()
    {
        if (BridgeState.AiPaused)
        {
            throw new RpcException("AI_PAUSED", "AI control is paused from the in-game Shapez AI HUD. Click [恢复 AI] in the HUD or call set_ai_paused with paused=false to resume.");
        }
    }

    // ------------------------------------------------------------------ session access

    private static GameSessionOrchestrator RequireSession()
    {
        GameSessionOrchestrator session = GetSession();
        if (session == null)
        {
            throw new RpcException("NO_SESSION", "no active Shapez 2 game session (the game is still in the main menu / loading screen)");
        }
        return session;
    }

    private static GameSessionOrchestrator GetSession()
    {
        FieldInfo bootField = typeof(Game.Orchestration.GameBootstrapper).GetField("GameOrchestrator", BindingFlags.Static | BindingFlags.NonPublic);
        object orchestrator = bootField?.GetValue(null);
        if (orchestrator == null) return null;
        FieldInfo currentField = orchestrator.GetType().GetField("CurrentSubOrchestrator", InstanceFlags);
        return currentField?.GetValue(orchestrator) as GameSessionOrchestrator;
    }

    private static T Field<T>(object target, string name) where T : class
    {
        FieldInfo field = target.GetType().GetField(name, InstanceFlags);
        if (field == null) throw new InvalidOperationException("game field not found: " + name);
        return field.GetValue(target) as T;
    }

    // ------------------------------------------------------------------ state

    private static object State(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        GameMode mode = Field<GameMode>(session, "Mode");
        ResearchManager research = Field<ResearchManager>(session, "Research");
        SimulationSpeedManager speed = Field<SimulationSpeedManager>(session, "SimulationSpeed");
        IShapeRegistry registry = Field<IShapeRegistry>(session, "ShapeRegistry");
        Viewport viewport = session.Viewport;

        bool includeBuildings = p["include_buildings"]?.Value<bool?>() ?? true;
        bool includeIslands = p["include_islands"]?.Value<bool?>() ?? true;
        int maxBuildings = p["max_buildings"]?.Value<int?>() ?? 2000;

        var result = new Dictionary<string, object>
        {
            ["in_game"] = true,
            ["game_version"] = UnityEngine.Application.version,
            ["paused"] = speed.IsPaused,
            ["speed"] = Math.Round(speed.Speed, 4),
            ["acceleration"] = Acceleration.Status(speed),
            ["player_level"] = research.PlayerLevel.Level,
            ["counts"] = new Dictionary<string, object>
            {
                ["buildings"] = map.BuildingCount,
                ["islands"] = map.IslandCount,
                ["stored_shape_kinds"] = research.ShapeStorage.StoredShapes.Count
            },
            ["camera"] = CameraToObj(viewport),
            ["max_building_layer"] = map.MaxBuildingLayer,
            ["goals"] = BuildGoals(research, registry),
        };

        if (includeIslands)
        {
            var islands = new List<object>();
            foreach (IslandModel island in map.Islands)
            {
                islands.Add(IslandToObj(island));
            }
            result["islands"] = islands;
        }

        if (includeBuildings)
        {
            var buildings = new List<object>();
            int count = 0;
            foreach (BuildingModel b in map.Buildings)
            {
                if (count >= maxBuildings)
                {
                    result["buildings_truncated"] = true;
                    break;
                }
                buildings.Add(BuildingToObj(b));
                count++;
            }
            result["buildings"] = buildings;
        }
        result["mode_id"] = mode.BaseId.ToString();
        return result;
    }

    private static Dictionary<string, object> CameraToObj(Viewport viewport)
    {
        return new Dictionary<string, object>
        {
            ["x"] = Math.Round(viewport.Position.x, 2),
            ["y"] = Math.Round(viewport.Position.y, 2),
            ["zoom"] = Math.Round(viewport.Zoom, 2),
            ["rotation_degrees"] = Math.Round(viewport.RotationDegrees, 2),
            ["building_layer"] = viewport.BuildingLayer,
            ["island_layer"] = viewport.IslandLayer
        };
    }

    private static Dictionary<string, object> IslandToObj(IslandModel island)
    {
        GlobalChunkTransform t = island.Transform;
        var obj = new Dictionary<string, object>
        {
            ["id"] = island.Id.ToString(),
            ["definition"] = island.Definition.Id.ToString(),
            ["chunk_x"] = t.Position.x,
            ["chunk_y"] = t.Position.y,
            ["chunk_z"] = t.Position.z,
            ["rotation"] = (int)t.Rotation.Value,
            ["buildings"] = island.BuildingsCount
        };
        try
        {
            GlobalChunkBounds b = island.Bounds;
            obj["bounds"] = new Dictionary<string, object>
            {
                ["min_chunk_x"] = b.Min.x,
                ["min_chunk_y"] = b.Min.y,
                ["max_chunk_x"] = b.Max.x,
                ["max_chunk_y"] = b.Max.y,
                ["min_tile_x"] = b.Min.x * 20,
                ["min_tile_y"] = b.Min.y * 20,
                ["max_tile_x"] = (b.Max.x + 1) * 20 - 1,
                ["max_tile_y"] = (b.Max.y + 1) * 20 - 1,
                ["width_tiles"] = (b.Max.x - b.Min.x + 1) * 20,
                ["height_tiles"] = (b.Max.y - b.Min.y + 1) * 20
            };
        }
        catch
        {
            // bounds are informational; never fail an island listing because of them
        }
        return obj;
    }

    private static Dictionary<string, object> BuildingToObj(BuildingModel b)
    {
        GlobalTileTransform t = b.Transform;
        return new Dictionary<string, object>
        {
            ["id"] = b.Id.ToString(),
            ["definition"] = b.Definition.Id.ToString(),
            ["x"] = t.Position.x,
            ["y"] = t.Position.y,
            ["z"] = t.Position.z,
            ["rotation"] = (int)t.Rotation.Value,
            ["island"] = b.Island.Id.ToString()
        };
    }

    private static string ShapeHash(ShapeId id, IShapeRegistry registry)
    {
        try
        {
            if (registry.TryGetDefinition(id, out ShapeDefinition definition) && definition != null)
            {
                return definition.Hash;
            }
        }
        catch { }
        return id.ToString();
    }

    private static Dictionary<string, ulong> StoredShapes(ResearchManager research, IShapeRegistry registry)
    {
        var stored = new Dictionary<string, ulong>();
        foreach (KeyValuePair<UnifiedShapeId, ulong> kv in research.ShapeStorage.StoredShapes)
        {
            string hash = ShapeHash(kv.Key.Id, registry);
            stored[hash] = stored.TryGetValue(hash, out ulong cur) ? cur + kv.Value : kv.Value;
        }
        return stored;
    }

    private static Dictionary<string, object> BuildGoals(ResearchManager research, IShapeRegistry registry)
    {
        Dictionary<string, ulong> stored = StoredShapes(research, registry);
        var goals = new Dictionary<string, object>();

        // --- current research milestone -------------------------------------
        try
        {
            ResearchLevel current = research.LevelManager.CurrentLevel;
            if (current != null)
            {
                List<int> progress = null;
                try { progress = research.LevelManager.ComputeLevelLineCostIndices(current); } catch { }
                var lines = new List<object>();
                for (int i = 0; i < current.Lines.Count; i++)
                {
                    var costs = new List<object>();
                    foreach (ResearchCostShapes cost in current.Lines[i].Costs)
                    {
                        ulong have = stored.TryGetValue(cost.ShapeHash ?? "", out ulong h) ? h : 0;
                        costs.Add(new Dictionary<string, object>
                        {
                            ["shape"] = cost.ShapeHash,
                            ["amount"] = cost.Amount,
                            ["stored"] = have,
                            ["done"] = have >= cost.Amount
                        });
                    }
                    lines.Add(new Dictionary<string, object>
                    {
                        ["costs"] = costs,
                        ["progress_index"] = progress != null && i < progress.Count ? progress[i] : -1
                    });
                }
                goals["research_level"] = new Dictionary<string, object>
                {
                    ["id"] = current.Id.ToString(),
                    ["lines"] = lines
                };
            }
        }
        catch (Exception ex)
        {
            goals["research_level_error"] = ex.Message;
        }

        // --- hub storage ----------------------------------------------------
        var hubStored = new List<object>();
        foreach (KeyValuePair<string, ulong> kv in stored.OrderByDescending(k => k.Value))
        {
            hubStored.Add(new Dictionary<string, object> { ["shape"] = kv.Key, ["amount"] = kv.Value });
        }
        goals["hub_stored"] = hubStored;

        // --- player level / operator goals -----------------------------------
        var levelGoals = new List<object>();
        try
        {
            foreach (IPlayerLevelGoalLine line in research.PlayerLevelGoals.GoalLines)
            {
                var id = line.Id;
                var entry = new Dictionary<string, object>
                {
                    ["id"] = id.ToString(),
                    ["level"] = research.PlayerLevelGoals.GetLevel(id),
                    ["locked"] = research.PlayerLevelGoals.IsLocked(id),
                    ["can_level_up"] = research.PlayerLevelGoals.CanLevelUp(id)
                };
                string conversion = null;
                try { if (line.TryGetConversionShape(out string c)) conversion = c; } catch { }
                entry["conversion_shape"] = conversion;

                var costs = new List<object>();
                try
                {
                    if (research.PlayerLevelGoals.TryGetNextLevelCosts(id, out IReadOnlyList<IResearchCost> raw))
                    {
                        foreach (IResearchCost c in raw)
                        {
                            if (c is IShapeResearchCost sc)
                            {
                                ulong amount = c is ResearchCostShapes rcs ? rcs.Amount : 0;
                                ulong have = stored.TryGetValue(sc.ShapeHash ?? "", out ulong h) ? h : 0;
                                costs.Add(new Dictionary<string, object>
                                {
                                    ["shape"] = sc.ShapeHash,
                                    ["amount"] = amount,
                                    ["stored"] = have,
                                    ["done"] = amount > 0 && have >= amount
                                });
                            }
                        }
                    }
                }
                catch { }
                entry["next_costs"] = costs;
                levelGoals.Add(entry);
            }
        }
        catch (Exception ex)
        {
            goals["player_level_goals_error"] = ex.Message;
        }
        goals["player_level_goals"] = levelGoals;
        goals["player_level"] = research.PlayerLevel.Level;

        // --- unlocked research + linear upgrade levels -----------------------
        var unlocked = new List<string>();
        try
        {
            foreach (IResearchUpgrade upgrade in research.Layout.AllUpgrades)
            {
                if (research.Progress.IsUnlocked(upgrade)) unlocked.Add(upgrade.Id.ToString());
            }
        }
        catch { }
        goals["research_unlocked"] = unlocked;

        var linear = new Dictionary<string, int>();
        try
        {
            foreach (KeyValuePair<Game.Core.Research.ResearchLinearUpgradeId, int> kv in research.LinearUpgradeManager.Levels)
            {
                linear[kv.Key.ToString()] = kv.Value;
            }
        }
        catch { }
        goals["linear_upgrade_levels"] = linear;

        return goals;
    }

    private static object GetGoals(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        ResearchManager research = Field<ResearchManager>(session, "Research");
        IShapeRegistry registry = Field<IShapeRegistry>(session, "ShapeRegistry");
        return BuildGoals(research, registry);
    }

    // ------------------------------------------------------------------ building queries

    private static object ListBuildings(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");

        int? cx = p["x"]?.Value<int?>();
        int? cy = p["y"]?.Value<int?>();
        int? cz = p["z"]?.Value<int?>();
        int radius = p["radius"]?.Value<int?>() ?? 0;
        string filter = p["definition"]?.Value<string>();
        string islandFilter = p["island"]?.Value<string>();
        int limit = p["limit"]?.Value<int?>() ?? 500;
        if (limit <= 0) limit = int.MaxValue;

        var list = new List<object>();
        int total = 0;
        foreach (BuildingModel b in map.Buildings)
        {
            GlobalTileTransform t = b.Transform;
            if (cx.HasValue && Math.Abs(t.Position.x - cx.Value) > radius) continue;
            if (cy.HasValue && Math.Abs(t.Position.y - cy.Value) > radius) continue;
            if (cz.HasValue && t.Position.z != cz.Value) continue;
            if (!string.IsNullOrEmpty(filter) && b.Definition.Id.ToString().IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
            if (!string.IsNullOrEmpty(islandFilter) && b.Island.Id.ToString() != islandFilter) continue;
            total++;
            if (list.Count < limit) list.Add(BuildingToObj(b));
        }
        return new Dictionary<string, object> { ["total"] = total, ["returned"] = list.Count, ["buildings"] = list };
    }

    private static object InspectTile(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");

        int x = RequireInt(p, "x");
        int y = RequireInt(p, "y");
        short z = (short)(p["z"]?.Value<int?>() ?? 0);
        var pos = new GlobalTileCoordinate(x, y, z);

        var result = new Dictionary<string, object> { ["x"] = x, ["y"] = y, ["z"] = z };

        if (map.TryGetBuilding(pos, out BuildingModel building) && building.Id.ToString() != "0" && building.Definition != null)
        {
            result["building"] = BuildingToObj(building);
        }

        if (map.TryGetIsland(pos, out IslandModel island) && island.Definition != null)
        {
            result["island"] = IslandToObj(island);
            GlobalChunkCoordinate origin = island.Transform.Position;
            IslandTileCoordinate local = pos.ToIslandCoordinate(in origin);
            result["tile_local"] = new Dictionary<string, object> { ["x"] = local.x, ["y"] = local.y, ["z"] = local.z };

            var lq = new IslandLayoutQuery(island.Definition, island.Transform, map.MaxBuildingLayer);
            bool valid = lq.IsValidTile_I(local);
            bool buildable = valid && lq.IsValidAndBuildableTile_I(local);
            bool notch = false;
            try { notch = buildable && lq.GetNotchFlag_I(local).HasValue; } catch { }
            result["valid_tile"] = valid;
            result["buildable"] = buildable;
            result["notch"] = notch;
            result["occupied"] = result.ContainsKey("building");
        }
        else
        {
            result["island"] = null;
            result["valid_tile"] = false;
            result["buildable"] = false;
        }

        try
        {
            GlobalChunkCoordinate chunkPos = pos.ToChunkCoordinate();
            var chunk = new GlobalChunkCoordinate(chunkPos.x, chunkPos.y, 0);
            result["chunk"] = new Dictionary<string, object> { ["x"] = chunk.x, ["y"] = chunk.y };
            IMapResourceSource resource = map.ResourcesAccessor.GetResourceAt_GC(chunk);
            if (resource is IShapeMapResourceSource shapeRes && shapeRes.ShapeLookup_G.TryGetValue(chunk, out var shapeDef) && shapeDef != null)
            {
                result["resource"] = new Dictionary<string, object>
                {
                    ["kind"] = "shape",
                    ["shape"] = shapeDef.Hash,
                    ["patch_chunks"] = shapeRes.Chunks_G.Count
                };
            }
            else if (resource is IFluidMapResourceSource fluidRes && fluidRes.Fluid != null)
            {
                result["resource"] = new Dictionary<string, object>
                {
                    ["kind"] = "fluid",
                    ["fluid"] = fluidRes.Fluid.ToString(),
                    ["patch_chunks"] = fluidRes.Chunks_G.Count
                };
            }
            else
            {
                result["resource"] = null;
            }
        }
        catch
        {
            // resource lookup is additive; keep the core tile answer working even if generation fails
        }

        return result;
    }

    private static object Catalog()
    {
        GameSessionOrchestrator session = RequireSession();
        GameMode mode = Field<GameMode>(session, "Mode");

        var groups = new List<object>();
        foreach (IBuildingDefinitionGroup group in mode.Buildings.All)
        {
            var defs = new List<object>();
            foreach (IBuildingDefinition def in group.Definitions)
            {
                bool configurable = false;
                try { configurable = def.CanCreateConfiguration(); } catch { }
                defs.Add(new Dictionary<string, object>
                {
                    ["id"] = def.Id.ToString(),
                    ["configurable"] = configurable
                });
            }
            groups.Add(new Dictionary<string, object>
            {
                ["group"] = group.Id.ToString(),
                ["player_buildable"] = group.PlayerBuildable,
                ["definitions"] = defs
            });
        }
        return new Dictionary<string, object> { ["groups"] = groups, ["group_count"] = groups.Count };
    }

    private static object IslandTiles(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        string islandId = p["island_id"]?.Value<string>();
        if (string.IsNullOrEmpty(islandId))
        {
            throw new RpcException("MISSING_PARAM", "island_id is required (read island ids from action 'state')");
        }

        IslandModel island = default;
        bool found = false;
        foreach (IslandModel candidate in map.Islands)
        {
            if (candidate.Id.ToString() == islandId)
            {
                island = candidate;
                found = true;
                break;
            }
        }
        if (!found) throw new RpcException("NOT_FOUND", "island '" + islandId + "' not found");

        HashSet<int> wanted = null;
        if (p["layers"] is JArray layerArr && layerArr.Count > 0)
        {
            wanted = new HashSet<int>(layerArr.Select(v => v.Value<int>()));
        }
        return BuildTileLayers(map, island, wanted);
    }

    private static object BuildTileLayers(IMapModel map, IslandModel island, HashSet<int> wantedLayers)
    {
        GlobalChunkBounds bounds = island.Bounds;
        int minX = bounds.Min.x * 20;
        int maxX = (bounds.Max.x + 1) * 20 - 1;
        int minY = bounds.Min.y * 20;
        int maxY = (bounds.Max.y + 1) * 20 - 1;
        int maxLayer = Math.Min((int)map.MaxBuildingLayer, 8);
        GlobalChunkCoordinate origin = island.Transform.Position;
        var lq = new IslandLayoutQuery(island.Definition, island.Transform, map.MaxBuildingLayer);

        var layers = new List<object>();
        for (int z = 0; z <= maxLayer; z++)
        {
            if (wantedLayers != null && !wantedLayers.Contains(z)) continue;
            var rows = new List<string>();
            for (int y = minY; y <= maxY; y++)
            {
                var sb = new StringBuilder(maxX - minX + 1);
                for (int x = minX; x <= maxX; x++)
                {
                    var pos = new GlobalTileCoordinate(x, y, (short)z);
                    IslandTileCoordinate local = pos.ToIslandCoordinate(in origin);
                    if (!lq.IsValidTile_I(local))
                    {
                        sb.Append(' ');
                        continue;
                    }
                    if (map.TryGetBuilding(pos, out BuildingModel b) && b.Definition != null)
                    {
                        sb.Append('B');
                    }
                    else if (lq.IsValidAndBuildableTile_I(local))
                    {
                        bool notch = false;
                        try { notch = lq.GetNotchFlag_I(local).HasValue; } catch { }
                        sb.Append(notch ? 'n' : '#');
                    }
                    else
                    {
                        sb.Append('.');
                    }
                }
                rows.Add(sb.ToString());
            }
            layers.Add(new Dictionary<string, object>
            {
                ["layer"] = z,
                ["x0"] = minX,
                ["y0"] = minY,
                ["width"] = maxX - minX + 1,
                ["height"] = maxY - minY + 1,
                ["rows"] = rows
            });
        }

        return new Dictionary<string, object>
        {
            ["island"] = IslandToObj(island),
            ["legend"] = new Dictionary<string, string>
            {
                ["#"] = "buildable, empty",
                ["n"] = "buildable tile flagged as notch; most buildings (AllowPlaceOnNotch=false) cannot be placed here",
                ["B"] = "occupied by a building",
                ["."] = "valid island tile, not buildable",
                ["space"] = "not part of the island"
            },
            ["layers"] = layers
        };
    }

    // ------------------------------------------------------------------ mutations

    private static object PlaceBuildings(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        GameMode mode = Field<GameMode>(session, "Mode");
        Player player = session.LocalPlayer;
        PlayerActionManager actions = Field<PlayerActionManager>(session, "PlayerActions");

        JArray items = p["items"] as JArray;
        if (items == null || items.Count == 0)
        {
            throw new RpcException("MISSING_PARAM", "items[] is required: [{x,y,z?,rotation?,definition}]");
        }
        bool defaultForce = p["force"]?.Value<bool?>() ?? true;

        var results = new List<object>();
        int succeeded = 0;
        foreach (JToken token in items)
        {
            var item = token as JObject;
            if (item == null)
            {
                results.Add(new Dictionary<string, object> { ["ok"] = false, ["error"] = "item must be an object" });
                continue;
            }
            var entry = new Dictionary<string, object>();
            try
            {
                int x = RequireInt(item, "x");
                int y = RequireInt(item, "y");
                int z = item["z"]?.Value<int?>() ?? 0;
                int rotation = ((item["rotation"]?.Value<int?>() ?? 0) % 4 + 4) % 4;
                string definitionName = item["definition"]?.Value<string>() ?? item["building"]?.Value<string>();
                bool force = item["force"]?.Value<bool?>() ?? defaultForce;

                entry["x"] = x; entry["y"] = y; entry["z"] = z; entry["rotation"] = rotation;

                if (string.IsNullOrWhiteSpace(definitionName))
                {
                    entry["ok"] = false; entry["error"] = "missing_definition";
                    results.Add(entry); continue;
                }

                IBuildingDefinition definition = ResolveDefinition(mode, definitionName.Trim());
                if (definition == null)
                {
                    entry["ok"] = false; entry["error"] = "unknown_definition";
                    results.Add(entry); continue;
                }
                entry["definition"] = definition.Id.ToString();

                var gt = new GlobalTileTransform(new GlobalTileCoordinate(x, y, (short)z), new GridRotation((byte)rotation));
                if (!map.TryGetIsland(gt.Position, out IslandModel island) || island.Definition == null)
                {
                    entry["ok"] = false; entry["error"] = "no_island_at_position";
                    results.Add(entry); continue;
                }

                IBuildingConfiguration configuration = null;
                try
                {
                    if (definition.TryCreateConfiguration(out IBuildingConfiguration created)) configuration = created;
                }
                catch { }

                GlobalChunkCoordinate origin = island.Transform.Position;
                IslandTileTransform local = gt.To_I(in origin);
                var payload = new PlaceBuildingPayload(island.Id, definition, configuration, in local, forceAllowPlace: force);
                var data = new ModifyBuildingsPayload(
                    new List<PlaceBuildingPayload> { payload },
                    Array.Empty<DeleteBuildingPayload>(),
                    BlueprintCurrency.Zero);
                var action = new ActionModifyBuildings(map, player, data, useBunchEditMode: true);
                bool ok = actions.TryExecuteActionImmediate(action);
                entry["ok"] = ok;
                if (!ok)
                {
                    entry["error"] = "placement_rejected";
                }
                else
                {
                    succeeded++;
                    if (map.TryGetBuilding(gt.Position, out BuildingModel placed) && placed.Definition != null)
                    {
                        entry["building"] = BuildingToObj(placed);
                    }
                }
            }
            catch (Exception ex)
            {
                entry["ok"] = false;
                entry["error"] = ex.GetType().Name + ": " + ex.Message;
            }
            results.Add(entry);
        }

        return new Dictionary<string, object>
        {
            ["succeeded"] = succeeded,
            ["failed"] = results.Count - succeeded,
            ["results"] = results
        };
    }

    private static object DeleteBuildings(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        Player player = session.LocalPlayer;
        PlayerActionManager actions = Field<PlayerActionManager>(session, "PlayerActions");

        bool defaultForce = p["force"]?.Value<bool?>() ?? true;
        var targets = new List<KeyValuePair<BuildingModel, bool>>();
        var results = new List<object>();

        if (p["items"] is JArray items)
        {
            foreach (JToken token in items)
            {
                var item = token as JObject;
                if (item == null) continue;
                int x = RequireInt(item, "x");
                int y = RequireInt(item, "y");
                short z = (short)(item["z"]?.Value<int?>() ?? 0);
                bool force = item["force"]?.Value<bool?>() ?? defaultForce;
                var pos = new GlobalTileCoordinate(x, y, z);
                if (map.TryGetBuilding(pos, out BuildingModel b) && b.Definition != null)
                {
                    targets.Add(new KeyValuePair<BuildingModel, bool>(b, force));
                }
                else
                {
                    results.Add(new Dictionary<string, object> { ["ok"] = false, ["x"] = x, ["y"] = y, ["z"] = z, ["error"] = "no_building_at_position" });
                }
            }
        }

        if (p["ids"] is JArray ids)
        {
            var wanted = new HashSet<string>(ids.Select(v => v.ToString()));
            foreach (BuildingModel b in map.Buildings)
            {
                if (wanted.Contains(b.Id.ToString()))
                {
                    targets.Add(new KeyValuePair<BuildingModel, bool>(b, defaultForce));
                    wanted.Remove(b.Id.ToString());
                }
            }
            foreach (string missing in wanted)
            {
                results.Add(new Dictionary<string, object> { ["ok"] = false, ["id"] = missing, ["error"] = "no_building_with_id" });
            }
        }

        if (targets.Count == 0 && results.Count == 0)
        {
            throw new RpcException("MISSING_PARAM", "items[] ({x,y,z}) or ids[] is required");
        }

        var deleteList = new List<DeleteBuildingPayload>();
        var described = new List<object>();
        foreach (KeyValuePair<BuildingModel, bool> target in targets)
        {
            deleteList.Add(new DeleteBuildingPayload(target.Key.Id, forceAllowDelete: target.Value));
            described.Add(BuildingToObj(target.Key));
        }

        bool executed = false;
        string batchError = null;
        if (deleteList.Count > 0)
        {
            try
            {
                var data = new ModifyBuildingsPayload(Array.Empty<PlaceBuildingPayload>(), deleteList, BlueprintCurrency.Zero);
                var action = new ActionModifyBuildings(map, player, data, useBunchEditMode: true);
                executed = actions.TryExecuteActionImmediate(action);
                if (!executed) batchError = "delete_rejected";
            }
            catch (Exception ex)
            {
                batchError = ex.GetType().Name + ": " + ex.Message;
            }
        }

        foreach (object d in described)
        {
            results.Add(new Dictionary<string, object> { ["ok"] = executed, ["building"] = d, ["error"] = batchError });
        }

        return new Dictionary<string, object>
        {
            ["deleted"] = executed ? deleteList.Count : 0,
            ["requested"] = deleteList.Count,
            ["results"] = results
        };
    }

    private static object SetSpeed(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        SimulationSpeedManager speed = Field<SimulationSpeedManager>(session, "SimulationSpeed");

        bool? paused = p["paused"]?.Value<bool?>();
        float? wantedSpeed = p["speed"]?.Value<float?>();

        if (!paused.HasValue && !wantedSpeed.HasValue)
        {
            throw new RpcException("MISSING_PARAM", "provide 'paused' (bool) and/or 'speed' (0..25)");
        }

        if (wantedSpeed.HasValue && wantedSpeed.Value < 0) throw new RpcException("INVALID_PARAM", "speed must be >= 0");
        Acceleration.OnExternalSpeedChange();

        if (paused.HasValue)
        {
            if (paused.Value)
            {
                speed.IsPaused = true;
            }
            else if (speed.IsPaused)
            {
                speed.Speed = wantedSpeed.HasValue && wantedSpeed.Value > 0 ? wantedSpeed.Value : 1f;
            }
        }
        if (wantedSpeed.HasValue)
        {
            speed.Speed = wantedSpeed.Value;
        }

        return new Dictionary<string, object>
        {
            ["paused"] = speed.IsPaused,
            ["speed"] = Math.Round(speed.Speed, 4)
        };
    }

    private static Dictionary<string, object> AccelerationSummary()
    {
        int level = Acceleration.Level;
        return new Dictionary<string, object>
        {
            ["level"] = level,
            ["multiplier"] = level > 0 ? Acceleration.Multipliers[level] : 1f,
            ["label"] = Acceleration.LabelFor(level)
        };
    }

    private static object SetAcceleration(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        SimulationSpeedManager speed = Field<SimulationSpeedManager>(session, "SimulationSpeed");
        try
        {
            return Acceleration.Set(speed, p);
        }
        catch (ArgumentException ex)
        {
            throw new RpcException("INVALID_PARAM", ex.Message);
        }
    }

    /// <summary>Main-thread entry used by the HUD arrow button to cycle 2x → 5x → 10x.</summary>
    public static Dictionary<string, object> ApplyAccelerationFromHud(int level)
    {
        try
        {
            GameSessionOrchestrator session = RequireSession();
            SimulationSpeedManager speed = Field<SimulationSpeedManager>(session, "SimulationSpeed");
            return Acceleration.Enable(speed, level, "hud");
        }
        catch (Exception ex)
        {
            return new Dictionary<string, object> { ["enabled"] = false, ["applied"] = false, ["error"] = ex.Message };
        }
    }

    private static object SetCamera(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        Viewport viewport = session.Viewport;

        bool hasX = p["x"] != null && p["x"].Type != JTokenType.Null;
        bool hasY = p["y"] != null && p["y"].Type != JTokenType.Null;
        if (hasX != hasY)
        {
            throw new RpcException("MISSING_PARAM", "set_camera needs both 'x' and 'y' together (global tile coordinates)");
        }
        if (hasX && hasY)
        {
            int tx = p["x"].Value<int>();
            int ty = p["y"].Value<int>();
            WorldCoordinate center = new GlobalTileCoordinate(tx, ty, 0).ToCenter_W();
            viewport.Position = new double2(center.x, center.y);
        }
        if (p["zoom"] != null && p["zoom"].Type != JTokenType.Null)
        {
            float rawZoom = p["zoom"].Value<float>();
            float zoom = (float)Math.Max(10.0, Math.Min(4000.0, rawZoom));
            viewport.Zoom = zoom;
            viewport.TargetZoom = zoom;
        }
        if (p["rotation"] != null && p["rotation"].Type != JTokenType.Null)
        {
            float rot = p["rotation"].Value<float>();
            rot = ((rot % 360f) + 360f) % 360f;
            viewport.RotationDegrees = rot;
        }
        if (p["building_layer"] != null && p["building_layer"].Type != JTokenType.Null)
        {
            viewport.BuildingLayer = (short)Math.Max(0, Math.Min(32, p["building_layer"].Value<int>()));
        }
        if (p["island_layer"] != null && p["island_layer"].Type != JTokenType.Null)
        {
            viewport.IslandLayer = (short)Math.Max(0, Math.Min(32, p["island_layer"].Value<int>()));
        }
        return CameraToObj(viewport);
    }

    private static object ScheduleUndoRedo(bool undo)
    {
        GameSessionOrchestrator session = RequireSession();
        PlayerActionManager actions = Field<PlayerActionManager>(session, "PlayerActions");
        bool can = undo ? actions.CanUndo() : actions.CanRedo();
        if (can)
        {
            if (undo) actions.ScheduleUndo();
            else actions.ScheduleRedo();
        }
        return new Dictionary<string, object>
        {
            ["scheduled"] = can,
            ["can_undo"] = actions.CanUndo(),
            ["can_redo"] = actions.CanRedo(),
            ["has_undo"] = actions.HasActionsOnUndoStack,
            ["has_redo"] = actions.HasActionsOnRedoStack
        };
    }

    // ------------------------------------------------------------------ building metadata

    private static string DirectionName(object direction)
    {
        if (direction == null) return "";
        Type t = direction.GetType();
        foreach (string name in new[] { "East", "South", "West", "North", "Up", "Down" })
        {
            try
            {
                FieldInfo f = t.GetField(name, BindingFlags.Public | BindingFlags.Static);
                if (f != null)
                {
                    object v = f.GetValue(null);
                    if (v != null && v.Equals(direction)) return name;
                }
            }
            catch { }
        }
        return direction.ToString();
    }

    private static string ConnectorKind(string typeName)
    {
        bool output = typeName.IndexOf("Output", StringComparison.OrdinalIgnoreCase) >= 0;
        bool input = typeName.IndexOf("Input", StringComparison.OrdinalIgnoreCase) >= 0;
        string medium = typeName.IndexOf("Fluid", StringComparison.OrdinalIgnoreCase) >= 0 ? "fluid"
            : typeName.IndexOf("Signal", StringComparison.OrdinalIgnoreCase) >= 0 ? "signal"
            : "item";
        string dir = output ? "out" : input ? "in" : "junction";
        return medium + "_" + dir;
    }

    private static object BuildingInfo(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        GameMode mode = Field<GameMode>(session, "Mode");
        string name = p["definition"]?.Value<string>();
        if (string.IsNullOrWhiteSpace(name))
        {
            throw new RpcException("MISSING_PARAM", "definition is required (definition id or group id)");
        }
        IBuildingDefinition def = ResolveDefinition(mode, name.Trim());
        if (def == null) throw new RpcException("NOT_FOUND", "unknown building definition or group '" + name + "'");

        string groupId = "";
        bool playerBuildable = true;
        try
        {
            if (def.CustomData.TryGet<IBuildingDefinitionGroup>(out IBuildingDefinitionGroup group) && group != null)
            {
                groupId = group.Id.ToString();
                playerBuildable = group.PlayerBuildable;
            }
        }
        catch { }

        var tiles = new List<object>();
        int minX = int.MaxValue, minY = int.MaxValue, minZ = int.MaxValue, maxX = int.MinValue, maxY = int.MinValue, maxZ = int.MinValue;
        var connectors = new List<object>();
        try
        {
            IBuildingConnectorData data = def.ConnectorData;
            if (data != null)
            {
                if (data.Tiles != null)
                {
                    foreach (TileVector tv in data.Tiles)
                    {
                        tiles.Add(new Dictionary<string, object> { ["x"] = tv.x, ["y"] = tv.y, ["z"] = (int)tv.z });
                        minX = Math.Min(minX, tv.x); maxX = Math.Max(maxX, tv.x);
                        minY = Math.Min(minY, tv.y); maxY = Math.Max(maxY, tv.y);
                        minZ = Math.Min(minZ, (int)tv.z); maxZ = Math.Max(maxZ, (int)tv.z);
                    }
                }
                if (data.AllBuildingConnectors != null)
                {
                    foreach (IBuildingIO io in data.AllBuildingConnectors)
                    {
                        object posX = null, posY = null, posZ = null, direction = null;
                        string ioType = io.GetType().Name;
                        try
                        {
                            FieldInfo fx = io.GetType().GetField("Position_L", InstanceFlags | BindingFlags.Public);
                            if (fx != null)
                            {
                                object v = fx.GetValue(io);
                                if (v != null)
                                {
                                    Type vt = v.GetType();
                                    posX = vt.GetField("x")?.GetValue(v);
                                    posY = vt.GetField("y")?.GetValue(v);
                                    posZ = vt.GetField("z")?.GetValue(v);
                                }
                            }
                            PropertyInfo dirProp = io.GetType().GetProperty("TileDirection", InstanceFlags | BindingFlags.Public);
                            if (dirProp != null) direction = dirProp.GetValue(io);
                        }
                        catch { }
                        connectors.Add(new Dictionary<string, object>
                        {
                            ["x"] = posX,
                            ["y"] = posY,
                            ["z"] = posZ,
                            ["direction"] = DirectionName(direction),
                            ["kind"] = ConnectorKind(ioType),
                            ["io_type"] = ioType
                        });
                    }
                }
            }
        }
        catch (Exception ex)
        {
            connectors.Add(new Dictionary<string, object> { ["error"] = ex.Message });
        }

        var result = new Dictionary<string, object>
        {
            ["id"] = def.Id.ToString(),
            ["group"] = groupId,
            ["player_buildable"] = playerBuildable,
            ["tiles"] = tiles,
            ["connectors"] = connectors
        };
        if (tiles.Count > 0)
        {
            result["size"] = new Dictionary<string, object>
            {
                ["width"] = maxX - minX + 1,
                ["height"] = maxY - minY + 1,
                ["layers"] = maxZ - minZ + 1
            };
        }
        return result;
    }

    private static string CleanName(string raw)
    {
        if (string.IsNullOrEmpty(raw)) return raw;
        int idx = raw.IndexOf(" (", StringComparison.Ordinal);
        return idx > 0 ? raw.Substring(0, idx) : raw;
    }

    private static string ReadColorCode(object color)
    {
        if (color == null) return null;
        try
        {
            PropertyInfo prop = color.GetType().GetProperty("Code", InstanceFlags | BindingFlags.Public);
            if (prop != null) return prop.GetValue(color)?.ToString();
        }
        catch { }
        try
        {
            foreach (Type it in color.GetType().GetInterfaces())
            {
                if (it.Name != "IShapeColor") continue;
                PropertyInfo prop = it.GetProperty("Code");
                if (prop != null) return prop.GetValue(color)?.ToString();
            }
        }
        catch { }
        return null;
    }

    private static object ShapeLegend()
    {
        GameSessionOrchestrator session = RequireSession();
        GameMode mode = Field<GameMode>(session, "Mode");
        var parts = new List<object>();
        try
        {
            foreach (var part in mode.ShapesConfiguration.Parts)
            {
                parts.Add(new Dictionary<string, object>
                {
                    ["code"] = part.Code.ToString(),
                    ["name"] = CleanName(part.ToString()),
                    ["allow_color"] = part.AllowColor
                });
            }
        }
        catch { }
        var colors = new List<object>();
        try
        {
            foreach (var color in mode.ShapeColorScheme.Colors)
            {
                colors.Add(new Dictionary<string, object> { ["code"] = color.Code.ToString(), ["name"] = CleanName(color.ToString()) });
            }
        }
        catch { }
        var obtainable = new List<string>();
        try
        {
            foreach (var color in mode.ShapeColorScheme.PlayerObtainableColors) obtainable.Add(color.Code.ToString());
        }
        catch { }
        return new Dictionary<string, object>
        {
            ["parts"] = parts,
            ["colors"] = colors,
            ["player_obtainable_color_codes"] = obtainable,
            ["part_count"] = mode.ShapesConfiguration.PartCount
        };
    }

    // ------------------------------------------------------------------ map resources

    private static int ClampInt(JObject p, string key, int fallback, int min, int max)
    {
        int value = p[key]?.Value<int?>() ?? fallback;
        return Math.Max(min, Math.Min(max, value));
    }

    private static object Resources(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        IGameResourcesAccessor accessor = map.ResourcesAccessor;

        int radius = ClampInt(p, "radius_superchunks", 1, 0, 3);
        int limit = ClampInt(p, "limit", 200, 1, 5000);

        int centerX = 0, centerY = 0;
        if (p["x"] != null && p["y"] != null && p["x"].Type != JTokenType.Null && p["y"].Type != JTokenType.Null)
        {
            centerX = p["x"].Value<int>();
            centerY = p["y"].Value<int>();
        }
        else
        {
            foreach (IslandModel isl in map.Islands)
            {
                centerX = isl.Transform.Position.x;
                centerY = isl.Transform.Position.y;
                break;
            }
        }
        var centerChunk = new GlobalChunkCoordinate(centerX, centerY, 0);
        SuperChunkCoordinate originSC = centerChunk.To_SC();

        var superChunks = new List<MapSuperChunk>();
        var seenSC = new HashSet<MapSuperChunk>();
        IGameResourcesMap resourcesMap = accessor as IGameResourcesMap;
        if (resourcesMap != null)
        {
            for (int dx = -radius; dx <= radius; dx++)
            {
                for (int dy = -radius; dy <= radius; dy++)
                {
                    try
                    {
                        MapSuperChunk sc = resourcesMap.GetOrCreateSuperChunkAt_SC(originSC + new SuperChunkVector(dx, dy));
                        if (sc != null && seenSC.Add(sc)) superChunks.Add(sc);
                    }
                    catch { }
                }
            }
        }
        else if (accessor != null)
        {
            foreach (MapSuperChunk sc in accessor.SuperChunks)
            {
                if (sc != null && seenSC.Add(sc)) superChunks.Add(sc);
            }
        }

        var shapePatches = new List<Dictionary<string, object>>();
        var fluidPatches = new List<Dictionary<string, object>>();

        foreach (MapSuperChunk sc in superChunks)
        {
            try
            {
                foreach (IShapeMapResourceSource src in sc.ResourcesOfType<IShapeMapResourceSource>())
                {
                    var byShape = new Dictionary<string, List<GlobalChunkCoordinate>>();
                    foreach (var pair in src.DefinitionAtChunks_G)
                    {
                        string hash = pair.Item1 != null ? pair.Item1.Hash : "?";
                        if (!byShape.TryGetValue(hash, out var list))
                        {
                            list = new List<GlobalChunkCoordinate>();
                            byShape[hash] = list;
                        }
                        list.Add(pair.Item2);
                    }
                    foreach (KeyValuePair<string, List<GlobalChunkCoordinate>> kv in byShape)
                    {
                        shapePatches.Add(PatchToObj("shape", kv.Key, kv.Value));
                    }
                }
                foreach (IFluidMapResourceSource src in sc.ResourcesOfType<IFluidMapResourceSource>())
                {
                    var list = new List<GlobalChunkCoordinate>();
                    foreach (GlobalChunkCoordinate gc in src.Chunks_G) list.Add(gc);
                    string fluid = "?";
                    string fluidCode = null;
                    if (src.Fluid != null)
                    {
                        fluid = CleanName(src.Fluid.ToString());
                        try
                        {
                            FieldInfo colorField = src.Fluid.GetType().GetField("Color", InstanceFlags | BindingFlags.Public);
                            object color = colorField != null ? colorField.GetValue(src.Fluid) : null;
                            fluidCode = ReadColorCode(color);
                        }
                        catch { }
                    }
                    var patch = PatchToObj("fluid", fluid, list);
                    patch["fluid_code"] = fluidCode;
                    fluidPatches.Add(patch);
                }
            }
            catch { }
        }

        Comparison<Dictionary<string, object>> byDistance = (a, b) => PatchDistance(a, centerX, centerY).CompareTo(PatchDistance(b, centerX, centerY));
        shapePatches.Sort(byDistance);
        fluidPatches.Sort(byDistance);

        bool truncated = false;
        if (shapePatches.Count > limit)
        {
            shapePatches.RemoveRange(limit, shapePatches.Count - limit);
            truncated = true;
        }
        if (fluidPatches.Count > limit)
        {
            fluidPatches.RemoveRange(limit, fluidPatches.Count - limit);
            truncated = true;
        }

        return new Dictionary<string, object>
        {
            ["center_chunk"] = new Dictionary<string, object> { ["x"] = centerX, ["y"] = centerY },
            ["radius_superchunks"] = radius,
            ["superchunks_scanned"] = superChunks.Count,
            ["shape_patches"] = shapePatches,
            ["fluid_patches"] = fluidPatches,
            ["truncated"] = truncated
        };
    }

    private static int PatchDistance(Dictionary<string, object> patch, int cx, int cy)
    {
        var center = patch["center"] as Dictionary<string, object>;
        if (center == null) return int.MaxValue;
        int x = center["chunk_x"] is int ix ? ix : 0;
        int y = center["chunk_y"] is int iy ? iy : 0;
        return Math.Abs(x - cx) + Math.Abs(y - cy);
    }

    private static Dictionary<string, object> PatchToObj(string kind, string value, List<GlobalChunkCoordinate> chunks)
    {
        int minX = int.MaxValue, minY = int.MaxValue, maxX = int.MinValue, maxY = int.MinValue;
        long sumX = 0, sumY = 0;
        var list = new List<object>();
        foreach (GlobalChunkCoordinate gc in chunks)
        {
            minX = Math.Min(minX, gc.x); maxX = Math.Max(maxX, gc.x);
            minY = Math.Min(minY, gc.y); maxY = Math.Max(maxY, gc.y);
            sumX += gc.x; sumY += gc.y;
            list.Add(new Dictionary<string, object> { ["chunk_x"] = gc.x, ["chunk_y"] = gc.y });
        }
        int n = Math.Max(1, chunks.Count);
        var patch = new Dictionary<string, object>
        {
            ["kind"] = kind,
            ["size"] = chunks.Count,
            ["center"] = new Dictionary<string, object>
            {
                ["chunk_x"] = (int)Math.Round((double)sumX / n),
                ["chunk_y"] = (int)Math.Round((double)sumY / n),
                ["tile_x"] = (int)Math.Round((double)sumX / n) * 20 + 10,
                ["tile_y"] = (int)Math.Round((double)sumY / n) * 20 + 10
            },
            ["bounds"] = new Dictionary<string, object>
            {
                ["min_chunk_x"] = minX,
                ["min_chunk_y"] = minY,
                ["max_chunk_x"] = maxX,
                ["max_chunk_y"] = maxY,
                ["min_tile_x"] = minX * 20,
                ["min_tile_y"] = minY * 20,
                ["max_tile_x"] = (maxX + 1) * 20 - 1,
                ["max_tile_y"] = (maxY + 1) * 20 - 1
            },
            ["chunks"] = list
        };
        if (kind == "shape") patch["shape"] = value;
        else patch["fluid"] = value;
        return patch;
    }

    // ------------------------------------------------------------------ island catalog / placement

    /// <summary>Read-only per-group availability using the game's own placement rules for the active player.</summary>
    private static object ToolAvailability(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        GameMode mode = Field<GameMode>(session, "Mode");
        Player player = session.LocalPlayer;
        PlayerActionManager actions = Field<PlayerActionManager>(session, "PlayerActions");
        IInteractionMode interaction = GetInteractionMode(actions);
        if (interaction == null) throw new RpcException("UNAVAILABLE", "cannot read the active interaction mode");
        var groups = new List<object>();
        int available = 0;
        foreach (IBuildingDefinitionGroup group in mode.Buildings.All)
        {
            bool allowed = interaction.AllowBuildingGroup(player, group.Id, IslandDefinitionId.Invalid);
            if (allowed) available++;
            groups.Add(new Dictionary<string, object>
            {
                ["group"] = group.Id.ToString(),
                ["available"] = allowed
            });
        }
        return new Dictionary<string, object>
        {
            ["groups"] = groups,
            ["total"] = groups.Count,
            ["available_count"] = available,
            ["rule"] = "IInteractionMode.AllowBuildingGroup(player, groupId, IslandDefinitionId.Invalid)"
        };
    }

    private static IIslandDefinition ResolveIslandDefinition(GameMode mode, string name)
    {
        if (string.IsNullOrWhiteSpace(name)) return null;
        foreach (IIslandDefinition def in mode.Islands.AllDefinitions)
        {
            if (string.Equals(def.Id.ToString(), name, StringComparison.OrdinalIgnoreCase)) return def;
        }
        return null;
    }

    private static IInteractionMode GetInteractionMode(PlayerActionManager actions)
    {
        try
        {
            if (actions == null) return null;
            return Field<IInteractionMode>(actions, "InteractionMode");
        }
        catch
        {
            return null;
        }
    }

    private static object IslandCatalog()
    {
        GameSessionOrchestrator session = RequireSession();
        GameMode mode = Field<GameMode>(session, "Mode");
        var byGroup = new Dictionary<string, List<object>>();
        var groupOrder = new List<string>();
        int total = 0;
        foreach (IIslandDefinition def in mode.Islands.AllDefinitions)
        {
            string groupId = "";
            try
            {
                if (def.CustomData.TryGet<IIslandDefinitionGroup>(out IIslandDefinitionGroup group) && group != null) groupId = group.Id.ToString();
            }
            catch { }

            var chunkList = new List<object>();
            string size = null;
            try
            {
                IReadOnlyList<ChunkVector> positions = def.Layout.GetChunkPositions();
                int minX = int.MaxValue, minY = int.MaxValue, maxX = int.MinValue, maxY = int.MinValue;
                foreach (ChunkVector cv in positions)
                {
                    chunkList.Add(new Dictionary<string, object> { ["x"] = cv.x, ["y"] = cv.y, ["z"] = (int)cv.z });
                    minX = Math.Min(minX, cv.x); maxX = Math.Max(maxX, cv.x);
                    minY = Math.Min(minY, cv.y); maxY = Math.Max(maxY, cv.y);
                }
                if (positions.Count > 0) size = (maxX - minX + 1) + "x" + (maxY - minY + 1);
            }
            catch { }

            int? chunkCost = null;
            try
            {
                if (def.CustomData.TryGet<ChunkCostProvider>(out ChunkCostProvider cp) && cp != null) chunkCost = cp.ChunkCost.Amount;
            }
            catch { }

            var entry = new Dictionary<string, object>
            {
                ["id"] = def.Id.ToString(),
                ["group"] = groupId,
                ["chunks"] = chunkList,
                ["chunk_count"] = chunkList.Count,
                ["size"] = size,
                ["chunk_cost"] = chunkCost
            };
            if (!byGroup.TryGetValue(groupId, out var list))
            {
                list = new List<object>();
                byGroup[groupId] = list;
                groupOrder.Add(groupId);
            }
            list.Add(entry);
            total++;
        }
        var groups = new List<object>();
        foreach (string gid in groupOrder)
        {
            groups.Add(new Dictionary<string, object> { ["group"] = gid, ["definitions"] = byGroup[gid] });
        }
        return new Dictionary<string, object> { ["groups"] = groups, ["group_count"] = groups.Count, ["definition_count"] = total };
    }

    // ------------------------------------------------------------------ island connector metadata / hub slots

    private static string RotationName(int rotation)
    {
        switch (((rotation % 4) + 4) % 4)
        {
            case 0: return "East";
            case 1: return "South";
            case 2: return "West";
            case 3: return "North";
            default: return rotation.ToString();
        }
    }

    private static void ReadIslandConnectors(object data, List<object> target)
    {
        if (data == null) return;
        object listObj = null;
        try
        {
            Type t = data.GetType();
            FieldInfo f = t.GetField("AllConnections", InstanceFlags) ?? t.GetField("Connectors", InstanceFlags);
            if (f != null) listObj = f.GetValue(data);
            if (listObj == null)
            {
                PropertyInfo prop = t.GetProperty("Connectors", InstanceFlags | BindingFlags.Public);
                if (prop != null) listObj = prop.GetValue(data);
            }
        }
        catch { }
        // IslandConnectorData keeps its entries in a private array and implements the
        // connector-data contract explicitly. Prefer that public contract over field probing.
        try
        {
            IIslandConnectorData icon = data as IIslandConnectorData;
            if (icon != null) listObj = icon.ConnectorsOfType<IIslandConnector>();
            else target.Add(new Dictionary<string, object> { ["kind"] = "DIAG_NOT_ICD", ["runtime_type"] = data.GetType().FullName ?? data.GetType().Name });
        }
        catch (Exception ex) { target.Add(new Dictionary<string, object> { ["kind"] = "DIAG_ERROR", ["message"] = ex.GetType().Name + ": " + ex.Message }); }
        var en = listObj as System.Collections.IEnumerable;
        if (en == null) return;
        foreach (object io in en)
        {
            if (io == null) continue;
            try
            {
                Type it = io.GetType();
                object loc = it.GetProperty("Location", InstanceFlags | BindingFlags.Public)?.GetValue(io);
                object con = it.GetProperty("Connector", InstanceFlags | BindingFlags.Public)?.GetValue(io);
                int cx = 0, cy = 0, cz = 0;
                string side = "";
                string kind = "?";
                if (con != null)
                {
                    string cn = con.GetType().Name;
                    if (cn.IndexOf("SpaceBeltInput", StringComparison.Ordinal) >= 0) kind = "belt_in";
                    else if (cn.IndexOf("SpaceBeltOutput", StringComparison.Ordinal) >= 0) kind = "belt_out";
                    else if (cn.IndexOf("SpacePipeInput", StringComparison.Ordinal) >= 0) kind = "pipe_in";
                    else if (cn.IndexOf("SpacePipeOutput", StringComparison.Ordinal) >= 0) kind = "pipe_out";
                    else kind = cn;
                }
                if (loc != null)
                {
                    Type lt = loc.GetType();
                    object pv = lt.GetField("Position", InstanceFlags | BindingFlags.Public)?.GetValue(loc);
                    if (pv != null)
                    {
                        Type pt = pv.GetType();
                        object vx = pt.GetField("x")?.GetValue(pv);
                        object vy = pt.GetField("y")?.GetValue(pv);
                        object vz = pt.GetField("z")?.GetValue(pv);
                        if (vx != null) cx = Convert.ToInt32(vx);
                        if (vy != null) cy = Convert.ToInt32(vy);
                        if (vz != null) cz = Convert.ToInt32(vz);
                    }
                    object dv = lt.GetField("Direction", InstanceFlags | BindingFlags.Public)?.GetValue(loc);
                    if (dv != null) side = DirectionName(dv);
                }
                target.Add(new Dictionary<string, object>
                {
                    ["chunk_x"] = cx,
                    ["chunk_y"] = cy,
                    ["chunk_z"] = cz,
                    ["side"] = side,
                    ["kind"] = kind
                });
            }
            catch { }
        }
    }

    private static object IslandInfo(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        GameMode mode = Field<GameMode>(session, "Mode");
        string name = p["definition"]?.Value<string>();
        if (string.IsNullOrWhiteSpace(name))
        {
            throw new RpcException("MISSING_PARAM", "definition is required (island definition id from island_catalog)");
        }
        IIslandDefinition def = ResolveIslandDefinition(mode, name.Trim());
        if (def == null) throw new RpcException("NOT_FOUND", "unknown island definition '" + name + "'");

        string groupId = "";
        try
        {
            if (def.CustomData.TryGet<IIslandDefinitionGroup>(out IIslandDefinitionGroup group) && group != null) groupId = group.Id.ToString();
        }
        catch { }

        var chunks = new List<object>();
        try
        {
            foreach (ChunkVector cv in def.Layout.GetChunkPositions())
            {
                chunks.Add(new Dictionary<string, object> { ["x"] = cv.x, ["y"] = cv.y, ["z"] = (int)cv.z });
            }
        }
        catch { }

        var connectors = new List<object>();
        var placement = new List<object>();
        var dataTypes = new List<object>();
        try
        {
            foreach (object data in def.CustomData.All)
            {
                if (data == null) continue;
                string tn = data.GetType().Name;
                dataTypes.Add(tn);
                if (tn == "IslandConnectorData") ReadIslandConnectors(data, connectors);
                else if (tn == "ExtraPlacementConnectorData") ReadIslandConnectors(data, placement);
            }
        }
        catch { }

        int? chunkCost = null;
        try
        {
            if (def.CustomData.TryGet<ChunkCostProvider>(out ChunkCostProvider cp) && cp != null) chunkCost = cp.ChunkCost.Amount;
        }
        catch { }

        return new Dictionary<string, object>
        {
            ["id"] = def.Id.ToString(),
            ["group"] = groupId,
            ["chunks"] = chunks,
            ["connectors"] = connectors,
            ["placement_connectors"] = placement,
            ["custom_data_types"] = dataTypes,
            ["chunk_cost"] = chunkCost
        };
    }

    private static Dictionary<string, object> DumpObject(object obj, int depth, int maxItems)
    {
        var d = new Dictionary<string, object>();
        if (obj == null) return d;
        Type t = obj.GetType();
        d["__type"] = t.Name;
        if (depth <= 0) return d;
        int count = 0;
        foreach (PropertyInfo prop in t.GetProperties(InstanceFlags | BindingFlags.Public))
        {
            if (count++ >= maxItems) break;
            if (prop.GetIndexParameters().Length > 0) continue;
            try
            {
                object v = prop.GetValue(obj);
                d[prop.Name] = DescribeValue(v, depth, 12);
            }
            catch (Exception ex) { d[prop.Name] = "ERR:" + ex.GetType().Name; }
        }
        foreach (FieldInfo field in t.GetFields(InstanceFlags | BindingFlags.Public))
        {
            if (count++ >= maxItems) break;
            if (d.ContainsKey(field.Name)) continue;
            try
            {
                object v = field.GetValue(obj);
                d[field.Name] = DescribeValue(v, depth, 12);
            }
            catch (Exception ex) { d[field.Name] = "ERR:" + ex.GetType().Name; }
        }
        return d;
    }

    private static object DescribeValue(object v, int depth, int maxItems)
    {
        if (v == null) return null;
        Type vt = v.GetType();
        if (vt.IsPrimitive || vt.IsEnum || v is string || v is decimal) return v.ToString();
        if (v is System.Collections.IEnumerable en)
        {
            int n = 0; var sample = new List<object>();
            foreach (object item in en)
            {
                n++;
                if (n <= 3) sample.Add(item == null ? null : item.ToString());
            }
            return new Dictionary<string, object> { ["count"] = n, ["sample"] = sample };
        }
        if (depth <= 1) return vt.Name;
        return DumpObject(v, depth - 1, 10);
    }

    private static object ExtractionSpots(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        string islandFilter = p["island_id"]?.Value<string>();

        ShapeMiningSystem shapeSystem = null;
        FluidExtractingSystem fluidSystem = null;
        try { map.Simulator.TryGetSystem<ShapeMiningSystem>(out shapeSystem); } catch { }
        try { map.Simulator.TryGetSystem<FluidExtractingSystem>(out fluidSystem); } catch { }

        var spots = new List<object>();
        foreach (IslandModel island in map.Islands)
        {
            if (!string.IsNullOrEmpty(islandFilter) && island.Id.ToString() != islandFilter) continue;
            string defId = island.Definition != null ? island.Definition.Id.ToString() : "";
            bool isShape = defId.IndexOf("ShapeMiner", StringComparison.OrdinalIgnoreCase) >= 0;
            bool isFluid = defId.IndexOf("FluidMiner", StringComparison.OrdinalIgnoreCase) >= 0;
            if (!isShape && !isFluid) continue;

            var active = new List<object>();
            var inactive = new List<object>();
            try
            {
                GlobalChunkBounds b = island.Bounds;
                for (int cy = b.Min.y; cy <= b.Max.y; cy++)
                {
                    for (int cx = b.Min.x; cx <= b.Max.x; cx++)
                    {
                        for (int ly = 0; ly < 20; ly++)
                        {
                            for (int lx = 0; lx < 20; lx++)
                            {
                                var pos = new GlobalTileCoordinate(cx * 20 + lx, cy * 20 + ly, 0);
                                bool extractable = false;
                                bool isActive = false;
                                if (isShape && shapeSystem != null)
                                {
                                    extractable = shapeSystem.IsTileExtractable(pos);
                                    isActive = extractable && shapeSystem.IsExtractionTileActive(pos);
                                }
                                else if (isFluid && fluidSystem != null)
                                {
                                    extractable = fluidSystem.IsTileExtractable(pos);
                                    isActive = extractable && fluidSystem.IsExtractionTileActive(pos);
                                }
                                if (!extractable) continue;
                                var entry = new Dictionary<string, object> { ["x"] = pos.x, ["y"] = pos.y };
                                if (isActive) active.Add(entry);
                                else inactive.Add(entry);
                            }
                        }
                    }
                }
            }
            catch { }
            spots.Add(new Dictionary<string, object>
            {
                ["island_id"] = island.Id.ToString(),
                ["definition"] = defId,
                ["kind"] = isShape ? "shape" : "fluid",
                ["chunk_x"] = island.Transform.Position.x,
                ["chunk_y"] = island.Transform.Position.y,
                ["rotation"] = (int)island.Transform.Rotation.Value,
                ["active_tiles"] = active,
                ["inactive_tiles"] = inactive,
                ["active_count"] = active.Count,
                ["inactive_count"] = inactive.Count
            });
        }
        return new Dictionary<string, object>
        {
            ["spots"] = spots,
            ["island_count"] = spots.Count,
            ["shape_system_available"] = shapeSystem != null,
            ["fluid_system_available"] = fluidSystem != null
        };
    }

    private static object DebugTile(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        int x = RequireInt(p, "x");
        int y = RequireInt(p, "y");
        short z = (short)(p["z"]?.Value<int?>() ?? 0);
        var pos = new GlobalTileCoordinate(x, y, z);
        var result = new Dictionary<string, object> { ["x"] = x, ["y"] = y, ["z"] = z };
        try
        {
            if (map.TryGetBuilding(pos, out BuildingModel b) && b.Definition != null)
            {
                result["building"] = BuildingToObj(b);
            }
        }
        catch (Exception ex) { result["building_error"] = ex.Message; }
        try
        {
            if (map.Simulator.TryFindTileSimulation(pos, out ILocalizedTileSimulation ts) && ts != null)
            {
                result["tile_sim_type"] = ts.GetType().Name;
                object sim = ts.Simulation;
                if (sim != null)
                {
                    result["sim"] = DumpObject(sim, 2, 24);
                    PropertyInfo inner = sim.GetType().GetProperty("Simulation", InstanceFlags | BindingFlags.Public);
                    if (inner != null)
                    {
                        object innerSim = inner.GetValue(sim);
                        if (innerSim != null && !ReferenceEquals(innerSim, sim)) result["inner_sim"] = DumpObject(innerSim, 2, 24);
                    }
                }
            }
            else
            {
                result["tile_sim_type"] = null;
            }
        }
        catch (Exception ex) { result["sim_error"] = ex.GetType().Name + ": " + ex.Message; }
        try
        {
            GlobalChunkCoordinate chunk = pos.ToChunkCoordinate();
            if (map.Simulator.TryFindChunkSimulation(in chunk, out ILocalizedChunkSimulation cs) && cs != null)
            {
                result["chunk_sim_type"] = cs.Simulation != null ? cs.Simulation.GetType().Name : cs.GetType().Name;
                result["chunk_sim"] = DumpObject(cs.Simulation, 3, 24);
            }
            else
            {
                result["chunk_sim_type"] = null;
            }
        }
        catch (Exception ex) { result["chunk_sim_error"] = ex.GetType().Name + ": " + ex.Message; }
        return result;
    }

    private static object SaveGame()
    {
        GameSessionOrchestrator session = RequireSession();
        bool saved = false;
        string error = null;
        try
        {
            saved = session.TrySaveCurrentSync();
        }
        catch (Exception ex)
        {
            error = ex.GetType().Name + ": " + ex.Message;
        }
        return new Dictionary<string, object> { ["saved"] = saved, ["error"] = error };
    }

    private static object HubSlotsInfo()
    {
        RequireSession();
        var slots = new List<object>();
        var unavailable = new List<object>();
        try
        {
            HubSlots hubSlots = StaticGameCoreAccessor.G.HubObserver.HubSlots;
            if (hubSlots != null)
            {
                foreach (GlobalTileTransform t in hubSlots.InputSlots)
                {
                    slots.Add(new Dictionary<string, object>
                    {
                        ["x"] = t.Position.x,
                        ["y"] = t.Position.y,
                        ["z"] = (int)t.Position.z,
                        ["rotation"] = (int)t.Rotation.Value,
                        ["flow"] = RotationName((int)t.Rotation.Value)
                    });
                }
                foreach (GlobalTileTransform t in hubSlots.UnavailableInputSlots)
                {
                    unavailable.Add(new Dictionary<string, object>
                    {
                        ["x"] = t.Position.x,
                        ["y"] = t.Position.y,
                        ["z"] = (int)t.Position.z,
                        ["rotation"] = (int)t.Rotation.Value
                    });
                }
            }
        }
        catch (Exception ex)
        {
            return new Dictionary<string, object> { ["error"] = ex.GetType().Name + ": " + ex.Message };
        }
        return new Dictionary<string, object>
        {
            ["input_slots"] = slots,
            ["input_count"] = slots.Count,
            ["unavailable_slots"] = unavailable,
            ["note"] = "Place a BeltPortSender building on an input slot tile with the given rotation; a conveyor belt must feed its input side (opposite of `flow`)."
        };
    }

    private static object PlaceIslands(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        GameMode mode = Field<GameMode>(session, "Mode");
        Player player = session.LocalPlayer;
        PlayerActionManager actions = Field<PlayerActionManager>(session, "PlayerActions");

        JArray items = p["items"] as JArray;
        if (items == null || items.Count == 0)
        {
            throw new RpcException("MISSING_PARAM", "items[] is required: [{chunk_x, chunk_y, definition, rotation?, z?, force?}]");
        }
        bool defaultForce = p["force"]?.Value<bool?>() ?? true;
        IInteractionMode interactionMode = GetInteractionMode(actions);

        var results = new List<object>();
        int succeeded = 0;
        foreach (JToken token in items)
        {
            var item = token as JObject;
            if (item == null)
            {
                results.Add(new Dictionary<string, object> { ["ok"] = false, ["error"] = "item must be an object" });
                continue;
            }
            var entry = new Dictionary<string, object>();
            try
            {
                int chunkX = RequireInt(item, "chunk_x");
                int chunkY = RequireInt(item, "chunk_y");
                int chunkZ = item["z"]?.Value<int?>() ?? 0;
                int rotation = ((item["rotation"]?.Value<int?>() ?? 0) % 4 + 4) % 4;
                string definitionName = item["definition"]?.Value<string>();
                bool force = item["force"]?.Value<bool?>() ?? defaultForce;
                entry["chunk_x"] = chunkX; entry["chunk_y"] = chunkY; entry["chunk_z"] = chunkZ; entry["rotation"] = rotation;

                if (string.IsNullOrWhiteSpace(definitionName))
                {
                    entry["ok"] = false; entry["error"] = "missing_definition";
                    results.Add(entry); continue;
                }
                IIslandDefinition def = ResolveIslandDefinition(mode, definitionName.Trim());
                if (def == null)
                {
                    entry["ok"] = false; entry["error"] = "unknown_island_definition";
                    results.Add(entry); continue;
                }
                entry["definition"] = def.Id.ToString();

                var origin = new GlobalChunkCoordinate(chunkX, chunkY, (short)chunkZ);
                if (map.TryGetIsland(origin, out _))
                {
                    entry["ok"] = false; entry["error"] = "chunk_occupied";
                    results.Add(entry); continue;
                }
                bool overlap = false;
                try
                {
                    foreach (ChunkVector cv in def.Layout.GetChunkPositions())
                    {
                        var gc = new GlobalChunkCoordinate(chunkX + cv.x, chunkY + cv.y, (short)(chunkZ + cv.z));
                        if (map.TryGetIsland(gc, out _)) { overlap = true; break; }
                    }
                }
                catch { }
                if (overlap)
                {
                    entry["ok"] = false; entry["error"] = "chunk_occupied";
                    results.Add(entry); continue;
                }

                IIslandConfiguration configuration = null;
                try
                {
                    if (def.TryCreateConfiguration(out IIslandConfiguration created)) configuration = created;
                }
                catch { }

                var payload = new ActionModifyIsland.Payload(
                    new List<ActionModifyIsland.PlacePayload>
                    {
                        new ActionModifyIsland.PlacePayload(def, configuration, origin, new GridRotation((byte)rotation))
                    },
                    ignorePlacementBlueprintCost: true);
                var action = new ActionModifyIsland(map, player, payload);
                bool ok = false;
                try
                {
                    ok = actions.TryExecuteActionImmediate(action);
                    if (!ok && force)
                    {
                        ok = action.TryExecute_INTERNAL(out _, interactionMode, skipChecks_INTERNAL: true);
                    }
                }
                catch (Exception ex)
                {
                    entry["ok"] = false;
                    entry["error"] = ex.GetType().Name + ": " + ex.Message;
                    results.Add(entry); continue;
                }
                entry["ok"] = ok;
                if (!ok)
                {
                    entry["error"] = "island_placement_rejected";
                }
                else
                {
                    succeeded++;
                    if (map.TryGetIsland(origin, out IslandModel placed) && placed.Definition != null)
                    {
                        entry["island"] = IslandToObj(placed);
                    }
                }
            }
            catch (Exception ex)
            {
                entry["ok"] = false;
                entry["error"] = ex.GetType().Name + ": " + ex.Message;
            }
            results.Add(entry);
        }
        return new Dictionary<string, object> { ["succeeded"] = succeeded, ["failed"] = results.Count - succeeded, ["results"] = results };
    }

    private static object DeleteIslands(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        Player player = session.LocalPlayer;
        PlayerActionManager actions = Field<PlayerActionManager>(session, "PlayerActions");

        JArray ids = (p["ids"] ?? p["island_ids"]) as JArray;
        if (ids == null || ids.Count == 0)
        {
            throw new RpcException("MISSING_PARAM", "ids[] (island ids) is required");
        }
        bool force = p["force"]?.Value<bool?>() ?? true;
        IInteractionMode interactionMode = GetInteractionMode(actions);

        var results = new List<object>();
        var deletePayload = new List<ActionModifyIsland.DeletePayload>();
        var described = new List<object>();
        var seen = new HashSet<string>();
        var found = new Dictionary<string, IslandModel>();
        foreach (IslandModel island in map.Islands) found[island.Id.ToString()] = island;

        foreach (JToken token in ids)
        {
            string id = token?.ToString() ?? "";
            if (!seen.Add(id)) continue;
            if (found.TryGetValue(id, out IslandModel island) && island.Definition != null)
            {
                deletePayload.Add(new ActionModifyIsland.DeletePayload(island.Id));
                described.Add(IslandToObj(island));
            }
            else
            {
                results.Add(new Dictionary<string, object> { ["ok"] = false, ["id"] = id, ["error"] = "island_not_found" });
            }
        }

        bool executed = false;
        string batchError = null;
        if (deletePayload.Count > 0)
        {
            try
            {
                var payload = new ActionModifyIsland.Payload(deletePayload, ignorePlacementBlueprintCost: true, refundDeletionBlueprintCost: false);
                var action = new ActionModifyIsland(map, player, payload);
                executed = actions.TryExecuteActionImmediate(action);
                if (!executed && force)
                {
                    executed = action.TryExecute_INTERNAL(out _, interactionMode, skipChecks_INTERNAL: true);
                }
                if (!executed) batchError = "island_delete_rejected";
            }
            catch (Exception ex)
            {
                batchError = ex.GetType().Name + ": " + ex.Message;
            }
        }
        foreach (object d in described)
        {
            results.Add(new Dictionary<string, object> { ["ok"] = executed, ["island"] = d, ["error"] = batchError });
        }
        return new Dictionary<string, object>
        {
            ["deleted"] = executed ? deletePayload.Count : 0,
            ["requested"] = deletePayload.Count,
            ["results"] = results
        };
    }

    // ------------------------------------------------------------------ flow probe (live item / fluid content)

    private sealed class ReferenceComparer : IEqualityComparer<object>
    {
        public static readonly ReferenceComparer Instance = new ReferenceComparer();
        public new bool Equals(object x, object y) { return ReferenceEquals(x, y); }
        public int GetHashCode(object obj) { return System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(obj); }
    }

    private sealed class FlowAccumulator
    {
        private static readonly string[] BlockedTypeParts = { "Registry", "Definition", "Operation", "Cache", "Config", "Catalog", "Settings" };

        public readonly List<string> Sequence = new List<string>();
        public readonly Dictionary<string, int> Counts = new Dictionary<string, int>();
        public readonly List<object> Fluids = new List<object>();
        private readonly HashSet<object> _seen = new HashSet<object>(ReferenceComparer.Instance);
        private readonly HashSet<string> _fluidKeys = new HashSet<string>();
        private int _budget = 1500;

        public int TotalItems
        {
            get { int n = 0; foreach (int c in Counts.Values) n += c; return n; }
        }

        public void AddItem(IBeltItem item)
        {
            if (item == null) return;
            string s = null;
            try { s = item.ToString(); } catch { }
            if (string.IsNullOrEmpty(s)) s = "?";
            Sequence.Add(s);
            int c;
            Counts.TryGetValue(s, out c);
            Counts[s] = c + 1;
        }

        private void AddFluid(IFluidContainer container)
        {
            if (container == null) return;
            string fluid = null;
            float level = 0f;
            float value = 0f;
            float capacity = 0f;
            try { IFluid f = container.Fluid; fluid = f == null ? null : f.ToString(); } catch { }
            try { level = container.Level; } catch { }
            try { value = container.Value.LitersApprox; } catch { }
            try { capacity = container.Capacity.LitersApprox; } catch { }
            int liters = (int)Math.Round(value);
            int capLiters = (int)Math.Round(capacity);
            int levelPermille = (int)Math.Round(level * 1000f);
            string key = (fluid ?? "-") + "|" + levelPermille + "|" + liters + "|" + capLiters;
            if (!_fluidKeys.Add(key)) return;
            Fluids.Add(new Dictionary<string, object>
            {
                ["fluid"] = fluid,
                ["level_pct"] = Math.Round(level * 100.0, 1),
                ["liters"] = liters,
                ["capacity_liters"] = capLiters
            });
        }

        public void Walk(object obj, int depth)
        {
            if (obj == null || _budget <= 0) return;
            Type t = obj.GetType();
            if (t.IsPrimitive || t.IsEnum || obj is string || obj is decimal) return;
            _budget--;

            IBeltItem directItem = obj as IBeltItem;
            if (directItem != null) { AddItem(directItem); return; }

            IFluidContainer container = obj as IFluidContainer;
            if (container != null) { AddFluid(container); return; }

            FastBeltPathLaneState fastLane = obj as FastBeltPathLaneState;
            if (fastLane != null)
            {
                if (!_seen.Add(obj)) return;
                try
                {
                    var ring = fastLane.Items;
                    if (ring != null)
                    {
                        int n = Math.Min(ring.Count, 256);
                        for (int i = 0; i < n; i++)
                        {
                            try { AddItem(ring[i].Item); } catch { }
                        }
                    }
                }
                catch { }
                return;
            }

            SingleItemLane singleLane = obj as SingleItemLane;
            if (singleLane != null)
            {
                if (!_seen.Add(obj)) return;
                object laneState = null;
                try { laneState = ReadMember(obj, "State", 5); } catch { }
                if (laneState != null && !_seen.Add(laneState)) return;
                try { AddItem(singleLane.Item); } catch { }
                return;
            }

            if (t.Name == "BeltLaneState")
            {
                if (!_seen.Add(obj)) return;
                AddItem(ReadMember(obj, "Item", 2) as IBeltItem);
                return;
            }

            if (!_seen.Add(obj)) return;
            if (depth <= 0) return;

            System.Collections.IEnumerable en = obj as System.Collections.IEnumerable;
            if (en != null)
            {
                int n = 0;
                try
                {
                    foreach (object child in en)
                    {
                        if (++n > 320) break;
                        Walk(child, depth - 1);
                        if (_budget <= 0) break;
                    }
                }
                catch { }
                return;
            }

            string asm = "";
            try { asm = t.Assembly.GetName().Name ?? ""; } catch { }
            if (!(asm.StartsWith("Game.", StringComparison.Ordinal) || asm == "SPZGameAssembly")) return;
            string tn = t.Name;
            for (int i = 0; i < BlockedTypeParts.Length; i++)
            {
                if (tn.IndexOf(BlockedTypeParts[i], StringComparison.Ordinal) >= 0) return;
            }

            for (Type cur = t; cur != null && cur != typeof(object); cur = cur.BaseType)
            {
                PropertyInfo[] props = null;
                try { props = cur.GetProperties(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly); } catch { }
                if (props == null) continue;
                for (int i = 0; i < props.Length; i++)
                {
                    if (_budget <= 0) return;
                    PropertyInfo prop = props[i];
                    if (prop.GetIndexParameters().Length > 0) continue;
                    MethodInfo getter = prop.GetGetMethod(true);
                    if (getter == null || getter.IsStatic) continue;
                    try { Walk(getter.Invoke(obj, null), depth - 1); } catch { }
                }
                FieldInfo[] fields = null;
                try { fields = cur.GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly); } catch { }
                if (fields == null) continue;
                for (int i = 0; i < fields.Length; i++)
                {
                    if (_budget <= 0) return;
                    FieldInfo field = fields[i];
                    if (field.IsStatic) continue;
                    try { Walk(field.GetValue(obj), depth - 1); } catch { }
                }
            }
        }
    }

    private static object ReadMember(object obj, string name, int maxLevels)
    {
        if (obj == null) return null;
        Type t = obj.GetType();
        for (int level = 0; level < maxLevels && t != null && t != typeof(object); level++, t = t.BaseType)
        {
            try
            {
                PropertyInfo p = t.GetProperty(name, InstanceFlags | BindingFlags.DeclaredOnly);
                if (p != null && p.GetIndexParameters().Length == 0)
                {
                    MethodInfo getter = p.GetGetMethod(true);
                    if (getter != null && !getter.IsStatic) return getter.Invoke(obj, null);
                }
            }
            catch { }
            try
            {
                FieldInfo f = t.GetField(name, InstanceFlags | BindingFlags.DeclaredOnly);
                if (f != null && !f.IsStatic) return f.GetValue(obj);
            }
            catch { }
        }
        return null;
    }

    // ------------------------------------------------------------------ signal device readback

    private static object SignalValue(object sig, int depth)
    {
        if (sig == null) return null;
        Type t = sig.GetType();
        if (t.IsPrimitive || t.IsEnum || sig is string || sig is decimal) return sig;
        string raw = null;
        try { raw = sig.ToString(); } catch { }
        var d = new Dictionary<string, object> { ["type"] = t.Name, ["raw"] = raw };
        if (depth > 0)
        {
            try
            {
                PropertyInfo[] props = t.GetProperties(BindingFlags.Instance | BindingFlags.Public);
                foreach (PropertyInfo prop in props)
                {
                    if (prop.GetIndexParameters().Length != 0) continue;
                    string name = prop.Name;
                    if (depth >= 2 && name != "Color" && name != "Code" && name != "Uid") continue;
                    try
                    {
                        object v = prop.GetValue(sig, null);
                        if (v == null || v is string || v.GetType().IsPrimitive || v.GetType().IsEnum) d[name] = v;
                        else if (depth < 2) d[name] = SignalValue(v, depth + 1);
                    }
                    catch { }
                }
            }
            catch { }
        }
        return d;
    }

    private static object DescribeSignal(object sig)
    {
        if (sig == null) return new Dictionary<string, object> { ["present"] = false };
        Type t = sig.GetType();
        var d = new Dictionary<string, object> { ["present"] = true, ["type"] = t.Name };
        try { d["raw"] = sig.ToString(); } catch { d["raw"] = null; }
        try
        {
            MethodInfo truthy = t.GetMethod("IsTruthy", InstanceFlags, null, Type.EmptyTypes, null);
            if (truthy != null && truthy.ReturnType == typeof(bool)) d["truthy"] = truthy.Invoke(sig, null);
        }
        catch { }
        try
        {
            object value = ReadMember(sig, "Value", 6);
            if (value != null) d["value"] = SignalValue(value, 0);
        }
        catch { }
        return d;
    }

    private static object SignalProbe(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        int x = RequireInt(p, "x"), y = RequireInt(p, "y"), z = p["z"]?.Value<int?>() ?? 0;
        var pos = new GlobalTileCoordinate(x, y, (short)z);
        BuildingModel b;
        if (!map.TryGetBuilding(pos, out b) || b == null || b.Definition == null)
            throw new RpcException("BUILDING_NOT_FOUND", "no building at " + x + "," + y + "," + z);
        var result = new Dictionary<string, object>
        {
            ["x"] = x, ["y"] = y, ["z"] = z,
            ["definition"] = b.Definition.Id.ToString(), ["building_id"] = b.Id.ToString(),
            ["simulation_found"] = false
        };
        try
        {
            object cfg = b.Configuration;
            if (cfg == null) result["configuration"] = null;
            else
            {
                var cd = new Dictionary<string, object> { ["type"] = cfg.GetType().Name };
                object channel = ReadMember(cfg, "ChannelId", 8);
                if (channel != null)
                {
                    string raw = channel.ToString();
                    var chd = new Dictionary<string, object> { ["raw"] = raw };
                    foreach (FieldInfo f in channel.GetType().GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic))
                    {
                        if (f.FieldType.IsPrimitive) chd[f.Name] = f.GetValue(channel);
                    }
                    cd["ChannelId"] = chd;
                }
                result["configuration"] = cd;
            }
        }
        catch (Exception ex) { result["configuration_error"] = ex.GetType().Name + ": " + ex.Message; }
        try
        {
            ILocalizedTileSimulation ts;
            if (map.Simulator.TryFindTileSimulation(pos, out ts) && ts != null)
            {
                object sim = ts.Simulation;
                if (sim != null)
                {
                    string simName = sim.GetType().Name;
                    result["simulation_found"] = true;
                    result["simulation_type"] = simName;
                    if (simName == "DisplaySimulation")
                    {
                        var signals = new Dictionary<string, object>();
                        foreach (string field in new[] { "LastInput" })
                            signals[field] = DescribeSignal(ReadMember(sim, field, 8));
                        result["signals"] = signals;
                    }
                    else if (simName == "ControlledSignalReceiverSimulation")
                    {
                        var signals = new Dictionary<string, object>();
                        foreach (string field in new[] { "LastControlSignal", "LastOutputSignal" })
                            signals[field] = DescribeSignal(ReadMember(sim, field, 8));
                        result["signals"] = signals;
                    }
                    else result["simulation_error"] = "unsupported_signal_simulation";
                }
            }
        }
        catch (Exception ex) { result["simulation_error"] = ex.GetType().Name + ": " + ex.Message; }
        return result;
    }

    private static object FlowProbe(JObject p)
    {
        GameSessionOrchestrator session = RequireSession();
        IMapModel map = Field<IMapModel>(session, "MapModel");
        var acc = new FlowAccumulator();
        var result = new Dictionary<string, object>();
        var simTypes = new List<object>();

        int? tx = p["x"]?.Value<int?>();
        int? ty = p["y"]?.Value<int?>();
        int? cx = p["chunk_x"]?.Value<int?>();
        int? cy = p["chunk_y"]?.Value<int?>();
        int tzInt = p["z"]?.Value<int?>() ?? 0;
        int czInt = p["chunk_z"]?.Value<int?>() ?? 0;
        bool hasTile = tx.HasValue && ty.HasValue;
        bool hasChunk = cx.HasValue && cy.HasValue;
        if (!hasTile && !hasChunk) throw new RpcException("MISSING_PARAM", "provide x,y (global tile) and/or chunk_x,chunk_y");

        if (hasTile)
        {
            int x = tx.Value, y = ty.Value;
            short z = (short)tzInt;
            var pos = new GlobalTileCoordinate(x, y, z);
            result["x"] = x;
            result["y"] = y;
            result["z"] = tzInt;
            if (!hasChunk)
            {
                GlobalChunkCoordinate cc = pos.ToChunkCoordinate();
                cx = cc.x;
                cy = cc.y;
                czInt = cc.z;
                hasChunk = true;
            }
            try
            {
                BuildingModel b;
                if (map.TryGetBuilding(pos, out b) && b != null && b.Definition != null) result["building"] = BuildingToObj(b);
            }
            catch { }
            try
            {
                ILocalizedTileSimulation ts;
                if (map.Simulator.TryFindTileSimulation(pos, out ts) && ts != null)
                {
                    result["tile_sim_host"] = ts.GetType().Name;
                    object sim = ts.Simulation;
                    if (sim != null)
                    {
                        string simName = sim.GetType().Name;
                        if (!simTypes.Contains(simName)) simTypes.Add(simName);
                        try { acc.Walk(sim, 6); } catch { }
                        try
                        {
                            PropertyInfo inner = sim.GetType().GetProperty("Simulation", InstanceFlags | BindingFlags.Public);
                            if (inner != null)
                            {
                                object innerSim = inner.GetValue(sim);
                                if (innerSim != null && !ReferenceEquals(innerSim, sim))
                                {
                                    string inn = innerSim.GetType().Name;
                                    if (!simTypes.Contains(inn)) simTypes.Add(inn);
                                    try { acc.Walk(innerSim, 6); } catch { }
                                }
                            }
                        }
                        catch { }
                    }
                }
            }
            catch (Exception ex) { result["tile_sim_error"] = ex.GetType().Name + ": " + ex.Message; }
        }

        if (hasChunk)
        {
            int ccx = cx.Value, ccy = cy.Value;
            result["chunk_x"] = ccx;
            result["chunk_y"] = ccy;
            result["chunk_z"] = czInt;
            try
            {
                GlobalChunkCoordinate chunk = new GlobalChunkCoordinate(ccx, ccy, (short)czInt);
                ILocalizedChunkSimulation cs;
                if (map.Simulator.TryFindChunkSimulation(in chunk, out cs) && cs != null && cs.Simulation != null)
                {
                    string ctype = cs.Simulation.GetType().Name;
                    if (!simTypes.Contains(ctype)) simTypes.Add(ctype);
                    try { acc.Walk(cs.Simulation, 6); } catch { }
                }
            }
            catch (Exception ex) { result["chunk_sim_error"] = ex.GetType().Name + ": " + ex.Message; }
        }

        result["sim_types"] = simTypes;
        result["item_total"] = acc.TotalItems;
        result["item_counts"] = acc.Counts;
        var seq = new List<object>();
        for (int i = 0; i < acc.Sequence.Count && i < 32; i++) seq.Add(acc.Sequence[i]);
        result["items_sample"] = seq;
        result["fluids"] = acc.Fluids;
        return result;
    }

    // ------------------------------------------------------------------ helpers

    private static IBuildingDefinition ResolveDefinition(GameMode mode, string name)
    {
        GameBuildings buildings = mode.Buildings;
        var defId = new BuildingDefinitionId(name);
        if (buildings.TryGetDefinition(defId, out IBuildingDefinition def) && def != null)
        {
            return def;
        }

        var groupId = new BuildingDefinitionGroupId(name);
        if (buildings.TryGetDefinitionGroup(groupId, out IBuildingDefinitionGroup group) && group != null && group.Definitions.Count > 0)
        {
            return group.Definitions[0];
        }

        // case-insensitive fallback over definition ids then group ids
        foreach (IBuildingDefinitionGroup g in buildings.All)
        {
            foreach (IBuildingDefinition d in g.Definitions)
            {
                if (string.Equals(d.Id.ToString(), name, StringComparison.OrdinalIgnoreCase)) return d;
            }
        }
        foreach (IBuildingDefinitionGroup g in buildings.All)
        {
            if (string.Equals(g.Id.ToString(), name, StringComparison.OrdinalIgnoreCase) && g.Definitions.Count > 0)
            {
                return g.Definitions[0];
            }
        }
        return null;
    }

    private static int RequireInt(JObject obj, string key)
    {
        JToken token = obj[key];
        if (token == null || token.Type == JTokenType.Null)
        {
            throw new RpcException("MISSING_PARAM", "missing required integer parameter '" + key + "'");
        }
        return token.Value<int>();
    }
}
