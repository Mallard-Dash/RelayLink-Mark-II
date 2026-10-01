#pragma once
#include <stdint.h>

// Unsigned elapsed times also work across the millis() rollover.
inline bool elapsed(uint32_t now, uint32_t since, uint32_t duration) {
    return uint32_t(now - since) >= duration;
}

class Encoder {
    uint8_t previous;
    int accumulated = 0;
    int transitions;
public:
    explicit Encoder(uint8_t initial, int perDetent = 4)
        : previous(initial), transitions(perDetent) {}
    int update(uint8_t state) {
        static constexpr int8_t directions[] = {
            0, -1, 1, 0, 1, 0, 0, -1, -1, 0, 0, 1, 0, 1, -1, 0
        };
        if ((state ^ previous) == 3) accumulated = 0;
        else accumulated += directions[(previous << 2) | state];
        previous = state;
        if (accumulated >= transitions) { accumulated = 0; return 1; }
        if (accumulated <= -transitions) { accumulated = 0; return -1; }
        return 0;
    }
};

// One detent per falling CLK edge, direction from DT. Edges closer together than
// the lockout are contact bounce. Interrupt-safe: no floating point or allocation.
class ClkEncoder {
    uint8_t lastClk = 1;
    uint32_t lastEdgeUs = 0;
    uint32_t lockoutUs;
public:
    explicit ClkEncoder(uint32_t lockout = 3000) : lockoutUs(lockout) {}
    void reset(uint8_t clk) { lastClk = clk; }
    int update(uint8_t clk, uint8_t dt, uint32_t nowUs) {
        if (clk == lastClk) return 0;
        lastClk = clk;
        if (uint32_t(nowUs - lastEdgeUs) < lockoutUs) return 0;
        lastEdgeUs = nowUs;
        return clk == 0 ? (dt ? 1 : -1) : 0;
    }
};

class Button {
    bool raw = false, stable = false, held = false;
    uint32_t changedAt = 0, pressedAt = 0, holdMs;
public:
    explicit Button(uint32_t holdDuration = 3000) : holdMs(holdDuration) {}
    enum Event { None, Click, Hold };
    Event update(bool pressed, uint32_t now) {
        if (pressed != raw) { raw = pressed; changedAt = now; }
        if (raw != stable && elapsed(now, changedAt, 60)) {
            stable = raw;
            if (stable) { pressedAt = now; held = false; }
            else if (!held) return Click;
        }
        if (stable && raw && !held && elapsed(now, pressedAt, holdMs)) {
            held = true;
            return Hold;
        }
        return None;
    }
};
