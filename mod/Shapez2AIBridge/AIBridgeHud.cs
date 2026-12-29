using System;
using System.Collections.Generic;
using UnityEngine;

/// <summary>
/// In-game AI connection HUD for Shapez 2 (IMGUI). Mirrors the Shapez 1 HUD concept
/// (draggable, collapsible, pause/resume, connection badge, FPS, status message) but is
/// drawn natively through Unity OnGUI and reads live state from <see cref="BridgeState"/>.
/// </summary>
public class AIBridgeHud : MonoBehaviour
{
    private const float RefHeight = 1080f;
    private const string PrefX = "shapez2ai.hud.x";
    private const string PrefY = "shapez2ai.hud.y";
    private const string PrefCollapsed = "shapez2ai.hud.collapsed";

    // ---- palette ----------------------------------------------------------
    private static readonly Color PanelFill = new Color(0.10f, 0.055f, 0.16f, 0.96f);
    private static readonly Color PanelBorder = new Color(0.66f, 0.33f, 0.97f, 0.80f);
    private static readonly Color TitleColor = new Color(0.847f, 0.706f, 0.996f, 1f);   // #d8b4fe
    private static readonly Color Purple = new Color(0.616f, 0.306f, 0.867f, 1f);        // #9d4edd
    private static readonly Color PurpleLight = new Color(0.78f, 0.49f, 1f, 1f);         // #c77dff
    private static readonly Color PurplePale = new Color(0.878f, 0.659f, 1f, 1f);        // #e0aaff
    private static readonly Color Amber = new Color(1f, 0.718f, 0.012f, 1f);             // #ffb703
    private static readonly Color Cyan = new Color(0.404f, 0.91f, 0.976f, 1f);           // #67e8f9
    private static readonly Color Red = new Color(1f, 0.0f, 0.333f, 1f);                 // #ff0055
    private static readonly Color Green = new Color(0f, 1f, 0.533f, 1f);                 // #00ff88
    private static readonly Color MsgText = new Color(0.945f, 0.945f, 0.945f, 1f);

    // ---- runtime ----------------------------------------------------------
    private Font _font;
    private float _fpsSmooth = 60f;
    private int _fpsFrames;
    private float _fpsElapsed;
    private float _k = 1f;

    private bool _prefsLoaded;
    private bool _collapsed;
    private float _posVx = float.NaN;   // virtual units (1080p reference)
    private float _posVy = 14f;

    private bool _dragging;
    private Vector2 _dragOffsetPx;
    private Rect _panelRectPx;
    private Rect _handleRectPx;
    private bool _errorLogged;

    private readonly Dictionary<string, GUIStyle> _styles = new Dictionary<string, GUIStyle>();
    private readonly List<Texture2D> _textures = new List<Texture2D>();

    // ------------------------------------------------------------------ unity

    private void Update()
    {
        _fpsFrames++;
        _fpsElapsed += Time.unscaledDeltaTime;
        if (_fpsElapsed >= 0.25f)
        {
            float fps = _fpsFrames / _fpsElapsed;
            _fpsSmooth = _fpsSmooth <= 0f ? fps : Mathf.Lerp(_fpsSmooth, fps, 0.35f);
            _fpsFrames = 0;
            _fpsElapsed = 0f;
        }
    }

    private void OnDestroy()
    {
        foreach (Texture2D tex in _textures)
        {
            if (tex != null) Destroy(tex);
        }
        _textures.Clear();
        _styles.Clear();
    }

    private void OnGUI()
    {
        try
        {
            GUI.depth = -100;
            DrawHud(Event.current);
        }
        catch (Exception ex)
        {
            if (!_errorLogged)
            {
                _errorLogged = true;
                Debug.LogError("[Shapez2AIBridge] HUD draw failed: " + ex);
            }
        }
    }

    // ------------------------------------------------------------------ drawing

