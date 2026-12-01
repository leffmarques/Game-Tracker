import calendar
import ctypes
import io
import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import winreg
from datetime import date, datetime, timedelta
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog

import psutil
import pystray
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

try:
    from howlongtobeatpy import HowLongToBeat
except Exception:
    HowLongToBeat = None

APP_NAME = "GameTimeTracker"
APP_VERSION = "v2.3.0"
DATA_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")), APP_NAME)
COVERS_DIR = os.path.join(DATA_DIR, "covers")
DATA_FILE = os.path.join(DATA_DIR, "games.json")
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

MIN_SESSION_SECONDS = 60.0        # Mínimo de 1 minuto para contabilizar a sessão
MERGE_GAP_SECONDS = 600.0         # Até 10 minutos entre fim e início -> mesma sessão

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


def apply_dark_title_bar(win: tk.Tk | tk.Toplevel):
    """Pinta a barra de título nativa do Windows 10/11 na mesma cor escura do app."""
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        if not hwnd:
            hwnd = win.winfo_id()
        dwmapi = ctypes.windll.dwmapi
        dark = ctypes.c_int(1)
        if dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark)) != 0:
            dwmapi.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(dark), ctypes.sizeof(dark))
        caption_color = ctypes.c_int(0x00181514)  # #141518 em 0x00BBGGRR
        dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color))
        text_color = ctypes.c_int(0x00F8F4F2)
        dwmapi.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_color), ctypes.sizeof(text_color))
    except Exception:
        pass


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


def make_initials_image(name: str, size: int) -> Image.Image:
    color = badge_color_for_name(name)
    img = Image.new("RGBA", (size, size), color)
    draw = ImageDraw.Draw(img)
    initials = "".join(w[0].upper() for w in name.split()[:2]) or name[:2].upper()
    try:
        font = ImageFont.truetype("segoeui.ttf", int(size * 0.36))
    except Exception:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), initials, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]), initials, fill="#ffffff", font=font)
    return img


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


# ---------------- Scrollbar Minimalista Dark ----------------
class SleekScrollbar(tk.Canvas):
    """Barra de rolagem fina, escura e discreta (trilha sutil + indicador arredondado no overflow)."""

    def __init__(self, parent, command=None, bg=BG_MAIN, **kwargs):
        super().__init__(parent, width=10, bg=bg, highlightthickness=0, bd=0, **kwargs)
        self.command = command
        self.lo = 0.0
        self.hi = 1.0
        self.hovered = False
        self.dragging = False
        self.drag_offset = 0.0

        self.bind("<Configure>", lambda e: self._draw())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set(self, lo, hi):
        self.lo = float(lo)
        self.hi = float(hi)
        self._draw()

    def _set_hover(self, state: bool):
        self.hovered = state
        self._draw()

    def _thumb_coords(self):
        h = self.winfo_height()
        if h <= 10:
            return 0, 0
        pad = 3
        usable = max(1, h - 2 * pad)
        y1 = pad + self.lo * usable
        y2 = pad + self.hi * usable
        min_h = 28
        if y2 - y1 < min_h:
            center = (y1 + y2) / 2
            y1 = max(pad, min(h - pad - min_h, center - min_h / 2))
            y2 = y1 + min_h
        return y1, y2

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if w <= 2 or h <= 10:
            return

        # Trilha sutil para manter referência visual limpa
        track_x1, track_x2 = 3, max(5, w - 3)
        self.create_rectangle(track_x1, 3, track_x2, h - 3, fill="#1a1d24", outline="")

        if self.hi - self.lo >= 0.999:
            return

        y1, y2 = self._thumb_coords()
        if y2 <= y1:
            return
        color = "#636c80" if (self.hovered or self.dragging) else "#3f4654"
        x1, x2 = 2, max(4, w - 2)
        r = (x2 - x1) / 2
        self.create_oval(x1, y1, x2, y1 + 2 * r, fill=color, outline="")
        self.create_oval(x1, y2 - 2 * r, x2, y2, fill=color, outline="")
        self.create_rectangle(x1, y1 + r, x2, y2 - r, fill=color, outline="")

    def _on_press(self, event):
        if self.hi - self.lo >= 0.999:
            return
        y1, y2 = self._thumb_coords()
        self.dragging = True
        if y1 <= event.y <= y2:
            self.drag_offset = event.y - y1
        else:
            self.drag_offset = (y2 - y1) / 2
            self._move_to_y(event.y)
        self._draw()

    def _on_drag(self, event):
        if self.dragging:
            self._move_to_y(event.y)

    def _on_release(self, _event):
        self.dragging = False
        self._draw()

    def _move_to_y(self, y: float):
        if not self.command:
            return
        h = self.winfo_height()
        pad = 3
        usable = max(1, h - 2 * pad)
        span = self.hi - self.lo
        new_y1 = y - self.drag_offset
        new_lo = max(0.0, min(1.0 - span, (new_y1 - pad) / usable))
        self.command("moveto", new_lo)


