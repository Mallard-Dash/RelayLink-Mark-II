"use strict";

const byId = (id) => document.getElementById(id);
const settingsDialog = byId("settings-dialog");
const notice = byId("notice");
const toast = byId("toast");
let configured = false;
let statusBusy = false;
let checksBusy = false;
let toastTimer = null;

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  let payload = {};
  try { payload = await response.json(); } catch { payload = {}; }
  if (!response.ok) throw new Error(payload.error || "HTTP " + response.status);
  return payload;
}

function showToast(message, isError = false) {
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.add("hidden"), 4200);
}

function setConnection(online, label) {
  const pill = byId("connection-pill");
  pill.classList.toggle("online", online);
  pill.classList.toggle("offline", !online);
  byId("connection-label").textContent = label;
}

function setNotice(message = "") {
  notice.textContent = message;
  notice.classList.toggle("hidden", !message);
}

function setMeter(name, value, maximum = 100) {
  const numeric = Number(value);
  const valid = Number.isFinite(numeric);
  byId(name + "-value").textContent = valid ? Math.round(numeric) : "--";
  const progress = valid ? Math.max(0, Math.min(100, numeric / maximum * 100)) : 0;
  byId(name + "-meter").style.setProperty("--value", progress);
}

function formatUptime(seconds) {
  if (!Number.isFinite(Number(seconds))) return "--";
  let remaining = Math.max(0, Math.floor(Number(seconds)));
  const days = Math.floor(remaining / 86400);
  remaining %= 86400;
  const hours = Math.floor(remaining / 3600);
  const minutes = Math.floor((remaining % 3600) / 60);
  return days > 0 ? days + " d " + hours + " h" : hours + " h " + minutes + " min";
}

function setService(prefix, online, detail, warning = false) {
  const badge = byId(prefix + "-state");
  badge.textContent = online ? "ONLINE" : warning ? "VARNING" : "OFFLINE";
  badge.className = "state-badge " + (online ? "ok" : warning ? "warning" : "error");
  byId(prefix + "-detail").textContent = detail || (online ? "Ansluten" : "Inte ansluten");
}

function renderLeds(leds, testActive) {
  for (const role of ["power", "io", "link", "warn"]) {
    const channels = leds && leds[role] ? leds[role].channels || [] : [];
    for (let channel = 0; channel < 2; channel += 1) {
      byId("led-" + role + "-" + channel).classList.toggle("active", Boolean(channels[channel]));
    }
  }
  document.querySelectorAll("[data-led-role], #test-all-leds").forEach((button) => {
    button.disabled = testActive;
  });
}

function renderStatus(status) {
  const health = status.health || {};
  const network = status.network || {};
  const panel = status.panel || {};
  const warnings = status.warnings || {};
  const device = status.device || {};

  setConnection(true, "Ansluten via SSH");
  setNotice("");
  setMeter("cpu", health.cpu_percent);
  setMeter("ram", health.ram_percent);
  setMeter("disk", health.disk_percent);
  setMeter("temp", health.temperature_c, 100);

  const internet = network.internet || {};
  setService("internet", Boolean(internet.online),
    internet.online ? internet.latency_ms + " ms" : internet.error || "Ingen kontakt");

  const tailscale = network.tailscale || {};
  setService("tailscale", Boolean(tailscale.online),
    tailscale.ip || (tailscale.checked ? "Offline" : "Kontrolleras"),
    tailscale.checked && !tailscale.online);

  const prometheus = network.prometheus || {};
  setService("prometheus", Boolean(prometheus.online),
    prometheus.error || (prometheus.checked ? "Ansluten" : "Kontrolleras"),
    prometheus.checked && !prometheus.online);

  const hostname = device.hostname || "RelayLink";
  byId("device-hostname").textContent = hostname;
  byId("sidebar-hostname").textContent = hostname;
  byId("device-uptime").textContent = formatUptime(device.uptime_seconds);
  byId("device-page").textContent = panel.page_name || "--";
  byId("warning-count").textContent = warnings.active ?? "--";
  byId("unacked-count").textContent = warnings.unacknowledged ?? "--";
  byId("last-update").textContent = "Uppdaterad " + new Date().toLocaleTimeString("sv-SE");

  const test = panel.hardware_test || {};
  byId("test-banner").classList.toggle("hidden", !test.active);
  byId("test-label").textContent = test.label || "";
  renderLeds(panel.leds, Boolean(test.active));
}

function clearLiveState(message) {
  setConnection(false, "Frånkopplad");
  setNotice(message);
}

async function refreshStatus() {
  if (!configured || statusBusy) return;
  statusBusy = true;
  try { renderStatus(await api("/api/device/status")); }
  catch (error) { clearLiveState(error.message); }
  finally { statusBusy = false; }
}

