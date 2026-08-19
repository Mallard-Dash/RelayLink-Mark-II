# RelayLink Mark-II V2

RelayLink är en 128x160-dashboard för ST7735R/M180-128160 på Raspberry Pi 4. Programmet skriver RGB565 direkt till Linux-framebuffer, övervakar Pi:n och racknoder via Prometheus och styr sex separata indikatorlampor.

Aktiv startfil är `rackpanel_v3_acknowledged_alerts.py`. Den delegerar till:

- `relaylink_panel.py`: display, menyer, rotary input och monitorer.
- `relaylink_core.py`: prioriterade varningar och central non-blocking LED-controller.
- `relaylink_display.py`: enda logiska 128x160-canvasen och TFT/HDMI-sänkarna.
- `relaylink_terminal.py`: riktig PTY, ANSI-rendering och hot-pluggable evdev-tangentbord.
- `relaylink_control_api.py`: lokalt autentiserat kontroll-API.

## Installation och uppgradering

    ./one_start_fix.sh

Skriptet installerar koden till `/opt/rackpanel`, skapar det oprivilegierade kontot `relaylink`, slår ihop lokal konfiguration, tar backup och återställer automatiskt vid installationsfel. Det växlar till `multi-user.target`, stänger av eventuell display manager och `getty@tty1`, rensar `console=tty1`/`fbcon=` ur boot-cmdline och inaktiverar kända äldre paneltjänster för att eliminera konkurrerande displayägare. Föråldrade `button_gpio` och `led_pairs` tas bort under migreringen. Efter en lyckad installation skrivs backupvägen och ett exakt `rollback-console`-kommando ut; hjälpskriptet installeras i `/opt/rackpanel`. Starta om Raspberry Pi en gång efter installationen så den rensade boot-cmdline-konfigurationen gäller från tidig boot.

## Mark-II V2 wiring (BCM)

Displayens befintliga SPI-wiring ändras inte av programmet: MOSI 10, SCLK 11, CS 8, DC 25, RESET 24 och eventuell BL 18.

- Encoder CLK: GPIO17
- Encoder DT: GPIO27
- Encoder SW: GPIO22
- PWR: GPIO26
- I/O: GPIO5
- LINK: GPIO6
- FAN: GPIO12
- WARN: GPIO13
- TEMP: GPIO16

Alla pins finns centralt i `loki-rackpanel/config.json`. Den gamla separata tryckknappen används inte.

## Styrning

- Vrid medurs/moturs: nästa/föregående sida med wrap-around.
- Kort tryck: åtgärd endast på LED TEST-sidan.
- Håll SW minst 3 sekunder: kvittera aktiva varningar och rensa avslutad historik.
- På sidan `CONVERTER`: skriv ett `i32`-heltal med USB-tangentbordet och tryck Enter. Backspace redigerar; decimal, binärt och hex visas på samma TFT/HDMI-frame.
- `CTRL+SHIFT+L` på ett USB-tangentbord: gå från valfri sida till TERMINAL MODE.
- I TERMINAL MODE: skriv direkt i ett riktigt inloggningsskal; kort SW lämnar omedelbart terminalen. Rotation och långtryck ignoreras där.

LED TEST väljer ALL, PWR, I/O, LINK, FAN, WARN eller TEMP. Rotation förbi testlistans kanter lämnar sidan. Testet återgår automatiskt till verklig systemstatus.

## Displayägarskap, TFT och HDMI

RelayLink skapar varje bild exakt en gång på en logisk 128x160-canvas. Samma bild skickas till TFT och till varje upptäckt HDMI-fbdev; HDMI skalas med nearest-neighbor, bibehållet 4:5-format och svarta kanter. Hotplug söks om utan att HDMI är ett startkrav. TFT förblir primär och `display_rotation` appliceras endast som fysisk TFT-orientering.

Före appstart kopplas kernelns fbcon loss. TFT-enheten reserveras med ägare `relaylink`, mode `0600`, och en konkurrerande userspace-öppning gör att starten stoppas. Själva appen håller dessutom ett exklusivt lås i `/run/relaylink/display.lock`. Ingen desktop eller Linux-VT ritas på skärmen.

TERMINAL MODE använder en riktig PTY med `TERM=xterm-256color`, ett normalt Bash-inloggningsskal som användaren `relaylink`, ANSI-färger, markör och terminalscrollning. Teckenstorleken bestämmer automatiskt rad- och kolumnantal inom 128x160.

## Noder och avsiktligt offline-läge

Upptäckta noder visas, men genererar inte unreachable-larm förrän de uttryckligen konfigurerats som förväntat online:

    "nodes": {
      "node-label-from-prometheus": {
        "display_name": "AURORA",
        "state": "online"
      },
      "maintenance-node": {
        "display_name": "ODEN",
        "state": "maintenance"
      }
    }

Tillåtna state-värden är `online`, `offline`, `maintenance`, `disabled` och `monitor`. Detta förhindrar falska larm för avsiktligt avstängda noder.

## Övervakning

Internetstatus verifieras med tidsbegränsad TCP-anslutning och skiljs från interface/LAN-status. Lokal diskaktivitet filtreras med minsta byte/operationsnivå. Temperatur använder hysteresis. Swap kräver både procent- och bytetröskel. Read-only root filesystem och aktuella Raspberry Pi throttle-bitar används som verkliga felkällor.

FAN är avsiktligt `not monitored` när `fan_tach_gpio` är null. En tvåledad 5 V-fläkt ger ingen RPM-feedback; inget värde fabriceras.

## Kontrollapplikation

    ./start_relaylink_control.sh

Öppna `http://127.0.0.1:8877`. Appen skapar en SSH-tunnel till det localhost-bundna API:t på Pi:n.

## Diagnostik

    sudo systemctl status rackpanel --no-pager
    sudo journalctl -u rackpanel -b --no-pager
    cat /sys/class/graphics/fb0/virtual_size
    cat /sys/class/graphics/fb0/bits_per_pixel
    cat /sys/class/graphics/fb0/stride
    cat /sys/class/vtconsole/vtcon*/bind
    sudo fuser -v /dev/fb0
    systemctl get-default
    systemctl is-enabled getty@tty1.service display-manager.service

Den konfigurerade TFT-framebuffern måste vara 128x160 och kan vara 16, 24 eller 32 bitar. Om TFT inte är `/dev/fb0`, ändra `framebuffer`; HDMI kan anges explicit i `hdmi_framebuffers` om automatisk DRM-fbdev-upptäckt inte räcker.
