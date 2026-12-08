# Print-Agent auf Raspberry Pi 3 (OS Lite, Kiosk)

Schlanke Variante **ohne Desktop**: Raspberry Pi OS Lite startet auf der
Konsole, meldet den Benutzer an und öffnet nur Xorg + Openbox mit dem
Agenten im Vollbild. Kein Panel, keine Desktop-Benachrichtigungen, weniger
RAM und kürzere Zeit bis das Fenster bereit ist.

Für die Desktop-Variante (Pi 2 / voller Desktop): [raspberry-pi.md](raspberry-pi.md).

Der Agent zeigt **320×240**. Das Watterott RPi-Display (2,8", resistiver
Touch) muss als DRM-Bildschirm laufen. Tkinter braucht X11; reines SPI ohne
Display-Server reicht nicht.

## Was bereitliegen muss

- Raspberry Pi 3 (Model B / B+), microSD ab 16 GB, Netzteil 5 V / 2,5 A
- Watterott RPi-Display bzw. RPi-Display B+, direkt auf dem GPIO-Header
- USB-Tastatur (keine Bildschirmtastatur in der UI)
- LAN und/oder das eingebaute WLAN des Pi 3
- Für die erste Einrichtung optional HDMI + Monitor; danach TFT allein
- Zebra-Drucker im erreichbaren Netz (TCP/9100)
- Im BIS-Admin ein Druck-Agent mit Token

## 1. Betriebssystem schreiben

