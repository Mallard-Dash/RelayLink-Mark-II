#include <cassert>
#include <cstring>
#include "telemetry.h"

int main() {
    DynamicJsonDocument doc(4096);
    InstanceValue out[8];
    assert(!deserializeJson(doc, R"({"status":"success","data":{"resultType":"vector","result":[
        {"metric":{"instance":"loki"},"value":[1,"36.5"]},
        {"metric":{"instance":"aurora-lxc"},"value":[1,"0"]}]}})"));
    assert(prometheusVector(doc, out, 8) == 2);
    assert(!strcmp(out[0].instance, "loki") && out[0].value == 36.5f);
    assert(!strcmp(out[1].instance, "aurora-lxc") && out[1].value == 0);

    // The output buffer limit is respected.
    assert(prometheusVector(doc, out, 1) == 1 && !strcmp(out[0].instance, "loki"));

    // Malformed entries are skipped without discarding the good ones.
    assert(!deserializeJson(doc, R"({"status":"success","data":{"resultType":"vector","result":[
        {"metric":{},"value":[1,"5"]},
        {"metric":{"instance":"a"},"value":[1,"NaN"]},
        {"metric":{"instance":"b"},"value":[1,"+Inf"]},
        {"metric":{"instance":"c"},"value":[1,"7junk"]},
        {"metric":{"instance":"d"},"value":[1]},
        {"metric":{"instance":"e"},"value":[1,""]},
        {"metric":{"instance":"ok"},"value":[1,"12"]}]}})"));
    assert(prometheusVector(doc, out, 8) == 1 && !strcmp(out[0].instance, "ok") && out[0].value == 12);

    // Long instance names are truncated, never overflowed.
    assert(!deserializeJson(doc, R"({"status":"success","data":{"resultType":"vector","result":[
        {"metric":{"instance":"abcdefghijklmnopqrstuvwxyz0123456789"},"value":[1,"1"]}]}})"));
    assert(prometheusVector(doc, out, 8) == 1 && strlen(out[0].instance) == sizeof(out[0].instance) - 1);

    // Errors and non-vector results yield nothing.
    const char* bad[] = {
        R"({"status":"error"})",
        R"({"status":"success","data":{"resultType":"scalar","result":[1,"5"]}})",
        R"({"status":"success","data":{"resultType":"vector","result":[]}})",
        R"({})"
    };
    for (const char* response : bad) {
        assert(!deserializeJson(doc, response));
        assert(prometheusVector(doc, out, 8) == 0);
    }
}
