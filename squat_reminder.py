"""
SquatReminder - a silent Windows system tray app that nags you to do squats
every N minutes of *active* desk time.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import pystray
from PIL import Image, ImageDraw
from pystray import Menu, MenuItem

# ---------------------------------------------------------------------------
# Windows API bindings
# ---------------------------------------------------------------------------

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
user32.GetLastInputInfo.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
user32.GetMonitorInfoW.restype = wintypes.BOOL
kernel32.GetTickCount.restype = wintypes.DWORD
shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
shell32.SHQueryUserNotificationState.restype = ctypes.c_long

# SHQueryUserNotificationState return values we treat as "user is busy":
#   2 QUNS_BUSY, 3 QUNS_RUNNING_D3D_FULL_SCREEN,
#   4 QUNS_PRESENTATION_MODE, 6 QUNS_QUIET_TIME
BUSY_STATES = {2, 3, 4, 6}

MONITOR_DEFAULTTONEAREST = 2
SM_CXSCREEN = 0
SM_CYSCREEN = 1


def get_raw_idle_seconds() -> float:
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(lii)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    return (kernel32.GetTickCount() - lii.dwTime) / 1000.0


def get_notification_state() -> int:
    state = ctypes.c_int(0)
    try:
        hr = shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if hr == 0:
            return state.value
    except OSError:
        pass
    return 0


def is_fullscreen_foreground() -> bool:
    """True if the foreground window fills its monitor. Multi-monitor aware."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    if hwnd == user32.GetDesktopWindow() or hwnd == user32.GetShellWindow():
        return False

    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False

    # Prefer per-monitor check so it works across multiple displays.
    monitor = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if monitor:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(monitor, ctypes.byref(mi)):
            m = mi.rcMonitor
            if (
                rect.left <= m.left
                and rect.top <= m.top
                and rect.right >= m.right
                and rect.bottom >= m.bottom
            ):
                return True

    # Fallback: compare against the primary screen via GetSystemMetrics.
    w = user32.GetSystemMetrics(SM_CXSCREEN)
    h = user32.GetSystemMetrics(SM_CYSCREEN)
    return (
        rect.left <= 0
        and rect.top <= 0
        and rect.right >= w
        and rect.bottom >= h
    )


def user_is_busy_fullscreen() -> bool:
    """True if the user is clearly engaged (fullscreen app or busy state)."""
    if get_notification_state() in BUSY_STATES:
        return True
    if is_fullscreen_foreground():
        return True
    return False


def effective_idle_seconds() -> float:
    """Raw idle time, but clamped to 0 if the user is watching/gaming/etc."""
    if user_is_busy_fullscreen():
        return 0.0
    return get_raw_idle_seconds()


# ---------------------------------------------------------------------------
# Notifications (PowerShell ShowBalloonTip)
# ---------------------------------------------------------------------------

