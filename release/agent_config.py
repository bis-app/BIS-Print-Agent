"""Lesen und Schreiben der Agent-Konfiguration (.env)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from agent_network import IfConfig, NetworkState

# Auf dem Raspberry Pi liegt die Datei auf der Boot-Partition (FAT32), damit
# sie unter Windows ohne Zusatztools editierbar ist.
BOOT_ENV_CANDIDATES = (
    Path('/boot/firmware/bis-print-agent.env'),
    Path('/boot/bis-print-agent.env'),
)

NETWORK_KEYS = (
    'WLAN_SSID',
    'WLAN_PASSWORD',
    'WLAN_DHCP',
    'WLAN_IP',
    'WLAN_MASK',
    'WLAN_GATEWAY',
    'WLAN_DNS',
    'LAN_DHCP',
    'LAN_IP',
    'LAN_MASK',
    'LAN_GATEWAY',
    'LAN_DNS',
    'LAN_PRINTER_NET',
)


@dataclass(frozen=True)
class AgentConfig:
    base_url: str
    token: str
    poll_timeout: float
    heartbeat_every: float
    log_file: str
    fullscreen: bool

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.token)


@dataclass(frozen=True)
class NetworkFileConfig:
    state: NetworkState
    password: str


def resolve_env_path(client_dir: Path) -> Path:
    """Konfigurationsdatei: BIS_ENV_FILE, sonst Boot-Partition, sonst neben dem Skript."""
    override = os.environ.get('BIS_ENV_FILE', '').strip()
    if override:
        return Path(override).expanduser()
    if os.name != 'nt':
        for candidate in BOOT_ENV_CANDIDATES:
            if candidate.is_file():
                return candidate
    return client_dir / '.env'


def parse_env_lines(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def _pick(env: Mapping[str, str], file_vals: dict[str, str], key: str, default: str = '') -> str:
    if key in env:
        return env[key]
    return file_vals.get(key, default)


def _as_float(raw: str, default: float) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _as_bool(raw: str) -> bool:
    return raw.strip().lower() in ('1', 'true', 'yes', 'ja')


def load_config(path: Path, environ: Mapping[str, str] | None = None) -> AgentConfig:
    """Datei laden. Gesetzte Umgebungsvariablen gewinnen, auch leere."""
    file_vals: dict[str, str] = {}
    if path.exists():
        file_vals = parse_env_lines(path.read_text(encoding='utf-8'))
    env = os.environ if environ is None else environ
    return AgentConfig(
        base_url=_pick(env, file_vals, 'BIS_BASE_URL').strip().rstrip('/'),
        token=_pick(env, file_vals, 'BIS_AGENT_TOKEN').strip(),
        poll_timeout=_as_float(_pick(env, file_vals, 'POLL_TIMEOUT', '5'), 5.0),
        heartbeat_every=_as_float(_pick(env, file_vals, 'HEARTBEAT_EVERY', '60'), 60.0),
        log_file=_pick(env, file_vals, 'LOG_FILE').strip(),
        fullscreen=_as_bool(_pick(env, file_vals, 'BIS_FULLSCREEN')),
    )


def is_base_url(value: str) -> bool:
    parts = urlparse(value.strip())
    return parts.scheme in ('http', 'https') and bool(parts.netloc) and parts.path in ('', '/')


def _quote_env(value: str) -> str:
    if value == '' or any(ch in value for ch in ' \t#"\''):
        escaped = value.replace('\\', '\\\\').replace('"', '\\"')
        return f'"{escaped}"'
    return value


def _file_vals(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return parse_env_lines(path.read_text(encoding='utf-8'))


def _if_from_vals(vals: dict[str, str], prefix: str) -> IfConfig:
    printer = _as_bool(vals.get(f'{prefix}_PRINTER_NET', '')) if prefix == 'LAN' else False
    if printer:
        return IfConfig(
            ip=vals.get(f'{prefix}_IP', '').strip(),
            mask=vals.get(f'{prefix}_MASK', '').strip(),
            printer_net=True,
        )
    return IfConfig(
        dhcp=_as_bool(vals.get(f'{prefix}_DHCP', '')),
        ip=vals.get(f'{prefix}_IP', '').strip(),
        mask=vals.get(f'{prefix}_MASK', '').strip(),
        gateway=vals.get(f'{prefix}_GATEWAY', '').strip(),
        dns=vals.get(f'{prefix}_DNS', '').strip(),
    )


def load_network_config(path: Path) -> NetworkFileConfig:
    """LAN/WLAN inkl. SSID und Passwort aus der Env-Datei lesen."""
    vals = _file_vals(path)
    return NetworkFileConfig(
        state=NetworkState(
            lan=_if_from_vals(vals, 'LAN'),
            wlan=_if_from_vals(vals, 'WLAN'),
            ssid=vals.get('WLAN_SSID', '').strip(),
        ),
        password=vals.get('WLAN_PASSWORD', ''),
    )


def lan_configured(cfg: IfConfig) -> bool:
    """True, wenn die Env fuer LAN Werte zum Anwenden enthaelt."""
    return not cfg.is_empty()


def wlan_configured(cfg: IfConfig, ssid: str) -> bool:
    """True, wenn die Env fuer WLAN anwendbare Werte enthaelt.

    Nur WLAN_DHCP=1 ohne SSID/IP (wie in der Vorlage) gilt nicht als gesetzt.
    """
    if (ssid or '').strip():
        return True
    if cfg.is_empty():
        return False
    if cfg.dhcp and not (cfg.ip or '').strip():
        return False
    return True


def merge_network_config(
    loaded: NetworkFileConfig,
    current: NetworkState,
    current_password: str = '',
) -> NetworkFileConfig:
    """Nur gesetzte Seiten aus der Env uebernehmen; Rest bleibt unveraendert."""
    use_lan = lan_configured(loaded.state.lan)
    use_wlan = wlan_configured(loaded.state.wlan, loaded.state.ssid)
    lan = loaded.state.lan if use_lan else current.lan
    if use_wlan:
        wlan = loaded.state.wlan
        ssid = loaded.state.ssid.strip() or current.ssid
        password = loaded.password if loaded.password else current_password
    else:
        wlan = current.wlan
        ssid = current.ssid
        password = current_password
    return NetworkFileConfig(
        state=NetworkState(lan=lan, wlan=wlan, ssid=ssid),
        password=password,
    )


def _bool_env(value: bool) -> str:
    return '1' if value else '0'


def _network_updates(state: NetworkState, password: str | None) -> dict[str, str]:
    lan = state.lan
    wlan = state.wlan
    updates = {
        'WLAN_SSID': state.ssid.strip(),
        'WLAN_DHCP': _bool_env(bool(wlan.dhcp) and not wlan.printer_net),
        'WLAN_IP': wlan.ip.strip(),
        'WLAN_MASK': wlan.mask.strip(),
        'WLAN_GATEWAY': '' if wlan.printer_net else wlan.gateway.strip(),
        'WLAN_DNS': '' if wlan.printer_net else wlan.dns.strip(),
        'LAN_DHCP': _bool_env(bool(lan.dhcp) and not lan.printer_net),
        'LAN_IP': lan.ip.strip(),
        'LAN_MASK': lan.mask.strip(),
        'LAN_GATEWAY': '' if lan.printer_net else lan.gateway.strip(),
        'LAN_DNS': '' if lan.printer_net else lan.dns.strip(),
        'LAN_PRINTER_NET': _bool_env(bool(lan.printer_net)),
    }
    if password is not None:
        updates['WLAN_PASSWORD'] = password
    return updates


def _write_env_via_sudo(path: Path, text: str) -> None:
    """Auf der Boot-Partition schreibt root (sudo -n) die Datei."""
    import subprocess
    import tempfile

    helper = Path('/usr/local/sbin/bis-print-agent-write-env')
    if not helper.is_file():
        raise PermissionError(f'[Errno 13] Permission denied: {path}')
    fd, tmp = tempfile.mkstemp(prefix='bis-print-agent.env.', dir='/tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(text)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        result = subprocess.run(
            ['sudo', '-n', str(helper), tmp, str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or '').strip()
            raise PermissionError(
                f'[Errno 13] Permission denied: {path}'
                + (f' ({detail})' if detail else '')
            )
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _write_env_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(text, encoding='utf-8')
    except PermissionError:
        _write_env_via_sudo(path, text)
        return
    if os.name != 'nt':
        try:
            path.chmod(0o600)
        except OSError:
            pass


def _update_env_keys(path: Path, updates: dict[str, str], preferred_order: tuple[str, ...] = ()) -> None:
    for value in updates.values():
        if '\n' in value or '\r' in value:
            raise ValueError('Wert enthaelt einen Zeilenumbruch.')
    text = path.read_text(encoding='utf-8') if path.exists() else ''
    seen: set[str] = set()
    out: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith('#') or '=' not in stripped:
            out.append(raw)
            continue
        key = stripped.split('=', 1)[0].strip()
        if key in updates:
            out.append(f'{key}={_quote_env(updates[key])}')
            seen.add(key)
        else:
            out.append(raw)
    missing = [key for key in preferred_order if key in updates and key not in seen]
    missing += [key for key in updates if key not in seen and key not in missing]
    if missing and out and out[-1] != '':
        out.append('')
    for key in missing:
        out.append(f'{key}={_quote_env(updates[key])}')
    _write_env_file(path, '\n'.join(out) + '\n')


def save_connection(path: Path, base_url: str, token: str) -> None:
    """BIS_BASE_URL und BIS_AGENT_TOKEN schreiben, uebrige Zeilen behalten."""
    _update_env_keys(
        path,
        {
            'BIS_BASE_URL': base_url.strip().rstrip('/'),
            'BIS_AGENT_TOKEN': token.strip(),
        },
        preferred_order=('BIS_BASE_URL', 'BIS_AGENT_TOKEN'),
    )


def save_network(path: Path, state: NetworkState, password: str | None = None) -> None:
    """LAN/WLAN in die Env schreiben. password=None belaesst WLAN_PASSWORD."""
    _update_env_keys(
        path,
        _network_updates(state, password),
        preferred_order=NETWORK_KEYS,
    )
