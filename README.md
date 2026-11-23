# YT Multistream HUD

A see-through, always-on-top chat overlay for streaming and gaming on Windows.
It merges live chat and viewer/like counts from several YouTube live streams
into one small panel that sits over your game:

- **[H]** a horizontal stream and **[V]** a vertical (Shorts) stream, or
- a **channel** (`@handle`), which follows every stream that channel has live
  at once, tagged **L1, L2, L3…**

No YouTube API key and no login needed. It only reads public chat and watch pages.

---

## How it works

- **Chat** comes from [pytchat](https://github.com/taizan-hokuto/pytchat),
  which reads YouTube's public live-chat feed. Custom channel emotes show as images.
- **Viewer and like counts** are read from the public watch page every 15 s.
- **Channel mode** checks the channel's *Streams* tab every 15 s and opens or
  closes a chat feed as lives start and end.
- The window is a frameless PyQt6 overlay. A global hotkey (via the
  [keyboard](https://github.com/boppreh/keyboard) library) switches it into
  **click-through** mode, so clicks go to the game underneath.

---

## Requirements

- Windows 10/11 (click-through and the admin launcher are Windows-only; the
  overlay itself also starts on other OSes, but untested)
- Python **3.10+**
- Packages in `requirements.txt`: `pytchat`, `httpx`, `PyQt6`, `keyboard`

---

## Quick start

```powershell
git clone git@github.com:constelgaming/YT_Chat_Overlay.git
cd YT_Chat_Overlay
```

Then either:

- **Easy way:** double-click **`setup.bat`** (makes `.venv` and installs
  the packages), then double-click **`run_hud.bat`** and click **Yes** on the
  admin prompt.
- **Manual way:**

  ```powershell
  py -3 -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  .venv\Scripts\python.exe yt_multistream_hud.py
  ```

No extra downloads are needed: no fonts, models or API keys.

`run_hud.bat` starts the HUD as admin with no console window. Admin rights are
only needed so the lock hotkey also works while a game that runs as admin has focus.

---

## How to use it

The HUD is one window with two pages.

**Settings page**
- **[H] / [V]**: paste a stream link (`watch?v=…`, `youtu.be/…`, `/live/…`,
  `/shorts/…`), an 11-character video ID, or a channel `@handle`. Leave one
  blank to skip it. (A stream *key* can't read chat; use the video URL.)
- **Opacity / Font size** sliders.
- **Lock hotkey**: click the box and press a key combo (default
  **Ctrl+Shift+O**). Clear it for no hotkey; the tray icon still works.
- **Save config**: writes your settings to `config.json` next to the script.
- **Start ▶**: go to the chat page with the current form, without saving.

**Chat page**
- **◀ Back** opens Settings (chat keeps running), **Clear** empties the window
  (nothing is sent to YouTube), **✕** quits.

If `config.json` has a stream saved, the HUD opens straight on the chat page.

### Modes

| Mode | How | What you can do |
|---|---|---|
| **Edit: Draggable** | `✥ Drag: On` button | Move (drag anywhere) and resize (corner grip) |
| **Edit: Fixed** | `📌 Drag: Off` button | Click and scroll; window stays put |
| **Locked** | Lock hotkey or tray icon | Clicks pass through to the game; buttons hidden |

The tray icon also has **Settings**, **Clear chat** and **Quit**. Window
position and size are kept in the Windows registry
(`HKEY_CURRENT_USER\Software\YTMultistreamHUD`).

### Config

`config.json` is created the first time you press **Save config**.
`config.example.json` shows the format and defaults; copy it to
`config.json` if you want to edit settings by hand.

### Logs

Created at runtime in `logs/`, in day folders (`YYYY-MM-DD`, a day runs
04:00 → 03:59 so a late stream stays in one folder):

- `logs/chat_logs/<day>/<start time>_<tag>_<videoId>.log`: chat, one file per stream
- `logs/sys_logs/<day>/<start time>.log`: app events, errors and crash
  tracebacks, one file per run. Check here first if something goes wrong.

---

## Files

| File | What it is |
|---|---|
| `yt_multistream_hud.py` | The app |
| `requirements.txt` | Python packages |
| `setup.bat` | One-time setup: creates `.venv` and installs packages |
| `run_hud.bat` | Starts the HUD as admin, without a console |
| `config.example.json` | Example settings file (defaults) |
| `.gitignore` | Keeps personal and generated files out of git |
| `README.md` | This guide |

### Git-ignored (created locally, never committed)

| Path | Why |
|---|---|
| `.venv/` | Virtual environment, specific to each PC |
| `__pycache__/`, `*.pyc` | Python cache |
| `config.json` | Your personal settings and stream URLs |
| `logs/` | Chat history and app logs |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Nothing happens on `run_hud.bat` | Check the newest file in `logs/sys_logs/`. If `.venv` is missing, run `setup.bat`. |
| Want to see errors live | Run `.venv\Scripts\python.exe yt_multistream_hud.py` in a console. |
| "chat unavailable" | The stream ended, chat is off, or YouTube is rate-limiting. It retries by itself. |
| Hotkey does nothing in game | Start with `run_hud.bat` (admin) and use borderless windowed mode. Some anti-cheat games block global hotkeys; use the tray icon there. |
