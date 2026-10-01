"""PlatformIO pre-script: turn esp32/.env into a generated header of string macros.

Format: KEY=VALUE per line. Lines starting with # are comments; a # inside a
value is kept (passwords may contain it). Optional surrounding quotes are stripped.
The header lives in the build directory (gitignored), never in the source tree.
"""
import os
Import("env")

path = os.path.join(env["PROJECT_DIR"], ".env")
wanted = ("WIFI_SSID", "WIFI_PASSWORD", "PROMETHEUS_URL")
values = {}
if os.path.exists(path):
    for raw in open(path, encoding="utf-8"):
        line = raw.rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key in wanted:
            values[key] = value
else:
    print("load_env: no esp32/.env found, building in offline mode")


def c_string(text):
    out = []
    for ch in text:
        out.append("\\" + ch if ch in '\\"?' else ch)
    return '"' + "".join(out) + '"'


header = "#pragma once\n// Generated from esp32/.env by scripts/load_env.py. Do not commit.\n"
for key in wanted:
    header += "#define RELAYLINK_%s %s\n" % (key, c_string(values.get(key, "")))

outdir = os.path.join(env.subst("$BUILD_DIR"), "generated")
os.makedirs(outdir, exist_ok=True)
target = os.path.join(outdir, "relaylink_env.h")
if not os.path.exists(target) or open(target, encoding="utf-8").read() != header:
    with open(target, "w", encoding="utf-8") as f:
        f.write(header)
env.Append(CPPPATH=[outdir])
print("load_env: set %s (values hidden)" % (", ".join(k for k in wanted if values.get(k)) or "nothing"))
