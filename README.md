# Multistream HUD

A see-through, always-on-top chat overlay for streaming and gaming on Windows.
It merges live chat and viewer counts from YouTube, Twitch and Kick into one
small panel that sits over your game:

- **[H]** a horizontal YouTube stream and **[V]** a vertical (Shorts) stream, or
  a YouTube **channel** (`@handle`), which follows every stream that channel
  has live at once
- **[T]** a **Twitch** channel's chat
- **[K]** a **Kick** channel's chat

Chat lines and the header tag each stream by site and shape: **YH1, YH2…**
YouTube horizontal, **YV1, YV2…** YouTube vertical, **KH / KV** Kick,
**TH / TV** Twitch. A stream is **vertical** when its title has *Shorts*,
*Reel(s)* or *Vertical*; anything else is horizontal. Twitch and Kick titles
need the app keys below, so without them they show as **H**.

No login is needed for any chat. YouTube needs no API key. Only the Twitch and
Kick **viewer counts** need your own (free) app keys; see
[Twitch and Kick viewer counts](#twitch-and-kick-viewer-counts-optional).

---

## How it works

- **YouTube chat** comes from [pytchat](https://github.com/taizan-hokuto/pytchat),
  which reads YouTube's public live-chat feed. Viewer and like counts are read
  from the public watch page every 15 s. Channel mode checks the channel's
  *Streams* tab and opens or closes a chat feed as lives start and end.
- **Twitch chat** is read anonymously over Twitch's IRC chat (no account).
  Twitch emotes show as images.
- **Kick chat** uses the same live connection kick.com uses in your browser,
  as a guest. Kick emotes show as images.
- The window is a frameless PyQt6 overlay. A global hotkey (via the
  [keyboard](https://github.com/boppreh/keyboard) library) switches it into
  **click-through** mode, so clicks go to the game underneath.

---

## Requirements

- Windows 10/11 (click-through and the admin launcher are Windows-only)
- Python **3.10+**
- Packages in `requirements.txt`: `pytchat`, `httpx`, `PyQt6`, `keyboard`,
  `websocket-client`

---

## Quick start

```powershell
git clone https://github.com/constelgaming/YT_Chat_Overlay.git
cd YT_Chat_Overlay
```

Then either:

- **Easy way:** double-click **`setup.bat`** (makes `.venv` and installs
  the packages), then double-click **`multistream_hud.bat`** and click **Yes** on the
  admin prompt.
- **Manual way:**

  ```powershell
  py -3 -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  .venv\Scripts\python.exe multistream_hud.py
  ```

`multistream_hud.bat` starts the HUD as admin with no console window. Admin rights are
only needed so the lock hotkey also works while a game that runs as admin has
focus.

**Updating from an older version?** Run `setup.bat` again to install the new
`websocket-client` package. The script is now `multistream_hud.py` (it was
`yt_multistream_hud.py`).

---

## How to use it

The HUD is one window with two pages.

**Settings page**
- **[H] / [V]**: paste a YouTube stream link (`watch?v=…`, `youtu.be/…`,
  `/live/…`, `/shorts/…`), an 11-character video ID, or a channel `@handle`.
  Leave one blank to skip it. (A stream *key* can't read chat; use the video URL.)
- **[T] Twitch channel**: a channel name (`somechannel`) or link
  (`twitch.tv/somechannel`). Blank to skip.
- **[K] Kick channel**: a channel name (`somechannel`) or link
  (`kick.com/somechannel`). Blank to skip.
- **Opacity / Font size** sliders.
- **Lock hotkey**: click the box and press a key combo (default
  **Ctrl+Shift+O**). Clear it for no hotkey; the tray icon still works.
- **Save config**: writes your settings to `config.json` next to the script.
- **Start ▶**: go to the chat page with the current form, without saving.

**Chat page**
- **◀ Back** opens Settings (chat keeps running), **Clear** empties the window
  (nothing is sent anywhere), **✕** quits.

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

---

## Config

`config.json` is created the first time you press **Save config**.
`config.example.json` shows the format and defaults; copy it to
`config.json` if you want to edit settings by hand.

`config.json` is git-ignored because it holds your stream URLs and, if you add
them, your API keys. **Never commit or share it.**

---

## Twitch and Kick viewer counts (optional)

Twitch and Kick **chat** work with no setup. To also show their **viewer
counts**, put your own app keys in `config.json`. Without both keys, `[T]` /
`[K]` show chat only. The keys are never written to the logs.

### Getting Twitch API keys

1. Go to the Twitch developer console: <https://dev.twitch.tv/console>
   and log in with your Twitch account. (Twitch requires two-factor
   authentication to be on before you can make apps.)
2. Open **Applications** → **Register Your Application** (new app).
3. Fill in the form:
   - **Name**: anything unique, for example `MultistreamHUD-yourname`.
   - **OAuth Redirect URLs**: `http://localhost:3000` (the HUD doesn't use
     it, but the form needs one). Click **Add**.
   - **Category**: **Application Integration**.
   - **Client Type**: **Confidential**. *(Public apps have no client
     secret, and the viewer count won't work.)*
4. Click **Create**, then **Manage** next to your new app.
5. Copy the **Client ID**.
6. Under **Client Secret**, click **New Secret** and copy the secret that
   appears. Twitch shows it only once; if you lose it, make a new one.
7. Paste both into `config.json`:

   ```json
   "twitch_api": {
     "client_id": "paste your Client ID here",
     "client_secret": "paste your Client Secret here"
   }
   ```

8. Restart the HUD.

> **Keep the secret private.** Don't post it, screenshot it or commit it. If it
> ever leaks, open the app in the console and click **New Secret**: the old
> one stops working at once.

### Getting Kick API keys

On kick.com go to **Settings → Developer**, create an app (webhooks are not
needed) and copy its client ID and secret into `config.json`:

```json
"kick_api": {
  "client_id": "paste your Client ID here",
  "client_secret": "paste your Client Secret here"
}
```

**Kick chat is unofficial.** Kick's official API only delivers chat through
webhooks (a public web server), so the HUD uses the same live connection
kick.com uses in your browser. If Kick changes it, `[K]` shows "chat
unavailable" until the HUD is updated.

---

## Logs

Created at runtime in `logs/`, in day folders (`YYYY-MM-DD`; a day runs
04:00 → 03:59 so a late stream stays in one folder):

- `logs/chat_logs/<day>/<start time>_<tag>_<id>.log`: chat, one file per
  stream (YouTube, Twitch and Kick)
- `logs/sys_logs/<day>/<start time>.log`: app events, errors and crash
  tracebacks, one file per run. Check here first if something goes wrong.

---

## Files

| File | What it is |
|---|---|
| `multistream_hud.py` | The app |
| `requirements.txt` | Python packages |
| `setup.bat` | One-time setup: creates `.venv` and installs packages |
| `multistream_hud.bat` | Starts the HUD as admin, without a console |
| `config.example.json` | Example settings file (defaults, empty keys) |
| `.gitignore` | Keeps personal and generated files out of git |
| `README.md` | This guide |

### Git-ignored (created locally, never committed)

| Path | Why |
|---|---|
| `.venv/` | Virtual environment, specific to each PC |
| `__pycache__/`, `*.pyc` | Python cache |
| `config.json` | Your settings, stream URLs and Twitch/Kick API keys |
| `logs/` | Chat history and app logs |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Nothing happens on `multistream_hud.bat` | Check the newest file in `logs/sys_logs/`. If `.venv` is missing, run `setup.bat`. |
| Want to see errors live | Run `.venv\Scripts\python.exe multistream_hud.py` in a console. |
| `No module named 'websocket'` | Run `setup.bat` again to install the new package. |
| "chat unavailable" | The stream ended, chat is off, or the site is rate-limiting. It retries by itself; see `sys_logs`. |
| No Twitch / Kick viewer count | `twitch_api` / `kick_api` in `config.json` need both `client_id` and `client_secret`. The Twitch app must be **Confidential**. Check `sys_logs` for "viewer count failed". |
| Kick "chat unavailable" | Check the channel name. If it's right, Kick may have changed its chat connection; see `sys_logs`. |
| Hotkey does nothing in game | Start with `multistream_hud.bat` (admin) and use borderless windowed mode. Some anti-cheat games block global hotkeys; use the tray icon there. |