    private void DrawHud(Event e)
    {
        if (_font == null)
        {
            _font = Font.CreateDynamicFontFromOSFont(
                new[] { "Microsoft YaHei UI", "Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Segoe UI", "Arial" }, 14);
        }
        if (!_prefsLoaded) LoadPrefs();

        _k = Mathf.Clamp(Screen.height / RefHeight, 0.72f, 3.5f);
        float k = _k;

        bool paused = BridgeState.AiPaused;
        bool connected = BridgeState.ClientConnected;
        bool everConnected = BridgeState.EverConnected;
        int accelLevel = Acceleration.Level;
        string accelText = Acceleration.LabelFor(accelLevel);

        string title = "SHAPEZ AI 2 v" + AIBridgeMod.ModVersion;
        string btnText = paused ? "恢复 AI" : "暂停 AI";
        string chipText = paused ? "已暂停" : (connected ? "已连接" : "未连接");
        string fpsText = Mathf.Max(0, Mathf.RoundToInt(_fpsSmooth)) + " FPS";

        string message;
        if (paused)
        {
            message = "AI 已被玩家暂停 · 点击 [恢复 AI] 继续";
        }
        else if (connected)
        {
            string client = BridgeState.ClientName;
            string last = BridgeState.LastAction;
            message = "AI 已连接" + (string.IsNullOrEmpty(client) ? "" : "：" + client)
                      + (string.IsNullOrEmpty(last) ? "" : " · 最近操作 " + last)
                      + " · " + BridgeState.ToolCalls + " 次调用";
        }
        else
        {
            message = everConnected ? "连接断开，正在重连…" : "等待 AI 连接 · MCP → 127.0.0.1:8765";
        }

        // ---- styles (scaled by k) ----------------------------------------
        GUIStyle titleStyle = LabelStyle("title", Mathf.RoundToInt(14f * k), TitleColor, FontStyle.Bold);
        GUIStyle btnStyle = ButtonStyle(paused ? "btnPaused" : "btnNormal", Mathf.RoundToInt(12.5f * k));
        GUIStyle chipStyle = LabelStyle(paused ? "chipPaused" : "chip", Mathf.RoundToInt(11.5f * k),
            paused ? Amber : PurpleLight, FontStyle.Bold);
        GUIStyle fpsStyle = LabelStyle("fps", Mathf.RoundToInt(11.5f * k), Cyan, FontStyle.Bold);
        GUIStyle msgStyle = LabelStyle("msg", Mathf.RoundToInt(12.5f * k), MsgText, FontStyle.Normal);
        GUIStyle iconStyle = ButtonStyle("icon", Mathf.RoundToInt(13f * k));
        GUIStyle accelStyle = ButtonStyle(accelLevel > 0 ? "boost" : "boostOff", Mathf.RoundToInt(13f * k));

        // ---- measure ------------------------------------------------------
        float padX = 14f * k;
        float padY = 7f * k;
        float gap = 11f * k;
        float panelH = Mathf.Ceil(34f * k) + padY * 2f;
        float btnH = Mathf.Ceil(26f * k);
        float handleW = 12f * k;
        float dotSize = 10f * k;
        float dotBox = 18f * k;
        float collapseW = Mathf.Ceil(20f * k);

        float wTitle = titleStyle.CalcSize(new GUIContent(title)).x;
        float wBtn = Mathf.Max(76f * k, btnStyle.CalcSize(new GUIContent(btnText)).x + 24f * k);
        float wChip = chipStyle.CalcSize(new GUIContent(chipText)).x + 14f * k;
        float chipH = Mathf.Ceil(22f * k);
        float wFps = fpsStyle.CalcSize(new GUIContent(fpsText)).x;
        float wAccel = Mathf.Max(42f * k, accelStyle.CalcSize(new GUIContent(accelText)).x + 20f * k);

        float maxMsgW = 360f * k;
        message = FitText(msgStyle, message, maxMsgW);
        float wMsg = msgStyle.CalcSize(new GUIContent(message)).x + 20f * k;
        float msgH = Mathf.Ceil(24f * k);

        float panelW;
        if (_collapsed)
        {
            panelW = padX + handleW + gap + dotBox + gap * 0.6f + wTitle + gap + wChip + gap + wAccel + gap * 0.7f + collapseW + padX;
        }
        else
        {
            panelW = padX + handleW + gap * 0.8f + dotBox + gap * 0.7f + wTitle + gap + wBtn + gap + wChip + gap + wAccel + gap + wFps + gap + wMsg + gap * 0.4f + collapseW + padX;
        }
        panelW = Mathf.Ceil(panelW);
        panelH = _collapsed ? Mathf.Ceil(30f * k) + padY * 2f : panelH;

        float screenW = Screen.width;
        float screenH = Screen.height;
        if (float.IsNaN(_posVx))
        {
            _posVx = Mathf.Round((screenW / k - panelW / k) * 0.5f);
            _posVy = 14f;
        }
        float px = Mathf.Clamp(_posVx * k, 0f, Mathf.Max(0f, screenW - panelW));
        float py = Mathf.Clamp(_posVy * k, 0f, Mathf.Max(0f, screenH - panelH));
        _panelRectPx = new Rect(px, py, panelW, panelH);

        // ---- drag handling -------------------------------------------------
        if (e.type == EventType.MouseDown && e.button == 0 && _handleRectPx.Contains(e.mousePosition) && _panelRectPx.Contains(e.mousePosition))
        {
            _dragging = true;
            _dragOffsetPx = e.mousePosition - new Vector2(px, py);
            e.Use();
        }
        if (_dragging && e.type == EventType.MouseDrag)
        {
            Vector2 m = e.mousePosition;
            float nx = Mathf.Clamp(m.x - _dragOffsetPx.x, 0f, Mathf.Max(0f, screenW - panelW));
            float ny = Mathf.Clamp(m.y - _dragOffsetPx.y, 0f, Mathf.Max(0f, screenH - panelH));
            _posVx = nx / k;
            _posVy = ny / k;
            px = nx;
            py = ny;
            _panelRectPx = new Rect(px, py, panelW, panelH);
            e.Use();
        }
        if (_dragging && e.type == EventType.MouseUp)
        {
            _dragging = false;
            SavePrefs();
            e.Use();
        }

        // ---- panel ---------------------------------------------------------
        DrawRounded(_panelRectPx, Round(11f * k), PanelFill, PanelBorder, 1.5f * k);

        float cy = py + panelH * 0.5f;
        float x = px + padX;

        // drag handle: 2x3 dots
        _handleRectPx = new Rect(x - 3f * k, py + padY, handleW + 6f * k, panelH - padY * 2f);
        Color handleColor = _dragging ? PurplePale : PurpleLight;
        float dot2 = Mathf.Max(2f, 3.2f * k);
        float hx = x + 1.5f * k;
        float hy = cy - 9.5f * k;
        for (int col = 0; col < 2; col++)
        {
            for (int row = 0; row < 3; row++)
            {
                DrawRounded(new Rect(hx + col * 6.2f * k, hy + row * 6.4f * k, dot2, dot2), 3, handleColor, handleColor, 0f);
            }
        }
        x += handleW + gap * 0.8f;

        // status dot with glow
        Color dotColor = paused ? Amber : (connected ? Green : Red);
        float glowSize = 26f * k;
        GUI.color = new Color(dotColor.r, dotColor.g, dotColor.b, 0.35f);
        GUI.DrawTexture(new Rect(x + dotBox * 0.5f - glowSize * 0.5f, cy - glowSize * 0.5f, glowSize, glowSize), GlowTexture());
        GUI.color = Color.white;
        DrawRounded(new Rect(x + (dotBox - dotSize) * 0.5f, cy - dotSize * 0.5f, dotSize, dotSize), Mathf.CeilToInt(dotSize), dotColor, dotColor, 0f);
        x += dotBox + gap * 0.7f;

        // title
        titleStyle.Draw(new Rect(x, cy - 12f * k, wTitle + 2f, 24f * k), new GUIContent(title), false, false, false, false);
        x += wTitle + gap;

        if (_collapsed)
        {
            // chip
            Rect chipRect = new Rect(x, cy - chipH * 0.5f, wChip, chipH);
            DrawChip(chipRect, paused, chipText, chipStyle, k);
            x += wChip + gap * 0.7f;

            // acceleration arrow: cycles 》 → 》》 → 》》》
            Rect accelRect = new Rect(x, cy - btnH * 0.5f, wAccel, btnH);
            if (GUI.Button(accelRect, accelText, accelStyle))
            {
                int next = Acceleration.Level >= 3 ? 1 : Acceleration.Level + 1;
                GameBridge.ApplyAccelerationFromHud(next);
            }
            x += wAccel + gap * 0.7f;

            // expand button at right edge
            Rect expandRect = new Rect(px + panelW - padX - collapseW, cy - 12f * k, collapseW, 24f * k);
            if (GUI.Button(expandRect, "□", iconStyle))
            {
                _collapsed = false;
                SavePrefs();
            }
        }
        else
        {
            // pause / resume button
            Rect btnRect = new Rect(x, cy - btnH * 0.5f, wBtn, btnH);
            if (GUI.Button(btnRect, btnText, btnStyle))
            {
                BridgeState.AiPaused = !BridgeState.AiPaused;
                paused = BridgeState.AiPaused;
            }
            x += wBtn + gap;

            // status chip
            Rect chipRect = new Rect(x, cy - chipH * 0.5f, wChip, chipH);
            DrawChip(chipRect, paused, chipText, chipStyle, k);
            x += wChip + gap * 0.8f;

            // acceleration arrow: cycles 》 → 》》 → 》》》 (AI can also set/disable it through RPC)
            Rect accelRect = new Rect(x, cy - btnH * 0.5f, wAccel, btnH);
            if (GUI.Button(accelRect, accelText, accelStyle))
            {
                int next = Acceleration.Level >= 3 ? 1 : Acceleration.Level + 1;
                GameBridge.ApplyAccelerationFromHud(next);
            }
            x += wAccel + gap;

            // fps
            fpsStyle.Draw(new Rect(x, cy - 10f * k, wFps + 2f, 20f * k), new GUIContent(fpsText), false, false, false, false);
            x += wFps + gap;

            // message box with left accent
            Rect msgRect = new Rect(x, cy - msgH * 0.5f, wMsg, msgH);
            DrawRounded(msgRect, Round(4f * k), new Color(0f, 0f, 0f, 0.28f), new Color(0f, 0f, 0f, 0f), 0f);
            DrawRounded(new Rect(msgRect.x, msgRect.y + 2f * k, Mathf.Max(2f, 2.5f * k), msgRect.height - 4f * k), 2, PurpleLight, PurpleLight, 0f);
            msgStyle.Draw(new Rect(msgRect.x + 10f * k, msgRect.y, wMsg, msgRect.height), new GUIContent(message), false, false, false, false);
            x = msgRect.xMax + gap * 0.4f;

            // collapse button
            Rect collapseRect = new Rect(px + panelW - padX - collapseW, cy - 12f * k, collapseW, 24f * k);
            if (GUI.Button(collapseRect, "─", iconStyle))
            {
                _collapsed = true;
                SavePrefs();
            }
        }
    }