Im [Raspberry Pi Imager](https://www.raspberrypi.com/software/) wählen:

- **Raspberry Pi OS (other)** → **Raspberry Pi OS Lite (64-bit)**  
  (Pi 3: 64-Bit ist in Ordnung. 32-Bit Lite geht ebenfalls.)
- Nicht „Desktop“ und nicht „Full“.

Im Imager vor dem Schreiben:

- Hostname, z. B. `bis-druck`
- Benutzer und Passwort (Beispiele unten: `pi`)
- Locale `de_DE.UTF-8`, Zeitzone `Europe/Berlin`, Tastatur Deutsch
- SSH aktivieren
- WLAN optional schon setzen, oder später über die Agent-Oberfläche

Karte einlegen, Pi **ohne** Display-Platine mit HDMI/LAN starten und die
Kurz-Einrichtung durchlaufen lassen. Danach:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

## 2. Display stecken und Agent installieren

Pi herunterfahren (`sudo poweroff`), stromlos machen, Watterott-Display auf
den Header stecken (Pin 1 auf Pin 1). Wieder starten (HDMI darf für die
Installation noch angeschlossen sein).

Vom Windows-Rechner, im Ordner des Repositories:

```powershell
scp install-pi-lite.sh kiosk pi@bis-druck.local:
# falls scp den Ordner nicht rekursiv nimmt:
scp -r install-pi-lite.sh kiosk pi@bis-druck.local:
```

Auf dem Pi, als der Benutzer, der sich automatisch anmelden soll:

```bash
sudo bash install-pi-lite.sh
nano /boot/firmware/bis-print-agent.env
```

Das Skript erledigt:

- Pakete: Python/Tk, NetworkManager, Xorg, Openbox, unclutter
- Agent nach `/opt/bis-print-agent` (release von GitHub)
- `bis-print-agent.env` auf der Boot-Partition
- Polkit + sudo-Helfer für Netz/Env speichern
- Display-Overlay in `/boot/firmware/config.txt`
- Touch-udev-Regel (Y-Spiegelung für ADS7846)
- Boot-Verhalten: Konsole + Autologin (`B2`)
- `~/.xinitrc` und Openbox-Config, Start aus `~/.profile` auf tty1
- Entfernt einen eventuellen Desktop-Autostart von `install-pi.sh`

In `bis-print-agent.env` eintragen:

```
BIS_BASE_URL=https://bis.example.com
BIS_AGENT_TOKEN=der-token-aus-dem-admin
BIS_FULLSCREEN=1

WLAN_SSID=Buero-WLAN
WLAN_PASSWORD=geheim
WLAN_DHCP=1

LAN_PRINTER_NET=1
LAN_IP=192.168.50.1
LAN_MASK=255.255.255.0
```

Danach:

```bash
sudo reboot
```

Nach dem Neustart: Autologin → `startx` → Vollbild-Agent auf dem TFT.
HDMI abziehen, wenn das Bild dort statt auf dem Display liegt, und erneut
booten.

## 3. Ablauf nach dem Boot

1. getty meldet `$USER` auf tty1 an.
2. `~/.profile` startet `startx` nur auf tty1 (SSH bleibt eine normale Shell).
3. `~/.xinitrc` schaltet Blanking aus, startet Openbox ohne Menü/Panel und
   dann `bis-print-agent-start.sh` mit `BIS_FULLSCREEN=1`.
4. Das Startskript wartet kurz auf Default-Route und NTP (wie bei der
   Desktop-Variante), öffnet danach trotzdem das Fenster.

Beendet sich der Agent, endet die X-Sitzung; Autologin startet sie neu.

## 4. Update

```bash
# install-pi-lite.sh und kiosk/ erneut kopieren, falls geaendert
sudo bash install-pi-lite.sh
sudo reboot
```

Token und übrige Env-Werte bleiben in `/boot/firmware/bis-print-agent.env`.

## 5. Steuerung per SSH

```bash
# Status
pgrep -af 'print_agent|bis-print-agent-start|Xorg|openbox'

# Agent beenden (X endet, Autologin startet neu)
pkill -f /opt/bis-print-agent/print_agent.py

# Nur Logs der letzten X-Sitzung
tail -n 100 /tmp/bis-print-agent-xorg.log
```

`DISPLAY=:0` von SSH aus setzen funktioniert erst, wenn X schon läuft
(`/home/pi/.Xauthority`). Für Dauerbetrieb reicht der Kiosk-Autostart.

## 6. Touch und Display

Overlay (setzt das Installskript):

```
dtoverlay=watterott-display,drm,rotate=180,swapxy
```

Touch-Matrix (Y spiegeln), Regel
`/etc/udev/rules.d/99-watterott-touch.rules`. Weicht der Gerätename ab:

```bash
grep -E 'N: Name|H: Handlers' /proc/bus/input/devices
```

Name in `ATTRS{name}` eintragen, neu starten. Kontrolle:

```bash
udevadm info /dev/input/event0 | grep CALIBRATION
kmsprint
```

Unter Lite/X11 läuft Touch über **libinput** (kein Wayland). `xinput` kann
zur Fehlersuche dienen, die udev-Matrix bleibt die bevorzugte Einstellung.

## Störungen

| Beobachtung | Was tun |
| --- | --- |
| Schwarzer Bildschirm nach Boot | Overlay in `config.txt`, `kmsprint`, HDMI abziehen und neu booten. |
| Nur Konsole, kein Fenster | `~/.profile`-Block und `~/.xinitrc` prüfen; `/tmp/bis-print-agent-xorg.log`. |
| Doppeltes Fenster / alter Desktop | Lite-Image nutzen; `~/.config/autostart/bis-print-agent.desktop` entfernen. |
| Netz speichern geht nicht | `nmcli general permissions`; erneut `install-pi-lite.sh` (Polkit). |
| Touch Y vertauscht | udev-Regel / Gerätename; kompletter Reboot nötig. |
| Uhr / HTTPS rot direkt nach Boot | Warten auf NTP; sonst `timedatectl` und LAN/WLAN prüfen. |

## Abgrenzung zur Desktop-Installation

| | `install-pi.sh` | `install-pi-lite.sh` |
| --- | --- | --- |
| Image | Raspberry Pi OS **mit Desktop** | Raspberry Pi OS **Lite** |
| Start | XDG-Autostart in der Desktop-Sitzung | Autologin + `startx` + Openbox |
| Overhead | labwc/Desktop, Hinweise, Panel | nur X + Openbox + Agent |
| Display-Setup | manuell laut Doku | Overlay + Touch-Regel im Skript |
| Zielgerät Doku | Pi 2 | Pi 3 (Pi 2/4 analog möglich) |
