#!/usr/bin/env python3
"""
multistream_hud.py

Transparent, always-on-top gaming HUD that merges live chat and concurrent
viewer counts from a Horizontal and a Vertical (Shorts) YouTube live stream.
Given a channel instead, it follows every stream that channel has live at once
(tagged Y1, Y2, Y3, ...). A Twitch channel (T) and a Kick channel (K) can be added too.

Quota-free:
  * Chat    -> pytchat (YouTube InnerTube live-chat feed); Twitch: anonymous IRC
  * Viewers -> scraped from the public watch page every 15 s; Twitch: Helix API,
               only if config.json has "twitch_api" keys
  * Kick    -> chat over kick.com's own (unofficial) realtime socket, as a guest;
               viewers from the official Kick API, only with "kick_api" keys

One window, two pages: Settings (stream URLs, opacity, font) and Chat. The
chat page's Back button opens Settings; "Start" goes back to chat without saving.
"Save config" is the only button that writes config.json.

Files next to this script:
  * config.json -> stream inputs, opacity and font size, loaded on launch
  * logs/chat_logs/<YYYY-MM-DD>/<YYYY-MM-DD_HH-MM-SS>_<tag>_<videoId>.log -> chat, one
    file per stream, named by when the HUD started reading it
  * logs/sys_logs/<YYYY-MM-DD>/<YYYY-MM-DD_HH-MM-SS>.log -> app events and errors, one file per run
  The day folder runs 04:00 -> 03:59, so a session after midnight stays in the evening's folder.

Hotkey (default Ctrl+Shift+O, changeable in Settings) toggles Locked (click-through) /
Edit mode. In Edit mode the
"Drag" button on both pages switches between Draggable and Fixed (no move/resize).
The tray icon offers the same toggle plus Settings, Clear chat and Quit.
"""

