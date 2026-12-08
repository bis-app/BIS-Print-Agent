#!/bin/bash
# Installiert oder aktualisiert den BIS Druck-Agenten auf einem Raspberry Pi.
# Aufruf als Desktop-Benutzer: sudo bash install-pi.sh
# Holt nur den Ordner release/ aus dem GitHub-Repo. venv und Konfiguration auf
# der Boot-Partition bleiben erhalten.

set -euo pipefail

REPO_TARBALL="https://github.com/bis-app/BIS-Print-Agent/archive/refs/heads/main.tar.gz"
ARCHIVE_DIR="BIS-Print-Agent-main"
PREFIX="/opt/bis-print-agent"
BOOT_ENV="/boot/firmware/bis-print-agent.env"

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo ausfuehren: sudo bash install-pi.sh" >&2
    exit 1
fi

if [ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = root ]; then
    echo "Bitte als Desktop-Benutzer starten: sudo bash install-pi.sh" >&2
    exit 1
fi

APP_USER="$SUDO_USER"
APP_HOME="$(getent passwd "$APP_USER" | cut -d: -f6)"
if [ -z "$APP_HOME" ] || [ ! -d "$APP_HOME" ]; then
    echo "Home-Verzeichnis von $APP_USER nicht gefunden." >&2
    exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
    python3-venv \
    python3-tk \
    python3-pip \
    network-manager \
    ca-certificates \
    curl \
    rsync

tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT

curl -fsSL -o "$tmpdir/src.tar.gz" "$REPO_TARBALL"
tar -xzf "$tmpdir/src.tar.gz" -C "$tmpdir"

src="$tmpdir/$ARCHIVE_DIR/release"
if [ ! -f "$src/print_agent.py" ]; then
    echo "Im Tarball fehlt release/print_agent.py. Liegt der Ordner release auf main?" >&2
    exit 1
fi

mkdir -p "$PREFIX"
# venv und .env nicht loeschen und nicht ueberschreiben.
rsync -a --delete \
    --exclude venv \
    --exclude .env \
    "$src/" "$PREFIX/"

if [ ! -f "$BOOT_ENV" ]; then
    if [ -f "$PREFIX/.env" ]; then
        cp "$PREFIX/.env" "$BOOT_ENV"
        echo "Bestehende Konfiguration nach $BOOT_ENV kopiert."
    else
        cp "$PREFIX/.env.example" "$BOOT_ENV"
    fi
fi

# Speichern aus dem Fenster laeuft als Desktop-Benutzer. Auf der FAT32-
# Boot-Partition greifen Unix-Besitzer nicht; uid/gid beim Mount setzen.
APP_UID="$(id -u "$APP_USER")"
APP_GID="$(id -g "$APP_USER")"
BOOT_MNT="$(dirname "$BOOT_ENV")"
if findmnt -n -o FSTYPE "$BOOT_MNT" 2>/dev/null | grep -qiE 'vfat|msdos|fat'; then
    if [ -f /etc/fstab ]; then
        python3 - "$BOOT_MNT" "$APP_UID" "$APP_GID" <<'PY'
import pathlib, re, sys
mnt, uid, gid = sys.argv[1:4]
path = pathlib.Path('/etc/fstab')
text = path.read_text(encoding='utf-8')
out = []
changed = False
for line in text.splitlines():
    raw = line
    stripped = line.strip()
    if not stripped or stripped.startswith('#'):
        out.append(raw)
        continue
    parts = stripped.split()
    if len(parts) < 4 or parts[1] != mnt:
        out.append(raw)
        continue
    opts = parts[3].split(',')
    opts = [o for o in opts if not o.startswith('uid=') and not o.startswith('gid=')]
    opts.extend([f'uid={uid}', f'gid={gid}'])
    parts[3] = ','.join(opts)
    out.append('\t'.join(parts))
    changed = True
if changed:
    path.write_text('\n'.join(out) + '\n', encoding='utf-8')
PY
    fi
    mount -o "remount,uid=${APP_UID},gid=${APP_GID}" "$BOOT_MNT" || true
fi
chown "$APP_USER:" "$BOOT_ENV" 2>/dev/null || true

chmod +x "$PREFIX/bis-print-agent-start.sh"
chown -R "$APP_USER:" "$PREFIX"

if [ ! -x "$PREFIX/venv/bin/python" ]; then
    sudo -u "$APP_USER" python3 -m venv "$PREFIX/venv"
fi
sudo -u "$APP_USER" "$PREFIX/venv/bin/pip" install -r "$PREFIX/requirements.txt"

autostart="$APP_HOME/.config/autostart"
sudo -u "$APP_USER" mkdir -p "$autostart"
sudo -u "$APP_USER" cp "$PREFIX/bis-print-agent.desktop" "$autostart/bis-print-agent.desktop"

if systemctl cat bis-print-agent.service >/dev/null 2>&1; then
    systemctl disable --now bis-print-agent.service || true
fi

# Laufende Instanz beenden, damit die Sperre frei wird. pkill trifft sich nicht selbst.
pkill -f "$PREFIX/bis-print-agent-start.sh" || true
pkill -f "$PREFIX/print_agent.py" || true
i=0
while [ "$i" -lt 10 ]; do
    if ! pgrep -f "$PREFIX/print_agent.py" >/dev/null \
        && ! pgrep -f "$PREFIX/bis-print-agent-start.sh" >/dev/null; then
        break
    fi
    i=$((i + 1))
    sleep 0.5
done

xauth="$APP_HOME/.Xauthority"
if [ -f "$xauth" ]; then
    # Eigene Shell, damit das Fenster nach dem Ende dieses Skripts weiterlaeuft.
    sudo -u "$APP_USER" bash -c \
        'export DISPLAY=:0 XAUTHORITY="$1"; nohup "$2" >/dev/null 2>&1 & disown' \
        bash "$xauth" "$PREFIX/bis-print-agent-start.sh"
    echo "Fenster wird in der Desktop-Sitzung gestartet."
else
    echo "Keine X-Sitzung gefunden. Der Autostart oeffnet das Fenster beim naechsten Login."
    echo "Einmal neu starten: sudo reboot"
fi

if grep -q 'ersetze_mich_mit_dem_token_aus_dem_admin_ui' "$BOOT_ENV"; then
    echo "URL und Token eintragen: nano $BOOT_ENV"
    echo "(Datei liegt auf der Boot-Partition und ist unter Windows editierbar.)"
fi

echo "Fertig: $PREFIX"
