using System;
using System.Threading;

/// <summary>
/// Shared runtime state between the HTTP bridge (RPC thread), the MCP heartbeat and the in-game HUD.
/// </summary>
public static class BridgeState
{
    /// <summary>Whether AI writes (place/delete/speed) are paused from the in-game HUD.</summary>
    private static volatile bool _aiPaused;
    private static volatile bool _allowWrites;
    private static long _lastHeartbeatTicksUtc;
    private static long _lastRpcTicksUtc;
    private static volatile string _clientName = "";
    private static int _toolCalls;
    private static volatile string _lastAction = "";

    /// <summary>A client counts as connected if it sent a heartbeat within this window.</summary>
    public const double ClientTimeoutSeconds = 12.0;

    public static bool AiPaused
    {
        get { return _aiPaused; }
        set { _aiPaused = value; }
    }

    /// <summary>Set once at startup from the player's config; no RPC can change it.</summary>
    public static bool AllowWrites
    {
        get { return _allowWrites; }
        set { _allowWrites = value; }
    }

    public static string ClientName
    {
        get { return _clientName ?? ""; }
    }

    public static string LastAction
    {
        get { return _lastAction ?? ""; }
    }

    public static int ToolCalls
    {
        get { return _toolCalls; }
    }

    public static bool EverConnected { get; private set; }

    public static bool ClientConnected
    {
        get
        {
            long ticks = Interlocked.Read(ref _lastHeartbeatTicksUtc);
            if (ticks == 0) return false;
            double age = (DateTime.UtcNow - new DateTime(ticks, DateTimeKind.Utc)).TotalSeconds;
            return age <= ClientTimeoutSeconds;
        }
    }

    public static double ClientAgeSeconds
    {
        get
        {
            long ticks = Interlocked.Read(ref _lastHeartbeatTicksUtc);
            if (ticks == 0) return double.PositiveInfinity;
            return (DateTime.UtcNow - new DateTime(ticks, DateTimeKind.Utc)).TotalSeconds;
        }
    }

    /// <summary>Called from the HTTP thread on every client_heartbeat RPC.</summary>
    public static void Heartbeat(string clientName)
    {
        if (!string.IsNullOrWhiteSpace(clientName)) _clientName = clientName.Trim();
        Interlocked.Exchange(ref _lastHeartbeatTicksUtc, DateTime.UtcNow.Ticks);
        EverConnected = true;
    }

    /// <summary>Called from the HTTP thread for every non-heartbeat RPC.</summary>
    public static void RecordRpc(string action)
    {
        Interlocked.Exchange(ref _lastRpcTicksUtc, DateTime.UtcNow.Ticks);
        _lastAction = action ?? "";
        Interlocked.Increment(ref _toolCalls);
    }
}