    private void DrawChip(Rect rect, bool paused, string text, GUIStyle textStyle, float k)
    {
        Color fill = paused ? new Color(1f, 0.718f, 0.012f, 0.20f) : new Color(0.616f, 0.306f, 0.867f, 0.22f);
        Color border = paused ? new Color(1f, 0.718f, 0.012f, 0.85f) : new Color(0.616f, 0.306f, 0.867f, 0.50f);
        DrawRounded(rect, Round(4f * k), fill, border, 1f * k);
        textStyle.Draw(rect, new GUIContent(text), false, false, false, false);
        // textStyle alignment is MiddleCenter (set in LabelStyle for chips)
    }

    // ------------------------------------------------------------------ prefs

    private void LoadPrefs()
    {
        _prefsLoaded = true;
        try
        {
            if (PlayerPrefs.HasKey(PrefX)) _posVx = PlayerPrefs.GetFloat(PrefX);
            if (PlayerPrefs.HasKey(PrefY)) _posVy = PlayerPrefs.GetFloat(PrefY);
            _collapsed = PlayerPrefs.GetInt(PrefCollapsed, 0) == 1;
        }
        catch
        {
            // keep defaults
        }
    }

    private void SavePrefs()
    {
        try
        {
            PlayerPrefs.SetFloat(PrefX, _posVx);
            PlayerPrefs.SetFloat(PrefY, _posVy);
            PlayerPrefs.SetInt(PrefCollapsed, _collapsed ? 1 : 0);
            PlayerPrefs.Save();
        }
        catch
        {
            // non-fatal
        }
    }

