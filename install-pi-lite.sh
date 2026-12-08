#!/bin/bash
# Installiert oder aktualisiert den BIS Druck-Agenten als Kiosk auf
# Raspberry Pi OS Lite (ohne Desktop): Xorg + Openbox + Autologin auf tty1.
# Aufruf als Zielbenutzer: sudo bash install-pi-lite.sh
# Holt den Ordner release/ aus dem GitHub-Repo. venv und Konfiguration auf
# der Boot-Partition bleiben erhalten.

set -euo pipefail

REPO_TARBALL="https://github.com/bis-app/BIS-Print-Agent/archive/refs/heads/main.tar.gz"
ARCHIVE_DIR="BIS-Print-Agent-main"
PREFIX="/opt/bis-print-agent"
BOOT_ENV="/boot/firmware/bis-print-agent.env"
BOOT_CFG="/boot/firmware/config.txt"
TOUCH_RULE="/etc/udev/rules.d/99-watterott-touch.rules"
OVERLAY_LINE="dtoverlay=watterott-display,drm,rotate=180,swapxy"

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo ausfuehren: sudo bash install-pi-lite.sh" >&2
    exit 1
fi

if [ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = root ]; then
    echo "Bitte als Kiosk-Benutzer starten: sudo bash install-pi-lite.sh" >&2
    exit 1
fi

APP_USER="$SUDO_USER"
APP_HOME="$(getent passwd "$APP_USER" | cut -d: -f6)"
if [ -z "$APP_HOME" ] || [ ! -d "$APP_HOME" ]; then
    echo "Home-Verzeichnis von $APP_USER nicht gefunden." >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y \
    python3-venv \
    python3-tk \
    python3-pip \
    network-manager \
    ca-certificates \
    curl \
    rsync \
    xserver-xorg \
    xserver-xorg-input-libinput \
    x11-xserver-utils \
    xinit \
    openbox \
    unclutter \
    dbus-x11

# NetworkManager als Netz-Stack (Lite kann noch dhcpcd mitbringen).
systemctl enable NetworkManager >/dev/null 2>&1 || true
systemctl start NetworkManager >/dev/null 2>&1 || true
if systemctl list-unit-files dhcpcd.service >/dev/null 2>&1; then
    systemctl disable --now dhcpcd.service >/dev/null 2>&1 || true
fi

# Kein Display-Manager / Desktop-Ballast.
systemctl disable --now lightdm.service >/dev/null 2>&1 || true
systemctl disable --now gdm3.service >/dev/null 2>&1 || true
systemctl disable --now sddm.service >/dev/null 2>&1 || true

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
rsync -a --delete \
    --exclude venv \
    --exclude .env \
    "$src/" "$PREFIX/"

# Kiosk-Vorlagen: lokal neben dem Skript, sonst aus dem Tarball.
kiosk_src=""
if [ -d "$SCRIPT_DIR/kiosk" ]; then
    kiosk_src="$SCRIPT_DIR/kiosk"
elif [ -d "$tmpdir/$ARCHIVE_DIR/kiosk" ]; then
    kiosk_src="$tmpdir/$ARCHIVE_DIR/kiosk"
fi
if [ -z "$kiosk_src" ]; then
    echo "Ordner kiosk/ fehlt (weder neben dem Skript noch im Tarball)." >&2
    exit 1
fi
mkdir -p "$PREFIX/kiosk"
rsync -a "$kiosk_src/" "$PREFIX/kiosk/"

if [ ! -f "$BOOT_ENV" ]; then
    if [ -f "$PREFIX/.env" ]; then
        cp "$PREFIX/.env" "$BOOT_ENV"
        echo "Bestehende Konfiguration nach $BOOT_ENV kopiert."
    else
        cp "$PREFIX/.env.example" "$BOOT_ENV"
    fi
fi

# Fullscreen fuer Kiosk setzen, falls die Datei noch den Beispielwert hat.
if grep -qE '^BIS_FULLSCREEN=0[[:space:]]*$' "$BOOT_ENV"; then
    sed -i 's/^BIS_FULLSCREEN=0[[:space:]]*$/BIS_FULLSCREEN=1/' "$BOOT_ENV"
fi
if ! grep -qE '^BIS_FULLSCREEN=' "$BOOT_ENV"; then
    printf '\nBIS_FULLSCREEN=1\n' >>"$BOOT_ENV"
fi

WRITE_ENV="/usr/local/sbin/bis-print-agent-write-env"
if [ -f "$src/bis-print-agent-write-env" ]; then
    install -m 755 "$src/bis-print-agent-write-env" "$WRITE_ENV"
