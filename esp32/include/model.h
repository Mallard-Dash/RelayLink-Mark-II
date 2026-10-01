#pragma once
#include <stdint.h>
#include "nodes.h"

struct Sample { float value = 0; uint32_t received = 0; bool valid = false; };
inline bool sampleFresh(const Sample& s, uint32_t now, uint32_t staleMs) {
    return s.valid && uint32_t(now - s.received) < staleMs;
}
enum Metric : uint8_t { MetricUp, MetricCpu, MetricRam, MetricDisk, MetricTemp, MetricUptime, MetricIo, MetricCount };
struct NodeData { Sample m[MetricCount]; };

constexpr int kLossWindow = 20;
struct InternetData {
    int16_t msA = -1, msB = -1;      // TCP connect time, -1 = failed
    bool checked = false;
    uint32_t checkedAt = 0;
    uint8_t ring[kLossWindow] = {};  // 1 = failed check (per target)
    uint8_t ringFill = 0, ringPos = 0;
    bool online() const { return checked && (msA >= 0 || msB >= 0); }
    void record(int16_t a, int16_t b, uint32_t now) {
        msA = a; msB = b; checked = true; checkedAt = now;
        ring[ringPos] = (a < 0) + (b < 0);
        ringPos = (ringPos + 1) % (kLossWindow / 2);
        if (ringFill < kLossWindow / 2) ++ringFill;
    }
    // Percent of failed target checks over the recent window.
    float lossPercent() const {
        if (!ringFill) return 0;
        int failed = 0;
        for (int i = 0; i < ringFill; ++i) failed += ring[i];
        return 100.0f * failed / (2 * ringFill);
    }
};
struct Telemetry {
    NodeData nodes[kMaxNodes];
    InternetData net;
    bool promOk = false;        // last Prometheus poll reached the server
    uint32_t promAt = 0;
    bool busy = false;
};
