using System;
using System.IO;
using Game.Core.Modding;
using Newtonsoft.Json.Linq;
using UnityEngine;

/// <summary>
/// Shapez 2 mod entry point. Loaded by the native Shapez 2 mod loader from the local
/// mods folder (%USERPROFILE%/AppData/LocalLow/Tobspr Games/shapez 2/mods/Shapez2AIBridge).
/// Starts a loopback-only HTTP bridge (default 127.0.0.1:8765) that an external MCP
/// server (mcp_server.py) uses to observe and drive the running session.
/// </summary>
public class AIBridgeMod : IMod
{
    public const string ModVersion = "0.0.2";
    public const int DefaultPort = 8765;

    private readonly Core.Logging.ILogger _logger;
    private BridgeHttpServer _server;
    private GameObject _pumpObject;

    public AIBridgeMod(Core.Logging.ILogger logger)
    {
        _logger = logger;
        try
        {
            _pumpObject = new GameObject("Shapez2AIBridge");
            UnityEngine.Object.DontDestroyOnLoad(_pumpObject);
            _pumpObject.AddComponent<BridgePump>();
            _pumpObject.AddComponent<AIBridgeHud>();

            BridgeState.AllowWrites = ResolveAllowWrites();
            int port = ResolvePort();
            _server = new BridgeHttpServer(port);
            _server.Start();
            Info("bridge listening on http://127.0.0.1:" + port + (BridgeState.AllowWrites ? " (writes allowed)" : " (read-only)"));
        }
        catch (Exception ex)
        {
            Error("failed to start bridge: " + ex);
        }
    }

    public void Dispose()
    {
        try { _server?.Stop(); } catch { }
        try { if (_pumpObject != null) UnityEngine.Object.Destroy(_pumpObject); } catch { }
        _server = null;
        _pumpObject = null;
    }

    /// <summary>Read-only unless the player opts in; any unreadable setting stays read-only.</summary>
    private bool ResolveAllowWrites()
    {
        string env = Environment.GetEnvironmentVariable("SHAPEZ2_AI_ALLOW_WRITES");
        if (!string.IsNullOrWhiteSpace(env)) return env.Trim() == "1";

        try
        {
            string dir = Path.GetDirectoryName(typeof(AIBridgeMod).Assembly.Location);
            string cfg = Path.Combine(dir ?? ".", "bridge_config.json");
            return File.Exists(cfg) && (JObject.Parse(File.ReadAllText(cfg))["allow_writes"]?.Value<bool?>() ?? false);
        }
        catch (Exception ex)
        {
            Error("cannot read allow_writes from bridge_config.json, staying read-only: " + ex.Message);
            return false;
        }
    }

    private int ResolvePort()
    {
        string env = Environment.GetEnvironmentVariable("SHAPEZ2_AI_PORT");
        if (!string.IsNullOrWhiteSpace(env) && int.TryParse(env.Trim(), out int envPort) && envPort > 0 && envPort < 65536)
        {
            return envPort;
        }

        try
        {
            string dir = Path.GetDirectoryName(typeof(AIBridgeMod).Assembly.Location);
            string cfg = Path.Combine(dir ?? ".", "bridge_config.json");
            if (File.Exists(cfg))
            {
                string text = File.ReadAllText(cfg);
                int idx = text.IndexOf("\"port\"", StringComparison.OrdinalIgnoreCase);
                if (idx >= 0)
                {
                    int colon = text.IndexOf(':', idx);
                    if (colon > 0)
                    {
                        int start = colon + 1;
                        while (start < text.Length && char.IsWhiteSpace(text[start])) start++;
                        int end = start;
                        while (end < text.Length && char.IsDigit(text[end])) end++;
                        if (end > start && int.TryParse(text.Substring(start, end - start), out int port) && port > 0 && port < 65536)
                        {
                            return port;
                        }
                    }
                }
            }
        }
        catch
        {
            // fall through to default
        }
        return DefaultPort;
    }

    private void Info(string msg)
    {
        try { _logger?.Info?.Log("[Shapez2AIBridge] " + msg); } catch { }
    }

    private void Error(string msg)
    {
        try { _logger?.Error?.Log("[Shapez2AIBridge] " + msg); } catch { }
    }
}
