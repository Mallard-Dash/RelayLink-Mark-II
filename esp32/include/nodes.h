#pragma once
// Rack nodes, in page order. `instance` must match the Prometheus "instance" label.
// hostMetrics=false: the target is not a node_exporter, so only up/down is shown.
struct NodeInfo { const char* instance; const char* title; const char* role; bool hostMetrics; };
constexpr NodeInfo kNodes[] = {
    {"loki", "Loki", "INFRASTRUCTURE", true},
    {"oden", "Oden", "PROXMOX", true},
    {"aurora", "Aurora", "PROXMOX", true},
    {"atlas", "Atlas", "PROXMOX", true},
    {"bifrost", "Bifrost", "PROXMOX", true},
};
constexpr int kNodeCount = sizeof(kNodes) / sizeof(kNodes[0]);
constexpr int kMaxNodes = 7;
static_assert(kNodeCount <= kMaxNodes, "raise kMaxNodes");
constexpr int kInternetPage = kNodeCount;      // pages: nodes..., then Internet
constexpr int kPageCount = kNodeCount + 1;
