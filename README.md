# SquatReminder

Silent Windows tray app that pings you to do squats every N minutes of
**active** desk time. Idle time (no keyboard/mouse for more than a couple
minutes) doesn't count, and neither does passive screen time like watching
a fullscreen video, gaming, or sitting in a presentation — the counter only
advances while you're actually at your desk working.

## Install & run (uv)

```bat
cd 45min-squat
uv venv
uv pip install -r requirements.txt
uv run pythonw squat_reminder.py
```

Use `pythonw` (not `python`) so no console window appears. Right-click the
tray icon for the menu.

## Menu

- **Next reminder in X min** — live countdown (non-clickable)
- **Pause / Resume** — freeze the counter
- **Settings** — change interval (30 / 45 / 60 / 90 min) and idle threshold
- **Add to startup** — installs into
  `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`
- **Quit**

Settings are stored at `%APPDATA%\SquatReminder\config.json` and changes
take effect immediately.

## How the activity check works

Every second the app asks Windows:

1. `GetLastInputInfo` — how long since the last mouse/keyboard input.
2. `SHQueryUserNotificationState` — if it returns 2/3/4/6 (busy, D3D
   fullscreen, presentation, quiet time) the user is considered active.
3. `GetForegroundWindow` + `GetWindowRect` + `MonitorFromWindow` (with a
   `GetSystemMetrics` fallback) — if the foreground window covers its
   whole monitor, the user is considered active. Multi-monitor safe.

If any of those say "busy," idle time is clamped to 0. Otherwise, if raw
idle time exceeds the threshold (default 120s), the active counter resets.

## Build to .exe

```bat
build.bat
```

Produces `dist\SquatReminder.exe` — a single, windowed (no console) exe.
The "Add to startup" menu item copies that exe into the Startup folder
when running from the frozen build, or drops a `.bat` launcher when
running from source.
