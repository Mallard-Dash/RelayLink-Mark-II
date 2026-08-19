# RelayLink Mark-II V2 runtime

Den här katalogen innehåller standardkonfiguration, bootlogo och systemd-service. Projektets aktiva kod ligger i repo-roten och installeras med:

    ./one_start_fix.sh

Normal meny styrs med rotary encoder på BCM GPIO17/27/22. Sidan `CONVERTER` tar ett decimalt `i32`-tal från USB-tangentbordet och visar decimal, binärt och hex efter Enter. Ett USB-tangentbord aktiverar en riktig PTY-terminal med `CTRL+SHIFT+L`; kort SW lämnar terminalen direkt. RelayLink är ensam TFT-ägare och speglar samma logiska 128x160-bild till valfri HDMI-fbdev med nearest-neighbor-skalning. Installationen stänger av fbcon/tty1 och eventuell desktop display manager.

Se projektets huvud-README för pinout, nodstatus och diagnostik.
