#include <Arduino.h>
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7735.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <math.h>
#include "driver/gpio.h"
#include "esp_timer.h"
#include "pins.h"
#include "controls.h"
#include "telemetry.h"
#include "model.h"
#include "alarms.h"
#include "melody.h"
#if __has_include("relaylink_config.h")
#include "relaylink_config.h"
#else
#include "config.example.h"
#endif
#include "ui.h"

static_assert(Config::displayRotation == 0 || Config::displayRotation == 2, "Use portrait rotation");

constexpr bool kDemo = Config::prometheusUrl[0] == '\0';

struct Panel : Adafruit_ST7735 {   // exposes the driver's protected RAM-window offset
    using Adafruit_ST7735::Adafruit_ST7735;
    using Adafruit_ST77xx::setColRowStart;
};
Panel tft(Pins::tftCs, Pins::tftDc, Pins::tftReset);
GFXcanvas16 canvas(Ui::W, Ui::H);
Button button(Config::holdMs);
ClkEncoder clkEncoder;
portMUX_TYPE encoderMux = portMUX_INITIALIZER_UNLOCKED;
volatile int pendingRotation = 0;

void IRAM_ATTR encoderChanged() {
    int step = clkEncoder.update(digitalRead(Pins::encoderClk), digitalRead(Pins::encoderDt), micros());
    if (!step) return;
    portENTER_CRITICAL_ISR(&encoderMux);
    pendingRotation += step;
    portEXIT_CRITICAL_ISR(&encoderMux);
}

// ---- telemetry (runs on its own task so HTTP timeouts never block the UI) -------------
Telemetry shared;
portMUX_TYPE telemetryMux = portMUX_INITIALIZER_UNLOCKED;
bool workerFailed = false;

struct QueryDef { Metric metric; const char* promql; };
// All results are per-instance vectors; instance labels are matched against nodes.h.
const QueryDef kQueries[] = {
    {MetricUp, R"(up{job="node-exporter"})"},
    {MetricCpu, R"(100 - avg by(instance)(rate(node_cpu_seconds_total{mode="idle"}[2m])) * 100)"},
    {MetricRam, R"(100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes))"},
    {MetricDisk, R"(100 * (1 - max by(instance)(node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|rootfs|overlay"}) / max by(instance)(node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|rootfs|overlay"})))"},
    {MetricTemp, R"(max by(instance)(node_hwmon_temp_celsius) or max by(instance)(node_thermal_zone_temp))"},
    {MetricUptime, R"(time() - node_boot_time_seconds)"},
    {MetricIo, R"(sum by(instance)(rate(node_disk_read_bytes_total{device!~"dm-.*|loop.*|sr.*"}[1m]) + rate(node_disk_written_bytes_total{device!~"dm-.*|loop.*|sr.*"}[1m])))"},
};

