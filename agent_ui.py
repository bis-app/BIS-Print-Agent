"""Kleines Statusfenster, 320x240, fuer Windows und das 2,4"-Display am Pi."""

from __future__ import annotations

import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from urllib.parse import urlparse

from agent_config import (
    AgentConfig,
    is_base_url,
    lan_configured,
    load_network_config,
    merge_network_config,
    save_connection,
    save_network,
    wlan_configured,
)
from agent_display import IdleBlank, set_display_power
from agent_network import IfConfig, NetworkError, NetworkState, validate_printer, validate_static

WIDTH = 320
HEIGHT = 240
BG = '#f3f0e8'
FG = '#1c1c1c'
ACCENT = '#1f4b6e'
OK = '#1d6b3a'
BAD = '#8d2f2f'
MUTED = '#5c584f'
FIELD = '#ffffff'
LIVE_MS = 2000
POLL_WATCH_MS = 200


class ScreenBlank:
    """Vollbild: nach 30s schwarz. Drücken schaltet nur das Licht ein."""

    def __init__(self, root: tk.Tk, enabled: bool) -> None:
        self.root = root
        self.enabled = enabled
        self.idle = IdleBlank()
        self._after: str | None = None
        self._cover: tk.Frame | None = None
        self._prior_focus: tk.Misc | None = None
        if not enabled:
            return
        self._cover = tk.Frame(root, bg='black', highlightthickness=0, takefocus=1)
        self._cover.bind('<ButtonPress>', self._press)
        self._cover.bind('<ButtonRelease>', self._release)
        self._cover.bind('<KeyPress>', self._press)
        self._cover.bind('<KeyRelease>', self._release)
        root.bind_all('<ButtonPress>', self._note, add='+')
        root.bind_all('<KeyPress>', self._note, add='+')
        self.idle.activity(time.monotonic())
        self._arm()

    def _note(self, _event=None) -> None:
        if not self.enabled or self.idle.asleep:
            return
        self.idle.activity(time.monotonic())
        self._arm()

    def _arm(self) -> None:
        if self._after is not None:
            self.root.after_cancel(self._after)
            self._after = None
        if not self.enabled or self.idle.asleep:
            return
        delay = max(1, int(self.idle.remaining(time.monotonic()) * 1000))
        self._after = self.root.after(delay, self._on_idle)

    def _on_idle(self) -> None:
        self._after = None
        if self.idle.tick(time.monotonic()):
            self._show()
            return
        self._arm()

    def _show(self) -> None:
        cover = self._cover
        if cover is None:
            return
        current = self.root.focus_get()
        self._prior_focus = None if current is cover else current
        cover.place(x=0, y=0, relwidth=1, relheight=1)
        cover.lift()
        self.root.update_idletasks()
        try:
            cover.grab_set()
        except tk.TclError:
            pass
        cover.focus_set()
        set_display_power(False)

    def _press(self, _event=None):
        set_display_power(True)
        return 'break'

    def _release(self, _event=None):
        self._wake()
        return 'break'

    def _wake(self) -> None:
        set_display_power(True)
        self.idle.activity(time.monotonic())
        cover = self._cover
        if cover is not None:
            try:
                cover.grab_release()
            except tk.TclError:
                pass
            cover.place_forget()
        prior = self._prior_focus
        self._prior_focus = None
        if prior is not None:
            try:
                prior.focus_set()
            except tk.TclError:
                pass
        self._arm()

    def keep_cover_on_top(self) -> None:
        if self._cover is not None and self.idle.asleep:
            self._cover.lift()


