using System;
using System.Collections.Concurrent;
using System.Threading;
using UnityEngine;

/// <summary>
/// Drains work posted from the HTTP listener thread onto Unity's main thread.
/// All game API access must happen inside actions executed by this component.
/// </summary>
public class BridgePump : MonoBehaviour
{
    private static readonly ConcurrentQueue<Action> Queue = new ConcurrentQueue<Action>();
    private static volatile bool _attached;
    private const int MaxActionsPerFrame = 32;

    public static bool IsAttached => _attached;

    private void Awake()
    {
        _attached = true;
    }

    private void OnDestroy()
    {
        _attached = false;
    }

    private void Update()
    {
        int budget = MaxActionsPerFrame;
        while (budget-- > 0 && Queue.TryDequeue(out Action action))
        {
            try
            {
                action();
            }
            catch (Exception ex)
            {
                Debug.LogError("[Shapez2AIBridge] pump action failed: " + ex);
            }
        }
    }

    public static void Post(Action action)
    {
        Queue.Enqueue(action);
    }

    /// <summary>Runs <paramref name="func"/> on the main thread and blocks the caller until done.</summary>
    public static T RunSync<T>(Func<T> func, int timeoutMs)
    {
        if (!_attached)
        {
            throw new InvalidOperationException("main_thread_pump_not_ready");
        }

        T result = default;
        Exception error = null;
        int claimed = 0; // whoever sets it first wins: the main thread runs the call, or the timeout cancels it
        using (var done = new ManualResetEventSlim(false))
        {
            Queue.Enqueue(() =>
            {
                if (Interlocked.Exchange(ref claimed, 1) != 0) return;
                try { result = func(); }
                catch (Exception ex) { error = ex; }
                finally { done.Set(); }
            });
            if (!done.Wait(timeoutMs))
            {
                if (Interlocked.Exchange(ref claimed, 1) == 0) throw new TimeoutException("game_main_thread_timeout");
                // already running: wait for the real outcome instead of reporting a failure that still takes effect
                done.Wait();
            }
        }
        if (error != null)
        {
            throw new InvalidOperationException(error.Message, error);
        }
        return result;
    }
}
