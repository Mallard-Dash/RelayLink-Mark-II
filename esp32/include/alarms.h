#pragma once
#include <stdint.h>

enum AlarmKind : uint8_t {
    AlarmDown, AlarmTemp, AlarmCpu, AlarmRam, AlarmDisk,
    AlarmInternet, AlarmWifi, AlarmTelemetry, AlarmKindCount
};
constexpr int kAlarmSlots = 8;
constexpr int kGlobalSlot = kAlarmSlots - 1;  // Internet / Wi-Fi / telemetry alarms

struct AlarmState {
    bool active = false, unacked = false;
    uint8_t streak = 0, onsets = 0;
    uint32_t seq = 0;
    float value = 0, limit = 0;
};

// Alarm bookkeeping for the whole panel. Each (slot, kind) pair becomes active after
// `debounce` consecutive bad observations and clears on the first good one. The first
// `maxAlerts` activations raise a full alert (popup, sound, blinking LEDs); later ones
// are muted and only counted, so a flapping fault cannot spam the user.
class AlarmBook {
    uint32_t counter = 0;
    bool fresh = false;
    void step(AlarmState& a, bool bad, uint8_t debounce) {
        if (!bad) {
            a.streak = 0;
            if (a.active) { a.active = false; a.unacked = false; }
            return;
        }
        if (a.active) return;
        if (++a.streak < debounce) return;
        a.active = true;
        if (a.onsets < 255) ++a.onsets;
        if (a.onsets <= maxAlerts) { a.unacked = true; a.seq = ++counter; fresh = true; }
    }
public:
    AlarmState s[kAlarmSlots][AlarmKindCount];
    uint8_t maxAlerts = 2;

    // Level alarm with hysteresis. Invalid data leaves the alarm as it was.
    void observe(int slot, AlarmKind kind, bool valid, float value, float warn, float reset, uint8_t debounce) {
        AlarmState& a = s[slot][kind];
        if (!valid) { a.streak = 0; return; }
        a.value = value; a.limit = warn;
        step(a, a.active ? value > reset : value >= warn, debounce);
    }
    void observeFlag(int slot, AlarmKind kind, bool valid, bool bad, uint8_t debounce) {
        AlarmState& a = s[slot][kind];
        if (!valid) { a.streak = 0; return; }
        step(a, bad, debounce);
    }
    bool muted(int slot, AlarmKind kind) const { return s[slot][kind].onsets > maxAlerts; }
    bool consumeNewAlert() { bool v = fresh; fresh = false; return v; }

    int unackedCount() const {
        int n = 0;
        for (auto& row : s) for (auto& a : row) n += a.unacked;
        return n;
    }
    bool unackedKind(AlarmKind kind) const {
        for (auto& row : s) if (row[kind].unacked) return true;
        return false;
    }
    // Active, not muted, and already acknowledged: shown steady instead of blinking.
    bool steadyKind(AlarmKind kind) const {
        for (auto& row : s) {
            const AlarmState& a = row[kind];
            if (a.active && !a.unacked && a.onsets <= maxAlerts) return true;
        }
        return false;
    }
    bool latestUnacked(int& slot, AlarmKind& kind) const {
        uint32_t best = 0;
        bool found = false;
        for (int i = 0; i < kAlarmSlots; ++i)
            for (int k = 0; k < AlarmKindCount; ++k) {
                const AlarmState& a = s[i][k];
                if (a.unacked && (!found || a.seq > best)) { best = a.seq; slot = i; kind = AlarmKind(k); found = true; }
            }
        return found;
    }
    int acknowledgeAll() {
        int n = 0;
        for (auto& row : s) for (auto& a : row) if (a.unacked) { a.unacked = false; ++n; }
        return n;
    }
    // First muted alarm of a slot, for the small note on its page.
    bool mutedNote(int slot, AlarmKind& kind, uint8_t& count) const {
        for (int k = 0; k < AlarmKindCount; ++k)
            if (s[slot][k].onsets > maxAlerts) { kind = AlarmKind(k); count = s[slot][k].onsets; return true; }
        return false;
    }
    void clearMuted(int slot) {
        for (auto& a : s[slot]) if (a.onsets > maxAlerts) a.onsets = 0;
    }
};

inline const char* alarmName(AlarmKind kind) {
    static const char* const names[] = {"DOWN", "TEMP", "CPU", "RAM", "DISK", "INTERNET", "WI-FI", "TELEMETRY"};
    return names[kind];
}