# ---------------- SteamGridDB & HowLongToBeat ----------------
def sgdb_request_json(url: str, api_key: str) -> dict | None:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "User-Agent": f"{APP_NAME}/{APP_VERSION}",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_steamgriddb_cover(game_name: str, api_key: str) -> tuple[int | None, bytes | None, str | None]:
    if not api_key or not api_key.strip():
        return None, None, "Sem API Key do SteamGridDB"

    try:
        q = urllib.parse.quote(game_name)
        search_data = sgdb_request_json(f"https://www.steamgriddb.com/api/v2/search/autocomplete/{q}", api_key)
        results = (search_data or {}).get("data") or []
        if not results:
            return None, None, "Jogo não encontrado no SteamGridDB"

        sgdb_id = results[0]["id"]
        grids = []
        for dims in ("512x512,1024x1024", "600x900,460x690", ""):
            dim_param = f"dimensions={dims}&" if dims else ""
            grid_url = f"https://www.steamgriddb.com/api/v2/grids/game/{sgdb_id}?{dim_param}types=static&nsfw=false&humor=false"
            grid_data = sgdb_request_json(grid_url, api_key)
            grids = (grid_data or {}).get("data") or []
            if grids:
                break

        if not grids:
            return sgdb_id, None, "Nenhuma capa encontrada no SteamGridDB"

        img_url = grids[0]["url"]
        img_req = urllib.request.Request(img_url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
        with urllib.request.urlopen(img_req, timeout=15) as resp:
            return sgdb_id, resp.read(), None
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return None, None, "API Key do SteamGridDB inválida (401)"
        return None, None, f"Erro HTTP SteamGridDB ({e.code})"
    except Exception as e:
        return None, None, f"Erro SteamGridDB: {e}"


def fetch_hltb_info(game_name: str) -> tuple[dict | None, str | None]:
    if HowLongToBeat is None:
        return None, "Biblioteca howlongtobeatpy não instalada"
    try:
        results = HowLongToBeat().search(game_name)
        if not results:
            return None, "Não encontrado no HLTB"
        best = max(results, key=lambda el: el.similarity)
        info = {
            "hltb_name": best.game_name,
            "hltb_main": round(float(best.main_story), 1) if best.main_story and best.main_story > 0 else None,
            "hltb_extra": round(float(best.main_extra), 1) if best.main_extra and best.main_extra > 0 else None,
            "hltb_comp": round(float(best.completionist), 1) if best.completionist and best.completionist > 0 else None,
        }
        return info, None
    except Exception as e:
        return None, f"Erro HLTB: {e}"


class ActivityBarChart(tk.Frame):
    """Gráfico de barras estilo NX Activity Log com alternância Semana / Mês / Ano."""

    def __init__(self, parent, on_period_change=None):
        super().__init__(parent, bg=BG_MAIN)
        self.on_period_change = on_period_change
        self.mode = "month"
        self.ref_date = date.today()
        self._last_daily_map: dict[str, float] = {}

        ctrl = tk.Frame(self, bg=BG_MAIN)
        ctrl.pack(fill="x", pady=(0, 6))

        mode_frame = tk.Frame(ctrl, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        mode_frame.pack(side="left")

        self.mode_buttons = {}
        for key, label in [("week", "Semana"), ("month", "Mês"), ("year", "Ano")]:
            btn = tk.Button(
                mode_frame, text=label, bd=0, padx=10, pady=3,
                font=("Segoe UI", 8, "bold"), cursor="hand2",
                command=lambda k=key: self.set_mode(k),
            )
            btn.pack(side="left")
            self.mode_buttons[key] = btn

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

        tk.Label(self, text="Tempo de jogo (em horas)", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 8)).pack(anchor="e", pady=(0, 2))

        self.canvas = tk.Canvas(self, bg=BG_MAIN, highlightthickness=0, height=190)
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
            return start, start + timedelta(days=6)
        elif self.mode == "month":
            start = date(self.ref_date.year, self.ref_date.month, 1)
            days = calendar.monthrange(self.ref_date.year, self.ref_date.month)[1]
            return start, date(self.ref_date.year, self.ref_date.month, days)
        else:
            return date(self.ref_date.year, 1, 1), date(self.ref_date.year, 12, 31)

    def update_data(self, daily_map: dict[str, float]):
        self._last_daily_map = dict(daily_map)
        self._redraw()

    def _build_buckets(self) -> tuple[str, list[tuple[str, float, bool]]]:
        months_pt = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]
        months_short = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
        buckets: list[tuple[str, float, bool]] = []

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

        steps = 5
        for i in range(steps + 1):
            val = (y_max / steps) * i
            y = pad_top + plot_h - (plot_h * (i / steps))
            line_color = "#4b5162" if i == 0 else "#2a2e38"
            c.create_line(pad_left, y, w - pad_right, y, fill=line_color, width=1)
            lbl = f"{val:.1f}" if y_max <= 2 else f"{int(val)}" if val.is_integer() else f"{val:.1f}"
            c.create_text(pad_left - 8, y, text=lbl, fill=TEXT_MUTED, anchor="e", font=("Segoe UI", 8))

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

                if hrs >= 0.1:
                    val_txt = f"{hrs:.1f}"
                elif secs >= 60:
                    val_txt = f"{int(secs // 60)}m"
                else:
                    val_txt = f"{int(secs)}s"

                if n <= 14 or slot_w >= 18 or hrs >= 0.1:
                    c.create_text(cx, y_top - 8, text=val_txt, fill=ACCENT_CYAN, font=("Segoe UI", 7, "bold"))

            if show_tick:
                c.create_text(cx, y_base + 13, text=label, fill=TEXT_MUTED, font=("Segoe UI", 8))


