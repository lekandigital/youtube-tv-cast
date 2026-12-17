#!/usr/bin/env python3
"""YouTube -> TV bridge.

Opens a YouTube video in the TV's own YouTube app (Chromecast with Google TV or
another Android TV) over ADB, so casting doesn't depend on Chrome finding the TV
on the local network. Chrome finds cast devices with mDNS, which doesn't cross
from one subnet to another (for example from a hotspot to the home network).

  GET  /health                       {"ok": true}
  GET  /status                       what the TV is showing; YouTube state + title
  POST /cast     {"url", "start"?}   open the video (start = seconds, optional)
  POST /playlist {"text"|"urls"}     every YouTube video link in the text, in order,
                                     as one temporary YouTube playlist (max 50)
  POST /control  {"action", ...}     playpause | play | pause | next | previous | stop |
                                     seek {position|delta} (only while YouTube is on the TV)
                                     volume_up | volume_down | mute | tv_off (any time)
  GET  /queue                        the current playlist (titles) + which item is playing
  POST /queue/play  {"index"}        play the playlist from that item
  POST /queue/apply {"ids"}          new order / removals; what's playing reloads at the same spot
  POST /queue/clear                  forget the playlist (the TV is not touched)

Seeking, duration and exact position come from tv-helper/MediaCtl (a dex run
with app_process on the TV, kept running in "serve" mode).

If the TV's YouTube app opens on "Who's watching?", the first (leftmost) profile
is chosen: the owner's account. The picker is recognised with tesseract OCR.

POSTs need the header X-Cast-Client (any value). Web pages can't send it to a
LAN address without a CORS preflight, which this server never approves.

Env: PORT (8016), HOST (0.0.0.0), ADB (adb), TV_NAME (TV), DRY_RUN=1 (no ADB),
TV_ADB_SERIALS: the TV's ADB serials in order of preference, comma-separated,
e.g. "<usb serial>,192.168.1.50:5555" (a host:port one is `adb connect`ed when
needed). Unset: the only device `adb devices` lists.
"""
import json
import os
import queue as queue_mod
import re
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = int(os.environ.get("PORT", "8016"))
HOST = os.environ.get("HOST", "0.0.0.0")
ADB = os.environ.get("ADB", "adb")
SERIALS = [s.strip() for s in os.environ.get("TV_ADB_SERIALS", "").split(",") if s.strip()]
TV_NAME = os.environ.get("TV_NAME", "TV")
DRY_RUN = os.environ.get("DRY_RUN") == "1"
HERE = os.path.dirname(os.path.abspath(__file__))
QUEUE_FILE = os.environ.get("QUEUE_FILE", os.path.join(HERE, "queue.json"))
HELPER_DEX = os.path.join(HERE, "tv-helper", "mediactl.dex")
HELPER_DEX_TV = "/data/local/tmp/mediactl.dex"

YT_PACKAGE = "com.google.android.youtube.tv"
YT_ACTIVITY = f"{YT_PACKAGE}/com.google.android.apps.youtube.tv.activity.ShellActivity"
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
LIST_ID = re.compile(r"^[A-Za-z0-9_-]{2,64}$")
KEYS = {
    "playpause": ["KEYCODE_MEDIA_PLAY_PAUSE"],
    "play": ["KEYCODE_MEDIA_PLAY"],
    "pause": ["KEYCODE_MEDIA_PAUSE"],
    "next": ["KEYCODE_MEDIA_NEXT"],
    "previous": ["KEYCODE_MEDIA_PREVIOUS"],
    "stop": ["KEYCODE_MEDIA_PAUSE", "KEYCODE_HOME"],
    "volume_up": ["KEYCODE_VOLUME_UP"],
    "volume_down": ["KEYCODE_VOLUME_DOWN"],
    "mute": ["KEYCODE_VOLUME_MUTE"],
    "tv_off": ["KEYCODE_SLEEP"],
}
ANYTIME = {"volume_up", "volume_down", "mute", "tv_off"}
MAX_PLAYLIST = 50  # YouTube's watch_videos limit
PLAYBACK_STATES = {"playing", "paused", "buffering", "connecting"}
YT_LINK = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)*(?:youtube\.com|youtu\.be|youtube-nocookie\.com)/[^\s<>\"'()\[\]{}|]+", re.I)
ANY_LINK = re.compile(r"https?://[^\s<>\"'|]+", re.I)

