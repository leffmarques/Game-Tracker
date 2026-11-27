import ctypes
import json
import os
import sys
import time
import uuid
import winreg
from datetime import date
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import psutil
import pystray
from PIL import Image, ImageDraw

APP_NAME = "GameTimeTracker"
APP_VERSION = "v1.0.0"
DATA_DIR = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")), APP_NAME)
DATA_FILE = os.path.join(DATA_DIR, "games.json")
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

# Win32 API via ctypes
user32 = ctypes.windll.user32
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.IsIconic.argtypes = [ctypes.c_void_p]
user32.IsIconic.restype = ctypes.c_bool
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
user32.IsWindowVisible.restype = ctypes.c_bool
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]


def get_active_executable():
    """Retorna (caminho_normalizado, nome_exe) da janela ativa e não minimizada, ou (None, None)."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None, None
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        return None, None

    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == 0:
        return None, None

    try:
        proc = psutil.Process(pid.value)
        exe_name = proc.name().lower()
        try:
            exe_path = os.path.normcase(os.path.abspath(proc.exe()))
        except (psutil.AccessDenied, psutil.ZombieProcess):
            # Alguns jogos com anti-cheat ou elevados bloqueiam .exe(), mas permitem .name()
            exe_path = None
        return exe_path, exe_name
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None, None


def format_duration(seconds: float) -> str:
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


def create_tray_icon_image() -> Image.Image:
    """Gera um ícone simples para a System Tray (sem depender de arquivo .ico externo)."""
    img = Image.new("RGBA", (64, 64), (14, 19, 26, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, outline=(34, 197, 94, 255), width=4)
    # Desenha um símbolo de "play" / controle minimalista
    draw.polygon([(24, 18), (48, 32), (24, 46)], fill=(34, 197, 94, 255))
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
    except FileNotFoundError:
        return False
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


class GameTimeTrackerApp:
    def __init__(self, start_minimized: bool = False):
        self.root = tk.Tk()
        self.root.title("Game Time Tracker")
        self.root.geometry("820x520")
        self.root.minsize(720, 440)
        self.root.configure(bg="#0d1117")

        self.games: dict[str, dict] = {}
        self.session_times: dict[str, float] = {}
        self.active_game_id: str | None = None
        self.last_tick = time.monotonic()
        self.ticks_since_save = 0
        self.tray_icon: pystray.Icon | None = None

        self._load_data()
        self._build_ui()
        self._refresh_table()
        self._setup_tray()

        self.root.bind("<Unmap>", self._on_unmap)
        self.root.protocol("WM_DELETE_WINDOW", self.quit_app)

        if start_minimized:
            self.root.withdraw()

        self.root.after(1000, self._tick)

    # ---------------- UI ----------------
    def _build_ui(self):
        bg = "#0d1117"
        card_bg = "#161b22"
        border = "#262c36"

        # Header
        header = tk.Frame(self.root, bg=bg)
        header.pack(fill="x", padx=18, pady=(14, 8))

        tk.Label(
            header,
            text="GAME TIME TRACKER",
            fg="#3fb950",
            bg=bg,
            font=("Consolas", 15, "bold"),
        ).pack(side="left")

        self.status_badge = tk.Label(
            header,
            text="● IDLE",
            fg="#8b949e",
            bg=bg,
            font=("Consolas", 10, "bold"),
        )
        self.status_badge.pack(side="right")

        # Now Playing Card
        now_card = tk.Frame(self.root, bg=card_bg, highlightbackground=border, highlightthickness=1)
        now_card.pack(fill="x", padx=18, pady=(0, 12))

        tk.Label(
            now_card,
            text="NOW PLAYING",
            fg="#8b949e",
            bg=card_bg,
            font=("Segoe UI", 8, "bold"),
        ).pack(anchor="w", padx=12, pady=(8, 0))

        self.now_playing_label = tk.Label(
            now_card,
            text="---",
            fg="#e6edf3",
            bg=card_bg,
            font=("Segoe UI", 12, "bold"),
        )
        self.now_playing_label.pack(anchor="w", padx=12, pady=(2, 10))

        # Action Bar
        bar = tk.Frame(self.root, bg=bg)
        bar.pack(fill="x", padx=18, pady=(0, 10))

        btn_cfg = {"fg": "#ffffff", "bd": 0, "padx": 12, "pady": 6, "font": ("Segoe UI", 9, "bold"), "cursor": "hand2"}

        tk.Button(bar, text="+ ADD GAME", bg="#238636", activebackground="#2ea043", command=self.add_game, **btn_cfg).pack(side="left", padx=(0, 6))
        tk.Button(bar, text="REMOVE", bg="#b62324", activebackground="#da3633", command=self.remove_game, **btn_cfg).pack(side="left", padx=(0, 6))
        tk.Button(bar, text="PAUSE / RESUME", bg="#9e6a03", activebackground="#bb8009", command=self.toggle_pause, **btn_cfg).pack(side="left", padx=(0, 6))
        tk.Button(bar, text="RESET TIME", bg="#1f6feb", activebackground="#388bfd", command=self.reset_time, **btn_cfg).pack(side="left", padx=(0, 6))
        tk.Button(bar, text="RENAME", bg="#6e40c9", activebackground="#8957e5", command=self.rename_game, **btn_cfg).pack(side="left")

        self.startup_var = tk.BooleanVar(value=is_startup_enabled())
        tk.Checkbutton(
            bar,
            text="Run on startup",
            variable=self.startup_var,
            command=self._on_toggle_startup,
            bg=bg,
            fg="#c9d1d9",
            selectcolor=card_bg,
            activebackground=bg,
            activeforeground="#ffffff",
            font=("Segoe UI", 9),
        ).pack(side="right")

        # Table (Treeview)
        table_frame = tk.Frame(self.root, bg=card_bg, highlightbackground=border, highlightthickness=1)
        table_frame.pack(fill="both", expand=True, padx=18, pady=(0, 10))

        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Dark.Treeview",
            background=card_bg,
            foreground="#e6edf3",
            fieldbackground=card_bg,
            borderwidth=0,
            rowheight=30,
            font=("Segoe UI", 10),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background="#11161d",
            foreground="#8b949e",
            borderwidth=0,
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Dark.Treeview", background=[("selected", "#1f2937")], foreground=[("selected", "#ffffff")])

        cols = ("name", "total", "session", "last_played", "status")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", style="Dark.Treeview", selectmode="browse")

        self.tree.heading("name", text="NAME", anchor="w")
        self.tree.heading("total", text="TOTAL TIME", anchor="center")
        self.tree.heading("session", text="SESSION", anchor="center")
        self.tree.heading("last_played", text="LAST PLAYED", anchor="center")
        self.tree.heading("status", text="STATUS", anchor="center")

        self.tree.column("name", width=240, anchor="w")
        self.tree.column("total", width=110, anchor="center")
        self.tree.column("session", width=100, anchor="center")
        self.tree.column("last_played", width=110, anchor="center")
        self.tree.column("status", width=110, anchor="center")

        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Footer
        footer = tk.Frame(self.root, bg=bg)
        footer.pack(fill="x", padx=18, pady=(0, 10))
        tk.Label(footer, text="Minimize sends app to System Tray", fg="#6e7681", bg=bg, font=("Segoe UI", 8)).pack(side="left")
        tk.Label(footer, text=APP_VERSION, fg="#6e7681", bg=bg, font=("Consolas", 8)).pack(side="right")

    # ---------------- Persistência ----------------
    def _load_data(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if not os.path.exists(DATA_FILE):
            return
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for g in data.get("games", []):
                self.games[g["id"]] = g
                self.session_times[g["id"]] = 0.0
        except Exception as e:
            messagebox.showwarning("Aviso", f"Erro ao carregar dados salvos:\n{e}")

    def _save_data(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        payload = {"version": 1, "games": list(self.games.values())}
        tmp_file = DATA_FILE + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(tmp_file, DATA_FILE)

    # ---------------- Ações ----------------
    def _get_selected_id(self) -> str | None:
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Seleção", "Selecione um jogo na lista primeiro.")
            return None
        return sel[0]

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
            "last_played": "---",
            "paused": False,
            # Campos reservados para v2.0 (ScreenScraper / TheGamesDB / HLTB)
            "metadata": {
                "cover_path": None,
                "hltb_main_hours": None,
                "tgdb_id": None,
            },
        }
        self.session_times[game_id] = 0.0
        self._save_data()
        self._refresh_table()

    def remove_game(self):
        gid = self._get_selected_id()
        if not gid:
            return
        name = self.games[gid]["name"]
        if messagebox.askyesno("Confirmar remoção", f"Remover '{name}' da lista?"):
            del self.games[gid]
            self.session_times.pop(gid, None)
            if self.active_game_id == gid:
                self.active_game_id = None
            self._save_data()
            self._refresh_table()

    def toggle_pause(self):
        gid = self._get_selected_id()
        if not gid:
            return
        self.games[gid]["paused"] = not self.games[gid]["paused"]
        self._save_data()
        self._refresh_row(gid)

    def reset_time(self):
        gid = self._get_selected_id()
        if not gid:
            return
        name = self.games[gid]["name"]
        if messagebox.askyesno("Resetar Tempo", f"Zerar todo o tempo registrado de '{name}'?"):
            self.games[gid]["total_seconds"] = 0.0
            self.games[gid]["last_played"] = "---"
            self.session_times[gid] = 0.0
            self._save_data()
            self._refresh_row(gid)

    def rename_game(self):
        gid = self._get_selected_id()
        if not gid:
            return
        new_name = simpledialog.askstring("Renomear", "Novo nome:", initialvalue=self.games[gid]["name"], parent=self.root)
        if new_name and new_name.strip():
            self.games[gid]["name"] = new_name.strip()
            self._save_data()
            self._refresh_row(gid)

    def _on_toggle_startup(self):
        try:
            set_startup_enabled(self.startup_var.get())
        except OSError as e:
            messagebox.showerror("Erro", f"Não foi possível alterar a inicialização:\n{e}")
            self.startup_var.set(is_startup_enabled())

    # ---------------- Tabela & Loop de Rastreamento ----------------
    def _row_values(self, g: dict) -> tuple:
        gid = g["id"]
        sess = self.session_times.get(gid, 0.0)
        sess_str = format_duration(sess) if sess > 0 else "---"
        if g["paused"]:
            status = "PAUSED"
        elif self.active_game_id == gid:
            status = "PLAYING"
        else:
            status = "TRACKING"
        return (g["name"], format_duration(g["total_seconds"]), sess_str, g["last_played"], status)

    def _refresh_table(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        # Ordena pelo jogado mais recentemente
        sorted_games = sorted(self.games.values(), key=lambda x: x["last_played"], reverse=True)
        for g in sorted_games:
            self.tree.insert("", "end", iid=g["id"], values=self._row_values(g))

    def _refresh_row(self, gid: str):
        if self.tree.exists(gid):
            self.tree.item(gid, values=self._row_values(self.games[gid]))

    def _find_matching_game(self, exe_path: str | None, exe_name: str | None) -> str | None:
        if not exe_name:
            return None
        # 1. Prioriza correspondência exata pelo caminho completo
        if exe_path:
            for gid, g in self.games.items():
                if not g["paused"] and g["exe_path"] == exe_path:
                    return gid
        # 2. Fallback pelo nome do executável (útil se o jogo rodar elevado)
        for gid, g in self.games.items():
            if not g["paused"] and g["exe_name"] == exe_name:
                return gid
        return None

    def _tick(self):
        now = time.monotonic()
        delta = now - self.last_tick
        self.last_tick = now

        # Ignora saltos grandes (ex: PC entrou em suspensão/hibernação)
        if not (0 < delta < 5.0):
            delta = 0.0

        exe_path, exe_name = get_active_executable()
        matched_id = self._find_matching_game(exe_path, exe_name)
        prev_active = self.active_game_id
        self.active_game_id = matched_id

        if matched_id and delta > 0:
            g = self.games[matched_id]
            g["total_seconds"] += delta
            self.session_times[matched_id] = self.session_times.get(matched_id, 0.0) + delta
            g["last_played"] = date.today().isoformat()

            self.status_badge.config(text="● TRACKING", fg="#3fb950")
            self.now_playing_label.config(text=f"{g['name']}   ({format_duration(self.session_times[matched_id])})")
            self._refresh_row(matched_id)

            self.ticks_since_save += 1
            if self.ticks_since_save >= 20:
                self._save_data()
                self.ticks_since_save = 0
        else:
            self.status_badge.config(text="● IDLE", fg="#8b949e")
            self.now_playing_label.config(text="---")
            if self.ticks_since_save > 0:
                self._save_data()
                self.ticks_since_save = 0

        if prev_active and prev_active != matched_id and prev_active in self.games:
            self._refresh_row(prev_active)

        self.root.after(1000, self._tick)

    # ---------------- System Tray ----------------
    def _setup_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem("Abrir", lambda icon, item: self.root.after(0, self.show_window), default=True),
            pystray.MenuItem("Sair", lambda icon, item: self.root.after(0, self.quit_app)),
        )
        self.tray_icon = pystray.Icon(APP_NAME, create_tray_icon_image(), "Game Time Tracker", menu)
        self.tray_icon.run_detached()

    def _on_unmap(self, event):
        if event.widget == self.root and self.root.state() == "iconic":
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