import ctypes
import html
import itertools
import json
import logging
import os
import random
import re
import socket
import ssl
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import httpx
import pytchat
import websocket  # websocket-client, for Kick chat
from PyQt6.QtCore import (
    QEvent, QObject, QSettings, Qt, QtMsgType, QTimer, QUrl, pyqtSignal, qInstallMessageHandler,
)
from PyQt6.QtGui import (
    QAction, QColor, QIcon, QImage, QKeySequence, QPainter, QPixmap, QTextCursor, QTextDocument,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QSystemTrayIcon,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

try:
    import keyboard
except ImportError:
    keyboard = None

# pytchat finds a video's channel id on the embed / mobile pages, which YouTube no
# longer fills in (-> InvalidVideoIdException on valid lives). Fall back to the desktop
# watch page, where the first "channelId" is the video owner's.
_pytchat_get_channelid = pytchat.util.get_channelid
_WATCH_CHANNEL_ID = re.compile(r'"channelId":"(UC[\w-]{22})"')


def _get_channelid(client, video_id):
    try:
        return _pytchat_get_channelid(client, video_id)
    except pytchat.exceptions.InvalidVideoIdException:
        resp = client.get(f"https://www.youtube.com/watch?v={video_id}", headers=pytchat.config.headers)
        match = _WATCH_CHANNEL_ID.search(resp.text)
        if match is None:
            raise
        return match.group(1)


pytchat.util.get_channelid = _get_channelid

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
HORIZONTAL_COLOR = "#38bdf8"  # cyan
VERTICAL_COLOR = "#f43f5e"    # rose
TWITCH_COLOR = "#a970ff"      # Twitch purple
KICK_COLOR = "#53fc18"        # Kick green
EDIT_BORDER_COLOR = "#38bdf8"
# Colors for channel lives (cycled if a channel has more).
LIVE_COLORS = ("#facc15", "#4ade80", "#c084fc", "#fb923c", "#2dd4bf", "#f472b6")
TEXT_COLOR = "#ffffff"
AUTHOR_COLOR = "#e2e8f0"
SYSTEM_COLOR = "#cbd5e1"
MAX_CHANNEL_LIVES = 10  # each live costs two polling threads

DEFAULT_HOTKEY = "ctrl+shift+o"  # `keyboard` library format
# Qt key names (lowercased) that the `keyboard` library spells differently.
_QT_TO_KEYBOARD_KEYS = {
    "pgup": "page up", "pgdown": "page down", "ins": "insert", "del": "delete", "return": "enter",
    "meta": "windows", "print": "print screen", "scrolllock": "scroll lock", "capslock": "caps lock",
    "numlock": "num lock",
}
_KEYBOARD_TO_QT_KEYS = {v: k for k, v in _QT_TO_KEYBOARD_KEYS.items()}
MAX_CHAT_MESSAGES = 150
CHAT_RETRY_SECONDS = 5
CHAT_QUICK_RECONNECT_SECONDS = 1  # after a drop on a chat that was working
CHAT_FAILS_BEFORE_NOTICE = 3      # silent reconnects before saying "unavailable"
VIEWER_POLL_SECONDS = 15
CHANNEL_POLL_SECONDS = 15
# Twitch chat: anonymous read-only IRC (no account or keys needed).
TWITCH_IRC = ("irc.chat.twitch.tv", 6697)
TWITCH_SILENCE_SECONDS = 360  # Twitch PINGs every ~5 min; longer silence = dead link
TWITCH_EMOTE_URL = "https://static-cdn.jtvnw.net/emoticons/v2/{}/default/dark/1.0"
# Kick chat: the realtime (Centrifugo) socket kick.com uses, joined as a guest.
# Unofficial: Kick may change it (it already moved off Pusher once).
KICK_REALTIME_API = "https://web.kick.com/api/v1/realtime"
KICK_SILENCE_SECONDS = 90     # server pings every 25 s
KICK_TOKEN_REFRESH_MARGIN = 60  # renew the guest token this long before it expires
KICK_EMOTE_URL = "https://files.kick.com/emotes/{}/fullsize"
DEFAULT_OPACITY = 0.55
DEFAULT_FONT_SIZE = 13
FONT_SIZE_RANGE = (9, 24)
OPACITY_RANGE = (10, 90)  # percent

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
CHAT_LOG_DIR = APP_DIR / "logs" / "chat_logs"
SYS_LOG_DIR = APP_DIR / "logs" / "sys_logs"
LOG_DAY_START_HOUR = 4  # a log day runs 04:00 -> 03:59, so a stream past midnight stays in one day

logger = logging.getLogger("hud")

# (tag, color, config key, label, placeholder) for the stream inputs.
YOUTUBE_PLACEHOLDER = "URL, video ID or @channel (blank to skip)"
STREAM_INPUTS = (
    ("H", HORIZONTAL_COLOR, "horizontal", "Horizontal stream", YOUTUBE_PLACEHOLDER),
    ("V", VERTICAL_COLOR, "vertical", "Vertical / Shorts stream", YOUTUBE_PLACEHOLDER),
    ("T", TWITCH_COLOR, "twitch", "Twitch channel", "channel name or twitch.tv link (blank to skip)"),
    ("K", KICK_COLOR, "kick", "Kick channel", "channel name or kick.com link (blank to skip)"),
)
API_KEY_SETTINGS = ("twitch_api", "kick_api")  # config.json only; never logged
DEFAULT_CONFIG = {
    "horizontal": "",
    "vertical": "",
    "twitch": "",
    "kick": "",
    "opacity": DEFAULT_OPACITY,
    "font_size": DEFAULT_FONT_SIZE,
    "draggable": True,
    "hotkey": DEFAULT_HOTKEY,
    # Optional: a Twitch app's keys (dev.twitch.tv) turn on the Twitch viewer count.
    "twitch_api": {"client_id": "", "client_secret": ""},
    # Optional: a Kick app's keys (kick.com/settings/developer) turn on the Kick viewer count.
    "kick_api": {"client_id": "", "client_secret": ""},
}

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_VIDEO_ID = r"[A-Za-z0-9_-]{11}"
_VIDEO_ID_IN_URL = re.compile(
    r"(?:[?&]v=|youtu\.be/|/live/|/shorts/|/embed/)(" + _VIDEO_ID + r")(?![A-Za-z0-9_-])"
)
_HANDLE = re.compile(r"@[A-Za-z0-9._-]{3,30}")
_TWITCH_LOGIN = re.compile(r"(?:https?://)?(?:www\.|m\.)?(?:twitch\.tv/)?@?([A-Za-z0-9_]{3,25})/?")
_KICK_SLUG = re.compile(r"(?:https?://)?(?:www\.)?(?:kick\.com/)?@?([A-Za-z0-9_-]{3,25})/?")
_KICK_EMOTE = re.compile(r"\[emote:(\d+):([^\]]*)\]")
_CHANNEL_IN_URL = re.compile(r"youtube\.com/(@[A-Za-z0-9._-]{3,30}|channel/UC[A-Za-z0-9_-]{22}|c/[A-Za-z0-9._-]+)")
# A channel's /live page is the watch page of its current (or next scheduled)
# broadcast; when nothing is live the canonical link points at the channel.
_LIVE_CANONICAL = re.compile(
    r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=(' + _VIDEO_ID + r')"'
)
_INITIAL_DATA = re.compile(r"var ytInitialData = (\{.*?\});</script>", re.DOTALL)

# Ordered from most to least specific. All capture a number.
_WATCHING_NOW = re.compile(r'"text"\s*:\s*"([\d,.]+)"\s*\}\s*,\s*\{\s*"text"\s*:\s*"\s*watching now')
_WATCHING_NOW_PLAIN = re.compile(r'([\d,.]+)\s+watching now')
_CONCURRENT = re.compile(r'"concurrentViewers"\s*:\s*"?(\d+)')
# originalViewCount is the concurrent count only while the video is live;
# on a VOD it is the lifetime view count, so it is gated on isLiveNow.
_ORIGINAL_VIEWS = re.compile(r'"originalViewCount"\s*:\s*"(\d+)"')
_PAGE_TITLE = re.compile(r'<meta name="title" content="([^"]*)"')
# A stream whose title has one of these words is a vertical (phone) stream; otherwise horizontal.
_VERTICAL_TITLE = re.compile(r"\b(?:shorts|reels?|vertical)\b", re.IGNORECASE)
_LIKE_COUNT = re.compile(r'"likeCount"\s*:\s*"?(\d+)')
_LIKE_COUNT_TEXT = re.compile(r'like this video along with ([\d,]+) other people')

# Emote resource keys stay unique across engine restarts (stream changes).
_EMOJI_KEY_NUMBERS = itertools.count()


class Stream(NamedTuple):
    tag: str
    color: str
    video_id: str | None     # fixed video, or None when following a channel
    channel_url: str | None  # e.g. https://www.youtube.com/@handle
    twitch_login: str | None = None  # Twitch channel (lowercase login) instead of YouTube
    kick_slug: str | None = None     # Kick channel (lowercase slug) instead of YouTube


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def extract_video_id(text):
    """Return the 11-char video ID from a URL or bare ID, else None."""
    text = text.strip()
    if re.fullmatch(_VIDEO_ID, text):
        return text
    match = _VIDEO_ID_IN_URL.search(text)
    return match.group(1) if match else None


def extract_channel_url(text):
    """Return a channel URL for '@handle' or a channel link, else None."""
    text = text.strip()
    if _HANDLE.fullmatch(text):
        return f"https://www.youtube.com/{text}"
    match = _CHANNEL_IN_URL.search(text)
    return f"https://www.youtube.com/{match.group(1)}" if match else None


def extract_twitch_login(text):
    """Return the lowercase Twitch login from a name or twitch.tv link, else None."""
    match = _TWITCH_LOGIN.fullmatch(text.strip())
    return match.group(1).lower() if match else None


def extract_kick_slug(text):
    """Return the lowercase Kick channel slug from a name or kick.com link, else None."""
    match = _KICK_SLUG.fullmatch(text.strip())
    return match.group(1).lower() if match else None


def parse_irc(line):
    """Split a Twitch IRC line into (tags dict, prefix, command, params)."""
    tags = {}
    if line.startswith("@"):
        raw_tags, line = line[1:].split(" ", 1)
        tags = dict(tag.split("=", 1) if "=" in tag else (tag, "") for tag in raw_tags.split(";"))
    prefix = ""
    if line.startswith(":"):
        prefix, line = line[1:].split(" ", 1)
    if " :" in line:
        head, trailing = line.split(" :", 1)
        params = head.split() + [trailing]
    else:
        params = line.split()
    return tags, prefix, (params[0] if params else ""), params[1:]


def add_text_halo(widget):
    """Dark glow behind a widget's text so it stays readable on bright game scenes."""
    effect = QGraphicsDropShadowEffect(widget)
    effect.setOffset(1, 1)
    effect.setBlurRadius(3)
    effect.setColor(QColor(0, 0, 0, 255))
    widget.setGraphicsEffect(effect)


def make_session():
    session = httpx.Client(
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
    )
    session.cookies.set("CONSENT", "YES+1", domain=".youtube.com")  # skip EU consent wall
    return session


def _iter_dicts(node):
    """Yield every dict nested anywhere inside parsed JSON, in document order."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _is_live_item(item):
    """True if a streams-tab video entry carries the red LIVE badge."""
    for node in _iter_dicts(item):
        badge = node.get("thumbnailBadgeViewModel")            # current layout
        if badge and badge.get("badgeStyle") == "THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE":
            return True
        overlay = node.get("thumbnailOverlayTimeStatusRenderer")  # older layout
        if overlay and overlay.get("style") == "LIVE":
            return True
    return False


def find_live_video_ids(session, channel_url):
    """Return IDs of all streams the channel is live on right now (page order)."""
    response = session.get(f"{channel_url}/streams", params={"hl": "en"}, timeout=10)
    response.raise_for_status()
    ids = []
    match = _INITIAL_DATA.search(response.text)
    if match:
        for node in _iter_dicts(json.loads(match.group(1))):
            lockup = node.get("lockupViewModel")
            renderer = node.get("videoRenderer")
            if lockup:
                video_id = lockup.get("contentId")
                item = lockup
            elif renderer:
                video_id = renderer.get("videoId")
                item = renderer
            else:
                continue
            if video_id and video_id not in ids and _is_live_item(item):
                ids.append(video_id)
    if not ids:
        # Fallback if the streams tab layout changes: /live shows one stream.
        response = session.get(f"{channel_url}/live", params={"hl": "en"}, timeout=10)
        response.raise_for_status()
        match = _LIVE_CANONICAL.search(response.text)
        if match and '"isLiveNow":true' in response.text:
            ids.append(match.group(1))
    return ids


def parse_like_count(page):
    """Like count from a watch-page HTML payload, or -1 if hidden / not found."""
    match = _LIKE_COUNT.search(page) or _LIKE_COUNT_TEXT.search(page)
    return int(match.group(1).replace(",", "")) if match else -1


def parse_viewer_count(page):
    """Extract the concurrent viewer count from a watch-page HTML payload (0 if absent)."""
    for pattern in (_WATCHING_NOW, _WATCHING_NOW_PLAIN, _CONCURRENT):
        match = pattern.search(page)
        if match:
            return int(re.sub(r"[^\d]", "", match.group(1)) or 0)
    if '"isLiveNow":true' in page:
        match = _ORIGINAL_VIEWS.search(page)
        if match:
            return int(match.group(1))
    return 0


# --------------------------------------------------------------------------- #
# Config file and chat logs
# --------------------------------------------------------------------------- #
def load_config():
    """Read config.json; missing or broken values fall back to defaults."""
    config = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        logger.info("no %s yet, using defaults", CONFIG_PATH.name)
        data = {}
    except (OSError, ValueError) as exc:
        logger.error("could not read %s, using defaults: %s", CONFIG_PATH.name, exc)
        data = {}
    if isinstance(data, dict):
        if isinstance(data.get("draggable"), bool):
            config["draggable"] = data["draggable"]
        for _, _, key, _, _ in STREAM_INPUTS:
            if isinstance(data.get(key), str):
                config[key] = data[key].strip()
        for key in API_KEY_SETTINGS:
            api = data.get(key)
            if isinstance(api, dict):
                config[key] = {
                    field: api[field].strip() if isinstance(api.get(field), str) else ""
                    for field in ("client_id", "client_secret")
                }
        if isinstance(data.get("hotkey"), str):
            config["hotkey"] = data["hotkey"].strip().lower()  # "" = no hotkey
        try:
            config["opacity"] = float(data.get("opacity", config["opacity"]))
            config["font_size"] = int(data.get("font_size", config["font_size"]))
        except (TypeError, ValueError):
            pass
    low, high = OPACITY_RANGE
    config["opacity"] = min(high / 100, max(low / 100, config["opacity"]))
    config["font_size"] = min(FONT_SIZE_RANGE[1], max(FONT_SIZE_RANGE[0], config["font_size"]))
    return config


def save_config(config):
    """Overwrite config.json (write to a temp file first so a crash can't corrupt it)."""
    temp = CONFIG_PATH.with_suffix(".json.tmp")
    with open(temp, "w", encoding="utf-8") as f:
        json.dump({key: config[key] for key in DEFAULT_CONFIG}, f, indent=2, ensure_ascii=False)
    os.replace(temp, CONFIG_PATH)
    logger.info("saved %s: %s", CONFIG_PATH.name,
                {key: config[key] for key in DEFAULT_CONFIG if key not in API_KEY_SETTINGS})


def parse_streams(config):
    """Return (streams, error) from the config's stream inputs; blank inputs are skipped."""
    streams = []
    for tag, color, key, _, _ in STREAM_INPUTS:
        raw = config.get(key, "").strip()
        if not raw:
            continue
        if key == "twitch":
            login = extract_twitch_login(raw)
            if login is None:
                return None, f'[{tag}] "{raw}" is not a Twitch channel name or twitch.tv link.'
            streams.append(Stream(tag, color, None, None, twitch_login=login))
            continue
        if key == "kick":
            slug = extract_kick_slug(raw)
            if slug is None:
                return None, f'[{tag}] "{raw}" is not a Kick channel name or kick.com link.'
            streams.append(Stream(tag, color, None, None, kick_slug=slug))
            continue
        video_id = extract_video_id(raw)
        channel_url = None if video_id else extract_channel_url(raw)
        if video_id is None and channel_url is None:
            return None, (
                f'[{tag}] "{raw}" is not a YouTube URL, video ID or @channel. '
                "Stream keys can't read chat; copy the live video's URL instead."
            )
        if video_id:  # a fixed video is a YouTube stream: Y1, Y2... (channel inputs keep H / V)
            tag = f"Y{sum(1 for s in streams if s.video_id) + 1}"
        streams.append(Stream(tag, color, video_id, channel_url))
    return streams, None


def hotkey_from_sequence(sequence):
    """QKeySequence (one key combo) -> `keyboard` hotkey text like 'ctrl+shift+o'; '' if empty."""
    text = sequence.toString(QKeySequence.SequenceFormat.PortableText).lower()
    return "+".join(_QT_TO_KEYBOARD_KEYS.get(part, part) for part in text.split("+")) if text else ""


def sequence_from_hotkey(hotkey):
    """`keyboard` hotkey text -> QKeySequence for the Settings field."""
    text = "+".join(_KEYBOARD_TO_QT_KEYS.get(part, part) for part in hotkey.split("+")) if hotkey else ""
    return QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)


def log_day_dir(base, now):
    """Day folder (YYYY-MM-DD) for a log started at `now`; before 04:00 counts as the previous day."""
    return base / f"{now - timedelta(hours=LOG_DAY_START_HOUR):%Y-%m-%d}"


class ChatLog:
    """Write one stream's chat to logs/chat_logs/<log day>/<start date_time>_<tag>_<videoId>.log.

    The name carries the date and time the HUD started reading this stream, so
    every stream (and every run) gets its own file; reconnects keep the same file.
    """

    def __init__(self, tag, video_id):
        now = datetime.now()
        self._folder = log_day_dir(CHAT_LOG_DIR, now)
        self._name = f"{now:%Y-%m-%d_%H-%M-%S}_{tag}_{video_id}.log"
        self._file = None

    def write(self, text):
        now = datetime.now()
        try:
            if self._file is None:
                self._folder.mkdir(parents=True, exist_ok=True)
                self._file = open(self._folder / self._name, "a", encoding="utf-8", buffering=1)
            self._file.write(f"[{now:%Y-%m-%d %H:%M:%S}] {text}\n")
        except OSError as exc:
            logger.error("could not write chat log %s: %s", self._name, exc)
            self.close()  # drop this line, retry opening next time

    def close(self):
        if self._file is not None:
            self._file.close()
            self._file = None


# --------------------------------------------------------------------------- #
# Data engine (background daemon threads -> Qt signals)
# --------------------------------------------------------------------------- #
class DataEngine(QObject):
    chat_message = pyqtSignal(str, str, str, object)  # tag, color, author, message parts
    emoji_image = pyqtSignal(str, bytes)            # resource key, image bytes (channel emotes)
    system_message = pyqtSignal(str, str, str)      # tag, color, text
    viewer_count = pyqtSignal(str, int, int)        # tag, viewers, likes (-1 = unknown)
    stream_removed = pyqtSignal(str)                # tag of a channel live that ended
    stream_title = pyqtSignal(str, str)             # tag, current stream title

    def __init__(self, streams, twitch_api=None, kick_api=None):
        super().__init__()
        self._streams = streams
        self._twitch_api = twitch_api or {}  # client_id / client_secret, for the viewer count
        self._kick_api = kick_api or {}
        self._stop = threading.Event()
        self._lock = threading.Lock()
        # Lives found on channels: video ID -> (Stream, its own stop event).
        self._channel_lives = {}
        self._fixed_ids = {s.video_id for s in streams if s.video_id}
        self._emoji_lock = threading.Lock()
        self._emoji_keys = {}  # emote URL -> resource key, or None if download failed

    def start(self):
        for stream in self._streams:
            if stream.twitch_login:
                self._watch_twitch(stream)
            elif stream.kick_slug:
                self._watch_kick(stream)
            elif stream.video_id:
                self._watch(stream, self._stop)
            else:
                threading.Thread(
                    target=self._channel_loop, args=(stream,), name=f"channel-{stream.tag}", daemon=True
                ).start()

    def stop(self):
        self._stop.set()
        with self._lock:
            for _, stop in self._channel_lives.values():
                stop.set()

    def _watch(self, stream, stop):
        name = f"{stream.tag}-{stream.video_id}"
        threading.Thread(target=self._chat_loop, args=(stream, stop), name=f"chat-{name}", daemon=True).start()
        threading.Thread(target=self._viewer_loop, args=(stream, stop), name=f"views-{name}", daemon=True).start()

    def _watch_twitch(self, stream):
        name = f"{stream.tag}-{stream.twitch_login}"
        threading.Thread(target=self._twitch_chat_loop, args=(stream,), name=f"chat-{name}", daemon=True).start()
        if self._twitch_api.get("client_id") and self._twitch_api.get("client_secret"):
            threading.Thread(
                target=self._twitch_viewer_loop, args=(stream,), name=f"views-{name}", daemon=True
            ).start()
        else:
            logger.info("[%s] no twitch_api keys in %s: Twitch viewer count off", stream.tag, CONFIG_PATH.name)

    def _watch_kick(self, stream):
        name = f"{stream.tag}-{stream.kick_slug}"
        threading.Thread(target=self._kick_chat_loop, args=(stream,), name=f"chat-{name}", daemon=True).start()
        if self._kick_api.get("client_id") and self._kick_api.get("client_secret"):
            threading.Thread(
                target=self._kick_viewer_loop, args=(stream,), name=f"views-{name}", daemon=True
            ).start()
        else:
            logger.info("[%s] no kick_api keys in %s: Kick viewer count off", stream.tag, CONFIG_PATH.name)

    def _next_live_stream(self, video_id):
        """Build a Stream with the lowest free Y-number (fixed videos hold the first ones). Caller holds the lock."""
        used = {s.tag for s, _ in self._channel_lives.values()} | {s.tag for s in self._streams if s.video_id}
        n = 1
        while f"Y{n}" in used:
            n += 1
        return Stream(f"Y{n}", LIVE_COLORS[(n - 1) % len(LIVE_COLORS)], video_id, None)

    def _channel_loop(self, channel):
        """Poll a channel and keep one chat/viewer watcher per ongoing live."""
        session = make_session()
        mine = set()     # video IDs this channel input owns
        offline = None   # only announce changes
        failing = False  # only log the first of a run of failed polls
        while not self._stop.is_set():
            try:
                found = find_live_video_ids(session, channel.channel_url)
            except (httpx.HTTPError, ValueError) as exc:
                if not failing:
                    logger.warning("[%s] checking %s failed: %r", channel.tag, channel.channel_url, exc)
                failing = True
                self._stop.wait(CHANNEL_POLL_SECONDS)  # network hiccup: keep current lives
                continue
            if failing:
                logger.info("[%s] checking %s works again", channel.tag, channel.channel_url)
            failing = False
            found = [v for v in found if v not in self._fixed_ids][:MAX_CHANNEL_LIVES]

            with self._lock:
                for video_id in mine - set(found):
                    stream, stop = self._channel_lives.pop(video_id)
                    stop.set()
                    self.system_message.emit(stream.tag, stream.color, f"stream ended ({video_id})")
                    logger.info("[%s] stream ended: %s", stream.tag, video_id)
                    self.stream_removed.emit(stream.tag)
                mine &= set(found)
                for video_id in found:
                    if video_id in self._channel_lives:  # new here, or owned by another input
                        continue
                    stream = self._next_live_stream(video_id)
                    stop = threading.Event()
                    self._channel_lives[video_id] = (stream, stop)
                    mine.add(video_id)
                    self.system_message.emit(stream.tag, stream.color, f"live found ({video_id})")
                    logger.info("[%s] live found on %s: %s", stream.tag, channel.channel_url, video_id)
                    self._watch(stream, stop)

            if not found and offline is not True:
                self.system_message.emit(
                    channel.tag, channel.color, f"channel not live, checking every {CHANNEL_POLL_SECONDS}s"
                )
                logger.info("[%s] %s is not live", channel.tag, channel.channel_url)
            offline = not found
            self._stop.wait(CHANNEL_POLL_SECONDS)

    def _message_parts(self, item, client):
        """Turn a pytchat item into text / (key, alt) image parts with real emojis."""
        parts = []
        for run in getattr(item, "messageEx", None) or [item.message]:
            if isinstance(run, str):
                parts.append(run)
            elif not run.get("id", "").isascii():
                parts.append(run["id"])  # standard emoji: its ID is the emoji itself
            else:
                key = self._emoji_key(run.get("url") or "", client)
                parts.append((key, run.get("txt", "")) if key else run.get("txt", ""))
        return parts

    def _emoji_key(self, url, client):
        """Download a channel emote once; return its resource key or None."""
        if url.startswith("//"):
            url = "https:" + url
        with self._emoji_lock:
            if url in self._emoji_keys:
                return self._emoji_keys[url]
            key = f"emoji:{next(_EMOJI_KEY_NUMBERS)}"
            self._emoji_keys[url] = None  # reserve; another thread sees text until ready
        try:
            response = client.get(url, timeout=10)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("emote download failed (%s): %r", url, exc)
            return None
        self.emoji_image.emit(key, response.content)  # queued before the message
        with self._emoji_lock:
            self._emoji_keys[url] = key
        return key

    def _announcer(self, stream, stop, log):
        """Return announce(state, text): shows a chat status line only when the state changes."""
        state = None  # "connected" | "waiting"

        def announce(new_state, text):
            nonlocal state
            if state != new_state and not stop.is_set():
                state = new_state
                self.system_message.emit(stream.tag, stream.color, text)
                log.write(f"* {text}")
                logger.log(logging.INFO if new_state == "connected" else logging.ERROR, "[%s] %s", stream.tag, text)

        return announce

    def _chat_loop(self, stream, stop):
        log = ChatLog(stream.tag, stream.video_id)
        announce = self._announcer(stream, stop, log)

        # Own HTTP/1.1 client per chat. pytchat's default is one HTTP/2 client
        # shared by every chat in the process, and it gives up on any ReadError.
        client = httpx.Client(http2=False, timeout=15, headers={"User-Agent": USER_AGENT})
        seen = deque(maxlen=500)  # message IDs; a reconnect replays the last few seconds
        fails = 0
        try:
            while not stop.is_set():
                chat = None
                try:
                    # interruptable=False: pytchat otherwise installs a SIGINT
                    # handler, which raises outside the main thread.
                    chat = pytchat.create(video_id=stream.video_id, interruptable=False, client=client)
                    while chat.is_alive() and not stop.is_set():
                        data = chat.get()
                        if not chat.is_alive():
                            break  # fetch failed; error is held for raise_for_status
                        fails = 0
                        announce("connected", f"chat connected ({stream.video_id})")
                        for item in data.sync_items():
                            if stop.is_set():
                                break
                            if item.id in seen:
                                continue
                            seen.append(item.id)
                            parts = self._message_parts(item, client)
                            self.chat_message.emit(stream.tag, stream.color, item.author.name, parts)
                            text = "".join(p if isinstance(p, str) else p[1] for p in parts)
                            log.write(f"{item.author.name}: {text}")
                    chat.raise_for_status()
                except Exception as exc:
                    fails += 1
                    if not stop.is_set():
                        logger.warning(
                            "[%s] chat dropped (%s: %s), reconnect try %d",
                            stream.tag, type(exc).__name__, exc, fails,
                        )
                    if fails >= CHAT_FAILS_BEFORE_NOTICE:
                        announce(
                            "waiting",
                            f"chat unavailable ({type(exc).__name__}), retrying every {CHAT_RETRY_SECONDS}s",
                        )
                finally:
                    if chat is not None:
                        chat.terminate()
                quick = fails < CHAT_FAILS_BEFORE_NOTICE
                stop.wait(CHAT_QUICK_RECONNECT_SECONDS if quick else CHAT_RETRY_SECONDS)
        finally:
            client.close()
            log.close()

    def _viewer_loop(self, stream, stop):
        session = make_session()
        failing = False  # only log the first of a run of failures
        while not stop.is_set():
            try:
                response = session.get(
                    "https://www.youtube.com/watch", params={"v": stream.video_id, "hl": "en"}, timeout=10
                )
                response.raise_for_status()
                count = parse_viewer_count(response.text)
                likes = parse_like_count(response.text)
                title = _PAGE_TITLE.search(response.text)
                if title and not stop.is_set():
                    self.stream_title.emit(stream.tag, html.unescape(title.group(1)))
                if not stop.is_set():  # don't resurrect a live that just ended
                    self.viewer_count.emit(stream.tag, count, likes)
                if failing:
                    logger.info("[%s] viewer count works again", stream.tag)
                failing = False
            except httpx.HTTPError as exc:
                if not failing:  # keep last known count; try again next tick
                    logger.warning("[%s] viewer count failed: %r", stream.tag, exc)
                failing = True
            stop.wait(VIEWER_POLL_SECONDS)

    # ---- Twitch ---------------------------------------------------------------
    def _twitch_parts(self, text, emotes, client):
        """Message text -> text / (key, alt) parts, using the IRC `emotes` tag
        ("id:start-end,start-end/id:start-end"; positions count characters)."""
        spans = []
        for group in filter(None, emotes.split("/")):
            emote_id, _, ranges = group.partition(":")
            for span in ranges.split(","):
                start, _, end = span.partition("-")
                if start.isdigit() and end.isdigit():
                    spans.append((int(start), int(end), emote_id))
        parts = []
        pos = 0
        for start, end, emote_id in sorted(spans):
            if start < pos:
                continue
            if start > pos:
                parts.append(text[pos:start])
            alt = text[start:end + 1]
            key = self._emoji_key(TWITCH_EMOTE_URL.format(emote_id), client)
            parts.append((key, alt) if key else alt)
            pos = end + 1
        if pos < len(text):
            parts.append(text[pos:])
        return parts

    def _twitch_chat_loop(self, stream):
        """Read a Twitch channel's chat over anonymous IRC; reconnect on any drop."""
        stop = self._stop
        login = stream.twitch_login
        log = ChatLog(stream.tag, login)
        announce = self._announcer(stream, stop, log)
        client = httpx.Client(timeout=15, headers={"User-Agent": USER_AGENT})  # emote downloads
        fails = 0
        try:
            while not stop.is_set():
                sock = None
                try:
                    sock = socket.create_connection(TWITCH_IRC, timeout=10)
                    sock = ssl.create_default_context().wrap_socket(sock, server_hostname=TWITCH_IRC[0])
                    sock.settimeout(1)  # wake up every second to check `stop`
                    nick = f"justinfan{random.randint(10000, 99999)}"  # Twitch's anonymous login
                    sock.sendall(
                        f"CAP REQ :twitch.tv/tags twitch.tv/commands\r\nPASS SCHMOOPIIE\r\n"
                        f"NICK {nick}\r\nJOIN #{login}\r\n".encode()
                    )
                    buffer = b""
                    last_data = time.monotonic()
                    while not stop.is_set():
                        try:
                            data = sock.recv(65536)
                        except TimeoutError:
                            if time.monotonic() - last_data > TWITCH_SILENCE_SECONDS:
                                raise ConnectionError("no data from Twitch") from None
                            continue
                        if not data:
                            raise ConnectionError("Twitch closed the connection")
                        last_data = time.monotonic()
                        *lines, buffer = (buffer + data).split(b"\r\n")
                        for line in lines:
                            tags, prefix, command, params = parse_irc(line.decode("utf-8", "replace"))
                            if command == "PING":
                                sock.sendall(f"PONG :{params[-1] if params else 'tmi.twitch.tv'}\r\n".encode())
                            elif command == "RECONNECT":
                                raise ConnectionError("Twitch asked to reconnect")
                            elif command == "ROOMSTATE":  # sent once the JOIN worked
                                fails = 0
                                announce("connected", f"chat connected (twitch.tv/{login})")
                            elif command == "NOTICE" and params:
                                self.system_message.emit(stream.tag, stream.color, params[-1])
                                log.write(f"* {params[-1]}")
                                logger.warning("[%s] Twitch notice: %s", stream.tag, params[-1])
                            elif command == "PRIVMSG" and params:
                                text = params[-1]
                                if text.startswith("\x01ACTION ") and text.endswith("\x01"):  # /me
                                    text = text[8:-1]
                                author = tags.get("display-name") or prefix.split("!", 1)[0]
                                parts = self._twitch_parts(text, tags.get("emotes", ""), client)
                                self.chat_message.emit(stream.tag, stream.color, author, parts)
                                log.write(f"{author}: {text}")
                except (OSError, ValueError) as exc:  # ConnectionError and ssl errors are OSErrors
                    fails += 1
                    if not stop.is_set():
                        logger.warning("[%s] Twitch chat dropped (%s: %s), reconnect try %d",
                                       stream.tag, type(exc).__name__, exc, fails)
                    if fails >= CHAT_FAILS_BEFORE_NOTICE:
                        announce("waiting",
                                 f"chat unavailable ({type(exc).__name__}), retrying every {CHAT_RETRY_SECONDS}s")
                finally:
                    if sock is not None:
                        sock.close()
                quick = fails < CHAT_FAILS_BEFORE_NOTICE
                stop.wait(CHAT_QUICK_RECONNECT_SECONDS if quick else CHAT_RETRY_SECONDS)
        finally:
            client.close()
            log.close()

    def _twitch_viewer_loop(self, stream):
        """Poll the Twitch API (app access token from twitch_api keys) for the viewer count."""
        stop = self._stop
        client_id = self._twitch_api["client_id"]
        client = httpx.Client(timeout=10)
        token = None
        failing = False
        try:
            while not stop.is_set():
                try:
                    if token is None:
                        response = client.post("https://id.twitch.tv/oauth2/token", data={
                            "client_id": client_id,
                            "client_secret": self._twitch_api["client_secret"],
                            "grant_type": "client_credentials",
                        })
                        response.raise_for_status()
                        token = response.json()["access_token"]
                    response = client.get(
                        "https://api.twitch.tv/helix/streams", params={"user_login": stream.twitch_login},
                        headers={"Client-Id": client_id, "Authorization": f"Bearer {token}"},
                    )
                    if response.status_code == 401:
                        token = None  # expired; get a new one next tick
                    response.raise_for_status()
                    live = response.json()["data"]
                    if not stop.is_set():
                        self.viewer_count.emit(stream.tag, live[0]["viewer_count"] if live else 0, -1)
                        if live:
                            self.stream_title.emit(stream.tag, live[0].get("title", ""))
                    if failing:
                        logger.info("[%s] Twitch viewer count works again", stream.tag)
                    failing = False
                except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                    if not failing:
                        logger.warning("[%s] Twitch viewer count failed: %r", stream.tag, exc)
                        self.system_message.emit(stream.tag, stream.color, "viewer count failed, see sys_logs")
                    failing = True
                stop.wait(VIEWER_POLL_SECONDS)
        finally:
            client.close()

    # ---- Kick -----------------------------------------------------------------
    def _kick_parts(self, text, client):
        """Kick message text ("hi [emote:37226:KEKW]") -> text / (key, alt) parts."""
        parts = []
        pos = 0
        for match in _KICK_EMOTE.finditer(text):
            if match.start() > pos:
                parts.append(text[pos:match.start()])
            key = self._emoji_key(KICK_EMOTE_URL.format(match.group(1)), client)
            parts.append((key, match.group(2)) if key else match.group(2))
            pos = match.end()
        if pos < len(text):
            parts.append(text[pos:])
        return parts

    def _kick_chat_loop(self, stream):
        """Read a Kick channel's chat over kick.com's realtime socket as a guest; reconnect on any drop."""
        stop = self._stop
        slug = stream.kick_slug
        log = ChatLog(stream.tag, slug)
        announce = self._announcer(stream, stop, log)
        client = httpx.Client(
            timeout=15, follow_redirects=True, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        channel_id = chatroom_id = None
        fails = 0
        try:
            while not stop.is_set():
                ws = None
                try:
                    if chatroom_id is None:
                        response = client.get(f"https://kick.com/api/v2/channels/{slug}")
                        if response.status_code == 404:
                            raise LookupError(f"no Kick channel named '{slug}'")
                        response.raise_for_status()
                        info = response.json()
                        channel_id, chatroom_id = info["id"], info["chatroom"]["id"]
                    # Ask which socket to use, then get a guest token for it.
                    client_id = str(uuid.uuid4())
                    response = client.post(f"{KICK_REALTIME_API}/channels/{channel_id}/chat/connection", json={
                        "client": {"id": client_id, "type": "web"},
                        "capabilities": {"accepted_providers": [{"provider": "centrifugo"}]},
                    })
                    response.raise_for_status()
                    url = next(c["credentials"]["url"] for c in response.json()["data"]["connections"]
                               if c["provider"] == "centrifugo")

                    def guest_token():
                        reply = client.post(f"{KICK_REALTIME_API}/auth/connection", json={"client_id": client_id})
                        reply.raise_for_status()
                        return reply.json()["data"]["token"]

                    ws = websocket.create_connection(
                        url, timeout=10, header=[f"User-Agent: {USER_AGENT}"], origin="https://kick.com"
                    )
                    ws.settimeout(1)  # wake up every second to check `stop`
                    ws.send(json.dumps({"id": 1, "connect": {"token": guest_token(), "name": "js"}}))
                    ws.send(json.dumps({"id": 2, "subscribe": {"channel": f"chatrooms.{chatroom_id}.v2"}}))
                    last_data = time.monotonic()
                    refresh_at = None  # when to renew the guest token
                    while not stop.is_set():
                        now = time.monotonic()
                        if refresh_at is not None and now >= refresh_at:
                            refresh_at = None
                            ws.send(json.dumps({"id": 3, "refresh": {"token": guest_token()}}))
                        try:
                            frame = ws.recv()
                        except websocket.WebSocketTimeoutException:
                            if now - last_data > KICK_SILENCE_SECONDS:
                                raise ConnectionError("no data from Kick") from None
                            continue
                        if not frame:
                            raise ConnectionError("Kick closed the connection")
                        last_data = time.monotonic()
                        for line in filter(None, frame.split("\n")):  # one frame may hold several replies
                            if line.strip() == "{}":
                                ws.send("{}")  # ping -> pong
                                continue
                            reply = json.loads(line)
                            if "error" in reply:
                                raise ConnectionError(f"Kick error: {reply['error']}")
                            granted = reply.get("connect") or reply.get("refresh")
                            if granted and granted.get("expires"):
                                refresh_at = time.monotonic() + max(granted["ttl"] - KICK_TOKEN_REFRESH_MARGIN, 30)
                            if reply.get("id") == 2:  # subscribed
                                fails = 0
                                announce("connected", f"chat connected (kick.com/{slug})")
                            push = reply.get("push", {})
                            if "disconnect" in push:
                                raise ConnectionError(f"Kick disconnected: {push['disconnect']}")
                            event = push.get("pub", {}).get("data", {})
                            if event.get("event") != "App\\Events\\ChatMessageEvent":
                                continue
                            message = event["data"]
                            if isinstance(message, str):
                                message = json.loads(message)
                            author = message["sender"]["username"]
                            text = message.get("content", "")
                            self.chat_message.emit(stream.tag, stream.color, author, self._kick_parts(text, client))
                            plain = _KICK_EMOTE.sub(r"\2", text)  # "[emote:1:KEKW]" -> "KEKW"
                            log.write(f"{author}: {plain}")
                except (OSError, ValueError, KeyError, StopIteration, LookupError, TypeError,
                        httpx.HTTPError, websocket.WebSocketException) as exc:
                    fails += 1
                    if not stop.is_set():
                        logger.warning("[%s] Kick chat dropped (%s: %s), reconnect try %d",
                                       stream.tag, type(exc).__name__, exc, fails)
                    if fails >= CHAT_FAILS_BEFORE_NOTICE:
                        reason = exc if isinstance(exc, LookupError) else type(exc).__name__
                        announce("waiting", f"chat unavailable ({reason}), retrying every {CHAT_RETRY_SECONDS}s")
                finally:
                    if ws is not None:
                        ws.close()
                quick = fails < CHAT_FAILS_BEFORE_NOTICE
                stop.wait(CHAT_QUICK_RECONNECT_SECONDS if quick else CHAT_RETRY_SECONDS)
        finally:
            client.close()
            log.close()

    def _kick_viewer_loop(self, stream):
        """Poll the official Kick API (app token from kick_api keys) for the viewer count."""
        stop = self._stop
        client = httpx.Client(timeout=10)
        token = None
        failing = False
        try:
            while not stop.is_set():
                try:
                    if token is None:
                        response = client.post("https://id.kick.com/oauth/token", data={
                            "client_id": self._kick_api["client_id"],
                            "client_secret": self._kick_api["client_secret"],
                            "grant_type": "client_credentials",
                        })
                        response.raise_for_status()
                        token = response.json()["access_token"]
                    response = client.get(
                        "https://api.kick.com/public/v1/channels", params={"slug": stream.kick_slug},
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    if response.status_code == 401:
                        token = None  # expired; get a new one next tick
                    response.raise_for_status()
                    channels = response.json()["data"]
                    live = channels[0]["stream"] if channels else {}
                    if not stop.is_set():
                        self.viewer_count.emit(stream.tag, live.get("viewer_count", 0) if live.get("is_live") else 0, -1)
                        if channels:
                            self.stream_title.emit(stream.tag, channels[0].get("stream_title") or "")
                    if failing:
                        logger.info("[%s] Kick viewer count works again", stream.tag)
                    failing = False
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                    if not failing:
                        logger.warning("[%s] Kick viewer count failed: %r", stream.tag, exc)
                        self.system_message.emit(stream.tag, stream.color, "viewer count failed, see sys_logs")
                    failing = True
                stop.wait(VIEWER_POLL_SECONDS)
        finally:
            client.close()


# --------------------------------------------------------------------------- #
# System log
# --------------------------------------------------------------------------- #
def setup_logging():
    """Send app events, pytchat errors, Qt warnings and crashes to
    logs/sys_logs/<log day>/<app start date_time>.log (one file per run)."""
    now = datetime.now()
    folder = log_day_dir(SYS_LOG_DIR, now)
    folder.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)-8s [%(threadName)s] %(name)s: %(message)s")
    log_file = folder / f"{now:%Y-%m-%d_%H-%M-%S}.log"
    handlers = [logging.FileHandler(log_file, encoding="utf-8")]
    if sys.stderr is not None:  # python.exe has a console; pythonw.exe does not
        handlers.append(logging.StreamHandler())
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    for noisy in ("httpx", "httpcore", "urllib3", "hpack"):  # one line per request otherwise
        logging.getLogger(noisy).setLevel(logging.WARNING)

    def on_crash(exc_type, exc, tb):
        logger.critical("unhandled error", exc_info=(exc_type, exc, tb))

    def on_thread_crash(args):
        name = args.thread.name if args.thread else "?"
        logger.critical("unhandled error in thread %s", name,
                        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    # A custom excepthook also stops PyQt from aborting the app on a slot error.
    sys.excepthook = on_crash
    threading.excepthook = on_thread_crash

    qt_levels = {
        QtMsgType.QtDebugMsg: logging.DEBUG, QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING, QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }
    qt_logger = logging.getLogger("qt")
    qInstallMessageHandler(lambda kind, _context, text: qt_logger.log(qt_levels.get(kind, logging.INFO), text))


# --------------------------------------------------------------------------- #
# Overlay: one window, two pages (Settings <-> Chat)
# --------------------------------------------------------------------------- #
SETTINGS_PAGE, CHAT_PAGE = 0, 1

SMALL_BUTTON_STYLE = (
    "QPushButton { color: #e2e8f0; background: rgba(15, 23, 42, 0.85); border: 1px solid #475569;"
    " border-radius: 4px; padding: 1px 8px; font-size: 11px; }"
    "QPushButton:hover { color: #ffffff; border-color: #38bdf8; }"
)


class Overlay(QWidget):
    toggle_requested = pyqtSignal()  # emitted from the keyboard hook thread
    mode_changed = pyqtSignal(bool)  # is_interactive

    def __init__(self, config, settings):
        super().__init__()
        self._settings = settings  # QSettings: window position/size only
        self._config = dict(config)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle("Multistream HUD")
        self.setMinimumSize(280, 200)
        if not self.restoreGeometry(settings.value("geometry", b"")):
            self.resize(380, 520)

        self.is_interactive = True
        self._draggable = config["draggable"]
        self._drag_buttons = []  # one per page, kept in sync
        self._grips = []
        self._opacity = config["opacity"]
        self._font_size = config["font_size"]
        self._drag_offset = None
        self._hotkey = ""            # registered lock hotkey ("" = none)
        self._hotkey_handle = None   # keyboard.add_hotkey() handle, for removal
        self._engine = None
        self._streams = None
        self._counts = {}        # tag -> viewers; channel lives join on their first count
        self._likes = {}         # tag -> likes (only streams whose likes are visible)
        self._titles = {}        # tag -> stream title (vertical / horizontal comes from it)
        self._emoji_images = {}  # resource key -> QImage (re-added after Clear)

        self.frame = QFrame(self)
        self.frame.setObjectName("hud")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.frame)
        frame_layout = QVBoxLayout(self.frame)
        frame_layout.setContentsMargins(10, 8, 10, 6)
        self.pages = QStackedWidget()
        frame_layout.addWidget(self.pages)
        self.pages.addWidget(self._build_settings_page())
        self.pages.addWidget(self._build_chat_page())

        self.toggle_requested.connect(self.toggle_mode)
        self._update_viewers_label()

    # ---- page builders ------------------------------------------------------
    def _make_close_button(self):
        button = QPushButton("✕")
        button.setFixedSize(22, 22)
        button.setToolTip("Quit")
        button.setStyleSheet(
            "QPushButton { color: #e2e8f0; background: transparent; border: none; padding: 0;"
            " font-size: 13px; }"
            "QPushButton:hover { color: #f43f5e; }"
        )
        button.clicked.connect(QApplication.quit)
        add_text_halo(button)
        return button

    def _make_drag_button(self):
        button = QPushButton()
        button.setStyleSheet(SMALL_BUTTON_STYLE)
        button.clicked.connect(lambda: self.set_draggable(not self._draggable))
        self._drag_buttons.append(button)
        self._update_drag_buttons()
        return button

    def _make_grip(self):
        grip = QSizeGrip(self)
        self._grips.append(grip)
        return grip

    def _build_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        title = QLabel("⚙ Settings")
        title.setObjectName("title")
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self._make_drag_button())
        header.addWidget(self._make_close_button())
        layout.addLayout(header)

        # The form scrolls when the window is small. Header and buttons stay
        # pinned, so nothing is cut off. It also keeps word-wrapped text from
        # tying the window's height to its width (which blocked shrinking).
        self.settings_scroll = QScrollArea()
        self.settings_scroll.setWidgetResizable(True)
        self.settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.settings_scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        form = QVBoxLayout(body)
        form.setContentsMargins(0, 0, 4, 0)  # room for the scrollbar
        form.setSpacing(6)

        self._url_edits = {}
        for tag, color, key, name, placeholder in STREAM_INPUTS:
            label = QLabel(f'<span style="color:{color}; font-weight:700;">[{tag}]</span> {name}')
            edit = QLineEdit(self._config[key])
            edit.setPlaceholderText(placeholder)
            edit.setMinimumWidth(120)
            edit.returnPressed.connect(self._start)
            form.addWidget(label)
            form.addWidget(edit)
            self._url_edits[key] = edit

        self.opacity_slider = self._add_slider_row(
            form, "Opacity", OPACITY_RANGE, round(self._opacity * 100), self._on_opacity_changed, "%"
        )
        self.font_slider = self._add_slider_row(
            form, "Font size", FONT_SIZE_RANGE, self._font_size, self._on_font_size_changed, "px"
        )

        hotkey_row = QHBoxLayout()
        hotkey_label = QLabel("Lock hotkey")
        hotkey_label.setFixedWidth(72)
        hotkey_label.setToolTip("Toggles Locked (click-through) / Edit mode, even while a game has focus")
        self.hotkey_edit = QKeySequenceEdit(sequence_from_hotkey(self._config["hotkey"]))
        self.hotkey_edit.setMaximumSequenceLength(1)  # one combo, e.g. Ctrl+Shift+O
        self.hotkey_edit.setClearButtonEnabled(True)  # clear = no hotkey (tray still works)
        self.hotkey_edit.setToolTip("Click, then press the new key combo")
        self.hotkey_edit.editingFinished.connect(self._on_hotkey_edited)
        self.hotkey_edit.keySequenceChanged.connect(
            lambda seq: self._on_hotkey_edited() if seq.isEmpty() else None  # clear button
        )
        hotkey_row.addWidget(hotkey_label)
        hotkey_row.addWidget(self.hotkey_edit)
        form.addLayout(hotkey_row)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        form.addWidget(self.status_label)
        form.addStretch()

        self.settings_scroll.setWidget(body)
        body.setAutoFillBackground(False)  # setWidget() turns it on; keep the HUD opacity
        layout.addWidget(self.settings_scroll, 1)

        buttons = QHBoxLayout()
        save_button = QPushButton("Save config")
        save_button.setToolTip(f"Save to {CONFIG_PATH.name}")
        save_button.clicked.connect(self._save_only)
        start_button = QPushButton("Start ▶")
        start_button.setObjectName("primary")
        start_button.setToolTip(f"Go to chat with these settings (does not save {CONFIG_PATH.name})")
        start_button.clicked.connect(self._start)
        buttons.addWidget(save_button)
        buttons.addStretch()
        buttons.addWidget(start_button)
        buttons.addWidget(self._make_grip(), 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        layout.addLayout(buttons)
        return page

    def _add_slider_row(self, layout, text, value_range, value, on_change, unit):
        row = QHBoxLayout()
        label = QLabel(text)
        label.setFixedWidth(72)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(*value_range)
        slider.setValue(value)
        value_label = QLabel(f"{value}{unit}")
        value_label.setFixedWidth(40)
        slider.valueChanged.connect(lambda v: value_label.setText(f"{v}{unit}"))
        slider.valueChanged.connect(on_change)
        row.addWidget(label)
        row.addWidget(slider)
        row.addWidget(value_label)
        layout.addLayout(row)
        return slider

    def _build_chat_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.viewers_label = QLabel()
        self.viewers_label.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {TEXT_COLOR};")
        # Long breakdowns get clipped instead of forcing the window wider.
        self.viewers_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.viewers_label)

        self.back_button = QPushButton("◀ Back")
        self.back_button.setToolTip("Settings: change stream URL, opacity, font size")
        self.back_button.setStyleSheet(SMALL_BUTTON_STYLE)
        self.back_button.clicked.connect(self.show_settings)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setToolTip("Clear chat in this window only")
        self.clear_button.setStyleSheet(SMALL_BUTTON_STYLE)
        self.clear_button.clicked.connect(self.clear_chat)
        self.close_button = self._make_close_button()
        self.chat_drag_button = self._make_drag_button()
        # Button row under the stats; hidden as a whole when locked (no empty gap).
        self.chat_buttons = QWidget()
        buttons = QHBoxLayout(self.chat_buttons)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(4)
        buttons.addWidget(self.chat_drag_button)
        buttons.addWidget(self.back_button)
        buttons.addWidget(self.clear_button)
        buttons.addStretch()
        buttons.addWidget(self.close_button)  # kept apart so Quit isn't hit by mistake
        layout.addWidget(self.chat_buttons)

        self.chat = QTextBrowser()
        self.chat.setOpenLinks(False)
        self.chat.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chat.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat.viewport().setAutoFillBackground(False)
        self.chat.viewport().installEventFilter(self)  # drag from the chat area too
        layout.addWidget(self.chat, 1)
        for widget in (self.viewers_label, self.chat):
            add_text_halo(widget)

        footer = QHBoxLayout()
        footer.addStretch()
        footer.addWidget(self._make_grip(), 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        layout.addLayout(footer)
        return page

    # ---- navigation ---------------------------------------------------------
    def show_settings(self):
        if not self.is_interactive:
            self.set_interactive(True)  # inputs need clicks and typing
        self.status_label.clear()
        self.pages.setCurrentIndex(SETTINGS_PAGE)
        self._apply_style()

    def show_chat(self):
        self.pages.setCurrentIndex(CHAT_PAGE)
        self._apply_style()
        self._scroll_to_bottom()

    def _form_config(self):
        config = dict(self._config)  # keeps settings that have no field here (API keys)
        config.update({key: edit.text().strip() for key, edit in self._url_edits.items()})
        config["opacity"] = self.opacity_slider.value() / 100
        config["font_size"] = self.font_slider.value()
        config["draggable"] = self._draggable
        config["hotkey"] = hotkey_from_sequence(self.hotkey_edit.keySequence())
        return config

    def _checked_form(self):
        """Form values + parsed streams, or None (with an error shown) if a URL is bad."""
        config = self._form_config()
        streams, error = parse_streams(config)
        if error:
            self._set_status(error, ok=False)
            return None
        return config, streams

    def _save_only(self):
        """Save config button: write the form to config.json; doesn't touch the chat."""
        checked = self._checked_form()
        if not checked:
            return
        config, _ = checked
        try:
            save_config(config)
        except OSError as exc:
            logger.error("could not save %s: %s", CONFIG_PATH.name, exc)
            self._set_status(f"Could not save {CONFIG_PATH.name}: {exc}", ok=False)
            return
        self._config = config
        self._set_status(f"Saved to {CONFIG_PATH.name}", ok=True)

    def _start(self):
        """Start button: go to chat with the form's streams; config.json is not changed."""
        checked = self._checked_form()
        if not checked:
            return
        _, streams = checked
        if not streams:
            self._set_status("Enter at least one stream (YouTube, Twitch or Kick) to start.", ok=False)
            return
        if streams != self._streams:
            self.start_streams(streams)
        self.show_chat()

    def _set_status(self, text, ok):
        self.status_label.setStyleSheet(f"color: {'#4ade80' if ok else '#f87171'}; font-size: 11px;")
        self.status_label.setText(text)
        # After the layout has placed the new text, scroll so the message shows.
        QTimer.singleShot(0, lambda: self.settings_scroll.ensureWidgetVisible(self.status_label))

    # ---- engine -------------------------------------------------------------
    def start_streams(self, streams):
        """(Re)start reading chat for these streams; old streams stop."""
        logger.info("starting streams: %s",
                    [(s.tag, s.twitch_login or s.kick_slug or s.video_id or s.channel_url) for s in streams])
        if self._engine is not None:
            self._engine.stop()
            self.add_system("•", SYSTEM_COLOR, "switched streams")
        self._streams = streams
        self._counts = {s.tag: 0 for s in streams if s.video_id}
        self._likes = {}
        self._titles = {}
        self._update_viewers_label()
        engine = DataEngine(streams, self._config["twitch_api"], self._config["kick_api"])
        self._engine = engine  # set before connecting: slots drop signals from old engines
        engine.chat_message.connect(self._on_chat_message)
        engine.emoji_image.connect(self.add_emoji_image)  # keys are unique, so old engines' are harmless
        engine.system_message.connect(self._on_system_message)
        engine.viewer_count.connect(self._on_viewer_count)
        engine.stream_removed.connect(self._on_stream_removed)
        engine.stream_title.connect(self._on_stream_title)
        engine.start()

    def shutdown(self):
        logger.info("quitting")
        if self._engine is not None:
            self._engine.stop()
        self.save_geometry()

    def _from_current_engine(self):
        # Signals are queued; an old engine may still deliver a few after a switch.
        return self.sender() is self._engine

    def _on_chat_message(self, tag, color, author, parts):
        if self._from_current_engine():
            self.add_message(tag, color, author, parts)

    def _on_system_message(self, tag, color, text):
        if self._from_current_engine():
            self.add_system(tag, color, text)

    def _on_viewer_count(self, tag, count, likes):
        if self._from_current_engine():
            self._counts[tag] = count
            if likes >= 0:
                self._likes[tag] = likes
            self._update_viewers_label()

    def _on_stream_removed(self, tag):
        if self._from_current_engine():
            self._counts.pop(tag, None)
            self._likes.pop(tag, None)
            self._titles.pop(tag, None)
            self._update_viewers_label()

    def _on_stream_title(self, tag, title):
        if self._from_current_engine() and self._titles.get(tag) != title:
            self._titles[tag] = title
            logger.info("[%s] title %r -> %s", tag, title, self._label(tag))
            self._update_viewers_label()

    def _is_vertical(self, tag):
        return bool(_VERTICAL_TITLE.search(self._titles.get(tag, "")))

    def _label(self, tag):
        """Shown tag: YouTube Y1, Y2... -> YH<n> / YV<n> (numbered per kind); K / T -> KH, TV...
        Unknown title counts as horizontal. Channel inputs (H / V) stay as they are."""
        kind = "V" if self._is_vertical(tag) else "H"
        if tag in ("K", "T"):
            return f"{tag}{kind}"
        if not tag.startswith("Y"):
            return tag
        youtube = {t for t in itertools.chain(self._counts, self._likes, self._titles, [tag]) if t.startswith("Y")}
        same_kind = sorted((t for t in youtube if self._is_vertical(t) == (kind == "V")), key=lambda t: int(t[1:]))
        return f"Y{kind}{same_kind.index(tag) + 1}"

    # ---- mode handling ------------------------------------------------------
    def set_draggable(self, draggable):
        """Edit sub-mode: Draggable (move + resize) or Fixed (clicks only). Saved to config."""
        self._draggable = draggable
        self._drag_offset = None
        self._update_drag_buttons()
        self._update_mode_widgets()
        self._config["draggable"] = draggable
        try:
            save_config(self._config)
        except OSError as exc:
            logger.error("could not save drag mode: %s", exc)

    def _update_drag_buttons(self):
        for button in self._drag_buttons:
            button.setText("✥ Drag: On" if self._draggable else "📌 Drag: Off")
            button.setToolTip(
                "Draggable: window can be moved and resized. Click to fix it in place."
                if self._draggable else "Fixed: window can't be moved or resized. Click to allow dragging."
            )

    def set_hotkey(self, hotkey):
        """Register `hotkey` (keyboard-library text) as the lock toggle; '' removes it.
        Returns an error message, or None. On error the old hotkey stays active."""
        if keyboard is None:
            return "'keyboard' module not installed; hotkey disabled (use the tray icon)"
        handle = None
        if hotkey:
            try:
                # Callback runs on keyboard's hook thread; the signal hops to the GUI thread.
                handle = keyboard.add_hotkey(hotkey, self.toggle_requested.emit)
            except Exception as exc:  # unknown key name, missing privileges, ...
                return f'Can\'t use "{hotkey}" as hotkey: {exc}'
        if self._hotkey_handle is not None:
            keyboard.remove_hotkey(self._hotkey_handle)
        self._hotkey, self._hotkey_handle = hotkey, handle
        logger.info("lock hotkey: %s", hotkey or "none")
        return None

    def _on_hotkey_edited(self):
        hotkey = hotkey_from_sequence(self.hotkey_edit.keySequence())
        if hotkey == self._hotkey:
            return
        error = self.set_hotkey(hotkey)
        if error:
            logger.warning(error)
            self.hotkey_edit.setKeySequence(sequence_from_hotkey(self._hotkey))
            self._set_status(error, ok=False)
        else:
            shown = self.hotkey_edit.keySequence().toString() or "none (use the tray icon)"
            self._set_status(f"Lock hotkey: {shown}. Press Save config to keep it.", ok=True)

    def toggle_mode(self):
        if self.pages.currentIndex() == SETTINGS_PAGE:
            return  # locking only makes sense on the chat page
        self.set_interactive(not self.is_interactive)

    def set_interactive(self, interactive):
        self.is_interactive = interactive
        self._set_click_through(not interactive)
        logger.info("mode: %s", "edit" if interactive else "locked (click-through)")

        self.chat_buttons.setVisible(interactive)
        self.chat.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded if interactive else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._update_mode_widgets()
        if not interactive:
            self._scroll_to_bottom()
            self.save_geometry()  # locking means "done arranging"
        self._apply_style()
        self.mode_changed.emit(interactive)

    def _update_mode_widgets(self):
        for grip in self._grips:
            grip.setVisible(self.is_interactive and self._draggable)

    def save_geometry(self):
        self._settings.setValue("geometry", self.saveGeometry())
        self._settings.sync()

    def _set_click_through(self, enabled):
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        hwnd = int(self.winId())
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if enabled:
            style |= WS_EX_TRANSPARENT | WS_EX_LAYERED
        else:
            style &= ~WS_EX_TRANSPARENT  # keep WS_EX_LAYERED: Qt needs it for translucency
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)

    def _apply_style(self):
        border = EDIT_BORDER_COLOR if self.is_interactive else "transparent"
        self.frame.setStyleSheet(f"""
            QFrame#hud {{
                background-color: rgba(15, 23, 42, {self._opacity:.2f});
                border: 1px solid {border};
                border-radius: 8px;
            }}
            QTextBrowser {{
                background: transparent; border: none; color: {TEXT_COLOR}; font-size: {self._font_size}px;
            }}
            QScrollBar:vertical {{ background: transparent; width: 6px; }}
            QScrollBar::handle:vertical {{ background: #475569; border-radius: 3px; min-height: 20px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QLabel {{ color: #e2e8f0; font-size: 12px; }}
            QLabel#title {{ color: #f8fafc; font-size: 15px; font-weight: 700; }}
            QLineEdit {{
                background-color: #1e293b; color: #f8fafc; border: 1px solid #334155;
                border-radius: 5px; padding: 5px 7px; font-size: 12px;
            }}
            QLineEdit:focus {{ border: 1px solid #38bdf8; }}
            QPushButton {{
                background-color: #1e293b; color: #e2e8f0; border: 1px solid #334155;
                border-radius: 5px; padding: 6px 12px; font-size: 12px;
            }}
            QPushButton:hover {{ background-color: #334155; }}
            QPushButton#primary {{ background-color: #0284c7; border: none; color: white; font-weight: 600; }}
            QPushButton#primary:hover {{ background-color: #0369a1; }}
        """)

    def _on_opacity_changed(self, value):
        self._opacity = value / 100
        self._apply_style()

    def _on_font_size_changed(self, value):
        self._font_size = value
        self._apply_style()

    # ---- chat display -------------------------------------------------------
    def add_emoji_image(self, key, data):
        image = QImage.fromData(data)
        if not image.isNull():
            self._emoji_images[key] = image
            self._add_emoji_resource(key, image)

    def _add_emoji_resource(self, key, image):
        self.chat.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(key), image)

    def add_message(self, tag, color, author, parts):
        tag = self._label(tag)
        size = round(self._font_size * 1.3)
        body = []
        for part in parts:
            if isinstance(part, str):
                body.append(html.escape(part))
            elif part[0] in self._emoji_images:
                key, alt = part
                body.append(f'<img src="{key}" width="{size}" height="{size}" alt="{html.escape(alt)}">')
            else:
                body.append(html.escape(part[1]))  # emote image never arrived
        self._append(
            f'<span style="color:{color}; font-weight:700;">[{tag}]</span> '
            f'<span style="color:{AUTHOR_COLOR}; font-weight:600;">{html.escape(author)}:</span> '
            f'<span style="color:{TEXT_COLOR};">{"".join(body)}</span>'
        )

    def add_system(self, tag, color, text):
        tag = self._label(tag)
        self._append(
            f'<span style="color:{color}; font-weight:700;">[{tag}]</span> '
            f'<span style="color:{SYSTEM_COLOR}; font-style:italic;">{html.escape(text)}</span>'
        )

    def clear_chat(self):
        """Wipe chat in this window only; nothing is sent to YouTube."""
        self.chat.clear()
        for key, image in self._emoji_images.items():  # clear() drops resources too
            self._add_emoji_resource(key, image)

    def _update_viewers_label(self):
        # Header order: YouTube horizontal, YouTube vertical, then K, then T.
        tags = sorted(set(self._counts) | set(self._likes), key=lambda tag: (
            {"K": 1, "T": 2}.get(tag, 0), self._is_vertical(tag), int(tag[1:]) if tag.startswith("Y") else 0))

        def row(icon, values):
            text = f"{icon} {sum(values.values()):,}"
            breakdown = ", ".join(f"{self._label(tag)}: {values[tag]:,}" for tag in tags if tag in values)
            return f"{text} ({breakdown})" if breakdown else text

        # Likes only exist on YouTube; Twitch and Kick have no like count.
        self.viewers_label.setText(row("👀", self._counts) + "\n" + row("👍", self._likes))
        lines = [f"{self._label(tag)}: {self._counts.get(tag, 0):,} watching"
                 + (f", {self._likes[tag]:,} likes" if tag in self._likes else "")
                 + (f" ({self._titles[tag]})" if self._titles.get(tag) else "")
                 for tag in tags]
        self.viewers_label.setToolTip("\n".join(lines))

    def _append(self, fragment):
        bar = self.chat.verticalScrollBar()
        # In edit mode, don't yank the view down while the user reads history.
        follow = not self.is_interactive or bar.value() >= bar.maximum() - 4
        self.chat.append(fragment)
        doc = self.chat.document()
        while doc.blockCount() > MAX_CHAT_MESSAGES:
            cursor = QTextCursor(doc.firstBlock())
            cursor.movePosition(QTextCursor.MoveOperation.NextBlock, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
        if follow:
            self._scroll_to_bottom()

    def _scroll_to_bottom(self):
        bar = self.chat.verticalScrollBar()
        bar.setValue(bar.maximum())

    # ---- frameless dragging -------------------------------------------------
    def mousePressEvent(self, event):
        if self.is_interactive and self._draggable and event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            # Wayland ignores move(), so let the compositor drag the window.
            # Windows keeps the plain move() path below (no Aero Snap surprises).
            if sys.platform != "win32" and self.windowHandle().startSystemMove():
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_offset = None

    def eventFilter(self, obj, event):
        handlers = {
            QEvent.Type.MouseButtonPress: self.mousePressEvent,
            QEvent.Type.MouseMove: self.mouseMoveEvent,
            QEvent.Type.MouseButtonRelease: self.mouseReleaseEvent,
        }
        if obj is self.chat.viewport() and event.type() in handlers:
            handlers[event.type()](event)
            return True
        return super().eventFilter(obj, event)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def make_tray(app, overlay):
    """Tray icon with Lock/Edit toggle, Settings, Clear and Quit; None if no tray."""
    if not QSystemTrayIcon.isSystemTrayAvailable():
        logger.warning("no system tray available; use the lock hotkey and the ✕ button instead")
        return None

    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(HORIZONTAL_COLOR))
    painter.drawEllipse(2, 2, 28, 28)
    painter.setBrush(QColor(VERTICAL_COLOR))
    painter.drawEllipse(11, 11, 10, 10)
    painter.end()

    tray = QSystemTrayIcon(QIcon(pixmap), app)
    tray.setToolTip("Multistream HUD")
    menu = QMenu()
    toggle_action = QAction(menu)
    toggle_action.triggered.connect(overlay.toggle_mode)
    settings_action = QAction("Settings", menu)
    settings_action.triggered.connect(overlay.show_settings)
    clear_action = QAction("Clear chat", menu)
    clear_action.triggered.connect(overlay.clear_chat)
    quit_action = QAction("Quit", menu)
    quit_action.triggered.connect(app.quit)
    menu.addAction(toggle_action)
    menu.addAction(settings_action)
    menu.addAction(clear_action)
    menu.addSeparator()
    menu.addAction(quit_action)
    tray.setContextMenu(menu)

    def on_mode_changed(interactive):
        toggle_action.setText("Lock (click-through)" if interactive else "Unlock (Edit mode)")

    overlay.mode_changed.connect(on_mode_changed)
    on_mode_changed(overlay.is_interactive)
    tray.show()
    return tray


def main():
    setup_logging()
    logger.info("HUD starting (Python %s, folder %s, admin=%s)", sys.version.split()[0], APP_DIR, is_admin())
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # Tool windows don't count as "last window"
    config = load_config()

    overlay = Overlay(config, QSettings("YTMultistreamHUD", "HUD"))  # old registry name kept: saved window spot
    tray = make_tray(app, overlay)  # keep a reference so it isn't garbage-collected
    overlay.show()
    overlay.set_interactive(True)  # start in edit mode so it can be positioned

    # Saved streams go straight to chat; otherwise (or if config is bad) open Settings.
    streams, error = parse_streams(config)
    if streams:
        overlay.start_streams(streams)
        overlay.show_chat()
    else:
        overlay.show_settings()
        if error:
            logger.error("%s: %s", CONFIG_PATH.name, error)
            overlay._set_status(f"{CONFIG_PATH.name}: {error}", ok=False)

    error = overlay.set_hotkey(config["hotkey"])
    if error:
        logger.warning(error)
    app.aboutToQuit.connect(overlay.shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
