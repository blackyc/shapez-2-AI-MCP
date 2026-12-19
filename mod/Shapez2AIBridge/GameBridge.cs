using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Text;
using Game.Core.Blueprint;
using Game.Core.Content.Buildings;
using Game.Core.Coordinates;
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

    public static string HandleRpc(string action, JObject p)
    {
        string key = (action ?? "").ToLowerInvariant();
        try
        {
            object result;
            if (key == "client_heartbeat")
            {
                result = Heartbeat(p);
            }
            else
            {
                BridgeState.RecordRpc(key);
                result = Dispatch(key, p);
            }
            return JsonConvert.SerializeObject(new Dictionary<string, object> { ["ok"] = true, ["result"] = result });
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
                    ["tool_calls"] = BridgeState.ToolCalls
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

            case "place_buildings":
                EnsureNotPaused();
                return PlaceBuildings(p);

            case "delete_buildings":
                EnsureNotPaused();
                return DeleteBuildings(p);

            case "set_speed":
                EnsureNotPaused();
                return SetSpeed(p);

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
            ["last_action"] = BridgeState.LastAction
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
        return new Dictionary<string, object>
        {
            ["id"] = island.Id.ToString(),
            ["definition"] = island.Definition.Id.ToString(),
            ["chunk_x"] = t.Position.x,
            ["chunk_y"] = t.Position.y,
            ["chunk_z"] = t.Position.z,
            ["rotation"] = (int)t.Rotation.Value,
            ["buildings"] = island.BuildingsCount
        };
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
            result["valid_tile"] = valid;
            result["buildable"] = buildable;
            result["occupied"] = result.ContainsKey("building");
        }
        else
        {
            result["island"] = null;
            result["valid_tile"] = false;
            result["buildable"] = false;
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
                        sb.Append('#');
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
            if (wantedSpeed.Value < 0) throw new RpcException("INVALID_PARAM", "speed must be >= 0");
            speed.Speed = wantedSpeed.Value;
        }

        return new Dictionary<string, object>
        {
            ["paused"] = speed.IsPaused,
            ["speed"] = Math.Round(speed.Speed, 4)
        };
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