_PS_TEMPLATE = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$ni = New-Object System.Windows.Forms.NotifyIcon
$ni.Icon = [System.Drawing.SystemIcons]::Information
$ni.BalloonTipTitle = $env:SR_TITLE
$ni.BalloonTipText  = $env:SR_BODY
$ni.Visible = $true
$ni.ShowBalloonTip(8000)
Start-Sleep -Seconds 9
$ni.Dispose()
"""


def show_notification(title: str, body: str) -> None:
    """Fire-and-forget toast via PowerShell. No console window."""
    env = os.environ.copy()
    env["SR_TITLE"] = title
    env["SR_BODY"] = body
    try:
        subprocess.Popen(
            [
                "powershell",
                "-NoProfile",
                "-WindowStyle", "Hidden",
                "-ExecutionPolicy", "Bypass",
                "-Command", _PS_TEMPLATE,
            ],
            env=env,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

CONFIG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "SquatReminder"
CONFIG_PATH = CONFIG_DIR / "config.json"

DEFAULT_CONFIG = {
    "interval_minutes": 45,
    "idle_threshold_seconds": 120,
}

INTERVAL_CHOICES = [30, 45, 60, 90]


def load_config() -> dict:
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        cfg = dict(DEFAULT_CONFIG)
        cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
        return cfg
    except (OSError, ValueError):
        return dict(DEFAULT_CONFIG)


def save_config(cfg: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with CONFIG_PATH.open("w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Icon art
# ---------------------------------------------------------------------------

def make_icon_image(paused: bool = False) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    body = (120, 120, 128) if paused else (66, 160, 90)
    d.ellipse((4, 4, size - 4, size - 4), fill=body, outline=(20, 20, 20, 255), width=2)
    # Little "S" mark
    d.text((22, 16), "S", fill=(255, 255, 255, 255))
    d.rectangle((20, 34, 44, 40), fill=(255, 255, 255, 220))
    d.rectangle((20, 44, 44, 50), fill=(255, 255, 255, 220))
    return img


# ---------------------------------------------------------------------------
# Startup shortcut
# ---------------------------------------------------------------------------

def startup_folder() -> Path:
    return (
        Path(os.environ["APPDATA"])
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    )


def add_to_startup() -> tuple[bool, str]:
    dst_dir = startup_folder()
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return False, f"Cannot access startup folder: {e}"

    if getattr(sys, "frozen", False):
        src = Path(sys.executable)
        dst = dst_dir / src.name
        try:
            shutil.copy2(src, dst)
            return True, f"Copied to {dst}"
        except OSError as e:
            return False, f"Copy failed: {e}"
    else:
        # Running from source — drop a .bat launcher.
        script = Path(__file__).resolve()
        dst = dst_dir / "SquatReminder.bat"
        try:
            dst.write_text(
                f'@echo off\r\nstart "" pythonw "{script}"\r\n',
                encoding="utf-8",
            )
            return True, f"Installed launcher at {dst}"
        except OSError as e:
            return False, f"Write failed: {e}"


# ---------------------------------------------------------------------------
# Core reminder engine
# ---------------------------------------------------------------------------

class ReminderEngine:
    POLL_SECONDS = 1.0

    def __init__(self, config: dict) -> None:
        self.lock = threading.Lock()
        self.config = config
        self.paused = False
        self.active_seconds = 0.0
        self._stop = threading.Event()
        self._last_tick = time.monotonic()

    # --- public setters (thread-safe) ---

    def set_interval_minutes(self, minutes: int) -> None:
        with self.lock:
            self.config["interval_minutes"] = int(minutes)

    def set_idle_threshold_seconds(self, seconds: int) -> None:
        with self.lock:
            self.config["idle_threshold_seconds"] = int(seconds)

    def toggle_paused(self) -> bool:
        with self.lock:
            self.paused = not self.paused
            if self.paused:
                # Freeze progress; don't blame the break on the user.
                pass
            else:
                self._last_tick = time.monotonic()
            return self.paused

    def reset_progress(self) -> None:
        with self.lock:
            self.active_seconds = 0.0
            self._last_tick = time.monotonic()

    def snapshot(self) -> tuple[bool, float, int, int]:
        with self.lock:
            return (
                self.paused,
                self.active_seconds,
                int(self.config["interval_minutes"]),
                int(self.config["idle_threshold_seconds"]),
            )

    def stop(self) -> None:
        self._stop.set()

    # --- main loop ---

    def run(self) -> None:
        self._last_tick = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            dt = now - self._last_tick
            self._last_tick = now

            paused, _active, interval_min, idle_thresh = self.snapshot()

            if paused:
                # still advance clock baseline, but no accumulation
                self._stop.wait(self.POLL_SECONDS)
                continue

            idle = effective_idle_seconds()

            with self.lock:
                if idle > idle_thresh:
                    # user walked away — reset.
                    self.active_seconds = 0.0
                else:
                    # dt can be bigger than POLL if machine slept; cap it to
                    # the idle threshold so a suspend doesn't count as work.
                    self.active_seconds += min(dt, idle_thresh)

                target = interval_min * 60
                fired = False
                if self.active_seconds >= target:
                    self.active_seconds = 0.0
                    fired = True

            if fired:
                show_notification(
                    "Time to squat!",
                    f"{interval_min} minutes of active desk time — stand up and do a set.",
                )

            self._stop.wait(self.POLL_SECONDS)


# ---------------------------------------------------------------------------
# Settings window (tkinter)
# ---------------------------------------------------------------------------

def open_settings_window(engine: ReminderEngine) -> None:
    """Open a small Tk dialog. Must be called from the tray callback thread."""
    import tkinter as tk
    from tkinter import ttk

    _paused, _active, interval_min, idle_thresh = engine.snapshot()

    root = tk.Tk()
    root.title("Squat Reminder — Settings")
    root.resizable(False, False)
    try:
        root.attributes("-topmost", True)
    except tk.TclError:
        pass

    frm = ttk.Frame(root, padding=16)
    frm.grid(row=0, column=0)

    ttk.Label(frm, text="Reminder interval (minutes)").grid(row=0, column=0, sticky="w")
    initial = interval_min if interval_min in INTERVAL_CHOICES else 45
    interval_var = tk.StringVar(value=str(initial))
    interval_combo = ttk.Combobox(
        frm,
        textvariable=interval_var,
        values=[str(v) for v in INTERVAL_CHOICES],
        state="readonly",
        width=10,
    )
    interval_combo.grid(row=0, column=1, padx=(12, 0), pady=4)

    ttk.Label(frm, text="Idle threshold (seconds)").grid(row=1, column=0, sticky="w")
    idle_var = tk.IntVar(value=idle_thresh)
    idle_spin = ttk.Spinbox(
        frm, from_=30, to=1800, increment=15, textvariable=idle_var, width=10
    )
    idle_spin.grid(row=1, column=1, padx=(12, 0), pady=4)

    status = ttk.Label(frm, text="", foreground="gray")
    status.grid(row=2, column=0, columnspan=2, pady=(8, 0))

    def apply_changes() -> None:
        try:
            new_interval = int(interval_var.get())
            new_idle = max(30, int(idle_var.get()))
        except (tk.TclError, ValueError):
            status.config(text="Invalid input")
            return
        engine.set_interval_minutes(new_interval)
        engine.set_idle_threshold_seconds(new_idle)
        save_config(
            {
                "interval_minutes": new_interval,
                "idle_threshold_seconds": new_idle,
            }
        )
        # Reset so the new interval takes effect cleanly.
        engine.reset_progress()
        status.config(text="Saved. Timer reset.")
        root.after(700, root.destroy)

    btns = ttk.Frame(frm)
    btns.grid(row=3, column=0, columnspan=2, pady=(12, 0), sticky="e")
    ttk.Button(btns, text="Cancel", command=root.destroy).grid(row=0, column=0, padx=4)
    ttk.Button(btns, text="Save", command=apply_changes).grid(row=0, column=1, padx=4)

    root.update_idletasks()
    root.mainloop()


# ---------------------------------------------------------------------------
# Tray app
# ---------------------------------------------------------------------------

class TrayApp:
    def __init__(self) -> None:
        self.config = load_config()
        self.engine = ReminderEngine(self.config)
        self.icon: pystray.Icon | None = None

    # --- menu helpers ---

    def status_text(self, _item) -> str:
        paused, active, interval_min, _idle = self.engine.snapshot()
        if paused:
            return "Paused"
        remaining = max(0, interval_min * 60 - int(active))
        if remaining >= 60:
            mins = (remaining + 30) // 60
            return f"Next reminder in {mins} min"
        return f"Next reminder in {remaining} sec"

    def pause_label(self, _item) -> str:
        paused, *_ = self.engine.snapshot()
        return "Resume" if paused else "Pause"

    # --- menu actions ---

    def on_toggle_pause(self, icon, _item) -> None:
        paused = self.engine.toggle_paused()
        icon.icon = make_icon_image(paused=paused)
        icon.update_menu()

    def on_settings(self, icon, _item) -> None:
        # Run settings in its own thread so the tray thread stays responsive.
        threading.Thread(
            target=open_settings_window, args=(self.engine,), daemon=True
        ).start()

    def on_add_startup(self, icon, _item) -> None:
        ok, msg = add_to_startup()
        show_notification(
            "Squat Reminder",
            ("Added to startup. " if ok else "Startup install failed. ") + msg,
        )

    def on_quit(self, icon, _item) -> None:
        self.engine.stop()
        icon.visible = False
        icon.stop()

    # --- boot ---

    def build_menu(self) -> Menu:
        return Menu(
            MenuItem(self.status_text, None, enabled=False),
            Menu.SEPARATOR,
            MenuItem(self.pause_label, self.on_toggle_pause),
            MenuItem("Settings", self.on_settings),
            MenuItem("Add to startup", self.on_add_startup),
            Menu.SEPARATOR,
            MenuItem("Quit", self.on_quit),
        )

    def _menu_refresh_loop(self) -> None:
        while not self.engine._stop.is_set():
            if self.icon is not None:
                try:
                    self.icon.update_menu()
                except Exception:
                    pass
            self.engine._stop.wait(15.0)

    def run(self) -> None:
        worker = threading.Thread(target=self.engine.run, daemon=True)
        worker.start()

        refresher = threading.Thread(target=self._menu_refresh_loop, daemon=True)
        refresher.start()

        self.icon = pystray.Icon(
            "SquatReminder",
            make_icon_image(paused=False),
            "Squat Reminder",
            self.build_menu(),
        )
        self.icon.run()


def main() -> None:
    TrayApp().run()


if __name__ == "__main__":
    main()
