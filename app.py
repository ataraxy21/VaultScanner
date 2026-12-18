"""Vault Scanner overlay and local exports."""
import copy
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from desktop import ReusableWindowCapture, capture_game as capture_windows_game
from ledger import (
    UNCLASSIFIED, VAULTS, export_data, is_gem, item_display_name, item_rows, log_snapshot,
    merge_scan, read_log, remove_item, resume_tracking, save_json, untracked_session,
    update_item, vault_type, write_exports,
)
from ocr import Catalog, Engine, scan_reliquaries
from prices import Estimate, MarketCache, RETRY_DELAY, estimates, feeds_for_vault

VERSION = "1.1.0"
LOG = logging.getLogger(__name__)
LINUX = sys.platform.startswith("linux")
DATA = (Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config"))) if LINUX
        else Path(os.getenv("LOCALAPPDATA", str(Path.home())))) / "VaultScanner"
PREVIOUS_DATA_FOLDER = "VaultLedgerLocal"  # Used only for upgrades from the previous release.
ASSETS = Path(sys.argv[0]).resolve().parent
HOTKEY_MODIFIERS = {"Ctrl": (2, (0x11,)), "Shift": (4, (0x10,)),
                    "Alt": (1, (0x12,)), "Win": (8, (0x5B, 0x5C))}
HOTKEY_KEYS = {
    **{chr(code): code for code in (*range(0x30, 0x3A), *range(0x41, 0x5B))},
    **{f"F{i}": 0x6F + i for i in range(1, 25)},
    "Backspace": 0x08, "Tab": 0x09, "Enter": 0x0D, "Space": 0x20,
    "Page Up": 0x21, "Page Down": 0x22, "End": 0x23, "Home": 0x24,
    "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28,
    "Insert": 0x2D, "Delete": 0x2E,
}
KEY_NAMES = {code: name for name, code in HOTKEY_KEYS.items()}
DEFAULTS = {
    "log": "", "hotkey": "Ctrl+Shift+F8", "dashboard_hotkey": "Ctrl+Shift+F9",
    "threshold": 0, "output": "",
    "track_data": True, "price_check": False, "market_league": "",
}
BG, PANEL, TEXT, MUTED, GOLD = "#14181c", "#20262b", "#f0e9df", "#b7b0a5", "#e9be78"


def hotkey_codes(value):
    *parts, key = [part.strip().casefold() for part in value.split("+")]
    modifiers = {name.casefold(): flag for name, (flag, _) in HOTKEY_MODIFIERS.items()}
    codes = {name.casefold(): code for name, code in HOTKEY_KEYS.items()}
    if len(set(parts)) != len(parts) or any(part not in modifiers for part in parts) or key not in codes:
        raise ValueError("Choose a supported key combination.")
    code = codes[key]
    if not parts and not 0x70 <= code <= 0x87:
        raise ValueError("Hold Ctrl, Shift, Alt, or Win, or press a function key by itself.")
    return 0x4000 | sum(modifiers[part] for part in parts), code


def pressed_hotkey(keycode, is_down):
    if keycode in (0x10, 0x11, 0x12, 0x5B, 0x5C, *range(0xA0, 0xA6)):
        return None
    key = KEY_NAMES.get(keycode)
    if not key:
        raise ValueError("Use a letter, number, navigation key, or function key.")
    held = [name for name, (_, keys) in HOTKEY_MODIFIERS.items() if any(is_down(code) for code in keys)]
    shortcut = "+".join([*held, key])
    hotkey_codes(shortcut)
    return shortcut


def check_hotkey_availability(shortcuts):
    if LINUX:
        from linux_desktop import check_hotkey_availability as check_x11_hotkeys

        return check_x11_hotkeys(shortcuts)
    user = ctypes.windll.user32
    registered = []
    try:
        for identifier, shortcut in enumerate(shortcuts, 19001):
            if not user.RegisterHotKey(None, identifier, *hotkey_codes(shortcut)):
                raise ValueError(f"{shortcut} is unavailable. Choose another shortcut.")
            registered.append(identifier)
    finally:
        for identifier in registered:
            user.UnregisterHotKey(None, identifier)


def listen_hotkey(events, scan_key, dashboard_key, stop):
    if LINUX:
        from linux_desktop import listen_hotkey as listen_x11_hotkeys

        return listen_x11_hotkeys(events, scan_key, dashboard_key, stop)
    user = ctypes.windll.user32
    shortcuts = {1: ("scan", scan_key), 2: ("dashboard", dashboard_key)}
    user.MsgWaitForMultipleObjects.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
                                               wintypes.BOOL, wintypes.DWORD, wintypes.DWORD)
    user.MsgWaitForMultipleObjects.restype = wintypes.DWORD
    msg = wintypes.MSG()
    user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
    status = {}
    registered = []
    for identifier, (_, shortcut) in shortcuts.items():
        status[shortcuts[identifier][0]] = bool(user.RegisterHotKey(None, identifier, *hotkey_codes(shortcut)))
        if status[shortcuts[identifier][0]]:
            registered.append(identifier)
    events.put(("hotkeys", status))
    try:
        while not stop.is_set():
            # Wake when a registered hotkey arrives. The timeout lets settings
            # changes stop the listener even when its message queue is empty.
            if user.MsgWaitForMultipleObjects(0, None, False, 50, 0x0080) == 0xFFFFFFFF:
                stop.wait(0.015)
            while user.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 1):
                events.put((shortcuts[msg.wParam][0], time.perf_counter()))
    finally:
        for identifier in registered:
            user.UnregisterHotKey(None, identifier)


