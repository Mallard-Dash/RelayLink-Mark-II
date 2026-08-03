# RelayLink rackpanel

En 128×160-dashboard för ST7735R på Raspberry Pi, ritad direkt till Linux
framebuffer i RGB565. Panelen har en tryckknapp och fyra indikatorer med två
LED:ar per funktion: POWER, I/O, LINK och WARN.

Den aktuella programkoden finns i **rackpanel_v3_acknowledged_alerts.py**.
Kopian i **rackpanel-v2/rackpanel_v3.py** hålls identisk för
bakåtkompatibilitet.

## One-start-installation

Samma kommando fungerar både på en ny Pi och vid senare uppdateringar:

    ./one_start_fix.sh

Skriptet installerar alltid den aktuella v3-källan från denna checkout till
**/opt/rackpanel/rackpanel.py**, slår ihop befintliga lokala inställningar med
nya standardvärden, installerar boot-logo och systemd-tjänst samt aktiverar och
startar autostart. De installerade programfilerna verifieras med SHA-256 mot
källfilerna innan tjänsten startas.

Befintliga filer säkerhetskopieras under **/opt/rackpanel/backups**. Om
installationen misslyckas återställs föregående version automatiskt. De äldre
installationsskripten delegerar till samma one-start-skript och kan därför inte
längre råka installera den gamla v1- eller v2-koden.

## Kontrollapplikation på datorn

Installera först den uppdaterade Pi-delen med **one_start_fix.sh** på Raspberry
Pi:n. Kontroll-API:t binds enbart till **127.0.0.1:8765** på Pi:n och kan
därför inte nås direkt från LAN eller Tailscale.

Starta sedan datorappen från den här checkouten:

    ./start_relaylink_control.sh

Appen öppnas på **http://127.0.0.1:8877** i webbläsaren. Första gången anges
ett SSH-mål, exempelvis **pi@relaylink.local** eller en Tailscale-adress.
SSH-nyckeln måste fungera utan interaktiv lösenordsfråga:

    ssh pi@relaylink.local

Appen hämtar kontrolltoken inne i SSH-sessionen och skapar automatiskt en
localhost-tunnel. Token lagras inte i datorappens konfigurationsfil.

Funktioner:

- CPU, RAM, disk, temperatur och upptid.
- Internet-, Tailscale- och Prometheus-status.
- Aktuell skärmsida och fjärrstyrt sidbyte.
- Aktiva och okvitterade varningar samt kvittering.
- Livevisning av POWER, I/O, LINK och WARN.
- Individuellt test av samtliga åtta fysiska LED:ar.
- Sekvenstest av alla lampor.
- Systemcheck av framebuffer, GPIO, nätverk, temperatur, disk och databas.

Datorappens inställningar sparas med rättighet 0600 under
**~/.config/relaylink-control/config.json**.

## Start och skärm

Systemd-tjänsten startar så snart **/dev/fb0** finns, utan att invänta
nätverket. Den stänger av fbcon-markörens blinkning innan dashboarden startar.
Programmet blankar därefter panelen, tonar in boot-loggan och korsfadar direkt
till den första färdigrenderade dashboardbilden.

Framebuffer-skrivningen respekterar drivrutinens rapporterade stride, fyller
eventuell radpadding och kontrollerar att hela bildbufferten blir skriven. Det
förhindrar kvarvarande terminalpixlar och trasiga höger-/nederkanter.

Animationen kan justeras i **/opt/rackpanel/config.json**:

    {
      "boot_fps": 30,
      "boot_fade_in_seconds": 0.7,
      "boot_hold_seconds": 0.4,
      "boot_fade_out_seconds": 0.65
    }

## Knapp och indikatorer

- Kort knapptryck: nästa sida.
- Långtryck minst 3 sekunder: kvittera alla aktiva varningar.
- Standardknapp: BCM GPIO5 till GND.
- POWER: GPIO17 och GPIO27.
- I/O: GPIO22 och GPIO23.
- LINK: GPIO16 och GPIO20.
- WARN: GPIO21 och GPIO26.

## Diagnostik på Raspberry Pi

    sudo systemctl status rackpanel --no-pager
    sudo journalctl -u rackpanel -b --no-pager
    cat /sys/class/graphics/fb0/virtual_size
    cat /sys/class/graphics/fb0/bits_per_pixel
    cat /sys/class/graphics/fb0/stride

För den här layouten ska den synliga framebufferstorleken vara 128×160 och
färgdjupet 16 bitar. Om en fysisk kant fortfarande är fel efter ominstallation,
spara resultatet från kommandona ovan tillsammans med en ny närbild; då är
nästa misstanke paneldrivrutinens ST7735-offset/rotation snarare än renderingen.
