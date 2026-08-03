# Loki Rack Panel

En 128×160-dashboard för ST7735R via Linux DRM-framebuffer.

## Standardstyrning

- Kort knapptryck: nästa sida
- Långtryck minst 3 sekunder: kvittera alla aktiva varningar
- Standardknapp: BCM GPIO5 till GND

Ändra `button_gpio` i `config.json` om knappen använder en annan GPIO.

## Installation

```bash
chmod +x install.sh
./install.sh
```

## Terminal-sidan

Text som skrivs till följande fil visas på terminal-sidan:

```bash
echo "$(date +%T) backup completed" | sudo tee -a /var/log/rackpanel-terminal.log
```

Håll raderna korta; cirka 25 tecken visas.

## Diagnostik

```bash
sudo systemctl status rackpanel --no-pager
sudo journalctl -u rackpanel -f
```

## Avinstallation av tjänsten

```bash
sudo systemctl disable --now rackpanel
sudo rm /etc/systemd/system/rackpanel.service
sudo systemctl daemon-reload
```
