import calendar
import ctypes
import json
import math
import os
import sys
import time
import uuid
import winreg
from datetime import date, datetime, timedelta
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

import psutil
import pystray
from PIL import Image, ImageDraw

APP_NAME = "GameTimeTracker"
APP_VERSION = "v2.0.0"
DATA_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")), APP_NAME)
DATA_FILE = os.path.join(DATA_DIR, "games.json")
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

# Cores inspiradas no NX Activity Log
BG_MAIN = "#141518"
BG_PANEL = "#1b1d22"
BG_CARD = "#20232a"
BG_CARD_HOVER = "#272b34"
BORDER_COLOR = "#343842"
ACCENT_CYAN = "#00f5c4"
ACCENT_DIM = "#0d8a72"
TEXT_PRIMARY = "#f2f4f8"
TEXT_MUTED = "#9aa0ac"
COLOR_WARN = "#f59e0b"
COLOR_DANGER = "#ef4444"

# Win32 API via ctypes
user32 = ctypes.windll.user32
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.IsIconic.argtypes = [ctypes.c_void_p]
user32.IsIconic.restype = ctypes.c_bool
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
user32.IsWindowVisible.restype = ctypes.c_bool
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]


def get_active_process_info():
    """Retorna (pid, caminho_normalizado, nome_exe) da janela ativa e não minimizada."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None, None, None
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        return None, None, None

    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == 0:
        return None, None, None

    try:
        proc = psutil.Process(pid.value)
        exe_name = proc.name().lower()
        try:
            exe_path = os.path.normcase(os.path.abspath(proc.exe()))
        except (psutil.AccessDenied, psutil.ZombieProcess):
            exe_path = None
        return pid.value, exe_path, exe_name
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None, None, None


def format_long_duration(seconds: float) -> str:
    total = int(seconds)
    if total <= 0:
        return "0 minutos"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if hours > 0:
        parts.append(f"{hours} hora" if hours == 1 else f"{hours} horas")
    if minutes > 0:
        parts.append(f"{minutes} minuto" if minutes == 1 else f"{minutes} minutos")
    if not parts:
        parts.append(f"{secs} segundo" if secs == 1 else f"{secs} segundos")
    return " e ".join(parts)


def format_short_duration(seconds: float) -> str:
    total = int(seconds)
    if total <= 0:
        return "0s"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def format_date_br(iso_str: str | None) -> str:
    if not iso_str or iso_str == "---":
        return "---"
    try:
        d = date.fromisoformat(iso_str[:10])
        months = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
        return f"{d.day:02d} {months[d.month - 1]} {d.year}"
    except ValueError:
        return iso_str


def badge_color_for_name(name: str) -> str:
    palette = ["#0ea5e9", "#8b5cf6", "#ec4899", "#f97316", "#10b981", "#eab308", "#6366f1", "#14b8a6"]
    idx = sum(ord(c) for c in name) % len(palette)
    return palette[idx]


def create_tray_icon_image() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (20, 21, 24, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, outline=(0, 245, 196, 255), width=4)
    draw.polygon([(24, 18), (48, 32), (24, 46)], fill=(0, 245, 196, 255))
    return img


def get_startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --minimized'
    script_path = os.path.abspath(__file__)
    pythonw = sys.executable.replace("python.exe", "pythonw.exe")
    exe = pythonw if os.path.exists(pythonw) else sys.executable
    return f'"{exe}" "{script_path}" --minimized'


def is_startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def set_startup_enabled(enabled: bool):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, get_startup_command())
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


class ActivityBarChart(tk.Frame):
    """Gráfico de barras estilo NX Activity Log com alternância Semana / Mês / Ano."""

    def __init__(self, parent, on_period_change=None):
        super().__init__(parent, bg=BG_MAIN)
        self.on_period_change = on_period_change
        self.mode = "month"  # "week", "month", "year"
        self.ref_date = date.today()
        self._last_daily_map: dict[str, float] = {}

        # Barra de controles do período
        ctrl = tk.Frame(self, bg=BG_MAIN)
        ctrl.pack(fill="x", pady=(0, 6))

        # Botões Semana / Mês / Ano
        mode_frame = tk.Frame(ctrl, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        mode_frame.pack(side="left")

        self.mode_buttons = {}
        for key, label in [("week", "Semana"), ("month", "Mês"), ("year", "Ano")]:
            btn = tk.Button(
                mode_frame,
                text=label,
                bd=0,
                padx=10,
                pady=3,
                font=("Segoe UI", 8, "bold"),
                cursor="hand2",
                command=lambda k=key: self.set_mode(k),
            )
            btn.pack(side="left")
            self.mode_buttons[key] = btn

        # Navegação < Período >
        nav = tk.Frame(ctrl, bg=BG_MAIN)
        nav.pack(side="right")

        tk.Button(
            nav, text="◀", bg=BG_PANEL, fg=TEXT_PRIMARY, bd=0, padx=8, pady=2,
            activebackground=BG_CARD_HOVER, activeforeground=ACCENT_CYAN,
            cursor="hand2", command=lambda: self.shift_period(-1),
        ).pack(side="left", padx=4)

        self.period_label = tk.Label(nav, text="", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 11, "bold"), width=24)
        self.period_label.pack(side="left", padx=4)

        tk.Button(
            nav, text="▶", bg=BG_PANEL, fg=TEXT_PRIMARY, bd=0, padx=8, pady=2,
            activebackground=BG_CARD_HOVER, activeforeground=ACCENT_CYAN,
            cursor="hand2", command=lambda: self.shift_period(1),
        ).pack(side="left", padx=4)

        self.subtitle_label = tk.Label(self, text="Tempo de jogo (em horas)", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 8))
        self.subtitle_label.pack(anchor="e", pady=(0, 2))

        self.canvas = tk.Canvas(self, bg=BG_MAIN, highlightthickness=0, height=215)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self._redraw())

        self._update_mode_buttons()

    def _update_mode_buttons(self):
        for k, btn in self.mode_buttons.items():
            if k == self.mode:
                btn.config(bg=ACCENT_CYAN, fg="#0b1412")
            else:
                btn.config(bg=BG_PANEL, fg=TEXT_MUTED)

    def set_mode(self, mode: str):
        self.mode = mode
        self.ref_date = date.today()
        self._update_mode_buttons()
        self._redraw()
        if self.on_period_change:
            self.on_period_change()

    def shift_period(self, delta: int):
        if self.mode == "week":
            self.ref_date = self.ref_date + timedelta(days=7 * delta)
        elif self.mode == "month":
            m = self.ref_date.month - 1 + delta
            y = self.ref_date.year + m // 12
            m = m % 12 + 1
            self.ref_date = date(y, m, 1)
        else:
            self.ref_date = date(self.ref_date.year + delta, 1, 1)
        self._redraw()
        if self.on_period_change:
            self.on_period_change()

    def get_period_dates(self) -> tuple[date, date]:
        if self.mode == "week":
            start = self.ref_date - timedelta(days=self.ref_date.weekday())
            end = start + timedelta(days=6)
            return start, end
        elif self.mode == "month":
            start = date(self.ref_date.year, self.ref_date.month, 1)
            days = calendar.monthrange(self.ref_date.year, self.ref_date.month)[1]
            end = date(self.ref_date.year, self.ref_date.month, days)
            return start, end
        else:
            return date(self.ref_date.year, 1, 1), date(self.ref_date.year, 12, 31)

    def update_data(self, daily_map: dict[str, float]):
        self._last_daily_map = daily_map
        self._redraw()

    def _build_buckets(self) -> tuple[str, list[tuple[str, float, bool]]]:
        months_pt = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
        months_short = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
        buckets: list[tuple[str, float, bool]] = []  # (label, seconds, show_tick_label)

        if self.mode == "week":
            start, end = self.get_period_dates()
            title = f"{start.day:02d}/{start.month:02d} – {end.day:02d}/{end.month:02d}/{end.year}"
            weekdays = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
            for i in range(7):
                d = start + timedelta(days=i)
                secs = self._last_daily_map.get(d.isoformat(), 0.0)
                buckets.append((f"{weekdays[i]} {d.day}", secs, True))
        elif self.mode == "month":
            y, m = self.ref_date.year, self.ref_date.month
            title = f"{months_pt[m - 1]} {y}"
            days = calendar.monthrange(y, m)[1]
            for day in range(1, days + 1):
                d_str = f"{y:04d}-{m:02d}-{day:02d}"
                secs = self._last_daily_map.get(d_str, 0.0)
                show_tick = (day == 1) or (day % 3 == 1 and day < days)
                buckets.append((str(day), secs, show_tick))
        else:
            y = self.ref_date.year
            title = f"Ano de {y}"
            for m in range(1, 13):
                prefix = f"{y:04d}-{m:02d}-"
                secs = sum(v for k, v in self._last_daily_map.items() if k.startswith(prefix))
                buckets.append((months_short[m - 1], secs, True))

        return title, buckets

    def _redraw(self):
        title, buckets = self._build_buckets()
        self.period_label.config(text=title)

        c = self.canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 100 or h < 80:
            return

        pad_left, pad_right = 42, 16
        pad_top, pad_bottom = 22, 28
        plot_w = w - pad_left - pad_right
        plot_h = h - pad_top - pad_bottom

        hours_list = [b[1] / 3600.0 for b in buckets]
        max_h = max(hours_list) if hours_list else 0.0

        # Escala limpa no eixo Y
        if max_h <= 1.0:
            y_max = 1.0
        elif max_h <= 2.0:
            y_max = 2.0
        elif max_h <= 5.0:
            y_max = 5.0
        elif max_h <= 10.0:
            y_max = 10.0
        else:
            step = 5.0 if max_h <= 25 else 10.0
            y_max = math.ceil(max_h / step) * step

        # Linhas de grade horizontais (5 divisões)
        steps = 5
        for i in range(steps + 1):
            val = (y_max / steps) * i
            y = pad_top + plot_h - (plot_h * (i / steps))
            line_color = "#4b5162" if i == 0 else "#2a2e38"
            c.create_line(pad_left, y, w - pad_right, y, fill=line_color, width=1)
            lbl = f"{val:.1f}" if y_max <= 2 else f"{int(val)}" if val.is_integer() else f"{val:.1f}"
            c.create_text(pad_left - 8, y, text=lbl, fill=TEXT_MUTED, anchor="e", font=("Segoe UI", 8))

        # Eixo Y
        c.create_line(pad_left, pad_top, pad_left, pad_top + plot_h, fill="#4b5162", width=1)

        n = len(buckets)
        if n == 0:
            return

        slot_w = plot_w / n
        bar_w = max(4, min(30, slot_w * 0.56))

        for i, (label, secs, show_tick) in enumerate(buckets):
            cx = pad_left + slot_w * (i + 0.5)
            hrs = secs / 3600.0
            y_base = pad_top + plot_h

            if secs > 0:
                bar_h = max(3, (hrs / y_max) * plot_h)
                y_top = y_base - bar_h
                c.create_rectangle(cx - bar_w / 2, y_top, cx + bar_w / 2, y_base, fill=ACCENT_CYAN, outline="")

                # Rótulo no topo da barra
                if hrs >= 0.1:
                    val_txt = f"{hrs:.1f}"
                elif secs >= 60:
                    val_txt = f"{int(secs // 60)}m"
                else:
                    val_txt = f"{int(secs)}s"

                # Em modo mês (31 barras), exibe texto apenas se couber ou para valores maiores
                if n <= 14 or slot_w >= 18 or hrs >= 0.1:
                    c.create_text(cx, y_top - 8, text=val_txt, fill=ACCENT_CYAN, font=("Segoe UI", 7, "bold"))

            if show_tick:
                c.create_text(cx, y_base + 13, text=label, fill=TEXT_MUTED, font=("Segoe UI", 8))


class GameTimeTrackerApp:
    def __init__(self, start_minimized: bool = False):
        self.root = tk.Tk()
        self.root.title("Game Activity Log")
        self.root.geometry("980x600")
        self.root.minsize(820, 520)
        self.root.configure(bg=BG_MAIN)

        self.games: dict[str, dict] = {}
        self.settings = {"minimize_to_tray": True}

        # Controle de sessão em andamento por jogo (evita contar Alt+Tab como nova sessão)
        self.game_active_pids: dict[str, int] = {}
        self.active_game_id: str | None = None
        self.last_tick = time.monotonic()
        self.ticks_since_save = 0
        self.ticks_since_ui_refresh = 0
        self.tray_icon: pystray.Icon | None = None

        self.current_view = "recent"  # "recent", "all", "detail", "settings"
        self.selected_game_id: str | None = None
        self.sort_mode = "most_played"

        self._load_data()
        self._build_layout()
        self._setup_tray()
        self.show_view("recent")

        self.root.bind("<Unmap>", self._on_unmap)
        self.root.protocol("WM_DELETE_WINDOW", self.quit_app)

        if start_minimized:
            self.root.withdraw()

        self.root.after(1000, self._tick)

    # ---------------- Persistência e Migração ----------------
    def _load_data(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if not os.path.exists(DATA_FILE):
            return
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.settings.update(data.get("settings", {}))
            for raw in data.get("games", []):
                g = dict(raw)
                g.setdefault("total_seconds", 0.0)
                g.setdefault("last_played", "---")
                g.setdefault("paused", False)
                g.setdefault("daily_seconds", {})
                g.setdefault("sessions", [])
                g.setdefault("first_played", "---")
                g.setdefault("metadata", {"cover_path": None, "hltb_main_hours": None, "tgdb_id": None})

                # Migra dados antigos da v1.0 se existiam sem histórico diário/sessões
                if g["total_seconds"] > 0 and not g["sessions"] and g["last_played"] != "---":
                    day_iso = g["last_played"][:10]
                    g["first_played"] = day_iso
                    g["daily_seconds"][day_iso] = g["total_seconds"]
                    g["sessions"].append({"start": f"{day_iso}T12:00:00", "duration": g["total_seconds"]})

                self.games[g["id"]] = g
        except Exception as e:
            messagebox.showwarning("Aviso", f"Erro ao carregar dados salvos:\n{e}")

    def _save_data(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        payload = {"version": 2, "settings": self.settings, "games": list(self.games.values())}
        tmp_file = DATA_FILE + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(tmp_file, DATA_FILE)

    # ---------------- Layout Principal ----------------
    def _build_layout(self):
        # Header superior (igual NX Activity Log)
        header = tk.Frame(self.root, bg=BG_MAIN, height=58)
        header.pack(fill="x", padx=22, pady=(12, 4))
        header.pack_propagate(False)

        # Ícone estilizado + Título
        badge = tk.Label(header, text="NX", bg=ACCENT_CYAN, fg="#0b1412", font=("Segoe UI", 10, "bold"), width=3, pady=3)
        badge.pack(side="left", padx=(0, 12))

        tk.Label(header, text="Atividade de Jogos", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 15, "bold")).pack(side="left")

        self.live_badge = tk.Label(header, text="● IDLE", fg=TEXT_MUTED, bg=BG_PANEL, padx=10, pady=3, font=("Consolas", 9, "bold"))
        self.live_badge.pack(side="left", padx=14)

        tk.Button(
            header, text="+ Adicionar Jogo", bg=ACCENT_CYAN, fg="#0b1412",
            activebackground="#4df8d6", bd=0, padx=12, pady=5,
            font=("Segoe UI", 9, "bold"), cursor="hand2", command=self.add_game,
        ).pack(side="right", padx=(12, 0))

        self.header_total_label = tk.Label(header, text="Tempo Total: 0 minutos", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 10))
        self.header_total_label.pack(side="right")

        # Linha divisória horizontal
        tk.Frame(self.root, bg=BORDER_COLOR, height=1).pack(fill="x", padx=22, pady=(0, 8))

        # Corpo: Sidebar esquerda + Área de conteúdo
        body = tk.Frame(self.root, bg=BG_MAIN)
        body.pack(fill="both", expand=True, padx=22, pady=(4, 14))

        # Sidebar
        self.sidebar = tk.Frame(body, bg=BG_MAIN, width=200)
        self.sidebar.pack(side="left", fill="y", padx=(0, 18))
        self.sidebar.pack_propagate(False)

        self.nav_items = {}
        self._create_nav_item("recent", "Atividade Recente")
        self._create_nav_item("all", "Todas as Atividades")
        tk.Frame(self.sidebar, bg=BORDER_COLOR, height=1).pack(fill="x", pady=12, padx=6)
        self._create_nav_item("settings", "Configurações")

        # Container dinâmico à direita
        self.content = tk.Frame(body, bg=BG_MAIN)
        self.content.pack(side="left", fill="both", expand=True)

        self._update_header_totals()

    def _create_nav_item(self, key: str, label: str):
        row = tk.Frame(self.sidebar, bg=BG_MAIN, cursor="hand2")
        row.pack(fill="x", pady=4)
        bar = tk.Frame(row, bg=BG_MAIN, width=4, height=32)
        bar.pack(side="left", fill="y")
        lbl = tk.Label(row, text=label, fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 11), anchor="w", padx=12, pady=6)
        lbl.pack(side="left", fill="x", expand=True)

        for w in (row, bar, lbl):
            w.bind("<Button-1>", lambda e, k=key: self.show_view(k))
        self.nav_items[key] = (bar, lbl)

    def _update_nav_highlight(self):
        active_key = "all" if self.current_view == "detail" else self.current_view
        for k, (bar, lbl) in self.nav_items.items():
            if k == active_key:
                bar.config(bg=ACCENT_CYAN)
                lbl.config(fg=ACCENT_CYAN, font=("Segoe UI", 11, "bold"))
            else:
                bar.config(bg=BG_MAIN)
                lbl.config(fg=TEXT_MUTED, font=("Segoe UI", 11))

    def _clear_content(self):
        for child in self.content.winfo_children():
            child.destroy()

    def _make_scrollable(self, parent) -> tk.Frame:
        canvas = tk.Canvas(parent, bg=BG_MAIN, highlightthickness=0)
        scrollbar = tk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG_MAIN)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win_id, width=e.width))
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        def _on_wheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        canvas.bind_all("<MouseWheel>", _on_wheel)
        return inner

    def _update_header_totals(self):
        total = sum(g["total_seconds"] for g in self.games.values())
        self.header_total_label.config(text=f"Tempo Total: {format_long_duration(total)}")

    # ---------------- Views ----------------
    def show_view(self, view_name: str, game_id: str | None = None):
        self.current_view = view_name
        if game_id is not None:
            self.selected_game_id = game_id
        self._update_nav_highlight()
        self._clear_content()

        if view_name == "recent":
            self._render_recent_view()
        elif view_name == "all":
            self._render_all_activity_view()
        elif view_name == "detail":
            self._render_detail_view()
        elif view_name == "settings":
            self._render_settings_view()

    # 1) ATIVIDADE RECENTE
    def _render_recent_view(self):
        self.recent_chart = ActivityBarChart(self.content, on_period_change=self._refresh_recent_titles)
        self.recent_chart.pack(fill="x", pady=(0, 10))

        # Soma diária global de todos os jogos
        global_daily: dict[str, float] = {}
        for g in self.games.values():
            for d_str, secs in g.get("daily_seconds", {}).items():
                global_daily[d_str] = global_daily.get(d_str, 0.0) + secs
        self.recent_chart.update_data(global_daily)

        # Cabeçalho "Títulos Jogados"
        sec_hdr = tk.Frame(self.content, bg=BG_MAIN)
        sec_hdr.pack(fill="x", pady=(4, 6))
        tk.Frame(sec_hdr, bg=TEXT_MUTED, width=3, height=16).pack(side="left", padx=(0, 8))
        tk.Label(sec_hdr, text="Títulos Jogados no Período", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 11, "bold")).pack(side="left")

        list_wrap = tk.Frame(self.content, bg=BG_MAIN)
        list_wrap.pack(fill="both", expand=True)
        self.recent_titles_frame = self._make_scrollable(list_wrap)
        self._refresh_recent_titles()

    def _refresh_recent_titles(self):
        if self.current_view != "recent":
            return
        for c in self.recent_titles_frame.winfo_children():
            c.destroy()

        start, end = self.recent_chart.get_period_dates()
        items = []
        for g in self.games.values():
            period_secs = 0.0
            for d_str, secs in g.get("daily_seconds", {}).items():
                try:
                    d = date.fromisoformat(d_str)
                    if start <= d <= end:
                        period_secs += secs
                except ValueError:
                    pass
            if period_secs > 0:
                items.append((g, period_secs))

        items.sort(key=lambda x: x[1], reverse=True)

        if not items:
            msg = "Nenhum jogo adicionado ainda. Clique em '+ Adicionar Jogo' para começar." if not self.games else "Nenhuma atividade registrada neste período."
            tk.Label(self.recent_titles_frame, text=msg, fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 10)).pack(anchor="w", pady=16)
            return

        for g, secs in items:
            self._create_game_row(
                self.recent_titles_frame,
                g,
                subtitle_cyan=f"Jogado por {format_long_duration(secs)}",
                subtitle_muted=f"Total geral: {format_short_duration(g['total_seconds'])}",
                right_top="",
                right_bottom=f"{len(g['sessions'])} sessões",
            )

    # 2) TODAS AS ATIVIDADES
    def _render_all_activity_view(self):
        top = tk.Frame(self.content, bg=BG_MAIN)
        top.pack(fill="x", pady=(0, 10))

        tk.Label(top, text="Todos os Jogos", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 12, "bold")).pack(side="left")

        sort_box = tk.Frame(top, bg=BG_MAIN)
        sort_box.pack(side="right")
        tk.Label(sort_box, text="Ordenar:", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 9)).pack(side="left", padx=(0, 6))

        for key, label in [("most_played", "Mais Jogado"), ("recent", "Recente"), ("sessions", "Sessões"), ("name", "Nome")]:
            active = self.sort_mode == key
            tk.Button(
                sort_box, text=label, bd=0, padx=8, pady=3, font=("Segoe UI", 8, "bold"), cursor="hand2",
                bg=ACCENT_CYAN if active else BG_PANEL,
                fg="#0b1412" if active else TEXT_MUTED,
                command=lambda k=key: self._set_sort(k),
            ).pack(side="left", padx=2)

        wrap = tk.Frame(self.content, bg=BG_MAIN)
        wrap.pack(fill="both", expand=True)
        inner = self._make_scrollable(wrap)

        games_list = list(self.games.values())
        if not games_list:
            tk.Label(inner, text="Nenhum jogo cadastrado. Clique em '+ Adicionar Jogo' no topo.", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 10)).pack(anchor="w", pady=20)
            return

        if self.sort_mode == "most_played":
            games_list.sort(key=lambda x: x["total_seconds"], reverse=True)
        elif self.sort_mode == "recent":
            games_list.sort(key=lambda x: x["last_played"], reverse=True)
        elif self.sort_mode == "sessions":
            games_list.sort(key=lambda x: len(x["sessions"]), reverse=True)
        else:
            games_list.sort(key=lambda x: x["name"].lower())

        for idx, g in enumerate(games_list, start=1):
            n_sess = len(g["sessions"])
            sess_txt = "1 sessão" if n_sess == 1 else f"{n_sess} sessões"
            status_tag = " [PAUSADO]" if g["paused"] else (" [JOGANDO]" if self.active_game_id == g["id"] else "")
            self._create_game_row(
                inner,
                g,
                subtitle_cyan=f"Jogado por {format_long_duration(g['total_seconds'])}",
                subtitle_muted=f"Última jogada: {format_date_br(g['last_played'])}{status_tag}",
                right_top=f"#{idx}",
                right_bottom=sess_txt,
            )

    def _set_sort(self, mode: str):
        self.sort_mode = mode
        self.show_view("all")

    def _create_game_row(self, parent, g: dict, subtitle_cyan: str, subtitle_muted: str, right_top: str, right_bottom: str):
        card = tk.Frame(parent, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, cursor="hand2")
        card.pack(fill="x", pady=4)

        # Mini ícone quadrado estilo Switch (pronto para receber capa na v2)
        initials = "".join(w[0].upper() for w in g["name"].split()[:2]) or g["name"][:2].upper()
        icon_lbl = tk.Label(
            card, text=initials, bg=badge_color_for_name(g["name"]), fg="#ffffff",
            font=("Segoe UI", 12, "bold"), width=4, height=2,
        )
        icon_lbl.pack(side="left", padx=10, pady=8)

        mid = tk.Frame(card, bg=BG_CARD)
        mid.pack(side="left", fill="both", expand=True, pady=6)

        lbl_name = tk.Label(mid, text=g["name"], fg=TEXT_PRIMARY, bg=BG_CARD, font=("Segoe UI", 11, "bold"), anchor="w")
        lbl_name.pack(fill="x")
        lbl_cyan = tk.Label(mid, text=subtitle_cyan, fg=ACCENT_CYAN, bg=BG_CARD, font=("Segoe UI", 9), anchor="w")
        lbl_cyan.pack(fill="x")
        lbl_muted = tk.Label(mid, text=subtitle_muted, fg=TEXT_MUTED, bg=BG_CARD, font=("Segoe UI", 8), anchor="w")
        lbl_muted.pack(fill="x")

        right = tk.Frame(card, bg=BG_CARD)
        right.pack(side="right", padx=14, pady=8)
        lbl_rt = tk.Label(right, text=right_top, fg=TEXT_MUTED, bg=BG_CARD, font=("Segoe UI", 10, "bold"), anchor="e")
        lbl_rt.pack(anchor="e")
        lbl_rb = tk.Label(right, text=right_bottom, fg=TEXT_MUTED, bg=BG_CARD, font=("Segoe UI", 9), anchor="e")
        lbl_rb.pack(anchor="e", pady=(8, 0))

        widgets = [card, icon_lbl, mid, lbl_name, lbl_cyan, lbl_muted, right, lbl_rt, lbl_rb]
        gid = g["id"]

        def on_enter(_):
            card.config(highlightbackground=ACCENT_CYAN, bg=BG_CARD_HOVER)
            for w in (mid, lbl_name, lbl_cyan, lbl_muted, right, lbl_rt, lbl_rb):
                w.config(bg=BG_CARD_HOVER)

        def on_leave(_):
            card.config(highlightbackground=BORDER_COLOR, bg=BG_CARD)
            for w in (mid, lbl_name, lbl_cyan, lbl_muted, right, lbl_rt, lbl_rb):
                w.config(bg=BG_CARD)

        for w in widgets:
            w.bind("<Enter>", on_enter)
            w.bind("<Leave>", on_leave)
            w.bind("<Button-1>", lambda e, game_id=gid: self.show_view("detail", game_id))

    # 3) DETALHES DO JOGO (igual Imagem 3 do NX Activity Log)
    def _render_detail_view(self):
        gid = self.selected_game_id
        if not gid or gid not in self.games:
            self.show_view("all")
            return
        g = self.games[gid]

        # Topo: Botão Voltar + Nome do jogo + Ações
        top = tk.Frame(self.content, bg=BG_MAIN)
        top.pack(fill="x", pady=(0, 10))

        tk.Button(
            top, text="◀ Voltar", bg=BG_PANEL, fg=TEXT_PRIMARY, bd=0, padx=10, pady=4,
            font=("Segoe UI", 9, "bold"), cursor="hand2", command=lambda: self.show_view("all"),
        ).pack(side="left", padx=(0, 12))

        tk.Label(top, text=g["name"], fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 13, "bold")).pack(side="left")

        # Botões de gerenciamento do jogo
        actions = tk.Frame(top, bg=BG_MAIN)
        actions.pack(side="right")

        pause_txt = "Retomar" if g["paused"] else "Pausar"
        pause_bg = ACCENT_DIM if g["paused"] else COLOR_WARN
        btn_style = {"bd": 0, "padx": 8, "pady": 4, "font": ("Segoe UI", 8, "bold"), "cursor": "hand2", "fg": "#ffffff"}

        tk.Button(actions, text=pause_txt, bg=pause_bg, command=lambda: self.toggle_pause(gid), **btn_style).pack(side="left", padx=3)
        tk.Button(actions, text="Renomear", bg="#6366f1", command=lambda: self.rename_game(gid), **btn_style).pack(side="left", padx=3)
        tk.Button(actions, text="Resetar", bg="#3b82f6", command=lambda: self.reset_time(gid), **btn_style).pack(side="left", padx=3)
        tk.Button(actions, text="Remover", bg=COLOR_DANGER, command=lambda: self.remove_game(gid), **btn_style).pack(side="left", padx=3)

        # Conteúdo dividido: Esquerda (Gráfico + Sessões) | Direita (Atividade Total)
        split = tk.Frame(self.content, bg=BG_MAIN)
        split.pack(fill="both", expand=True)

        left = tk.Frame(split, bg=BG_MAIN)
        left.pack(side="left", fill="both", expand=True, padx=(0, 16))

        tk.Frame(split, bg=BORDER_COLOR, width=1).pack(side="left", fill="y", pady=6)

        right = tk.Frame(split, bg=BG_MAIN, width=230)
        right.pack(side="left", fill="y", padx=(16, 0))
        right.pack_propagate(False)

        # Gráfico do jogo
        self.detail_chart = ActivityBarChart(left, on_period_change=lambda: self._update_detail_period_total(gid))
        self.detail_chart.pack(fill="x")
        self.detail_chart.update_data(g.get("daily_seconds", {}))

        self.detail_period_total_lbl = tk.Label(left, text="", fg=ACCENT_CYAN, bg=BG_MAIN, font=("Segoe UI", 10, "bold"))
        self.detail_period_total_lbl.pack(anchor="w", pady=(6, 10))
        self._update_detail_period_total(gid)

        # Sessões Recentes do jogo
        sess_hdr = tk.Frame(left, bg=BG_MAIN)
        sess_hdr.pack(fill="x", pady=(2, 4))
        tk.Frame(sess_hdr, bg=TEXT_MUTED, width=3, height=14).pack(side="left", padx=(0, 8))
        tk.Label(sess_hdr, text="Histórico de Sessões", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 10, "bold")).pack(side="left")

        sess_wrap = tk.Frame(left, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        sess_wrap.pack(fill="both", expand=True)
        sess_inner = self._make_scrollable(sess_wrap)

        sessions = list(reversed(g.get("sessions", [])))
        if not sessions:
            tk.Label(sess_inner, text="Nenhuma sessão registrada ainda.", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 9)).pack(anchor="w", padx=10, pady=10)
        else:
            for s in sessions[:30]:
                start_iso = s.get("start", "")
                day_fmt = format_date_br(start_iso)
                hhmm = start_iso[11:16] if len(start_iso) >= 16 else "--:--"
                dur_str = format_long_duration(s.get("duration", 0))
                row = tk.Frame(sess_inner, bg=BG_PANEL)
                row.pack(fill="x", padx=10, pady=3)
                tk.Label(row, text=f"{day_fmt} às {hhmm}", fg=TEXT_PRIMARY, bg=BG_PANEL, font=("Segoe UI", 9)).pack(side="left")
                tk.Label(row, text=dur_str, fg=ACCENT_CYAN, bg=BG_PANEL, font=("Segoe UI", 9, "bold")).pack(side="right")

        # Painel Direito: Atividade Total (All Time Activity)
        tk.Label(right, text="Atividade Total", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 12, "bold")).pack(pady=(6, 16))

        n_sess = len(g.get("sessions", []))
        avg_secs = (g["total_seconds"] / n_sess) if n_sess > 0 else 0.0
        status_str = "PAUSADO" if g["paused"] else ("JOGANDO AGORA" if self.active_game_id == gid else "RASTREANDO")

        stats = [
            ("Tempo Total", format_long_duration(g["total_seconds"])),
            ("Média por Sessão", format_long_duration(avg_secs) if n_sess > 0 else "---"),
            ("Quantidade de Sessões", f"{n_sess} {'vez' if n_sess == 1 else 'vezes'}"),
            ("Primeira Jogada", format_date_br(g.get("first_played", "---"))),
            ("Última Jogada", format_date_br(g.get("last_played", "---"))),
            ("Status", status_str),
        ]

        for title_s, val_s in stats:
            tk.Label(right, text=title_s, fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 10)).pack()
            tk.Label(right, text=val_s, fg=ACCENT_CYAN, bg=BG_MAIN, font=("Segoe UI", 10, "bold"), wraplength=210).pack(pady=(1, 12))

    def _update_detail_period_total(self, gid: str):
        if self.current_view != "detail" or gid not in self.games:
            return
        g = self.games[gid]
        start, end = self.detail_chart.get_period_dates()
        secs = 0.0
        for d_str, v in g.get("daily_seconds", {}).items():
            try:
                d = date.fromisoformat(d_str)
                if start <= d <= end:
                    secs += v
            except ValueError:
                pass
        self.detail_period_total_lbl.config(text=f"Tempo no período: {format_long_duration(secs)}")

    # 4) CONFIGURAÇÕES
    def _render_settings_view(self):
        tk.Label(self.content, text="Configurações", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(0, 14))

        card = tk.Frame(self.content, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        card.pack(fill="x", pady=4)

        self.startup_var = tk.BooleanVar(value=is_startup_enabled())
        tk.Checkbutton(
            card, text="Inicializar com o Windows (abre minimizado)",
            variable=self.startup_var, command=self._on_toggle_startup,
            bg=BG_PANEL, fg=TEXT_PRIMARY, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=ACCENT_CYAN, font=("Segoe UI", 10),
        ).pack(anchor="w", padx=16, pady=(14, 8))

        self.tray_var = tk.BooleanVar(value=self.settings.get("minimize_to_tray", True))
        tk.Checkbutton(
            card, text="Minimizar para a System Tray (desmarque no Winlator se preferir barra normal)",
            variable=self.tray_var, command=self._on_toggle_tray_setting,
            bg=BG_PANEL, fg=TEXT_PRIMARY, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=ACCENT_CYAN, font=("Segoe UI", 10),
        ).pack(anchor="w", padx=16, pady=(4, 14))

        info = tk.Frame(self.content, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        info.pack(fill="x", pady=12)
        tk.Label(info, text="Arquivo de dados salvo em:", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 9)).pack(anchor="w", padx=16, pady=(10, 2))
        tk.Label(info, text=DATA_FILE, fg=ACCENT_CYAN, bg=BG_PANEL, font=("Consolas", 9)).pack(anchor="w", padx=16, pady=(0, 10))
        tk.Label(info, text=f"Versão {APP_VERSION} • Próxima etapa: Capas (TheGamesDB/ScreenScraper) & HowLongToBeat", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 8)).pack(anchor="w", padx=16, pady=(0, 10))

    # ---------------- Ações CRUD ----------------
    def add_game(self):
        filepath = filedialog.askopenfilename(
            title="Selecione o executável do jogo",
            filetypes=[("Executáveis", "*.exe"), ("Todos os arquivos", "*.*")],
        )
        if not filepath:
            return

        norm_path = os.path.normcase(os.path.abspath(filepath))
        exe_name = os.path.basename(filepath).lower()

        for g in self.games.values():
            if g["exe_path"] == norm_path:
                messagebox.showinfo("Já cadastrado", f"'{g['name']}' já está na lista.")
                return

        default_name = os.path.splitext(os.path.basename(filepath))[0]
        name = simpledialog.askstring("Nome do Jogo", "Como deseja exibir este jogo?", initialvalue=default_name, parent=self.root)
        if not name or not name.strip():
            return

        game_id = str(uuid.uuid4())
        self.games[game_id] = {
            "id": game_id,
            "name": name.strip(),
            "exe_path": norm_path,
            "exe_name": exe_name,
            "total_seconds": 0.0,
            "first_played": "---",
            "last_played": "---",
            "paused": False,
            "daily_seconds": {},
            "sessions": [],
            "metadata": {"cover_path": None, "hltb_main_hours": None, "tgdb_id": None},
        }
        self._save_data()
        self.show_view("all")

    def toggle_pause(self, gid: str):
        self.games[gid]["paused"] = not self.games[gid]["paused"]
        self._save_data()
        self.show_view("detail", gid)

    def rename_game(self, gid: str):
        new_name = simpledialog.askstring("Renomear", "Novo nome do jogo:", initialvalue=self.games[gid]["name"], parent=self.root)
        if new_name and new_name.strip():
            self.games[gid]["name"] = new_name.strip()
            self._save_data()
            self.show_view("detail", gid)

    def reset_time(self, gid: str):
        name = self.games[gid]["name"]
        if messagebox.askyesno("Resetar Tempo", f"Zerar todo o histórico e sessões de '{name}'?"):
            g = self.games[gid]
            g["total_seconds"] = 0.0
            g["first_played"] = "---"
            g["last_played"] = "---"
            g["daily_seconds"] = {}
            g["sessions"] = []
            self.game_active_pids.pop(gid, None)
            self._save_data()
            self._update_header_totals()
            self.show_view("detail", gid)

    def remove_game(self, gid: str):
        name = self.games[gid]["name"]
        if messagebox.askyesno("Confirmar remoção", f"Remover '{name}' da lista?"):
            del self.games[gid]
            self.game_active_pids.pop(gid, None)
            if self.active_game_id == gid:
                self.active_game_id = None
            self._save_data()
            self._update_header_totals()
            self.show_view("all")

    def _on_toggle_startup(self):
        try:
            set_startup_enabled(self.startup_var.get())
        except OSError as e:
            messagebox.showerror("Erro", f"Não foi possível alterar a inicialização:\n{e}")
            self.startup_var.set(is_startup_enabled())

    def _on_toggle_tray_setting(self):
        self.settings["minimize_to_tray"] = self.tray_var.get()
        self._save_data()

    # ---------------- Loop de Rastreamento ----------------
    def _find_matching_game(self, exe_path: str | None, exe_name: str | None) -> str | None:
        if not exe_name:
            return None
        if exe_path:
            for gid, g in self.games.items():
                if not g["paused"] and g["exe_path"] == exe_path:
                    return gid
        for gid, g in self.games.items():
            if not g["paused"] and g["exe_name"] == exe_name:
                return gid
        return None

    def _tick(self):
        now_mono = time.monotonic()
        delta = now_mono - self.last_tick
        self.last_tick = now_mono

        if not (0 < delta < 5.0):
            delta = 0.0

        pid, exe_path, exe_name = get_active_process_info()
        matched_id = self._find_matching_game(exe_path, exe_name)
        self.active_game_id = matched_id

        if matched_id and delta > 0:
            g = self.games[matched_id]
            today_iso = date.today().isoformat()
            now_iso = datetime.now().isoformat(timespec="seconds")

            # Se o PID mudou (ou é a primeira vez), inicia uma nova sessão!
            # Se for o mesmo PID (ex: voltou de um Alt+Tab), soma na sessão atual.
            if self.game_active_pids.get(matched_id) != pid or not g["sessions"]:
                self.game_active_pids[matched_id] = pid
                g["sessions"].append({"start": now_iso, "duration": 0.0})

            g["sessions"][-1]["duration"] += delta
            g["total_seconds"] += delta
            g["daily_seconds"][today_iso] = g["daily_seconds"].get(today_iso, 0.0) + delta

            if g.get("first_played", "---") == "---":
                g["first_played"] = today_iso
            g["last_played"] = today_iso

            curr_sess = g["sessions"][-1]["duration"]
            self.live_badge.config(text=f"● JOGANDO: {g['name']} ({format_short_duration(curr_sess)})", fg=ACCENT_CYAN)
            self._update_header_totals()

            self.ticks_since_save += 1
            if self.ticks_since_save >= 20:
                self._save_data()
                self.ticks_since_save = 0

            self.ticks_since_ui_refresh += 1
            if self.ticks_since_ui_refresh >= 15:
                self.ticks_since_ui_refresh = 0
                if self.current_view in ("recent", "detail"):
                    self.show_view(self.current_view, self.selected_game_id)
        else:
            self.live_badge.config(text="● IDLE", fg=TEXT_MUTED)
            if self.ticks_since_save > 0:
                self._save_data()
                self.ticks_since_save = 0

        self.root.after(1000, self._tick)

    # ---------------- System Tray ----------------
    def _setup_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem("Abrir", lambda icon, item: self.root.after(0, self.show_window), default=True),
            pystray.MenuItem("Sair", lambda icon, item: self.root.after(0, self.quit_app)),
        )
        self.tray_icon = pystray.Icon(APP_NAME, create_tray_icon_image(), "Game Activity Log", menu)
        self.tray_icon.run_detached()

    def _on_unmap(self, event):
        if event.widget == self.root and self.root.state() == "iconic":
            if self.settings.get("minimize_to_tray", True):
                self.root.withdraw()

    def show_window(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def quit_app(self):
        self._save_data()
        if self.tray_icon:
            self.tray_icon.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    start_min = "--minimized" in sys.argv
    app = GameTimeTrackerApp(start_minimized=start_min)
    app.run()