else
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

# --- Display (Watterott RPi-Display als DRM-Bildschirm) ---
if [ -f "$BOOT_CFG" ]; then
    if ! grep -qE '^[[:space:]]*dtoverlay=watterott-display' "$BOOT_CFG"; then
        printf '\n# BIS Druck-Agent / Watterott RPi-Display\n%s\n' "$OVERLAY_LINE" >>"$BOOT_CFG"
        echo "Display-Overlay in $BOOT_CFG ergaenzt."
    fi
else
    echo "Warnung: $BOOT_CFG fehlt — Overlay nicht gesetzt." >&2
fi

cat >"$TOUCH_RULE" <<'EOF'
SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="ADS7846 Touchscreen", ENV{LIBINPUT_CALIBRATION_MATRIX}="1 0 0 0 -1 1"
EOF
udevadm control --reload-rules >/dev/null 2>&1 || true

# --- Boot: Konsole mit Autologin, kein Desktop ---
if command -v raspi-config >/dev/null 2>&1; then
    raspi-config nonint do_boot_behaviour B2 || true
    raspi-config nonint do_blanking 1 || true
fi

# Autologin auf tty1 absichern (falls raspi-config fehlschlaegt / anderes Image).
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat >/etc/systemd/system/getty@tty1.service.d/autologin.conf <<EOF
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin $APP_USER --noclear %I \$TERM
EOF
systemctl daemon-reload

# --- Kiosk-Dateien im Home ---
sudo -u "$APP_USER" mkdir -p "$APP_HOME/.config/openbox"
install -o "$APP_USER" -g "$(id -gn "$APP_USER")" -m 644 \
    "$PREFIX/kiosk/openbox-rc.xml" "$APP_HOME/.config/openbox/rc.xml"
install -o "$APP_USER" -g "$(id -gn "$APP_USER")" -m 755 \
    "$PREFIX/kiosk/xinitrc" "$APP_HOME/.xinitrc"

MARKER_BEGIN="# BEGIN bis-print-agent-kiosk"
MARKER_END="# END bis-print-agent-kiosk"
PROFILE="$APP_HOME/.profile"
PROFILE_SNIPPET="$PREFIX/kiosk/profile-startx.sh"
# Block ersetzen oder anhaengen.
if [ -f "$PROFILE" ] && grep -qF "$MARKER_BEGIN" "$PROFILE"; then
    tmp_prof="$(mktemp)"
    awk -v b="$MARKER_BEGIN" -v e="$MARKER_END" '
        $0 == b {skip=1; next}
        $0 == e {skip=0; next}
        !skip {print}
    ' "$PROFILE" >"$tmp_prof"
    mv "$tmp_prof" "$PROFILE"
    chown "$APP_USER:" "$PROFILE"
fi
{
    echo ""
    echo "$MARKER_BEGIN"
    cat "$PROFILE_SNIPPET"
    echo "$MARKER_END"
} >>"$PROFILE"
chown "$APP_USER:" "$PROFILE"

# Desktop-Autostart entfernen (Migration von install-pi.sh), Doppelstart vermeiden.
rm -f "$APP_HOME/.config/autostart/bis-print-agent.desktop"

if systemctl cat bis-print-agent.service >/dev/null 2>&1; then
    systemctl disable --now bis-print-agent.service || true
fi

# Laufende Instanz / alte X-Sitzung beenden.
pkill -f "$PREFIX/bis-print-agent-start.sh" || true
pkill -f "$PREFIX/print_agent.py" || true
pkill -u "$APP_USER" -f 'openbox' || true
i=0
while [ "$i" -lt 10 ]; do
    if ! pgrep -f "$PREFIX/print_agent.py" >/dev/null \
        && ! pgrep -f "$PREFIX/bis-print-agent-start.sh" >/dev/null; then
        break
    fi
    i=$((i + 1))
    sleep 0.5
done

if grep -q 'ersetze_mich_mit_dem_token_aus_dem_admin_ui' "$BOOT_ENV"; then
    echo "URL und Token eintragen: nano $BOOT_ENV"
    echo "(Datei liegt auf der Boot-Partition und ist unter Windows editierbar.)"
fi

echo "Fertig: Kiosk unter $PREFIX"
echo "Neustart noetig (Display-Overlay / Autologin / Touch): sudo reboot"
echo "Nach dem Boot: Autologin auf tty1 -> startx -> Vollbild-Agent."