String urlEncode(const char* input) {
    String result;
    const char* hex = "0123456789ABCDEF";
    for (const unsigned char* p = reinterpret_cast<const unsigned char*>(input); *p; ++p) {
        unsigned char c = *p;
        if (isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') result += char(c);
        else { result += '%'; result += hex[c >> 4]; result += hex[c & 15]; }
    }
    return result;
}

// Returns true when Prometheus answered with a well-formed vector (even an empty one).
int lastHttpCode = 0;  // for the serial log: HTTP status, or a negative HTTPClient error
bool runQuery(const QueryDef& q, Telemetry& local, uint32_t now) {
    // Deliberately HTTP-only: certificate checks are never silently disabled.
    String base(Config::prometheusUrl);
    if (!base.startsWith("http://") || WiFi.status() != WL_CONNECTED) return false;
    WiFiClient client;
    HTTPClient http;
    http.setConnectTimeout(1500);
    http.setTimeout(3000);
    http.useHTTP10(true);
    if (!http.begin(client, base + "/api/v1/query?query=" + urlEncode(q.promql))) return false;
    bool ok = false;
    lastHttpCode = http.GET();
    if (lastHttpCode == HTTP_CODE_OK) {
        StaticJsonDocument<192> filter;
        filter["status"] = true;
        filter["data"]["resultType"] = true;
        filter["data"]["result"][0]["metric"]["instance"] = true;
        filter["data"]["result"][0]["value"] = true;
        DynamicJsonDocument doc(4096);
        if (!deserializeJson(doc, http.getStream(), DeserializationOption::Filter(filter)) &&
            doc["status"] == "success") {
            InstanceValue values[kMaxNodes + 4];
            size_t n = prometheusVector(doc, values, sizeof values / sizeof values[0]);
            for (size_t i = 0; i < n; ++i)
                for (int node = 0; node < kNodeCount; ++node)
                    if (!strcmp(values[i].instance, kNodes[node].instance)) {
                        Sample& s = local.nodes[node].m[q.metric];
                        s.value = values[i].value; s.received = now; s.valid = true;
                    }
            ok = true;
        }
    }
    http.end();
    return ok;
}

int16_t tcpConnectMs(const char* host, uint16_t port) {
    IPAddress ip;
    if (!ip.fromString(host)) return -1;
    WiFiClient client;
    uint32_t started = millis();
    if (!client.connect(ip, port, 1500)) return -1;
    int16_t ms = int16_t(millis() - started);
    client.stop();
    return ms;
}

void publish(const Telemetry& local) {
    portENTER_CRITICAL(&telemetryMux);
    shared = local;
    portEXIT_CRITICAL(&telemetryMux);
}

void telemetryTask(void*) {
    Telemetry local;
    uint32_t nextProm = 0, nextNet = 0;
    for (;;) {
        uint32_t now = millis();
        bool wifiUp = WiFi.status() == WL_CONNECTED;
        static bool wasUp = false;
        if (wifiUp && !wasUp)
            Serial.printf("WIFI up: ip=%s gw=%s mask=%s dns=%s rssi=%d\n", WiFi.localIP().toString().c_str(),
                WiFi.gatewayIP().toString().c_str(), WiFi.subnetMask().toString().c_str(), WiFi.dnsIP().toString().c_str(), WiFi.RSSI());
        wasUp = wifiUp;
        if (wifiUp && int32_t(now - nextNet) >= 0) {
            nextNet = now + Config::internetCheckMs;
            int16_t a = tcpConnectMs(Config::internetHostA, Config::internetPortA);
            int16_t b = tcpConnectMs(Config::internetHostB, Config::internetPortB);
            local.net.record(a, b, millis());
            publish(local);
            Serial.printf("NET  %s=%dms %s=%dms\n", Config::internetHostA, a, Config::internetHostB, b);
        }
        now = millis();
        if (!kDemo && wifiUp && int32_t(now - nextProm) >= 0) {
            nextProm = now + Config::pollMs;
            int okCount = 0;
            // Give up on the first failure: an unreachable server would otherwise stall every query.
            for (const QueryDef& q : kQueries) {
                if (!runQuery(q, local, millis())) break;
                ++okCount;
            }
            local.promOk = okCount > 0;
            if (local.promOk) local.promAt = millis();
            publish(local);
            Serial.printf("PROM %d/%d queries ok in %lu ms%s\n", okCount, int(sizeof kQueries / sizeof kQueries[0]), millis() - now, okCount ? "" : "");
            if (!okCount) Serial.printf("PROM failed: http=%d (%s)\n", lastHttpCode, HTTPClient::errorToString(lastHttpCode).c_str());
        }
        vTaskDelay(pdMS_TO_TICKS(100));
    }
}

// ---- demo data: lets the whole UI and alarm flow run without a network -----------------
void demoFill(Telemetry& t, uint32_t now) {
    static const float base[kMaxNodes][4] = {  // cpu, ram, disk, temp
        {12, 38, 41, 38}, {24, 61, 55, 46}, {18, 52, 33, 44}, {31, 70, 62, 52}, {47, 77, 71, 58}, {0, 0, 0, 0}, {0, 0, 0, 0}};
    float s = now / 1000.0f;
    for (int i = 0; i < kNodeCount; ++i) {
        auto put = [&](Metric m, float v) { Sample& sm = t.nodes[i].m[m]; sm.value = v; sm.received = now; sm.valid = true; };
        put(MetricUp, 1);
        if (!kNodes[i].hostMetrics) continue;
        put(MetricCpu, fminf(99, base[i][0] + 10 * sinf(s / (5.0f + i)) + 6 * sinf(s / 1.7f + i)));
        put(MetricRam, base[i][1] + 3 * sinf(s / 31 + i));
        put(MetricDisk, base[i][2] + s / 4000);
        float temp = base[i][3] + 3 * sinf(s / 13 + i);
        // Atlas overheats for 18 s out of every 75 s: two alerts, then the third is muted.
        if (i == 3 && fmodf(s, 75) > 22 && fmodf(s, 75) < 40) temp = 88;
        put(MetricTemp, temp);
        put(MetricUptime, 86400.0f * (i + 3) + s);
        put(MetricIo, i == 4 ? 80000 + 40000 * sinf(s) : 4000);
    }
    t.promOk = true;
    t.promAt = now;
}

// ---- state -------------------------------------------------------------------------------
AlarmBook alarms;
int page = 0;
bool alertHidden = false;
uint32_t bootAt = 0, lastEval = 0, holdStart = 0;
bool holding = false;
Telemetry demoNet;  // synthetic uplink for demo mode without Wi-Fi

// ---- sound ---------------------------------------------------------------------------------
// Played from its own task: the splash redraw blocks the main loop for tens of ms, which
// would swallow 10 ms relay clicks and flatten the pitch glides.
const Tone* playing = nullptr;
size_t playingCount = 0;
uint32_t playingSince = 0;
bool playingBuzz = false;
portMUX_TYPE soundMux = portMUX_INITIALIZER_UNLOCKED;
void play(const Tone* tones, size_t count, uint32_t now, bool buzz = false) {
    if (!Config::soundEnabled) return;
    portENTER_CRITICAL(&soundMux);
    playing = tones; playingCount = count; playingSince = now; playingBuzz = buzz;
    portEXIT_CRITICAL(&soundMux);
    Serial.printf("SOUND %u parts, %lu ms%s\n", unsigned(count), (unsigned long)melodyLength(tones, count), buzz ? " (buzz)" : "");
}

// Buzz mode: the piezo is much louder at its ~4 kHz resonance than at the melody's low pitches, so
// run a fixed 4 kHz carrier and gate it on/off at the melody pitch with a high-resolution timer.
// The ear hears the gate rate (a machine-like buzz at the melody's pitch) at the piezo's loudness.
constexpr unsigned kBuzzCarrierHz = 4000;
volatile uint32_t gateDuty = 0;
volatile bool gateOn = false;
esp_timer_handle_t gateTimer = nullptr;
void gateTick(void*) {
    gateOn = !gateOn;
    ledcWrite(0, gateOn ? gateDuty : 0);
}

void soundTask(void*) {
    const esp_timer_create_args_t args = {gateTick, nullptr, ESP_TIMER_TASK, "gate", true};
    esp_timer_create(&args, &gateTimer);
    unsigned prevHz = UINT32_MAX, prevDuty = UINT32_MAX;
    bool wasBuzz = false;
    for (;;) {
        const Tone* tones; size_t count; uint32_t since; bool buzz;
        portENTER_CRITICAL(&soundMux);
        tones = playing; count = playingCount; since = playingSince; buzz = playingBuzz && playing;
        portEXIT_CRITICAL(&soundMux);
        ToneOut out{0, 0};
        if (tones) {
            uint32_t t = millis() - since;
            if (t >= melodyLength(tones, count)) {
                portENTER_CRITICAL(&soundMux);
                if (playing == tones && playingSince == since) playing = nullptr;
                portEXIT_CRITICAL(&soundMux);
            } else out = toneAt(tones, count, t);
        }
        if (buzz != wasBuzz) {   // entering or leaving buzz mode: stop the gate, start clean
            gateDuty = 0;
            esp_timer_stop(gateTimer);
            ledcWrite(0, 0);
            if (buzz) ledcChangeFrequency(0, kBuzzCarrierHz, 10);
            wasBuzz = buzz; prevHz = UINT32_MAX; prevDuty = UINT32_MAX;
        }
        if (buzz) {
            gateDuty = out.hz ? out.duty * 4 : 0;
            if (out.hz != prevHz) {
                esp_timer_stop(gateTimer);
                if (out.hz) { gateOn = false; esp_timer_start_periodic(gateTimer, 500000 / out.hz); }
                else ledcWrite(0, 0);
                prevHz = out.hz;
            }
        } else {
            // ledcWriteTone() forces 10-bit resolution and 50% duty on every call, so drive the
            // timer ourselves: fixed 10-bit duty, scaled from the melody's 0..128 volume (x4).
            if (out.hz != prevHz) {
                if (out.hz) ledcChangeFrequency(0, out.hz, 10);
                prevHz = out.hz; prevDuty = UINT32_MAX;
            }
            unsigned duty = out.hz ? out.duty * 4 : 0;
            if (duty != prevDuty) { ledcWrite(0, duty); prevDuty = duty; }
        }
        vTaskDelay(1);
    }
}

// ---- alarms ----------------------------------------------------------------------------------
uint32_t alertSoundAt = 0;   // when the alert two-tone last started
uint8_t alertPlays = 0;      // a new alert plays twice in total, kAlertRepeatMs apart
constexpr uint32_t kAlertRepeatMs = 3000;
void evaluateAlarms(const Telemetry& t, uint32_t now) {
    using namespace Config;
    bool wifiCfg = wifiSsid[0] != '\0', wifiUp = WiFi.status() == WL_CONNECTED;
    bool grace = uint32_t(now - bootAt) > 25000;
    bool promFresh = t.promOk && uint32_t(now - t.promAt) < staleMs;
    alarms.observeFlag(kGlobalSlot, AlarmWifi, wifiCfg && grace, !wifiUp, 3);
    alarms.observeFlag(kGlobalSlot, AlarmTelemetry, !kDemo && wifiUp && grace, !promFresh, 3);
    alarms.observeFlag(kGlobalSlot, AlarmInternet, wifiUp && t.net.checked, !t.net.online(), internetDebounce);
    for (int i = 0; i < kNodeCount; ++i) {
        const NodeData& d = t.nodes[i];
        auto fresh = [&](Metric m) { return sampleFresh(d.m[m], now, staleMs); };
        bool upKnown = promFresh && fresh(MetricUp);
        bool isUp = upKnown && d.m[MetricUp].value >= 0.5f;
        alarms.observeFlag(i, AlarmDown, upKnown, upKnown && !isUp, downDebounce);
        if (!kNodes[i].hostMetrics) continue;
        auto level = [&](AlarmKind k, Metric m, float warn, float reset, uint8_t deb) {
            alarms.observe(i, k, isUp && fresh(m), d.m[m].value, warn, reset, deb);
        };
        level(AlarmTemp, MetricTemp, tempWarn, tempReset, tempDebounce);
        level(AlarmCpu, MetricCpu, cpuWarn, cpuReset, loadDebounce);
        level(AlarmRam, MetricRam, ramWarn, ramReset, loadDebounce);
        level(AlarmDisk, MetricDisk, diskWarn, diskReset, loadDebounce);
    }
    if (alarms.consumeNewAlert()) {
        alertHidden = false;
        play(kAlertMelody, kAlertNotes, now);
        alertSoundAt = now;
        alertPlays = 1;
        int slot; AlarmKind kind;
        if (alarms.latestUnacked(slot, kind))
            Serial.printf("ALERT %s %s value=%.1f limit=%.1f\n",
                slot == kGlobalSlot ? "network" : kNodes[slot].instance, alarmName(kind),
                alarms.s[slot][kind].value, alarms.s[slot][kind].limit);
    }
}

// ---- LEDs ----------------------------------------------------------------------------------------
// LED on/off steps are audible as ticking on the piezo wires, so the LEDs are driven like
// old incandescent panel lamps: the filament heats quickly (kHeatMs) and cools slowly (kCoolMs,
// exponential), and brightness goes through a gamma curve so the glow lingers. Output is 25 kHz
// hardware PWM (inaudible) on LEDC channels 2..7 (timers 1..3; the piezo owns timer 0). They
// also hold their target while a sound plays.
constexpr uint8_t kLedChannel0 = 2, kLedMax = 200;
constexpr unsigned kLedPwmHz = 25000, kLedTickMs = 2;
constexpr float kHeatMs = 45.0f, kCoolMs = 130.0f, kLedGamma = 2.0f;
constexpr size_t kLedCount = sizeof(Pins::leds);
uint8_t ledTarget[kLedCount];     // 0 = off, 1 = on
float ledHeat[kLedCount];         // filament temperature 0..1
void setLed(uint8_t pin, bool on) {
    if (playing) return;
    for (size_t i = 0; i < kLedCount; ++i)
        if (Pins::leds[i] == pin) ledTarget[i] = on ? 1 : 0;
}
void ledTick(uint32_t now) {
    static uint32_t last = 0;
    if (!elapsed(now, last, kLedTickMs)) return;
    last = now;
    for (size_t i = 0; i < kLedCount; ++i) {
        float target = ledTarget[i], h = ledHeat[i];
        if (h == target) continue;
        h += (target - h) * kLedTickMs / (target > h ? kHeatMs : kCoolMs);
        if (fabsf(target - h) < 0.004f) h = target;
        ledHeat[i] = h;
        ledcWrite(kLedChannel0 + i, uint32_t(kLedMax * powf(h, kLedGamma) + 0.5f));
    }
}

void updateLeds(const Telemetry& t, uint32_t now, bool splash, uint32_t splashT) {
    ledTick(now);
    if (splash) {  // lamp chase while the logo fades
        int lit = (splashT / 260) % 8;
        for (size_t i = 0; i < sizeof(Pins::leds); ++i) setLed(Pins::leds[i], int(i) == lit);
        return;
    }
    bool wifiUp = WiFi.status() == WL_CONNECTED;
    bool wifiCfg = Config::wifiSsid[0] != '\0';
    bool blinkFast = (now / 150) % 2, blinkSlow = (now / 500) % 2, blinkWarn = (now / 350) % 2;
    // LINK: solid = Wi-Fi and internet; slow blink = Wi-Fi up but internet unreachable.
    bool link = false;
    if (kDemo && !wifiCfg) link = true;
    else if (wifiUp) link = t.net.checked ? (t.net.online() ? true : blinkSlow) : blinkSlow;
    // I/O: fast flicker while any node is moving data on its disks.
    bool io = false;
    for (int i = 0; i < kNodeCount; ++i)
        if (sampleFresh(t.nodes[i].m[MetricIo], now, Config::staleMs) &&
            t.nodes[i].m[MetricIo].value > Config::ioActivityBytesPerSec) io = true;
    bool warn = alarms.unackedCount() > 0;
    setLed(Pins::power, true);
    setLed(Pins::io, io && blinkFast);
    setLed(Pins::link, link);
    setLed(Pins::fan, false);   // reserved: no fan telemetry in this build
    setLed(Pins::warn, warn && blinkWarn);
    setLed(Pins::temp, alarms.unackedKind(AlarmTemp) ? blinkWarn : alarms.steadyKind(AlarmTemp));
}

// Every SPI burst couples into the piezo wires as one tick, so send as little as possible:
// only the changed rectangle of each run of changed rows, and idle (non-urgent) updates at
// most every kIdlePushMs. A static page puts nothing on the bus.
constexpr uint32_t kIdlePushMs = 600;
void pushCanvas(uint32_t nowMs, bool urgent) {
    static uint16_t* shadow = nullptr;
    static bool primed = false;
    static uint32_t lastPush = 0;
    if (primed && !urgent && !elapsed(nowMs, lastPush, kIdlePushMs)) return;
    const uint16_t* cur = canvas.getBuffer();
    const int W = Ui::W, H = Ui::H;
    if (!shadow) shadow = static_cast<uint16_t*>(malloc(sizeof(uint16_t) * W * H));
    if (!shadow) { tft.drawRGBBitmap(0, 0, const_cast<uint16_t*>(cur), W, H); return; }
    auto rowDiffers = [&](int y) { return !primed || memcmp(cur + y * W, shadow + y * W, sizeof(uint16_t) * W) != 0; };
    int y = 0;
    bool sent = false;
    while (y < H) {
        if (!rowDiffers(y)) { ++y; continue; }
        int y0 = y;
        int x0 = W, x1 = -1;
        for (; y < H && rowDiffers(y); ++y) {
            for (int x = 0; x < W; ++x)
                if (!primed || cur[y * W + x] != shadow[y * W + x]) { if (x < x0) x0 = x; if (x > x1) x1 = x; }
        }
        tft.startWrite();
        tft.setAddrWindow(x0, y0, x1 - x0 + 1, y - y0);
        for (int r = y0; r < y; ++r) tft.writePixels(const_cast<uint16_t*>(cur) + r * W + x0, x1 - x0 + 1);
        tft.endWrite();
        sent = true;
    }
    if (sent || !primed) { memcpy(shadow, cur, sizeof(uint16_t) * W * H); primed = true; lastPush = nowMs; }
}

// ---- screen --------------------------------------------------------------------------------------
const char* alertWho(int slot) { return slot == kGlobalSlot ? "Network" : kNodes[slot].title; }

void render(const Telemetry& t, uint32_t now, bool urgent) {
    Ui::Ctx ctx{now, Config::staleMs, kDemo};
    int slot; AlarmKind kind;
    bool pending = alarms.latestUnacked(slot, kind);
    if (pending && !alertHidden) {
        Ui::AlertView v{alertWho(slot), kind, alarms.s[slot][kind], alarms.unackedCount(),
                        holding ? float(now - holdStart) / Config::holdMs : 0.0f};
        Ui::drawAlert(canvas, v);
    } else {
        if (page < kNodeCount) Ui::drawNode(canvas, page, t.nodes[page], ctx, alarms);
        else {
            Ui::NetView nv{&t.net, WiFi.status() == WL_CONNECTED, Config::wifiSsid[0] != '\0', WiFi.RSSI(), nullptr, Config::wifiSsid};
            String ip = WiFi.localIP().toString();
            nv.ip = ip.c_str();
            Ui::drawInternet(canvas, nv, ctx, alarms);
        }
        if (pending) Ui::drawBanner(canvas, alertWho(slot), kind, alarms.s[slot][kind], alarms.unackedCount(), now);
    }
    pushCanvas(now, urgent);
}

void setup() {
    Serial.begin(115200);
    for (size_t i = 0; i < kLedCount; ++i) {
        ledcSetup(kLedChannel0 + i, kLedPwmHz, 8);
        ledcAttachPin(Pins::leds[i], kLedChannel0 + i);
        ledcWrite(kLedChannel0 + i, 0);
    }
    pinMode(Pins::encoderClk, INPUT);
    pinMode(Pins::encoderDt, INPUT);
    pinMode(Pins::encoderSw, INPUT_PULLUP);
    clkEncoder.reset(digitalRead(Pins::encoderClk));
    attachInterrupt(digitalPinToInterrupt(Pins::encoderClk), encoderChanged, CHANGE);
    alarms.maxAlerts = Config::maxAlertsPerAlarm;
    SPI.begin(Pins::tftSck, -1, Pins::tftMosi, Pins::tftCs);
    // SPI.begin() with MISO = -1 claims the default MISO pin, GPIO19, which is the piezo.
    // Attach the piezo after it so the LEDC output wins the pin.
    ledcSetup(0, 1000, 10);
    ledcAttachPin(Pins::piezo, 0);
    ledcWrite(0, 0);
    gpio_set_drive_capability(GPIO_NUM_19, GPIO_DRIVE_CAP_3);
    tft.initR(Config::displayTab);
    tft.setSPISpeed(8000000);   // gentler edges than the driver's 32 MHz default
    tft.setRotation(Config::displayRotation);
    // Clear the whole 132x162 RAM (not just the 128x160 window) so the strip the window does not
    // cover is black instead of power-on noise, then move the window to Config's offset.
    tft.setColRowStart(0, 0);
    tft.setRotation(Config::displayRotation);
    tft.startWrite();
    tft.setAddrWindow(0, 0, 132, 162);
    tft.writeColor(0, 132UL * 162UL);
    tft.endWrite();
    tft.setColRowStart(Config::displayColStart, Config::displayRowStart);
    tft.setRotation(Config::displayRotation);
    if (!canvas.getBuffer()) {
        Serial.println("Display buffer allocation failed");
        ledcWrite(kLedChannel0 + 4, kLedMax);  // warn
        for (;;) delay(1000);
    }
    canvas.cp437(true);
    WiFi.persistent(false);
    if (Config::wifiSsid[0]) {
        WiFi.mode(WIFI_STA);
        WiFi.setAutoReconnect(true);
        WiFi.begin(Config::wifiSsid, Config::wifiPassword);
    } else WiFi.mode(WIFI_OFF);
    xTaskCreate(soundTask, "sound", 3072, nullptr, 2, nullptr);
    workerFailed = xTaskCreate(telemetryTask, "telemetry", 10240, nullptr, 1, nullptr) != pdPASS;
    bootAt = millis();
    Serial.printf("RelayLink ESP32 ready (%s)\n", kDemo ? "DEMO data" : Config::prometheusUrl);
}

void loop() {
    uint32_t now = millis();
    uint32_t sinceBoot = now - bootAt;
    portENTER_CRITICAL(&encoderMux);
    int rotation = pendingRotation;
    pendingRotation = 0;
    portEXIT_CRITICAL(&encoderMux);
    if (Config::encoderReverse) rotation = -rotation;

    static bool melodyStarted = false;
    if (!melodyStarted && sinceBoot > 300) { melodyStarted = true; play(kStartupMelody, kStartupNotes, now, true); }

    bool splash = sinceBoot < Ui::kSplashMs;
    static uint32_t lastFrame = 0;
    if (splash) {
        updateLeds(Telemetry(), now, true, sinceBoot);
        if (elapsed(now, lastFrame, 33)) {
            lastFrame = now;
            Ui::drawSplash(canvas, sinceBoot);
            pushCanvas(now, true);
        }
        delay(1);
        return;
    }

    static Telemetry data;
    portENTER_CRITICAL(&telemetryMux);
    data = shared;
    portEXIT_CRITICAL(&telemetryMux);
    if (kDemo) demoFill(data, now);
    if (kDemo && !Config::wifiSsid[0]) {  // synthetic uplink when there is no Wi-Fi at all
        static uint32_t last = 0;
        if (elapsed(now, last, Config::internetCheckMs) || !demoNet.net.checked) {
            last = now;
            demoNet.net.record(14 + (now / 1000) % 9, 21 + (now / 1000) % 13, now);
        }
        data.net = demoNet.net;
    }

    if (elapsed(now, lastEval, Config::pollMs) && sinceBoot > Ui::kSplashMs + 2000) {
        lastEval = now;
        evaluateAlarms(data, now);
    }

    // Input. Rotating or clicking dismisses the popup; holding clears alarms.
    bool pressed = digitalRead(Pins::encoderSw) == LOW;
    if (pressed && !holding) { holding = true; holdStart = now; }
    if (!pressed) holding = false;
    Button::Event event = button.update(pressed, now);
    bool pending = alarms.unackedCount() > 0;
    bool changed = false;
    if (rotation) {
        page = ((page + (rotation > 0 ? 1 : -1)) % kPageCount + kPageCount) % kPageCount;
        if (pending) alertHidden = true;
        changed = true;
    }
    if (event == Button::Click && pending && !alertHidden) { alertHidden = true; changed = true; }
    if (event == Button::Hold) {
        if (pending) {
            int cleared = alarms.acknowledgeAll();
            Serial.printf("ACK  cleared %d alert(s)\n", cleared);
            play(kClearMelody, kClearNotes, now);
        } else if (page < kNodeCount) {
            AlarmKind k; uint8_t n;
            if (alarms.mutedNote(page, k, n)) { alarms.clearMuted(page); play(kClearMelody, kClearNotes, now); }
        }
        changed = true;
    }

    // A new full alert plays the two-tone twice (muted alerts never set unacked).
    if (alertPlays == 1 && alarms.unackedCount() > 0 && !playing && elapsed(now, alertSoundAt, kAlertRepeatMs)) {
        alertSoundAt = now;
        alertPlays = 2;
        play(kAlertMelody, kAlertNotes, now);
    }
    updateLeds(data, now, false, 0);
    if (changed || elapsed(now, lastFrame, holding ? 50 : 150)) {
        lastFrame = now;
        render(data, now, changed);
    }
    static uint32_t lastReconnect = 0;
    if (Config::wifiSsid[0] && WiFi.status() != WL_CONNECTED && elapsed(now, lastReconnect, 15000)) {
        lastReconnect = now;
        WiFi.reconnect();
    }
    delay(1);
}
