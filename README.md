# Floating Media Wallpaper

Turns your folders of photos, GIFs and videos into a living desktop
background that sits **behind your desktop icons** like a real wallpaper.
Made with memories in mind: polaroids that fade in and out, framed pictures,
timed photo slideshows and more. Files float on three depth layers (small,
slow and dim at the back, large, fast and opaque up front), and nothing
repeats on screen while it's showing.

## What it can do

Click the tray icon to open Settings. Everything applies live and saves itself.

- **Looks:** one-click starting points: Memories, Photo slideshow, Gallery wall,
  Scrapbook, Bouncing, Classic drift, Deep space and Music.
- **Media:** several folders, each with or without its subfolders.
- **Floating:** drift, bounce off the edges, appear and fade away, float with a
  gentle wander, fall like snow, rise like bubbles, or a mix. Time on screen and
  fade time are adjustable.
- **Frames:** thin border, gallery mat, polaroid, film strip, wooden frame, gold
  frame or scrapbook tape, with a colour, thickness, caption (date, file name or
  folder), random tilt and soft shadow. Tilt applies to still photos only.
- **Background:** endless scroll, or still images on a timer with crossfade,
  slide, zoom, cut or random transitions. Fill the screen, or show the whole photo
  over a blurred copy of itself. Blur from none to heavy, shuffled or in name
  order, and an optional slow Ken Burns zoom.
- **Space:** new Webb, Hubble and other telescope images, downloaded as they're
  released and explored with a slow zoom. See "Space telescopes" below.
- **Visualizer:** bars, mirrored bars, wave, circle or ring. Drag it anywhere, and
  set its size, bar count, colours (one, gradient or rainbow), opacity, smoothing
  and glow. It always stays clear of the taskbar.
- **Performance:** a limit for everything costly. See "Performance notes".
- **General:** Start with Windows, stay on top, and the status of the desktop attach.

Right-click the tray icon for Pause, Next background image and Exit.

## 1. Install (Windows, one time)

Requires **Python 3.13 or 3.12** (not 3.14 — some dependencies don't
have Windows wheels for it yet). If you have multiple Python versions
installed, use the `py -3.13` (or `py -3.12`) launcher as shown below;
otherwise just use `python`/`pip` normally.

```
py -3.13 -m pip install -r requirements.txt
```

`psutil` (CPU/battery limiting) and `soundcard` (audio visualizer) are
in there but genuinely optional — if either fails to install for some
reason, the app still runs fine, just with that one feature disabled
and a note printed explaining why.

## 2. Run

```
py -3.13 main.py
```

First run asks you to pick a folder — point it at the folder with your
images/GIFs/videos. It remembers the choice in `config.txt` next to
the script.

Supported files: `.png .jpg .jpeg .bmp .gif .webp` for images/GIFs,
and `.mp4 .mov .avi .mkv .webm .wmv` for video (silent — see note below).

A tray icon appears (bottom-right, may be under the "^" overflow arrow).
Click it for Settings. The items below describe the settings, which you can also
reach by hand through `config.txt`. In that file, `folder` takes several folders
separated by `|`, and one ending in `/**` includes its subfolders:
`C:/Photos/** | D:/Trips`.

The right-click menu has:

- **Settings...** — a full settings window with sliders/checkboxes for
  everything below, opened from the tray (not embedded in the tray menu
  itself — that combination previously destabilized the wallpaper window)
- **Reload from config.txt** — re-reads your settings and applies them live
- **Open config.txt** — opens it in your default text editor
- **Retry attach behind icons** — re-runs the attach without restarting
- **Exit**

All the actual settings live in `config.txt` (created next to `main.py`
on first run), with a comment above each one explaining it — or use the
tray's **Settings...** window instead of hand-editing:

```
folder                    # your media folder
wallpaper_attach_mode     # "auto" (default) or "top" to always stay on top
enable_images             # floating static images/GIFs — on by default
enable_background         # full-screen scrolling background — off by default
enable_videos             # floating videos (silent) — off by default
enable_audio_visualizer   # spectrum bars from system audio — off by default
audio_visualizer_size     # size as a percent of default (100 = normal)
item_count                # how many floating items on screen at once
scale_multiplier          # 1.0 = normal size, 0.5 = half, 2.0 = double
speed_multiplier          # 1.0 = normal speed, 0.5 = half, 2.0 = double
corner_radius             # rounded corners on floating items, in px (0 = square)
transparency_variation    # 0-100%, random per-item transparency — off by default
volume                    # currently unused (video is silent — see below)
fps                       # animation frame rate
background_blur           # blur strength for the scrolling background
background_scroll_speed   # px/second the background scrolls left-to-right
item_half_life_minutes    # median item lifetime before auto-refresh — 0 = off
cpu_limit_percent         # auto-lower fps above this CPU % — 0 = off
battery_saver_enabled     # auto-limit on battery power — on by default
battery_saver_fps         # fps cap while battery saver is active
battery_saver_item_count  # item-count cap while battery saver is active
pause_when_covered        # stop animating while windows hide the desktop — on by default
max_videos                # most videos playing at once — 0 = no limit
max_gifs                  # most animated GIFs playing at once — 0 = no limit
video_fps                 # frame rate cap for floating videos
background_fps            # how often the scrolling background moves
audio_visualizer_fps      # how often the audio visualizer redraws
```

