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

# Speichern aus dem Fenster: Root-Helfer, weil FAT32 keine Unix-Rechte hat.
WRITE_ENV="/usr/local/sbin/bis-print-agent-write-env"
if [ -f "$src/bis-print-agent-write-env" ]; then
    install -m 755 "$src/bis-print-agent-write-env" "$WRITE_ENV"
else
    # Fallback, falls release/ den Helfer noch nicht enthaelt.
    cat >"$WRITE_ENV" <<'EOF'
#!/bin/sh
set -eu
src="${1:-}"; dst="${2:-}"
case "$dst" in
  /boot/firmware/bis-print-agent.env|/boot/bis-print-agent.env) ;;
  *) echo "ungueltiges Ziel: $dst" >&2; exit 1 ;;
esac
case "$src" in
  /tmp/bis-print-agent.env.*) ;;
  *) echo "ungueltige Quelle: $src" >&2; exit 1 ;;
esac
cp -- "$src" "$dst"
EOF
    chmod 755 "$WRITE_ENV"
fi
SUDOERS="/etc/sudoers.d/bis-print-agent-env"
printf '%s ALL=(root) NOPASSWD: %s\n' "$APP_USER" "$WRITE_ENV" >"$SUDOERS"
chmod 440 "$SUDOERS"
visudo -cf "$SUDOERS"

# Netzwerk speichern ohne aktive Polkit-Sitzung (Autostart / Neustart per SSH).
POLKIT_RULES="/etc/polkit-1/rules.d"
if [ -d "$POLKIT_RULES" ]; then
    cat >"$POLKIT_RULES/49-bis-print-agent.rules" <<EOF
polkit.addRule(function(action, subject) {
    if (subject.user == "$APP_USER" &&
        action.id.indexOf("org.freedesktop.NetworkManager.") === 0) {
        return polkit.Result.YES;
    }
});
EOF
fi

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
runtime="/run/user/$(id -u "$APP_USER")"
if [ -f "$xauth" ]; then
    # Eigene Shell, damit das Fenster nach dem Ende dieses Skripts weiterlaeuft.
    # XDG_RUNTIME_DIR und D-Bus, damit nmcli Polkit in der Desktop-Sitzung sieht.
    sudo -u "$APP_USER" bash -c \
        'export DISPLAY=:0 XAUTHORITY="$1" XDG_RUNTIME_DIR="$2";
         if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ] && [ -S "$2/bus" ]; then
           export DBUS_SESSION_BUS_ADDRESS="unix:path=$2/bus"
         fi
         nohup "$3" >/dev/null 2>&1 & disown' \
        bash "$xauth" "$runtime" "$PREFIX/bis-print-agent-start.sh"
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