class GameTimeTrackerApp:
    def __init__(self, start_minimized: bool = False):
        self.root = tk.Tk()
        self.root.title("Game Activity Log")
        self.root.geometry("1020x640")
        self.root.minsize(860, 560)
        self.root.configure(bg=BG_MAIN)

        self._window_icon_photo = ImageTk.PhotoImage(create_tray_icon_image())
        self.root.iconphoto(True, self._window_icon_photo)
        apply_dark_title_bar(self.root)

        self.games: dict[str, dict] = {}
        self.settings = {
            "minimize_to_tray": True,
            "steamgriddb_api_key": "",
        }
        self.cover_cache: dict[tuple[str, int], ImageTk.PhotoImage] = {}

        self.pending_sessions: dict[str, dict] = {}
        self.active_game_id: str | None = None
        self.last_tick = time.monotonic()
        self.ticks_since_save = 0
        self.ticks_since_ui_refresh = 0
        self.tray_icon: pystray.Icon | None = None

        self.current_view = "recent"
        self.selected_game_id: str | None = None
        self.sort_mode = "most_played"

        self.detail_stat_labels: dict[str, tk.Label] = {}
        self.detail_fetch_status_lbl: tk.Label | None = None
        self.recent_row_cyan_labels: dict[str, tk.Label] = {}

        self._load_data()
        self._build_layout()
        self._setup_tray()
        self.show_view("recent")

        self.root.bind("<Unmap>", self._on_unmap)
        self.root.protocol("WM_DELETE_WINDOW", self.quit_app)

        if start_minimized:
            self.root.withdraw()

        self.root.after(1000, self._tick)

    # ---------------- Persistência e Capas ----------------
    def _load_data(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(COVERS_DIR, exist_ok=True)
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
                meta = g.setdefault("metadata", {})
                meta.setdefault("cover_path", None)
                meta.setdefault("sgdb_id", None)
                meta.setdefault("hltb_name", None)
                meta.setdefault("hltb_main", None)
                meta.setdefault("hltb_extra", None)
                meta.setdefault("hltb_comp", None)

                for s in g["sessions"]:
                    if "end" not in s and "start" in s:
                        try:
                            st_dt = datetime.fromisoformat(s["start"])
                            s["end"] = (st_dt + timedelta(seconds=float(s.get("duration", 0.0)))).isoformat(timespec="seconds")
                        except Exception:
                            s["end"] = s["start"]

                if g["total_seconds"] > 0 and not g["sessions"] and g["last_played"] != "---":
                    day_iso = g["last_played"][:10]
                    g["first_played"] = day_iso
                    g["daily_seconds"][day_iso] = g["total_seconds"]
                    g["sessions"].append({
                        "start": f"{day_iso}T12:00:00",
                        "end": f"{day_iso}T12:00:00",
                        "duration": g["total_seconds"],
                    })

                self.games[g["id"]] = g
        except Exception as e:
            messagebox.showwarning("Aviso", f"Erro ao carregar dados salvos:\n{e}")

    def _save_data(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        payload = {"version": 5, "settings": self.settings, "games": list(self.games.values())}
        tmp_file = DATA_FILE + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(tmp_file, DATA_FILE)

    def _invalidate_cover_cache(self, gid: str):
        for key in [k for k in self.cover_cache if k[0] == gid]:
            self.cover_cache.pop(key, None)

    def _save_cover_image(self, gid: str, pil_img: Image.Image) -> str:
        os.makedirs(COVERS_DIR, exist_ok=True)
        out_path = os.path.join(COVERS_DIR, f"{gid}.png")
        fitted = ImageOps.fit(pil_img.convert("RGBA"), (256, 256), Image.Resampling.LANCZOS)
        fitted.save(out_path, format="PNG")
        self._invalidate_cover_cache(gid)
        return out_path

    def _get_game_icon_photo(self, gid: str, size: int = 72) -> ImageTk.PhotoImage:
        key = (gid, size)
        if key in self.cover_cache:
            return self.cover_cache[key]
        g = self.games.get(gid)
        path = g.get("metadata", {}).get("cover_path") if g else None
        if path and os.path.exists(path):
            try:
                img = Image.open(path).resize((size, size), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(img)
                self.cover_cache[key] = photo
                return photo
            except Exception:
                pass
        fallback = make_initials_image(g["name"] if g else "?", size)
        photo = ImageTk.PhotoImage(fallback)
        self.cover_cache[key] = photo
        return photo

    # ---------------- Busca Automática (SteamGridDB + HLTB) ----------------
    def fetch_metadata_async(self, gid: str, fetch_cover: bool = True, fetch_hltb: bool = True, on_done=None):
        if gid not in self.games:
            return
        game_name = self.games[gid]["name"]
        api_key = self.settings.get("steamgriddb_api_key", "").strip()

        if self.current_view == "detail" and self.selected_game_id == gid and self.detail_fetch_status_lbl:
            self.detail_fetch_status_lbl.config(text="Buscando capa e HLTB...", fg=TEXT_MUTED)

        def worker():
            sgdb_id, img_bytes, cover_err = (None, None, None)
            if fetch_cover:
                sgdb_id, img_bytes, cover_err = fetch_steamgriddb_cover(game_name, api_key)

            hltb_info, hltb_err = (None, None)
            if fetch_hltb:
                hltb_info, hltb_err = fetch_hltb_info(game_name)

            self.root.after(0, lambda: self._apply_metadata_result(gid, sgdb_id, img_bytes, cover_err, hltb_info, hltb_err, on_done))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_metadata_result(self, gid: str, sgdb_id, img_bytes, cover_err, hltb_info, hltb_err, on_done=None):
        if gid not in self.games:
            return
        g = self.games[gid]
        meta = g.setdefault("metadata", {})
        msgs = []

        if img_bytes:
            try:
                pil_img = Image.open(io.BytesIO(img_bytes))
                meta["cover_path"] = self._save_cover_image(gid, pil_img)
                if sgdb_id:
                    meta["sgdb_id"] = sgdb_id
                msgs.append("Capa salva")
            except Exception as e:
                msgs.append(f"Erro imagem: {e}")
        elif cover_err:
            msgs.append(cover_err)

        if hltb_info:
            meta.update(hltb_info)
            msgs.append("HLTB atualizado")
        elif hltb_err:
            msgs.append(hltb_err)

        self._save_data()

        if self.current_view == "detail" and self.selected_game_id == gid:
            self.show_view("detail", gid)
            if self.detail_fetch_status_lbl:
                self.detail_fetch_status_lbl.config(text=" • ".join(msgs), fg=ACCENT_CYAN if (img_bytes or hltb_info) else COLOR_WARN)
        elif self.current_view in ("all", "recent"):
            self.show_view(self.current_view)

        if on_done:
            on_done()

    def set_manual_cover(self, gid: str, on_done=None):
        filepath = filedialog.askopenfilename(
            title="Selecione uma imagem para capa",
            filetypes=[("Imagens", "*.png *.jpg *.jpeg *.webp *.bmp"), ("Todos os arquivos", "*.*")],
        )
        if not filepath or gid not in self.games:
            return
        try:
            pil_img = Image.open(filepath)
            path = self._save_cover_image(gid, pil_img)
            self.games[gid]["metadata"]["cover_path"] = path
            self._save_data()
            if self.current_view == "detail" and self.selected_game_id == gid:
                self.show_view("detail", gid)
            elif self.current_view in ("all", "recent"):
                self.show_view(self.current_view)
            if on_done:
                on_done()
        except Exception as e:
            messagebox.showerror("Erro", f"Não foi possível carregar a imagem:\n{e}")

    # ---------------- Menu de Clique Direito & Propriedades ----------------
    def _show_context_menu(self, event, gid: str):
        if gid not in self.games:
            return
        g = self.games[gid]
        menu = tk.Menu(
            self.root,
            tearoff=0,
            bg=BG_PANEL,
            fg=TEXT_PRIMARY,
            activebackground=ACCENT_CYAN,
            activeforeground="#0b1412",
            bd=1,
            font=("Segoe UI", 9),
        )
        menu.add_command(label="Abrir Detalhes", command=lambda: self.show_view("detail", gid))
        menu.add_command(label="Propriedades (Caminho / Ícone)", command=lambda: self.open_properties_dialog(gid))
        menu.add_separator()
        pause_lbl = "Retomar Rastreamento" if g["paused"] else "Pausar Rastreamento"
        menu.add_command(label=pause_lbl, command=lambda: self.toggle_pause(gid))
        menu.add_command(label="Buscar Capa e HLTB", command=lambda: self.fetch_metadata_async(gid))
        menu.add_command(label="Alterar Capa Manualmente", command=lambda: self.set_manual_cover(gid))
        menu.add_command(label="Renomear", command=lambda: self.rename_game(gid))
        menu.add_separator()
        menu.add_command(label="Resetar Tempo", command=lambda: self.reset_time(gid))
        menu.add_command(label="Remover Jogo", command=lambda: self.remove_game(gid))

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def open_properties_dialog(self, gid: str):
        if gid not in self.games:
            return
        g = self.games[gid]

        win = tk.Toplevel(self.root)
        win.title(f"Propriedades — {g['name']}")
        win.geometry("560x430")
        win.resizable(False, False)
        win.configure(bg=BG_MAIN)
        win.transient(self.root)
        win.grab_set()
        apply_dark_title_bar(win)

        # Topo com Ícone / Capa + Ações de Capa
        top = tk.Frame(win, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        top.pack(fill="x", padx=18, pady=(16, 12))

        icon_lbl = tk.Label(top, bg=BG_PANEL, bd=0)
        icon_lbl.pack(side="left", padx=14, pady=12)

        def refresh_preview_icon():
            ph = self._get_game_icon_photo(gid, size=88)
            icon_lbl.config(image=ph)
            icon_lbl.image = ph

        refresh_preview_icon()

        top_right = tk.Frame(top, bg=BG_PANEL)
        top_right.pack(side="left", fill="both", expand=True, pady=12, padx=(0, 14))

        tk.Label(top_right, text="Ícone / Capa do Jogo", fg=TEXT_PRIMARY, bg=BG_PANEL, font=("Segoe UI", 11, "bold")).pack(anchor="w")
        cover_path_txt = g.get("metadata", {}).get("cover_path") or "Usando iniciais padrão"
        cover_lbl = tk.Label(top_right, text=cover_path_txt, fg=TEXT_MUTED, bg=BG_PANEL, font=("Consolas", 8), wraplength=380, justify="left")
        cover_lbl.pack(anchor="w", pady=(2, 10))

        btn_row = tk.Frame(top_right, bg=BG_PANEL)
        btn_row.pack(anchor="w")

        def pick_cover():
            self.set_manual_cover(gid, on_done=lambda: (
                refresh_preview_icon(),
                cover_lbl.config(text=g.get("metadata", {}).get("cover_path") or "Usando iniciais padrão")
            ))

        def auto_fetch():
            cover_lbl.config(text="Buscando no SteamGridDB e HLTB...")
            self.fetch_metadata_async(gid, on_done=lambda: (
                refresh_preview_icon(),
                cover_lbl.config(text=g.get("metadata", {}).get("cover_path") or "Usando iniciais padrão")
            ))

        tk.Button(btn_row, text="Alterar Capa...", bg="#0284c7", fg="#ffffff", bd=0, padx=10, pady=4, font=("Segoe UI", 8, "bold"), cursor="hand2", command=pick_cover).pack(side="left", padx=(0, 8))
        tk.Button(btn_row, text="Buscar Capa/HLTB", bg="#0d9488", fg="#ffffff", bd=0, padx=10, pady=4, font=("Segoe UI", 8, "bold"), cursor="hand2", command=auto_fetch).pack(side="left")

        # Campos editáveis
        form = tk.Frame(win, bg=BG_MAIN)
        form.pack(fill="both", expand=True, padx=18)

        tk.Label(form, text="Nome de exibição", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(2, 3))
        name_var = tk.StringVar(value=g["name"])
        tk.Entry(form, textvariable=name_var, bg=BG_PANEL, fg=TEXT_PRIMARY, insertbackground=ACCENT_CYAN, relief="flat", font=("Segoe UI", 10)).pack(fill="x", ipady=6, pady=(0, 10))

        tk.Label(form, text="Caminho do Executável (.exe)", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 3))
        path_row = tk.Frame(form, bg=BG_MAIN)
        path_row.pack(fill="x", pady=(0, 6))

        exe_path_var = tk.StringVar(value=g["exe_path"])
        exe_entry = tk.Entry(path_row, textvariable=exe_path_var, bg=BG_PANEL, fg=ACCENT_CYAN, insertbackground=ACCENT_CYAN, relief="flat", font=("Consolas", 9))
        exe_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))

        proc_lbl = tk.Label(form, text=f"Processo monitorado: {g['exe_name']}", fg=TEXT_MUTED, bg=BG_MAIN, font=("Consolas", 8))
        proc_lbl.pack(anchor="w", pady=(0, 10))

        def browse_exe():
            fp = filedialog.askopenfilename(
                parent=win,
                title="Selecionar novo executável (.exe)",
                initialdir=os.path.dirname(exe_path_var.get()) if os.path.exists(os.path.dirname(exe_path_var.get())) else None,
                filetypes=[("Executáveis", "*.exe"), ("Todos os arquivos", "*.*")],
            )
            if fp:
                norm = os.path.normcase(os.path.abspath(fp))
                exe_path_var.set(norm)
                proc_lbl.config(text=f"Processo monitorado: {os.path.basename(fp).lower()}")

        tk.Button(path_row, text="Procurar .exe...", bg=BG_CARD, fg=TEXT_PRIMARY, bd=0, padx=10, pady=6, font=("Segoe UI", 8, "bold"), cursor="hand2", command=browse_exe).pack(side="left")

        paused_var = tk.BooleanVar(value=g["paused"])
        tk.Checkbutton(
            form, text="Pausar rastreamento deste jogo", variable=paused_var,
            bg=BG_MAIN, fg=TEXT_PRIMARY, selectcolor=BG_PANEL,
            activebackground=BG_MAIN, activeforeground=ACCENT_CYAN, font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(4, 12))

        # Rodapé Salvar / Cancelar
        footer = tk.Frame(win, bg=BG_MAIN)
        footer.pack(fill="x", padx=18, pady=(0, 16))

        def save_props():
            new_name = name_var.get().strip()
            new_path = exe_path_var.get().strip()
            if not new_name:
                messagebox.showwarning("Atenção", "O nome não pode ficar vazio.", parent=win)
                return
            if not new_path:
                messagebox.showwarning("Atenção", "O caminho do executável não pode ficar vazio.", parent=win)
                return
            norm_path = os.path.normcase(os.path.abspath(new_path))
            for other_id, other in self.games.items():
                if other_id != gid and other["exe_path"] == norm_path:
                    messagebox.showwarning("Duplicado", f"Este executável já pertence a '{other['name']}'.", parent=win)
                    return

            g["name"] = new_name
            g["exe_path"] = norm_path
            g["exe_name"] = os.path.basename(norm_path).lower()
            g["paused"] = paused_var.get()
            self._invalidate_cover_cache(gid)
            self._save_data()
            win.destroy()
            self.show_view(self.current_view, gid if self.current_view == "detail" else None)

        tk.Button(footer, text="Salvar Alterações", bg=ACCENT_CYAN, fg="#0b1412", bd=0, padx=14, pady=6, font=("Segoe UI", 9, "bold"), cursor="hand2", command=save_props).pack(side="right")
        tk.Button(footer, text="Cancelar", bg=BG_PANEL, fg=TEXT_PRIMARY, bd=0, padx=14, pady=6, font=("Segoe UI", 9), cursor="hand2", command=win.destroy).pack(side="right", padx=(0, 8))

    # ---------------- Layout Principal ----------------
    def _build_layout(self):
        header = tk.Frame(self.root, bg=BG_MAIN, height=58)
        header.pack(fill="x", padx=22, pady=(12, 4))
        header.pack_propagate(False)

        tk.Label(header, text="NX", bg=ACCENT_CYAN, fg="#0b1412", font=("Segoe UI", 10, "bold"), width=3, pady=3).pack(side="left", padx=(0, 12))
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

        tk.Frame(self.root, bg=BORDER_COLOR, height=1).pack(fill="x", padx=22, pady=(0, 8))

        body = tk.Frame(self.root, bg=BG_MAIN)
        body.pack(fill="both", expand=True, padx=22, pady=(4, 14))

        self.sidebar = tk.Frame(body, bg=BG_MAIN, width=200)
        self.sidebar.pack(side="left", fill="y", padx=(0, 18))
        self.sidebar.pack_propagate(False)

        self.nav_items = {}
        self._create_nav_item("recent", "Atividade Recente")
        self._create_nav_item("all", "Todas as Atividades")
        tk.Frame(self.sidebar, bg=BORDER_COLOR, height=1).pack(fill="x", pady=12, padx=6)
        self._create_nav_item("settings", "Configurações")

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
        self.detail_stat_labels.clear()
        self.detail_fetch_status_lbl = None
        self.recent_row_cyan_labels.clear()
        self.root.unbind_all("<MouseWheel>")
        for child in self.content.winfo_children():
            child.destroy()

    def _make_scrollable(self, parent, bg=BG_MAIN) -> tk.Frame:
        scrollbar = SleekScrollbar(parent, bg=bg)
        canvas = tk.Canvas(parent, bg=bg, highlightthickness=0, bd=0)
        scrollbar.command = canvas.yview

        inner = tk.Frame(canvas, bg=bg)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def update_scrollregion(_=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def on_canvas_config(event):
            canvas.itemconfig(win_id, width=event.width)
            update_scrollregion()

        inner.bind("<Configure>", update_scrollregion)
        canvas.bind("<Configure>", on_canvas_config)
        canvas.configure(yscrollcommand=scrollbar.set)

        # Empacota a scrollbar PRIMEIRO para nunca ser esmagada/cortada
        scrollbar.pack(side="right", fill="y", padx=(4, 2), pady=2)
        canvas.pack(side="left", fill="both", expand=True)

        def _on_wheel(event):
            if canvas.yview() != (0.0, 1.0):
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        parent.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", _on_wheel))
        parent.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        parent.after_idle(update_scrollregion)
        return inner

    def _update_header_totals(self):
        total = sum(g["total_seconds"] for g in self.games.values())
        self.header_total_label.config(text=f"Tempo Total: {format_long_duration(total)}")

    def _get_global_daily(self) -> dict[str, float]:
        global_daily: dict[str, float] = {}
        for g in self.games.values():
            for d_str, secs in g.get("daily_seconds", {}).items():
                global_daily[d_str] = global_daily.get(d_str, 0.0) + secs
        return global_daily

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
        self.recent_chart.update_data(self._get_global_daily())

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
        self.recent_row_cyan_labels.clear()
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
            msg = "Nenhum jogo adicionado ainda. Clique em '+ Adicionar Jogo' para começar." if not self.games else "Nenhuma atividade registrada neste período (sessões contam a partir de 1 minuto)."
            tk.Label(self.recent_titles_frame, text=msg, fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 10)).pack(anchor="w", pady=16)
            return

        for g, secs in items:
            lbl_cyan = self._create_game_row(
                self.recent_titles_frame,
                g,
                subtitle_cyan=f"Jogado por {format_long_duration(secs)}",
                subtitle_muted=f"Total geral: {format_short_duration(g['total_seconds'])}",
                right_top="",
                right_bottom=f"{len(g['sessions'])} sessões",
            )
            self.recent_row_cyan_labels[g["id"]] = lbl_cyan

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
            hltb_main = g.get("metadata", {}).get("hltb_main")
            hltb_txt = f" • HLTB: {hltb_main}h" if hltb_main else ""
            self._create_game_row(
                inner,
                g,
                subtitle_cyan=f"Jogado por {format_long_duration(g['total_seconds'])}",
                subtitle_muted=f"Última jogada: {format_date_br(g['last_played'])}{hltb_txt}{status_tag}",
                right_top=f"#{idx}",
                right_bottom=sess_txt,
            )

    def _set_sort(self, mode: str):
        self.sort_mode = mode
        self.show_view("all")

    def _create_game_row(self, parent, g: dict, subtitle_cyan: str, subtitle_muted: str, right_top: str, right_bottom: str) -> tk.Label:
        card = tk.Frame(parent, bg=BG_CARD, highlightbackground=BORDER_COLOR, highlightthickness=1, cursor="hand2")
        card.pack(fill="x", pady=5)

        gid = g["id"]
        photo = self._get_game_icon_photo(gid, size=72)
        icon_lbl = tk.Label(card, image=photo, bg=BG_CARD, bd=0)
        icon_lbl.image = photo
        icon_lbl.pack(side="left", padx=12, pady=10)

        mid = tk.Frame(card, bg=BG_CARD)
        mid.pack(side="left", fill="both", expand=True, pady=10)

        lbl_name = tk.Label(mid, text=g["name"], fg=TEXT_PRIMARY, bg=BG_CARD, font=("Segoe UI", 12, "bold"), anchor="w")
        lbl_name.pack(fill="x")
        lbl_cyan = tk.Label(mid, text=subtitle_cyan, fg=ACCENT_CYAN, bg=BG_CARD, font=("Segoe UI", 10), anchor="w")
        lbl_cyan.pack(fill="x", pady=(2, 0))
        lbl_muted = tk.Label(mid, text=subtitle_muted, fg=TEXT_MUTED, bg=BG_CARD, font=("Segoe UI", 9), anchor="w")
        lbl_muted.pack(fill="x", pady=(2, 0))

        right = tk.Frame(card, bg=BG_CARD)
        right.pack(side="right", padx=16, pady=10)
        lbl_rt = tk.Label(right, text=right_top, fg=TEXT_MUTED, bg=BG_CARD, font=("Segoe UI", 11, "bold"), anchor="e")
        lbl_rt.pack(anchor="e")
        lbl_rb = tk.Label(right, text=right_bottom, fg=TEXT_MUTED, bg=BG_CARD, font=("Segoe UI", 9), anchor="e")
        lbl_rb.pack(anchor="e", pady=(14, 0))

        hover_bg_targets = [icon_lbl, mid, lbl_name, lbl_cyan, lbl_muted, right, lbl_rt, lbl_rb]
        widgets = [card] + hover_bg_targets

        def on_enter(_):
            card.config(highlightbackground=ACCENT_CYAN, bg=BG_CARD_HOVER)
            for w in hover_bg_targets:
                w.config(bg=BG_CARD_HOVER)

        def on_leave(_):
            card.config(highlightbackground=BORDER_COLOR, bg=BG_CARD)
            for w in hover_bg_targets:
                w.config(bg=BG_CARD)

        for w in widgets:
            w.bind("<Enter>", on_enter)
            w.bind("<Leave>", on_leave)
            w.bind("<Button-1>", lambda e, game_id=gid: self.show_view("detail", game_id))
            w.bind("<Button-3>", lambda e, game_id=gid: self._show_context_menu(e, game_id))

        return lbl_cyan

    # 3) DETALHES DO JOGO (Cabeçalho em 2 linhas para nunca cortar os botões)
    def _render_detail_view(self):
        gid = self.selected_game_id
        if not gid or gid not in self.games:
            self.show_view("all")
            return
        g = self.games[gid]

        # Linha 1: Voltar + Capa + Nome + Executável
        top = tk.Frame(self.content, bg=BG_MAIN)
        top.pack(fill="x", pady=(0, 6))

        tk.Button(
            top, text="◀ Voltar", bg=BG_PANEL, fg=TEXT_PRIMARY, bd=0, padx=10, pady=5,
            font=("Segoe UI", 9, "bold"), cursor="hand2", command=lambda: self.show_view("all"),
        ).pack(side="left", padx=(0, 12))

        photo = self._get_game_icon_photo(gid, size=60)
        p_lbl = tk.Label(top, image=photo, bg=BG_MAIN, bd=0)
        p_lbl.image = photo
        p_lbl.pack(side="left", padx=(0, 12))

        title_box = tk.Frame(top, bg=BG_MAIN)
        title_box.pack(side="left", fill="x", expand=True)
        tk.Label(title_box, text=g["name"], fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 13, "bold"), anchor="w", wraplength=540, justify="left").pack(anchor="w")
        tk.Label(title_box, text=g["exe_path"], fg=TEXT_MUTED, bg=BG_MAIN, font=("Consolas", 8), anchor="w", wraplength=540, justify="left").pack(anchor="w")

        # Linha 2: Barra de ações dedicada (sempre cabe inteira!)
        actions = tk.Frame(self.content, bg=BG_MAIN)
        actions.pack(fill="x", pady=(0, 10))

        pause_txt = "Retomar" if g["paused"] else "Pausar"
        pause_bg = ACCENT_DIM if g["paused"] else COLOR_WARN
        btn_style = {"bd": 0, "padx": 8, "pady": 4, "font": ("Segoe UI", 8, "bold"), "cursor": "hand2", "fg": "#ffffff"}

        tk.Button(actions, text="Propriedades", bg="#334155", command=lambda: self.open_properties_dialog(gid), **btn_style).pack(side="left", padx=(0, 4))
        tk.Button(actions, text="Capa Manual", bg="#0284c7", command=lambda: self.set_manual_cover(gid), **btn_style).pack(side="left", padx=4)
        tk.Button(actions, text="Buscar Capa/HLTB", bg="#0d9488", command=lambda: self.fetch_metadata_async(gid), **btn_style).pack(side="left", padx=4)
        tk.Button(actions, text=pause_txt, bg=pause_bg, command=lambda: self.toggle_pause(gid), **btn_style).pack(side="left", padx=4)
        tk.Button(actions, text="Renomear", bg="#6366f1", command=lambda: self.rename_game(gid), **btn_style).pack(side="left", padx=4)
        tk.Button(actions, text="Resetar", bg="#3b82f6", command=lambda: self.reset_time(gid), **btn_style).pack(side="left", padx=4)
        tk.Button(actions, text="Remover", bg=COLOR_DANGER, command=lambda: self.remove_game(gid), **btn_style).pack(side="left", padx=4)

        split = tk.Frame(self.content, bg=BG_MAIN)
        split.pack(fill="both", expand=True)

        left = tk.Frame(split, bg=BG_MAIN)
        left.pack(side="left", fill="both", expand=True, padx=(0, 16))

        tk.Frame(split, bg=BORDER_COLOR, width=1).pack(side="left", fill="y", pady=6)

        right = tk.Frame(split, bg=BG_MAIN, width=235)
        right.pack(side="left", fill="y", padx=(16, 0))
        right.pack_propagate(False)

        self.detail_chart = ActivityBarChart(left, on_period_change=lambda: self._update_detail_period_total(gid))
        self.detail_chart.pack(fill="x")
        self.detail_chart.update_data(g.get("daily_seconds", {}))

        info_line = tk.Frame(left, bg=BG_MAIN)
        info_line.pack(fill="x", pady=(6, 8))
        self.detail_period_total_lbl = tk.Label(info_line, text="", fg=ACCENT_CYAN, bg=BG_MAIN, font=("Segoe UI", 10, "bold"))
        self.detail_period_total_lbl.pack(side="left")
        self.detail_fetch_status_lbl = tk.Label(info_line, text="", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 8))
        self.detail_fetch_status_lbl.pack(side="right")
        self._update_detail_period_total(gid)

        sess_hdr = tk.Frame(left, bg=BG_MAIN)
        sess_hdr.pack(fill="x", pady=(2, 4))
        tk.Frame(sess_hdr, bg=TEXT_MUTED, width=3, height=14).pack(side="left", padx=(0, 8))
        tk.Label(sess_hdr, text="Histórico de Sessões (mín. 1 min)", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 10, "bold")).pack(side="left")

        sess_wrap = tk.Frame(left, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        sess_wrap.pack(fill="both", expand=True)
        sess_inner = self._make_scrollable(sess_wrap, bg=BG_PANEL)

        sessions = list(reversed(g.get("sessions", [])))
        if not sessions:
            tk.Label(sess_inner, text="Nenhuma sessão registrada ainda.", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 9)).pack(anchor="w", padx=10, pady=10)
        else:
            for s in sessions[:40]:
                start_iso = s.get("start", "")
                day_fmt = format_date_br(start_iso)
                hhmm = start_iso[11:16] if len(start_iso) >= 16 else "--:--"
                dur_str = format_long_duration(s.get("duration", 0))
                row = tk.Frame(sess_inner, bg=BG_PANEL)
                row.pack(fill="x", padx=10, pady=3)
                tk.Label(row, text=f"{day_fmt} às {hhmm}", fg=TEXT_PRIMARY, bg=BG_PANEL, font=("Segoe UI", 9)).pack(side="left")
                tk.Label(row, text=dur_str, fg=ACCENT_CYAN, bg=BG_PANEL, font=("Segoe UI", 9, "bold")).pack(side="right")

        # Painel Direito: Atividade Total + HowLongToBeat
        tk.Label(right, text="Atividade Total", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 12, "bold")).pack(pady=(2, 10))

        self.detail_stat_labels.clear()
        stat_defs = [
            ("total", "Tempo Total"),
            ("avg", "Média por Sessão"),
            ("sessions", "Quantidade de Sessões"),
            ("first", "Primeira Jogada"),
            ("last", "Última Jogada"),
            ("status", "Status"),
        ]
        for key, title_s in stat_defs:
            tk.Label(right, text=title_s, fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 9)).pack()
            val_lbl = tk.Label(right, text="---", fg=ACCENT_CYAN, bg=BG_MAIN, font=("Segoe UI", 9, "bold"), wraplength=220)
            val_lbl.pack(pady=(1, 7))
            self.detail_stat_labels[key] = val_lbl

        self._update_detail_right_stats(gid)

        tk.Frame(right, bg=BORDER_COLOR, height=1).pack(fill="x", pady=6)
        tk.Label(right, text="HowLongToBeat", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 10, "bold")).pack(pady=(2, 6))

        meta = g.get("metadata", {})
        h_main = meta.get("hltb_main")
        h_extra = meta.get("hltb_extra")
        h_comp = meta.get("hltb_comp")

        if h_main or h_extra or h_comp:
            played_h = g["total_seconds"] / 3600.0
            if h_main:
                raw_pct = (played_h / h_main) * 100
                pct_str = f"{raw_pct:.1f}%" if 0 < raw_pct < 1 else f"{min(100, int(raw_pct))}%"
                tk.Label(right, text=f"História Principal: {h_main}h ({pct_str})", fg=ACCENT_CYAN, bg=BG_MAIN, font=("Segoe UI", 9, "bold")).pack()
            if h_extra:
                tk.Label(right, text=f"Principal + Extras: {h_extra}h", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 8)).pack()
            if h_comp:
                tk.Label(right, text=f"100% Completo: {h_comp}h", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 8)).pack()
        else:
            tk.Label(right, text="Sem dados HLTB.\nClique em 'Buscar Capa/HLTB'.", fg=TEXT_MUTED, bg=BG_MAIN, font=("Segoe UI", 8), justify="center").pack()

    def _update_detail_right_stats(self, gid: str):
        if self.current_view != "detail" or gid not in self.games or not self.detail_stat_labels:
            return
        g = self.games[gid]
        n_sess = len(g.get("sessions", []))
        avg_secs = (g["total_seconds"] / n_sess) if n_sess > 0 else 0.0
        status_str = "PAUSADO" if g["paused"] else ("JOGANDO AGORA" if self.active_game_id == gid else "RASTREANDO")

        self.detail_stat_labels["total"].config(text=format_long_duration(g["total_seconds"]))
        self.detail_stat_labels["avg"].config(text=format_long_duration(avg_secs) if n_sess > 0 else "---")
        self.detail_stat_labels["sessions"].config(text=f"{n_sess} {'vez' if n_sess == 1 else 'vezes'}")
        self.detail_stat_labels["first"].config(text=format_date_br(g.get("first_played", "---")))
        self.detail_stat_labels["last"].config(text=format_date_br(g.get("last_played", "---")))
        self.detail_stat_labels["status"].config(text=status_str)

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
        tk.Label(self.content, text="Configurações", fg=TEXT_PRIMARY, bg=BG_MAIN, font=("Segoe UI", 13, "bold")).pack(anchor="w", pady=(0, 12))

        card = tk.Frame(self.content, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        card.pack(fill="x", pady=4)

        self.startup_var = tk.BooleanVar(value=is_startup_enabled())
        tk.Checkbutton(
            card, text="Inicializar com o Windows (abre minimizado)",
            variable=self.startup_var, command=self._on_toggle_startup,
            bg=BG_PANEL, fg=TEXT_PRIMARY, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=ACCENT_CYAN, font=("Segoe UI", 10),
        ).pack(anchor="w", padx=16, pady=(12, 6))

        self.tray_var = tk.BooleanVar(value=self.settings.get("minimize_to_tray", True))
        tk.Checkbutton(
            card, text="Minimizar para a System Tray (desmarque no Winlator se preferir barra normal)",
            variable=self.tray_var, command=self._on_toggle_tray_setting,
            bg=BG_PANEL, fg=TEXT_PRIMARY, selectcolor=BG_MAIN,
            activebackground=BG_PANEL, activeforeground=ACCENT_CYAN, font=("Segoe UI", 10),
        ).pack(anchor="w", padx=16, pady=(4, 12))

        sgdb_card = tk.Frame(self.content, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        sgdb_card.pack(fill="x", pady=10)

        tk.Label(sgdb_card, text="SteamGridDB API Key (para busca automática de capas)", fg=TEXT_PRIMARY, bg=BG_PANEL, font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=16, pady=(12, 4))
        tk.Label(sgdb_card, text="Gere sua chave gratuita em: steamgriddb.com/profile/preferences/api", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 8)).pack(anchor="w", padx=16, pady=(0, 8))

        key_row = tk.Frame(sgdb_card, bg=BG_PANEL)
        key_row.pack(fill="x", padx=16, pady=(0, 10))

        self.sgdb_key_var = tk.StringVar(value=self.settings.get("steamgriddb_api_key", ""))
        self.sgdb_entry = tk.Entry(
            key_row, textvariable=self.sgdb_key_var, show="*",
            bg=BG_MAIN, fg=TEXT_PRIMARY, insertbackground=ACCENT_CYAN,
            relief="flat", font=("Consolas", 10),
        )
        self.sgdb_entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 8))

        self._show_key = False
        self.toggle_key_btn = tk.Button(
            key_row, text="Mostrar", bg=BG_CARD, fg=TEXT_PRIMARY, bd=0, padx=10, pady=5,
            font=("Segoe UI", 8, "bold"), cursor="hand2", command=self._toggle_show_key,
        )
        self.toggle_key_btn.pack(side="left", padx=(0, 6))

        tk.Button(
            key_row, text="Salvar Chave", bg=ACCENT_CYAN, fg="#0b1412", bd=0, padx=12, pady=5,
            font=("Segoe UI", 8, "bold"), cursor="hand2", command=self._save_sgdb_key,
        ).pack(side="left")

        tk.Button(
            sgdb_card, text="Buscar Capas e HLTB para todos os jogos sem dados",
            bg="#0d9488", fg="#ffffff", bd=0, padx=12, pady=6,
            font=("Segoe UI", 9, "bold"), cursor="hand2", command=self._fetch_all_missing_metadata,
        ).pack(anchor="w", padx=16, pady=(0, 14))

        info = tk.Frame(self.content, bg=BG_PANEL, highlightbackground=BORDER_COLOR, highlightthickness=1)
        info.pack(fill="x", pady=4)
        tk.Label(info, text=f"Dados salvos em: {DATA_FILE}", fg=TEXT_MUTED, bg=BG_PANEL, font=("Consolas", 8)).pack(anchor="w", padx=16, pady=(10, 4))
        tk.Label(info, text=f"Versão {APP_VERSION} • Filtro: mínimo 1 min | junção até 10 min", fg=TEXT_MUTED, bg=BG_PANEL, font=("Segoe UI", 8)).pack(anchor="w", padx=16, pady=(0, 10))

    def _toggle_show_key(self):
        self._show_key = not self._show_key
        self.sgdb_entry.config(show="" if self._show_key else "*")
        self.toggle_key_btn.config(text="Ocultar" if self._show_key else "Mostrar")

    def _save_sgdb_key(self):
        self.settings["steamgriddb_api_key"] = self.sgdb_key_var.get().strip()
        self._save_data()
        messagebox.showinfo("Salvo", "Chave da API do SteamGridDB salva com sucesso!")

    def _fetch_all_missing_metadata(self):
        self.settings["steamgriddb_api_key"] = self.sgdb_key_var.get().strip()
        self._save_data()
        count = 0
        for gid, g in self.games.items():
            meta = g.get("metadata", {})
            need_cover = not meta.get("cover_path") or not os.path.exists(meta.get("cover_path") or "")
            need_hltb = not meta.get("hltb_main")
            if need_cover or need_hltb:
                self.fetch_metadata_async(gid, fetch_cover=need_cover, fetch_hltb=need_hltb)
                count += 1
        messagebox.showinfo("Busca iniciada", f"Buscando informações em segundo plano para {count} jogo(s).")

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
            "metadata": {
                "cover_path": None,
                "sgdb_id": None,
                "hltb_name": None,
                "hltb_main": None,
                "hltb_extra": None,
                "hltb_comp": None,
            },
        }
        self._save_data()
        self.show_view("detail", game_id)
        self.fetch_metadata_async(game_id)

    def toggle_pause(self, gid: str):
        self.games[gid]["paused"] = not self.games[gid]["paused"]
        self._save_data()
        self.show_view(self.current_view, gid if self.current_view == "detail" else None)

    def rename_game(self, gid: str):
        new_name = simpledialog.askstring("Renomear", "Novo nome do jogo:", initialvalue=self.games[gid]["name"], parent=self.root)
        if new_name and new_name.strip():
            self.games[gid]["name"] = new_name.strip()
            self._invalidate_cover_cache(gid)
            self._save_data()
            self.show_view(self.current_view, gid if self.current_view == "detail" else None)

    def reset_time(self, gid: str):
        name = self.games[gid]["name"]
        if messagebox.askyesno("Resetar Tempo", f"Zerar todo o histórico e sessões de '{name}'?"):
            g = self.games[gid]
            g["total_seconds"] = 0.0
            g["first_played"] = "---"
            g["last_played"] = "---"
            g["daily_seconds"] = {}
            g["sessions"] = []
            self.pending_sessions.pop(gid, None)
            self._save_data()
            self._update_header_totals()
            self.show_view(self.current_view, gid if self.current_view == "detail" else None)

    def remove_game(self, gid: str):
        name = self.games[gid]["name"]
        if messagebox.askyesno("Confirmar remoção", f"Remover '{name}' da lista?"):
            del self.games[gid]
            self.pending_sessions.pop(gid, None)
            self._invalidate_cover_cache(gid)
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

    # ---------------- Lógica de Sessão (Mín. 1 min + Junção <= 10 min) ----------------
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

    def _can_merge_with_last_session(self, g: dict, current_dt: datetime) -> bool:
        if not g["sessions"]:
            return False
        last_s = g["sessions"][-1]
        end_str = last_s.get("end") or last_s.get("start")
        if not end_str:
            return False
        try:
            last_end_dt = datetime.fromisoformat(end_str)
            gap = (current_dt - last_end_dt).total_seconds()
            return gap <= MERGE_GAP_SECONDS
        except Exception:
            return False

    def _record_active_delta(self, gid: str, delta: float) -> tuple[bool, float]:
        g = self.games[gid]
        now_dt = datetime.now()
        now_iso = now_dt.isoformat(timespec="seconds")
        today_iso = now_dt.date().isoformat()

        if self._can_merge_with_last_session(g, now_dt):
            self.pending_sessions.pop(gid, None)
            last_s = g["sessions"][-1]
            last_s["duration"] += delta
            last_s["end"] = now_iso
            g["total_seconds"] += delta
            g["daily_seconds"][today_iso] = g["daily_seconds"].get(today_iso, 0.0) + delta
            if g.get("first_played", "---") == "---":
                g["first_played"] = today_iso
            g["last_played"] = today_iso
            return True, last_s["duration"]

        pend = self.pending_sessions.get(gid)
        if pend:
            try:
                pend_end_dt = datetime.fromisoformat(pend["end"])
                if (now_dt - pend_end_dt).total_seconds() > MERGE_GAP_SECONDS:
                    pend = None
            except Exception:
                pend = None

        if not pend:
            pend = {
                "start": now_iso,
                "end": now_iso,
                "duration": 0.0,
                "daily_buffer": {},
            }
            self.pending_sessions[gid] = pend

        pend["duration"] += delta
        pend["end"] = now_iso
        pend["daily_buffer"][today_iso] = pend["daily_buffer"].get(today_iso, 0.0) + delta

        if pend["duration"] >= MIN_SESSION_SECONDS:
            self.pending_sessions.pop(gid, None)
            g["sessions"].append({
                "start": pend["start"],
                "end": pend["end"],
                "duration": pend["duration"],
            })
            g["total_seconds"] += pend["duration"]
            for d_str, secs in pend["daily_buffer"].items():
                g["daily_seconds"][d_str] = g["daily_seconds"].get(d_str, 0.0) + secs
            if g.get("first_played", "---") == "---":
                g["first_played"] = pend["start"][:10]
            g["last_played"] = today_iso
            self._save_data()
            return True, pend["duration"]

        return False, pend["duration"]

    def _tick(self):
        now_mono = time.monotonic()
        delta = now_mono - self.last_tick
        self.last_tick = now_mono

        if not (0 < delta < 5.0):
            delta = 0.0

        _pid, exe_path, exe_name = get_active_process_info()
        matched_id = self._find_matching_game(exe_path, exe_name)
        self.active_game_id = matched_id

        if matched_id and delta > 0:
            g = self.games[matched_id]
            committed, curr_dur = self._record_active_delta(matched_id, delta)

            if committed:
                self.live_badge.config(text=f"● JOGANDO: {g['name']} ({format_short_duration(curr_dur)})", fg=ACCENT_CYAN)
                self._update_header_totals()

                self.ticks_since_save += 1
                if self.ticks_since_save >= 20:
                    self._save_data()
                    self.ticks_since_save = 0

                self.ticks_since_ui_refresh += 1
                if self.ticks_since_ui_refresh >= 10:
                    self.ticks_since_ui_refresh = 0
                    if self.current_view == "recent" and hasattr(self, "recent_chart"):
                        self.recent_chart.update_data(self._get_global_daily())
                        if matched_id in self.recent_row_cyan_labels:
                            start, end = self.recent_chart.get_period_dates()
                            p_secs = sum(
                                v for d_str, v in g.get("daily_seconds", {}).items()
                                if start <= date.fromisoformat(d_str) <= end
                            )
                            self.recent_row_cyan_labels[matched_id].config(text=f"Jogado por {format_long_duration(p_secs)}")
                    elif self.current_view == "detail" and self.selected_game_id == matched_id and hasattr(self, "detail_chart"):
                        self.detail_chart.update_data(g.get("daily_seconds", {}))
                        self._update_detail_period_total(matched_id)
                        self._update_detail_right_stats(matched_id)
            else:
                self.live_badge.config(text=f"● DETECTANDO (<1m): {g['name']} ({int(curr_dur)}s)", fg=COLOR_WARN)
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
