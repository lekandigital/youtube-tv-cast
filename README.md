# Cast YouTube to TV

A Chrome extension that plays YouTube on an Android TV (a Chromecast with Google TV, say) when Chrome's own Cast button can't find the TV. A small service on another computer, "the box", opens each video in the TV's own YouTube app over ADB.

The extension can:
- play the video you're watching, from where you are
- turn a pasted list of links into a playlist
- show a scrubber and playback controls
- show the playlist, where you can skip to any video, reorder or remove

![The popup in light and dark: the Up next list, the This video tab, and a list with unsaved changes](screenshots/popup-v1.2-light-dark.png)

## Why Chrome's Cast button can come up empty

Chrome finds cast devices with mDNS, and mDNS doesn't cross from one subnet to another. If your computer is on a different network from the TV, the Cast menu stays empty, even though ordinary traffic between them still works. That happens, for example, when the computer is on a hotspot shared by a machine that is also on the home network.

On macOS, Chrome also needs **Local Network** access (System Settings → Privacy & Security → Local Network). Each Chrome channel, such as Canary, has its own switch there.

This project sidesteps both: the extension talks to the box over plain HTTP, and the box drives the TV over ADB.

## How it works

```
Chrome extension ──HTTP──▶ box :8016 (youtube-tv-bridge) ──ADB──▶ TV's YouTube app
```

The bridge does four things:
1. It wakes the TV from the screensaver.
2. It opens the video in the TV's YouTube app with an explicit intent.
3. It checks that the app ended up in front.
4. If the app opens on "Who's watching?", it picks the first profile.

For position, duration and seeking, a small helper runs on the TV and reads Android's media session (see [The TV helper](#the-tv-helper)).

## What you need

- **A TV running Android TV / Google TV** with the YouTube app and ADB debugging on. Tested on a Chromecast with Google TV (Android 14, YouTube app 8.03).
- **The box:** a Linux computer that stays on, with `adb` connected to the TV (USB or network ADB), Python 3 (standard library only; tested on 3.10), and systemd.
  - Optional: `tesseract`, for the "Who's watching?" picker.
  - Optional: JDK 17 and the Android SDK (platform 34, build-tools 34.0.0), to build the TV helper.
- **Chrome** (or another Chromium browser) on the computer you watch from.

## Set up the box

1. Copy `box/bridge.env.example` to `box/bridge.env` and fill in the TV's ADB serials (`adb devices` on the box lists them) and the TV's name. You can leave the serials out if the TV is the only device adb sees. `bridge.env` is kept out of git.
2. Install the service from your computer: `BOX=you@your-box box/install.sh`. It runs the tests, copies `server.py`, `bridge.env` and the systemd unit to `~/youtube-tv-bridge/` on the box, and starts the service on port 8016. It needs passwordless `sudo` for `systemctl` on the box. `BOX` defaults to an ssh host called `box`.
3. Build the TV helper, for the scrubber and exact position: `BOX=you@your-box tv-helper/build.sh`. Without it, casting and the buttons still work, but there's no duration and no seeking.

## Install the extension

1. Open `chrome://extensions` and turn on **Developer mode** (top right).
2. Click **Load unpacked** and choose the `extension` folder.
3. Pin **Cast YouTube to TV** from the puzzle-piece menu.
4. Open the popup, click the gear, enter your box's address (for example `http://192.168.1.20:8016`) and click **Save**. Chrome asks once for permission to reach that address.

To change the default address instead, edit `DEFAULT_SERVER` in `extension/shared.js` and add the address to `host_permissions` in `extension/manifest.json`. Then click the reload arrow on the extension's card in `chrome://extensions`.

## Use it

The popup has two parts: what the TV is playing now, with its controls, and three tabs underneath (**Up next**, **This video**, **Add links**).

### Controls