def import_previous_data():
    previous = DATA.with_name(PREVIOUS_DATA_FOLDER)
    for name in ("settings.json", "state.json"):
        source = previous / name
        destination = DATA / name
        if not destination.exists() and source.is_file():
            saved = json.loads(source.read_text(encoding="utf-8"))
            save_json(destination, saved)


def capture_game(analyze=None, *, reuse=None):
    if LINUX:
        from linux_desktop import capture_game as capture_x11_game

        image = capture_x11_game()
        return analyze(image) if analyze is not None else image
    return capture_windows_game(analyze, reuse=reuse)


class UiEvents(queue.Queue):
    """Wake the X11 Tk event loop even when its window is hidden."""
    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()
        self.signal = None
        self.detach = None

    def put(self, item, block=True, timeout=None):
        super().put(item, block, timeout)
        with self.lock:
            if self.signal is not None:
                self.signal()

    def attach(self, root, callback):
        signal, detach = self.pipe_signal(root, callback)
        with self.lock:
            self.signal, self.detach = signal, detach
            if not self.empty():
                signal()

    @staticmethod
    def pipe_signal(root, callback):
        receive, send = os.pipe()
        os.set_blocking(receive, False)
        os.set_blocking(send, False)

        def drain(_fd, _mask):
            os.read(receive, 65536)
            callback()

        def signal():
            try:
                os.write(send, b"\x00")
            except BlockingIOError:
                pass  # The pipe is already readable.

        def detach():
            try:
                root.deletefilehandler(receive)
            finally:
                os.close(receive)
                os.close(send)

        try:
            root.createfilehandler(receive, tk.READABLE, drain)
        except BaseException:
            os.close(receive)
            os.close(send)
            raise
        return signal, detach

    def close(self):
        with self.lock:
            self.signal = None
            detach, self.detach = self.detach, None
        if detach is not None:
            detach()