class AgentWindow:
    def __init__(self, root: tk.Tk, context) -> None:
        self.root = root
        self.context = context
        self._busy = False
        base = tkfont.nametofont('TkDefaultFont').copy()
        base.configure(size=8)
        self.font = base
        self.font_b = base.copy()
        self.font_b.configure(weight='bold', size=9)
        self.mode = 'lan'
        self._ssid = ''
        self._seen_ssid = ''
        self._lan = IfConfig()
        self._wlan = IfConfig()
        self._seen_lan = IfConfig()
        self._seen_wlan = IfConfig()
        self._filling = False

        root.title('BIS Druck')
        root.configure(bg=BG)
        root.geometry(f'{WIDTH}x{HEIGHT}')
        root.resizable(False, False)
        if context.fullscreen:
            root.attributes('-fullscreen', True)
        root.protocol('WM_DELETE_WINDOW', self.close)

        self.shell = tk.Frame(root, width=WIDTH, height=HEIGHT, bg=BG)
        self.shell.pack_propagate(False)
        self.shell.pack()

        self.status_page = tk.Frame(self.shell, bg=BG)
        self.settings_page = tk.Frame(self.shell, bg=BG)
        self.wlan_page = tk.Frame(self.shell, bg=BG)
        self._build_status()
        self._build_settings()
        self._build_wlan()
        self.live_lbl = tk.Label(self.shell, text='', font=self.font_b, bg=BG, fg=OK)
        self._seen_poll = 0
        self._live_after: str | None = None
        self._blank = ScreenBlank(root, enabled=bool(context.fullscreen))
        self.show_status()
        self._tick()
        self._watch_poll()

    def close(self) -> None:
        self.context.stop.set()
        self.root.destroy()

    def show_status(self) -> None:
        self._show(self.status_page)

    def show_settings(self) -> None:
        self._fill_connection()
        self._show(self.settings_page)
        if self._busy:
            return
        snapshot = self._snapshot()
        self._set_message('Netzwerk wird gelesen …', MUTED)

        def done(state, error):
            if self._busy or self._snapshot() != snapshot:
                if self.msg_var.get() == 'Netzwerk wird gelesen …':
                    self._set_message('', MUTED)
                return
            self._loaded_network(state, error)

        self._run_bg(self._load_network, done)

    def _show(self, page: tk.Frame) -> None:
        for frame in (self.status_page, self.settings_page, self.wlan_page):
            frame.pack_forget()
        page.pack(fill='both', expand=True)

    def _build_status(self) -> None:
        page = self.status_page
        head = tk.Frame(page, bg=BG)
        head.pack(fill='x', padx=8, pady=(6, 2))
        self.title_var = tk.StringVar(value='—')
        self.title_lbl = tk.Label(
            head, textvariable=self.title_var, font=self.font_b, bg=BG, fg=FG, anchor='w',
        )
        self.title_lbl.pack(side='left', fill='x', expand=True)
        self.clock_var = tk.StringVar(value='--:--')
        tk.Label(
            head, textvariable=self.clock_var, font=self.font, bg=BG, fg=MUTED,
        ).pack(side='right', padx=(0, 14))
        self.agent_var = tk.StringVar(value='Agent: —')
        self.job_var = tk.StringVar(value='Auftrag: —')
        self.printer_var = tk.StringVar(value='Drucker: —')
        self.error_var = tk.StringVar(value='—')
        for var in (self.agent_var, self.job_var):
            tk.Label(page, textvariable=var, font=self.font, bg=BG, fg=FG, anchor='w').pack(fill='x', padx=8)
        tk.Label(
            page, textvariable=self.error_var, font=self.font, bg=BG, fg=BAD,
            anchor='w', justify='left', wraplength=300,
        ).pack(fill='x', padx=8, pady=(2, 4))
        bottom = tk.Frame(page, bg=BG)
        bottom.pack(side='bottom', fill='x')
        tk.Label(
            bottom, textvariable=self.printer_var, font=self.font, bg=BG, fg=FG, anchor='w',
        ).pack(fill='x', padx=8, pady=(0, 2))
        tk.Button(
            bottom, text='Einstellungen', font=self.font_b, command=self.show_settings,
            bg=ACCENT, fg='white', activebackground=ACCENT, activeforeground='white',
        ).pack(fill='x', padx=8, pady=6, ipady=4)

    def _build_settings(self) -> None:
        page = self.settings_page
        self.url_var = tk.StringVar()
        self.token_var = tk.StringVar()
        self.ip_var = tk.StringVar()
        self.mask_var = tk.StringVar()
        self.gw_var = tk.StringVar()
        self.dns_var = tk.StringVar()
        self.dhcp_var = tk.BooleanVar(value=False)
        self.printer_net_var = tk.BooleanVar(value=False)
        self.msg_var = tk.StringVar()
        form = tk.Frame(page, bg=BG)
        form.pack(fill='x', padx=6, pady=2)
        self._row(form, 'Server-URL', self.url_var)
        self._row(form, 'Token', self.token_var)
        modes = tk.Frame(form, bg=BG)
        modes.pack(fill='x', pady=1)
        self.lan_btn = tk.Button(modes, text='LAN', font=self.font_b, command=lambda: self._set_mode('lan'))
        self.wlan_btn = tk.Button(modes, text='WLAN', font=self.font_b, command=lambda: self._set_mode('wlan'))
        self.lan_btn.pack(side='left', expand=True, fill='x', padx=(0, 2), ipady=1)
        self.wlan_btn.pack(side='left', expand=True, fill='x', padx=(2, 0), ipady=1)
        self.printer_chk = tk.Checkbutton(
            form, text='Druckernetz', variable=self.printer_net_var, command=self._on_printer,
            font=self.font, bg=BG, fg=FG, activebackground=BG, activeforeground=FG,
            selectcolor=FIELD, anchor='w', highlightthickness=0,
        )
        self.dhcp_chk = tk.Checkbutton(
            form, text='DHCP', variable=self.dhcp_var, command=self._on_dhcp,
            font=self.font, bg=BG, fg=FG, activebackground=BG, activeforeground=FG,
            selectcolor=FIELD, anchor='w', highlightthickness=0,
        )
        self.printer_chk.pack(fill='x')
        self.dhcp_chk.pack(fill='x')
        self.ip_row, self.ip_entry = self._row(form, 'IP-Adresse', self.ip_var)
        self.mask_row, self.mask_entry = self._row(form, 'Subnetzmaske', self.mask_var)
        self.gw_row, self.gw_entry = self._row(form, 'Gateway', self.gw_var)
        self.dns_row, self.dns_entry = self._row(form, 'DNS-Server', self.dns_var)
        self.msg_lbl = tk.Label(
            page, textvariable=self.msg_var, font=self.font, bg=BG, fg=MUTED,
            anchor='w', justify='left', wraplength=300, height=1,
        )
        self.msg_lbl.pack(fill='x', padx=6)
        buttons = tk.Frame(page, bg=BG)
        buttons.pack(fill='x', padx=6, pady=2)
        tk.Button(buttons, text='Zurück', font=self.font, command=self.show_status).pack(side='left', ipady=2)
        self.netze_btn = tk.Button(buttons, text='Netze', font=self.font, command=self.show_wlan)
        self.netze_btn.pack(side='left', padx=4, ipady=2)
        self.load_btn = tk.Button(buttons, text='Laden', font=self.font, command=self.load_from_env)
        self.load_btn.pack(side='left', padx=4, ipady=2)
        self.save_btn = tk.Button(
            buttons, text='Speichern', font=self.font_b, command=self.save,
            bg=ACCENT, fg='white', activebackground=ACCENT, activeforeground='white',
        )
        self.save_btn.pack(side='right', ipady=2)
        self._set_mode('lan')
        self._lock_address_fields()

    def _build_wlan(self) -> None:
        page = self.wlan_page
        tk.Label(page, text='WLAN', font=self.font_b, bg=BG, fg=FG).pack(anchor='w', padx=6, pady=(4, 0))
        self.ssid_list = tk.Listbox(page, font=self.font, height=6, exportselection=False, bg=FIELD)
        self.ssid_list.pack(fill='both', expand=True, padx=6, pady=2)
        self.pass_var = tk.StringVar()
        self._row(page, 'Passwort', self.pass_var, secret=True)
        self.wlan_msg = tk.StringVar()
        tk.Label(
            page, textvariable=self.wlan_msg, font=self.font, bg=BG, fg=MUTED,
            anchor='w', justify='left', wraplength=300,
        ).pack(fill='x', padx=6)
        buttons = tk.Frame(page, bg=BG)
        buttons.pack(fill='x', padx=6, pady=2)
        tk.Button(buttons, text='Zurück', font=self.font, command=self._back_from_wlan).pack(side='left', ipady=2)
        tk.Button(buttons, text='Suchen', font=self.font, command=self._search_wifi).pack(side='left', padx=4, ipady=2)
        tk.Button(
            buttons, text='Übernehmen', font=self.font_b, command=self._take_ssid,
            bg=ACCENT, fg='white', activebackground=ACCENT, activeforeground='white',
        ).pack(side='right', ipady=2)

    def _row(self, parent, label: str, variable: tk.StringVar, secret: bool = False) -> tuple[tk.Frame, tk.Entry]:
        row = tk.Frame(parent, bg=BG)
        row.pack(fill='x', pady=0)
        tk.Label(row, text=label, font=self.font, bg=BG, fg=FG, width=13, anchor='w').pack(side='left')
        entry = tk.Entry(row, textvariable=variable, font=self.font, bg=FIELD, show='*' if secret else '')
        entry.pack(side='left', fill='x', expand=True)
        return row, entry

    def _printer_on(self) -> bool:
        return self.mode == 'lan' and bool(self.printer_net_var.get())

    def _layout_fields(self) -> None:
        office = not self._printer_on()
        if self.mode == 'lan':
            self.printer_chk.pack(fill='x', before=self.ip_row)
        else:
            self.printer_chk.pack_forget()
        if office:
            self.dhcp_chk.pack(fill='x', before=self.ip_row)
            self.gw_row.pack(fill='x', after=self.mask_row)
            self.dns_row.pack(fill='x', after=self.gw_row)
        else:
            self.dhcp_chk.pack_forget()
            self.gw_row.pack_forget()
            self.dns_row.pack_forget()
        self._lock_address_fields()

    def _lock_address_fields(self) -> None:
        locked = 'disabled' if self.dhcp_var.get() and not self._printer_on() else 'normal'
        for entry in (self.ip_entry, self.mask_entry, self.gw_entry, self.dns_entry):
            entry.configure(state=locked)

    def _on_dhcp(self) -> None:
        if self._filling:
            return
        if self.dhcp_var.get() and not self._printer_on():
            seen = self._seen_lan if self.mode == 'lan' else self._seen_wlan
            self.ip_var.set(seen.ip)
            self.mask_var.set(seen.mask)
            self.gw_var.set(seen.gateway)
            self.dns_var.set(seen.dns)
        self._lock_address_fields()

    def _on_printer(self) -> None:
        if not self._filling:
            self._layout_fields()

    def _form_config(self) -> IfConfig:
        if self._printer_on():
            return IfConfig(
                ip=self.ip_var.get().strip(),
                mask=self.mask_var.get().strip(),
                printer_net=True,
            )
        return IfConfig(
            dhcp=bool(self.dhcp_var.get()),
            ip=self.ip_var.get().strip(),
            mask=self.mask_var.get().strip(),
            gateway=self.gw_var.get().strip(),
            dns=self.dns_var.get().strip(),
        )

    def _stash(self) -> None:
        cfg = self._form_config()
        if self.mode == 'lan':
            self._lan = cfg
        else:
            self._wlan = cfg

    def _fill_side(self) -> None:
        cfg = self._lan if self.mode == 'lan' else self._wlan
        was_filling = self._filling
        self._filling = True
        try:
            self.printer_net_var.set(bool(cfg.printer_net))
            self.dhcp_var.set(bool(cfg.dhcp))
            self.ip_var.set(cfg.ip)
            self.mask_var.set(cfg.mask)
            self.gw_var.set(cfg.gateway)
            self.dns_var.set(cfg.dns)
            self._layout_fields()
        finally:
            self._filling = was_filling

    def _snapshot(self) -> tuple:
        self._stash()
        return (self.mode, self._lan, self._wlan, self._ssid)

    def _set_mode(self, mode: str) -> None:
        if mode != self.mode:
            self._stash()
            self.mode = mode
        on = {'bg': ACCENT, 'fg': 'white', 'activebackground': ACCENT, 'activeforeground': 'white'}
        off = {'bg': '#e4dfd4', 'fg': FG, 'activebackground': '#e4dfd4', 'activeforeground': FG}
        self.lan_btn.configure(**(on if mode == 'lan' else off))
        self.wlan_btn.configure(**(on if mode == 'wlan' else off))
        self.netze_btn.configure(state='normal' if mode == 'wlan' else 'disabled')
        self._fill_side()

    def _set_message(self, text: str, color: str = MUTED) -> None:
        self.msg_var.set(text)
        self.msg_lbl.configure(fg=color)

    def _fill_connection(self) -> None:
        cfg = self.context.config
        self.url_var.set(cfg.base_url)
        self.token_var.set('')

    def _server_display_name(self) -> str:
        url = (self.context.config.base_url or '').strip()
        if not url:
            return 'Nicht eingerichtet'
        host = urlparse(url).netloc
        return host or url

    def _set_title(self, text: str, color: str) -> None:
        self.title_var.set(text)
        self.title_lbl.configure(fg=color)

    def _tick(self) -> None:
        self.clock_var.set(time.strftime('%H:%M'))
        if self.context.lock_state == 'busy':
            self._set_title('Dienst läuft bereits', BAD)
            self.agent_var.set('Bitte den Dienst beenden.')
            self.job_var.set('Auftrag: —')
            self.printer_var.set('Drucker: —')
            self.error_var.set('Es wird nicht ein zweites Mal gedruckt.')
        elif self.context.lock_state == 'error':
            self._set_title('Sperre nicht möglich', BAD)
            self.agent_var.set('Lock-Datei nicht beschreibbar.')
            self.job_var.set('Auftrag: —')
            self.printer_var.set('Drucker: —')
            self.error_var.set('Es wird nicht gedruckt.')
        else:
            snap = self.context.status.snapshot()
            name = self._server_display_name()
            if not self.context.config.ready and snap.server_ok is None:
                self._set_title(name, BAD)
            elif snap.server_ok is True:
                self._set_title(name, OK)
            elif snap.server_ok is False:
                self._set_title(name, BAD)
            else:
                self._set_title(name, MUTED)
            agent_name = snap.agent_name or '—'
            self.agent_var.set(f'Agent: {agent_name}')
            if snap.last_job_id is None:
                self.job_var.set('Auftrag: —')
            else:
                result = 'OK' if snap.last_result == 'ok' else 'Fehler'
                self.job_var.set(f'Auftrag: #{snap.last_job_id} {result}')
            self.printer_var.set(f'Drucker: {snap.last_printer or "—"}')
            self.error_var.set(snap.last_error or '—')
        self.root.after(1000, self._tick)

    def _watch_poll(self) -> None:
        seq = self.context.status.poll_seq()
        if seq != self._seen_poll:
            self._seen_poll = seq
            if seq:
                self._show_live()
        self.root.after(POLL_WATCH_MS, self._watch_poll)

    def _show_live(self) -> None:
        self.live_lbl.configure(text='●')
        self.live_lbl.place(relx=1.0, x=-4, y=6, anchor='ne')
        self.live_lbl.lift()
        self._blank.keep_cover_on_top()
        if self._live_after is not None:
            self.root.after_cancel(self._live_after)
        self._live_after = self.root.after(LIVE_MS, self._hide_live)

    def _hide_live(self) -> None:
        self._live_after = None
        self.live_lbl.place_forget()

    def _run_bg(self, work, done) -> None:
        def runner():
            try:
                result = work()
                error = None
            except Exception as exc:
                result = None
                error = exc
            self.root.after(0, lambda: done(result, error))
        threading.Thread(target=runner, daemon=True).start()

    def _load_network(self):
        return self.context.backend.read()

    def _loaded_network(self, state, error) -> None:
        if error is not None:
            self._set_message(str(error), BAD)
            return
        self._apply_state(state)
        self._set_message('', MUTED)

    def _apply_state(self, state: NetworkState) -> None:
        self._filling = True
        try:
            self._lan = state.lan
            self._wlan = state.wlan
            self._seen_lan = state.lan
            self._seen_wlan = state.wlan
            self._ssid = state.ssid
            self._seen_ssid = state.ssid
            self._fill_side()
        finally:
            self._filling = False

    def _apply_state_for_save(self, password: str) -> NetworkState:
        """Beim Speichern: unveraendertes WLAN ohne Passwort nicht neu verbinden."""
        lan = self._lan
        wlan = self._wlan
        ssid = self._ssid
        if (
            not password
            and wlan == self._seen_wlan
            and ssid == self._seen_ssid
        ):
            wlan = IfConfig()
            ssid = ''
        return NetworkState(lan=lan, wlan=wlan, ssid=ssid)

    def _current_network_state(self) -> NetworkState:
        self._stash()
        return NetworkState(lan=self._lan, wlan=self._wlan, ssid=self._ssid)

    def show_wlan(self) -> None:
        if self.mode != 'wlan':
            return
        self._show(self.wlan_page)
        self._search_wifi()

    def _search_wifi(self) -> None:
        self.wlan_msg.set('Suche …')
        self.ssid_list.delete(0, 'end')

        def work():
            return self.context.backend.scan()

        def done(names, error):
            if error is not None:
                self.wlan_msg.set(str(error))
                return
            for name in names or []:
                self.ssid_list.insert('end', name)
            if self._ssid:
                names = list(self.ssid_list.get(0, 'end'))
                if self._ssid in names:
                    self.ssid_list.selection_set(names.index(self._ssid))
            self.wlan_msg.set('' if names else 'Kein Netz gefunden.')

        self._run_bg(work, done)

    def _take_ssid(self) -> None:
        selected = self.ssid_list.curselection()
        if not selected:
            self.wlan_msg.set('Bitte ein WLAN wählen.')
            return
        self._ssid = self.ssid_list.get(selected[0])
        self._back_from_wlan()
        self._set_message(f'WLAN: {self._ssid}', MUTED)

    def _back_from_wlan(self) -> None:
        self._show(self.settings_page)

    def _validate_network(self, state: NetworkState, *, require_wlan_for_printer: bool = True) -> str:
        lan = state.lan
        wlan = state.wlan
        if lan.printer_net:
            try:
                validate_printer(lan.ip, lan.mask)
            except NetworkError as exc:
                return str(exc)
            if require_wlan_for_printer and wlan.is_empty():
                return 'Für das Druckernetz braucht das WLAN einen Zugang.'
        elif not lan.is_empty() and not lan.dhcp:
            try:
                validate_static(lan.ip, lan.mask, lan.gateway, lan.dns)
            except NetworkError as exc:
                return str(exc)
        if not wlan.is_empty():
            if not wlan.dhcp:
                try:
                    validate_static(wlan.ip, wlan.mask, wlan.gateway, wlan.dns)
                except NetworkError as exc:
                    return str(exc)
            if not state.ssid:
                return 'Bitte ein WLAN wählen.'
        return ''

    def _set_net_busy(self, busy: bool) -> None:
        self._busy = busy
        state = 'disabled' if busy else 'normal'
        self.save_btn.configure(state=state)
        self.load_btn.configure(state=state)

    def _apply_env_network(self, net, *, prefer_lan: bool = False) -> None:
        if prefer_lan or (lan_configured(net.state.lan) and self.mode != 'lan'):
            self.mode = 'lan'
        elif wlan_configured(net.state.wlan, net.state.ssid) and not lan_configured(net.state.lan):
            self.mode = 'wlan'
        self._apply_state(net.state)
        # Modus-Buttons und LAN-Checkbox (Druckernetz) explizit aktualisieren.
        self._set_mode(self.mode)
        self.pass_var.set(net.password)
        if net.state.ssid:
            self._set_message(f'WLAN: {net.state.ssid}', MUTED)

    def load_from_env(self) -> None:
        if self._busy:
            return
        try:
            loaded = load_network_config(self.context.env_path)
        except OSError as exc:
            self._set_message(str(exc), BAD)
            return
        file_has_lan = lan_configured(loaded.state.lan)
        file_has_wlan = wlan_configured(loaded.state.wlan, loaded.state.ssid)
        if not file_has_lan and not file_has_wlan:
            self._set_message('Keine Netzwerte in der Datei.', MUTED)
            return
        # Formular: gesetzte Env-Seiten mergen, Rest (z. B. WLAN) behalten.
        display = merge_network_config(
            loaded,
            self._current_network_state(),
            self.pass_var.get(),
        )
        self._apply_env_network(display, prefer_lan=file_has_lan)
        # Anwenden: nur Seiten aus der Datei; leere Seite = unveraendert.
        apply_state = NetworkState(
            lan=loaded.state.lan if file_has_lan else IfConfig(),
            wlan=loaded.state.wlan if file_has_wlan else IfConfig(),
            ssid=loaded.state.ssid if file_has_wlan else '',
        )
        password = loaded.password if file_has_wlan else ''
        # Beim Laden: fehlendes WLAN in der Datei = bestehendes WLAN bleibt.
        reason = self._validate_network(apply_state, require_wlan_for_printer=False)
        if reason:
            self._set_message(reason, BAD)
            return
        self._set_net_busy(True)
        self._set_message('Wird angewendet …', MUTED)

        def work():
            allowed, deny = self.context.backend.can_apply()
            if not allowed:
                return deny, None
            self.context.backend.apply(apply_state, password)
            try:
                fresh = self.context.backend.read()
            except NetworkError:
                fresh = None
            return '', fresh

        def done(result, error):
            self._set_net_busy(False)
            if error is not None:
                self._set_message(str(error), BAD)
                return
            text, fresh = result if isinstance(result, tuple) else (result, None)
            if fresh is not None:
                self._apply_state(fresh)
            if text:
                self._set_message(text, BAD)
                return
            self.pass_var.set('')
            self._set_message('Aus Datei angewendet.', OK)

        self._run_bg(work, done)

    def save(self) -> None:
        if self._busy:
            return
        url = self.url_var.get().strip().rstrip('/')
        typed_token = self.token_var.get().strip()
        token = typed_token or self.context.config.token
        if not is_base_url(url):
            self._set_message('Server-URL ist ungültig.', BAD)
            return
        if not token:
            self._set_message('Token fehlt.', BAD)
            return
        self._stash()
        persist_state = NetworkState(lan=self._lan, wlan=self._wlan, ssid=self._ssid)
        password = self.pass_var.get()
        apply_state = self._apply_state_for_save(password)
        # Formular pruefen (inkl. Druckernetz+WLAN); Anwenden kann WLAN unveraendert lassen.
        reason = self._validate_network(persist_state)
        if reason:
            self._set_message(reason, BAD)
            return
        persist_password = password if password else None
        self._set_net_busy(True)
        self._set_message('Wird gespeichert …', MUTED)

        def work():
            save_connection(self.context.env_path, url, token)
            save_network(self.context.env_path, persist_state, persist_password)
            cfg = AgentConfig(
                base_url=url,
                token=token,
                poll_timeout=self.context.config.poll_timeout,
                heartbeat_every=self.context.config.heartbeat_every,
                log_file=self.context.config.log_file,
                fullscreen=self.context.config.fullscreen,
            )
            self.context.replace_config(cfg)
            allowed, deny = self.context.backend.can_apply()
            if not allowed:
                return deny, None
            self.context.backend.apply(apply_state, password)
            try:
                fresh = self.context.backend.read()
            except NetworkError:
                fresh = None
            return '', fresh

        def done(result, error):
            self._set_net_busy(False)
            if error is None or isinstance(error, NetworkError):
                self.token_var.set('')
                self.context.ensure_loop()
            if error is not None:
                self._set_message(str(error), BAD)
                return
            text, fresh = result if isinstance(result, tuple) else (result, None)
            if fresh is not None:
                self._apply_state(fresh)
            if text:
                self._set_message(f'Zugang gespeichert. {text}', BAD)
                return
            self.pass_var.set('')
            self._set_message('Gespeichert.', OK)

        self._run_bg(work, done)


def run_ui(context) -> int:
    try:
        root = tk.Tk()
    except tk.TclError:
        print(
            'FEHLER: Kein Bildschirm verfuegbar. Als Dienst: python print_agent.py --service',
            flush=True,
        )
        return 2
    window = AgentWindow(root, context)
    if context.lock_ok and not context.config.ready:
        window.show_settings()
    elif context.lock_ok:
        context.ensure_loop()
    root.mainloop()
    return 0