tv_lock = threading.Lock()


class UserError(Exception):
    """Bad input: answered with 400 and the message."""


class Conflict(Exception):
    """Valid request the TV can't take right now: 409."""


def log(message):
    print(f"{time.strftime('%F %T')} {message}", flush=True)


# ---------------------------------------------------------------- links

def parse_start(value):
    """'90', '90s', '1m30s', '1h2m3s' -> seconds."""
    if not value:
        return None
    if value.isdigit():
        return int(value)
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", value)
    if m and any(m.groups()):
        return int(m[1] or 0) * 3600 + int(m[2] or 0) * 60 + int(m[3] or 0)
    return None


def parse_youtube(raw):
    """Returns (video_id, list_id, start_seconds) for any YouTube link."""
    text = str(raw or "").strip()
    if not text:
        raise UserError("No link given")
    u = urlparse(text if "://" in text else f"https://{text}")
    host = (u.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    q = parse_qs(u.query)
    parts = [p for p in u.path.split("/") if p]
    vid = None
    if host == "youtu.be":
        vid = parts[0] if parts else None
    elif host in ("youtube.com", "youtube-nocookie.com") or host.endswith(".youtube.com"):
        if parts[:1] == ["watch"]:
            vid = (q.get("v") or [None])[0]
        elif len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
            vid = parts[1]
    else:
        raise UserError("That isn't a YouTube link")
    if vid is not None and not VIDEO_ID.match(vid):
        raise UserError("That link has no valid video id")
    list_id = (q.get("list") or [None])[0]
    if list_id is not None and not LIST_ID.match(list_id):
        list_id = None
    if not vid and not list_id:
        raise UserError("Open a YouTube video first")
    start = parse_start((q.get("t") or q.get("start") or [None])[0])
    return vid, list_id, start


def deep_link(vid, list_id, start):
    """The TV's YouTube app honours ?t= only on youtu.be links; on watch?v= it
    ignores it and resumes from watch history (tested 2026-12-17, app 8.03)."""
    if not vid:
        return f"https://www.youtube.com/playlist?list={list_id}"
    query = []
    if list_id:
        query.append(f"list={list_id}")
    if start:
        query.append(f"t={start}")
    return f"https://youtu.be/{vid}" + ("?" + "&".join(query) if query else "")


def extract_videos(text):
    """Video ids from any pasted text, in order, without repeats.
    Returns (ids, skipped): skipped counts non-YouTube links and YouTube links
    with no video (channels, playlist pages)."""
    ids, seen, skipped = [], set(), 0
    for m in YT_LINK.finditer(text):
        try:
            vid = parse_youtube(m.group(0).rstrip(".,;:!?"))[0]
        except UserError:
            vid = None
        if not vid:
            skipped += 1
        elif vid not in seen:
            seen.add(vid)
            ids.append(vid)
    skipped += sum(1 for m in ANY_LINK.finditer(text) if not YT_LINK.match(m.group(0)))
    return ids, skipped


def make_playlist(ids):
    """YouTube turns watch_videos?video_ids=a,b,c into a temporary playlist
    (list=TL...) and redirects to it. The TV app plays it with Next/Previous."""
    url = "https://www.youtube.com/watch_videos?video_ids=" + ",".join(ids)
    _, out, _ = run(["curl", "-4", "-s", "-o", "/dev/null", "-w", "%{redirect_url}", "--max-time", "15", url], 20, "YouTube")
    m = re.search(r"[?&]list=([A-Za-z0-9_-]+)", out)
    if not m:
        raise RuntimeError("YouTube didn't make the playlist (one of the videos may be private or removed)")
    return m[1]


# ---------------------------------------------------------------- adb

def run(args, timeout=15, who=TV_NAME):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{who} didn't answer in {timeout}s") from None
    return r.returncode, r.stdout, r.stderr


def shell(serial, command, timeout=15):
    return run([ADB, "-s", serial, "shell", command], timeout)


def ready_serials():
    _, out, _ = run([ADB, "devices"], 10)
    return {line.split("\t")[0] for line in out.splitlines()[1:] if line.endswith("\tdevice")}


def pick_serial():
    ready = ready_serials()
    if not SERIALS:
        if len(ready) == 1:
            return next(iter(ready))
        if not ready:
            raise Conflict(f"{TV_NAME} isn't reachable over ADB (no device is ready in `adb devices`)")
        raise Conflict(f"adb sees several devices ({', '.join(sorted(ready))}): set TV_ADB_SERIALS")
    for s in SERIALS:
        if s in ready:
            return s
    for s in SERIALS:  # USB gone: try the network one
        if ":" in s:
            run([ADB, "connect", s], 8)
    ready = ready_serials()
    for s in SERIALS:
        if s in ready:
            return s
    raise Conflict(f"{TV_NAME} isn't reachable over ADB")


def screen_state(serial):
    _, out, _ = shell(serial, "dumpsys power | grep -m1 mWakefulness=; dumpsys activity activities | grep -m1 topResumedActivity", 10)
    wake = (re.search(r"mWakefulness=(\w+)", out) or [None, "unknown"])[1]
    top = (re.search(r"ActivityRecord\{\S+ u\d+ (\S+)", out) or [None, ""])[1]
    return {
        "wakefulness": wake,
        "top": top,
        "dreaming": wake != "Awake" or "DreamActivity" in top,
        "youtube": top.startswith(YT_PACKAGE + "/"),
    }


STATE_NAMES = {"0": "none", "1": "stopped", "2": "paused", "3": "playing", "6": "buffering", "7": "error", "8": "connecting"}


def youtube_media(serial, keep_updated=False):
    """Play state, position and title from the YouTube app's media session."""
    _, out, _ = shell(serial, "dumpsys media_session", 10)
    found = []
    # Each session starts with a header line indented 4 spaces; its fields are indented more.
    for block in re.split(r"\n(?=    \S)", out):
        if not re.search(rf"\bpackage={re.escape(YT_PACKAGE)}\s", block + "\n"):
            continue
        state = re.search(r"state=PlaybackState \{state=(?:\w+\()?(\d+)\)?, position=(-?\d+)", block)
        updated = re.search(r"updated=(\d+)", block)
        if not state:
            continue
        desc = re.search(r"description=([^\n]*)", block)
        title = desc[1].split(", ")[0].strip() if desc else ""
        found.append({
            "active": "active=true" in block,
            "state": STATE_NAMES.get(state[1], state[1]),
            "position": max(0, int(state[2]) // 1000),
            "title": None if title in ("", "null") else title,
            "updated": int(updated[1]) if updated else 0,
        })
    if not found:
        return {"state": "unknown", "position": None, "title": None}
    best = sorted(found, key=lambda s: (not s["active"], s["state"] not in ("playing", "paused", "buffering")))[0]
    best.pop("active")
    if not keep_updated:
        best.pop("updated")
    return best


def wake_and_settle(serial):
    """Google TV opens Home while the screensaver fades; an app started before
    that ends up underneath it (sound, no picture). Wait it out."""
    state = screen_state(serial)
    if not state["dreaming"]:
        return False
    shell(serial, "input keyevent KEYCODE_WAKEUP", 8)
    for _ in range(20):
        time.sleep(0.5)
        state = screen_state(serial)
        if not state["dreaming"]:
            break
    time.sleep(1.5)
    return True


def ensure_in_front(serial, woke):
    relaunches = 0
    for wait in ((1.5, 1.5, 2.0, 2.5) if woke else (1.5,)):
        time.sleep(wait)
        state = screen_state(serial)
        if state["youtube"]:
            continue
        if relaunches >= 2:
            return False
        relaunches += 1
        log(f"youtube covered by {state['top'] or 'something'}, bringing it back")
        shell(serial, f"am start -n {YT_ACTIVITY}", 15)  # no link: comes to the front, no reload
    return screen_state(serial)["youtube"]


def device_uptime_ms(serial):
    _, out, _ = shell(serial, "cat /proc/uptime", 8)
    try:
        return int(float(out.split()[0]) * 1000)
    except (IndexError, ValueError):
        return 0


def wait_for_playback(serial, since_ms, seconds):
    """True once YouTube reports a playback state newer than since_ms."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        media = youtube_media(serial, keep_updated=True)
        if media["state"] in PLAYBACK_STATES and media.get("updated", 0) >= since_ms:
            return True
        time.sleep(1)
    return False


def profile_picker_showing(serial):
    try:
        shot = subprocess.run([ADB, "-s", serial, "exec-out", "screencap", "-p"], capture_output=True, timeout=10).stdout
        if not shot:
            return False
        text = subprocess.run(["tesseract", "stdin", "stdout"], input=shot, capture_output=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    text = text.decode(errors="ignore").lower()
    return "watch as guest" in text or ("add account" in text and "kids" in text)


def choose_first_profile(serial):
    for _ in range(4):
        shell(serial, "input keyevent KEYCODE_DPAD_LEFT", 8)
        time.sleep(0.3)
    shell(serial, "input keyevent KEYCODE_DPAD_CENTER", 8)


def launch(serial, link):
    code, out, err = shell(serial, f"am start -a android.intent.action.VIEW -n {YT_ACTIVITY} -d {shlex.quote(link)}", 20)
    text = f"{out}\n{err}"
    if code != 0 or re.search(r"Error:|Exception", text) or not re.search(r"Starting: Intent|delivered to currently running", text, re.I):
        raise RuntimeError(text.strip() or "The TV's YouTube app didn't open")


def open_on_tv(link):
    """Wakes the TV, opens the link in YouTube, gets past "Who's watching?"."""
    serial = pick_serial()
    woke = wake_and_settle(serial)
    since = device_uptime_ms(serial)
    launch(serial, link)
    in_front = ensure_in_front(serial, woke)
    picked = False
    if in_front and not wait_for_playback(serial, since, 6) and profile_picker_showing(serial):
        log("YouTube asked who's watching; choosing the first profile")
        choose_first_profile(serial)
        picked = True
        if not wait_for_playback(serial, since, 8):
            launch(serial, link)  # the app dropped the link while asking
            wait_for_playback(serial, since, 8)
    return {"woke": woke, "inFront": in_front, "pickedProfile": picked}


# ---------------------------------------------------------------- media helper

class TvHelper:
    """Keeps tv-helper/MediaCtl running on the TV in serve mode: one JSON line
    per command, without app_process's ~2 s start-up each time."""

    def __init__(self):
        self.proc = None
        self.serial = None
        self.lines = None
        self.lock = threading.Lock()

    def close(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                pass
        self.proc = None

    def _start(self, serial):
        self.close()
        _, out, _ = shell(serial, f"ls {HELPER_DEX_TV}", 8)
        if HELPER_DEX_TV not in out:
            if not os.path.exists(HELPER_DEX):
                raise RuntimeError("tv-helper/mediactl.dex is missing on the box (run tv-helper/build.sh)")
            run([ADB, "-s", serial, "push", HELPER_DEX, HELPER_DEX_TV], 20)
        self.proc = subprocess.Popen(
            [ADB, "-s", serial, "shell", f"CLASSPATH={HELPER_DEX_TV} app_process /system/bin MediaCtl serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.serial = serial
        self.lines = queue_mod.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.lines), daemon=True).start()

    @staticmethod
    def _read(proc, lines):
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    def request(self, serial, command, timeout=8):
        with self.lock:
            for _ in range(2):
                if self.proc is None or self.proc.poll() is not None or self.serial != serial:
                    self._start(serial)
                while not self.lines.empty():
                    self.lines.get_nowait()
                try:
                    self.proc.stdin.write(command + "\n")
                    self.proc.stdin.flush()
                    line = self.lines.get(timeout=timeout)
                except (OSError, ValueError, queue_mod.Empty):
                    line = None
                if line:
                    try:
                        return json.loads(line)
                    except ValueError:
                        pass
                self.close()  # a late answer must never pair with the next command
        raise RuntimeError("The TV's media helper isn't answering")


helper = TvHelper()


def media_now(serial):
    """State, exact position and duration of the YouTube session, or None."""
    try:
        r = helper.request(serial, "status")
    except RuntimeError as e:
        log(f"helper: {e}")
        return None
    if not r.get("ok"):
        return None
    meta = r.get("meta") or {}
    duration = r.get("durationMs") or 0
    return {
        "state": STATE_NAMES.get(str(r.get("state")), str(r.get("state"))),
        "position": round((r.get("positionMs") or 0) / 1000, 1),
        "duration": round(duration / 1000, 1) if duration > 0 else None,
        "title": meta.get("TITLE") or None,
        "channel": meta.get("ARTIST") or None,
    }


def seek_to(serial, seconds):
    r = helper.request(serial, f"seek {int(max(0, seconds) * 1000)}")
    if not r.get("ok"):
        raise RuntimeError(r.get("error") or "The TV didn't take the seek")


# ---------------------------------------------------------------- playlist (queue)

queue_lock = threading.Lock()


def load_queue():
    try:
        with open(QUEUE_FILE) as f:
            q = json.load(f)
        if isinstance(q, dict) and isinstance(q.get("items"), list):
            return q
    except (OSError, ValueError):
        pass
    return {"listId": None, "items": []}


def save_queue(q):
    q["updated"] = int(time.time())
    tmp = QUEUE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(q, f, ensure_ascii=False, indent=1)
    os.replace(tmp, QUEUE_FILE)


def oembed(vid):
    _, out, _ = run(["curl", "-4", "-s", "--max-time", "8",
                     f"https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v={vid}"], 12, "YouTube")
    try:
        d = json.loads(out)
        return {"id": vid, "title": d.get("title"), "channel": d.get("author_name")}
    except ValueError:
        return {"id": vid, "title": None, "channel": None}


def describe(ids, known):
    """Queue items for ids, reusing titles we already have."""
    missing = [i for i in ids if not (known.get(i) or {}).get("title")]
    fetched = {}
    if missing:
        with ThreadPoolExecutor(8) as pool:
            fetched = dict(zip(missing, pool.map(oembed, missing)))
    return [known[i] if (known.get(i) or {}).get("title") else fetched[i] for i in ids]


def norm(title):
    return re.sub(r"\s+", " ", title or "").strip().casefold()


def queue_index(q, title):
    key = norm(title)
    if not key:
        return None
    for i, item in enumerate(q["items"]):
        if norm(item.get("title")) == key:
            return i
    return None


def reload_at(serial, link, now):
    """Opens link and puts the video back where it was (and paused if it was)."""
    since = device_uptime_ms(serial)
    launch(serial, link)
    if wait_for_playback(serial, since, 10) and now:
        if (now.get("position") or 0) > 3:
            seek_to(serial, now["position"])
        if now.get("state") == "paused":
            helper.request(serial, "pause")


def set_queue(ids, start_index=None, skipped=0, total=None):
    """Saves ids as the playlist (a new YouTube list). With start_index, plays
    from that item. Otherwise, if the TV is playing an item of the old list that
    is still in it, reloads it at the same spot so the new order takes effect;
    if that item was removed, plays what took its place. Else the TV is left alone."""
    ids = ids[:MAX_PLAYLIST]
    with queue_lock:
        old = load_queue()
        items = describe(ids, {it["id"]: it for it in old["items"]})
        list_id = make_playlist(ids) if len(ids) > 1 else None
        save_queue({"listId": list_id, "items": items})
    result = {"ok": True, "count": len(ids), "total": total or len(ids), "skipped": skipped, "listId": list_id,
              "videoIds": ids, "items": items, "tv": TV_NAME}
    if DRY_RUN:
        log(f"dry run: playlist saved ({len(ids)} videos, list {list_id}){' and played' if start_index is not None else ''}")
        return {**result, "dryRun": True, "action": "play" if start_index is not None else "saved"}
    with tv_lock:
        if start_index is not None:
            opened = open_on_tv(deep_link(ids[start_index], list_id, None))
            return {**result, **opened, "action": "play", "current": start_index}
        serial = pick_serial()
        if not screen_state(serial)["youtube"]:
            return {**result, "action": "saved"}
        now = media_now(serial)
        playing = queue_index(old, now and now["title"])
        if playing is None:
            return {**result, "action": "saved"}
        playing_id = old["items"][playing]["id"]
        if playing_id in ids:
            reload_at(serial, deep_link(playing_id, list_id, None), now)
            return {**result, "action": "reloaded", "current": ids.index(playing_id)}
        index = min(playing, len(ids) - 1)
        opened = open_on_tv(deep_link(ids[index], list_id, None))
        return {**result, **opened, "action": "play", "current": index}


# ---------------------------------------------------------------- actions

def cast(body):
    vid, list_id, link_start = parse_youtube(body.get("url"))
    start = body.get("start")
    if isinstance(start, (int, float)) and start >= 0:
        start = int(start)
    else:
        start = link_start
    if start is not None and start < 3:
        start = None
    link = deep_link(vid, list_id, start)
    if DRY_RUN:
        log(f"dry run: would open {link}")
        return {"ok": True, "dryRun": True, "link": link, "videoId": vid, "start": start, "tv": TV_NAME}
    with tv_lock:
        opened = open_on_tv(link)
    log(f"cast {link} {opened}")
    return {"ok": True, "link": link, "videoId": vid, "start": start, **opened, "tv": TV_NAME}


def playlist(body):
    """Pasted text -> playlist. mode "replace" (default) plays it now;
    "add" appends the new videos to the current playlist."""
    text = body.get("text")
    if text is None and isinstance(body.get("urls"), list):
        text = "\n".join(str(u) for u in body["urls"])
    ids, skipped = extract_videos(str(text or ""))
    if not ids:
        raise UserError("No YouTube video links found")
    if body.get("mode") == "add":
        existing = [it["id"] for it in load_queue()["items"]]
        new = [i for i in ids if i not in existing]
        if not new:
            raise UserError("Those videos are already in the playlist")
        combined = existing + new
        result = set_queue(combined, skipped=skipped, total=len(combined))
        result["added"] = len([i for i in new if i in result["videoIds"]])
        log(f"playlist +{result['added']} -> {result['count']} videos ({result['action']})")
        return result
    result = set_queue(ids, start_index=0, skipped=skipped, total=len(ids))
    log(f"playlist {len(result['videoIds'])} videos, {skipped} skipped, list {result['listId']}")
    return result


def get_queue():
    q = load_queue()
    current = None
    if q["items"]:
        if DRY_RUN:
            current = 0
        else:
            try:
                serial = pick_serial()
                if screen_state(serial)["youtube"]:
                    now = media_now(serial)
                    current = queue_index(q, now and now["title"])
            except Conflict:
                pass
    return {"ok": True, "listId": q.get("listId"), "items": q["items"], "current": current, "tv": TV_NAME}


def queue_play(body):
    q = load_queue()
    try:
        index = int(body.get("index"))
    except (TypeError, ValueError):
        raise UserError("Say which video to play") from None
    if not 0 <= index < len(q["items"]):
        raise UserError("That video isn't in the playlist")
    link = deep_link(q["items"][index]["id"], q.get("listId"), None)
    if DRY_RUN:
        log(f"dry run: would play item {index}: {link}")
        return {"ok": True, "dryRun": True, "index": index, "link": link, "tv": TV_NAME}
    with tv_lock:
        opened = open_on_tv(link)
    log(f"queue play {index} {link}")
    return {"ok": True, "index": index, "link": link, **opened, "tv": TV_NAME}


def queue_apply(body):
    ids = body.get("ids")
    if not isinstance(ids, list) or not all(isinstance(i, str) and VIDEO_ID.match(i) for i in ids):
        raise UserError("Send the playlist as a list of video ids")
    ids = list(dict.fromkeys(ids))
    if not ids:
        return queue_clear({})
    result = set_queue(ids)
    log(f"queue apply {len(ids)} videos ({result['action']})")
    return result


def queue_clear(_body):
    with queue_lock:
        save_queue({"listId": None, "items": []})
    log("queue cleared")
    return {"ok": True, "count": 0, "items": [], "action": "cleared", "tv": TV_NAME}


def control(body):
    action = str(body.get("action") or "")
    if action not in KEYS and action != "seek":
        raise UserError(f"Unknown action: {action or '(none)'}")
    target = None
    if action == "seek":
        try:
            target = ("position", float(body["position"])) if "position" in body else ("delta", float(body["delta"]))
        except (KeyError, TypeError, ValueError):
            raise UserError("Seek needs a position or a delta in seconds") from None
    if DRY_RUN:
        log(f"dry run: control {action} {target or ''}")
        return {"ok": True, "dryRun": True, "action": action, "status": status()}
    with tv_lock:
        serial = pick_serial()
        if action not in ANYTIME and not screen_state(serial)["youtube"]:
            raise Conflict("YouTube isn't on the TV right now")
        if action == "seek":
            now = media_now(serial)
            if now is None:
                raise Conflict("Can't tell where the video is right now")
            seconds = target[1] if target[0] == "position" else now["position"] + target[1]
            if now.get("duration"):
                seconds = min(seconds, now["duration"] - 1)
            seek_to(serial, max(0, seconds))
        else:
            for key in KEYS[action]:
                shell(serial, f"input keyevent {key}", 8)
            time.sleep(0.4)
    log(f"control {action} {target or ''}")
    return {"ok": True, "action": action, "status": status()}


def status():
    if DRY_RUN:
        q = load_queue()
        first = q["items"][0] if q["items"] else {}
        return {"ok": True, "dryRun": True, "tv": TV_NAME, "screen": "youtube",
                "youtube": {"state": "playing", "position": 95.0, "duration": 2015.0,
                            "title": first.get("title") or "Dry run", "channel": first.get("channel") or "Dry run"},
                "queue": {"current": 0 if q["items"] else None, "count": len(q["items"])}}
    serial = pick_serial()
    state = screen_state(serial)
    if state["youtube"]:
        screen = "youtube"
    elif state["dreaming"]:
        screen = "off" if state["wakefulness"] == "Asleep" else "screensaver"
    elif "launcher" in state["top"].split("/")[0]:
        screen = "home"
    else:
        screen = state["top"].split("/")[0] or "unknown"
    result = {"ok": True, "tv": TV_NAME, "screen": screen}
    if state["youtube"]:
        media = media_now(serial) or youtube_media(serial)
        q = load_queue()
        result["youtube"] = media
        result["queue"] = {"current": queue_index(q, media.get("title")), "count": len(q["items"])}
    return result


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    server_version = "youtube-tv-bridge/1"

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_call(self, fn, *args):
        try:
            self.reply(200, fn(*args))
        except UserError as e:
            self.reply(400, {"ok": False, "error": str(e)})
        except Conflict as e:
            self.reply(409, {"ok": False, "error": str(e)})
        except Exception as e:  # noqa: BLE001 - reported to the caller
            log(f"error in {self.path}: {e}")
            self.reply(502, {"ok": False, "error": str(e)})

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self.reply(200, {"ok": True, "tv": TV_NAME, "dryRun": DRY_RUN})
        if path == "/status":
            return self.handle_call(status)
        if path == "/queue":
            return self.handle_call(get_queue)
        self.reply(404, {"ok": False, "error": "Not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        handlers = {"/cast": cast, "/playlist": playlist, "/control": control,
                    "/queue/play": queue_play, "/queue/apply": queue_apply, "/queue/clear": queue_clear}
        if path not in handlers:
            return self.reply(404, {"ok": False, "error": "Not found"})
        if not self.headers.get("X-Cast-Client"):
            return self.reply(403, {"ok": False, "error": "Missing X-Cast-Client header"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > 262144:
            return self.reply(413, {"ok": False, "error": "Body too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.reply(400, {"ok": False, "error": "Send a JSON object"})
        self.handle_call(handlers[path], body)


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log(f"youtube-tv-bridge on {HOST}:{PORT} -> {TV_NAME} via {', '.join(SERIALS) or 'the only ADB device'}{' (DRY RUN)' if DRY_RUN else ''}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