class App:
    def __init__(self, root, engine):
        self.root = root
        self.engine = engine
        names = json.loads((ASSETS / "items.json").read_text(encoding="utf-8"))
        unique_bases = json.loads((ASSETS / "unique-bases.json").read_text(encoding="utf-8"))
        divination_stacks = self.load(ASSETS / "divination-stacks.json", {})
        self.catalog = Catalog(names, unique_bases, divination_stacks)
        self.names = self.catalog.tags
        self.settings_path = DATA / "settings.json"
        self.state_path = DATA / "state.json"
        stored = self.load(self.settings_path, {})
        self.settings = {key: stored.get(key, default) for key, default in DEFAULTS.items()}
        previous_output = DATA.with_name(PREVIOUS_DATA_FOLDER) / "Exports"
        if self.settings["output"] and Path(self.settings["output"]) == previous_output:
            self.settings["output"] = DEFAULTS["output"]
        self.saved_state = self.load(self.state_path, {"visits": [], "revision": 0})
        self.state = self.saved_state if self.settings["track_data"] else untracked_session(self.saved_state)
        self.market = MarketCache()
        self.price_job = self.price_result = self.price_view = None
        self.events = UiEvents()
        self.event_wakeup = False
        self.pending = None
        self.pending_tracking = None
        self.scan_started = None
        self.capture_source = None
        self.scan_progress = None
        self.window_capture = ReusableWindowCapture() if not LINUX else None
        self.hotkeys = {}
        self.overlay = None
        self.overlay_id = None
        self.overlay_archived = False
        self.exporting = False
        self.quitting = False
        self.last_export = None
        self.next_export = 0
        self.next_log_poll = 0
        self.log_ok = False
        self.notice = ""
        self.export_notice = ""
        self.hotkey_stop = None
        self.settings_window = None
        self.tray = None
        root.title("Vault Scanner")
        if LINUX:
            from PIL import Image, ImageTk

            with Image.open(ASSETS / "vault.ico") as artwork:
                self.window_icon = ImageTk.PhotoImage(artwork.convert("RGBA"), master=root)
            root.iconphoto(True, self.window_icon)
        else:
            root.iconbitmap(default=str(ASSETS / "vault.ico"))
        root.configure(bg=BG, padx=16, pady=13)
        root.geometry(f"395x365+{max(0, root.winfo_screenwidth() - 425)}+75")
        root.protocol("WM_DELETE_WINDOW", self.request_quit if LINUX else self.minimize_to_tray)
        if not LINUX:
            root.bind("<Unmap>", self.on_unmap, add="+")
        if LINUX and self.settings["log"]:
            root.withdraw()
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TButton", font=("Segoe UI", 9), padding=(8, 6), background=PANEL, foreground=TEXT, borderwidth=0)
        style.map("TButton", background=[("active", "#35404a")])
        style.configure("Accent.TButton", background=GOLD, foreground=BG)
        style.map("Accent.TButton", background=[("active", "#f9d69f")])
        style.configure("Items.Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, rowheight=29, borderwidth=0, font=("Segoe UI", 10))
        style.map("Items.Treeview", background=[("selected", "#3b4a57")], foreground=[("selected", TEXT)])
        style.configure("Items.Treeview.Heading", background=BG, foreground=MUTED, relief="flat")
        style.configure("Shortcut.TEntry", foreground=TEXT, fieldbackground=PANEL)
        style.map("Shortcut.TEntry", fieldbackground=[("focus", "#3b4a57"), ("readonly", PANEL)])
        header = tk.Frame(root, bg=BG)
        header.pack(fill="x")
        tk.Label(header, text="Vault Scanner", font=("Georgia", 21), bg=BG, fg=TEXT).pack(side="left")
        ttk.Button(header, text="Options", command=self.configure).pack(side="right")
        self.log = self.label(root)
        self.log.pack(fill="x", pady=(8, 2))
        self.keys = self.label(root)
        self.keys.pack(fill="x")
        self.status = self.label(root, GOLD)
        self.status.pack(fill="x", pady=(4, 8))
        list_header = self.label(root, TEXT)
        list_header.configure(text="Recent vault visits")
        list_header.pack(fill="x")
        self.history = tk.Listbox(root, bg=PANEL, fg=TEXT, height=6, relief="flat", exportselection=False)
        self.history.pack(fill="both", expand=True, pady=(4, 6))
        self.history.bind("<Double-Button-1>", lambda event: self.review())
        self.history.bind("<Return>", lambda event: self.review())
        self.history_ids = []
        actions = tk.Frame(root, bg=BG)
        actions.pack(fill="x")
        ttk.Button(actions, text="Output folder", command=self.open_output).pack(side="left")
        ttk.Button(actions, text="Quit", command=self.request_quit).pack(side="right")
        self.export_status = self.label(root)
        self.export_status.pack(fill="x", pady=(6, 0))
        self.start_hotkey()
        LOG.info("Starting the tray")
        self.start_tray()
        LOG.info("Reading the initial vault state")
        self.tick()

    def start_tray(self):
        if LINUX:
            return
        from PIL import Image
        from pystray import Icon, Menu, MenuItem

        def open_dashboard(_icon, _item):
            self.events.put(("dashboard", None))

        def exit_app(_icon, _item):
            self.events.put(("quit", None))

        with Image.open(ASSETS / "vault.ico") as artwork:
            self.tray = Icon(
                "VaultScanner", artwork.convert("RGBA"), "Vault Scanner",
                Menu(MenuItem("Open dashboard", open_dashboard, default=True),
                     MenuItem("Exit", exit_app)),
            )
        self.tray.run_detached()

    def on_unmap(self, event):
        if event.widget is self.root:
            self.root.after_idle(self.hide_minimized)

    def hide_minimized(self):
        if self.root.state() == "iconic":
            self.minimize_to_tray()

    def minimize_to_tray(self):
        self.hide_overlay()
        self.root.withdraw()

    @staticmethod
    def load(path, fallback):
        if not path.exists():
            return fallback
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def label(parent, color=MUTED):
        return tk.Label(parent, bg=BG, fg=color, justify="left", anchor="w", wraplength=355, font=("Segoe UI", 9))

    def stop_hotkey(self):
        if self.hotkey_stop:
            self.hotkey_stop.set()
            self.hotkey_thread.join()
            self.hotkey_stop = None

    def start_hotkey(self):
        self.stop_hotkey()
        self.hotkey_stop = threading.Event()
        self.hotkey_thread = threading.Thread(target=listen_hotkey, daemon=True, args=(
            self.events, self.settings["hotkey"], self.settings["dashboard_hotkey"], self.hotkey_stop))
        self.hotkey_thread.start()

    def commit(self, state):
        if self.settings["track_data"]:
            save_json(self.state_path, state, compact=True)
            self.saved_state = state
        self.state = state

    def enable_event_wakeup(self):
        try:
            self.events.attach(self.root, self.event_tick)
        except (OSError, tk.TclError):
            return  # Keep the regular queue poll if native notification is unavailable.
        self.event_wakeup = True

    def event_tick(self):
        if self.event_wakeup:
            self.tick(periodic=False)

    def poll_log(self):
        self.log_ok = False
        path = self.settings["log"]
        if not path:
            self.log.configure(text="Choose Path of Exile’s Client.txt in Options.")
            return
        try:
            state = log_snapshot(self.state)
            if self.settings["track_data"]:
                read_log(Path(path), state)
            else:
                previous = self.saved_state.get("active", {}).get("id", "")
                read_log(Path(path), state, archive_only=previous)
            if state != self.state:
                # Save real zone changes together with their log offset. Chat
                # alone can be reread harmlessly if the app stops before a save.
                previous_cursor = self.state.get("cursor") or {}
                log_replaced = previous_cursor.get("identity") != state["cursor"]["identity"]
                if log_replaced or {**self.state, "cursor": state["cursor"]} != state:
                    self.commit(state)
                else:
                    self.state = state
            self.log_ok = True
            self.log.configure(text=f"Client.txt · {state.get('area', 'waiting for an area entry')}")
        except OSError as error:
            self.log.configure(text=f"Client.txt unavailable · {error}")

    def tick(self, *, periodic=True):
        now = time.monotonic()
        refresh = now >= self.next_log_poll
        if refresh:
            self.next_log_poll = now + 0.20
            self.poll_log()
            active_id = self.state.get("active", {}).get("id")
            if self.overlay and not self.overlay_archived and self.overlay_id != active_id:
                self.hide_overlay()
        while not self.events.empty():
            refresh = True
            kind, value = self.events.get_nowait()
            if kind == "scan":
                self.scan(started=value)
            elif kind == "dashboard" and not self.quitting:
                self.root.deiconify()
                self.root.lift()
            elif kind == "quit":
                self.request_quit()
            elif kind == "hotkeys":
                self.hotkeys = value
                failed = [self.settings[key] for action, key in (("scan", "hotkey"), ("dashboard", "dashboard_hotkey"))
                          if not value.get(action)]
                if failed:
                    self.show_scan_status(f"Shortcut unavailable: {', '.join(failed)}. Choose another in Options.")
            elif kind == "ocr":
                self.finish_scan(value)
            elif kind == "prices":
                self.finish_prices(value)
            elif kind == "export":
                self.exporting = False
                if isinstance(value, Exception):
                    self.export_notice = f"Export pending · {value}"
                    self.next_export = time.monotonic() + 4
                else:
                    self.last_export = value
                    self.export_notice = ""
        self.export()
        if refresh:
            self.refresh()
        if self.quitting and not self.pending and not self.exporting:
            self.event_wakeup = False
            self.events.close()
            self.root.destroy()
            return
        if periodic:
            self.root.after(200 if self.event_wakeup else 15, self.tick)

    def request_quit(self):
        self.quitting = True
        self.next_export = 0
        if self.price_job:
            self.price_job[1].set()
        self.root.after_idle(lambda: self.tick(periodic=False))

    def refresh(self):
        scan_key = self.settings["hotkey"]
        dashboard_key = self.settings["dashboard_hotkey"]
        scan_status = " (unavailable)" if self.hotkeys.get("scan") is False else ""
        dashboard_status = " (unavailable)" if self.hotkeys.get("dashboard") is False else ""
        self.keys.configure(text=f"Scan  {scan_key}{scan_status}  ·  Dashboard  {dashboard_key}{dashboard_status}")
        self.status.configure(text=self.notice)
        recent = self.saved_state["visits"][-40:][::-1]
        rows = [f"{v['exited'][:16].replace('T', ' ')}  ·  {vault_type(v, self.names)}" for v in recent]
        ids = [v["id"] for v in recent]
        if ids != self.history_ids or tuple(rows) != self.history.get(0, "end"):
            self.history_ids = ids
            self.history.delete(0, "end")
            for row in rows:
                self.history.insert("end", row)
        count = len(self.state["visits"])
        status = self.export_notice or ("Writing JSON and Excel…" if self.exporting else f"{count} saved vault visit(s)")
        if not self.settings["track_data"]:
            status = "Tracking paused · scans stay in memory"
        self.export_status.configure(text=status)

    def worker(self, event, task):
        def run():
            try:
                result = task()
            except Exception as error:
                result = error
            self.events.put((event, result))
        threading.Thread(target=run, daemon=True).start()

    def show_scan_status(self, message):
        self.notice = message
        self.refresh()
        self.root.deiconify()
        self.root.lift()

    def scan(self, source="Scan hotkey", *, started=None):
        if self.quitting or self.pending or (self.settings_window and self.settings_window.winfo_exists()):
            return
        self.poll_log()
        active = self.state.get("active")
        if not self.log_ok:
            detail = "select Client.txt in Options" if not self.settings["log"] else self.log.cget("text")
            self.show_scan_status(f"{source} received. {detail}.")
            return
        if not active:
            area = self.state.get("area", "no area entry yet")
            self.show_scan_status(f"{source} received. Client.txt shows {area}. Waiting for a vault entry.")
            return
        self.pending = active["id"]
        self.pending_tracking = self.settings["track_data"]
        self.scan_started = started if started is not None else time.perf_counter()
        self.capture_source = None
        self.notice = f"{source} received. Reading the screen…"
        self.hide_overlay()
        self.root.withdraw()
        self.root.after_idle(self.capture_scan)

    def capture_scan(self):
        threshold = self.settings["threshold"]
        self.capture_source = "Path of Exile window"
        progress = self.scan_progress = tk.Toplevel(self.root)
        progress.overrideredirect(True)
        progress.attributes("-topmost", True)
        progress.geometry(f"+{max(0, progress.winfo_screenwidth() - 230)}+50")
        label = self.label(progress, GOLD)
        label.configure(text="Reading reliquary cards…", padx=12, pady=8)
        label.pack()
        vault = self.find_vault(self.state, self.pending)
        arkhon_vault = bool(vault and vault_type(vault, self.names) == "Arkhon's Vault")

        def read_rewards():
            capture_started = time.perf_counter()

            def analyze(image):
                ocr_started = time.perf_counter()
                if self.engine is None:
                    LOG.info("Initializing Tesseract for the first scan")
                    self.engine = Engine(ASSETS, parallel_fallback=True)
                    LOG.info("Tesseract initialized")
                scan_info = {}
                items, unmatched, cards = scan_reliquaries(
                    self.engine, image, self.catalog, threshold, arkhon_vault=arkhon_vault, scan_info=scan_info,
                )
                return (
                    items, unmatched, cards, ocr_started - capture_started,
                    time.perf_counter() - ocr_started, scan_info["path"],
                )

            return capture_game(analyze, reuse=self.window_capture)

        self.worker("ocr", read_rewards)

    def find_vault(self, state, vault_id):
        active = state.get("active")
        if active and active["id"] == vault_id:
            return active
        return next((v for v in reversed(state["visits"]) if v["id"] == vault_id), None)

    def vault_for_update(self, vault_id):
        state = self.state
        active = state.get("active")
        if active and active["id"] == vault_id:
            vault = copy.deepcopy(active)
            return {**state, "active": vault}, vault
        visits = state["visits"]
        for index in range(len(visits) - 1, -1, -1):
            if visits[index]["id"] == vault_id:
                vault = copy.deepcopy(visits[index])
                updated_visits = visits.copy()
                updated_visits[index] = vault
                return {**state, "visits": updated_visits}, vault
        return state, None

    def finish_scan(self, result):
        vault_id, self.pending = self.pending, None
        tracking = getattr(self, "pending_tracking", None)
        self.pending_tracking = None
        started = getattr(self, "scan_started", None)
        capture_source = getattr(self, "capture_source", None)
        self.scan_started = None
        self.capture_source = None
        if self.scan_progress is not None:
            self.scan_progress.destroy()
            self.scan_progress = None
        if isinstance(result, Exception):
            self.show_scan_status(f"Scan failed · {result}")
            return
        if tracking is not None and tracking != self.settings["track_data"]:
            self.show_scan_status("Tracking changed during the scan. Scan again to use the new setting.")
            return
        state, vault = self.vault_for_update(vault_id)
        if vault is None:
            self.show_scan_status("The scan completed, but its vault record could not be found.")
            return
        items, unmatched, card_count, capture_time, ocr_time, scan_path = result
        merge_scan(vault, items, unmatched)
        if "exited" in vault:
            state["revision"] += 1
        try:
            self.commit(state)
        except OSError as error:
            self.show_scan_status(f"Local save failed · {error}")
            return
        if card_count:
            self.notice = f"Last scan read {len(items)} of {card_count} reliquary cards."
        else:
            self.notice = "No reward title found. Move so the item names are clear."
        if capture_source:
            self.notice += f"  ·  {capture_source}"
        self.notice += f"\nCapture {capture_time:.2f} s  ·  OCR {ocr_time:.2f} s"
        if started is not None:
            self.notice += f"  ·  Total {time.perf_counter() - started:.2f} s"
        self.notice += f"\n{scan_path}"
        unreadable = [label for label in unmatched if label.endswith(" · stack size unreadable")]
        if unreadable:
            self.notice += "\n" + "\n".join(unreadable[:3])
        if "exited" not in vault:
            self.show_overlay(vault)
        else:
            self.show_scan_status(self.notice)

    def export(self):
        if (not self.settings["track_data"] or not self.state["visits"] or self.pending
                or self.exporting or time.monotonic() < self.next_export):
            return
        folder = self.output_folder()
        key = (str(folder), self.state["revision"])
        if self.last_export == key:
            return
        # Log and item updates replace visit records, so this revision stays readable in the worker.
        visits = self.state["visits"]
        self.exporting = True

        def write():
            write_exports(folder, export_data(visits, self.names))
            return key

        self.worker("export", write)

    def output_folder(self):
        return ASSETS / (self.settings["output"] or "exports")

    def open_output(self):
        folder = self.output_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if LINUX:
                subprocess.Popen(["xdg-open", str(folder)])
            else:
                os.startfile(str(folder))
        except OSError as error:
            messagebox.showerror("Output folder", str(error), parent=self.root)

    def hide_overlay(self):
        if self.overlay:
            self.overlay.destroy()
            self.overlay = None
        self.overlay_id = None
        self.price_view = None

    def review(self):
        selected = self.history.curselection()
        if selected:
            vault = self.find_vault(self.saved_state, self.history_ids[selected[0]])
        else:
            vault = self.state.get("active")
        if vault:
            self.show_overlay(vault)

    def show_overlay(self, vault):
        self.hide_overlay()
        self.overlay_id = vault["id"]
        self.overlay_archived = "exited" in vault
        overlay = self.overlay = tk.Toplevel(self.root)
        overlay.title("Saved vault" if self.overlay_archived else "Current vault")
        overlay.attributes("-topmost", True)
        overlay.protocol("WM_DELETE_WINDOW", self.hide_overlay)
        overlay.configure(bg=BG, padx=14, pady=10)
        priced = self.settings["price_check"]
        width = 588 if priced else 470
        overlay.geometry(f"{width}x330+{max(0, overlay.winfo_screenwidth() - width - 25)}+70")
        overlay.minsize(320, 235)
        summary = self.label(overlay, GOLD)
        rows = list(item_rows(vault))
        total = sum(item["quantity"] for item in rows)
        summary.configure(text=f"{vault_type(vault, self.names)}  ·  {total} total  ·  {vault['scans']} scans")
        summary.pack(fill="x", pady=(0, 6))
        if not self.overlay_archived and self.notice:
            status = self.label(overlay)
            status.configure(text=self.notice)
            status.pack(fill="x", pady=(0, 5))
        editable = not self.overlay_archived or self.settings["track_data"]
        if rows:
            items = self.show_item_rows(overlay, vault, rows, priced=priced, editable=editable)
            if priced:
                market_status = self.label(overlay)
                market_status.pack(fill="x", pady=(5, 0))
                self.price_view = items, market_status
                self.refresh_prices()
        else:
            table = tk.Frame(overlay, bg=PANEL)
            table.pack(fill="both", expand=True)
            tk.Label(table, text="No items registered", bg=PANEL, fg=MUTED, padx=10, pady=10,
                     font=("Segoe UI", 10)).pack(anchor="nw")
        if editable:
            controls = tk.Frame(overlay, bg=BG)
            controls.pack(fill="x", pady=(6, 0))
            ttk.Button(controls, text="Add item", command=lambda: self.edit_item(vault["id"])).pack(side="left")
            ttk.Button(controls, text="Vault type", command=lambda: self.edit_type(vault["id"])).pack(side="right")

    def show_item_rows(self, parent, vault, rows, *, priced, editable):
        table = tk.Frame(parent, bg=PANEL)
        table.pack(fill="both", expand=True)
        columns = [("item", "Item", 295), ("qty", "Qty", 64)]
        if priced:
            columns.append(("value", "Market value", 110))
        if editable:
            columns.extend((("edit", "", 34), ("remove", "", 34)))
        items = ttk.Treeview(table, columns=[key for key, _, _ in columns], show="headings", selectmode="browse",
                             style="Items.Treeview")
        scroll = ttk.Scrollbar(table, orient="vertical", command=items.yview)
        items.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        items.pack(side="left", fill="both", expand=True)
        for column, heading, width in columns:
            anchor = "w" if column == "item" else "center"
            items.heading(column, text=heading, anchor=anchor)
            items.column(column, width=width, minwidth=width if column != "item" else 105,
                         anchor=anchor, stretch=column == "item")

        for item in rows:
            title = item_display_name(item, gem=is_gem(item["name"], self.names), show_corruption=True)
            values = [title, item["quantity"]]
            if priced:
                values.append("—")
            if editable:
                values.extend(("✎", "×"))
            items.insert("", "end", iid=item["id"], values=values)

        if not editable:
            return items

        def edit(item_id):
            self.edit_item(vault["id"], item_id)

        def remove(item_id):
            self.edit_vault(vault["id"], lambda current: remove_item(current, item_id))

        def click(event):
            if items.identify_region(event.x, event.y) != "cell":
                return
            item_id = items.identify_row(event.y)
            column = items.column(items.identify_column(event.x), "id")
            if column == "edit":
                edit(item_id)
                return "break"
            if column == "remove":
                remove(item_id)
                return "break"

        def double_click(event):
            if items.identify_region(event.x, event.y) == "cell" and items.identify_column(event.x) in ("#1", "#2"):
                edit(items.identify_row(event.y))
            return "break"

        def act_on_selection(action):
            selected = items.selection()
            if selected:
                action(selected[0])
            return "break"

        def hover(event):
            action = (items.identify_region(event.x, event.y) == "cell"
                      and items.column(items.identify_column(event.x), "id") in ("edit", "remove"))
            items.configure(cursor="hand2" if action else "")

        items.bind("<Motion>", hover)
        items.bind("<Button-1>", click)
        items.bind("<Double-Button-1>", double_click)
        items.bind("<Return>", lambda event: act_on_selection(edit))
        items.bind("<Delete>", lambda event: act_on_selection(remove))
        return items

    def refresh_prices(self):
        if not self.price_view or not self.settings["price_check"] or self.quitting:
            return
        vault = self.find_vault(self.saved_state if self.overlay_archived else self.state, self.overlay_id)
        if not vault:
            return
        items, status = self.price_view
        feeds = feeds_for_vault(vault, self.names)
        preferred = self.settings["market_league"]
        snapshot, error, fresh = None, None, False
        if self.price_result:
            preference, requested, result, expires = self.price_result
            if preference == preferred:
                fresh = feeds <= requested and expires > time.monotonic()
                if isinstance(result, Exception):
                    error = result
                else:
                    snapshot = result
        quotes = estimates(vault, self.names, snapshot)
        chaos_per_divine = snapshot.chaos_per_divine if snapshot else None
        for item_id in items.get_children():
            items.set(item_id, "value", quotes.get(item_id, Estimate()).text(chaos_per_divine))
        if snapshot:
            total = sum(quotes.values(), Estimate())
            value = total.text(chaos_per_divine) if total.priced else "No matching prices"
            text = f"poe.ninja · {snapshot.league} · {value}"
            if snapshot.unavailable:
                text += " · Some categories unavailable"
            assumptions = []
            if total.assumes_uncorrupted:
                assumptions.append("uncorrupted")
            if total.assumes_zero_quality:
                assumptions.append("0% quality")
            if assumptions:
                text += "\n* Assumes " + " and ".join(assumptions) + " where details are missing"
        elif not feeds:
            text = "poe.ninja · No price feed for these rewards"
        elif fresh and error:
            text = f"poe.ninja · {error}" if isinstance(error, ValueError) else "poe.ninja · Prices unavailable"
        else:
            text = "poe.ninja · Loading prices…"
        status.configure(text=text)
        if feeds and not fresh and self.price_job is None:
            stop = threading.Event()
            self.price_job = (preferred, feeds), stop
            self.worker("prices", lambda: self.market.fetch(preferred, feeds, stop))

    def finish_prices(self, result):
        (preferred, feeds), stop = self.price_job
        self.price_job = None
        if not stop.is_set() and self.settings["price_check"]:
            expires = time.monotonic() + RETRY_DELAY if isinstance(result, Exception) else result.expires
            self.price_result = preferred, feeds, result, expires
        self.refresh_prices()

    def edit_item(self, vault_id, item_id=None):
        parent = self.overlay
        current = self.find_vault(self.state, vault_id)
        if not current:
            return
        existing = next((item for item in item_rows(current) if item["id"] == item_id), None)
        if item_id is not None and existing is None:
            return
        dialog = tk.Toplevel(parent)
        dialog.title("Edit item" if existing else "Add item")
        dialog.transient(parent)
        dialog.configure(bg=BG, padx=14, pady=12)
        name_value = tk.StringVar(value=existing["name"] if existing else "")
        amount_value = tk.StringVar(value=existing["quantity"] if existing else 1)
        name_entry = ttk.Entry(dialog, width=45, textvariable=name_value)
        amount_entry = ttk.Entry(dialog, width=12, textvariable=amount_value)
        for title, entry in (("Item name", name_entry), ("Quantity", amount_entry)):
            label = self.label(dialog, TEXT)
            label.configure(text=title)
            label.pack(anchor="w")
            entry.pack(anchor="w", pady=(2, 8))

        def save(event=None):
            name = name_value.get().strip()[:120]
            if not name:
                messagebox.showerror("Item name", "Enter the item name.", parent=dialog)
                return
            try:
                amount = int(amount_value.get())
                if not 0 <= amount <= 999999999:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Quantity", "Enter a whole number from 0 to 999999999.", parent=dialog)
                return
            if not existing or name != existing["name"]:
                name = self.catalog.lookup(name) or name

            def edit(vault):
                update_item(vault, item_id, name, amount, self.names)

            dialog.destroy()
            self.edit_vault(vault_id, edit)

        actions = tk.Frame(dialog, bg=BG)
        actions.pack(fill="x")
        ttk.Button(actions, text="Save", command=save, style="Accent.TButton").pack(side="right")
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right", padx=(0, 5))
        dialog.bind("<Return>", save)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        dialog.wait_visibility()
        dialog.grab_set()
        if existing:
            amount_entry.selection_range(0, "end")
            amount_entry.focus_set()
        else:
            name_entry.focus_set()

    def edit_type(self, vault_id):
        dialog = tk.Toplevel(self.overlay)
        dialog.title("Vault type")
        dialog.transient(self.overlay)
        for name in ("Automatic", *VAULTS, UNCLASSIFIED):
            def choose(value=name):
                dialog.destroy()
                self.edit_vault(vault_id, lambda vault: vault.__setitem__(
                    "type_override", None if value == "Automatic" else value))
            ttk.Button(dialog, text=name, command=choose).pack(fill="x", padx=8, pady=3)

    def edit_vault(self, vault_id, edit):
        state, vault = self.vault_for_update(vault_id)
        if not vault:
            return
        edit(vault)
        if "exited" in vault:
            state["revision"] += 1
        try:
            self.commit(state)
        except OSError as error:
            messagebox.showerror("Local save failed", str(error), parent=self.overlay or self.root)
            return
        self.show_overlay(vault)

    def shortcut_entry(self, parent, value, hint):
        display = tk.StringVar(value=value.get())
        entry = ttk.Entry(parent, textvariable=display, state="readonly",
                          style="Shortcut.TEntry", cursor="hand2")

        def begin(event):
            entry.focus_set()
            display.set("Press shortcut…")
            return "break"

        def reset(event):
            display.set(value.get())
            hint.set("")

        def record(event):
            if event.keysym == "Escape":
                reset(event)
                parent.focus_set()
                return "break"
            try:
                if LINUX:
                    from linux_desktop import shortcut_for_event

                    shortcut = shortcut_for_event(event)
                    if shortcut:
                        hotkey_codes(shortcut)
                else:
                    user = ctypes.windll.user32
                    user.GetKeyState.argtypes = (ctypes.c_int,)
                    user.GetKeyState.restype = ctypes.c_short
                    shortcut = pressed_hotkey(event.keycode, lambda code: user.GetKeyState(code) < 0)
            except ValueError as error:
                if event.keysym == "Tab":
                    return
                hint.set(str(error))
                return "break"
            if shortcut:
                value.set(shortcut)
                reset(event)
                parent.focus_set()
            return "break"

        entry.bind("<Button-1>", begin)
        entry.bind("<FocusIn>", begin)
        entry.bind("<FocusOut>", reset)
        entry.bind("<KeyPress>", record)
        return entry

    def configure(self):
        if self.settings_window and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        window = self.settings_window = tk.Toplevel(self.root)
        window.title("Vault Scanner Options")
        window.transient(self.root)
        window.configure(bg=BG, padx=16, pady=12)
        window.attributes("-topmost", True)
        self.stop_hotkey()

        def restore_shortcuts(event):
            if event.widget is window:
                self.settings_window = None
                if not self.quitting:
                    self.start_hotkey()

        window.bind("<Destroy>", restore_shortcuts)
        fields = {}
        hint = tk.StringVar(value="")
        labels = [
            ("log", "Path of Exile Client.txt"),
            ("output", "JSON and Excel output folder"),
            ("hotkey", "Scan hotkey"),
            ("dashboard_hotkey", "Dashboard hotkey"),
            ("threshold", "OCR threshold from 0 to 255. Zero is automatic."),
            ("market_league", "poe.ninja league. Leave blank for the current trade league."),
        ]
        for row, (name, title) in enumerate(labels):
            label = self.label(window, TEXT)
            label.configure(text=title)
            label.grid(row=row * 2, column=0, sticky="w")
            initial = str(self.output_folder()) if name == "output" else self.settings[name]
            value = fields[name] = tk.StringVar(value=initial)
            if name in {"hotkey", "dashboard_hotkey"}:
                shortcut = self.shortcut_entry(window, value, hint)
                shortcut.grid(row=row * 2 + 1, column=0, pady=(2, 7), sticky="ew")
            else:
                ttk.Entry(window, textvariable=value, width=58).grid(row=row * 2 + 1, column=0, pady=(2, 7), sticky="ew")
            if name in {"log", "output"}:
                def browse(var=value, folder=name == "output"):
                    path = filedialog.askdirectory(parent=window) if folder else filedialog.askopenfilename(parent=window)
                    if path:
                        var.set(path)
                ttk.Button(window, text="Browse", command=browse).grid(row=row * 2 + 1, column=1, padx=(6, 0))
        instructions = self.label(window)
        instructions.configure(text="Click a shortcut and press the keys. Esc cancels.")
        instructions.grid(row=len(labels) * 2, column=0, sticky="w")
        shortcut_status = self.label(window, GOLD)
        shortcut_status.configure(textvariable=hint)
        shortcut_status.grid(row=len(labels) * 2 + 1, column=0, sticky="w")
        track_data = tk.BooleanVar(value=self.settings["track_data"])
        price_check = tk.BooleanVar(value=self.settings["price_check"])
        toggles = tk.Frame(window, bg=BG)
        toggles.grid(row=len(labels) * 2 + 2, column=0, columnspan=2, sticky="w", pady=(1, 7))
        ttk.Checkbutton(toggles, text="Save vault tracking data", variable=track_data).pack(side="left", padx=(0, 12))
        ttk.Checkbutton(toggles, text="Check prices on poe.ninja", variable=price_check).pack(side="left")
        def save():
            settings = {key: value.get().strip() for key, value in fields.items()}
            settings["track_data"] = track_data.get()
            settings["price_check"] = price_check.get()
            tracking_changed = settings["track_data"] != self.settings["track_data"]
            pricing_changed = any(settings[key] != self.settings[key] for key in ("price_check", "market_league"))
            if settings["output"] and ASSETS / settings["output"] == ASSETS / "exports":
                settings["output"] = DEFAULTS["output"]
            changed_keys = any(settings[key] != self.settings[key] for key in ("hotkey", "dashboard_hotkey"))
            try:
                first, second = (hotkey_codes(settings[key]) for key in ("hotkey", "dashboard_hotkey"))
                if first == second:
                    raise ValueError("Choose different shortcuts for scan and dashboard.")
                settings["threshold"] = int(settings["threshold"])
                if not 0 <= settings["threshold"] <= 255:
                    raise ValueError("OCR threshold must be between 0 and 255.")
                if settings["log"] and not Path(settings["log"]).is_file():
                    raise ValueError("Choose an existing Path of Exile Client.txt file.")
                if changed_keys:
                    check_hotkey_availability((settings["hotkey"], settings["dashboard_hotkey"]))
                next_state = self.state
                if tracking_changed:
                    if settings["track_data"]:
                        next_state = resume_tracking(self.saved_state, self.state)
                        save_json(self.state_path, next_state, compact=True)
                    else:
                        next_state = untracked_session(self.saved_state)
                save_json(self.settings_path, settings)
            except (ValueError, OSError) as error:
                messagebox.showerror("Settings", str(error), parent=window)
                return
            self.settings = settings
            self.state = next_state
            if settings["track_data"]:
                self.saved_state = next_state
            if pricing_changed:
                if self.price_job:
                    self.price_job[1].set()
                self.price_result = None
            if pricing_changed or tracking_changed:
                self.hide_overlay()
            self.next_export = 0
            self.notice = ""
            window.destroy()
            self.root.withdraw()

        ttk.Button(window, text="Save options", style="Accent.TButton", command=save).grid(row=len(labels) * 2 + 3, column=1, pady=(8, 0))


def run_app():
    engine = Engine(ASSETS, parallel_fallback=True) if LINUX else None
    app = None
    try:
        LOG.info("Initializing Tk")
        root = tk.Tk()
        LOG.info("Building the dashboard")
        app = App(root, engine)
        try:
            if LINUX:
                root.after(0, app.enable_event_wakeup)
            LOG.info("Starting the dashboard event loop")
            root.mainloop()
        finally:
            app.events.close()
            if app.window_capture is not None:
                app.window_capture.close()
            if app.tray:
                app.tray.stop()
            app.stop_hotkey()
    finally:
        active_engine = app.engine if app is not None else engine
        if active_engine is not None:
            active_engine.close()


def main():
    if sys.argv[1:] == ["--version"]:
        print(f"Vault Scanner {VERSION}")
        return
    if LINUX:
        import fcntl

        DATA.mkdir(parents=True, exist_ok=True)
        with (DATA / "instance.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit("Vault Scanner is already running.") from None
            run_app()
        return
    if sys.platform != "win32":
        raise SystemExit("Vault Scanner requires Windows or Linux.")
    LOG.info("Initializing Windows integration")
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        user32.SetProcessDPIAware()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handles = []
    try:
        # Also exclude concurrent runs of the earlier release during the import.
        for name in ("VaultScanner", PREVIOUS_DATA_FOLDER):
            ctypes.set_last_error(0)
            handle = kernel32.CreateMutexW(None, False, f"Local\\{name}")
            status = ctypes.get_last_error()
            if not handle:
                raise ctypes.WinError(status)
            handles.append(handle)
            if status == 183:
                user32.MessageBoxW(None, "Vault Scanner or an earlier release is already running.", "Vault Scanner", 0)
                return

        set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = (wintypes.LPCWSTR,)
        set_app_id("VaultScanner.Local")
        DATA.mkdir(parents=True, exist_ok=True)
        import_previous_data()
        run_app()
    finally:
        for handle in handles:
            kernel32.CloseHandle(handle)


if __name__ == "__main__":
    main()
