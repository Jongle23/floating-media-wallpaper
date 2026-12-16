# Guide

Everything beyond the basics. For an overview, see the [README](../README.md).

- [Settings](#settings)
- [Floating photos, GIFs and videos](#floating-photos-gifs-and-videos)
- [Backgrounds](#backgrounds)
- [Space telescopes](#space-telescopes)
- [Saved presets](#saved-presets)
- [Audio visualizer](#audio-visualizer)
- [Performance and battery](#performance-and-battery)
- [What it connects to](#what-it-connects-to)
- [Behind the desktop icons](#behind-the-desktop-icons)
- [Fixing problems](#fixing-problems)

## Settings

Click the tray icon for Settings. Changes show right away and save themselves. Right-click it for
Pause, Next background image and Exit.

Settings are stored in `config.txt`, next to the app, with a comment above each one. You can edit it
by hand, then press **Reload config.txt** on the General page. In that file, `folder` takes several
folders separated by `|`, and `/**` at the end includes subfolders: `C:/Photos/** | D:/Trips`.

To start it with Windows, use the switch on the General page. If you move the app afterwards, turn
the switch off and on again.

## Floating photos, GIFs and videos

Supported files: `.png .jpg .jpeg .bmp .gif .webp`, and `.mp4 .mov .avi .mkv .webm .wmv`.

Items float on three layers: small, slow and dim at the back, large, fast and opaque in front. The
same file never shows twice at once, unless you have fewer files than items on screen.

- **Bounce** and **Appear and fade away** stay on screen for the time you set. The others cross the
  screen and leave.
- **Random replacement** swaps items early. After about the time you set, half of them have changed.
- **Transparency variation** makes some items see-through. They're drawn in front, so both show.
- **Captions** can be the date, file name or folder. The date comes from the file name when it holds
  one, like `IMG_20240704`, otherwise from the file itself.
- **Videos** are silent and loop. No codec packs are needed. One that can't be played is replaced by
  a photo.

## Backgrounds

- **Scroll:** images pass from left to right, one after the other.
- **Slideshow:** one image at a time, with a fade, slide, zoom, cut or random transition. It can show
  the whole photo over a blurred copy of itself, and slowly zoom (Ken Burns).
- **Space:** see [below](#space-telescopes).

Blur goes from none to heavy. It's done once per image, so it doesn't slow the animation down.

## Space telescopes

Turn it on from the Space tab, or pick the **Deep space** look. These are the finished images the
observatories publish, usually a few a month, not live video. The app checks for new ones every few
hours, shows those first, then goes through the archive.

- **Telescopes:** Webb, Hubble, Roman, other space telescopes such as Euclid and Chandra, and
  NOIRLab's telescopes on the ground (off by default). An image made by several space telescopes
  needs all of them on.
- **Old or new:** with older images off, you only see recent ones, or the latest five if nothing is
  that new. Older saved images are then deleted.
- **Never pixelated:** the closest zoom shows one image pixel on each physical pixel of your screen.
  Images too small to fill it are skipped.
- **Camera:** time per image, speed, spin, float time and closest zoom. **Still images** costs almost
  nothing, and is what it uses on battery unless you change that.
- **Downloads:** some images are 100 MB. They're saved and shown again later. You can limit older
  images per day, megabytes per day and disk space, or only show saved images and never connect.

Saved images are in `%LOCALAPPDATA%\ZeroGWallpaper\space`. You can delete that folder at any
time.

The credit line always stays on screen. ESA's and NOIRLab's images are under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), which requires it, and NASA
[asks to be named](https://www.nasa.gov/nasa-brand-center/images-and-media/) as the source.

## Saved presets

**Save current look**, at the top left of Settings, keeps how everything looks and moves under a
name you choose. Each preset gets its own tab next to Space, with the settings it uses.

- Changes on a preset's page are kept in it, and show right away if it's in use. If it isn't, your
  desktop stays as it is.
- Changes on other pages only affect your desktop. The preset's page then offers **Save changes** or
  **Undo changes**.
- Presets never change your folders, performance limits or download settings.

They're stored in `presets.json` next to `config.txt`. That file has no folder paths in it, so you
can share it.

## Audio visualizer

It reacts to whatever your PC is playing, not to a microphone. Pick bars, mirrored bars, wave, circle
or ring, then drag it into place. Size, colours, opacity, smoothing and glow are adjustable. It stays
clear of the taskbar.

Bass sits in the middle and high notes at the edges. Quiet music still fills the height, because the
scale adapts to the volume.

## Performance and battery

While windows cover the whole desktop, the app stops animating and uses almost no processor time.
Everything costly also has its own limit:

| What | Setting in `config.txt` | Why it costs |
|---|---|---|
| Everything | `fps`, `cpu_limit_percent` | Overall frame rate, or an automatic cap |
| Floating items | `item_count`, `scale_multiplier` | More and larger items to draw |
| Videos | `max_videos`, `video_fps` | Each one is decoded as it plays |
| GIFs | `max_gifs` | Each one is decoded as it plays |
| Moving backgrounds | `background_fps` | The whole screen is redrawn |
| Space telescopes | `space_motion`, `space_fps`, `space_max_megapixels` | Moving redraws the whole screen. Still images don't |
| Visualizer | `audio_visualizer_fps` | Redrawn on its own schedule |

The **CPU limit** is a percentage of one processor core. It lowers the frame rate gradually, so give
it a minute.

**Battery saver** is on by default. On battery it lowers the frame rate and item count, and turns off
videos, the visualizer and photo backgrounds. Space images stay, but hold still and stop downloading.

## What it connects to

Nothing, unless space images are on. Then it only connects to `esawebb.org`, `esahubble.org`,
`noirlab.edu` and `nasa.gov`, always encrypted. They see what any website sees: your IP address, and
the app's name and version. Your photos stay on your PC.

## Behind the desktop icons

Windows has no official way to do this. The app uses the same undocumented approach as Lively
Wallpaper and Wallpaper Engine, and detects which of the two desktop layouts you have:

- **Classic** (Windows 10, and Windows 11 before 24H2): the app joins the `WorkerW` window behind the
  icons.
- **Raised** (Windows 11 24H2 and later): the icons sit directly under `Progman`. The app makes a
  layered window between the icons and the normal wallpaper, and draws in that.

It checks every 5 seconds and reattaches by itself, also after Explorer restarts. If there's nothing
to attach to, it shows as a normal window. To always have that, turn on **Stay on top** on the
General page.

With several monitors, it treats them as one large screen.

## Fixing problems

- **It covers the icons:** press **Retry attaching** on the General page. If that doesn't help, run
  `py -3.13 main.py --diagnose-workerw` and include what it prints in your
  [issue](https://github.com/Jongle23/zero-g-wallpaper/issues).
- **Nothing shows:** run `py -3.13 main.py --debug`, which shows the wallpaper as a normal window. If
  that works, the problem is attaching behind the icons.
- **No visualizer:** it needs the `soundcard` package and sound playing on your default output.
- **A file never shows up:** it skips files that aren't really the type their name says, GIFs over 16
  megapixels and videos larger than 8K. `output_log.txt`, next to the app, says which.
- **It closed by itself:** look in `output_log.txt`, or `output_log.old.txt` if you've started it
  again since. Remove folder names from it before you share it.
- **It won't start twice:** only one copy runs at a time. Look for its icon in the tray, possibly
  under the arrow.