Edit the file, then use "Reload from config.txt" in the tray menu — no
restart needed. Or just use **Settings...**, which applies changes live
and saves them to `config.txt` as you go (dragged sliders apply when you
release them, not on every intermediate value). The Status line near the
top of Settings shows whether the wallpaper is attached behind the icons.

### Turning pieces on one at a time

Out of the box, only floating images/GIFs are on (`enable_images = true`).
The scrolling background, videos, and audio visualizer are all off — this
is the stable baseline that's worked reliably. Turn each on separately
when you're ready:

1. Confirm floating images look right on their own first.
2. Turn on the scrolling background, confirm it.
3. Turn on videos last — this is the most experimental piece (see below).
4. Turn on the audio visualizer whenever — it's independent of the others.

The background is a continuous **left-to-right scrolling conveyor**:
one blurred, full-screen image scrolls across, and the next one is
already queued right behind it, so it's never empty and never jumps.
The blur is a real frosted-glass Gaussian blur, baked once on a
background thread whenever a new image is picked, not a cheap "shrink
and re-enlarge" trick, so it stays smooth instead of looking like a
low-resolution image. The next panel is prepared ahead of time, so
swapping it in never stalls the animation.

Floating items spawn just outside a random screen edge, travel in one
general direction across the screen, and despawn once they've fully
exited the far side — never bouncing around indefinitely. When one
despawns, it's replaced by a fresh item spawning off-screen the same
way. **No two items on screen show the same file at once** — each
file is only picked once it's free (i.e. once whatever was showing it
has despawned); if you have fewer unique files than your configured
item count, duplicates appear only because there aren't enough unique
files to avoid it (you'll see a note in the console when that happens).
Items also spawn with basic spacing (they retry a few random spots
along the edge if they'd land too close to something already placed).

If `transparency_variation` is above 0, some items randomly get more
transparent than others (up to that percent). This is purely visual —
more-transparent items are drawn in front of more-opaque ones, so if
two happen to cross paths, both stay visible instead of the opaque one
fully covering the transparent one. There's no collision detection
involved; it's just a draw-order rule.

### Video playback (silent, by design)

If `enable_videos` is on and your folder has any videos, at least one
is always kept on screen, and at most `max_videos` play at once. Each
video decodes on its own background thread, so a heavy file can't stall
the animation. Video decoding uses **OpenCV** (`opencv-python-headless`,
which bundles its own ffmpeg), not Windows' DirectShow/Media
Foundation stack — so no codec packs are needed for any format, and
you do NOT need LAV Filters or K-Lite for this app.

Video plays **without audio**. An earlier version used an
audio-capable player, but it could hard-crash the entire app (a
native access violation, not something Python can catch) on certain
files whose color-range metadata was tagged in unusual ways — common
in videos saved from Reddit/other web sources. OpenCV's video
decoding is far more battle-tested for exactly this "read arbitrary
files frame-by-frame" use case, at the cost of audio support.

If a video still fails to load, or never produces a frame within 5
seconds, it's automatically swapped for a random static image from
the same folder instead of leaving a blank/invisible spot — check the
console for a `[video] ...` message explaining what happened.

### Space telescopes

Pick the **Deep space** look, or turn it on from the Space page in Settings. It
doesn't need a media folder. The app checks the public image feeds of
[ESA/Webb](https://esawebb.org) and [ESA/Hubble](https://esahubble.org) every few
hours (`space_check_hours`) and shows anything new first. The camera wanders over each
image, zooming in, floating, zooming out and floating on, with a slow spin. On a timer,
it fades to the next image while still zooming.

These aren't live video: telescopes don't broadcast one. They're the finished images,
shown soon after the observatories publish them, usually a few a month.

- **Telescopes:** switch on or off James Webb (`space_webb`), Hubble (`space_hubble`),
  other space telescopes such as Euclid, Chandra and Spitzer (`space_other`), and
  NOIRLab's telescopes on the ground (`space_ground`, off by default). An image made by
  several space telescopes needs all of them on.
- **Old or new:** `space_show_older = true` shows new images first, then the whole
  archive. With it off you only see images from the last `space_recent_days` days, or
  the latest five if nothing is that new, and older saved images are deleted.
- **Never pixelated:** the closest zoom shows one image pixel on each physical pixel of
  your screen, whatever its DPI or Windows scaling. `space_closest_zoom` can keep it
  further out. Images too small to fill your screen are skipped.
- **Camera:** time per image (`space_image_seconds`), `space_speed`, `space_float_seconds`
  and `space_spin` (degrees per minute, 0 = none).
- **Saving power:** `space_motion = still` holds each image still, which costs almost
  nothing. On battery it does that by itself and stops downloading: `space_battery` is
  `still`, `same` or `off`. Moving images are drawn on the graphics chip (`space_gpu`),
  or by the processor if there's no suitable one, which costs about twice as much.
- **Downloading less:** every image is saved and shown again later. New releases aside,
  at most `space_daily_older` older images are downloaded per day (10), and nothing once
  `space_daily_download_mb` is reached. `space_saved_only = true` never connects at all.
- **Other limits:** `space_fps`, `space_cache_mb` (disk space) and `space_max_megapixels`
  (larger images are opened at half size or less to save memory).

Some images are 100 MB. They're saved in `%LOCALAPPDATA%\FloatingMediaWallpaper\space`,
so it also works offline with what's there. You can delete that folder at any time. The
app only connects to those observatories, only while this mode is on, and sends nothing
about you beyond what any web request does (your IP address, and the app's name and version).

The images are released under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
which requires a visible credit, so the credit line always stays on screen. The images are
cropped and resized to fit. The observatories don't endorse this app.

### Audio visualizer

A spectrum you can style and place anywhere (Settings, Visualizer page), driven
by your system's actual audio output (WASAPI loopback — whatever's currently
playing on your speakers, not a microphone). Uses the `soundcard`
library, chosen specifically because it's pure Python/ctypes with no
compiled C extension to fail to install — audio capture runs on a
background thread and only ever hands the main thread a finished
buffer to draw, so it can't stall the animation. If `soundcard` isn't
installed, or loopback capture isn't available on your system for any
reason, the visualizer just silently doesn't appear — check the
console for a `[audio] ...` message if you're expecting it and it's
not showing up.

The spectrum is **mirrored**: the low/bass end (typically the most
energetic part of most music) sits in the center, tapering outward
toward both edges. This is a fixed mirror by frequency, not a
per-frame sort by instantaneous loudness — sorting by loudness every
frame would make bars swap positions constantly and look chaotic
rather than musical. Bars are spaced by pitch the way we hear it, so the action
spreads across all of them instead of bunching up at the bass end.
`audio_visualizer_x` and `audio_visualizer_y` set its position, as percents of
the area the taskbar leaves free, so 100 sits right above the taskbar.

Bar heights are normalized against a slowly-adapting ceiling, not each
frame's own peak — the ceiling jumps up instantly to catch a new loud
moment, then relaxes back down over a few seconds if things get
quieter. Without this, whichever bin happened to be loudest in a given
instant would always get stretched to full height, making the graph
look permanently maxed out regardless of actual volume.

### CPU limit

If `cpu_limit_percent` is above 0, the app watches its own CPU usage
(percent of one core, via `psutil`) every 5 seconds and gradually
lowers its own frame rate when it's running hotter than that number,
easing back up once usage drops. This is a soft, gradual governor —
not a hard cap — so it takes a handful of checks (tens of seconds) to
fully ramp down or back up.

### Battery saver

On by default (`battery_saver_enabled = true`), and has zero effect on
a desktop with no battery. When your laptop is unplugged, it
automatically caps `fps` and `item_count` to the `battery_saver_fps` /
`battery_saver_item_count` values, and turns off the background,
videos, and audio visualizer until you're plugged back in — floating
images stay on, since they're the cheapest and most stable part.
Checked every 5 seconds via `psutil`.

### Item refresh half-life

Every item already despawns naturally once it finishes crossing the
screen (see above) — this setting is for forcing a swap *earlier* than
that, if you want faster turnover than natural crossing time gives you.
If `item_half_life_minutes` is above 0, each item also gets its own
random deadline drawn from an exponential distribution whose **median**
equals the number you set — whichever comes first (finishing its
crossing, or hitting this deadline) triggers the swap. That's what
"half-life" means literally: after that many minutes, about half of
the items that would otherwise still be on screen will have rotated
out early, individually and staggered, never all at once. Set to 0
(the default) to rely purely on natural crossing time.

## Debugging

Run with `--debug` to skip the desktop-icon attachment and just show
the wallpaper as a normal window on top of everything:

```
py -3.13 main.py --debug
```

Useful for confirming the animation/rendering itself works, separate
from attaching behind the icons. Close it from the tray
icon's Exit when done.

If the app is stuck on top of your icons instead of behind them, run:

```
py -3.13 main.py --diagnose-workerw
```

This doesn't launch the wallpaper at all — it just inspects the real
window hierarchy Explorer has right now and prints exactly what it
finds (which desktop layout you have, and the windows that make it up),
then exits. If you're reporting
a "stuck on top" issue, paste this output — it's far more useful for
diagnosing *why* than another guess would be, since this is an
unofficial, undocumented Windows behavior that genuinely varies by
Windows build (the same trick every third-party wallpaper tool relies
on, since there's no official API for this).

If the app closes with no error printed at all, that usually means a
native crash (not a Python exception) — check Windows **Event
Viewer** (Win+X → Event Viewer → Windows Logs → Application) for a
red **Error** entry from **Application Error** right after the crash;
it'll list a "Faulting module name" that pinpoints which library
crashed.

## Performance notes

Decoding and blurring happen on background threads, and the animation
only ever moves finished pixmaps, so a big photo or heavy video slows
nothing down but itself. While maximized or fullscreen windows hide the
whole desktop, the app stops animating and uses essentially no CPU
(`pause_when_covered`).

Each costly element has its own limiter (in Settings or `config.txt`):

| Element | Limiter | Why it costs |
|---|---|---|
| Everything | `fps`, `cpu_limit_percent` | Overall frame rate, or an automatic cap |
| Floating items | `item_count`, `scale_multiplier` | More and larger items to draw |
| Videos | `max_videos`, `video_fps` | Decoding is the most expensive thing here |
| Animated GIFs | `max_gifs` | Each decodes frames as it plays |
| Scrolling background | `background_fps` | Each move redraws the whole screen |
| Space telescopes | `space_motion`, `space_fps`, `space_max_megapixels` | Moving redraws the whole screen all the time; still images don't |
| Audio visualizer | `audio_visualizer_fps` | Redrawn on its own schedule |

`background_blur` only affects how long a panel takes to prepare, not the
frame rate. Windows' normal timers tick every 15.6 ms, so the real frame
rate lands on a step of that: `fps = 30` runs at about 32.

## About "behind the desktop icons"

Windows doesn't officially support this: the app uses the same
undocumented approach as tools like Lively Wallpaper and Wallpaper Engine.
Windows has two desktop layouts, and the app detects which one you have:

- **Classic** (Windows 10, Windows 11 before 24H2): the app becomes a child
  of the separate `WorkerW` window behind the icons.
- **Raised** (Windows 11 24H2 and later, builds 26xxx): icons sit directly
  under `Progman`, which has no drawing surface of its own. An ordinary
  child window is invisible there, so the app creates a layered host window
  between the icons (`SHELLDLL_DefView`) and the normal wallpaper
  (`WorkerW`), and draws inside that.

It checks every 5 seconds and reattaches by itself, including after
Explorer restarts. While Explorer is gone the wallpaper stays hidden, so it
doesn't cover your other apps. If Explorer hasn't come back after a minute,
or there's nothing to attach to at startup, the app shows as a normal window
on top, since visible beats invisible.

If content isn't showing at all, try `--debug` mode first to rule out a
rendering problem, then run `--diagnose-workerw` (see Debugging) and share
the output if you're reporting an issue.

To skip attaching, set `wallpaper_attach_mode = top` in `config.txt` or
check "Always stay on top" in Settings. That applies live, in both
directions, within about 5 seconds.

## 3. Make it start automatically with Windows (optional)

Turn on **Start with Windows** on the General page of Settings. If you move the
exe or `main.py` afterwards, turn it off and on again so it points to the new place.

## Notes / limitations

- Sitting behind the icons is unofficial Windows behavior, used by every
  third-party wallpaper tool. It's not guaranteed by Microsoft, and the
  layout has changed between Windows builds before.
- `item_count`, layer sizes/speeds/opacity, and `fps` are plain
  constants/config values at the top of `main.py` (`LAYERS`,
  `DEFAULT_CONFIG`) — edit those directly to tune how busy or subtle
  it looks.
- Multi-monitor: it spans the full virtual desktop (all monitors as
  one canvas), so items can drift from one screen to another.
- Only one copy runs at a time. Starting a second one just exits.

## License

Free and open source under the [GNU General Public License v3](LICENSE). You may use,
change and share it, and anything you distribute based on it must also be GPL v3 with
its source available. It comes with no warranty.

Copyright (C) 2026 Jongle. Bundled libraries keep their own licences: see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