- **Scrubber:** drag it to jump anywhere in the video. The times next to it update while the video plays.
- **⏮ / ⏭:** previous and next video in the playlist.
- **↺ 10 / 10 ↻:** back or forward 10 seconds.
- **Play/Pause**, **Stop** (pauses and goes to the TV's Home screen).
- **Volume down, mute, volume up.** These work whatever the TV is showing.
- **Power:** turns the TV off. Click it twice, so a stray click can't do it.

The playback controls only act while YouTube is on the TV, so they can't pause or stop another app's video.

### Up next

The playlist you last sent to the TV, with thumbnails. The video playing now is marked **NOW**.

- **Click a video** to play the list from there.
- **Reorder:** drag a row by its handle, or focus a row and press <kbd>⌥ Option</kbd> + <kbd>↑</kbd>/<kbd>↓</kbd>.
- **Remove:** the **×** on a row, or <kbd>Delete</kbd>.
- Changes wait until you click **Apply**; **Undo** puts the list back. When you apply, the TV reloads the same video at the same point, so playback pauses for a few seconds while the new order takes effect. If you removed the video that's playing, the TV moves on to the next one.
- **Clear list** forgets the list (click twice). It doesn't stop the TV.
- Keyboard: <kbd>↑</kbd>/<kbd>↓</kbd> move between rows, <kbd>Enter</kbd> plays the focused row.

### Sending videos

- **This video:** on a YouTube video page, **Play on TV**. By default it starts where you are and pauses the video in Chrome.
- **Add links:** paste anything with YouTube links in it: one link per line, a message, notes.
  - **Paste** reads the clipboard.
  - The links play in order, repeats are dropped, and other links are skipped. Up to 50 videos.
  - **Play N videos on TV** replaces the list.
  - **Add N videos to Up next** adds them to the end. The video that's playing keeps its place: the TV reloads it at the same point (a few seconds) so the longer list takes effect.
- **Shortcut:** <kbd>⌥ Option</kbd><kbd>⇧ Shift</kbd><kbd>Y</kbd> casts the current video without opening the popup. The badge shows `✓` or `!`.
- **Right-click:**
  - on a YouTube link → **Play link on TV**
  - on a video page → **Play this video on TV**
  - on selected text with YouTube links in it → **Play links in selection on TV**

![Add links with a pasted list, and the gear's settings panel, in light and dark](screenshots/popup-list-light-dark.png)

Playlists use YouTube's own temporary playlists (`watch_videos?video_ids=…` → `list=TL…`). The TV's YouTube app plays them by itself, and the remote's skip buttons work too.

The gear at the top right holds the box address and these tips. It opens by itself when the box can't be reached.

## Quirks this works around

- **Start time:** the TV app (version 8.03) honours `t=` only on `youtu.be/<id>?t=<seconds>` links. On `watch?v=` links it ignores `t=` and resumes from your watch history. The bridge always sends the `youtu.be` form.
- **Opening the app:** a plain VIEW intent opens a chooser, so the bridge names the YouTube app's `ShellActivity` explicitly.
- **"Who's watching?":** after the app has been idle, it can open on a profile picker that blocks the link. The picker isn't visible to uiautomator, `dumpsys` or logcat. The bridge recognises it from a screenshot with tesseract, but only when no playback has started 6 s after the link. It then chooses the leftmost profile. The link carries on once a profile is chosen.
- **Which video is playing:** the TV's media session has a title but no video ID, so the bridge works out which list item is playing by matching the title against the titles YouTube's oEmbed gives.

## The bridge

- Code: `box/server.py`, standard library only. On the box it lives in `~/youtube-tv-bridge/` and runs as `youtube-tv-bridge.service`.
- Settings (environment, or `bridge.env`):

  | Variable | Default | Meaning |
  |---|---|---|
  | `PORT` | `8016` | HTTP port |
  | `HOST` | `0.0.0.0` | address to listen on |
  | `TV_ADB_SERIALS` | none | the TV's serials in order of preference; a `host:port` one is `adb connect`ed when needed. Unset: the only device adb sees |
  | `TV_NAME` | `TV` | the name the popup shows |
  | `ADB` | `adb` | path to adb |
  | `DRY_RUN` | unset | `1`: log what it would do instead of touching the TV |

- API. POSTs need an `X-Cast-Client` header (any value). A web page can't send that header to another address without a CORS preflight, and the server never approves one.
  - `GET /health`
  - `GET /status`: the state, position, duration, title and channel, and where the video is in the list.
  - `POST /cast {url, start?}`
  - `POST /playlist {text, mode: replace|add}`
  - `POST /control {action}`. The actions:
    - `playpause`, `play`, `pause`, `next`, `previous`, `stop`
    - `seek`, with `position` or `delta` in seconds
    - `volume_up`, `volume_down`, `mute`, `tv_off`
  - `GET /queue`, `POST /queue/play {index}`, `POST /queue/apply {ids}`, `POST /queue/clear`. The list is kept in `queue.json` next to `server.py`.
- Logs: `journalctl -u youtube-tv-bridge -n 50` on the box.
- Dry run (no TV): `DRY_RUN=1 PORT=8017 HOST=127.0.0.1 python3 box/server.py`.

### The TV helper

`tv-helper/MediaCtl.java` runs on the TV through `app_process` as the ADB shell user. It reads Android's media sessions (state, position, duration, title) and seeks, through the hidden `ISessionManager` / `ISessionController` interfaces. The bridge keeps one copy running in `serve` mode, so a status check takes about 0.3 s instead of about 2 s. `tv-helper/build.sh` builds it on the box and pushes `mediactl.dex` to `/data/local/tmp/` on the TV. The bridge pushes it again if the TV loses it. Without the helper, status falls back to `dumpsys media_session`.

## Tests

- Bridge: `python3 box/test_server.py`. It covers link parsing, the playlist list and seek validation, with YouTube faked.
- Popup: `box/extension_v12_test_on_box.py` runs Chromium headless with the extension loaded (Python Playwright) against a dry-run bridge with its own list file. It covers the scrubber, every button, reordering, Undo/Apply, adding and clearing. To run it, copy `extension/` to `~/youtube-tv-bridge/ext-test/extension/` on the box and the script next to it, then run the script there. It needs `server.py` in `~/youtube-tv-bridge/`.
