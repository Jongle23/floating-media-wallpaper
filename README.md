# Zero-G Wallpaper

![Zero-G Wallpaper: polaroids of a tent and a puppy floating over a meadow](docs/images/banner.jpg)

A free, open source wallpaper app for Windows. Pick your folders, and your own photos, GIFs and
videos float around your desktop, **behind your icons**.

![Six movement styles: drift, bounce, appear and fade, float, fall and rise](docs/images/movement-styles.webp)

[Get started](#get-started) · [Full guide](docs/guide.md) · [Image credits](docs/images/CREDITS.md) · [Licence](#licence)

*Called Floating Media Wallpaper before version 2.4.*

## Your pictures, weightless

Add as many folders as you like, with or without their subfolders. The app keeps bringing up
different pictures from them. They never leave your PC.

![Pick your folders, and your photos float over any background](docs/images/guide-library.jpg)

Dress them up as polaroids with dates, framed pictures, film strips or taped scrapbook pages.

![Frame styles: polaroid, scrapbook tape, wood, gold, film strip, mat, thin border and rounded corners](docs/images/guide-frames.jpg)

## Make it yours

Choose how things move, how long they stay and how often images change. It all shows on your
desktop straight away.

![Timing and movement sliders, and two pages of the settings window](docs/images/guide-customize.jpg)

Start from a one-click look, or save your own and get a tab for it.

![Six one-click looks](docs/images/guide-looks.jpg)

![A saved preset's tab, with the settings it uses](docs/images/guide-presets.jpg)

<details>
<summary>The audio visualizer and more of the settings window</summary>

![Five audio visualizer styles](docs/images/visualizers.jpg)

![The settings window](docs/images/settings.jpg)

</details>

## Choose what's behind them

Your pictures can float over a blurred scroll of your own photos, or a timed slideshow.

![Dated polaroids floating over a blurred photo of a snowy cabin](docs/images/photos-floating.jpg)

### Or turn on space

An optional background with images from the Webb, Hubble and Roman space telescopes. New ones arrive
by themselves after the observatories release them, and a slow camera explores each one.

![The camera exploring a nebula, then fading to the next image, with polaroids floating on top](docs/images/demo.webp)

<details>
<summary>More space images, and how the camera moves</summary>

![Images from James Webb, Hubble, Nancy Grace Roman and ground telescopes](docs/images/telescopes.jpg)

| | |
|---|---|
| ![Carina Nebula by Roman](docs/images/space-roman-carina.jpg) | ![N159 by Webb](docs/images/space-webb-n159.jpg) |
| ![Cat's Head Nebula by Hubble](docs/images/space-hubble-cats-head.jpg) | ![Orion Nebula by Roman](docs/images/space-roman-orion.jpg) |

![The camera starts wide, zooms in, pulls back and moves to a new spot](docs/images/guide-tour.jpg)

![The camera zooms in until one image pixel nearly fills one screen pixel, then stops](docs/images/guide-zoom.jpg)

</details>

## Features

- **Your media:** several folders, with or without subfolders. Photos, GIFs and silent videos.
- **Movement:** drift, bounce, appear and fade, float, fall, rise, or a mix.
- **Frames:** eight styles, with colour, thickness, captions, tilt and shadow.
- **Backgrounds:** an endless scroll, a timed slideshow with transitions, or space.
- **Audio visualizer:** bars, mirrored bars, wave, circle or ring, anywhere on screen.
- **Presets:** eight built-in looks, plus up to 20 of your own.
- **Space telescopes (optional):** Webb, Hubble, Roman and others, each with its own switch, with
  limits on downloads and disk space.
- **Light on your PC:** it stops drawing while windows cover the desktop, saves power on battery,
  and has a limit for everything costly.

## Get started

You need 64-bit Windows 10 or 11.

1. Download the zip from the
   [latest release](https://github.com/Jongle23/zero-g-wallpaper/releases/latest).
2. Extract the whole folder somewhere you can write to, such as Documents. The app saves its
   settings beside itself.
3. Run `ZeroGWallpaper.exe`.

To update, exit the app and copy your `config.txt` and `presets.json` into the new folder.

The app isn't signed, so Windows may say it protected your PC. If you downloaded it from this page,
choose **More info**, then **Run anyway**. You can compare the zip with the checksum on the release
page, or run it from source instead.

Settings open by themselves the first time, so you can pick your folders. For space images you don't
need any: turn on **Space** at the top left. After that, the app lives in the tray, at the bottom
right of your screen. Click its icon for Settings.

<details>
<summary>Run it from source, or build it yourself</summary>

You need [Python](https://www.python.org/downloads/) **3.12 or 3.13**. Some dependencies don't
support 3.14 yet. With 3.12, write `-3.12` instead.

```
git clone https://github.com/Jongle23/zero-g-wallpaper.git
cd zero-g-wallpaper
py -3.13 -m pip install -r requirements.txt
py -3.13 main.py
```

To make `ZeroGWallpaper.exe`, run `build.bat`. It appears in `dist`.

</details>

## Good to know

- **Privacy:** there's no account and no tracking. The app only goes online for space images, and
  only to the observatories' sites. [More](docs/guide.md#what-it-connects-to)
- **Behind the icons** isn't an official Windows feature, so a Windows update could break it. If it
  can't attach, it shows as a normal window. [How it works](docs/guide.md#behind-the-desktop-icons)
- **Tested on** Windows 11 24H2 and later, on one monitor. Older Windows versions and several
  monitors should work, but have had less testing. Found a problem?
  [Open an issue](https://github.com/Jongle23/zero-g-wallpaper/issues).

## Licence

Free and open source under the [GNU General Public License v3](LICENSE). You may use, change and
share it, and anything you distribute based on it must also be GPL v3 with its source available. It
comes with no warranty. Bundled libraries keep their own licences: see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

The space images belong to their observatories, which don't endorse this app. The sample photos are
free stock photos. [Full image credits](docs/images/CREDITS.md).

Built by [Jongle](https://jongle.me). Copyright (C) 2026 Jongle.
