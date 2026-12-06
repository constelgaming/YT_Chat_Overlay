"""Quick checks for the pure helpers. Run from the project folder: .venv/Scripts/python tests/selfcheck.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import multistream_hud as hud

assert hud.extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
assert hud.extract_video_id("https://youtube.com/live/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
assert hud.extract_twitch_login("@PGL") == "pgl"
assert hud.extract_twitch_login("https://www.twitch.tv/pgl") == "pgl"
assert hud.extract_kick_slug("https://kick.com/Some_One") == "some_one"

tags, prefix, command, params = hud.parse_irc("@emotes=;color=#FF0000 :bob!bob@bob.tmi.twitch.tv PRIVMSG #pgl :hi there")
assert command == "PRIVMSG" and params[-1] == "hi there" and tags["color"] == "#FF0000"

streams, error = hud.parse_streams({"horizontal": "dQw4w9WgXcQ", "vertical": "https://youtu.be/aaaaaaaaaaa",
                                    "twitch": "pgl", "kick": "absi"})
assert error is None, error
assert sorted(s.tag for s in streams) == ["K", "T", "Y1", "Y2"]
assert hud.parse_streams({"horizontal": "not a url !!"})[1]  # bad input -> error text

for title, vertical in [("#shorts live", True), ("Reels time", True), ("VERTICAL stream", True),
                        ("Shortstop gameplay", False), ("Valorant ranked", False)]:
    assert bool(hud._VERTICAL_TITLE.search(title)) == vertical, title

print("selfcheck ok")
