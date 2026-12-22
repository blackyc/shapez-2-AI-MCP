using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

/// <summary>
/// Minimal loopback-only HTTP/1.1 server built on TcpListener (no HttpListener dependency).
/// Only POST /api/rpc and GET /api/health are served; one request per connection.
/// </summary>
public class BridgeHttpServer
{
    private readonly int _port;
    private TcpListener _listener;
    private Thread _thread;
    private volatile bool _running;
    private const int MainThreadTimeoutMs = 15000;
    private const int ScheduledActionTimeoutMs = 12000;

    public BridgeHttpServer(int port)
    {
        _port = port;
    }

    public void Start()
    {
        _listener = new TcpListener(IPAddress.Loopback, _port);
        _listener.Start();
        _running = true;
        _thread = new Thread(AcceptLoop) { IsBackground = true, Name = "Shapez2AIBridge-http" };
        _thread.Start();
    }

    public void Stop()
    {
        _running = false;
        try { _listener?.Stop(); } catch { }
        _listener = null;
    }

    private void AcceptLoop()
    {
        while (_running)
        {
            TcpClient client;
            try
            {
                client = _listener.AcceptTcpClient();
            }
            catch (SocketException)
            {
                if (!_running) break;
                continue;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (Exception)
            {
                if (!_running) break;
                continue;
            }
            ThreadPool.QueueUserWorkItem(HandleClient, client);
        }
    }

    private void HandleClient(object state)
    {
        var client = (TcpClient)state;
        try
        {
            client.ReceiveTimeout = 10000;
            client.SendTimeout = 30000;
            using (client)
            using (NetworkStream stream = client.GetStream())
            {
                HttpRequest req = ReadRequest(stream);
                if (req == null) return;

                int status = 200;
                string body;
                try
                {
                    body = Route(req);
                }
                catch (BridgeRequestException brex)
                {
                    status = 400;
                    body = ErrorJson(brex.Code, brex.Message);
                }
                catch (Exception ex)
                {
                    status = 500;
                    body = ErrorJson("INTERNAL", ex.Message);
                }
                WriteResponse(stream, status, body);
            }
        }
        catch
        {
            // client went away or sent garbage; nothing useful to do
        }
    }

    private string Route(HttpRequest req)
    {
        RejectBrowserRequest(req);
        string path = req.Path.TrimEnd('/');
        if (path.Length == 0) path = "/";

        if (req.Method == "GET" && (path == "/api/health" || path == "/"))
        {
            return JsonConvert.SerializeObject(new Dictionary<string, object>
            {
                ["ok"] = true,
                ["mod"] = "Shapez2AIBridge",
                ["version"] = AIBridgeMod.ModVersion,
                ["port"] = _port,
                ["pump_attached"] = BridgePump.IsAttached
            });
        }

        if (req.Method == "POST" && path == "/api/rpc")
        {
            JObject payload;
            try
            {
                payload = string.IsNullOrWhiteSpace(req.Body) ? new JObject() : JObject.Parse(req.Body);
            }
            catch (Exception ex)
            {
                throw new BridgeRequestException("BAD_JSON", "request body is not valid JSON: " + ex.Message);
            }

            string action = (string)payload["action"];
            if (string.IsNullOrWhiteSpace(action))
            {
                throw new BridgeRequestException("MISSING_ACTION", "body must be {\"action\": \"...\", \"params\": {...}}");
            }
            JObject parameters = payload["params"] as JObject ?? new JObject();

            try
            {
                string response = BridgePump.RunSync(() => GameBridge.HandleRpc(action, parameters), MainThreadTimeoutMs);
                // Session actions are scheduled into the game's own action queue and executed on the next
                // tick inside the safe window (after the background simulation update is finalized).
                // Wait here on the HTTP worker thread so RPC callers still get a synchronous answer.
                string jobId = GameBridge.TryGetPendingJobId(response);
                if (jobId != null)
                {
                    response = GameBridge.WaitForJob(jobId, ScheduledActionTimeoutMs);
                }
                return response;
            }
            catch (TimeoutException)
            {
                return ErrorJson("TIMEOUT", "no response from game main thread within " + MainThreadTimeoutMs + "ms");
            }
            catch (InvalidOperationException ex) when (ex.Message == "main_thread_pump_not_ready")
            {
                return ErrorJson("GAME_NOT_READY", "mod main-thread pump is not attached yet; load into a savegame and retry");
            }
            catch (Exception ex)
            {
                return ErrorJson("INTERNAL", ex.Message);
            }
        }

        throw new BridgeRequestException("NOT_FOUND", "unknown endpoint " + req.Method + " " + req.Path);
    }

    /// <summary>
    /// Web pages can reach loopback ports. Browsers add Origin to cross-site POSTs, a rebound DNS name shows up in
    /// Host, and a JSON content type forces a CORS preflight that this server never approves.
    /// </summary>
    private void RejectBrowserRequest(HttpRequest req)
    {
        req.Headers.TryGetValue("Host", out string host);
        if (req.Headers.ContainsKey("Origin") || (host != "127.0.0.1:" + _port && host != "localhost:" + _port))
        {
            throw new BridgeRequestException("FORBIDDEN", "requests from web pages are not allowed");
        }
        req.Headers.TryGetValue("Content-Type", out string contentType);
        if (req.Method == "POST" && (contentType ?? "").Split(';')[0].Trim().ToLowerInvariant() != "application/json")
        {
            throw new BridgeRequestException("BAD_CONTENT_TYPE", "Content-Type must be application/json");
        }
    }

    private static string ErrorJson(string code, string message)
    {
        return JsonConvert.SerializeObject(new Dictionary<string, object>
        {
            ["ok"] = false,
            ["error"] = new Dictionary<string, object> { ["code"] = code, ["message"] = message }
        });
    }

    private static void WriteResponse(NetworkStream stream, int status, string body)
    {
        byte[] bytes = Encoding.UTF8.GetBytes(body ?? "");
        string reason = status == 200 ? "OK" : status == 400 ? "Bad Request" : status == 404 ? "Not Found" : "Internal Server Error";
        string header =
            "HTTP/1.1 " + status + " " + reason + "\r\n" +
            "Content-Type: application/json; charset=utf-8\r\n" +
            "Content-Length: " + bytes.Length + "\r\n" +
            "Connection: close\r\n" +
            "Cache-Control: no-store\r\n\r\n";
        byte[] head = Encoding.ASCII.GetBytes(header);
        stream.Write(head, 0, head.Length);
        stream.Write(bytes, 0, bytes.Length);
        stream.Flush();
    }

    private static HttpRequest ReadRequest(NetworkStream stream)
    {
        var buffer = new MemoryStream();
        var chunk = new byte[4096];
        int headerEnd = -1;

        while (headerEnd < 0)
        {
            int read = stream.Read(chunk, 0, chunk.Length);
            if (read <= 0) return null;
            buffer.Write(chunk, 0, read);
            if (buffer.Length > 1024 * 1024) throw new InvalidOperationException("request headers too large");
            headerEnd = FindHeaderEnd(buffer.GetBuffer(), (int)buffer.Length);
        }

        byte[] all = buffer.GetBuffer();
        int total = (int)buffer.Length;
        string headerText = Encoding.ASCII.GetString(all, 0, headerEnd);
        string[] lines = headerText.Split(new[] { "\r\n" }, StringSplitOptions.None);
        if (lines.Length == 0) return null;

        string[] requestLine = lines[0].Split(' ');
        if (requestLine.Length < 2) throw new InvalidOperationException("malformed request line");

        var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 1; i < lines.Length; i++)
        {
            int colon = lines[i].IndexOf(':');
            if (colon <= 0) continue;
            headers[lines[i].Substring(0, colon).Trim()] = lines[i].Substring(colon + 1).Trim();
        }

        int bodyStart = headerEnd + 4;
        int contentLength = 0;
        if (headers.TryGetValue("Content-Length", out string cl)) int.TryParse(cl, out contentLength);
        if (contentLength < 0 || contentLength > 8 * 1024 * 1024) throw new InvalidOperationException("invalid content length");

        var bodyBytes = new List<byte>(contentLength);
        int already = total - bodyStart;
        if (already > 0)
        {
            int take = Math.Min(already, contentLength);
            for (int i = 0; i < take; i++) bodyBytes.Add(all[bodyStart + i]);
        }
        while (bodyBytes.Count < contentLength)
        {
            int read = stream.Read(chunk, 0, Math.Min(chunk.Length, contentLength - bodyBytes.Count));
            if (read <= 0) break;
            for (int i = 0; i < read; i++) bodyBytes.Add(chunk[i]);
        }

        return new HttpRequest
        {
            Method = requestLine[0].ToUpperInvariant(),
            Path = requestLine[1],
            Headers = headers,
            Body = Encoding.UTF8.GetString(bodyBytes.ToArray())
        };
    }

    private static int FindHeaderEnd(byte[] data, int length)
    {
        for (int i = 0; i + 3 < length; i++)
        {
            if (data[i] == 13 && data[i + 1] == 10 && data[i + 2] == 13 && data[i + 3] == 10)
            {
                return i;
            }
        }
        return -1;
    }

    private class HttpRequest
    {
        public string Method;
        public string Path;
        public Dictionary<string, string> Headers;
        public string Body;
    }

    private class BridgeRequestException : Exception
    {
        public string Code { get; }
        public BridgeRequestException(string code, string message) : base(message) { Code = code; }
    }
}