    // ------------------------------------------------------------------ helpers

    private static int Round(float v)
    {
        return Mathf.Max(1, Mathf.RoundToInt(v));
    }

    private string FitText(GUIStyle style, string text, float maxWidth)
    {
        if (string.IsNullOrEmpty(text)) return "";
        if (style.CalcSize(new GUIContent(text)).x <= maxWidth) return text;
        const string ellipsis = "…";
        int len = text.Length;
        while (len > 1)
        {
            string candidate = text.Substring(0, len) + ellipsis;
            if (style.CalcSize(new GUIContent(candidate)).x <= maxWidth) return candidate;
            len--;
        }
        return ellipsis;
    }

    private GUIStyle LabelStyle(string key, int fontSize, Color color, FontStyle fontStyle)
    {
        string cacheKey = "L|" + key + "|" + fontSize + "|" + (int)fontStyle;
        if (_styles.TryGetValue(cacheKey, out GUIStyle cached)) return cached;

        var style = new GUIStyle(GUI.skin.label)
        {
            font = _font,
            fontSize = fontSize,
            fontStyle = fontStyle,
            alignment = key.StartsWith("chip") ? TextAnchor.MiddleCenter : TextAnchor.MiddleLeft,
            wordWrap = false,
            richText = false,
            clipping = TextClipping.Clip,
            padding = new RectOffset(0, 0, 0, 0),
            margin = new RectOffset(0, 0, 0, 0)
        };
        style.normal.textColor = color;
        style.hover.textColor = color;
        style.active.textColor = color;
        _styles[cacheKey] = style;
        return style;
    }

