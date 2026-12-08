# BIS Druck-Agent: auf tty1 automatisch X/Kiosk starten.
# Wird von install-pi-lite.sh in ~/.profile eingebunden.

if [ -z "${DISPLAY:-}" ] && [ "${XDG_VTNR:-}" = "1" ]; then
    case "$(tty 2>/dev/null)" in
        /dev/tty1)
            exec startx "$HOME/.xinitrc" -- -nocursor >/tmp/bis-print-agent-xorg.log 2>&1
            ;;
    esac
fi
