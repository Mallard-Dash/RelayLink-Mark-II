#pragma once
#include <ArduinoJson.h>
#include <cmath>
#include <cstdlib>
#include <cstring>

// One sample of a Prometheus instant vector, keyed by its "instance" label.
struct InstanceValue { char instance[24]; float value; };

// Parses a Prometheus query response of type "vector". Entries without an instance
// label or with a non-finite / malformed value are skipped. Returns how many were stored.
inline size_t prometheusVector(const JsonDocument& doc, InstanceValue* out, size_t max) {
    if (doc["status"] != "success" || doc["data"]["resultType"] != "vector") return 0;
    size_t count = 0;
    for (JsonVariantConst item : doc["data"]["result"].as<JsonArrayConst>()) {
        if (count >= max) break;
        const char* instance = item["metric"]["instance"];
        JsonVariantConst value = item["value"][1];
        if (!instance || !value.is<const char*>()) continue;
        const char* raw = value.as<const char*>();
        char* end;
        float number = strtof(raw, &end);
        if (end == raw || *end != '\0' || !std::isfinite(number)) continue;
        strncpy(out[count].instance, instance, sizeof(out[count].instance) - 1);
        out[count].instance[sizeof(out[count].instance) - 1] = '\0';
        out[count].value = number;
        ++count;
    }
    return count;
}