    private GUIStyle ButtonStyle(string key, int fontSize)
    {
        string cacheKey = "B|" + key + "|" + fontSize;
        if (_styles.TryGetValue(cacheKey, out GUIStyle cached)) return cached;

        bool paused = key == "btnPaused";
        bool icon = key == "icon";
        var style = new GUIStyle
        {
            font = _font,
            fontSize = fontSize,
            fontStyle = FontStyle.Bold,
            alignment = TextAnchor.MiddleCenter,
            wordWrap = false,
            richText = false,
            clipping = TextClipping.Clip,
            padding = new RectOffset(0, 0, 0, 0),
            margin = new RectOffset(0, 0, 0, 0),
            border = new RectOffset(6, 6, 6, 6)
        };

        Color textColor;
        if (key == "boost" || key == "boostOff")
        {
            bool on = key == "boost";
            Color fill = on ? new Color(0.1f, 0.65f, 0.85f, 0.35f) : new Color(0.616f, 0.306f, 0.867f, 0.13f);
            Color border = on ? new Color(0.404f, 0.91f, 0.976f, 0.95f) : new Color(0.616f, 0.306f, 0.867f, 0.45f);
            style.normal.background = RoundedTexture(6, fill, border, 1.2f);
            style.hover.background = RoundedTexture(6, new Color(0.1f, 0.65f, 0.85f, 0.55f), new Color(0.404f, 0.91f, 0.976f, 1f), 1.2f);
            style.active.background = RoundedTexture(6, new Color(0.1f, 0.65f, 0.85f, 0.72f), Color.white, 1.2f);
            textColor = on ? Cyan : PurplePale;
            style.hover.textColor = Color.white;
            style.active.textColor = Color.white;
        }
        else if (icon)
        {
            Texture2D hoverIcon = RoundedTexture(6, new Color(0.616f, 0.306f, 0.867f, 0.28f), new Color(0, 0, 0, 0), 0f);
            style.border = new RectOffset(6, 6, 6, 6);
            style.normal.background = null;
            style.hover.background = hoverIcon;
            style.active.background = hoverIcon;
            textColor = Purple;
            style.hover.textColor = PurplePale;
            style.active.textColor = PurplePale;
        }
        else if (paused)
        {
            style.normal.background = RoundedTexture(6, new Color(1f, 0.718f, 0.012f, 0.22f), new Color(1f, 0.718f, 0.012f, 0.95f), 1.2f);
            style.hover.background = RoundedTexture(6, new Color(1f, 0.718f, 0.012f, 0.42f), new Color(1f, 0.718f, 0.012f, 1f), 1.2f);
            style.active.background = RoundedTexture(6, new Color(1f, 0.718f, 0.012f, 0.55f), new Color(1f, 0.718f, 0.012f, 1f), 1.2f);
            textColor = Amber;
            style.hover.textColor = new Color(1f, 0.85f, 0.35f, 1f);
            style.active.textColor = Amber;
        }
        else
        {
            style.normal.background = RoundedTexture(6, new Color(0.616f, 0.306f, 0.867f, 0.30f), new Color(0.616f, 0.306f, 0.867f, 0.95f), 1.2f);
            style.hover.background = RoundedTexture(6, new Color(0.616f, 0.306f, 0.867f, 0.62f), new Color(0.78f, 0.49f, 1f, 1f), 1.2f);
            style.active.background = RoundedTexture(6, new Color(0.616f, 0.306f, 0.867f, 0.80f), new Color(0.78f, 0.49f, 1f, 1f), 1.2f);
            textColor = new Color(0.945f, 0.894f, 1f, 1f);
            style.hover.textColor = Color.white;
            style.active.textColor = Color.white;
        }

        style.normal.textColor = textColor;
        _styles[cacheKey] = style;
        return style;
    }

