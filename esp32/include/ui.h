#pragma once
// Rendering for the 128x160 panel. Everything draws into a GFXcanvas16 that main.cpp
// pushes to the TFT in one transfer, so there is no flicker.
#include <Adafruit_GFX.h>
#include <Fonts/FreeSans9pt7b.h>
#include <Fonts/FreeSansBold9pt7b.h>
#include <Fonts/FreeSansBold12pt7b.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "alarms.h"
#include "logo.h"
#include "model.h"
#include "nodes.h"

namespace Ui {

constexpr uint16_t rgb(uint8_t r, uint8_t g, uint8_t b) {
    return uint16_t(((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3));
}
constexpr uint16_t Bg = rgb(8, 10, 14), Text = rgb(236, 240, 245), Dim = rgb(120, 128, 142),
    Track = rgb(36, 41, 52), Accent = rgb(70, 190, 220), Good = rgb(72, 212, 125),
    Amber = rgb(250, 190, 60), Bad = rgb(255, 84, 84), Silver = rgb(190, 196, 205),
    DeepRed = rgb(150, 20, 32);
constexpr int W = 128, H = 160;

inline uint16_t blend(uint16_t a, uint16_t b, float t) {
    if (t <= 0) return a;
    if (t >= 1) return b;
    int ar = a >> 11, ag = (a >> 5) & 63, ab = a & 31, br = b >> 11, bg = (b >> 5) & 63, bb = b & 31;
    return uint16_t((int(ar + (br - ar) * t) << 11) | (int(ag + (bg - ag) * t) << 5) | int(ab + (bb - ab) * t));
}

// ---- text -----------------------------------------------------------------------
// With a GFX font y is the baseline; with the built-in font (nullptr) y is the top edge.
inline int textWidth(GFXcanvas16& c, const GFXfont* f, const char* s) {
    if (!f) return int(strlen(s)) * 6;
    int16_t x1, y1; uint16_t w, h;
    c.setFont(f); c.getTextBounds(s, 0, 20, &x1, &y1, &w, &h); c.setFont();
    return w;
}
inline void textL(GFXcanvas16& c, const GFXfont* f, const char* s, int x, int y, uint16_t col) {
    c.setFont(f); c.setTextSize(1); c.setTextColor(col); c.setCursor(x, y); c.print(s); c.setFont();
}
inline void textC(GFXcanvas16& c, const GFXfont* f, const char* s, int cx, int y, uint16_t col) {
    int16_t x1 = 0, y1; uint16_t w = 0, h;
    if (f) { c.setFont(f); c.getTextBounds(s, 0, y, &x1, &y1, &w, &h); c.setFont(); }
    else w = uint16_t(strlen(s) * 6);
    textL(c, f, s, cx - int(w) / 2 - x1, y, col);
}
inline void textR(GFXcanvas16& c, const GFXfont* f, const char* s, int right, int y, uint16_t col) {
    textL(c, f, s, right - textWidth(c, f, s), y, col);
}
inline const GFXfont* fitFont(GFXcanvas16& c, const char* s, int maxW, bool big = false) {
    const GFXfont* fonts[] = {big ? &FreeSansBold12pt7b : &FreeSansBold9pt7b, &FreeSansBold9pt7b, &FreeSans9pt7b};
    for (const GFXfont* f : fonts) if (textWidth(c, f, s) <= maxW) return f;
    return nullptr;
}
// "86 C" with a drawn degree ring, since the GFX fonts have no degree sign.
inline void drawTemp(GFXcanvas16& c, const GFXfont* f, int value, int cx, int y, uint16_t col) {
    char num[8]; snprintf(num, sizeof num, "%d", value);
    int wn = textWidth(c, f, num), wc = textWidth(c, f, "C"), total = wn + 8 + wc;
    int x = cx - total / 2;
    textL(c, f, num, x, y, col);
    c.drawCircle(x + wn + 3, y - (f == &FreeSansBold12pt7b ? 15 : 11), 2, col);
    textL(c, f, "C", x + wn + 7, y, col);
}

// ---- gauge ----------------------------------------------------------------------
struct GaugeSpec {
    const char* label;
    bool valid;
    float frac;          // 0..1 fill
    float amberAt, redAt;  // severity (0..1) at which the colour turns amber / red
    bool invert;         // true when a LOW value is the bad one (signal strength)
    char text[8];
};
inline uint16_t gaugeColor(const GaugeSpec& g) {
    if (!g.valid) return Dim;
    float sev = g.invert ? 1.0f - g.frac : g.frac;
    return sev >= g.redAt ? Bad : sev >= g.amberAt ? Amber : Good;
}
// 270 degree arc, open at the bottom, where the label sits.
inline void drawGauge(GFXcanvas16& c, int cx, int cy, int r, int thick, const GaugeSpec& g) {
    uint16_t* buf = c.getBuffer();
    const float start = 2.35619449f, sweep = 4.71238898f, rin = r - thick;
    const uint16_t fill = gaugeColor(g);
    const float frac = g.valid ? fminf(1.0f, fmaxf(0.0f, g.frac)) : 0.0f;
    for (int y = cy - r - 1; y <= cy + r + 1; ++y) {
        if (y < 0 || y >= H) continue;
        for (int x = cx - r - 1; x <= cx + r + 1; ++x) {
            if (x < 0 || x >= W) continue;
            float dx = x - cx, dy = y - cy, d = sqrtf(dx * dx + dy * dy);
            float cov = fminf(r + 0.5f - d, d - (rin - 0.5f));
            if (cov <= 0) continue;
            float rel = atan2f(dy, dx) - start;
            while (rel < 0) rel += 6.28318531f;
            if (rel > sweep) continue;
            float t = rel / sweep;
            float edge = fminf(1.0f, fmaxf(0.0f, (frac - t) * sweep * (r - thick / 2.0f) + 0.5f));
            uint16_t col = blend(Track, fill, edge);
            uint16_t& px = buf[y * W + x];
            px = blend(px, col, fminf(1.0f, cov));
        }
    }
    textC(c, &FreeSansBold9pt7b, g.valid ? g.text : "--", cx, cy + 5, g.valid ? Text : Dim);
    textC(c, nullptr, g.label, cx, cy + 11, Dim);
}
inline GaugeSpec makeGauge(const char* label, bool valid, float value, float maxv, float amber, float red,
                           bool invert = false, const char* fmt = "%.0f") {
    GaugeSpec g;
    g.label = label; g.valid = valid; g.frac = maxv > 0 ? value / maxv : 0;
    g.amberAt = amber; g.redAt = red; g.invert = invert;
    snprintf(g.text, sizeof g.text, fmt, value);
    return g;
}
inline void gaugeGrid(GFXcanvas16& c, const GaugeSpec* g) {
    const int cx[] = {32, 96}, cy[] = {55, 107};
    for (int i = 0; i < 4; ++i) drawGauge(c, cx[i & 1], cy[i >> 1], 23, 6, g[i]);
}

// ---- shared chrome ----------------------------------------------------------------
inline void header(GFXcanvas16& c, const char* title, const char* sub, uint16_t dot, bool demo, uint16_t rule) {
    textL(c, fitFont(c, title, 100), title, 6, 15, Text);
    textL(c, nullptr, sub, 6, 19, Dim);
    if (demo) textR(c, nullptr, "DEMO", 122, 19, Amber);
    c.fillCircle(118, 9, 4, dot);
    c.drawFastHLine(6, 28, 116, rule);
}
inline void pageDots(GFXcanvas16& c, int page) {
    int x0 = W / 2 - (kPageCount - 1) * 5;
    for (int i = 0; i < kPageCount; ++i) {
        if (i == page) c.fillCircle(x0 + i * 10, 155, 3, Accent);
        else c.fillCircle(x0 + i * 10, 155, 2, Track);
    }
}
inline void fmtUptime(char* out, size_t n, float secs) {
    long s = long(secs), d = s / 86400, h = (s % 86400) / 3600, m = (s % 3600) / 60;
    if (d > 0) snprintf(out, n, "%ldd %ldh", d, h);
    else if (h > 0) snprintf(out, n, "%ldh %ldm", h, m);
    else snprintf(out, n, "%ldm", m);
}
inline void fmtRate(char* out, size_t n, float bytesPerSec) {
    if (bytesPerSec < 1000) snprintf(out, n, "%.0fB", bytesPerSec);
    else if (bytesPerSec < 1e6f) snprintf(out, n, "%.0fK", bytesPerSec / 1e3f);
    else snprintf(out, n, "%.1fM", bytesPerSec / 1e6f);
}

// Short description of an alarm for pages and banners.
inline void alarmSummary(char* out, size_t n, AlarmKind kind, const AlarmState& a) {
    switch (kind) {
    case AlarmDown: snprintf(out, n, "OFFLINE"); break;
    case AlarmTemp: snprintf(out, n, "TEMP %.0f\xF8" "C", a.value); break;
    case AlarmCpu: snprintf(out, n, "CPU %.0f%%", a.value); break;
    case AlarmRam: snprintf(out, n, "RAM %.0f%%", a.value); break;
    case AlarmDisk: snprintf(out, n, "DISK %.0f%%", a.value); break;
    default: snprintf(out, n, "%s", alarmName(kind)); break;
    }
}

struct Ctx { uint32_t now, staleMs; bool demo; };

// ---- pages --------------------------------------------------------------------------
inline void drawNode(GFXcanvas16& c, int idx, const NodeData& d, const Ctx& x, const AlarmBook& alarms) {
    const NodeInfo& info = kNodes[idx];
    auto fresh = [&](Metric m) { return sampleFresh(d.m[m], x.now, x.staleMs); };
    bool upKnown = fresh(MetricUp), isUp = upKnown && d.m[MetricUp].value >= 0.5f;
    bool metrics = isUp && info.hostMetrics;
    bool anyActive = false;
    for (int k = 0; k < AlarmKindCount; ++k) anyActive |= alarms.s[idx][k].active;
    c.fillScreen(Bg);
    header(c, info.title, info.role, !upKnown ? Dim : isUp ? Good : Bad, x.demo, anyActive ? Bad : Track);

    GaugeSpec g[4] = {
        makeGauge("CPU", metrics && fresh(MetricCpu), d.m[MetricCpu].value, 100, 0.70f, 0.90f),
        makeGauge("RAM", metrics && fresh(MetricRam), d.m[MetricRam].value, 100, 0.75f, 0.90f),
        makeGauge("DISK", metrics && fresh(MetricDisk), d.m[MetricDisk].value, 100, 0.80f, 0.90f),
        makeGauge("TEMP", metrics && fresh(MetricTemp), d.m[MetricTemp].value, 100, 0.60f, 0.80f),
    };
    gaugeGrid(c, g);

    char left[24], right[12];
    if (upKnown && !isUp) textL(c, nullptr, "NO RESPONSE", 6, 134, Bad);
    else if (!info.hostMetrics) textL(c, nullptr, isUp ? "STATUS ONLY" : "NO DATA", 6, 134, Dim);
    else if (metrics && fresh(MetricUptime)) {
        char up[12]; fmtUptime(up, sizeof up, d.m[MetricUptime].value);
        snprintf(left, sizeof left, "UP %s", up);
        textL(c, nullptr, left, 6, 134, Dim);
        if (fresh(MetricIo)) {
            char rate[8]; fmtRate(rate, sizeof rate, d.m[MetricIo].value);
            snprintf(right, sizeof right, "IO %s", rate);
            textR(c, nullptr, right, 122, 134, d.m[MetricIo].value > 1048576 ? Accent : Dim);
        }
    } else textL(c, nullptr, "NO DATA", 6, 134, Dim);

    // One line about this node's alarms: the muted-alarm note wins over live alarms.
    AlarmKind kind; uint8_t count;
    char note[28];
    if (alarms.mutedNote(idx, kind, count)) {
        snprintf(note, sizeof note, "! %s x%d MUTED", alarmName(kind), count);
        textL(c, nullptr, note, 6, 144, Bad);
    } else {
        for (int k = 0; k < AlarmKindCount; ++k)
            if (alarms.s[idx][k].active) {
                alarmSummary(note, sizeof note, AlarmKind(k), alarms.s[idx][k]);
                char line[32]; snprintf(line, sizeof line, "! %s", note);
                textL(c, nullptr, line, 6, 144, Amber);
                break;
            }
    }
    pageDots(c, idx);
}

struct NetView {
    const InternetData* net;
    bool wifiUp, wifiConfigured;
    int rssi;
    const char* ip;
    const char* ssid;
};
inline void drawInternet(GFXcanvas16& c, const NetView& v, const Ctx& x, const AlarmBook& alarms) {
    bool online = v.net->online();
    bool anyActive = alarms.s[kGlobalSlot][AlarmInternet].active || alarms.s[kGlobalSlot][AlarmWifi].active;
    c.fillScreen(Bg);
    header(c, "Internet", v.wifiConfigured && !v.wifiUp ? "WI-FI DOWN" : online ? "ONLINE" : "UPLINK",
           !v.net->checked ? Dim : online ? Good : Bad, x.demo, anyActive ? Bad : Track);
    bool a = v.net->checked && v.net->msA >= 0, b = v.net->checked && v.net->msB >= 0;
    int quality = v.rssi <= -100 ? 0 : v.rssi >= -50 ? 100 : 2 * (v.rssi + 100);
    GaugeSpec g[4] = {
        makeGauge("CF ms", a, v.net->msA, 150, 0.40f, 0.80f),
        makeGauge("G ms", b, v.net->msB, 150, 0.40f, 0.80f),
        makeGauge("WI-FI", v.wifiUp, quality, 100, 0.50f, 0.75f, true),
        makeGauge("LOSS", v.net->checked, v.net->lossPercent(), 100, 0.05f, 0.20f),
    };
    gaugeGrid(c, g);
    char line[28];
    if (v.wifiUp) { snprintf(line, sizeof line, "%s", v.ip); textL(c, nullptr, line, 6, 134, Dim); }
    else textL(c, nullptr, v.wifiConfigured ? "CONNECTING..." : "NO WI-FI", 6, 134, Dim);
    if (v.wifiUp) { snprintf(line, sizeof line, "%d dBm", v.rssi); textR(c, nullptr, line, 122, 134, Dim); }
    if (v.net->checked && !online) textL(c, nullptr, "! NO INTERNET", 6, 144, Bad);
    else if (v.wifiConfigured && v.ssid) { snprintf(line, sizeof line, "%.20s", v.ssid); textL(c, nullptr, line, 6, 144, Track); }
    pageDots(c, kInternetPage);
}

// ---- alerts ---------------------------------------------------------------------------
struct AlertView {
    const char* who;
    AlarmKind kind;
    AlarmState state;
    int total;            // unacknowledged alerts; the newest is shown
    float holdProgress;   // 0..1 while the knob is held down
};
inline void drawAlert(GFXcanvas16& c, const AlertView& v) {
    c.fillScreen(Bg);
    c.fillRect(0, 0, W, 24, DeepRed);
    c.fillTriangle(10, 19, 22, 19, 16, 6, Text);
    c.fillRect(15, 10, 2, 5, DeepRed); c.fillRect(15, 16, 2, 2, DeepRed);
    textC(c, &FreeSansBold9pt7b, "WARNING", 70, 17, Text);

    textC(c, fitFont(c, v.who, 116, true), v.who, 64, 52, Text);
    const GFXfont* big = &FreeSansBold12pt7b;
    const char* l1 = ""; const char* l2 = ""; char buf[24], lim[24];
    snprintf(lim, sizeof lim, "limit %.0f", v.state.limit);
    switch (v.kind) {
    case AlarmDown: textC(c, big, "OFFLINE", 64, 86, Bad); l1 = "no response from node"; break;
    case AlarmTemp: drawTemp(c, big, int(v.state.value + 0.5f), 64, 86, Bad);
        l1 = "temperature high"; snprintf(buf, sizeof buf, "%s \xF8" "C", lim); l2 = buf; break;
    case AlarmCpu: case AlarmRam: case AlarmDisk: {
        char val[12]; snprintf(val, sizeof val, "%.0f%%", v.state.value);
        textC(c, big, val, 64, 86, Bad);
        l1 = v.kind == AlarmCpu ? "CPU load high" : v.kind == AlarmRam ? "memory use high" : "disk nearly full";
        snprintf(buf, sizeof buf, "%s %%", lim); l2 = buf; break; }
    case AlarmInternet: textC(c, big, "NO NET", 64, 86, Bad); l1 = "internet unreachable"; l2 = "1.1.1.1 and 8.8.8.8 fail"; break;
    case AlarmWifi: textC(c, big, "NO WI-FI", 64, 86, Bad); l1 = "Wi-Fi connection lost"; break;
    default: textC(c, big, "NO DATA", 64, 86, Bad); l1 = "no answer from Prometheus"; break;
    }
    textC(c, nullptr, l1, 64, 98, Text);
    textC(c, nullptr, l2, 64, 109, Dim);
    char cnt[24];
    snprintf(cnt, sizeof cnt, v.total > 1 ? "%d alerts, newest shown" : "1 alert", v.total);
    textC(c, nullptr, cnt, 64, 122, Dim);

    c.drawRoundRect(14, 136, 100, 8, 3, Dim);
    if (v.holdProgress > 0) c.fillRoundRect(14, 136, int(100 * fminf(1.0f, v.holdProgress)), 8, 3, Accent);
    textC(c, nullptr, "HOLD 2s TO CLEAR", 64, 148, Text);
}
// Compact strip shown over the bottom of a page once the popup is dismissed.
inline void drawBanner(GFXcanvas16& c, const char* who, AlarmKind kind, const AlarmState& a, int total, uint32_t now) {
    c.fillRect(0, 146, W, 14, (now / 500) % 2 ? DeepRed : rgb(110, 14, 24));
    char sum[24], line[40];
    alarmSummary(sum, sizeof sum, kind, a);
    snprintf(line, sizeof line, total > 1 ? "! %.9s %s +%d" : "! %.9s %s", who, sum, total - 1);
    textL(c, nullptr, line, 4, 150, Text);
}

// ---- splash ----------------------------------------------------------------------------
constexpr uint32_t kSplashMs = 4200;
inline float splashAlpha(uint32_t t) {
    const float in = 1500, out = 1500;
    float a = t < in ? t / in : t > kSplashMs - out ? (kSplashMs - t) / out : 1.0f;
    a = fminf(1.0f, fmaxf(0.0f, a));
    return a * a * (3 - 2 * a);  // smoothstep: slow start and finish
}
inline void drawSplash(GFXcanvas16& c, uint32_t t) {
    c.fillScreen(0);
    c.drawRGBBitmap((W - kLogoW) / 2, 8, kLogo, kLogoW, kLogoH);
    textC(c, &FreeSansBold9pt7b, "RelayDynamics", 64, 148, Silver);
    int scale = int(splashAlpha(t) * 256);
    uint16_t* p = c.getBuffer();
    for (int i = 0; i < W * H; ++i) {
        uint16_t v = p[i];
        if (!v) continue;
        p[i] = uint16_t(((((v >> 11) * scale) >> 8) << 11) | (((((v >> 5) & 63) * scale) >> 8) << 5) | (((v & 31) * scale) >> 8));
    }
}
}  // namespace Ui