function checkElement(item) {
  const article = document.createElement("article");
  article.className = "check-item " + item.status;
  const symbol = document.createElement("span");
  symbol.className = "check-symbol";
  symbol.textContent = item.status === "ok" ? "✓" : item.status === "warning" ? "!" : "×";
  const text = document.createElement("div");
  const label = document.createElement("strong");
  label.textContent = item.label;
  const detail = document.createElement("small");
  detail.textContent = item.detail;
  text.append(label, detail);
  article.append(symbol, text);
  return article;
}

function renderChecks(result) {
  const summary = result.summary || {};
  byId("checks-ok").textContent = summary.ok ?? 0;
  byId("checks-warning").textContent = summary.warning ?? 0;
  byId("checks-error").textContent = summary.error ?? 0;
  byId("checks-list").replaceChildren(...(result.checks || []).map(checkElement));
}

async function refreshChecks(force = false) {
  if (!configured || checksBusy) return;
  checksBusy = true;
  const button = byId("run-checks");
  button.disabled = true;
  try {
    const path = force ? "/api/device/checks/run" : "/api/device/checks";
    renderChecks(await api(path, force ? { method: "POST", body: "{}" } : {}));
    if (force) showToast("Systemchecken är klar.");
  } catch (error) {
    if (force) showToast(error.message, true);
  } finally {
    checksBusy = false;
    button.disabled = false;
  }
}

async function loadSettings() {
  try {
    const settings = await api("/api/settings");
    configured = Boolean(settings.configured);
    byId("ssh-target").value = settings.ssh_target || "";
    byId("ssh-port").value = settings.ssh_port || 22;
    byId("identity-file").value = settings.identity_file || "";
    byId("sidebar-target").textContent = settings.ssh_target || "SSH-tunnel saknas";
    if (!configured) settingsDialog.showModal();
    else {
      await refreshStatus();
      await refreshChecks();
    }
  } catch (error) { showToast(error.message, true); }
}

byId("open-settings").addEventListener("click", () => settingsDialog.showModal());
byId("close-settings").addEventListener("click", () => settingsDialog.close());

byId("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const errorLabel = byId("settings-error");
  const saveButton = byId("save-settings");
  errorLabel.textContent = "";
  saveButton.disabled = true;
  saveButton.textContent = "Ansluter…";
  const payload = {
    ssh_target: byId("ssh-target").value,
    ssh_port: Number(byId("ssh-port").value),
    identity_file: byId("identity-file").value,
  };
  try {
    const result = await api("/api/settings", {
      method: "POST", body: JSON.stringify(payload),
    });
    configured = true;
    byId("sidebar-target").textContent = payload.ssh_target;
    if (result.device && result.device.hostname) {
      byId("sidebar-hostname").textContent = result.device.hostname;
    }
    settingsDialog.close();
    showToast("SSH-tunneln är ansluten.");
    await refreshStatus();
    await refreshChecks();
  } catch (error) {
    errorLabel.textContent = error.message;
  } finally {
    saveButton.disabled = false;
    saveButton.textContent = "Spara och anslut";
  }
});

document.querySelectorAll("[data-led-role]").forEach((button) => {
  button.addEventListener("click", async () => {
    try {
      await api("/api/device/led-test", {
        method: "POST",
        body: JSON.stringify({
          role: button.dataset.ledRole,
          channel: Number(button.dataset.ledChannel),
          duration: 1.2,
        }),
      });
      showToast(button.dataset.ledRole.toUpperCase() + " LED " +
        (Number(button.dataset.ledChannel) + 1) + " testas.");
      setTimeout(refreshStatus, 120);
    } catch (error) { showToast(error.message, true); }
  });
});

byId("test-all-leds").addEventListener("click", async () => {
  try {
    await api("/api/device/led-test", {
      method: "POST", body: JSON.stringify({ role: "all", duration: 0.45 }),
    });
    showToast("Alla åtta lampor testas i följd.");
    setTimeout(refreshStatus, 120);
  } catch (error) { showToast(error.message, true); }
});

document.querySelectorAll("[data-page]").forEach((button) => {
  button.addEventListener("click", async () => {
    try {
      await api("/api/device/page", {
        method: "POST", body: JSON.stringify({ page: button.dataset.page }),
      });
      showToast("Panelsidan " + button.textContent + " är vald.");
      setTimeout(refreshStatus, 100);
    } catch (error) { showToast(error.message, true); }
  });
});

byId("acknowledge").addEventListener("click", async () => {
  try {
    await api("/api/device/acknowledge", { method: "POST", body: "{}" });
    showToast("Aktiva varningar är kvitterade.");
    setTimeout(refreshStatus, 100);
  } catch (error) { showToast(error.message, true); }
});

byId("run-checks").addEventListener("click", () => refreshChecks(true));

document.querySelectorAll(".nav-link").forEach((link) => {
  link.addEventListener("click", () => {
    document.querySelectorAll(".nav-link").forEach((item) => item.classList.remove("active"));
    link.classList.add("active");
  });
});

loadSettings();
setInterval(refreshStatus, 3000);
setInterval(() => refreshChecks(false), 15000);