    private void DrawRounded(Rect rect, int radius, Color fill, Color border, float borderWidth)
    {
        GUIStyle style = RoundedStyle(radius, fill, border, borderWidth);
        style.Draw(rect, false, false, false, false);
    }

    private GUIStyle RoundedStyle(int radius, Color fill, Color border, float borderWidth)
    {
        string key = "R|" + radius + "|" + ColorKey(fill) + "|" + ColorKey(border) + "|" + borderWidth.ToString("F1");
        if (_styles.TryGetValue(key, out GUIStyle cached)) return cached;

        var style = new GUIStyle
        {
            border = new RectOffset(radius, radius, radius, radius),
            padding = new RectOffset(0, 0, 0, 0),
            margin = new RectOffset(0, 0, 0, 0)
        };
        style.normal.background = RoundedTexture(radius, fill, border, borderWidth);
        _styles[key] = style;
        return style;
    }

    private static string ColorKey(Color c)
    {
        return Mathf.RoundToInt(c.r * 255) + "," + Mathf.RoundToInt(c.g * 255) + "," + Mathf.RoundToInt(c.b * 255) + "," + Mathf.RoundToInt(c.a * 255);
    }

    private Texture2D RoundedTexture(int radius, Color fill, Color border, float borderWidth)
    {
        int r = Mathf.Max(1, radius);
        int size = r * 2 + 2;
        var tex = new Texture2D(size, size, TextureFormat.RGBA32, false)
        {
            wrapMode = TextureWrapMode.Clamp,
            filterMode = FilterMode.Bilinear,
            hideFlags = HideFlags.HideAndDontSave
        };
        var pixels = new Color[size * size];
        float half = size * 0.5f;
        float inner = half - r;
        float bw = Mathf.Max(0f, borderWidth);
        for (int y = 0; y < size; y++)
        {
            for (int x = 0; x < size; x++)
            {
                float cx = x + 0.5f - half;
                float cy = y + 0.5f - half;
                float qx = Mathf.Abs(cx) - inner;
                float qy = Mathf.Abs(cy) - inner;
                float ox = Mathf.Max(qx, 0f);
                float oy = Mathf.Max(qy, 0f);
                float d = Mathf.Sqrt(ox * ox + oy * oy) + Mathf.Min(Mathf.Max(qx, qy), 0f) - r;

                float inside = Mathf.Clamp01(0.5f - d);
                float inFill = bw <= 0f ? inside : Mathf.Clamp01(0.5f - (d + bw));
                float alpha = inside * Mathf.Lerp(border.a, fill.a, bw <= 0f ? 1f : inFill);
                Color col = bw <= 0f
                    ? fill
                    : Color.Lerp(new Color(border.r, border.g, border.b, 1f), new Color(fill.r, fill.g, fill.b, 1f), inFill);
                col.a = alpha;
                pixels[y * size + x] = col;
            }
        }
        tex.SetPixels(pixels);
        tex.Apply(false, false);
        _textures.Add(tex);
        return tex;
    }

    private Texture2D _glowTexture;

    private Texture2D GlowTexture()
    {
        if (_glowTexture != null) return _glowTexture;
        const int size = 32;
        _glowTexture = new Texture2D(size, size, TextureFormat.RGBA32, false)
        {
            wrapMode = TextureWrapMode.Clamp,
            filterMode = FilterMode.Bilinear,
            hideFlags = HideFlags.HideAndDontSave
        };
        var pixels = new Color[size * size];
        float half = size * 0.5f;
        for (int y = 0; y < size; y++)
        {
            for (int x = 0; x < size; x++)
            {
                float dx = (x + 0.5f - half) / half;
                float dy = (y + 0.5f - half) / half;
                float dist = Mathf.Sqrt(dx * dx + dy * dy);
                float a = Mathf.Clamp01(1f - dist);
                pixels[y * size + x] = new Color(1f, 1f, 1f, a * a);
            }
        }
        _glowTexture.SetPixels(pixels);
        _glowTexture.Apply(false, false);
        _textures.Add(_glowTexture);
        return _glowTexture;
    }
}
