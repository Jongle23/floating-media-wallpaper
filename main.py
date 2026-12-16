# Zero-G Wallpaper
# Copyright (C) 2026 Jongle
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with
# this program. If not, see <https://www.gnu.org/licenses/>.
"""
Zero-G Wallpaper (called Floating Media Wallpaper before 2.4)
=============================================================
Turns folders of images/GIFs and videos into a living desktop background:
photos float, bounce or fade across the screen on three depth layers, in
frames if you like, over a scrolling or timed background, BEHIND your desktop
icons like a real wallpaper.

Run:  python main.py
Click the tray icon for Settings. On first run they open by themselves so you
can pick your folders, which are remembered in config.txt (next to this script).

Requires Windows + PyQt5 + pywin32 + opencv-python-headless.
Video playback uses OpenCV (a bundled-ffmpeg decoder) instead of
Windows' own DirectShow/Media Foundation stack, so no system codec packs
are needed for any video format. Video plays silently (no audio) — this
trades audio for a much more crash-resistant decoder, since the previous
audio-capable player could hard-crash on certain files' color metadata.
See requirements.txt / README.md.
"""

import concurrent.futures
import ctypes
import faulthandler
import functools
import html
import json
import math
import os
import random
import re
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import winreg
from datetime import datetime
from pathlib import Path

import pythoncom
import win32con
import win32event
import win32gui
import win32api
import win32process
import winerror
import pywintypes

from PyQt5.QtCore import Qt, QTimer, QRect, QRectF, QPointF, QSize, QObject, QEvent, pyqtSignal
from PyQt5.QtGui import (
    QPixmap, QImage, QImageReader, QIcon, QMovie, QPainter, QColor, QBrush, QPainterPath,
    QPen, QFont, QFontMetrics, QTransform, QLinearGradient, QRadialGradient, QConicalGradient,
    QPolygonF
)
from PyQt5.QtWidgets import (
    QApplication, QFrame, QGraphicsScene, QGraphicsView, QGraphicsPixmapItem,
    QFileDialog, QSystemTrayIcon, QMenu, QAction,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSlider,
    QCheckBox, QPushButton, QComboBox, QColorDialog, QGridLayout, QListWidget,
    QListWidgetItem, QStackedWidget, QScrollArea, QAbstractItemView, QSizePolicy,
    QInputDialog, QLineEdit, QMessageBox
)
import cv2
import numpy as np

# OpenCV's own thread pool spins while waiting for work, which costs more than
# it saves on the small frames and one-off blurs here.
cv2.setNumThreads(1)

# Optional: the app runs fine without it, just with CPU limiting and battery
# saver disabled. (soundcard, for the visualizer, is imported on its capture
# thread: see AudioVisualizer.)
try:
    import psutil
except Exception:
    psutil = None

# When frozen by PyInstaller, __file__ points into a temp extraction dir
# that gets wiped every run — use the .exe's own folder for config/logs
# instead so they actually persist.
if getattr(sys, "frozen", False):
    _base_dir = Path(sys.executable).parent
else:
    _base_dir = Path(__file__).parent

# When there's no console attached (pythonw, double-click launch, a
# --windowed PyInstaller build), sys.stdout/sys.stderr are None — and
# since this app prints diagnostics throughout, every print() call would
# otherwise crash immediately. Redirect both to a log file in that case.
class _Log:
    """A log file that can't fail or fill the disk. An error that repeats every
    frame would otherwise grow it by over 100 MB a day. The log of the run before
    is kept as output_log.old.txt, since that's the one that shows a crash."""

    LIMIT = 5_000_000
    encoding = "utf-8"

    def __init__(self, path):
        try:
            os.replace(path, path.with_name("output_log.old.txt"))
        except OSError:
            pass  # the first run, or another copy is using it: add to the end then
        # File names can hold characters that can't be encoded. Those print as codes.
        self._file = open(path, "a", encoding="utf-8", errors="backslashreplace", buffering=1)
        self._size = 0
        self._lock = threading.Lock()

    def write(self, text):
        with self._lock:
            try:
                self._size += len(text)
                if self._size > self.LIMIT:
                    self._file.truncate(0)
                    self._size = len(text)
                    self._file.write("[log] Started over: it had grown too large.\n")
                return self._file.write(text)
            except (OSError, ValueError):
                return len(text)  # a full disk mustn't stop the wallpaper

    def flush(self):
        try:
            self._file.flush()
        except (OSError, ValueError):
            pass

    def fileno(self):  # for faulthandler
        return self._file.fileno()

    def isatty(self):
        return False


if sys.stdout is None or sys.stderr is None:
    try:
        _log_file = _Log(_base_dir / "output_log.txt")
        sys.stdout = sys.stdout or _log_file
        sys.stderr = sys.stderr or _log_file
    except Exception:
        pass
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):  # a real console, which may not know every character
        _stream.reconfigure(errors="backslashreplace")

# Enable Python's low-level crash handler as early as possible. If the
# process hits a hard native crash (e.g. inside a bundled DLL) instead of
# a normal Python exception, this gives us a chance at a traceback instead
# of the process just silently vanishing.
try:
    if sys.stderr is not None:
        faulthandler.enable()
except Exception:
    pass  # crash logging is a nice-to-have — never let it block startup



def _log_unhandled_exception(exc_type, exc, tb):
    """PyQt5 aborts the whole process on an exception escaping a slot unless
    an excepthook is set. A wallpaper should log it and keep running."""
    print("[error] Unhandled exception:\n"
          + "".join(traceback.format_exception(exc_type, exc, tb)))


sys.excepthook = _log_unhandled_exception

APP_NAME = "Zero-G Wallpaper"
APP_VERSION = "2.4.1"
SOURCE_URL = "https://github.com/Jongle23/zero-g-wallpaper"  # shown under About

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".wmv"}

CONFIG_JSON_PATH = _base_dir / "config.json"   # legacy format, migrated if found
CONFIG_PATH = _base_dir / "config.txt"

# Per-layer look & feel: index 0 = farthest back, 2 = closest/front
LAYERS = [
    {"max_dim": 140, "speed": 25.0, "opacity": 0.45, "z": 0},
    {"max_dim": 230, "speed": 45.0, "opacity": 0.75, "z": 1},
    {"max_dim": 340, "speed": 70.0, "opacity": 1.00, "z": 2},
]

DEFAULT_CONFIG = {
    "folder": "",
    "wallpaper_attach_mode": "auto",
    "enable_images": True,
    "enable_background": False,
    "enable_videos": False,
    "enable_audio_visualizer": False,
    "audio_visualizer_size": 100,
    "item_count": 14,
    "scale_multiplier": 1.0,
    "speed_multiplier": 1.0,
    "corner_radius": 18,
    "transparency_variation": 0,
    "volume": 40,
    "fps": 30,
    "background_blur": 40,
    "background_scroll_speed": 35.0,
    "item_half_life_minutes": 0.0,
    "cpu_limit_percent": 0.0,
    "battery_saver_enabled": True,
    "battery_saver_fps": 15,
    "battery_saver_item_count": 6,
    "pause_when_covered": True,
    "max_videos": 4,
    "max_gifs": 6,
    "video_fps": 30,
    "background_fps": 30,
    "audio_visualizer_fps": 30,
    "include_subfolders_default": True,
    "motion_style": "drift",
    "item_display_seconds": 20.0,
    "item_fade_seconds": 2.0,
    "frame_style": "none",
    "frame_color": "#ffffff",
    "frame_thickness": 100,
    "photo_caption": "none",
    "photo_tilt": 0,
    "photo_shadow": False,
    "background_mode": "scroll",
    "background_interval_seconds": 30,
    "background_transition": "fade",
    "background_transition_seconds": 1.5,
    "background_fit": "fill",
    "background_order": "shuffle",
    "background_ken_burns": False,
    "audio_visualizer_style": "bars",
    "audio_visualizer_x": 50,
    "audio_visualizer_y": 100,
    "audio_visualizer_bars": 32,
    "audio_visualizer_color_mode": "solid",
    "audio_visualizer_color": "#3aa0ff",
    "audio_visualizer_color2": "#c04cff",
    "audio_visualizer_opacity": 85,
    "audio_visualizer_smoothing": 60,
    "audio_visualizer_glow": False,
    "space_webb": True,
    "space_hubble": True,
    "space_roman": True,
    "space_other": True,
    "space_ground": False,
    "space_show_older": True,
    "space_recent_days": 60,
    "space_check_hours": 6,
    "space_motion": "wander",
    "space_image_seconds": 120,
    "space_float_seconds": 12.0,
    "space_speed": 100,
    "space_spin": 20,
    "space_closest_zoom": 95,
    "space_show_title": True,
    "space_caption_position": "bottom_right",
    "space_fps": 30,
    "space_gpu": True,
    "space_max_megapixels": 100,
    "space_battery": "still",
    "space_saved_only": False,
    "space_daily_older": 10,
    "space_daily_download_mb": 500,
    "space_cache_mb": 1000,
    "active_preset": "",
}

# Values a hand-edited config.txt may use. Anything else falls back to the default.
CONFIG_CHOICES = {
    "wallpaper_attach_mode": ("auto", "top"),
    "motion_style": ("drift", "bounce", "fade", "float", "fall", "rise", "mixed"),
    "frame_style": ("none", "border", "mat", "polaroid", "film", "wood", "gold", "tape"),
    "photo_caption": ("none", "date", "filename", "folder"),
    "background_mode": ("scroll", "slideshow", "space"),
    "space_motion": ("wander", "still"),
    "space_battery": ("still", "same", "off"),
    "space_caption_position": ("bottom_right", "bottom_left", "top_right", "top_left"),
    "background_transition": ("fade", "slide_left", "slide_right", "slide_up", "slide_down",
                              "zoom", "cut", "random"),
    "background_fit": ("fill", "fit"),
    "background_order": ("shuffle", "name"),
    "audio_visualizer_style": ("bars", "mirror", "wave", "circle", "ring"),
    "audio_visualizer_color_mode": ("solid", "gradient", "rainbow"),
}
CONFIG_RANGES = {
    "item_count": (1, 200),
    "scale_multiplier": (0.05, 5),
    "speed_multiplier": (0, 20),
    "corner_radius": (0, 1000),
    "transparency_variation": (0, 100),
    "item_half_life_minutes": (0, 100000),
    "fps": (5, 240),
    "cpu_limit_percent": (0, 10000),
    "battery_saver_fps": (5, 240),
    "battery_saver_item_count": (1, 200),
    "max_videos": (0, 200),
    "max_gifs": (0, 200),
    "video_fps": (1, 240),
    "background_fps": (1, 240),
    "background_blur": (0, 500),
    "background_scroll_speed": (0, 5000),
    "audio_visualizer_fps": (1, 240),
    "audio_visualizer_size": (10, 500),
    "item_display_seconds": (0, 3600),
    "item_fade_seconds": (0, 30),
    "frame_thickness": (25, 300),
    "photo_tilt": (0, 45),
    "background_interval_seconds": (2, 86400),
    "background_transition_seconds": (0, 30),
    "audio_visualizer_x": (0, 100),
    "audio_visualizer_y": (0, 100),
    "audio_visualizer_bars": (8, 128),
    "audio_visualizer_opacity": (10, 100),
    "audio_visualizer_smoothing": (0, 95),
    "space_recent_days": (7, 365),
    "space_check_hours": (1, 72),
    "space_image_seconds": (20, 3600),
    "space_float_seconds": (3, 60),
    "space_speed": (25, 300),
    "space_spin": (0, 120),
    "space_daily_older": (0, 100),
    "space_closest_zoom": (25, 100),
    "space_fps": (5, 60),
    "space_max_megapixels": (20, 400),
    "space_daily_download_mb": (50, 5000),
    "space_cache_mb": (100, 10000),
}
CONFIG_COLORS = ("frame_color", "audio_visualizer_color", "audio_visualizer_color2")

# One-click looks. They set how things look and move, never your folders or
# performance limits. Each starts from this base, so applying one gives the same
# result whichever look came before.
PRESET_BASE = {
    "enable_images": True, "enable_background": False, "enable_videos": False,
    "enable_audio_visualizer": False, "motion_style": "drift", "item_count": 14,
    "scale_multiplier": 1.0, "speed_multiplier": 1.0, "corner_radius": 18,
    "transparency_variation": 0, "item_display_seconds": 20.0, "item_fade_seconds": 2.0,
    "frame_style": "none", "photo_caption": "none", "photo_tilt": 0, "photo_shadow": False,
    "background_mode": "scroll", "background_fit": "fill", "background_blur": 40,
    "background_transition": "fade", "background_transition_seconds": 1.5,
    "background_interval_seconds": 30, "background_ken_burns": False,
}
PRESETS = {
    "Memories": ("Polaroids that fade in and out over a slow photo slideshow.", {
        "enable_images": True, "enable_background": True, "enable_videos": False,
        "enable_audio_visualizer": False, "motion_style": "fade", "item_count": 7,
        "item_display_seconds": 20.0, "item_fade_seconds": 2.5, "frame_style": "polaroid",
        "photo_caption": "date", "photo_tilt": 7, "photo_shadow": True, "scale_multiplier": 1.2,
        "background_mode": "slideshow", "background_interval_seconds": 45,
        "background_transition": "fade", "background_transition_seconds": 3.0,
        "background_fit": "fill", "background_blur": 40, "background_ken_burns": False}),
    "Photo slideshow": ("One sharp photo at a time, timed, with no floating items.", {
        "enable_images": False, "enable_background": True, "enable_videos": False,
        "enable_audio_visualizer": False, "background_mode": "slideshow",
        "background_interval_seconds": 15, "background_transition": "fade",
        "background_transition_seconds": 1.5, "background_fit": "fit", "background_blur": 40,
        "background_ken_burns": False}),
    "Gallery wall": ("Framed pictures that hang still, then swap out.", {
        "enable_images": True, "enable_background": True, "enable_videos": False,
        "enable_audio_visualizer": False, "motion_style": "fade", "speed_multiplier": 0.1,
        "item_count": 6, "item_display_seconds": 30.0, "item_fade_seconds": 2.0,
        "frame_style": "wood", "photo_caption": "none", "photo_tilt": 0, "photo_shadow": True,
        "scale_multiplier": 1.4, "background_mode": "slideshow",
        "background_interval_seconds": 120, "background_fit": "fill", "background_blur": 60}),
    "Scrapbook": ("Taped-down photos at jaunty angles, drifting gently.", {
        "enable_images": True, "enable_videos": False, "motion_style": "float",
        "item_count": 10, "frame_style": "tape", "photo_caption": "folder", "photo_tilt": 12,
        "photo_shadow": True, "scale_multiplier": 1.1, "speed_multiplier": 0.6}),
    "Bouncing": ("Rounded photos bouncing around the edges of your screen.", {
        "enable_images": True, "motion_style": "bounce", "item_count": 12,
        "item_display_seconds": 30.0, "frame_style": "none", "photo_tilt": 0,
        "photo_shadow": True, "corner_radius": 18, "speed_multiplier": 1.5}),
    "Classic drift": ("The original look: everything floats across the screen.", {
        "enable_images": True, "motion_style": "drift", "item_count": 14, "frame_style": "none",
        "photo_caption": "none", "photo_tilt": 0, "photo_shadow": False, "corner_radius": 18,
        "scale_multiplier": 1.0, "speed_multiplier": 1.0, "background_mode": "scroll",
        "background_fit": "fill"}),
    "Deep space": ("New Webb, Hubble and Roman images, slowly zooming into the detail. Uses the internet.", {
        "enable_images": False, "enable_background": True, "background_mode": "space"}),
    "Music": ("A round visualizer over softly scrolling photos.", {
        "enable_images": True, "enable_background": True, "enable_audio_visualizer": True,
        "audio_visualizer_style": "circle", "audio_visualizer_x": 50, "audio_visualizer_y": 50,
        "audio_visualizer_size": 150, "audio_visualizer_color_mode": "rainbow",
        "audio_visualizer_glow": True, "motion_style": "drift", "item_count": 8,
        "frame_style": "none", "background_mode": "scroll", "background_blur": 60}),
}

# key -> (comment shown above it in config.txt, order)
CONFIG_FIELDS = [
    ("folder", "Folders with your images/GIFs/videos. Separate several with |, and end one\n"
               "# with /** to include its subfolders: C:/Photos/** | D:/Trips\n"
               "# Leave blank and Settings will open on first run so you can pick."),
    ("wallpaper_attach_mode", "\"auto\" (default) tries to attach behind your desktop icons and\n"
                              "# falls back to a normal on-top window if that's not possible on\n"
                              "# your system. Set to \"top\" to skip the attempt entirely and\n"
                              "# always stay on top — useful if you already know \"auto\" doesn't\n"
                              "# work on your machine (see --diagnose-workerw), since it avoids\n"
                              "# the retry attempts and console messages every few seconds."),
    ("enable_images", "Show floating static images/GIFs. On by default — this is the\n"
                      "# stable baseline."),
    ("enable_background", "Show the full-screen scrolling blurred background. Off by\n"
                          "# default — turn on once floating images look good on their own."),
    ("enable_videos", "Show floating videos (silent). Off by default — the most\n"
                      "# experimental piece; turn on last, once everything else is stable."),
    ("enable_audio_visualizer", "Show a bar-style spectrum visualizer of your system audio\n"
                                "# (bottom of screen). Off by default. Requires the 'soundcard'\n"
                                "# package; silently does nothing if that's not installed."),
    ("audio_visualizer_size", "Size of the audio visualizer, as a percent of its default size.\n"
                              "# 100 = default, 50 = half, 300 = triple."),
    ("item_count", "How many floating items appear on screen at once."),
    ("scale_multiplier", "Scales every floating item's size. 1.0 = normal, 0.5 = half, 2.0 = double."),
    ("speed_multiplier", "Scales how fast floating items move. 1.0 = normal, 0.5 = half speed, 2.0 = double."),
    ("corner_radius", "Rounded-corner radius, in pixels, for floating images/videos. 0 = square corners."),
    ("transparency_variation", "0-100. If > 0, some floating items randomly get more transparent than\n"
                               "# others (up to this percent reduction in opacity). Purely visual —\n"
                               "# more-transparent items are drawn in front of more-opaque ones, so\n"
                               "# when two cross paths you can still see both. 0 = off, all items use\n"
                               "# their normal depth-layer opacity."),
    ("volume", "Currently unused — video plays silently now (a more crash-resistant\n"
               "# decoder without audio replaced the old audio-capable one). Kept here\n"
               "# in case audio support returns in a future version."),
    ("fps", "Frames per second for the floating animation. Lower = less CPU usage."),
    ("background_blur", "Blur strength for the full-screen scrolling background. 0 = no blur."),
    ("background_scroll_speed", "How fast the background scrolls left-to-right, in pixels/second."),
    ("item_half_life_minutes", "If > 0, each floating item is individually replaced with a fresh\n"
                               "# one after a random lifetime — this is a true half-life, so the\n"
                               "# number here is the MEDIAN lifetime: after this many minutes,\n"
                               "# about half the current items will have rotated out, but never\n"
                               "# all at once. 0 = disabled (items stay until you reload/change\n"
                               "# settings, the original behavior)."),
    ("cpu_limit_percent", "If > 0, the app watches its own CPU usage (percent of one core) and\n"
                          "# automatically lowers its frame rate when it goes over this number,\n"
                          "# easing back up when usage drops. 0 = disabled. Requires 'psutil';\n"
                          "# silently does nothing if that's not installed."),
    ("battery_saver_enabled", "When on and running on battery power (unplugged), automatically\n"
                              "# caps fps/item count and turns off the background, videos, and\n"
                              "# audio visualizer until you're plugged back in. On by default —\n"
                              "# has no effect at all on a desktop with no battery. Requires\n"
                              "# 'psutil'; silently does nothing if that's not installed."),
    ("battery_saver_fps", "Frame rate cap while battery saver is active."),
    ("battery_saver_item_count", "Item-count cap while battery saver is active."),
    ("pause_when_covered", "Stop animating while maximized or fullscreen windows hide the whole\n"
                           "# desktop, so a wallpaper nobody can see uses no CPU. On by default."),
    ("max_videos", "Most floating videos playing at once: each one is a running decoder.\n"
                   "# The other items are images. 0 = no limit."),
    ("max_gifs", "Most animated GIFs playing at once, since each decodes frames as it\n"
                 "# plays. The other items are still images. 0 = no limit."),
    ("video_fps", "Frame rate cap for floating videos, separate from 'fps'. Decoding\n"
                  "# is the costly part of a video, so lower = much less CPU."),
    ("background_fps", "How many times per second the scrolling background moves. Each\n"
                       "# move redraws the whole screen, so lower = much less CPU, with\n"
                       "# a slightly less smooth scroll."),
    ("audio_visualizer_fps", "How many times per second the audio visualizer redraws."),
    ("include_subfolders_default", "Whether a folder added in Settings starts with its subfolders included."),
    ("motion_style", "How floating items move. drift = one pass across the screen, bounce =\n"
                     "# bounce off the screen edges, fade = appear, stay, fade away, float =\n"
                     "# drift with a gentle wander, fall / rise = straight down / up,\n"
                     "# mixed = a bit of everything."),
    ("item_display_seconds", "bounce and fade: seconds an item stays before it's replaced. 0 = until\n"
                             "# the half-life replaces it, or forever if that's off."),
    ("item_fade_seconds", "How long items take to fade in and out. 0 = no fading."),
    ("frame_style", "Frame around floating photos: none, border, mat, polaroid, film, wood,\n"
                    "# gold or tape. Baked in once per photo, so it adds no CPU per frame."),
    ("frame_color", "Colour of the border, mat, polaroid and tape frames, as #rrggbb."),
    ("frame_thickness", "Frame thickness as a percent of normal. 100 = normal."),
    ("photo_caption", "Text on mat, polaroid and tape frames: none, date (from the file name,\n"
                      "# or else the file's date), filename or folder."),
    ("photo_tilt", "Random tilt for still photos, up to this many degrees. 0 = straight.\n"
                   "# GIFs and videos stay straight."),
    ("photo_shadow", "Soft drop shadow under floating photos."),
    ("background_mode", "scroll = endless left-to-right conveyor, slideshow = one still image\n"
                        "# at a time on a timer. A still slideshow uses almost no CPU.\n"
                        "# space = new space telescope images from the internet, zoomed into."),
    ("background_interval_seconds", "Slideshow: seconds each image stays."),
    ("background_transition", "Slideshow: fade, slide_left, slide_right, slide_up, slide_down, zoom,\n"
                              "# cut or random."),
    ("background_transition_seconds", "Slideshow: how long a transition takes."),
    ("background_fit", "fill = crop to fill the screen, fit = show the whole photo sharp over a\n"
                       "# blurred copy of itself. With fit, background_blur only blurs that copy."),
    ("background_order", "shuffle = random, no repeats until all were shown; name = by file name."),
    ("background_ken_burns", "Slideshow: slow zoom on each image. Redraws the whole screen, so it's\n"
                             "# costly: limit it with background_fps."),
    ("audio_visualizer_style", "bars, mirror (up and down), wave, circle (radial bars) or ring."),
    ("audio_visualizer_x", "Horizontal position of its center: 0 = left edge, 100 = right edge."),
    ("audio_visualizer_y", "Vertical position: 0 = top, 100 = just above the taskbar. It always\n"
                           "# stays inside the area the taskbar leaves free."),
    ("audio_visualizer_bars", "How many bars or points it draws (8-128). More = a bit more CPU."),
    ("audio_visualizer_color_mode", "solid, gradient (between the two colours below) or rainbow."),
    ("audio_visualizer_color", "First colour, as #rrggbb."),
    ("audio_visualizer_color2", "Second colour for gradient mode, as #rrggbb."),
    ("audio_visualizer_opacity", "Opacity in percent (10-100)."),
    ("audio_visualizer_smoothing", "How slowly it falls back after a peak (0-95). 0 = jumpy."),
    ("audio_visualizer_glow", "Soft glow around it. Costs a bit more CPU per redraw."),
    ("space_webb", "Space telescopes (background_mode = space): show James Webb images."),
    ("space_hubble", "Show Hubble images."),
    ("space_roman", "Show Nancy Grace Roman images, from NASA."),
    ("space_other", "Show Euclid, Chandra, Spitzer and other space telescope images."),
    ("space_ground", "Show images from NOIRLab's telescopes on the ground."),
    ("space_show_older", "true = new images first, then the whole archive. false = only images\n"
                         "# from the last space_recent_days days, and older saved ones are deleted."),
    ("space_recent_days", "How many days an image counts as recent (7-365)."),
    ("space_check_hours", "Hours between checks for new images (1-72)."),
    ("space_motion", "wander = zoom in, float, zoom out, float, over and over. still = each\n"
                     "# image holds still, which uses almost no CPU."),
    ("space_image_seconds", "Seconds before the next image (20-3600)."),
    ("space_float_seconds", "About how many seconds it floats between zooms (3-60)."),
    ("space_speed", "Camera speed in percent (25-300)."),
    ("space_spin", "Slow spin, in degrees per minute (0-120, 0 = none)."),
    ("space_closest_zoom", "How far in it may zoom (25-100). 100 = one image pixel per physical\n"
                           "# screen pixel: full detail, never stretched. Just under 100 keeps stars\n"
                           "# steadier while it floats."),
    ("space_show_title", "Show the image's name and release date. The credit always shows,\n"
                         "# because the observatories require it."),
    ("space_caption_position", "bottom_right, bottom_left, top_right or top_left."),
    ("space_fps", "Frame rate while zooming. Each frame redraws the whole screen, so\n"
                  "# lower = much less CPU."),
    ("space_gpu", "Draw space images on the graphics chip. Uses far less CPU. Falls back\n"
                  "# to the processor by itself if there's no suitable one."),
    ("space_max_megapixels", "Larger images are opened at half size or less, to save memory (20-400)."),
    ("space_battery", "On battery (with battery_saver_enabled): still = saved images, held still,\n"
                      "# no downloads. same = no change. off = no background."),
    ("space_saved_only", "true = never connect, only show images already saved."),
    ("space_daily_older", "Most older images to download per day (0-100). Beyond that, ones\n"
                          "# already saved are shown again. New releases don't count."),
    ("space_daily_download_mb", "Most it may download per day, in MB (50-5000). After that it shows\n"
                                "# saved images."),
    ("space_cache_mb", "Disk space for saved images, in MB (100-10000). Least recently shown\n"
                       "# go first."),
    ("active_preset", "The saved preset in use, if any. The presets themselves are in presets.json."),
]


# --------------------------------------------------------------------------
# Config: plain text, hand-editable, with comments. The Settings window keeps
# it in sync; after a manual edit, use the tray's "Reload from config.txt".
# --------------------------------------------------------------------------
def _format_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _parse_value(raw, default):
    raw = raw.strip()
    if isinstance(default, bool):
        return raw.lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        try:
            return int(raw)
        except ValueError:
            return default
    if isinstance(default, float):
        try:
            value = float(raw)
        except ValueError:
            return default
        return value if math.isfinite(value) else default
    return raw


def write_config_file(cfg):
    lines = [
        "# Zero-G Wallpaper settings",
        "# Edit values below, then use \"Reload from config.txt\" in the tray",
        "# menu (or just restart the app) to apply changes.",
        "",
    ]
    for key, comment in CONFIG_FIELDS:
        lines.append(f"# {comment}")
        lines.append(f"{key} = {_format_value(cfg.get(key, DEFAULT_CONFIG.get(key, '')))}")
        lines.append("")
    try:
        # Write-then-rename, so a crash mid-save can't leave a truncated file.
        tmp_path = CONFIG_PATH.with_suffix(".tmp")
        tmp_path.write_text("\n".join(lines), encoding="utf-8")
        os.replace(tmp_path, CONFIG_PATH)
    except Exception as e:
        print("Could not save config:", e)


def _read_config_text():
    data = CONFIG_PATH.read_bytes()
    try:
        return data.decode("utf-8-sig")  # -sig: some editors put a marker in front
    except UnicodeDecodeError:
        # Saved by an editor in Windows' own encoding. Giving up here would put every
        # setting back to its default, and the next change would save that.
        return data.decode("mbcs", errors="replace")


def load_config():
    cfg = dict(DEFAULT_CONFIG)

    # One-time migration from the old config.json, so an existing folder
    # choice isn't lost.
    if not CONFIG_PATH.exists() and CONFIG_JSON_PATH.exists():
        try:
            data = json.loads(CONFIG_JSON_PATH.read_text())
            cfg.update({k: _parse_value(str(v), DEFAULT_CONFIG[k]) for k, v in data.items() if k in DEFAULT_CONFIG})
        except Exception:
            pass
        write_config_file(cfg)

    if CONFIG_PATH.exists():
        try:
            for line in _read_config_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or line.startswith(";"):
                    continue
                if "=" not in line:
                    continue
                key, _, raw = line.partition("=")
                key = key.strip()
                if key in DEFAULT_CONFIG:
                    cfg[key] = _parse_value(raw, DEFAULT_CONFIG[key])
        except Exception as e:
            print("Could not read config:", e)
    else:
        write_config_file(cfg)

    return sanitize_config(cfg)


def sanitize_config(cfg):
    """config.txt is hand-editable: never let a bad value reach the renderer."""
    for key, allowed in CONFIG_CHOICES.items():
        if cfg.get(key) not in allowed:
            cfg[key] = DEFAULT_CONFIG[key]
    for key, (low, high) in CONFIG_RANGES.items():
        cfg[key] = min(high, max(low, cfg.get(key, DEFAULT_CONFIG[key])))
    for key in CONFIG_COLORS:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(cfg.get(key, ""))):
            cfg[key] = DEFAULT_CONFIG[key]
    cfg["active_preset"] = clean_preset_name(cfg.get("active_preset"))
    return cfg


# --------------------------------------------------------------------------
# Saved presets: presets.json, next to config.txt. They hold how things look,
# never folders or performance limits. People may share the file, so nothing
# in it is trusted.
# --------------------------------------------------------------------------
PRESETS_PATH = CONFIG_PATH.with_name("presets.json")
MAX_PRESETS = 20
MAX_PRESET_NAME = 30
NOT_IN_PRESETS = {
    "folder", "include_subfolders_default", "wallpaper_attach_mode", "volume", "active_preset",
    "fps", "cpu_limit_percent", "pause_when_covered", "max_videos", "max_gifs", "video_fps", "background_fps",
    "audio_visualizer_fps", "battery_saver_enabled", "battery_saver_fps", "battery_saver_item_count",
    # Downloads and storage. Switching these back and forth would delete and refetch images.
    "space_show_older", "space_recent_days", "space_check_hours", "space_fps", "space_gpu", "space_max_megapixels",
    "space_battery", "space_saved_only", "space_daily_older", "space_daily_download_mb", "space_cache_mb",
}
PRESET_KEYS = [key for key in DEFAULT_CONFIG if key not in NOT_IN_PRESETS]


def clean_preset_name(name):
    """One line of visible text."""
    text = "".join(c if c.isprintable() else " " for c in str(name or "")[:200])
    return re.sub(r"\s+", " ", text).strip()[:MAX_PRESET_NAME].strip()


def clean_preset_values(values):
    """Every preset key, with the default for anything missing or wrong."""
    clean = {}
    for key in PRESET_KEYS:
        default = DEFAULT_CONFIG[key]
        value = values.get(key, default)
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if isinstance(default, bool):
            good = isinstance(value, bool)
        elif isinstance(default, (int, float)):
            good = number and abs(value) < 1e9  # also false for NaN
        else:
            good = isinstance(value, str)
        if not good:
            value = default
        elif number:
            low, high = CONFIG_RANGES[key]
            value = type(default)(min(high, max(low, value)))
        clean[key] = value
    return {key: value for key, value in sanitize_config({**DEFAULT_CONFIG, **clean}).items() if key in clean}


def load_presets():
    """[{"name": ..., "values": {...}}], in the order they were made."""
    presets = []
    try:
        if PRESETS_PATH.stat().st_size > 1_000_000:
            raise ValueError("the file is too large")
        for item in json.loads(PRESETS_PATH.read_text(encoding="utf-8"))["presets"]:
            if not isinstance(item, dict) or not isinstance(item.get("values"), dict):
                continue
            name = clean_preset_name(item.get("name"))
            if name and len(presets) < MAX_PRESETS and not find_preset(presets, name):
                presets.append({"name": name, "values": clean_preset_values(item["values"])})
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as e:
        print(f"[presets] Could not read presets.json: {e}")
        try:  # saving a new preset would otherwise overwrite what might be repairable
            os.replace(PRESETS_PATH, PRESETS_PATH.with_name("presets.unreadable.json"))
        except OSError:
            pass
    return presets


def save_presets(presets):
    """True if they were saved."""
    try:
        temp = PRESETS_PATH.with_suffix(".tmp")
        temp.write_text(json.dumps({"presets": presets}, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, PRESETS_PATH)
        return True
    except OSError as e:
        print(f"[presets] Could not save presets.json: {e}")
        return False


def find_preset(presets, name):
    return next((p for p in presets if p["name"].casefold() == str(name).casefold()), None)


def parse_folders(value):
    """'C:/Photos/** | D:/Trips' -> [('C:/Photos', True), ('D:/Trips', False)]."""
    entries = []
    for part in str(value or "").split("|"):  # | can't appear in a Windows path
        part = part.strip()
        if not part:
            continue
        recursive = part.endswith(("/**", "\\**"))
        if recursive:
            part = part[:-3]
        if len(part) == 2 and part[1] == ":":
            part += "/"  # a drive root, not "the current folder on that drive"
        entries.append((part, recursive))
    return entries


def format_folders(entries):
    return " | ".join(path.rstrip("/\\") + "/**" if recursive else path
                      for path, recursive in entries)


SKIPPED_FOLDERS = {"system volume information", "$recycle.bin"}
MAX_SCANNED_FILES = 500_000


def scan_media(entries, cancel):
    """Worker thread: every supported file in these folders. Doesn't follow
    links, so a link cycle can't trap it. cancel is a threading.Event."""
    media_exts = IMAGE_EXTS | VIDEO_EXTS
    found = {}

    def add(folder, name):
        if os.path.splitext(name)[1].lower() in media_exts:
            path = os.path.join(folder, name)
            found.setdefault(os.path.normcase(os.path.normpath(path)), Path(path))

    for folder, recursive in entries:
        try:
            if recursive:
                for root, dirs, names in os.walk(folder, onerror=_print_scan_error):
                    if cancel.is_set() or len(found) >= MAX_SCANNED_FILES:
                        break
                    dirs[:] = [d for d in dirs if d.lower() not in SKIPPED_FOLDERS]
                    for name in names:
                        add(root, name)
            else:
                with os.scandir(folder) as listing:
                    for entry in listing:
                        if entry.is_file():
                            add(folder, entry.name)
        except OSError as e:
            _print_scan_error(e)
    return list(found.values())


def _print_scan_error(error):
    print(f"[media] Could not read a folder: {error}")


# --------------------------------------------------------------------------
# Windows plumbing: park our window behind the desktop icons
#
# Windows has two desktop layouts, and they need different handling:
#
# "workerw" (classic: Windows 10, Windows 11 before 24H2):
#     WorkerW                 <- top-level, hosts the icons
#       SHELLDLL_DefView
#     WorkerW                 <- next top-level sibling: our parent
#     Progman
#
# "raised" (Windows 11 24H2 and later, builds 26xxx):
#     Progman                 <- WS_EX_NOREDIRECTIONBITMAP: no GDI surface
#       SHELLDLL_DefView      <- layered, draws just the icons
#       host window           <- ours: must be WS_EX_LAYERED, or it never composites
#         Qt view             <- ours: an ordinary child of the host
#       WorkerW               <- draws the normal wallpaper
#
# In the raised layout an ordinary child of Progman renders invisibly,
# whatever its z-order: only a layered child shows there. Microsoft documents
# this, and Lively Wallpaper does the same.
#
# The layered window has to be a plain Win32 one that Qt doesn't manage. Making
# Qt's own window layered doesn't work: Qt's backing store resets WS_EX_LAYERED
# on every flush of a frameless window, and even with that kept in place
# (Qt.WindowTransparentForInput), what it draws never reaches the screen.
# Tested on build 26300.
# --------------------------------------------------------------------------
WM_SPAWN_WORKERW = 0x052C  # undocumented: asks Progman to raise the desktop
WS_EX_NOREDIRECTIONBITMAP = 0x00200000
_POS_FLAGS_KEEP_RECT = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
_HOST_CLASS_NAME = "FloatingMediaWallpaperHost"
_host_class_registered = False


def _host_wndproc(hwnd, msg, wparam, lparam):
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)


def create_layered_host(progman, x, y, width, height):
    """Creates the layered, click-through child of Progman that the Qt view
    lives in. WS_EX_TRANSPARENT keeps mouse input going to the icons: DefView
    is mostly see-through layered pixels, so clicks on empty desktop would
    otherwise land on us."""
    global _host_class_registered
    instance = win32api.GetModuleHandle(None)
    if not _host_class_registered:
        wc = win32gui.WNDCLASS()
        wc.lpszClassName = _HOST_CLASS_NAME
        wc.lpfnWndProc = _host_wndproc
        wc.hInstance = instance
        wc.hbrBackground = win32gui.GetStockObject(win32con.BLACK_BRUSH)
        win32gui.RegisterClass(wc)
        _host_class_registered = True
    host = win32gui.CreateWindowEx(
        win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_NOACTIVATE,
        _HOST_CLASS_NAME, "",
        win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_CLIPCHILDREN,
        x, y, width, height, progman, 0, instance, None)
    win32gui.SetLayeredWindowAttributes(host, 0, 255, win32con.LWA_ALPHA)
    return host


def _find_child(parent, after, class_name):
    """FindWindowEx that returns 0 instead of raising when nothing matches."""
    try:
        return win32gui.FindWindowEx(parent, after, class_name, None) or 0
    except pywintypes.error:
        return 0


def _find_progman():
    try:
        return win32gui.FindWindow("Progman", None) or 0
    except pywintypes.error:
        return 0


def find_desktop_layout():
    """Reads the current desktop layout. Non-invasive (sends nothing to
    explorer), so it's safe from the periodic check.

    Returns a dict: kind ("raised", "workerw" or "none"), progman, defview,
    and workerw: the WorkerW we'd parent to (classic) or stay above (raised).
    """
    layout = {"kind": "none", "progman": _find_progman(), "defview": 0, "workerw": 0}
    progman = layout["progman"]
    if not progman:
        return layout

    try:
        raised = bool(win32gui.GetWindowLong(progman, win32con.GWL_EXSTYLE)
                      & WS_EX_NOREDIRECTIONBITMAP)
    except pywintypes.error:
        return layout

    if raised:
        defview = _find_child(progman, 0, "SHELLDLL_DefView")
        if defview:
            layout.update(kind="raised", defview=defview,
                          workerw=_find_child(progman, 0, "WorkerW"))
        return layout

    def enum_windows(hwnd, _):
        defview = _find_child(hwnd, 0, "SHELLDLL_DefView")
        if defview:
            layout["defview"] = defview
            layout["workerw"] = _find_child(0, hwnd, "WorkerW")
        return True

    try:
        win32gui.EnumWindows(enum_windows, None)
    except pywintypes.error:
        pass
    if layout["workerw"]:
        layout["kind"] = "workerw"
    return layout


def spawn_desktop_host(progman):
    """Asks explorer to raise the desktop (split the icons from the wallpaper).
    Harmless if it's already raised, but only sent once per explorer instance
    (see DesktopAttachment._spawn_once): sent repeatedly it can disturb
    explorer's window hierarchy."""
    try:
        win32gui.SendMessageTimeout(
            progman, WM_SPAWN_WORKERW, 0xD, 0x1,
            win32con.SMTO_NORMAL | win32con.SMTO_ABORTIFHUNG, 1000
        )
    except pywintypes.error as e:
        print(f"[wallpaper] Progman did not answer the spawn message: {e}")


def dump_workerw_diagnostics():
    """Prints the real window tree behind the desktop. Run via
    --diagnose-workerw. Doesn't start the wallpaper; just reports what's on
    this machine, so a failure can be diagnosed from data."""

    def describe(hwnd):
        ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        flags = [name for name, bit in (("LAYERED", win32con.WS_EX_LAYERED),
                                        ("NOREDIRECTIONBITMAP", WS_EX_NOREDIRECTIONBITMAP))
                 if ex & bit]
        return (f"{hwnd:#x} {win32gui.GetClassName(hwnd)} "
                f"visible={bool(win32gui.IsWindowVisible(hwnd))} "
                f"rect={win32gui.GetWindowRect(hwnd)} {' '.join(flags)}")

    def dump_children(parent, indent):
        child = win32gui.GetWindow(parent, win32con.GW_CHILD)
        while child:
            print(f"{indent}{describe(child)}")
            dump_children(child, indent + "  ")
            child = win32gui.GetWindow(child, win32con.GW_HWNDNEXT)

    def dump_state(title):
        print(f"\n{title}")
        progman = _find_progman()
        if not progman:
            print("  (no Progman window: is explorer.exe running?)")
            return
        print(f"  {describe(progman)}")
        dump_children(progman, "    ")

        def enum_top(hwnd, _):
            # Explorer keeps plenty of hidden, unrelated top-level WorkerWs.
            if (win32gui.GetClassName(hwnd) == "WorkerW"
                    and (win32gui.IsWindowVisible(hwnd)
                         or _find_child(hwnd, 0, "SHELLDLL_DefView"))):
                print(f"  {describe(hwnd)}")
                dump_children(hwnd, "    ")
            return True

        win32gui.EnumWindows(enum_top, None)

    print("=== Desktop window diagnostics ===")
    print(f"Windows build: {sys.getwindowsversion().build}")
    dump_state("BEFORE the spawn message:")
    progman = _find_progman()
    if progman:
        spawn_desktop_host(progman)
        time.sleep(0.5)
    dump_state("AFTER the spawn message:")

    layout = find_desktop_layout()
    print(f"\nDetected layout: {layout['kind']}")
    if layout["kind"] == "raised":
        print("  -> The app attaches in a layered host window under Progman, "
              "between SHELLDLL_DefView and WorkerW.")
    elif layout["kind"] == "workerw":
        print("  -> The app attaches as a child of the WorkerW behind the icons.")
    else:
        print("  -> No known layout: the app stays visible as a normal window.")
    print("=== end diagnostics ===")


class DesktopAttachment:
    """Keeps one native window parented behind the desktop icons.

    The native window can be destroyed under us: when explorer.exe restarts it
    takes its child windows with it, ours included. check() is cheap and never
    sleeps, so it can run from a periodic timer. window_rect is in physical
    screen pixels."""

    # After explorer dies we stay hidden rather than cover the user's apps with
    # a full-screen window. If it hasn't come back by then, show up on top.
    EXPLORER_WAIT_SECONDS = 60

    def __init__(self, widget_factory, window_rect):
        self.widget_factory = widget_factory
        self.widget = widget_factory()
        self.window_rect = window_rect  # (x, y, width, height)
        self.status = "not attached"
        self.parent = 0
        self.kind = "none"
        self.host = 0  # the layered host window (raised layout only)
        self._spawned_for = 0  # the Progman we've already sent the spawn message to
        self._hidden_since = None  # monotonic time, while hidden waiting for explorer

    @property
    def hwnd(self):
        return int(self.widget.winId())

    @property
    def attached(self):
        return bool(self.parent)

    @property
    def hidden(self):
        return self._hidden_since is not None

    def _spawn_once(self, progman):
        if progman and progman != self._spawned_for:
            self._spawned_for = progman
            spawn_desktop_host(progman)
            return True
        return False

    def attach(self, wait=False):
        """Attach behind the icons. wait=True (startup only) polls briefly,
        since explorer can take a moment to set the desktop up. Returns True
        if attached; if not, the window just stays a normal window, because
        visible-but-on-top beats invisible."""
        spawned = self._spawn_once(_find_progman())
        layout = find_desktop_layout()

        # Raised layout: wait for the WorkerW so the z-order can be set up in
        # one go. Classic layout: there's nothing to attach to until it exists.
        if wait and spawned:
            for _ in range(15):
                if layout["workerw"]:
                    break
                time.sleep(0.2)
                layout = find_desktop_layout()

        if layout["kind"] == "none":
            if self.hidden:
                self._mark_detached("hidden, waiting for Explorer to come back")
                return False
            self._mark_detached("no desktop host found")
            print("[wallpaper] Nothing to attach to, staying a normal window. "
                  "Run with --diagnose-workerw for details on this system.")
            return False

        try:
            if layout["kind"] == "raised":
                self._attach_raised(layout)
            else:
                self._attach_classic(layout)
        except pywintypes.error as e:
            self._mark_detached(f"attach failed: {e}")
            print(f"[wallpaper] Could not attach (will retry): {e}")
            return False

        self.kind = layout["kind"]
        self.status = f"behind desktop icons ({self.kind} layout)"
        print(f"[wallpaper] Attached: {self.status}")
        self._stop_hiding()
        return True

    def _set_child_styles(self, hwnd, add_ex=0):
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        style = (style | win32con.WS_CHILD) & ~win32con.WS_POPUP
        win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, style)
        if add_ex:
            ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, ex | add_ex)

    def _place(self, hwnd, parent, insert_after):
        # A child's position is relative to its parent, and the virtual
        # desktop's origin goes negative when a monitor sits left of or above
        # the primary one.
        x, y, w, h = self.window_rect
        cx, cy = win32gui.ScreenToClient(parent, (x, y))
        win32gui.SetWindowPos(hwnd, insert_after, cx, cy, w, h,
                              win32con.SWP_NOACTIVATE | win32con.SWP_FRAMECHANGED)

    def _attach_raised(self, layout):
        progman = layout["progman"]
        x, y, w, h = self.window_rect
        cx, cy = win32gui.ScreenToClient(progman, (x, y))
        if not (self.host and win32gui.IsWindow(self.host)
                and win32gui.GetParent(self.host) == progman):
            self._destroy_host()
            self.host = create_layered_host(progman, cx, cy, w, h)
        win32gui.SetWindowPos(self.host, layout["defview"], cx, cy, w, h, win32con.SWP_NOACTIVATE)

        hwnd = self.hwnd
        self._set_child_styles(hwnd)
        win32gui.SetParent(hwnd, self.host)
        win32gui.SetWindowPos(hwnd, 0, 0, 0, w, h,
                              win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE
                              | win32con.SWP_FRAMECHANGED)
        self._keep_zorder(layout)
        self.parent = self.host

    def _destroy_host(self):
        if self.host:
            try:
                if win32gui.IsWindow(self.host):
                    win32gui.DestroyWindow(self.host)
            except pywintypes.error as e:
                print(f"[wallpaper] Could not destroy host window: {e}")
        self.host = 0

    def _attach_classic(self, layout):
        hwnd, workerw = self.hwnd, layout["workerw"]
        win32gui.SetParent(hwnd, workerw)
        # SetParent alone leaves a popup-styled window, which may not composite
        # as a child, so convert the style and apply it with SWP_FRAMECHANGED.
        self._set_child_styles(hwnd)
        self._place(hwnd, workerw, win32con.HWND_BOTTOM)
        self.parent = workerw

    def _keep_zorder(self, layout):
        """Raised layout: DefView, then our host, then the WorkerW."""
        host, defview, workerw = self.host, layout["defview"], layout["workerw"]
        if win32gui.GetWindow(defview, win32con.GW_HWNDNEXT) != host:
            win32gui.SetWindowPos(host, defview, 0, 0, 0, 0, _POS_FLAGS_KEEP_RECT)
        if workerw and win32gui.GetWindow(host, win32con.GW_HWNDNEXT) != workerw:
            win32gui.SetWindowPos(workerw, win32con.HWND_BOTTOM, 0, 0, 0, 0, _POS_FLAGS_KEEP_RECT)

    def _stop_hiding(self):
        if self.hidden:
            self._hidden_since = None
            self.widget.show()

    def _mark_detached(self, status):
        self.parent = 0
        self.kind = "none"
        self.status = status

    def detach(self, status="on top (by choice)"):
        """Back to an ordinary top-level window, for wallpaper_attach_mode = top."""
        if self.parent:
            try:
                hwnd = self.hwnd
                win32gui.SetParent(hwnd, 0)
                style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
                win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE,
                                       (style | win32con.WS_POPUP) & ~win32con.WS_CHILD)
                x, y, w, h = self.window_rect
                win32gui.SetWindowPos(hwnd, win32con.HWND_TOP, x, y, w, h,
                                      win32con.SWP_NOACTIVATE | win32con.SWP_FRAMECHANGED)
            except pywintypes.error as e:
                print(f"[wallpaper] Could not detach cleanly: {e}")
        self._destroy_host()
        self._mark_detached(status)
        self._stop_hiding()

    def _native_window_alive(self):
        try:
            return bool(win32gui.IsWindow(self.hwnd))
        except pywintypes.error:
            return False

    def _recreate_native_window(self):
        # Qt has no idea its HWND died and keeps handing out the dead handle, so
        # replace the widget. The scene, and so everything on screen, carries on.
        dead_widget, self.widget = self.widget, self.widget_factory()
        dead_widget.deleteLater()
        self._mark_detached("recreating window")
        self._hidden_since = time.monotonic()  # the new widget hasn't been shown
        print("[wallpaper] Native window was destroyed (explorer restart?), recreated it.")

    def check(self):
        """Periodic re-check. Reattaches if explorer restarted or our window
        was orphaned, and restores the z-order if something shuffled it."""
        if not self._native_window_alive():
            self._recreate_native_window()
            self.attach()
            return

        if self.hidden and time.monotonic() - self._hidden_since > self.EXPLORER_WAIT_SECONDS:
            self._mark_detached("no desktop host found")
            print("[wallpaper] Explorer didn't come back, showing as a normal window.")
            self._stop_hiding()

        layout = find_desktop_layout()
        if layout["kind"] == "none":
            return  # explorer is mid-restart: try again next tick

        try:
            current_parent = win32gui.GetParent(self.hwnd)
            if layout["kind"] == "raised":
                in_place = (self.host and current_parent == self.host
                            and win32gui.IsWindow(self.host)
                            and win32gui.GetParent(self.host) == layout["progman"])
            else:
                in_place = current_parent == layout["workerw"]
            if not self.parent or not in_place or self.kind != layout["kind"]:
                self.attach()
            elif self.kind == "raised":
                self._keep_zorder(layout)
        except pywintypes.error:
            pass  # a handle went stale mid-check (e.g. a display change): retry next tick

    def set_window_rect(self, window_rect):
        """The screen layout changed: refit to the new virtual desktop."""
        self.window_rect = window_rect
        x, y, w, h = window_rect
        try:
            if self.host:
                cx, cy = win32gui.ScreenToClient(win32gui.GetParent(self.host), (x, y))
                win32gui.SetWindowPos(self.host, 0, cx, cy, w, h,
                                      win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
                win32gui.SetWindowPos(self.hwnd, 0, 0, 0, w, h,
                                      win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
            elif self.parent:
                self._place(self.hwnd, self.parent, win32con.HWND_BOTTOM)
            else:
                self.widget.setGeometry(x, y, w, h)
        except pywintypes.error as e:
            print(f"[wallpaper] Could not refit window: {e}")

    def restore_desktop(self):
        """On exit. The raised layout just needs our host gone. The classic
        layout's WorkerW keeps showing our last frame
        until the wallpaper is redrawn. Not for the raised layout, where this
        same call would destroy its WorkerW."""
        self._destroy_host()
        if self.kind == "workerw":
            try:
                ctypes.windll.user32.SystemParametersInfoW(
                    win32con.SPI_SETDESKWALLPAPER, 0, None, win32con.SPIF_UPDATEINIFILE)
            except Exception as e:
                print(f"[wallpaper] Could not redraw the wallpaper: {e}")


_DWMWA_CLOAKED = 14
_SHELL_CLASSES = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "WorkerW"}


def _window_is_cloaked(hwnd):
    """UWP apps and windows on other virtual desktops are "visible" to
    IsWindowVisible while DWM hides them."""
    value = ctypes.c_int(0)
    result = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        ctypes.c_void_p(hwnd), _DWMWA_CLOAKED, ctypes.byref(value), ctypes.sizeof(value))
    return result == 0 and value.value != 0


def _window_blocks_view(hwnd):
    """Whether a top-level window is opaque enough to count as hiding what's
    behind it. When unsure, it doesn't: wrongly pausing a visible wallpaper is
    worse than animating a hidden one."""
    if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
        return False
    if win32gui.GetClassName(hwnd) in _SHELL_CLASSES or _window_is_cloaked(hwnd):
        return False
    ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    if ex & win32con.WS_EX_TRANSPARENT:
        return False  # click-through overlay
    if ex & win32con.WS_EX_LAYERED:
        try:
            _key, alpha, flags = win32gui.GetLayeredWindowAttributes(hwnd)
        except pywintypes.error:
            return False  # per-pixel alpha: could be anything
        if flags & win32con.LWA_COLORKEY or (flags & win32con.LWA_ALPHA and alpha < 255):
            return False
    return True


def desktop_is_covered():
    """True if windows fully hide the work area of every monitor. Walks the
    z-order from the top, stopping at the desktop. Cheap enough for a timer."""
    remaining = [win32api.GetMonitorInfo(m[0])["Work"] for m in win32api.EnumDisplayMonitors()]
    own_pid = os.getpid()

    def visit(hwnd, _):
        if win32gui.GetClassName(hwnd) == "Progman":
            return False  # everything below this is behind the wallpaper anyway
        if win32process.GetWindowThreadProcessId(hwnd)[1] == own_pid or not _window_blocks_view(hwnd):
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        remaining[:] = [w for w in remaining
                        if not (left <= w[0] and top <= w[1] and right >= w[2] and bottom >= w[3])]
        return bool(remaining)

    try:
        win32gui.EnumWindows(visit, None)
    except pywintypes.error:
        # EnumWindows reports a callback's early stop as an "error"; a window
        # vanishing mid-walk lands here too, and the next check sorts that out.
        pass
    return not remaining


# --------------------------------------------------------------------------
# Image decoding. Reading a large photo takes long enough to visibly stall the
# animation, so everything here runs on the worker pool below and uses QImage,
# which, unlike QPixmap, is safe off the GUI thread. The GUI thread only does
# the fast final QPixmap.fromImage.
# --------------------------------------------------------------------------
_media_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="media")
MAX_SOURCE_PIXELS = 200_000_000  # don't decode absurd/corrupt images into RAM


MAX_GIF_PIXELS = 16_000_000  # QMovie decodes every frame at full size, on the GUI thread


def image_kind(path):
    """What an image file really is, from its first bytes: "jpeg", "png", "bmp",
    "gif", "webp" or "". Left to itself, Qt goes by the content too, but for every
    format it knows. An SVG named photo.jpg can make it open other files and
    network addresses."""
    with open(path, "rb") as file:
        head = file.read(12)
    for kind, start in (("jpeg", b"\xff\xd8\xff"), ("png", b"\x89PNG\r\n\x1a\n"), ("gif", b"GIF87a"),
                        ("gif", b"GIF89a"), ("bmp", b"BM")):
        if head.startswith(start):
            return kind
    return "webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else ""


def _open_reader(path, kind):
    """A reader for that one format, and no other."""
    reader = QImageReader(str(path), kind.encode())
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(True)  # respect EXIF rotation
    return reader


def _webp_size(head):
    """Width and height from a WebP file's first 30 bytes."""
    if len(head) < 30:
        return 0, 0
    if head[12:16] == b"VP8X":
        return 1 + int.from_bytes(head[24:27], "little"), 1 + int.from_bytes(head[27:30], "little")
    if head[12:16] == b"VP8L":
        bits = int.from_bytes(head[21:25], "little")
        return 1 + (bits & 0x3FFF), 1 + (bits >> 14 & 0x3FFF)
    return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF


def _read_webp(path):
    """Through OpenCV. The WebP code in PyQt5's Qt (5.15.2) dates from before the
    fix for CVE-2023-4863, where a crafted picture can run code."""
    with open(path, "rb") as file:
        width, height = _webp_size(file.read(30))
    if not 0 < width * height <= MAX_SOURCE_PIXELS:
        return QImage()
    # Not cv2.imread: it can't open paths with non-English characters.
    pixels = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)
    if pixels is None or pixels.dtype != np.uint8 or pixels.ndim != 3 or pixels.shape[2] not in (3, 4):
        return QImage()
    height, width, channels = pixels.shape
    layout = QImage.Format_ARGB32 if channels == 4 else QImage.Format_BGR888
    return QImage(pixels.data, width, height, pixels.strides[0], layout).copy()  # detach from the array


def read_image(path, width, height):
    """Worker thread. A null image if it can't be read. See _read_at_most."""
    kind = image_kind(path)
    if kind == "webp":
        return _read_webp(path)
    return _read_at_most(_open_reader(path, kind), width, height) if kind else QImage()


def _read_at_most(reader, width, height):
    """Reads an image, letting the decoder shrink it on the way when it's far
    bigger than needed. JPEG in particular skips most of its work that way, so
    a 12 MP photo for a 340 px item costs a fraction of a full decode. Twice
    the target leaves the final smooth scale something good to work from."""
    size = reader.size()
    if not size.isValid() or not 0 < size.width() * size.height() <= MAX_SOURCE_PIXELS:
        return QImage()
    shrink = min(size.width() / (width * 2), size.height() / (height * 2))
    if shrink > 1:
        reader.setScaledSize(size / shrink)
    return reader.read()


def round_image(image: QImage, radius: int) -> QImage:
    """Bake rounded corners into an image, once per image rather than per frame."""
    if image.isNull() or radius <= 0:
        return image
    rounded = QImage(image.size(), QImage.Format_ARGB32_Premultiplied)
    rounded.fill(Qt.transparent)
    painter = QPainter(rounded)
    painter.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, image.width(), image.height()), radius, radius)
    painter.setClipPath(path)
    painter.drawImage(0, 0, image)
    painter.end()
    return rounded


def rounded_alpha_mask(width, height, radius):
    """An 8-bit alpha mask for rounded corners, so video frames can get them
    without a QPainter pass per frame. None if there's nothing to round."""
    if radius <= 0:
        return None
    mask = QImage(width, height, QImage.Format_Grayscale8)
    mask.fill(0)
    painter = QPainter(mask)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(255, 255, 255))
    painter.drawRoundedRect(QRectF(0, 0, width, height), radius, radius)
    painter.end()
    return _image_as_array(mask, 1).reshape(height, width).copy()


def _image_as_array(image, channels):
    """A numpy view of an image's pixels, without its row padding."""
    bits = image.constBits()
    bits.setsize(image.byteCount())
    rows = np.frombuffer(bits, np.uint8).reshape(image.height(), image.bytesPerLine())
    return rows[:, :image.width() * channels]


def true_blur(image: QImage, radius: float) -> QImage:
    """A real, smooth Gaussian blur, the "frosted glass" look (not the
    shrink-and-enlarge trick, which just looks low-resolution). Baked once per
    image on a worker thread. Reflected edges keep panel seams from darkening."""
    if image.isNull() or radius <= 0:
        return image
    source = image.convertToFormat(QImage.Format_RGB32)
    # Height x width x channels: on a flat row of bytes, the blur would average
    # each pixel's blue, green and red together and turn the image grey.
    pixels = _image_as_array(source, 4).reshape(source.height(), source.width(), 4)
    blurred = cv2.GaussianBlur(pixels, (0, 0), sigmaX=radius / 2.0,
                               borderType=cv2.BORDER_REFLECT)
    result = QImage(blurred.data, source.width(), source.height(),
                    source.width() * 4, QImage.Format_RGB32)
    return result.copy()  # detach from the numpy buffer


def photo_caption_text(path, mode):
    """The caption for a file. Only ever drawn as plain text."""
    path = Path(path)
    if mode == "filename":
        return path.stem
    if mode == "folder":
        return path.parent.name
    if mode == "date":
        # Cameras and phones usually put the capture date in the name, which
        # survives copying; the file's own date often doesn't.
        match = re.search(r"(?<!\d)((?:19|20)\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)", path.name)
        try:
            when = (datetime(*map(int, match.groups())) if match
                    else datetime.fromtimestamp(os.path.getmtime(path)))
            return f"{when:%B} {when.day}, {when.year}"
        except (ValueError, OSError):
            return ""
    return ""


class PhotoFrame:
    """A frame baked for one photo size: a canvas with a hole, plus where the
    photo goes. Building it is the costly part; putting a photo in is a copy.
    Safe off the GUI thread: it only paints on QImages."""

    INSETS = {  # sides, top, bottom, in units of 3% of the photo's long side
        "none": (0, 0, 0), "border": (0.5, 0.5, 0.5), "mat": (2.5, 2.5, 2.5),
        "polaroid": (1.5, 1.5, 6.5), "film": (0.8, 3.5, 3.5), "wood": (2.5, 2.5, 2.5),
        "gold": (3, 3, 3), "tape": (1.2, 2.5, 1.2),
    }
    CAPTION_BOTTOM = {"mat": 5.0, "tape": 4.5}

    def __init__(self, width, height, frame, caption=""):
        self.style = frame["style"]
        self.radius = frame["radius"] if self.style in ("none", "border") else 0
        self.photo_size = (width, height)
        self.color = QColor(frame["color"])
        unit = max(width, height) * 0.03 * frame["thickness"] / 100.0
        self.caption = caption
        side, top, bottom = self.INSETS[self.style]
        if caption and self.style in self.CAPTION_BOTTOM:
            bottom = self.CAPTION_BOTTOM[self.style]
        self.side, self.top, self.bottom = (round(side * unit), round(top * unit), round(bottom * unit))
        self.margin = max(8, round(max(width, height) * 0.05)) if frame["shadow"] else 0
        self.frame_w = width + self.side * 2
        self.frame_h = height + self.top + self.bottom
        self.inner_x = self.margin + self.side
        self.inner_y = self.margin + self.top
        self.canvas = self._build(unit, bool(frame["shadow"]))

    def _build(self, unit, shadow):
        full_w, full_h = self.frame_w + self.margin * 2, self.frame_h + self.margin * 2
        canvas = QImage(full_w, full_h, QImage.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.transparent)
        outer_radius = self.radius + self.side if self.radius else (3 if self.style != "film" else 2)
        if shadow:
            self._paint_shadow(canvas, outer_radius)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.translate(self.margin, self.margin)
        if self.style != "none":
            self._paint_style(painter, unit, outer_radius)
        painter.end()
        return canvas

    def _paint_shadow(self, canvas, radius):
        offset = max(2, self.margin // 4)
        size = canvas.width(), canvas.height()
        alpha = np.zeros((size[1], size[0]), np.uint8)
        mask = rounded_alpha_mask(self.frame_w, self.frame_h, radius)
        top = min(self.margin + offset, size[1] - self.frame_h)
        alpha[top:top + self.frame_h, self.margin:self.margin + self.frame_w] = (
            mask if mask is not None else 255)
        alpha = cv2.GaussianBlur(alpha, (0, 0), sigmaX=max(2.0, self.margin / 2.5))
        shadow = np.zeros((size[1], size[0], 4), np.uint8)
        shadow[:, :, 3] = (alpha * 0.55).astype(np.uint8)  # premultiplied black
        painter = QPainter(canvas)
        painter.drawImage(0, 0, QImage(shadow.data, size[0], size[1], size[0] * 4,
                                       QImage.Format_ARGB32_Premultiplied))
        painter.end()

    def _paint_style(self, p, unit, radius):
        rect = QRectF(0, 0, self.frame_w, self.frame_h)
        hole = QRectF(self.side, self.top, *self.photo_size)
        p.setPen(Qt.NoPen)
        if self.style == "film":
            p.setBrush(QColor(18, 18, 18))
            p.drawRoundedRect(rect, radius, radius)
            hole_h = max(3.0, unit * 1.6)
            hole_w = hole_h * 0.75
            pitch = hole_w * 2.2
            p.setBrush(QColor(235, 235, 225))
            for y in (self.top / 2 - hole_h / 2, self.frame_h - self.bottom / 2 - hole_h / 2):
                x = pitch / 2
                while x + hole_w < self.frame_w:
                    p.drawRoundedRect(QRectF(x, y, hole_w, hole_h), 1, 1)
                    x += pitch
            return
        if self.style in ("wood", "gold"):
            gradient = QLinearGradient(0, 0, self.frame_w, self.frame_h)
            stops = (((0, "#6b4226"), (0.35, "#8a5a35"), (0.7, "#5c3820"), (1, "#7a4e2d"))
                     if self.style == "wood" else
                     ((0, "#8a6a1f"), (0.3, "#e8cf7a"), (0.55, "#a8842c"), (0.8, "#f0dc95"), (1, "#7d5f1a")))
            for at, colour in stops:
                gradient.setColorAt(at, QColor(colour))
            p.setBrush(QBrush(gradient))
            p.drawRoundedRect(rect, radius, radius)
            # A bevel, and a dark line where the photo sits.
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 60), max(1.0, unit * 0.15)))
            p.drawRect(rect.adjusted(unit * 0.6, unit * 0.6, -unit * 0.6, -unit * 0.6))
            p.setPen(QPen(QColor(0, 0, 0, 170), max(1.0, unit * 0.25)))
            p.drawRect(hole.adjusted(-unit * 0.12, -unit * 0.12, unit * 0.12, unit * 0.12))
            return

        p.setBrush(self.color)
        p.drawRoundedRect(rect, radius, radius)
        if self.style == "mat":
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 90), 1))
            p.drawRect(hole.adjusted(-1, -1, 1, 1))
            p.setPen(QPen(QColor(30, 30, 30), max(1.0, unit * 0.2)))
            p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
        if self.caption and self.style in ("polaroid", "mat", "tape"):
            self._paint_caption(p, unit)

    def _paint_caption(self, p, unit):
        area = QRectF(self.side, self.top + self.photo_size[1], self.photo_size[0], self.bottom)
        font = QFont("Segoe Print" if self.style in ("polaroid", "tape") else "Segoe UI")
        font.setPixelSize(max(9, round(area.height() * (0.34 if self.style == "polaroid" else 0.42))))
        p.setFont(font)
        # Dark text on a light frame, light on a dark one.
        p.setPen(QColor(50, 50, 50) if self.color.lightness() > 110 else QColor(235, 235, 235))
        text = QFontMetrics(font).elidedText(self.caption, Qt.ElideMiddle, int(area.width()))
        p.drawText(area, Qt.AlignCenter | Qt.TextSingleLine, text)

    def apply(self, photo: QImage) -> QImage:
        result = self.canvas.copy()
        painter = QPainter(result)
        painter.drawImage(self.inner_x, self.inner_y, round_image(photo, self.radius))
        if self.style == "tape":
            self._paint_tape(painter)
        painter.end()
        return result

    def _paint_tape(self, p):
        p.setRenderHint(QPainter.Antialiasing)
        width, height = self.frame_w * 0.34, max(8.0, self.top * 1.25)
        p.translate(self.margin + self.frame_w / 2, self.margin + self.top * 0.55)
        p.rotate(-3)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(238, 226, 170, 190))
        p.drawRect(QRectF(-width / 2, -height / 2, width, height))


def frame_is_active(frame):
    return bool(frame) and (frame["style"] != "none" or frame["shadow"])


def finish_photo(image, caption, radius, frame, angle=0.0):
    """Corners, frame and tilt, baked into one image."""
    if frame_is_active(frame):
        result = PhotoFrame(image.width(), image.height(), frame, caption).apply(image)
    else:
        result = round_image(image, radius)
    if angle:
        result = result.convertToFormat(QImage.Format_ARGB32_Premultiplied).transformed(
            QTransform().rotate(angle), Qt.SmoothTransformation)
    return result


def decode_floating_image(path, max_dim, radius, frame=None):
    """Worker thread. Returns a finished QImage, or a null one on failure."""
    image = read_image(path, max_dim, max_dim)
    if image.isNull():
        return image
    image = image.scaled(max_dim, max_dim, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    frame = frame or {}
    tilt = frame.get("tilt", 0)
    angle = random.uniform(-tilt, tilt) if tilt else 0.0
    caption = photo_caption_text(path, frame.get("caption", "none")) if frame else ""
    return finish_photo(image, caption, radius, frame, angle)


def _soft_backdrop(filled, width, height, blur):
    """A heavily blurred, slightly dimmed copy to sit behind a whole photo. At
    this strength no detail survives, so a quarter-size blur looks the same
    and costs a fraction of a full one."""
    small = filled.scaled(max(1, width // 4), max(1, height // 4),
                          Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    back = true_blur(small, max(blur, 30) / 4.0).scaled(
        width, height, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
    ).convertToFormat(QImage.Format_RGB32)
    painter = QPainter(back)
    painter.fillRect(back.rect(), QColor(0, 0, 0, 70))
    painter.end()
    return back


def decode_background_image(path, width, height, blur, fit="fill", exact=False):
    """Worker thread. Scale to final on-screen size FIRST, then blur: that's
    faster, and keeps the blur radius meaningful at displayed size. exact crops
    to the screen, for panels that stay still."""
    image = read_image(path, width, height)
    if image.isNull():
        return image
    filled = image.scaled(width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    if exact or fit == "fit":
        filled = filled.copy((filled.width() - width) // 2, (filled.height() - height) // 2,
                             width, height)
    if fit == "fit":
        result = _soft_backdrop(filled, width, height, blur)
        photo = image.scaled(width, height, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        painter = QPainter(result)
        painter.drawImage((width - photo.width()) // 2, (height - photo.height()) // 2, photo)
        painter.end()
        return result
    return true_blur(filled, blur)


def build_tray_icon():
    """Draw a simple icon ourselves instead of relying on a system theme
    icon (some Windows theme/DPI combos render SP_* standard icons blank,
    which makes the tray entry exist but look invisible)."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(draw_app_icon(size)))
    return icon


def draw_app_icon(size):
    """A tilted polaroid of a sunset, the app's icon."""
    image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(size / 2, size / 2)
    p.rotate(-8)
    p.scale(size / 32.0, size / 32.0)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255))
    p.drawRoundedRect(QRectF(-12.5, -14.5, 25, 29), 2, 2)
    sky = QLinearGradient(0, -12, 0, 6)
    sky.setColorAt(0, QColor("#3a6ff0"))
    sky.setColorAt(1, QColor("#ff9a5a"))
    p.setBrush(QBrush(sky))
    p.drawRect(QRectF(-10.5, -12.5, 21, 19))
    p.setBrush(QColor("#ffe27a"))
    p.drawEllipse(QPointF(3.5, -3.5), 3.5, 3.5)
    p.setBrush(QColor("#2b3a67"))
    hills = QPainterPath(QPointF(-10.5, 6.5))
    hills.lineTo(-10.5, 1)
    hills.quadTo(-4, -4, 1, 2)
    hills.quadTo(6, -1, 10.5, 2)
    hills.lineTo(10.5, 6.5)
    hills.closeSubpath()
    p.drawPath(hills)
    p.end()
    return image


# --------------------------------------------------------------------------
# Resource governor — a runtime-only overlay that can throttle the
# wallpaper under battery or high-CPU conditions. Never touches the
# user's saved config.txt; it just caps what's actually rendered based on
# the raw cfg values. Checked periodically (every few seconds), never
# per-frame, so it doesn't add per-tick overhead.
# --------------------------------------------------------------------------
class ResourceGovernor:
    def __init__(self, cfg):
        self.cfg = cfg
        self._proc = None
        self.battery_active = False
        self.cpu_throttled = False
        self._fps_scale = 1.0

        if psutil is None:
            print("[governor] psutil not installed — CPU limiting and "
                  "battery saver are disabled (everything else works fine).")
            return
        try:
            self._proc = psutil.Process()
            self._proc.cpu_percent(interval=None)  # prime the internal counter
        except Exception as e:
            print(f"[governor] psutil available but failed to initialize: {e}")
            self._proc = None

    def check(self):
        """Call periodically (every few seconds) — never every frame."""
        if psutil is None:
            return

        # --- Battery saver ---
        self.battery_active = False
        if self.cfg.get("battery_saver_enabled", True):
            try:
                batt = psutil.sensors_battery()
                if batt is not None and not batt.power_plugged:
                    self.battery_active = True
            except Exception:
                pass

        # --- CPU limiter ---
        limit = self.cfg.get("cpu_limit_percent", 0) or 0
        if limit > 0 and self._proc is not None:
            try:
                usage = self._proc.cpu_percent(interval=None)
                if usage > limit:
                    self._fps_scale = max(0.2, self._fps_scale * 0.8)
                else:
                    self._fps_scale = min(1.0, self._fps_scale * 1.1)
                self.cpu_throttled = self._fps_scale < 0.99
            except Exception:
                pass
        else:
            self._fps_scale = 1.0
            self.cpu_throttled = False

    def effective_fps(self):
        base = self.cfg.get("fps", 30)
        if self.battery_active:
            base = min(base, self.cfg.get("battery_saver_fps", 15))
        return max(5, int(base * self._fps_scale))

    def effective_item_count(self):
        base = self.cfg.get("item_count", 14)
        if self.battery_active:
            base = min(base, self.cfg.get("battery_saver_item_count", 6))
        return max(1, int(base))

    def background_allowed(self):
        return bool(self.cfg.get("enable_background", False)) and not self.battery_active

    def videos_allowed(self):
        return bool(self.cfg.get("enable_videos", False)) and not self.battery_active

    def audio_visualizer_allowed(self):
        return bool(self.cfg.get("enable_audio_visualizer", False)) and not self.battery_active


# --------------------------------------------------------------------------
# Audio visualizer — captures system audio via WASAPI loopback (the
# 'soundcard' library: pure Python/ctypes, no compiled C extension, chosen
# specifically to avoid the wheel/build-toolchain pain other native deps
# in this app have caused) and renders a small bar-style spectrum.
# Capture runs on a background thread; the main thread only ever reads
# the latest buffer snapshot, never blocks on audio I/O.
# --------------------------------------------------------------------------
class AudioVisualizer:
    MIN_CEILING = 0.05  # so silence stays flat instead of amplifying noise
    DEVICE_CHECK_SECONDS = 5
    RETRY_SECONDS = 10

    def __init__(self):
        self._lock = threading.Lock()
        self._buffer = None
        self._thread = None
        self._stop_flag = None
        self._error_printed = False
        self._window = None
        self._retry_at = 0.0
        # Adaptive ceiling used to normalize bar heights: jumps up
        # instantly to capture a new peak, then decays slowly. Without
        # this, normalizing each frame by *that frame's own* peak means
        # whichever bin is loudest is always stretched to 100% height —
        # every frame looks maxed out regardless of actual volume, and
        # you lose all sense of dynamics.
        self._ceiling = self.MIN_CEILING
        self._edges = None
        self._edges_key = None
        self._weights = None
        self._levels = None

    def start(self):
        if (self._thread is not None and self._thread.is_alive()) or time.monotonic() < self._retry_at:
            return
        # One stop flag per thread: a thread that's still winding down can't
        # be revived by a later start() clearing a shared flag.
        self._stop_flag = threading.Event()
        self._thread = threading.Thread(target=self._capture_loop, args=(self._stop_flag,),
                                        daemon=True)
        self._thread.start()

    def stop(self):
        if self._stop_flag is not None:
            self._stop_flag.set()
        self._thread = None  # daemon thread exits on its own; never block the UI waiting on it
        with self._lock:
            self._buffer = None

    def _capture_loop(self, stop_flag):
        # COM is per-thread, and soundcard initializes it only on its first
        # import, treating "already initialized" as a fatal error. So the first
        # capture thread leaves it to soundcard, and every later one (pausing
        # and resuming starts a new one) does it for itself.
        own_com = "soundcard" in sys.modules
        if own_com:
            pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        try:
            # Imported here, not at module level: importing soundcard runs
            # CoInitializeEx(MULTITHREADED) on the calling thread, which would
            # conflict with the single-threaded COM Qt needs on the GUI thread
            # (the native file dialog, for one). It also saves its load time
            # for everyone with the visualizer off.
            import soundcard as sc
            speaker = sc.default_speaker()
            mic = sc.get_microphone(speaker.name, include_loopback=True)
            next_check = time.monotonic() + self.DEVICE_CHECK_SECONDS
            with mic.recorder(samplerate=44100, channels=1) as recorder:
                while not stop_flag.is_set():
                    if time.monotonic() > next_check:
                        if sc.default_speaker().id != speaker.id:
                            return  # sound moved to another device: start() opens that one
                        next_check = time.monotonic() + self.DEVICE_CHECK_SECONDS
                    data = recorder.record(numframes=1024)
                    mono = data[:, 0] if data.ndim > 1 else data
                    with self._lock:
                        if not stop_flag.is_set():
                            self._buffer = mono
                    self._error_printed = False
        except Exception as e:
            # Often just headphones being unplugged, so try again in a while.
            if not self._error_printed:
                print(f"[audio] Can't listen to the sound right now, will keep trying: {e}")
                self._error_printed = True
            self._retry_at = time.monotonic() + self.RETRY_SECONDS
            with self._lock:
                if not stop_flag.is_set():
                    self._buffer = None  # or the bars would stay frozen
        finally:
            if own_com:
                pythoncom.CoUninitialize()

    def _frequency_edges(self, spectrum_size, half_n):
        """Log-spaced, the way we hear: with even spacing nearly all the action
        lands in the first few bars. The highs are boosted, since there's far
        less energy up there."""
        key = (spectrum_size, half_n)
        if key != self._edges_key:
            self._edges_key = key
            edges = np.geomspace(1, spectrum_size, half_n + 1)
            edges = np.maximum.accumulate(np.round(edges).astype(int))
            self._edges = edges
            self._weights = np.linspace(1.0, 4.0, half_n)
            self._levels = None
        return self._edges

    def get_bars(self, dt, count=32, smoothing=0.6):
        """Returns `count` floats in [0, 1], mirrored so the low/bass end of the
        spectrum sits in the center and tapers outward toward the edges. This
        is a fixed mirror by frequency, not a per-frame sort by loudness (which
        would look chaotic). Heights are normalized against a slowly-adapting
        ceiling (see __init__). Bars jump up at once and fall back at a rate
        set by smoothing. Returns None if there's no data yet."""
        with self._lock:
            buf = self._buffer
        if buf is None or len(buf) == 0:
            return None
        try:
            if self._window is None or len(self._window) != len(buf):
                self._window = np.hanning(len(buf))
            spectrum = np.abs(np.fft.rfft(buf * self._window))
            half_n = max(2, count // 2)
            edges = self._frequency_edges(len(spectrum), half_n)
            half = np.array([spectrum[a:max(a + 1, b)].mean() for a, b in zip(edges[:-1], edges[1:])])
            half = half * self._weights

            current_peak = float(half.max())
            if current_peak > self._ceiling:
                self._ceiling = current_peak  # snap up immediately for a new loud peak
            else:
                # Relax back down over a couple of seconds so a loud
                # moment doesn't permanently flatten the graph, but the
                # ceiling doesn't chase every instantaneous dip either.
                # (0.985 per frame at 30 fps, whatever the redraw rate is.)
                self._ceiling = max(self.MIN_CEILING, self._ceiling * 0.985 ** (dt * 30))

            levels = np.minimum(1.0, half / self._ceiling)
            if self._levels is not None and len(self._levels) == len(levels):
                levels = np.maximum(levels, self._levels * smoothing ** (dt * 30))
            self._levels = levels
            half = levels.tolist()
            return list(reversed(half)) + half
        except Exception:
            return None


ROUND_VISUALIZERS = ("circle", "ring")


def _visualizer_brush(cfg, width, height, style):
    mode = cfg.get("audio_visualizer_color_mode", "solid")
    first = QColor(cfg.get("audio_visualizer_color", "#3aa0ff"))
    second = QColor(cfg.get("audio_visualizer_color2", "#c04cff"))
    if mode == "solid":
        return QBrush(first)
    center = QPointF(width / 2, height / 2)
    if mode == "rainbow":
        gradient = (QConicalGradient(center, 90) if style in ROUND_VISUALIZERS
                    else QLinearGradient(0, 0, width, 0))
        for i in range(13):
            gradient.setColorAt(i / 12, QColor.fromHsv(i * 30 % 360, 220, 255))
        return QBrush(gradient)
    if style in ROUND_VISUALIZERS:
        gradient = QRadialGradient(center, min(width, height) / 2)
        gradient.setColorAt(0.5, first)
        gradient.setColorAt(1.0, second)
    else:
        gradient = QLinearGradient(0, 0, width, 0)
        gradient.setColorAt(0.0, second)
        gradient.setColorAt(0.5, first)
        gradient.setColorAt(1.0, second)
    return QBrush(gradient)


def _smooth_closed_path(points):
    path = QPainterPath()
    if not points:
        return path
    n = len(points)
    start = (points[-1] + points[0]) / 2
    path.moveTo(start)
    for i in range(n):
        path.quadTo(points[i], (points[i] + points[(i + 1) % n]) / 2)
    path.closeSubpath()
    return path


def render_visualizer(bars, width, height, cfg):
    """Paints one frame on a transparent pixmap. Also used by the Settings preview."""
    style = cfg.get("audio_visualizer_style", "bars")
    glow = bool(cfg.get("audio_visualizer_glow", False))
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    brush = _visualizer_brush(cfg, width, height, style)
    n = max(1, len(bars))
    passes = [(0.22, 2.6), (1.0, 1.0)] if glow else [(1.0, 1.0)]

    if style in ROUND_VISUALIZERS:
        cx, cy = width / 2, height / 2
        outer = min(width, height) / 2 - 2
        inner = outer * 0.52
        depth = outer - inner
        unit = max(1.0, outer / 90.0)
        if style == "circle":
            pen_width = max(1.5, min(2 * math.pi * inner / n * 0.6, 8 * unit))
            for opacity, spread in passes:
                p.setOpacity(opacity)
                p.setPen(QPen(brush, pen_width * spread, Qt.SolidLine, Qt.RoundCap))
                for i, v in enumerate(bars):
                    a = 2 * math.pi * i / n - math.pi / 2
                    dx, dy = math.cos(a), math.sin(a)
                    length = max(0.02, v) * depth * 0.92
                    p.drawLine(QPointF(cx + dx * inner, cy + dy * inner),
                               QPointF(cx + dx * (inner + length), cy + dy * (inner + length)))
        else:  # ring: one smooth outline that swells with the music, and its reflection
            def ring(sign):
                return [QPointF(cx + math.cos(a) * (inner + sign * v * depth * 0.8),
                                cy + math.sin(a) * (inner + sign * v * depth * 0.8))
                        for a, v in ((2 * math.pi * i / n - math.pi / 2, v)
                                     for i, v in enumerate(bars))]
            outer_path, inner_path = _smooth_closed_path(ring(1)), _smooth_closed_path(ring(-0.45))
            for opacity, spread in passes:
                p.setOpacity(opacity)
                p.setPen(QPen(brush, 2.5 * unit * spread))
                p.setBrush(Qt.NoBrush)
                p.drawPath(outer_path)
                p.setOpacity(opacity * 0.55)
                p.drawPath(inner_path)
    elif style == "wave":
        mid = height / 2
        amp = height / 2 - 4
        step = width / max(1, n - 1)
        unit = max(1.0, height / 60.0)

        def wave(sign):
            path = QPainterPath(QPointF(0, mid + sign * bars[0] * amp))
            for i in range(1, n):
                x0, x1 = (i - 1) * step, i * step
                y0, y1 = mid + sign * bars[i - 1] * amp, mid + sign * bars[i] * amp
                path.cubicTo(QPointF((x0 + x1) / 2, y0), QPointF((x0 + x1) / 2, y1), QPointF(x1, y1))
            return path
        top, bottom = wave(-1), wave(1)
        for opacity, spread in passes:
            p.setOpacity(opacity)
            p.setPen(QPen(brush, 2.5 * unit * spread, Qt.SolidLine, Qt.RoundCap))
            p.drawPath(top)
            p.setOpacity(opacity * 0.6)
            p.drawPath(bottom)
    else:  # bars, mirror
        gap = max(1.0, width / n * 0.18)
        bar_w = max(1.0, (width - gap * (n + 1)) / n)
        p.setPen(Qt.NoPen)
        p.setBrush(brush)
        mirrored = style == "mirror"
        for opacity, spread in passes:
            p.setOpacity(opacity)
            extra = (spread - 1) * bar_w * 0.4
            for i, v in enumerate(bars):
                x = gap + i * (bar_w + gap)
                radius = min(bar_w / 2, 4.0)
                if mirrored:
                    bh = max(2.0, v * (height - 6))
                    y = (height - bh) / 2
                else:
                    bh = max(2.0, v * (height - 6))
                    y = height - bh
                p.drawRoundedRect(QRectF(x - extra, y - extra, bar_w + extra * 2, bh + extra * 2),
                                  radius, radius)
    p.end()
    return pixmap


def visualizer_size(cfg):
    """Width and height in pixels, for the current style and size."""
    scale = max(0.1, (cfg.get("audio_visualizer_size", 100) or 100) / 100.0)
    if cfg.get("audio_visualizer_style", "bars") in ROUND_VISUALIZERS:
        side = max(40, int(AudioVisualizerItem.BASE_DIAMETER * scale))
        return side, side
    return (max(50, int(AudioVisualizerItem.BASE_WIDTH * scale)),
            max(20, int(AudioVisualizerItem.BASE_HEIGHT * scale)))


class AudioVisualizerItem(QGraphicsPixmapItem):
    BASE_WIDTH = 600
    BASE_HEIGHT = 120
    BASE_DIAMETER = 320

    def __init__(self, visualizer: AudioVisualizer, cfg):
        super().__init__()
        self.visualizer = visualizer
        self.cfg = cfg
        self.width_px, self.height_px = 0, 0
        self.setZValue(50)  # always on top of floating items
        self.setAcceptedMouseButtons(Qt.NoButton)

    def apply_config(self, area: QRectF):
        """Size, opacity and position, kept inside `area`: the part of the
        screen the taskbar doesn't cover."""
        self.setOpacity(self.cfg.get("audio_visualizer_opacity", 85) / 100.0)
        width, height = visualizer_size(self.cfg)
        if (width, height) != (self.width_px, self.height_px):
            self.width_px, self.height_px = width, height
            blank = QPixmap(width, height)
            blank.fill(Qt.transparent)
            self.setPixmap(blank)
        # 0 and 100 mean flush with the edges, whatever the size.
        x = area.left() + (area.width() - width) * self.cfg.get("audio_visualizer_x", 50) / 100.0
        y = area.top() + (area.height() - height) * self.cfg.get("audio_visualizer_y", 100) / 100.0
        self.setPos(round(max(area.left(), x)), round(max(area.top(), y)))

    def redraw(self, dt):
        count = self.cfg.get("audio_visualizer_bars", 32)
        smoothing = self.cfg.get("audio_visualizer_smoothing", 60) / 100.0
        # No sound yet still draws the resting shape, so you can see where it is.
        bars = self.visualizer.get_bars(dt, count, smoothing) or [0.0] * count
        self.setPixmap(render_visualizer(bars, self.width_px, self.height_px, self.cfg))


# --------------------------------------------------------------------------
# Floating items
# --------------------------------------------------------------------------
class FloatingItem(QGraphicsPixmapItem):
    """One file on screen, moving by its layer's "motion". Positions are tracked
    as floats but drawn on whole pixels: a fractional position would make Qt
    resample the pixmap every frame, instead of a plain copy."""

    ON_SCREEN_MOTIONS = ("bounce", "fade")

    def __init__(self, path: Path, layer: dict, corner_radius: int = 0):
        super().__init__()
        self.layer = layer
        self.path = path
        self.corner_radius = corner_radius
        self._has_entered = False
        self.exited = False
        self.failed = False  # set True if this should be swapped for a static image
        self._x = self._y = self.vx = self.vy = 0.0
        self.motion = layer.get("motion", "drift")
        self.base_opacity = layer["opacity"]
        self._fade_seconds = layer.get("fade", 0.0)
        self._fade = 1.0
        self._leaving = False
        self._phase = random.uniform(0, math.tau)  # for "float"
        self._time_left = None
        display = layer.get("display", 0)
        if self.motion in self.ON_SCREEN_MOTIONS and display > 0:
            # Staggered, so they don't all change at the same moment.
            self._time_left = display * random.uniform(0.7, 1.3)
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setOpacity(layer["opacity"])
        self.setZValue(layer["z"])

    def set_base_opacity(self, opacity):
        self.base_opacity = opacity
        self.setOpacity(opacity * self._fade)

    def begin_leaving(self):
        """Fade out, then ask to be replaced."""
        if self._fade_seconds <= 0:
            self.exited = True
        self._leaving = True

    def _step_fade(self, dt):
        if self._time_left is not None and not self._leaving:
            self._time_left -= dt
            if self._time_left <= 0:
                self.begin_leaving()
        if self._leaving:
            self._fade -= dt / self._fade_seconds if self._fade_seconds > 0 else 1.0
            if self._fade <= 0:
                self.exited = True
                return
        elif self._fade < 1.0:
            self._fade = min(1.0, self._fade + dt / self._fade_seconds)
        else:
            return
        self.setOpacity(self.base_opacity * max(0.0, self._fade))

    def _move_to(self, x, y):
        self._x, self._y = x, y
        self.setPos(round(x), round(y))

    def _spawn_on_screen(self, speed):
        """Appear somewhere inside the free area and fade in."""
        area = self.layer["area"]
        w, h = self.pixmap().width(), self.pixmap().height()
        self._move_to(random.uniform(area.left(), max(area.left(), area.right() - w)),
                      random.uniform(area.top(), max(area.top(), area.bottom() - h)))
        angle = random.uniform(0, math.tau)
        self.vx, self.vy = math.cos(angle) * speed, math.sin(angle) * speed
        if self._fade_seconds > 0:
            self._fade = 0.0
            self.setOpacity(0.0)

    def _spawn_off_screen(self, rect: QRectF, speed):
        """Bring this item on: just outside one random edge of the screen,
        heading generally inward, or directly on screen for motions that stay."""
        if self.motion in self.ON_SCREEN_MOTIONS:
            self._spawn_on_screen(speed)
            return

        w, h = self.pixmap().width(), self.pixmap().height()
        edge = {"fall": "top", "rise": "bottom"}.get(
            self.motion, random.choice(("left", "right", "top", "bottom")))

        if edge == "left":
            x = rect.left() - w
            y = random.uniform(rect.top(), rect.bottom() - h)
            angle = random.uniform(-45, 45)       # generally rightward
        elif edge == "right":
            x = rect.right()
            y = random.uniform(rect.top(), rect.bottom() - h)
            angle = random.uniform(135, 225)      # generally leftward
        elif edge == "top":
            y = rect.top() - h
            x = random.uniform(rect.left(), rect.right() - w)
            angle = random.uniform(75, 105) if self.motion == "fall" else random.uniform(45, 135)  # down (Qt y-axis)
        else:  # bottom
            y = rect.bottom()
            x = random.uniform(rect.left(), rect.right() - w)
            angle = random.uniform(255, 285) if self.motion == "rise" else random.uniform(225, 315)  # up

        self._move_to(x, y)
        rad = math.radians(angle)
        self.vx = math.cos(rad) * speed
        self.vy = math.sin(rad) * speed

    def step(self, dt, rect: QRectF):
        pixmap = self.pixmap()
        w, h = pixmap.width(), pixmap.height()
        self._step_fade(dt)
        if self.motion in self.ON_SCREEN_MOTIONS:
            self._step_bouncing(dt, w, h)
            return

        x, y = self._x + self.vx * dt, self._y + self.vy * dt
        if self.motion == "float":
            # A slow sideways wander on top of the straight line.
            self._phase += dt * 0.8
            wander = math.cos(self._phase) * 0.6 * dt
            x, y = x - self.vy * wander, y + self.vx * wander
        self._move_to(x, y)

        if QRectF(x, y, w, h).intersects(rect):
            self._has_entered = True
        elif self._has_entered or self._is_heading_away(x, y, w, h, rect):
            self.exited = True  # scene will despawn/replace it

    def _step_bouncing(self, dt, w, h):
        area = self.layer["area"]
        x, y = self._x + self.vx * dt, self._y + self.vy * dt
        right, bottom = max(area.left(), area.right() - w), max(area.top(), area.bottom() - h)
        if x < area.left() or x > right:
            self.vx = abs(self.vx) if x < area.left() else -abs(self.vx)
            x = min(right, max(area.left(), x))
        if y < area.top() or y > bottom:
            self.vy = abs(self.vy) if y < area.top() else -abs(self.vy)
            y = min(bottom, max(area.top(), y))
        self._move_to(x, y)

    def _is_heading_away(self, x, y, w, h, rect):
        """An item spawned near a corner at a steep angle can miss the screen
        altogether. Without this it would never "exit" and fly on forever,
        leaving one less item on screen each time it happens."""
        return ((x + w < rect.left() and self.vx <= 0) or (x > rect.right() and self.vx >= 0)
                or (y + h < rect.top() and self.vy <= 0) or (y > rect.bottom() and self.vy >= 0))

    def set_paused(self, paused):
        pass

    def close(self):
        pass


class FloatingImageItem(FloatingItem):
    """A still image, already decoded by the worker pool."""

    def __init__(self, path, layer, scene_rect, corner_radius, image: QImage):
        super().__init__(path, layer, corner_radius)
        self.setPixmap(QPixmap.fromImage(image))
        self._spawn_off_screen(scene_rect, layer["speed"])


class FloatingGifItem(FloatingItem):
    """An animated GIF, driven by QMovie. Short GIFs keep their finished frames
    around, so after the first loop they cost nothing but a pixmap swap."""

    FRAME_CACHE_LIMIT_BYTES = 64 * 1024 * 1024

    def __init__(self, path, layer, scene_rect, corner_radius):
        super().__init__(path, layer, corner_radius)
        if image_kind(path) != "gif":
            raise ValueError("it isn't really a GIF")
        info = _open_reader(path, "gif")
        size = info.size()
        if not size.isValid() or not 0 < size.width() * size.height() <= MAX_GIF_PIXELS:
            raise ValueError("its size is damaged, or too large for an animation")
        max_dim = layer["max_dim"]
        self._frames = None
        self._photo_frame = None
        self._caption = photo_caption_text(path, layer.get("frame", {}).get("caption", "none"))
        self.movie = QMovie(str(path), b"gif")
        target = size.scaled(max_dim, max_dim, Qt.KeepAspectRatio).expandedTo(QSize(1, 1))
        self.movie.setScaledSize(target)
        frame_bytes = target.width() * target.height() * 4
        if 0 < info.imageCount() * frame_bytes <= self.FRAME_CACHE_LIMIT_BYTES:
            self.movie.setCacheMode(QMovie.CacheAll)
            self._frames = {}

        self.movie.frameChanged.connect(self._on_frame)
        self.movie.start()
        if self.pixmap().isNull():
            self._on_frame(self.movie.currentFrameNumber())
        if self.pixmap().isNull():
            blank = QPixmap(max_dim, max_dim)
            blank.fill(Qt.transparent)
            self.setPixmap(blank)
        self._spawn_off_screen(scene_rect, layer["speed"])

    def _on_frame(self, frame_number):
        if self._frames is not None and frame_number in self._frames:
            self.setPixmap(self._frames[frame_number])
            return
        image = self.movie.currentImage()
        if image.isNull():
            return
        frame = self.layer.get("frame")
        if frame_is_active(frame):
            if self._photo_frame is None or self._photo_frame.photo_size != (image.width(), image.height()):
                self._photo_frame = PhotoFrame(image.width(), image.height(), frame, self._caption)
            pixmap = QPixmap.fromImage(self._photo_frame.apply(image))
        else:
            pixmap = QPixmap.fromImage(round_image(image, self.corner_radius))
        if self._frames is not None:
            self._frames[frame_number] = pixmap
        self.setPixmap(pixmap)

    def set_paused(self, paused):
        self.movie.setPaused(paused)

    def close(self):
        self.movie.stop()
        self.movie.frameChanged.disconnect(self._on_frame)
        self._frames = None


def is_video_file(path):
    """Whether it starts like a real video. FFmpeg also opens playlists, whatever
    the file is called, and those can point to other files or the internet."""
    with open(path, "rb") as file:
        head = file.read(12)
    return (head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot")  # mp4, mov
            or head[:4] == b"RIFF" and head[8:] == b"AVI "
            or head.startswith((b"\x1a\x45\xdf\xa3",  # mkv, webm
                                b"\x30\x26\xb2\x75",  # wmv
                                b"\x00\x00\x01", b"\x47", b"\x00\x00\x00\x01", b"FLV")))  # mpeg, flv


MAX_VIDEO_PIXELS = 7680 * 4320  # 8K. Decoding keeps many whole frames in memory.


class VideoDecoder(threading.Thread):
    """Opens and decodes one video on its own thread via OpenCV: silent, no
    audio, but far more robust against odd/malformed files than an
    audio-capable player, which could hard-crash on certain files' color-range
    metadata. Frames are finished here (resized, rounded) so the GUI thread
    only ever picks up the latest one, however heavy the video is to decode."""

    DECODE_THREADS = 2

    def __init__(self, path, max_dim, corner_radius, cfg, frame=None):
        super().__init__(daemon=True, name=f"video-{Path(path).name}")
        self.frame_options = frame
        self.cfg = cfg  # read every frame, so the fps slider applies live
        self.path = Path(path)
        self.max_dim = max_dim
        self.corner_radius = corner_radius
        self.failed = False
        self._lock = threading.Lock()
        self._latest = None
        self._stop_event = threading.Event()
        self._running = threading.Event()  # cleared while paused
        self._running.set()
        self._warned = False

    def take_frame(self):
        """The newest finished BGRA frame since the last call, or None."""
        with self._lock:
            frame, self._latest = self._latest, None
        return frame

    def pause(self, paused):
        if paused:
            self._running.clear()
        else:
            self._running.set()

    def stop(self):
        self._stop_event.set()
        self._running.set()  # wake it if paused, so it can exit

    def run(self):
        cap = None
        try:
            if not is_video_file(self.path):
                print(f"[video] '{self.path.name}' isn't really a video")
                self.failed = True
                return
            cap = self._open_capture()
            if not cap.isOpened():
                print(f"[video] '{self.path.name}' could not be opened")
                self.failed = True
                return
            if cap.get(cv2.CAP_PROP_FRAME_WIDTH) * cap.get(cv2.CAP_PROP_FRAME_HEIGHT) > MAX_VIDEO_PIXELS:
                print(f"[video] '{self.path.name}' is larger than 8K, skipping it")
                self.failed = True
                return
            self._decode_loop(cap)
        except Exception as e:
            print(f"[video] '{self.path.name}' decode error: {e}")
            self.failed = True
        finally:
            if cap is not None:
                cap.release()

    def _open_capture(self):
        # ffmpeg's default of one thread per core costs far more CPU for the
        # same frames (a small floating video doesn't need them), and this
        # still keeps up with large sources.
        threads_prop = getattr(cv2, "CAP_PROP_N_THREADS", None)
        if threads_prop is not None:
            cap = cv2.VideoCapture(str(self.path), cv2.CAP_FFMPEG, [threads_prop, self.DECODE_THREADS])
            if cap.isOpened():
                return cap
            cap.release()
        return cv2.VideoCapture(str(self.path), cv2.CAP_FFMPEG)

    @staticmethod
    def _shrink(frame, target_size):
        """Halving first and then a linear resize looks about as clean as
        INTER_AREA at roughly a tenth of the cost, measured."""
        while frame.shape[1] >= target_size[0] * 2 and frame.shape[0] >= target_size[1] * 2:
            frame = cv2.resize(frame, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_LINEAR)
        return cv2.resize(frame, target_size, interpolation=cv2.INTER_LINEAR)

    def _decode_loop(self, cap):
        source_fps = cap.get(cv2.CAP_PROP_FPS)
        source_fps = source_fps if 1 < source_fps <= 1000 else 30.0  # damaged files can claim anything
        target_size = mask = canvas = hole = None
        next_due = time.monotonic()
        while not self._stop_event.is_set():
            self._running.wait()
            if self._stop_event.is_set():
                return

            ok, frame = cap.read()
            if not ok:
                # End of video: loop back to the start.
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame = cap.read()
                if not ok:
                    if target_size is None:
                        self.failed = True  # never produced a single frame
                    return

            if target_size is None:
                h, w = frame.shape[:2]
                scale = self.max_dim / max(w, h)
                target_size = (max(1, round(w * scale)), max(1, round(h * scale)))
                if frame_is_active(self.frame_options):
                    caption = photo_caption_text(self.path, self.frame_options["caption"])
                    photo_frame = PhotoFrame(target_size[0], target_size[1], self.frame_options, caption)
                    bgra = photo_frame.canvas.convertToFormat(QImage.Format_ARGB32_Premultiplied)
                    canvas = _image_as_array(bgra, 4).reshape(bgra.height(), bgra.width(), 4).copy()
                    hole = (photo_frame.inner_y, photo_frame.inner_x)
                    if photo_frame.radius:
                        mask = rounded_alpha_mask(target_size[0], target_size[1], photo_frame.radius)
                else:
                    mask = rounded_alpha_mask(target_size[0], target_size[1], self.corner_radius)

            frame = self._shrink(frame, target_size)
            frame = cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA)
            if canvas is not None:
                framed = canvas.copy()
                top, left = hole
                region = framed[top:top + target_size[1], left:left + target_size[0]]
                if mask is None:
                    region[:] = frame
                else:
                    region[mask > 127] = frame[mask > 127]
                frame = framed
            elif mask is not None:
                frame[:, :, 3] = mask
            with self._lock:
                self._latest = frame

            # Sources above the cap: skip frames with grab(), which leaves out
            # the expensive pixel conversion.
            max_fps = max(1, self.cfg.get("video_fps", 30) or 30)
            skip = max(0, round(source_fps / max_fps) - 1)
            interval = max((skip + 1) / source_fps, 1.0 / max_fps)
            for _ in range(skip):
                cap.grab()
            next_due += interval
            delay = next_due - time.monotonic()
            if delay > 0:
                self._stop_event.wait(delay)
            else:
                next_due = time.monotonic()  # running behind: don't try to catch up


class FloatingVideoItem(FloatingItem):
    def __init__(self, path, layer, scene_rect, corner_radius, cfg):
        super().__init__(path, layer, corner_radius)
        self._got_first_frame = False
        self._elapsed_since_start = 0.0

        # Placeholder until the first frame decodes.
        placeholder = QPixmap(layer["max_dim"], max(1, int(layer["max_dim"] * 9 / 16)))
        placeholder.fill(Qt.transparent)
        self.setPixmap(placeholder)
        self._spawn_off_screen(scene_rect, layer["speed"])

        self.decoder = VideoDecoder(path, layer["max_dim"], corner_radius, cfg, layer.get("frame"))
        self.decoder.start()

    def _show_latest_frame(self):
        frame = self.decoder.take_frame()
        if frame is None:
            return
        image = QImage(frame.data, frame.shape[1], frame.shape[0], frame.shape[1] * 4,
                       QImage.Format_ARGB32)  # little-endian ARGB32 is BGRA in memory
        self.setPixmap(QPixmap.fromImage(image))

        if not self._got_first_frame:
            self._got_first_frame = True
            if self.scene() is not None:
                # Real size differs from the placeholder guess: restart its
                # off-screen approach using the corrected size.
                self._spawn_off_screen(self.scene().sceneRect(), self.layer["speed"])

    def step(self, dt, rect: QRectF):
        self._show_latest_frame()
        if self.decoder.failed:
            self.failed = True
            return
        if not self._got_first_frame:
            self._elapsed_since_start += dt
            if self._elapsed_since_start > 5.0:
                print(f"[video] '{self.path.name}' never produced a visible frame "
                      f"after 5s: replacing with an image instead.")
                self.failed = True
                return
        super().step(dt, rect)

    def set_paused(self, paused):
        self.decoder.pause(paused)

    def close(self):
        self.decoder.stop()


# --------------------------------------------------------------------------
# Full-screen scrolling backdrop
# --------------------------------------------------------------------------
class BackgroundLayer:
    """
    The full-screen backdrop, two ways.

    scroll: a horizontal conveyor of images: one scrolls left-to-right, and as
    it exits, the next one is already following right behind it.

    slideshow: one still image on a timer, then a transition to the next. While
    an image is holding still nothing moves, so nothing is redrawn at all.

    The next image is prepared ahead of time on a worker thread, so swapping it
    in never stalls the animation. If it isn't ready in time, the current one
    just carries on a little longer.
    """

    KEN_BURNS_ZOOM = 0.08
    TRANSITIONS = ("fade", "slide_left", "slide_right", "slide_up", "slide_down", "zoom")

    def __init__(self, scene: QGraphicsScene, rect: QRectF, cfg):
        self.scene = scene
        self.rect = rect
        self.cfg = cfg
        self.images = []
        self._initialized = False
        self._queued = []  # futures, oldest first
        self._x = [0.0, 0.0]
        self._since_drawn = 0.0
        self._bag = []  # shuffle: what's left before anything repeats
        self._name_index = 0
        self._applied = self._config_signature()
        self._hold_left = 0.0
        self._transition = None  # (style, duration) while changing image
        self._transition_t = 0.0
        self._ages = [0.0, 0.0]

        self.items = [QGraphicsPixmapItem(), QGraphicsPixmapItem()]
        for item in self.items:
            item.setZValue(-10)
            item.setAcceptedMouseButtons(Qt.NoButton)
            item.setTransformationMode(Qt.SmoothTransformation)  # only matters while zooming
            scene.addItem(item)

    def _mode(self):
        return self.cfg.get("background_mode", "scroll")

    def _config_signature(self):
        return (self._mode(), self.cfg.get("background_fit"), self.cfg.get("background_blur"))

    def refresh_config(self):
        """Settings changed. What's queued was made for the old settings, so
        make new ones, and show a change of look straight away in a slideshow."""
        signature = self._config_signature()
        if signature == self._applied:
            return
        mode_changed = signature[0] != self._applied[0]
        self._applied = signature
        self._drop_queue()
        if mode_changed:
            self._initialized = False
            self._reset_items()
        self._hold_left = 0.0
        self._top_up_queue()

    def next_now(self):
        """Skip to the next image."""
        self._hold_left = 0.0

    def set_images(self, image_paths):
        """Update the pool of candidate images. Later folder/blur changes take
        effect for whichever panel gets recycled next, keeping motion
        uninterrupted."""
        if image_paths != self.images:
            self._bag = []
            self._name_index = 0
        self.images = image_paths
        self._top_up_queue()

    def _drop_queue(self):
        for future in self._queued:
            future.cancel()
        self._queued = []

    def _reset_items(self):
        self._transition = None
        self._ages = [0.0, 0.0]
        for item in self.items:
            item.setOpacity(1.0)
            item.setScale(1.0)
            item.setPos(0, 0)
            item.setZValue(-10)

    def set_enabled(self, enabled):
        for item in self.items:
            item.setVisible(enabled)
        if not enabled:
            # Two screen-sized pixmaps are worth giving back.
            self.images = []
            self._initialized = False
            self._drop_queue()
            self._reset_items()
            for item in self.items:
                item.setPixmap(QPixmap())

    def set_rect(self, rect: QRectF):
        """The screen changed: panels of the old size are no use."""
        self.rect = rect
        images = self.images
        self.set_enabled(False)
        self.set_enabled(True)
        self.set_images(images)

    def _next_path(self):
        if self.cfg.get("background_order", "shuffle") == "name":
            ordered = sorted(self.images, key=lambda p: str(p).lower())
            path = ordered[self._name_index % len(ordered)]
            self._name_index += 1
            return path
        if not self._bag:
            self._bag = list(self.images)
            random.shuffle(self._bag)
        return self._bag.pop()

    def _top_up_queue(self):
        if self._mode() == "space":
            return
        wanted = 1 if self._initialized else 2
        while self.images and len(self._queued) < wanted:
            self._queued.append(_media_pool.submit(
                decode_background_image, self._next_path(),
                int(self.rect.width()), int(self.rect.height()),
                self.cfg.get("background_blur", 40),
                self.cfg.get("background_fit", "fill"),
                self._mode() == "slideshow"))

    def _take_ready_pixmap(self):
        """The next prepared panel if it's ready, else None. Doesn't wait."""
        if not self._queued or not self._queued[0].done():
            return None
        future = self._queued.pop(0)
        self._top_up_queue()
        try:
            image = future.result()
        except Exception as e:
            print(f"[background] Could not prepare a panel: {e}")
            return None
        return None if image.isNull() else QPixmap.fromImage(image)

    def _initialize_when_ready(self):
        self._top_up_queue()
        if self._mode() == "slideshow":
            first = self._take_ready_pixmap()
            if first is None:
                return
            self.items[0].setPixmap(first)
            self.items[1].setPixmap(QPixmap())
            self._reset_items()
            self._hold_left = self.cfg.get("background_interval_seconds", 30)
            self._initialized = True
            return
        if len(self._queued) < 2 or not all(f.done() for f in self._queued):
            return
        first, second = self._take_ready_pixmap(), self._take_ready_pixmap()
        if first is None or second is None:
            return  # a file that won't decode: try another pair next tick
        self.items[0].setPixmap(first)
        self.items[1].setPixmap(second)
        self._x = [0.0, -float(second.width())]  # second queued just off-screen to the left
        self._initialized = True
        self._top_up_queue()

    def step(self, dt):
        if not self.images:
            return
        if not self._initialized:
            self._initialize_when_ready()
            if not self._initialized:
                return
        if self._mode() == "slideshow":
            self._step_slideshow(dt)
        else:
            self._step_scroll(dt)

    def _due_to_draw(self, dt):
        """background_fps limits what redraws the whole screen."""
        self._since_drawn += dt
        if self._since_drawn < 1.0 / max(1, self.cfg.get("background_fps", 30) or 30):
            return False
        self._since_drawn = 0.0
        return True

    # ---- slideshow
    def _step_slideshow(self, dt):
        ken_burns = bool(self.cfg.get("background_ken_burns", False))
        due = self._due_to_draw(dt)
        if ken_burns:
            self._ages[0] += dt
            self._ages[1] += dt
            if due:
                self._apply_ken_burns()
        if self._transition is not None:
            self._transition_t += dt
            if due or self._transition_t >= self._transition[1]:
                self._draw_transition()
            return
        self._hold_left -= dt
        if self._hold_left > 0:
            return
        pixmap = self._take_ready_pixmap()
        if pixmap is None:
            self._top_up_queue()
            return
        self._begin_transition(pixmap)

    def _apply_ken_burns(self):
        total = (self.cfg.get("background_interval_seconds", 30)
                 + self.cfg.get("background_transition_seconds", 1.5) * 2)
        for item, age in zip(self.items, self._ages):
            item.setTransformOriginPoint(self.rect.width() / 2, self.rect.height() / 2)
            item.setScale(1.0 + self.KEN_BURNS_ZOOM * min(1.0, age / max(1.0, total)))

    def _begin_transition(self, pixmap):
        style = self.cfg.get("background_transition", "fade")
        if style == "random":
            style = random.choice(self.TRANSITIONS)
        duration = self.cfg.get("background_transition_seconds", 1.5)
        if style == "cut" or duration <= 0:
            self.items[0].setPixmap(pixmap)
            self._ages[0] = 0.0
            self._hold_left = self.cfg.get("background_interval_seconds", 30)
            return
        incoming = self.items[1]
        incoming.setPixmap(pixmap)
        incoming.setScale(1.0)
        incoming.setZValue(-9)
        self._ages[1] = 0.0
        self._transition = (style, duration)
        self._transition_t = 0.0
        self._draw_transition()

    def _draw_transition(self):
        style, duration = self._transition
        t = min(1.0, self._transition_t / duration)
        eased = t * t * (3 - 2 * t)
        current, incoming = self.items
        width, height = self.rect.width(), self.rect.height()
        if style in ("fade", "zoom"):
            incoming.setOpacity(eased)
            if style == "zoom":
                incoming.setTransformOriginPoint(width / 2, height / 2)
                incoming.setScale(1.12 - 0.12 * eased)
        else:
            dx, dy = {"slide_left": (-width, 0), "slide_right": (width, 0),
                      "slide_up": (0, -height), "slide_down": (0, height)}[style]
            current.setPos(round(dx * eased), round(dy * eased))
            incoming.setPos(round(dx * (eased - 1)), round(dy * (eased - 1)))
        if t < 1.0:
            return
        # The incoming image is now the current one.
        self._transition = None
        current.setPixmap(QPixmap())
        self.items = [incoming, current]
        self._ages = [self._ages[1], 0.0]
        for item in self.items:
            item.setPos(0, 0)
            item.setOpacity(1.0)
        current.setScale(1.0)
        incoming.setZValue(-10)
        current.setZValue(-10)
        self._hold_left = self.cfg.get("background_interval_seconds", 30)

    # ---- scroll
    def _step_scroll(self, dt):
        speed = self.cfg.get("background_scroll_speed", 35.0)
        for i, item in enumerate(self.items):
            self._x[i] += speed * dt

        # Whichever panel has fully scrolled off the right edge gets a new
        # image and is queued directly behind whichever panel is still
        # visible: an endless two-panel conveyor.
        for i, item in enumerate(self.items):
            if self._x[i] >= self.rect.width():
                new_pixmap = self._take_ready_pixmap()
                if new_pixmap is not None:
                    item.setPixmap(new_pixmap)
                self._x[i] = self._x[1 - i] - item.pixmap().width()

        # Scroll speed stays right at a low background_fps, since _x above
        # keeps counting.
        if not self._due_to_draw(dt):
            return

        # Whole pixels: this is a full-screen pixmap, and at a fractional
        # position Qt would resample all of it every frame.
        for i, item in enumerate(self.items):
            item.setPos(round(self._x[i]), 0)


# --------------------------------------------------------------------------
# Space telescopes — new Webb, Hubble and other images straight from the
# observatories' public feeds, shown as a slow tour that zooms into the detail.
#
# Everything from the network is untrusted: only https to the hosts listed here
# (redirects included), sizes are capped while downloading, files must really be
# JPEGs of a sane size before they're decoded, names are checked before they
# touch the disk, and text is only ever painted as plain text.
#
# The ESA and NOIRLab images are CC BY 4.0, which requires a visible credit, and
# NASA asks to be named as the source, so the credit line isn't optional.
# --------------------------------------------------------------------------
SPACE_FEEDS = {
    "webb": "https://esawebb.org/images/d2d/",
    "hubble": "https://esahubble.org/images/d2d/",
    "noirlab": "https://noirlab.edu/public/images/d2d/",
    # NASA Science's catalogue of Roman releases (1217464 is its Roman section).
    "roman": "https://science.nasa.gov/wp-json/wp/v2/stma?parent=1217464&per_page=100&orderby=date"
             "&_fields=id,date,link,title,acf",
}
SPACE_HOSTS = {"esawebb.org", "cdn.esawebb.org", "esahubble.org", "cdn.esahubble.org",
               "www.esawebb.org", "www.esahubble.org", "noirlab.edu", "storage.noirlab.edu",
               "science.nasa.gov", "assets.science.nasa.gov"}
# Settings switch -> the feeds that carry that telescope's images.
SPACE_SWITCH_FEEDS = {
    "space_webb": ("webb",), "space_hubble": ("hubble",), "space_roman": ("roman",),
    "space_other": ("hubble", "webb"), "space_ground": ("noirlab",),
}
SPACE_BLOCK = 32  # image pixels
SPACE_FEED_LIMIT = 8 * 1024 * 1024
SPACE_IMAGE_LIMIT = 400 * 1024 * 1024
SPACE_MAX_ENTRIES = 4000
SPACE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
SPACE_USER_AGENT = f"ZeroGWallpaper/{APP_VERSION}"


def space_cache_dir():
    """In LocalAppData: next to the exe could be a synced or read-only folder."""
    base = Path(os.environ.get("LOCALAPPDATA") or _base_dir)
    folder, old = base / "ZeroGWallpaper", base / "FloatingMediaWallpaper"
    if old.is_dir() and not folder.exists():  # from before the rename in 2.4
        try:
            old.rename(folder)
        except OSError as e:
            print(f"[space] Still using the old folder for saved images: {e}")
            return old / "space"
    return folder / "space"


def _space_url_ok(url):
    try:
        parts = urllib.parse.urlsplit(str(url))
        return (parts.scheme == "https" and parts.hostname in SPACE_HOSTS
                and parts.port in (None, 443) and not parts.username)
    except ValueError:
        return False


class _SpaceRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _space_url_ok(newurl):
            raise urllib.error.URLError("redirected to a site that isn't allowed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _secure_context():
    """Normal certificate checks, with a better list of trusted roots. Windows
    keeps expired copies of some, and Python fails on those even when the site
    sends a good one (science.nasa.gov did). It also only fetches roots once
    they're needed, so a new PC may lack some: certifi has them all."""
    system = ssl.create_default_context()
    now = time.time()
    trusted = [der for der, info in zip(system.get_ca_certs(binary_form=True), system.get_ca_certs())
               if ssl.cert_time_to_seconds(info["notAfter"]) > now]
    context = ssl.create_default_context(cadata=b"".join(trusted)) if trusted else system
    try:
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    except Exception as e:
        print(f"[space] Using only Windows' list of trusted sites: {e}")
    return context


@functools.lru_cache(maxsize=1)
def _space_opener():
    return urllib.request.build_opener(_SpaceRedirects, urllib.request.HTTPSHandler(context=_secure_context()))




def _space_download(url, limit, cancel, write):
    """Streams url into write(chunk). Raises once it passes limit bytes."""
    if not _space_url_ok(url):
        raise ValueError("address isn't one of the known observatories")
    request = urllib.request.Request(url, headers={"User-Agent": SPACE_USER_AGENT})
    total = 0
    with _space_opener().open(request, timeout=30) as response:
        while True:
            if cancel():
                raise InterruptedError("cancelled")
            chunk = response.read(256 * 1024)
            if not chunk:
                # Python doesn't report a connection that ends too early.
                if total < int(response.headers.get("Content-Length") or 0):
                    raise urllib.error.URLError("the download was cut off")
                return total
            total += len(chunk)
            if total > limit:
                raise ValueError("download is larger than allowed")
            write(chunk)


def _plain_text(value, limit):
    # Cut first: a long run of "<" would keep the pattern busy for minutes.
    text = html.unescape(re.sub(r"<[^>]*>", " ", str(value or "")[:limit * 10]))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _space_telescopes(facilities, feed):
    """Which switches an image belongs to."""
    found = set()
    for name in facilities:
        name = str(name or "").lower()
        if "webb" in name:
            found.add("space_webb")
        elif "hubble" in name:
            found.add("space_hubble")
        elif "roman" in name.split():
            found.add("space_roman")
        elif any(word in name for word in ("euclid", "chandra", "spitzer", "xmm", "galex", "herschel")):
            found.add("space_other")
    if not found and feed == "noirlab":
        found.add("space_ground")
    return sorted(found)


def check_space_entry(entry):
    """True if an entry, from a feed or from our saved list, is safe to use."""
    try:
        datetime.strptime(entry["date"], "%Y-%m-%d")  # a date like 2026-13-45 matches the pattern below
        return (entry["feed"] in SPACE_FEEDS and SPACE_NAME.fullmatch(entry["id"]) is not None
                and _space_url_ok(entry["url"]) and _space_url_ok(entry["page"])
                and isinstance(entry["title"], str) and isinstance(entry["credit"], str)
                and bool(entry["credit"]) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", entry["date"]))
                and all(isinstance(entry[k], int) and 0 < entry[k] < 10 ** 6 for k in ("width", "height"))
                and isinstance(entry["size"], int) and entry["size"] >= 0
                and bool(entry["telescopes"]) and set(entry["telescopes"]) <= set(SPACE_SWITCH_FEEDS))
    except (KeyError, TypeError, ValueError):
        return False


def parse_space_feed(data, feed):
    """Feed JSON -> entries. Only real sky photos carry coordinates, which is
    what separates them from the artist's impressions, charts and banners."""
    entries = []
    for item in data.get("Collections") or []:
        try:
            for asset in item.get("Assets") or []:
                observation = asset.get("ObservationData") or {}
                if not (observation.get("Spatial") or {}).get("ReferenceValue"):
                    continue
                large = [r for r in asset.get("Resources") or [] if r.get("ResourceType") == "Large"]
                if not large:
                    continue
                entry = {
                    "feed": feed, "id": str(item["ID"]), "url": large[0]["URL"],
                    "page": item.get("ReferenceURL"), "title": _plain_text(item.get("Title"), 160),
                    "credit": _plain_text(item.get("Credit"), 800),
                    "date": str(item.get("PublicationDate"))[:10],
                    "width": int(large[0]["Dimensions"][0]), "height": int(large[0]["Dimensions"][1]),
                    "size": int(large[0].get("FileSize") or 0),
                    "telescopes": _space_telescopes(observation.get("Facility") or [], feed),
                }
                if re.search(r"annotat|label+ed|compass|artist", entry["title"], re.I):
                    continue
                if check_space_entry(entry):
                    entries.append(entry)
                break
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
            continue
    return entries


def _roman_file(downloads, max_megapixels):
    """The smallest JPEG that still gives all the detail the memory limit allows."""
    files = []
    for item in downloads or []:
        try:
            width, height, size = int(item["width"]), int(item["height"]), int(item["size"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if width > 0 and height > 0:
            files.append((str(item.get("name")), width, height, size, str(item.get("url"))))
    # Mosaics have black steps around them. If there's a version cropped to
    # avoid those, use it. Not all its sizes are named so, but they share its shape.
    shape = next((w / h for name, w, h, _, _ in files if "crop" in name.lower()), None)
    best, best_rank = None, None
    for _, width, height, size, url in files:
        factor = space_decode_factor(width, height, max_megapixels)
        if (not factor or not url.lower().endswith((".jpg", ".jpeg")) or not 0 < size <= 150e6
                or width * height > 1e9 or (shape and abs(width / height / shape - 1) > 0.02)):
            continue
        # Sizes a few pixels apart are the same picture: then the smaller file wins.
        rank = (round(math.log(width / factor), 1), -size)
        if best_rank is None or rank > best_rank:
            best, best_rank = (url, width, height, size), rank
    return best


def parse_roman_feed(data, max_megapixels):
    """NASA's records -> entries. Sky photos have coordinates and name Roman as
    the source of the data, unlike the video tours, graphics and Hubble images."""
    entries = []
    for item in data if isinstance(data, list) else []:
        try:
            fields = item["acf"]
            source = f"{fields.get('data_instrument')} {fields.get('data_description')}"
            if not (fields.get("object_right_ascension") and fields.get("object_declination")
                    and re.search(r"\bRoman\b", source)):
                continue
            file = _roman_file(fields.get("downloads"), max_megapixels)
            if file is None:
                continue
            entry = {
                "feed": "roman", "id": f"{item['link'].rstrip('/').rsplit('/', 1)[-1][:60]}-{file[1]}",
                "url": file[0], "page": item["link"], "title": _plain_text(item["title"]["rendered"], 160),
                "credit": _plain_text(fields.get("credits"), 800), "date": str(item.get("date"))[:10],
                "width": file[1], "height": file[2], "size": file[3], "telescopes": ["space_roman"],
            }
            if check_space_entry(entry):
                entries.append(entry)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError):
            continue
    return entries


def space_decode_factor(width, height, max_megapixels):
    """JPEGs can be decoded at 1/2, 1/4 or 1/8 size, which keeps the huge ones
    within the memory limit."""
    for factor in (1, 2, 4, 8):
        if (width // factor) * (height // factor) <= max_megapixels * 1_000_000:
            return factor
    return 0


class SpaceImageUseless(ValueError):
    """Damaged, or nothing much to see. No point in ever downloading it again."""


def space_content(image):
    """Where an image has anything in it: one bool per SPACE_BLOCK square. The
    brightest pixel decides, so a star field on black sky counts as full."""
    b = SPACE_BLOCK
    rows, columns = max(1, image.shape[0] // b), max(1, image.shape[1] // b)
    lit = np.empty((rows, columns), bool)
    for row in range(rows):
        brightest = image[row * b:(row + 1) * b].max(axis=0)
        lit[row] = brightest[:columns * b].reshape(columns, -1).max(axis=1) > 40
    return lit


def trim_space_image(image):
    """Cuts away an empty canvas around the picture. Some images are a small
    picture in the middle of a large black one."""
    lit = space_content(image)
    rows, columns = np.flatnonzero(lit.mean(axis=1) > 0.02), np.flatnonzero(lit.mean(axis=0) > 0.02)
    if not len(rows) or not len(columns):
        raise SpaceImageUseless("the image is empty")
    # The last block also stands for the few pixels left over after it.
    top, left = rows[0] * SPACE_BLOCK, columns[0] * SPACE_BLOCK
    bottom = image.shape[0] if rows[-1] == len(lit) - 1 else (rows[-1] + 1) * SPACE_BLOCK
    right = image.shape[1] if columns[-1] == lit.shape[1] - 1 else (columns[-1] + 1) * SPACE_BLOCK
    if (bottom - top) * (right - left) > 0.9 * image.shape[0] * image.shape[1]:
        return image
    if right - left < 1920 or bottom - top < 1080:
        raise SpaceImageUseless("it's a small picture on an empty canvas")
    return image[top:bottom, left:right].copy()  # a copy, so the rest can be freed


def load_space_image(path, max_megapixels):
    """Worker thread. A BGR array. Checks the header before decoding anything."""
    if image_kind(path) != "jpeg":
        raise SpaceImageUseless("not a JPEG image")
    reader = _open_reader(path, "jpeg")
    size = reader.size()
    del reader  # it keeps the file open, and then a bad one can't be deleted
    if not size.isValid():
        raise SpaceImageUseless("not a JPEG image")
    factor = space_decode_factor(size.width(), size.height(), max_megapixels)
    if not factor:
        raise ValueError("image is too large")
    flags = {1: cv2.IMREAD_COLOR, 2: cv2.IMREAD_REDUCED_COLOR_2,
             4: cv2.IMREAD_REDUCED_COLOR_4, 8: cv2.IMREAD_REDUCED_COLOR_8}[factor]
    # Not cv2.imread: it can't open paths with non-English characters.
    image = cv2.imdecode(np.fromfile(str(path), np.uint8), flags | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None:
        raise SpaceImageUseless("image could not be decoded")
    return trim_space_image(image)


def find_space_spots(image, count, box_w, box_h):
    """Centers of interesting places, in image pixels: somewhere with structure
    and colour, not empty sky, and clear of the black areas mosaics have around
    them. box is how much of the image the closest view shows."""
    height, width = image.shape[:2]
    scale = min(1.0, 640 / max(width, height))
    small = cv2.resize(image, (max(8, round(width * scale)), max(8, round(height * scale))),
                       interpolation=cv2.INTER_AREA).astype(np.float32)
    grey = small.mean(axis=2)
    colour = small.max(axis=2) - small.min(axis=2)
    detail = np.abs(grey - cv2.GaussianBlur(grey, (0, 0), 3))
    # Capped, or one blazing star would outweigh a whole nebula.
    score = np.minimum(detail, 25) * 2 + np.minimum(grey, 140) * 0.35 + np.minimum(colour, 90) * 0.5
    box = (max(3, round(box_w * scale)) | 1, max(3, round(box_h * scale)) | 1)
    score = cv2.blur(score, box)
    empty = cv2.blur((grey < 2).astype(np.float32), box, borderType=cv2.BORDER_REPLICATE)
    score *= np.clip(1.0 - empty * 3, 0.0, 1.0)

    # Keep the closest view inside the image.
    mx = min(small.shape[1] // 2 - 1, box[0] // 2)
    my = min(small.shape[0] // 2 - 1, box[1] // 2)
    allowed = np.zeros_like(score)
    allowed[my:small.shape[0] - my, mx:small.shape[1] - mx] = 1
    score = score * allowed + allowed * 1e-3

    spots, first = [], 0.0
    reach = max(box[0], small.shape[1] * 0.16), max(box[1], small.shape[0] * 0.16)
    yy, xx = np.mgrid[0:small.shape[0], 0:small.shape[1]]
    for _ in range(count):
        best = float(score.max())
        if best <= 0 or (spots and best < first * 0.55):
            break  # only dull corners left: fewer stops is better
        first = best if not spots else first
        # Any of the near-best places, so the same image gives a new tour each time.
        ys, xs = np.nonzero(score >= best * 0.85)
        pick = random.randrange(len(ys))
        y, x = int(ys[pick]), int(xs[pick])
        spots.append(((x + 0.5) / scale, (y + 0.5) / scale))
        score[((xx - x) / reach[0]) ** 2 + ((yy - y) / reach[1]) ** 2 < 1] = 0
    return spots or [(width / 2, height / 2)]


class SpaceGpu:
    """Draws frames on the graphics chip through OpenCV's OpenCL support: about a
    third of the CPU cost, with the same result. Anything going wrong switches it
    off until the next start, and the processor draws instead. Used from one thread."""

    def __init__(self):
        self.failed = False
        self._checked = False
        self._blocks = {}  # id of a level -> (level, x0, y0, x1, y1, uploaded part)

    def available(self):
        if not self._checked and not self.failed:
            self._checked = True
            try:
                self.failed = not (cv2.ocl.haveOpenCL()
                                   and cv2.ocl.Device.getDefault().type() == cv2.ocl.Device_TYPE_GPU)
            except Exception:
                self.failed = True
            print(f"[space] Drawing on the {'processor' if self.failed else 'graphics chip'}")
        return not self.failed

    def forget(self):
        self._blocks = {}

    def warp(self, pixels, matrix, area, size):
        """Like warpAffine. area is the part of pixels the frame shows. What's
        uploaded has some room around it, so it lasts for several seconds."""
        x0, y0, x1, y1 = area
        block = self._blocks.get(id(pixels))
        if block is None or not (block[1] <= x0 and block[2] <= y0 and block[3] >= x1 and block[4] >= y1):
            room_x, room_y = (x1 - x0) // 8, (y1 - y0) // 8
            bx0, by0 = max(0, x0 - room_x), max(0, y0 - room_y)
            bx1, by1 = min(pixels.shape[1], x1 + room_x), min(pixels.shape[0], y1 + room_y)
            while len(self._blocks) > 3:  # two images fading, two steps each
                self._blocks.pop(next(iter(self._blocks)))
            self._blocks.pop(id(pixels), None)
            part = np.ascontiguousarray(pixels[by0:by1, bx0:bx1])
            block = self._blocks[id(pixels)] = (pixels, bx0, by0, bx1, by1, cv2.UMat(part))
        matrix = matrix.copy()
        matrix[:, 2] -= (block[1], block[2])
        # No borderMode: with BORDER_REPLICATE OpenCV quietly uses the processor
        # instead. Views never leave the image, so there's no border to see.
        frame = cv2.warpAffine(block[5], matrix, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        return cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA).get()


class SpaceTour:
    """One image, the camera's wandering path over it, and the pixels it needs.

    A view is (center x, center y, width, angle), in image pixels and radians.
    Its height follows from the screen's shape. Magnification is screen pixels per
    image pixel, and it never goes above 1: at 1 every physical screen pixel
    shows its own image pixel, the most detail there is. Beyond that the image
    would only be stretched. The app is DPI aware and draws in physical pixels,
    so this holds on a high-DPI screen too.

    The path is zoom in, float, zoom out, float, to one place after another. It's
    laid out at a steady pace, then smoothed over a few seconds, so the camera
    eases through every change and never stops dead. Meanwhile it slowly spins. A
    tilted screen needs more image around it, so how wide it may go depends on the
    angle: _fit keeps every view's corners inside the image.

    The image is kept as half-size steps, and a frame is drawn from the one just
    above its magnification, so stars don't shimmer as it zooms out."""

    SAMPLES = 20  # path points per second
    SMOOTH_SECONDS = 3.0
    ZOOM_RATE = 0.05  # how fast the size changes: 5% a second
    FLOAT_PIXELS = 12.0  # screen pixels a second while floating
    TILE = 256
    EXIT_ZOOM = 1.3
    TRIES = 6  # paths to try if one passes over empty black areas
    FULL_ENOUGH, LEAST_FULL = 0.6, 0.35  # see _emptiest

    def __init__(self, image, entry, view_w, view_h, seconds, float_seconds, speed, closest, spin=0.0,
                 still=False):
        self.entry = entry
        self.still = still
        self.view = (view_w, view_h)
        self._widened = {}
        height, width = image.shape[:2]
        self.image_size = (width, height)
        self.widest = max(view_w / width, view_h / height)  # the image just fills the screen
        if self.widest > 1.0:
            raise ValueError("image is smaller than the screen")
        self.deepest = max(self.widest, min(1.0, closest))
        self.closest_w = view_w / self.deepest
        self.wide_step = max(0, math.floor(-math.log2(self.widest) + 1e-9))
        spots = find_space_spots(image, 8, self.closest_w, view_h / self.deepest)
        content = space_content(image)
        best = -1.0
        for _ in range(1 if still else self.TRIES):
            if still:
                path = np.array([self._fit(*spots[0], view_w / self.widest, 0.0)])
            else:
                path = self._wander(spots, seconds, float_seconds, speed,
                                    self._spin_for(math.radians(spin) / 60, seconds))
            emptiest = self._emptiest(path, content)
            if emptiest > best:
                best, self._path = emptiest, path
            if best >= self.FULL_ENOUGH:
                break
        if best < self.LEAST_FULL:
            raise SpaceImageUseless("too much of it is empty")
        self._build_levels(image)

    # ---- the path
    def _emptiest(self, path, content):
        """How full the emptiest view along a path is, 0 to 1: the share of a
        16 x 9 grid over the screen with something to see in it."""
        full = 1.0
        across, down = np.meshgrid((np.arange(48) + 0.5) / 48 - 0.5, (np.arange(27) + 0.5) / 27 - 0.5)
        down = down * self.view[1] / self.view[0]
        # Large views have more blocks than points to check, so widen each block.
        for cx, cy, w, angle in path[::self.SAMPLES]:
            reach = max(1, round(w / 48 / SPACE_BLOCK)) | 1
            if reach not in self._widened:
                self._widened[reach] = cv2.dilate(content.astype(np.uint8), np.ones((reach, reach), np.uint8))
            c, s = math.cos(angle) * w, math.sin(angle) * w
            x = ((cx + across * c - down * s) / SPACE_BLOCK).astype(int).clip(0, content.shape[1] - 1)
            y = ((cy + across * s + down * c) / SPACE_BLOCK).astype(int).clip(0, content.shape[0] - 1)
            cells = self._widened[reach][y, x].reshape(9, 3, 16, 3).max(axis=(1, 3))
            full = min(full, float(cells.mean()))
        return full

    def _bounds(self, angle):
        """Width and height of the box around a tilted view, per unit of its width."""
        c, s, shape = np.abs(np.cos(angle)), np.abs(np.sin(angle)), self.view[1] / self.view[0]
        return c + shape * s, s + shape * c

    def _max_w(self, angle):
        across, down = self._bounds(angle)
        return np.minimum(self.image_size[0] / across, self.image_size[1] / down)

    def _fit(self, cx, cy, w, angle):
        """The nearest view that stays inside the image. Takes arrays too."""
        across, down = self._bounds(angle)
        w = np.minimum(w, self._max_w(angle))
        half_w, half_h = w * across / 2, w * down / 2
        cx = np.minimum(np.maximum(cx, half_w), np.maximum(half_w, self.image_size[0] - half_w))
        cy = np.minimum(np.maximum(cy, half_h), np.maximum(half_h, self.image_size[1] - half_h))
        return cx, cy, w, angle

    def _spin_for(self, rate, seconds):
        """Radians a second. The angle swings through level halfway, and spins
        less on an image too small to be tilted that far and still be zoomed."""
        for part in (1.0, 0.6, 0.3, 0.15):
            angles = np.linspace(0, rate * part * seconds / 2, 30)
            if self._max_w(angles).min() >= self.closest_w * 1.25:
                return rate * part * random.choice((-1, 1))
        return 0.0

    def _wander(self, spots, seconds, float_seconds, speed, spin):
        def angle_at(count):
            return spin * (count / self.SAMPLES - seconds / 2)

        def fit(cx, cy, w):
            return self._fit(cx, cy, w, angle_at(len(points)))[:3]

        def move(target):
            (ax, ay, aw), (bx, by, bw) = points[-1], target
            zoom = abs(math.log(bw / aw)) / (self.ZOOM_RATE * speed)
            across = math.hypot(bx - ax, by - ay) / max(aw, bw) * self.view[0]
            # Zooming toward a corner moves the far corner twice as fast as
            # zooming toward the middle, so take longer over it.
            room = abs(aw - bw) / 2 / max(aw, bw) * self.view[0]
            zoom *= 1 + min(1.0, across / max(room, 1.0)) * 0.6
            count = max(1, round(max(zoom, across / (40.0 * speed), 1.0) * self.SAMPLES))
            for i in range(1, count + 1):
                t = i / count
                # Even zooming: the size changes by the same factor each second,
                # and the view closes in on its target rather than passing it.
                w = aw * (bw / aw) ** t
                if abs(bw - aw) > 1e-6 * aw:
                    t = (w - aw) / (bw - aw)
                points.append((ax + (bx - ax) * t, ay + (by - ay) * t, w))

        def float_about():
            """Drift a little, in whichever direction has room."""
            hold = float_seconds * random.uniform(0.75, 1.35)
            cx, cy, w = points[-1]
            reach = self.FLOAT_PIXELS * speed * hold * w / self.view[0]
            there, gone = points[-1], -1.0
            first = random.uniform(0, math.tau)
            for i in range(6):
                heading = first + i * math.tau / 6
                x, y, _ = fit(cx + math.cos(heading) * reach, cy + math.sin(heading) * reach, w)
                if math.hypot(x - cx, y - cy) > gone * 1.2 + 0.5:
                    there, gone = (x, y, w), math.hypot(x - cx, y - cy)
            count = max(1, round(hold * self.SAMPLES))
            for i in range(1, count + 1):
                points.append(tuple(a + (b - a) * i / count for a, b in zip((cx, cy, w), there)))

        def wide_view(spot):
            """A wider view with both this one and, if it fits, the next spot."""
            cx, cy, w = points[-1]
            shape = self.view[1] / self.view[0]
            left, right = min(cx - w / 2, spot[0] - self.closest_w / 2), max(cx + w / 2, spot[0] + self.closest_w / 2)
            top = min(cy - w * shape / 2, spot[1] - self.closest_w * shape / 2)
            bottom = max(cy + w * shape / 2, spot[1] + self.closest_w * shape / 2)
            both = max(right - left, (bottom - top) / shape)
            wider = max(both, w * random.uniform(1.6, 3.0))
            if both <= self._max_w(angle_at(len(points))):
                return fit((left + right) / 2, (top + bottom) / 2, wider)
            return fit(cx, cy, wider)

        points = []
        points.append(fit(*spots[0], self.view[0] / self.widest))
        left = list(spots)
        spot = left.pop(0)
        while len(points) < seconds * self.SAMPLES:
            move(fit(*spot, self.closest_w * random.uniform(1.0, 1.25)))
            float_about()
            if not left:
                left = [other for other in spots if other != spot] or list(spots)
            spot = left.pop(random.randrange(len(left)))
            move(wide_view(spot))
            float_about()
        path = np.array(points[:max(2, round(seconds * self.SAMPLES))])
        angles = angle_at(np.arange(len(path)))
        path = self._smoothed(np.column_stack(self._fit(*path.T, angles)))
        return np.column_stack(self._fit(*path.T))

    def _smoothed(self, points):
        size = int(self.SMOOTH_SECONDS * self.SAMPLES) | 1
        # Room to ease in from, and out to, a standstill.
        points = np.pad(points, ((size, size), (0, 0)), mode="edge")
        for _ in range(2):
            padded = np.pad(points, ((size // 2, size // 2), (0, 0)), mode="edge")
            total = np.cumsum(np.vstack([np.zeros((1, 4)), padded]), axis=0)
            points = (total[size:] - total[:-size]) / size
        return points

    def position(self, seconds):
        """The view at a time. It comes to rest at the end of the path, then
        wanders back along it, so it can go on for as long as it's needed."""
        last = len(self._path) - 1
        if last == 0:
            return tuple(self._path[0])
        at = max(0.0, seconds * self.SAMPLES) % (2 * last)
        at = min(at, 2 * last - at)
        i = min(int(at), last - 1)
        return tuple(self._path[i] + (self._path[i + 1] - self._path[i]) * (at - i))

    def zoomed(self, view, factor):
        """view zoomed about its center by factor, within what's allowed."""
        return self._fit(view[0], view[1], max(view[2] / factor, self.closest_w), view[3])

    def exit_zoom(self, seconds, fade):
        """How to zoom while fading away, starting now: further in if there's
        detail left, otherwise out. 1 = just keep wandering."""
        if self.still:
            return 1.0
        for factor in (self.EXIT_ZOOM, 1 / self.EXIT_ZOOM, self.EXIT_ZOOM ** 0.5, self.EXIT_ZOOM ** -0.5):
            for part in (0.25, 0.5, 0.75, 1.0):
                view = self.position(seconds + fade * part)
                if not (self.closest_w <= view[2] / factor ** part <= self._max_w(view[3])
                        and self._covered(self.zoomed(view, factor ** part))):
                    break
            else:
                return factor
        return 1.0

    # ---- the pixels
    def _step_for(self, w):
        wanted = math.floor(-math.log2(min(1.0, self.view[0] / w)) + 1e-9)
        return min(self.wide_step, max(0, wanted))

    def _tiles(self, view, step, around=4):
        """The tiles of a step a view touches, with a little around it."""
        sx, sy = self._scales[step]
        rows, columns = self._have[step].shape
        across, down = self._bounds(view[3])
        half_w, half_h = view[2] * across / 2, view[2] * down / 2
        return (slice(max(0, int((view[1] - half_h) * sy - around) // self.TILE),
                      min(rows, int((view[1] + half_h) * sy + around) // self.TILE + 1)),
                slice(max(0, int((view[0] - half_w) * sx - around) // self.TILE),
                      min(columns, int((view[0] + half_w) * sx + around) // self.TILE + 1)))

    def _covered(self, rect):
        step = self._step_for(rect[2])
        return step == self.wide_step or bool(self._have[step][self._tiles(rect, step)].all())

    def _build_levels(self, image):
        width, height = self.image_size
        self._levels, self._scales, self._have = [], [], []
        level, full = image, []
        for step in range(self.wide_step + 1):
            if step:
                level = cv2.resize(level, (max(1, level.shape[1] // 2), max(1, level.shape[0] // 2)),
                                   interpolation=cv2.INTER_AREA)
            full.append(level)
            self._scales.append((level.shape[1] / width, level.shape[0] / height))
            self._have.append(np.zeros((-(-level.shape[0] // self.TILE), -(-level.shape[1] // self.TILE)), bool))
        for rect in self._path[::5]:
            # Both steps around the moment it changes from one to the other.
            for step in {self._step_for(rect[2] * near) for near in (0.97, 1.0, 1.03)}:
                # More than is checked for later: it moves between these points.
                self._have[step][self._tiles(rect, step, around=40)] = True
        for step, level in enumerate(full):
            if step == self.wide_step or self._have[step].mean() > 0.8:
                self._have[step][:] = True
                self._levels.append(level)
                continue
            # Deep steps only keep what the path visits: a 100-megapixel image
            # would otherwise hold 300 MB. Windows gives fresh zeroed memory
            # real pages only where it's written, so the gaps cost nothing.
            sparse = np.zeros(level.shape, np.uint8)
            t = self.TILE
            for row, column in zip(*np.nonzero(self._have[step])):
                area = slice(row * t, (row + 1) * t), slice(column * t, (column + 1) * t)
                sparse[area] = level[area]
            self._levels.append(sparse)

    def memory_bytes(self):
        return sum(round(level.nbytes * have.mean()) for level, have in zip(self._levels, self._have))

    def render_into(self, frame, view, top, bottom, gpu=None):
        """Draws screen rows top to bottom of a view into a BGRA array. Any
        thread, except with gpu, which belongs to one."""
        step = self._step_for(view[2])
        while step < self.wide_step and not self._have[step][self._tiles(view, step)].all():
            step += 1
        pixels, (sx, sy) = self._levels[step], self._scales[step]
        size = view[2] / self.view[0]
        c, s = math.cos(view[3]) * size, math.sin(view[3]) * size
        # Screen pixel centers -> image -> pixel centers of this step.
        matrix = np.array([[c * sx, -s * sx, 0.0], [s * sy, c * sy, 0.0]])
        middle = np.array([(self.view[0] - 1) / 2, (self.view[1] - 1) / 2 - top])
        matrix[:, 2] = np.array([view[0] * sx - 0.5, view[1] * sy - 0.5]) - matrix[:, :2] @ middle
        # Only hand over the visible part: warpAffine can't take an image over
        # 32,767 pixels wide, and some of these are.
        right, low = self.view[0] - 1, bottom - top - 1
        corners = matrix @ np.array([[0, right, 0, right], [0, 0, low, low], [1, 1, 1, 1]], float)
        x0, y0 = np.maximum(0, np.floor(corners.min(axis=1)).astype(int) - 1)
        x1, y1 = np.ceil(corners.max(axis=1)).astype(int) + 2
        x1, y1 = min(pixels.shape[1], max(x0 + 1, x1)), min(pixels.shape[0], max(y0 + 1, y1))
        if gpu is not None:
            frame[top:bottom] = gpu.warp(pixels, matrix, (x0, y0, x1, y1), (self.view[0], bottom - top))
            return
        part = pixels[y0:y1, x0:x1]
        matrix[:, 2] -= (x0, y0)
        strip = cv2.warpAffine(part, matrix, (self.view[0], bottom - top), borderMode=cv2.BORDER_REPLICATE,
                               flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        frame[top:bottom] = cv2.cvtColor(strip, cv2.COLOR_BGR2BGRA)

    def render(self, view):
        frame = np.empty((self.view[1], self.view[0], 4), np.uint8)
        self.render_into(frame, view, 0, self.view[1])
        return frame


class SpaceFeed:
    """Finds, downloads and prepares images on its own thread, one tour ahead.
    Works from what's saved when there's no internet."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.folder = space_cache_dir()
        self._wake = threading.Condition()
        self._thread = None
        self._stop = False
        self._view = None
        self._ready = None
        self._loaded = False
        self._entries = {}  # "feed_id" -> entry
        self._seen = []  # keys, oldest first
        self._bad = set()  # skipped until the next start
        self._useless = []  # skipped for good
        self._asked = set()  # feeds answered since the start, even if with nothing useful
        self._checked = 0.0
        self._tried = 0.0
        self._used_day, self._used_bytes, self._used_older = "", 0, 0
        self.saving = False  # on battery: only saved images, held still
        self._showing = None
        self.message = ""
        self.offline = False

    # ---- called from the GUI thread
    def start(self, view):
        with self._wake:
            if view != self._view:
                self._view, self._ready = view, None
            self._stop = False
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="space")
                self._thread.start()
            self._wake.notify_all()

    def stop(self):
        with self._wake:
            self._stop, self._ready = True, None
            self._wake.notify_all()

    def take_tour(self):
        with self._wake:
            tour, self._ready = self._ready, None
            if tour is not None and not (self.wanted(tour.entry) and tour.view == self._view):
                tour = None
            if tour is not None:
                self._showing = self._key(tour.entry)
            self._wake.notify_all()
            return tour

    def check_now(self):
        with self._wake:
            self._checked = self._tried = 0.0
            self._wake.notify_all()

    def settings_changed(self):
        """Drop what was prepared under other settings, and don't sit out a retry wait."""
        with self._wake:
            self._ready = None
            self._wake.notify_all()

    def status(self):
        lines = [self.message] if self.message else []
        if self._checked:
            count = sum(1 for _ in self.folder.glob("*.jpg"))
            lines.append(f"Last checked {datetime.fromtimestamp(self._checked):%d %B, %H:%M}. "
                         f"{self._used_today() / 1e6:.0f} MB downloaded today, "
                         f"{count} images saved.")
        return "\n".join(lines)

    # ---- choosing
    @staticmethod
    def _key(entry):
        return f"{entry['feed']}_{entry['id']}"

    def _path(self, entry):
        return self.folder / f"{self._key(entry)}.jpg"

    def wanted(self, entry):
        return all(self.cfg.get(switch) for switch in entry["telescopes"])

    def _is_recent(self, entry):
        try:
            age = datetime.now() - datetime.strptime(entry["date"], "%Y-%m-%d")
        except ValueError:
            return False
        return age.days <= self.cfg.get("space_recent_days", 60)

    def _zoom_range(self, entry):
        """How far this image can be zoomed on this screen. Below 1 it's too small."""
        factor = space_decode_factor(entry["width"], entry["height"],
                                     self.cfg.get("space_max_megapixels", 100))
        if not factor:
            return 0.0
        return min(entry["width"] / factor / self._view[0], entry["height"] / factor / self._view[1])

    def pool(self, any_age=False):
        """Entries the current settings allow, newest first, without the copies
        the two ESA sites share."""
        found, taken = [], set()
        for entry in sorted(self._entries.values(), key=lambda e: e["date"], reverse=True):
            same = (entry["title"].lower(), entry["width"], entry["height"])
            key = self._key(entry)
            if same in taken or key in self._bad or key in self._useless or not self.wanted(entry):
                continue
            taken.add(same)
            found.append(entry)
        zoomable = [e for e in found if self._zoom_range(e) >= 1.5]
        found = zoomable or [e for e in found if self._zoom_range(e) >= 1.0]
        if not (any_age or self.cfg.get("space_show_older", True)):
            # Nothing that new yet: the latest few beat a black screen.
            found = [e for e in found if self._is_recent(e)] or found[:5]
        return found

    def _choose(self):
        if not any(self.cfg.get(switch) for switch in SPACE_SWITCH_FEEDS):
            raise LookupError("No telescopes are switched on.")
        pool = self.pool()
        if not pool:
            raise LookupError("No images from the telescopes you picked are big enough for this screen."
                              if self._entries else "No image list yet.")
        saved = {self._key(e) for e in pool if self._path(e).exists()}
        left = self._download_left()
        allowed = not (self.offline or self._no_network())
        older = self._older_today() < self.cfg.get("space_daily_older", 10) or not saved
        usable = [e for e in pool if self._key(e) in saved or
                  (allowed and (e["size"] or 2e7) <= left and (older or self._is_recent(e)))]
        if not usable:  # an older one that's saved beats a black screen
            usable = [e for e in self.pool(any_age=True) if self._path(e).exists()]
        if not usable and self._no_network():
            raise LookupError("No images are saved yet, and downloading is off" +
                              (" on battery." if self.saving else "."))
        if not usable:
            raise LookupError("Can't reach the telescope sites, and nothing is saved yet." if self.offline
                              else "Today's download limit is reached, and nothing suitable is saved.")
        seen = set(self._seen)
        new = [e for e in usable if self._key(e) not in seen and self._is_recent(e)]
        if not saved:  # something quick first, so the screen isn't black for long
            quick = [e for e in (new or usable) if 0 < e["size"] < 15e6]
            if quick:
                return quick[0]
        if new:
            return new[0]
        shown_lately = set(self._seen[-min(60, len(usable) // 2):]) if len(usable) > 1 else set()
        return random.choice([e for e in usable if self._key(e) not in shown_lately] or usable)

    # ---- network and disk, on the worker
    def _cancelled(self):
        return self._stop

    def _no_network(self):
        return self.saving or bool(self.cfg.get("space_saved_only"))

    def _used_today(self):
        return self._used_bytes if self._used_day == f"{datetime.now():%Y-%m-%d}" else 0

    def _older_today(self):
        return self._used_older if self._used_day == f"{datetime.now():%Y-%m-%d}" else 0

    def _download_left(self):
        return self.cfg.get("space_daily_download_mb", 500) * 1_000_000 - self._used_today()

    def _count_download(self, size, older=0):
        used, used_older = self._used_today(), self._older_today()
        self._used_day = f"{datetime.now():%Y-%m-%d}"
        self._used_bytes, self._used_older = used + size, used_older + older

    def _load(self):
        self._loaded = True
        self.folder.mkdir(parents=True, exist_ok=True)
        for leftover in self.folder.glob("*.part"):
            leftover.unlink(missing_ok=True)
        try:
            data = json.loads((self.folder / "index.json").read_text(encoding="utf-8"))
            self._entries = {self._key(e): e for e in data.get("entries", []) if check_space_entry(e)}
            self._seen = [str(k) for k in data.get("seen", [])][-SPACE_MAX_ENTRIES:]
            self._useless = [str(k) for k in data.get("useless", [])][-SPACE_MAX_ENTRIES:]
            self._checked = min(time.time(), float(data.get("checked", 0)))
            self._used_day, self._used_bytes = str(data.get("day", "")), max(0, int(data.get("bytes", 0)))
            self._used_older = max(0, int(data.get("older", 0)))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as e:
            print(f"[space] Saved image list could not be read, starting a new one: {e}")

    def _save(self):
        data = {"entries": list(self._entries.values()), "seen": self._seen, "useless": self._useless, "checked": self._checked,
                "day": self._used_day, "bytes": self._used_bytes, "older": self._used_older}
        temp = self.folder / "index.json.part"
        temp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(temp, self.folder / "index.json")

    def _fetch_page(self, feed, page):
        chunks = []
        url = SPACE_FEEDS[feed]
        if page > 1:
            url += f"{'&' if '?' in url else '?'}page={page}"
        self._count_download(_space_download(url, SPACE_FEED_LIMIT, self._cancelled, chunks.append))
        data = json.loads(b"".join(chunks).decode("utf-8"))
        if feed == "roman":
            entries = parse_roman_feed(data, self.cfg.get("space_max_megapixels", 100))
            if page == 1:  # the file chosen depends on the memory limit, so drop earlier choices
                self._entries = {k: e for k, e in self._entries.items() if e["feed"] != feed}
            self._entries.update((self._key(e), e) for e in entries)
            # It doesn't say how many pages there are, only whether this one is full.
            return page + (len(data) == 100)
        for entry in parse_space_feed(data, feed):
            self._entries[self._key(entry)] = entry
        return max(1, math.ceil(int(data.get("Count") or 0) / 100))

    def _refresh(self):
        if self._no_network():
            return
        feeds = {f for switch, names in SPACE_SWITCH_FEEDS.items() if self.cfg.get(switch) for f in names}
        missing = {f for f in feeds - self._asked if not any(e["feed"] == f for e in self._entries.values())}
        now = time.time()
        due = now - self._checked > self.cfg.get("space_check_hours", 6) * 3600
        if not (due or missing) or now - self._tried < 60:
            return
        self._tried = now
        if not self._showing:
            self.message = "Looking for the newest telescope images..."
        failed = None
        for feed in sorted(feeds if due else missing):
            try:
                pages = self._fetch_page(feed, 1)
                self._asked.add(feed)
                if self.cfg.get("space_show_older", True) and pages > 1:
                    # A different slice of the archive each time.
                    self._fetch_page(feed, random.randint(2, pages))
            except InterruptedError:
                raise
            except Exception as e:
                failed = e
                print(f"[space] Could not check the {feed} feed: {e}")
        self.offline = failed is not None
        if failed is None:
            self._checked = now
        if len(self._entries) > SPACE_MAX_ENTRIES:
            newest = sorted(self._entries.items(), key=lambda kv: kv[1]["date"], reverse=True)
            self._entries = dict(newest[:SPACE_MAX_ENTRIES])
        self._save()

    def _obtain(self, entry):
        path = self._path(entry)
        if path.exists():
            os.utime(path)  # most recently used: last to be cleared
            return path
        if not self._showing:
            self.message = f"Downloading \"{entry['title']}\" ({entry['size'] / 1e6:.0f} MB)..."
        temp = path.with_suffix(".part")
        received = 0
        limit = int(min(SPACE_IMAGE_LIMIT, self._download_left()))
        try:
            with open(temp, "wb") as file:
                def write(chunk):
                    nonlocal received
                    received += len(chunk)
                    file.write(chunk)
                _space_download(entry["url"], limit, self._cancelled, write)
            os.replace(temp, path)
        finally:
            self._count_download(received, older=0 if self._is_recent(entry) else 1)
            temp.unlink(missing_ok=True)
        self._tidy(keep=path)
        return path

    def _tidy(self, keep):
        """Keeps the saved images within their limit, oldest use first, and
        clears older ones if only recent images are wanted."""
        files = sorted(self.folder.glob("*.jpg"), key=lambda f: f.stat().st_mtime)
        if not self.cfg.get("space_show_older", True):
            allowed = {self._path(e) for e in self.pool()}
            for file in [f for f in files if f not in allowed and f != keep]:
                file.unlink(missing_ok=True)
                files.remove(file)
        total = sum(f.stat().st_size for f in files)
        for file in files:
            if total <= self.cfg.get("space_cache_mb", 1000) * 1_000_000:
                break
            if file != keep:
                total -= file.stat().st_size
                file.unlink(missing_ok=True)

    def _prepare(self):
        self._refresh()
        entry = self._choose()
        key = self._key(entry)
        view = self._view
        try:
            path = self._obtain(entry)
            self.offline = False
            image = load_space_image(path, self.cfg.get("space_max_megapixels", 100))
            tour = SpaceTour(image, entry, view[0], view[1],
                             min(300, self.cfg.get("space_image_seconds", 120)) + SpaceLayer.FADE_SECONDS,
                             self.cfg.get("space_float_seconds", 12.0), self.cfg.get("space_speed", 100) / 100.0,
                             self.cfg.get("space_closest_zoom", 95) / 100.0, self.cfg.get("space_spin", 20),
                             still=self.saving or self.cfg.get("space_motion") == "still")
        except InterruptedError:
            raise
        except (urllib.error.HTTPError, ValueError, cv2.error, MemoryError) as e:
            # This image is the problem, not the connection.
            print(f"[space] Skipping '{entry['title']}': {e}")
            self._bad.add(key)
            if isinstance(e, SpaceImageUseless):
                self._useless.append(key)
                self._save()
            self._path(entry).unlink(missing_ok=True)
            return None
        except OSError:
            self.offline = True
            raise
        self._seen = [k for k in self._seen if k != key] + [key]
        self._save()
        return tour

    def _run(self):
        me = threading.current_thread()
        while True:
            with self._wake:
                while self._ready is not None and not self._stop:
                    self._wake.wait()
                if self._stop:
                    if self._thread is me:
                        self._thread = None
                    return
                settings = space_settings(self.cfg)
            pause = 0
            try:
                if not self._loaded:
                    self._load()
                tour = self._prepare()
                with self._wake:
                    if tour is None:
                        pause = 1
                    elif settings == space_settings(self.cfg) and tour.view == self._view and not self._stop:
                        self._ready = tour
                        self.message = ""
            except InterruptedError:
                continue
            except LookupError as e:
                self.message = str(e)
                pause = 60
            except Exception as e:
                print(f"[space] {type(e).__name__}: {e}")
                self.message = "Can't reach the telescope sites right now. Trying again soon."
                pause = 5 if any(self.folder.glob("*.jpg")) else 60
            if pause:
                with self._wake:
                    if not self._stop:
                        self._wake.wait(pause)


def space_settings(cfg):
    """What a prepared image depends on."""
    return tuple(cfg.get(key) for key in (
        "space_webb", "space_hubble", "space_roman", "space_other", "space_ground", "space_show_older",
        "space_recent_days", "space_saved_only", "space_motion", "space_float_seconds", "space_speed", "space_spin",
        "space_closest_zoom", "space_max_megapixels"))


def render_space_caption(title, detail, max_width, scale):
    """Title and credit on a soft dark plate. Painted as plain text only."""
    title_font, detail_font = QFont("Segoe UI"), QFont("Segoe UI")
    title_font.setPixelSize(round(15 * scale))
    title_font.setWeight(QFont.DemiBold)
    detail_font.setPixelSize(round(11 * scale))
    pad = round(10 * scale)
    flags = int(Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop)
    blocks, width, height = [], 0, pad
    for text, font, colour in ((title, title_font, QColor(255, 255, 255, 235)),
                               (detail, detail_font, QColor(255, 255, 255, 190))):
        if not text:
            continue
        bounds = QFontMetrics(font).boundingRect(QRect(0, 0, round(max_width) - pad * 2, 10000), flags, text)
        blocks.append((text, font, colour, height, bounds.height()))
        width, height = max(width, bounds.width() + 2), height + bounds.height() + round(2 * scale)
    pixmap = QPixmap(width + pad * 2, height + pad)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(0, 0, 0, 110))
    p.drawRoundedRect(QRectF(pixmap.rect()), 6 * scale, 6 * scale)
    for text, font, colour, top, block_height in blocks:
        p.setFont(font)
        p.setPen(colour)
        p.drawText(QRect(pad, top, width, block_height + 2), flags, text)
    p.end()
    return pixmap


class SpacePicture:
    """One image on screen: its tour, its graphics item and the frame being drawn."""

    STRIPS = 3  # a frame is drawn in this many pieces at once, so it's ready in time

    def __init__(self, tour, item, pool, gpu_pool, gpu):
        self.tour, self.item, self._pool = tour, item, pool
        self._gpu_pool, self._gpu = gpu_pool, gpu
        self.time = 0.0
        self.drawn = None  # the view on screen
        self._job = None
        self._exit = None  # (zoom factor, start time, seconds) while leaving

    def leave(self, seconds):
        self._exit = (self.tour.exit_zoom(self.time, seconds), self.time, seconds)

    def view(self):
        rect = self.tour.position(self.time)
        if self._exit and self._exit[0] != 1.0:
            factor, since, seconds = self._exit
            t = min(1.0, (self.time - since) / seconds)
            rect = self.tour.zoomed(rect, factor ** (t * t * (2 - t)))
        return rect

    def request(self, use_gpu):
        rect = self.view()
        if self._job is not None or rect == self.drawn:
            return
        width, height = self.tour.view
        image = QImage(width, height, QImage.Format_RGB32)
        bits = image.bits()
        bits.setsize(image.byteCount())
        frame = np.frombuffer(bits, np.uint8).reshape(height, width, 4)
        if use_gpu and not self._gpu.failed:
            self._job = ([self._gpu_pool.submit(self._draw_gpu, image, self.tour, frame, rect, self._gpu)], image, rect)
            return
        edges = [height * i // self.STRIPS for i in range(self.STRIPS + 1)]
        jobs = [self._pool.submit(self._draw, image, self.tour, frame, rect, a, b)
                for a, b in zip(edges, edges[1:])]
        self._job = (jobs, image, rect)

    @staticmethod
    def _draw(_image, tour, frame, rect, top, bottom):
        """frame is the image's own memory and doesn't keep it alive. Holding
        _image here does, even if this picture is dropped mid-draw."""
        tour.render_into(frame, rect, top, bottom)

    @staticmethod
    def _draw_gpu(_image, tour, frame, rect, gpu):
        if gpu.available():
            try:
                tour.render_into(frame, rect, 0, len(frame), gpu)
                return
            except Exception as e:
                print(f"[space] Graphics chip drawing failed, using the processor: {e}")
                gpu.failed = True
                gpu.forget()
        tour.render_into(frame, rect, 0, len(frame))

    def collect(self):
        if self._job is None or not all(job.done() for job in self._job[0]):
            return
        (jobs, image, rect), self._job = self._job, None
        for job in jobs:
            job.result()
        self.item.setPixmap(QPixmap.fromImage(image))
        self.item.setVisible(True)
        self.drawn = rect


class SpaceLayer:
    """Plays SpaceFeed's tours as the background, changing image on a timer with
    a slow fade that keeps zooming. Frames are drawn on worker threads. With
    still images, nothing is redrawn between changes."""

    FADE_SECONDS = 6.0
    STILL_FADE_SECONDS = 2.5
    MARGIN = 16

    def __init__(self, scene, rect: QRectF, cfg):
        self.cfg = cfg
        self.rect = rect
        self.caption_area = QRectF(rect)
        self.feed = SpaceFeed(cfg)
        self.active = False
        self.saving = False  # on battery
        self.current = self.leaving = None  # SpacePictures
        self._skip = False
        self._since_drawn = 0.0
        self._fade = None
        self._caption_key = None
        self._settings = space_settings(cfg)
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=SpacePicture.STRIPS,
                                                           thread_name_prefix="space-draw")
        self._gpu = SpaceGpu()
        self._gpu_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="space-gpu")
        self.items = [QGraphicsPixmapItem(), QGraphicsPixmapItem()]
        self.caption = QGraphicsPixmapItem()
        for item, z in zip(self.items + [self.caption], (-10, -9, 45)):
            item.setZValue(z)
            item.setVisible(False)
            item.setAcceptedMouseButtons(Qt.NoButton)
            scene.addItem(item)

    @property
    def tour(self):
        return self.current.tour if self.current else None

    def _view(self):
        return int(self.rect.width()), int(self.rect.height())

    def still(self):
        return self.saving or self.cfg.get("space_motion") == "still"

    def set_active(self, active, on_battery=False):
        saving = on_battery and self.cfg.get("space_battery", "still") == "still"
        if saving != self.saving:
            self.saving = self.feed.saving = saving
            self.feed.settings_changed()
            # A picture prepared as a still has nothing to wander over.
            self._skip = self._skip or (not self.still() and self.tour is not None and self.tour.still)
        if active == self.active:
            return
        self.active = active
        if active:
            self.feed.start(self._view())
        else:
            self.feed.stop()
            self._clear()

    def _clear(self):
        self.current = self.leaving = self._fade = self._caption_key = None
        self._skip = False
        self._forget_uploads()
        for item in self.items + [self.caption]:
            item.setVisible(False)
            item.setPixmap(QPixmap())

    def set_rect(self, rect):
        self.rect = rect
        self._clear()
        if self.active:
            self.feed.start(self._view())

    def set_caption_area(self, area):
        self.caption_area = area
        self._caption_key = None

    def next_now(self):
        self._skip = True

    def refresh_config(self):
        settings = space_settings(self.cfg)
        if settings == self._settings:
            return
        self._settings = settings
        self.feed.settings_changed()
        if self.tour is not None:
            # A telescope was just switched off, or stills switched to moving.
            self._skip = (self._skip or self.tour.entry not in self.feed.pool()
                          or (self.tour.still and not self.still()))

    def _forget_uploads(self):
        """Gives back the memory of images no longer moving, on the thread that uses it."""
        self._gpu_pool.submit(self._gpu.forget)

    def shutdown(self):
        self.feed.stop()
        # Wait: OpenCL calls cut off halfway at exit can crash in the driver.
        self._gpu_pool.shutdown(wait=True, cancel_futures=True)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _change_image(self):
        tour = self.feed.take_tour()
        if tour is None:
            return
        self._skip = False
        self.leaving = self.current
        if self.leaving is not None:
            self.leaving.leave(self.FADE_SECONDS)
            self.leaving.item.setZValue(-10)
        item = next(i for i in self.items if self.leaving is None or i is not self.leaving.item)
        item.setPixmap(QPixmap())
        item.setOpacity(0.0)
        item.setZValue(-9)
        self.current = SpacePicture(tour, item, self._pool, self._gpu_pool, self._gpu)
        self._fade = 0.0

    def step(self, dt):
        self._update_caption()
        if self._fade is None and (self.current is None or self._skip or
                                   self.current.time >= self.cfg.get("space_image_seconds", 120)):
            self._change_image()
        if self.current is None:
            return
        showing = [p for p in (self.leaving, self.current) if p is not None]
        for picture in showing:
            picture.collect()
            # The camera starts once its first frame is up.
            if picture.drawn is not None:
                picture.time += dt
        if self._fade is not None and self.current.drawn is not None:
            self._fade += dt

        # Frames land on whole timer ticks, so allow half a tick: otherwise a
        # tick a hair too early skips a frame, and the movement stutters.
        self._since_drawn += dt
        if self._since_drawn < 1.0 / max(1, self.cfg.get("space_fps", 30) or 30) - 0.008:
            return
        self._since_drawn = 0.0
        if self._fade is not None:
            self._step_fade()
        for picture in showing:
            if picture.drawn is None or not (self.still() or picture.tour.still):
                picture.request(self.cfg.get("space_gpu", True))

    def _step_fade(self):
        t = min(1.0, self._fade / (self.STILL_FADE_SECONDS if self.still() else self.FADE_SECONDS))
        self.current.item.setOpacity(t * t * (3 - 2 * t))
        if t >= 1.0:
            self._fade = None
            if self.leaving is not None:
                self.leaving.item.setVisible(False)
                self.leaving.item.setPixmap(QPixmap())
                self.leaving = None
                self._forget_uploads()

    def _update_caption(self):
        if self.tour is None:
            title, detail = "", self.feed.message
        else:
            entry = self.tour.entry
            title = entry["title"] if self.cfg.get("space_show_title", True) else ""
            when = datetime.strptime(entry["date"], "%Y-%m-%d")
            detail = f"Credit: {entry['credit']}"
            if entry["feed"] == "roman":  # NASA's own images aren't under that licence
                detail = detail.replace("Credit: Image: ", "Credit: ")
            else:
                detail += " (CC BY 4.0)"
            if title:
                detail = f"Released {when.day} {when:%B %Y}\n{detail}"
        corner = self.cfg.get("space_caption_position", "bottom_right")
        key = (title, detail, corner)
        if key == self._caption_key:
            return
        self._caption_key = key
        if not (title or detail):
            self.caption.setVisible(False)
            return
        screen = QApplication.primaryScreen()
        scale = max(1.0, screen.logicalDotsPerInch() / 96.0) if screen else 1.0
        area = self.caption_area
        pixmap = render_space_caption(title, detail, min(520 * scale, area.width() * 0.6), scale)
        self.caption.setPixmap(pixmap)
        left, top = area.left() + self.MARGIN, area.top() + self.MARGIN
        if corner.endswith("right"):
            left = area.right() - pixmap.width() - self.MARGIN
        if corner.startswith("bottom"):
            top = area.bottom() - pixmap.height() - self.MARGIN
        self.caption.setPos(round(left), round(top))
        self.caption.setVisible(True)


# --------------------------------------------------------------------------
# Scene / view
# --------------------------------------------------------------------------
SPACING_MARGIN = 24  # px gap kept between floating items when placing/spacing them


def _inflated(rect: QRectF, margin: float) -> QRectF:
    return rect.adjusted(-margin, -margin, margin, margin)


class WallpaperScene(QGraphicsScene):
    MAX_ITEM_BYTES = 1_000_000_000

    def __init__(self, rect: QRectF, cfg):
        super().__init__(rect)
        # Nearly everything here moves every frame, which makes maintaining
        # the default BSP index pure overhead.
        self.setItemIndexMethod(QGraphicsScene.NoIndex)
        self.cfg = cfg
        self.items_list = []
        self.paused = False
        self.background = BackgroundLayer(self, rect, cfg)
        self.space = SpaceLayer(self, rect, cfg)
        self.static_pool = []  # for swapping in when a video fails
        self._candidate_media = []  # cached so half-life refreshes don't rescan the folder every time
        self._active_paths = set()  # files currently in use by an on-screen item: enforces "no duplicates"
        self._pending = []  # (future, path, layer) for images still being decoded
        self._audio_since_drawn = 0.0
        self.motion_area = QRectF(rect)  # the free area of all monitors, for items that stay on screen
        self.visualizer_area = QRectF(rect)  # the free area of the main monitor
        self._media_files = []
        self._scanned_key = None
        self._scan_future = None
        self._scan_key = None
        self._scan_cancel = threading.Event()

        self.governor = ResourceGovernor(cfg)

        self.audio_visualizer = AudioVisualizer()
        self.audio_item = AudioVisualizerItem(self.audio_visualizer, cfg)
        self.audio_item.setVisible(False)
        self.addItem(self.audio_item)
        self.update_audio_visualizer()

    def update_audio_visualizer(self):
        self.audio_item.apply_config(self.visualizer_area)

    def set_work_areas(self, motion_area: QRectF, visualizer_area: QRectF):
        """The parts of the screen the taskbar leaves free."""
        self.motion_area = motion_area
        self.visualizer_area = visualizer_area
        self.space.set_caption_area(visualizer_area)
        self.update_audio_visualizer()

    def set_rect(self, rect: QRectF):
        """The virtual desktop changed size (a monitor or resolution change)."""
        self.setSceneRect(rect)
        self.background.set_rect(rect)
        self.space.set_rect(rect)
        self.update_audio_visualizer()

    def space_allowed(self):
        """Has its own battery setting, instead of switching off with the rest."""
        return (bool(self.cfg.get("enable_background")) and self.cfg.get("background_mode") == "space"
                and not (self.governor.battery_active and self.cfg.get("space_battery") == "off"))

    def next_background(self):
        (self.space if self.space_allowed() else self.background).next_now()

    def set_paused(self, paused):
        self.paused = paused
        for item in self.items_list:
            item.set_paused(paused)
        if paused:
            self.audio_visualizer.stop()

    def _assign_lifetime(self, item):
        """Half-life: draw this item's lifetime from an exponential
        distribution whose MEDIAN equals the configured half-life, so
        items rotate out individually and asynchronously — never all at
        once, matching what a real half-life decay looks like. This is
        on top of (not instead of) the one-pass-then-despawn movement —
        whichever happens first (crossing off-screen, or half-life
        expiring) triggers the swap."""
        half_life_min = self.cfg.get("item_half_life_minutes", 0) or 0
        if half_life_min > 0:
            rate = math.log(2) / (half_life_min * 60.0)
            item._lifetime = random.expovariate(rate)
            item._age = 0.0
        else:
            item._lifetime = None
            item._age = 0.0

    def _apply_transparency(self, item, layer):
        """Randomly makes some items more transparent than others, and —
        per explicit visual preference, not physics — draws more-
        transparent items ON TOP of more-opaque ones (higher zValue), so
        when two overlap you can still see both instead of the opaque one
        fully covering the transparent one. No collision detection here,
        purely a draw-order choice."""
        variation = (self.cfg.get("transparency_variation", 0) or 0) / 100.0
        base_opacity = layer["opacity"]
        if variation > 0:
            reduction = random.uniform(0, variation)
            opacity = max(0.1, base_opacity * (1 - reduction))
        else:
            opacity = base_opacity
        item.set_base_opacity(opacity)
        # More transparent (lower opacity) -> larger (1 - opacity) -> higher
        # zValue -> drawn later/on top. The layer's own z is kept as a
        # minor tiebreak among items of similar opacity.
        item.setZValue(layer["z"] + (1.0 - opacity) * 10.0)

    def _capped_extensions(self):
        """File types that have reached their on-screen limit."""
        capped = set()
        for extensions, key in ((VIDEO_EXTS, "max_videos"), ({".gif"}, "max_gifs")):
            limit = self.cfg.get(key, 0) or 0
            if limit > 0 and sum(1 for p in self._active_paths
                                 if p.suffix.lower() in extensions) >= limit:
                capped |= extensions
        return capped

    def _pick_unique_path(self, pool):
        """Pick a file not currently in use by any on-screen item, so no
        two items ever show the same file at once. Falls back to a
        duplicate only if the pool is smaller than the number of items
        wanted (not enough unique files to go around)."""
        capped = self._capped_extensions()
        if capped:
            pool = [p for p in pool if p.suffix.lower() not in capped]
        if not pool:
            return None
        available = [p for p in pool if p not in self._active_paths]
        path = random.choice(available) if available else random.choice(pool)
        self._active_paths.add(path)
        return path

    def _make_layer(self):
        base_layer = random.choice(LAYERS)
        layer = dict(base_layer)
        layer["max_dim"] = max(20, int(base_layer["max_dim"] * self.cfg.get("scale_multiplier", 1.0)))
        motion = self.cfg.get("motion_style", "drift")
        if motion == "mixed":
            motion = random.choice(("drift", "bounce", "fade", "float"))
        # Something that stays on screen looks frantic at crossing speed.
        pace = {"fade": 0.2, "float": 0.8, "bounce": 1.0}.get(motion, 1.0)
        layer["speed"] = base_layer["speed"] * self.cfg.get("speed_multiplier", 1.0) * pace
        layer["motion"] = motion
        layer["area"] = self.motion_area
        layer["display"] = self.cfg.get("item_display_seconds", 20.0)
        layer["fade"] = self.cfg.get("item_fade_seconds", 2.0)
        layer["frame"] = {
            "style": self.cfg.get("frame_style", "none"),
            "color": self.cfg.get("frame_color", "#ffffff"),
            "thickness": self.cfg.get("frame_thickness", 100),
            "caption": self.cfg.get("photo_caption", "none"),
            "tilt": self.cfg.get("photo_tilt", 0),
            "shadow": bool(self.cfg.get("photo_shadow", False)),
            "radius": self.cfg.get("corner_radius", 0),
        }
        return layer

    def _request_item(self, path, layer=None):
        """Start bringing `path` on screen. Still images get decoded on the
        worker pool and join the scene when ready; see _collect_decoded."""
        layer = layer or self._make_layer()
        radius = self.cfg.get("corner_radius", 0)
        suffix = path.suffix.lower()
        if suffix in VIDEO_EXTS or suffix == ".gif":
            try:
                if suffix == ".gif":
                    item = FloatingGifItem(path, layer, self.sceneRect(), radius)
                else:
                    item = FloatingVideoItem(path, layer, self.sceneRect(), radius, self.cfg)
            except Exception as e:
                print(f"[media] '{path.name}' failed to load: {e}")
                failed = concurrent.futures.Future()
                failed.set_result(QImage())
                self._pending.append((failed, path, layer))  # replaced by something else on a later frame
                return
            self._add_to_scene(item, layer)
        else:
            future = _media_pool.submit(decode_floating_image, path, layer["max_dim"], radius,
                                        layer["frame"])
            self._pending.append((future, path, layer))

    def _add_to_scene(self, item, layer):
        self._assign_lifetime(item)
        self._apply_transparency(item, layer)
        placed_rects = [it.sceneBoundingRect() for it in self.items_list]
        # Basic spacing: retry a few spots along the edge if this one's too
        # close to something already on screen.
        for _ in range(25):
            rect = item.sceneBoundingRect()
            if not any(rect.intersects(_inflated(r, SPACING_MARGIN)) for r in placed_rects):
                break
            item._spawn_off_screen(self.sceneRect(), layer["speed"])
        self.addItem(item)
        self.items_list.append(item)
        if self.paused:
            item.set_paused(True)

    def _collect_decoded(self, limit=2):
        """Move finished decodes into the scene. Capped per frame, since
        uploading a batch of pixmaps at startup would otherwise cause a hitch
        of its own."""
        jobs, self._pending = self._pending, []
        for job in jobs:
            future, path, layer = job
            if limit <= 0 or not future.done():
                self._pending.append(job)
                continue
            limit -= 1
            try:
                image = future.result()
            except Exception as e:
                print(f"[media] '{path.name}' failed to decode: {e}")
                image = QImage()
            self._pending_done(path, layer, image)

    def _pending_done(self, path, layer, image):
        if not image.isNull():
            self._add_to_scene(
                FloatingImageItem(path, layer, self.sceneRect(),
                                  self.cfg.get("corner_radius", 0), image),
                layer)
            return
        # Unreadable file: stop offering it, and bring on something else.
        print(f"[media] '{path.name}' could not be read, skipping it.")
        self._active_paths.discard(path)
        self._candidate_media = [p for p in self._candidate_media if p != path]
        self.static_pool = [p for p in self.static_pool if p != path]
        next_path = self._pick_unique_path(self._candidate_media)
        if next_path is not None:
            self._request_item(next_path)

    def _clear_items(self):
        for future, _path, _layer in self._pending:
            future.cancel()
        self._pending = []
        for item in self.items_list:
            item.close()
            self.removeItem(item)
        self.items_list = []
        self._active_paths = set()

    def populate(self, rescan=False):
        """Rebuild what's on screen. The folder scan runs on a worker, since
        subfolders of a big drive can take a while, and is reused until the
        folders change: changing a slider shouldn't reread 8,000 photos."""
        self._clear_items()
        key = self.cfg.get("folder", "")
        if not rescan and key == self._scanned_key:
            self._show_media(self._media_files)
            return
        if not rescan and key == self._scan_key and self._scan_future is not None:
            return  # that scan is still running: it will land in _collect_scan
        self._scan_cancel.set()
        self._scan_cancel = threading.Event()
        self._scan_key = key
        self._scan_future = _media_pool.submit(scan_media, parse_folders(key), self._scan_cancel)

    def _collect_scan(self):
        if self._scan_future is None or not self._scan_future.done():
            return
        future, self._scan_future = self._scan_future, None
        try:
            self._media_files = future.result()
        except Exception as e:
            print(f"[media] Folder scan failed: {e}")
            self._media_files = []
        self._scanned_key = self._scan_key
        self._show_media(self._media_files)

    def media_summary(self):
        """For Settings: what the folders hold, or None while still looking."""
        if self._scan_future is not None:
            return None
        videos = sum(1 for p in self._media_files if p.suffix.lower() in VIDEO_EXTS)
        return len(self._media_files) - videos, videos

    def _show_media(self, files):
        videos = [p for p in files if p.suffix.lower() in VIDEO_EXTS]
        gifs = [p for p in files if p.suffix.lower() == ".gif"]
        static_images = [p for p in files if p.suffix.lower() in IMAGE_EXTS and p.suffix.lower() != ".gif"]
        all_images = static_images + gifs  # what "enable_images" controls
        self.static_pool = all_images  # used as an emergency fallback if a video fails, regardless of the toggle below

        enable_images = self.cfg.get("enable_images", True)
        enable_videos = self.governor.videos_allowed()
        enable_background = self.governor.background_allowed() and not self.space_allowed()

        # Background backdrop can only use still images: not video files, and
        # a GIF would only show its first frame.
        self.background.set_enabled(enable_background)
        if enable_background:
            self.background.set_images(static_images or gifs)

        candidate_media = []
        if enable_images:
            candidate_media += all_images
        if enable_videos:
            candidate_media += videos
        self._candidate_media = candidate_media  # cached for half-life/despawn refreshes

        if not candidate_media:
            print("[media] No supported files found in the chosen folders: nothing to float.")
            return

        # Many very large items would fill the memory, and a shared preset can ask for that.
        largest = max(layer["max_dim"] for layer in LAYERS) * self.cfg.get("scale_multiplier", 1.0)
        affordable = int(self.MAX_ITEM_BYTES / max(1.0, largest * largest * 4))
        count = max(1, min(self.governor.effective_item_count(), affordable))
        if len(candidate_media) < count:
            print(f"[media] Only {len(candidate_media)} unique file(s) available "
                  f"for {count} requested items — duplicates will appear on "
                  f"screen since there aren't enough unique files to avoid it.")

        chosen_paths = []
        # Guarantee at least one video on screen if videos are enabled and available.
        if enable_videos and videos:
            v = self._pick_unique_path(videos)
            if v is not None:
                chosen_paths.append(v)
        while len(chosen_paths) < count:
            p = self._pick_unique_path(candidate_media)
            if p is None:
                break
            chosen_paths.append(p)

        for path in chosen_paths:
            self._request_item(path)

    def _refresh_item(self, old_item, pool=None):
        """An item finished its one-way pass (or its half-life expired, or a
        video failed) — swap it for a fresh one spawning off-screen, without
        touching any other items. Items rotate individually and asynchronously."""
        self._active_paths.discard(old_item.path)
        old_item.close()
        self.removeItem(old_item)
        try:
            self.items_list.remove(old_item)
        except ValueError:
            pass

        path = self._pick_unique_path(self._candidate_media if pool is None else pool)
        if path is not None:
            self._request_item(path)

    def _step_audio(self, dt):
        if not self.governor.audio_visualizer_allowed():
            if self.audio_item.isVisible():
                self.audio_visualizer.stop()
                self.audio_item.setVisible(False)
            return
        self.audio_visualizer.start()
        self.audio_item.setVisible(True)
        self._audio_since_drawn += dt
        if self._audio_since_drawn < 1.0 / max(1, self.cfg.get("audio_visualizer_fps", 30) or 30):
            return
        elapsed, self._audio_since_drawn = self._audio_since_drawn, 0.0
        try:
            self.audio_item.redraw(elapsed)
        except Exception as e:
            print(f"[audio] redraw error: {e}")

    def tick(self, dt):
        self._collect_scan()
        self._collect_decoded()

        space = self.space_allowed()
        try:
            self.space.set_active(space, self.governor.battery_active)
            if space:
                self.space.step(dt)
        except Exception as e:
            print(f"[space] step error: {e}")
        if self.governor.background_allowed() and not space:
            try:
                self.background.step(dt)
            except Exception as e:
                print(f"[background] step error: {e}")

        self._step_audio(dt)

        half_life_min = self.cfg.get("item_half_life_minutes", 0) or 0
        use_half_life = half_life_min > 0
        scene_rect = self.sceneRect()

        for item in list(self.items_list):
            try:
                item.step(dt, scene_rect)
                if item.failed:
                    self._refresh_item(item, pool=self.static_pool)
                    continue
                if item.exited:
                    self._refresh_item(item)
                    continue
                if use_half_life and item._lifetime is not None:
                    item._age += dt
                    if item._age >= item._lifetime:
                        item._lifetime = None
                        item.begin_leaving()  # replaced once it has faded out
            except Exception as e:
                print(f"[item] '{item.path}' step error, removing it: {e}")
                try:
                    self._active_paths.discard(item.path)
                    item.close()
                    self.removeItem(item)
                    self.items_list.remove(item)
                except Exception:
                    pass

    def shutdown(self):
        self._scan_cancel.set()
        self._clear_items()
        self.space.shutdown()
        self.audio_visualizer.stop()
        _media_pool.shutdown(wait=False, cancel_futures=True)


class WallpaperView(QGraphicsView):
    def __init__(self, scene, rect: QRectF):
        super().__init__(scene)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setFrameShape(QFrame.NoFrame)
        self.setBackgroundBrush(QBrush(QColor(0, 0, 0)))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        # Nothing here is ever clicked, and pixmaps are drawn 1:1 on whole
        # pixels with corners already baked in, so no render hints are needed:
        # every item is a plain copy.
        self.setInteractive(False)
        self.setOptimizationFlags(QGraphicsView.DontSavePainterState
                                  | QGraphicsView.DontAdjustForAntialiasing)
        self.setGeometry(int(rect.left()), int(rect.top()), int(rect.width()), int(rect.height()))


# --------------------------------------------------------------------------
# Start with Windows. The registry entry is the one source of truth, so this
# isn't a config.txt key, and nothing touches it unless the user flips the switch.
# --------------------------------------------------------------------------
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "FloatingMediaWallpaper"  # the old name, so the switch still finds an existing entry


def _startup_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pythonw if pythonw.exists() else sys.executable}" "{Path(__file__).resolve()}"'


def start_with_windows_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, _RUN_VALUE)
        return True
    except OSError:
        return False


def set_start_with_windows(enabled):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, _startup_command())
            elif start_with_windows_enabled():
                winreg.DeleteValue(key, _RUN_VALUE)
    except OSError as e:
        print(f"[settings] Could not change Start with Windows: {e}")


# --------------------------------------------------------------------------
# Settings window — a normal top-level window opened by clicking the tray icon,
# NOT embedded in the tray's popup menu itself. (Embedding QSlider widgets
# directly inside the tray's QMenu via QWidgetAction previously
# destabilized the wallpaper window — a separate window doesn't have that
# problem, since it's just an ordinary window like any other app's.)
#
# File and folder names only ever reach a QLabel with PlainText set, so a
# name containing markup can't be rendered as rich text.
# --------------------------------------------------------------------------
ACCENT = "#4f9dff"
SETTINGS_STYLE = """
QWidget { background: #17191d; color: #e6e8eb; font-family: 'Segoe UI'; font-size: 13px; }
QLabel { background: transparent; }
QLabel#pageTitle { font-size: 22px; font-weight: 600; }
QLabel#pageIntro, QLabel#hint { color: #8d939c; }
QLabel#hint { font-size: 12px; }
QLabel#sectionTitle { font-size: 12px; font-weight: 600; color: #8d939c; margin-top: 12px; }
QLabel#warning { color: #ffb454; }
QFrame#sidebar { background: #101114; }
QLabel#appTitle { font-size: 14px; font-weight: 600; background: transparent; }
QListWidget#nav { background: transparent; border: none; outline: 0; font-size: 14px; }
QListWidget#nav::item { padding: 10px 14px; border-radius: 6px; margin: 1px 8px; color: #b6bbc3; }
QListWidget#nav::item:hover { background: #1e2126; }
QListWidget#nav::item:selected { background: #24303f; color: #ffffff; }
QListWidget#favourites { background: transparent; border: none; outline: 0; font-size: 14px; }
QListWidget#favourites::item { padding: 8px 8px; border-radius: 8px; margin: 2px 8px; color: #dce8f8;
  background: #1b2a3d; border: 1px solid #2f4967; }
QListWidget#favourites::item:hover { background: #21344c; }
QListWidget#favourites::item:selected { background: #2d4d76; border-color: %(accent)s; color: #ffffff; }
QPushButton#quiet { background: transparent; border: 1px dashed #3d4450; color: #b6bbc3; }
QPushButton#quiet:hover { border-color: %(accent)s; color: #ffffff; }
QLineEdit { background: #2a2e35; border: 1px solid #383d46; border-radius: 6px; padding: 6px 10px; }
QLineEdit:focus { border-color: %(accent)s; }
QFrame#card, QPushButton#presetCard { background: #1f2227; border: 1px solid #2b2f36; border-radius: 8px; }
QLabel#presetName { font-size: 14px; font-weight: 600; }
QPushButton#presetCard:hover { background: #262a31; border-color: %(accent)s; }
QPushButton { background: #2a2e35; border: 1px solid #383d46; border-radius: 6px; padding: 6px 14px; }
QPushButton:hover { background: #333842; }
QPushButton:pressed { background: #24272d; }
QPushButton#primary { background: %(accent)s; border-color: %(accent)s; color: #0e1116; font-weight: 600; }
QPushButton#primary:hover { background: #6cafff; }
QComboBox { background: #2a2e35; border: 1px solid #383d46; border-radius: 6px; padding: 5px 10px; }
QComboBox:hover { border-color: %(accent)s; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #2a2e35; selection-background-color: #24303f; outline: 0; border: 1px solid #383d46; }
QCheckBox { background: transparent; spacing: 8px; }
QCheckBox::indicator { width: 18px; height: 18px; border-radius: 4px; border: 1px solid #4a505a; background: #24272d; }
QCheckBox::indicator:hover { border-color: %(accent)s; }
QCheckBox::indicator:checked { background: %(accent)s; border-color: %(accent)s; }
QSlider { background: transparent; }
QSlider::groove:horizontal { height: 4px; background: #383d46; border-radius: 2px; }
QSlider::sub-page:horizontal { background: %(accent)s; border-radius: 2px; }
QSlider::handle:horizontal { background: #f2f4f7; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QSlider:disabled, QLabel:disabled { color: #555; }
QListWidget#folders { background: #1f2227; border: 1px solid #2b2f36; border-radius: 8px; outline: 0; }
QListWidget#folders::item { border-bottom: 1px solid #2b2f36; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #383d46; border-radius: 5px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
""" % {"accent": ACCENT}

MOTION_CHOICES = [("drift", "Drift across the screen"), ("bounce", "Bounce off the edges"),
                  ("fade", "Appear and fade away"), ("float", "Float with a gentle wander"),
                  ("fall", "Fall like snow"), ("rise", "Rise like bubbles"),
                  ("mixed", "Mix of everything")]
FRAME_CHOICES = [("none", "No frame"), ("border", "Thin border"), ("mat", "Gallery mat"),
                 ("polaroid", "Polaroid"), ("film", "Film strip"), ("wood", "Wooden frame"),
                 ("gold", "Gold frame"), ("tape", "Scrapbook tape")]
CAPTION_CHOICES = [("none", "No caption"), ("date", "Date"), ("filename", "File name"),
                   ("folder", "Folder name")]
BG_MODE_CHOICES = [("scroll", "Endless scroll"), ("slideshow", "Still images on a timer"),
                   ("space", "Space telescopes")]
SPACE_MOTION_CHOICES = [("wander", "Zoom and float"), ("still", "Still images (least power)")]
SPACE_BATTERY_CHOICES = [("still", "Still images, no downloads"), ("same", "No change"),
                         ("off", "Turn the background off")]
CORNER_CHOICES = [("bottom_right", "Bottom right"), ("bottom_left", "Bottom left"),
                  ("top_right", "Top right"), ("top_left", "Top left")]
TRANSITION_CHOICES = [("fade", "Crossfade"), ("slide_left", "Slide left"), ("slide_right", "Slide right"),
                      ("slide_up", "Slide up"), ("slide_down", "Slide down"), ("zoom", "Zoom in"),
                      ("cut", "Instant cut"), ("random", "Random")]
FIT_CHOICES = [("fill", "Fill the screen (crops)"), ("fit", "Show the whole photo")]
ORDER_CHOICES = [("shuffle", "Shuffle"), ("name", "By file name")]
VIZ_STYLE_CHOICES = [("bars", "Bars"), ("mirror", "Mirrored bars"), ("wave", "Wave"),
                     ("circle", "Circle"), ("ring", "Ring")]
VIZ_COLOR_CHOICES = [("solid", "One colour"), ("gradient", "Two-colour gradient"), ("rainbow", "Rainbow")]


class _IgnoreWheelUnlessFocused(QObject):
    """Scrolling a settings page shouldn't change whichever slider or dropdown
    happens to pass under the cursor."""

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Wheel and not watched.hasFocus():
            event.ignore()
            return True
        return False


class PositionPad(QWidget):
    """A small picture of the screen. Drag the dot to place the visualizer."""
    moved = pyqtSignal(int, int)
    released = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setFixedSize(288, 162)
        self.setCursor(Qt.PointingHandCursor)
        self.x_percent, self.y_percent = 50, 100
        self.item_fraction = (0.3, 0.1)

    def set_position(self, x_percent, y_percent, item_fraction):
        self.x_percent, self.y_percent, self.item_fraction = x_percent, y_percent, item_fraction
        self.update()

    def _free_area(self):
        return QRectF(0, 0, self.width(), self.height() - 10)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor("#383d46"))
        p.setBrush(QColor("#1f2227"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#383d46"))  # the taskbar
        p.drawRect(QRectF(1, self.height() - 10, self.width() - 2, 9))
        area = self._free_area()
        w, h = area.width() * self.item_fraction[0], area.height() * self.item_fraction[1]
        x = (area.width() - w) * self.x_percent / 100
        y = (area.height() - h) * self.y_percent / 100
        p.setBrush(QColor(79, 157, 255, 140))
        p.setPen(QPen(QColor(ACCENT), 1.5))
        p.drawRoundedRect(QRectF(x, y, w, h), 3, 3)

    def _set_from(self, pos):
        area = self._free_area()
        w, h = area.width() * self.item_fraction[0], area.height() * self.item_fraction[1]
        free_x, free_y = max(1.0, area.width() - w), max(1.0, area.height() - h)
        self.x_percent = round(min(100, max(0, (pos.x() - w / 2) / free_x * 100)))
        self.y_percent = round(min(100, max(0, (pos.y() - h / 2) / free_y * 100)))
        self.update()
        self.moved.emit(self.x_percent, self.y_percent)

    def mousePressEvent(self, event):
        self._set_from(event.pos())

    def mouseMoveEvent(self, event):
        self._set_from(event.pos())

    def mouseReleaseEvent(self, _event):
        self.released.emit()


def _sample_photo(width, height):
    """A made-up sunset for the frame preview, so it works before any folder is set."""
    image = QImage(width, height, QImage.Format_RGB32)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    sky = QLinearGradient(0, 0, 0, height)
    sky.setColorAt(0, QColor("#3a6ff0"))
    sky.setColorAt(0.65, QColor("#ff9a5a"))
    sky.setColorAt(1, QColor("#ffd27a"))
    p.fillRect(image.rect(), QBrush(sky))
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#ffe9a0"))
    p.drawEllipse(QPointF(width * 0.68, height * 0.55), height * 0.14, height * 0.14)
    hills = QPainterPath(QPointF(0, height))
    hills.lineTo(0, height * 0.72)
    hills.quadTo(width * 0.3, height * 0.5, width * 0.55, height * 0.78)
    hills.quadTo(width * 0.8, height * 0.62, width, height * 0.76)
    hills.lineTo(width, height)
    hills.closeSubpath()
    p.setBrush(QColor("#2b3a67"))
    p.drawPath(hills)
    p.end()
    return image


def tab_icon(kind, filled):
    """A ringed planet for Space, and a bookmark for presets: filled in for the one in use."""
    pixmap = QPixmap(36, 36)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(ACCENT), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(QColor(ACCENT) if filled else Qt.NoBrush)
    if kind == "space":
        p.drawEllipse(QPointF(18, 18), 8, 8)
        p.setBrush(Qt.NoBrush)
        p.translate(18, 18)
        p.rotate(-24)
        p.drawEllipse(QPointF(0, 0), 16, 5)
    else:
        p.drawPolygon(QPolygonF([QPointF(*xy) for xy in ((10, 5), (26, 5), (26, 31), (18, 24), (10, 31))]))
    p.end()
    icon = QIcon()
    for mode in (QIcon.Normal, QIcon.Selected):  # or Qt tints it when selected
        icon.addPixmap(pixmap, mode)
    return icon


class SettingsWindow(QWidget):
    PAGES = ("Looks", "Media", "Floating", "Frames", "Background", "Space", "Visualizer", "Performance",
             "General")

    def __init__(self, cfg, apply_cb, status_cb, actions):
        super().__init__()
        self.cfg = cfg
        self.apply_cb = apply_cb  # called after any change that should take effect live
        self.status_cb = status_cb  # returns a short description of the attach state
        self.actions = actions  # reload, retry_attach, rescan, media_summary, toggle_pause, is_paused
        self.presets = load_presets()
        # Pages come and go with presets, so controls are remembered by page.
        self._building = None  # the page being built
        self._store = cfg  # what its controls show: cfg, or a preset's values
        self._syncers = []  # (page, keys, function): puts one control back in line with those settings
        self._conditional = []  # (page, row, predicate): rows that only apply sometimes
        self._page_widgets = {}
        self._preset_headers = {}  # page: function that updates its buttons
        self._space_status_labels = []
        self._syncing = False
        self._wheel_guard = _IgnoreWheelUnlessFocused(self)

        self.setWindowTitle(f"{APP_NAME} Settings")
        self.setWindowIcon(build_tray_icon())
        self.setWindowFlags(Qt.Window)
        self.setStyleSheet(SETTINGS_STYLE)
        self.resize(940, 660)
        self.setMinimumSize(760, 480)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(190)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 16, 0, 12)
        title = QLabel("  Zero-G\n  Wallpaper")
        title.setObjectName("appTitle")
        side.addWidget(title)
        side.addSpacing(10)
        self.favourites, self.nav = QListWidget(), QListWidget()
        for tabs, name in ((self.favourites, "favourites"), (self.nav, "nav")):
            tabs.setObjectName(name)
            tabs.setSelectionMode(QAbstractItemView.SingleSelection)
            tabs.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            tabs.setTextElideMode(Qt.ElideRight)
        self.favourites.setIconSize(QSize(18, 18))
        side.addWidget(self.favourites)
        save_row = QHBoxLayout()
        save_row.setContentsMargins(12, 2, 12, 6)
        save_look = QPushButton("+  Save current look")
        save_look.setObjectName("quiet")
        save_look.clicked.connect(self._save_new_preset)
        save_row.addWidget(save_look)
        side.addLayout(save_row)
        side.addWidget(self.nav, 1)
        self.pause_button = QPushButton()
        self.pause_button.clicked.connect(self._toggle_pause)
        pause_row = QHBoxLayout()
        pause_row.setContentsMargins(12, 0, 12, 0)
        pause_row.addWidget(self.pause_button)
        side.addLayout(pause_row)
        root.addWidget(sidebar)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        builders = {"Looks": self._build_looks, "Media": self._build_media, "Floating": self._build_floating,
                    "Frames": self._build_frames, "Background": self._build_background, "Space": self._build_space,
                    "Visualizer": self._build_visualizer, "Performance": self._build_performance,
                    "General": self._build_general}
        for name in self.PAGES:
            self._building = name
            builders[name]()
            if name != "Space":  # it has a place of its own, at the top
                self._add_tab(self.nav, name, name)
        for preset in self.presets:
            self._build_preset(preset)
        self._fill_favourites()
        for tabs in (self.favourites, self.nav):
            tabs.currentItemChanged.connect(self._tab_changed)
        self.show_page("Looks")

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._refresh_previews)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self.refresh_status)

        self.refresh_from_cfg()

    # ---- page and row building
    def _page(self, title, intro):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        scroll.setWidget(body)
        page = QVBoxLayout(body)
        page.setContentsMargins(28, 22, 28, 22)
        page.setSpacing(8)
        heading = QLabel(title)
        heading.setObjectName("pageTitle")
        heading.setTextFormat(Qt.PlainText)  # may be a preset name from a shared file
        page.addWidget(heading)
        text = QLabel(intro)
        text.setObjectName("pageIntro")
        text.setWordWrap(True)
        page.addWidget(text)
        page.addSpacing(6)
        self.stack.addWidget(scroll)
        self._page_widgets[self._building] = scroll
        return page

    def _section(self, page, title, show_if=None):
        label = QLabel(title.upper())
        label.setObjectName("sectionTitle")
        page.addWidget(label)
        if show_if:
            self._conditional.append((self._building, label, show_if))

    def _row(self, page, label, control, hint=None, show_if=None):
        row = QWidget()
        outer = QVBoxLayout(row)
        outer.setContentsMargins(0, 2, 0, 2)
        outer.setSpacing(2)
        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        caption = QLabel(label)
        caption.setFixedWidth(200)
        line.addWidget(caption)
        line.addWidget(control, 1)
        outer.addLayout(line)
        if hint:
            note = QLabel(hint)
            note.setObjectName("hint")
            note.setWordWrap(True)
            note.setContentsMargins(200, 0, 0, 0)
            outer.addWidget(note)
        page.addWidget(row)
        if show_if:
            self._conditional.append((self._building, row, show_if))
        return row

    def _hint(self, page, text):
        note = QLabel(text)
        note.setObjectName("hint")
        note.setWordWrap(True)
        page.addWidget(note)
        return note

    def _on_sync(self, function, *keys):
        self._syncers.append((self._building, keys, function))

    def _guard_wheel(self, widget):
        widget.setFocusPolicy(Qt.StrongFocus)
        widget.installEventFilter(self._wheel_guard)

    def _slider(self, page, label, key, low, high, suffix="", factor=1, hint=None, show_if=None,
                as_float=False):
        """factor: slider steps per config unit, for values like 1.5."""
        store = self._store
        holder = QWidget()
        line = QHBoxLayout(holder)
        line.setContentsMargins(0, 0, 0, 0)
        slider = QSlider(Qt.Horizontal)
        slider.setRange(low, high)
        self._guard_wheel(slider)
        value_label = QLabel()
        value_label.setFixedWidth(62)
        value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        line.addWidget(slider, 1)
        line.addWidget(value_label)

        def text_for(v):
            shown = v / factor
            return f"{shown:g}{suffix}"

        def to_cfg(v):
            value = v / factor
            return float(value) if as_float or factor != 1 else int(value)

        def apply_value():
            self._set(key, to_cfg(slider.value()), store)

        # Track clicks and arrow keys change the value without a "release", so
        # those apply after a short pause. A drag applies only when let go.
        settle = QTimer(slider)
        settle.setSingleShot(True)
        settle.setInterval(250)
        settle.timeout.connect(apply_value)

        def on_change(v):
            value_label.setText(text_for(v))
            if not slider.isSliderDown() and not self._syncing:
                settle.start()

        slider.valueChanged.connect(on_change)
        slider.sliderReleased.connect(apply_value)

        def sync():
            slider.setValue(round(float(store.get(key, DEFAULT_CONFIG[key])) * factor))
            value_label.setText(text_for(slider.value()))

        self._on_sync(sync, key)
        self._row(page, label, holder, hint, show_if)
        return slider

    def _check(self, page, label, key, hint=None, show_if=None, on_value=True, off_value=False):
        store = self._store
        box = QCheckBox(label)
        box.toggled.connect(lambda v: self._set(key, on_value if v else off_value, store))
        self._on_sync(lambda: box.setChecked(store.get(key) == on_value), key)
        row = QWidget()
        outer = QVBoxLayout(row)
        outer.setContentsMargins(0, 3, 0, 3)
        outer.setSpacing(2)
        outer.addWidget(box)
        if hint:
            note = QLabel(hint)
            note.setObjectName("hint")
            note.setWordWrap(True)
            note.setContentsMargins(26, 0, 0, 0)
            outer.addWidget(note)
        page.addWidget(row)
        if show_if:
            self._conditional.append((self._building, row, show_if))
        return box

    def _combo(self, page, label, key, choices, hint=None, show_if=None):
        store = self._store
        combo = QComboBox()
        self._guard_wheel(combo)
        for value, text in choices:
            combo.addItem(text, value)
        combo.currentIndexChanged.connect(lambda _i: self._set(key, combo.currentData(), store))

        def sync():
            index = combo.findData(store.get(key))
            combo.setCurrentIndex(max(0, index))

        self._on_sync(sync, key)
        self._row(page, label, combo, hint, show_if)
        return combo

    def _color(self, page, label, key, show_if=None):
        store = self._store
        button = QPushButton()
        button.setFixedHeight(30)

        def sync():
            value = store.get(key, DEFAULT_CONFIG[key])
            text = "#111111" if QColor(value).lightness() > 130 else "#ffffff"
            button.setText(value.upper())
            button.setStyleSheet(f"background: {value}; color: {text}; border: 1px solid #383d46;")

        def pick():
            colour = QColorDialog.getColor(QColor(store.get(key)), self, label)
            if colour.isValid():
                self._set(key, colour.name(), store)

        button.clicked.connect(pick)
        self._on_sync(sync, key)
        self._row(page, label, button, None, show_if)
        return button

    # ---- pages
    def _build_looks(self):
        page = self._page("Looks", "Start from a look, then fine-tune it on the other pages. "
                                   "Looks don't change your folders or performance limits. "
                                   "Save one you like, and it gets a tab of its own on the left.")
        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (name, (description, _values)) in enumerate(PRESETS.items()):
            card = QPushButton()
            card.setObjectName("presetCard")
            card.setMinimumHeight(70)
            lines = QVBoxLayout(card)
            lines.setContentsMargins(14, 10, 14, 10)
            lines.setSpacing(2)
            for text, object_name in ((name, "presetName"), (description, "hint")):
                line = QLabel(text)
                line.setObjectName(object_name)
                line.setWordWrap(True)
                line.setAttribute(Qt.WA_TransparentForMouseEvents)
                lines.addWidget(line)
            card.clicked.connect(lambda _checked=False, n=name: self._apply_preset(n))
            grid.addWidget(card, i // 2, i % 2)
        page.addLayout(grid)
        self._section(page, "What's on your desktop")
        self._check(page, "Floating photos and GIFs", "enable_images")
        self._check(page, "Background images", "enable_background")
        self._check(page, "Floating videos (silent)", "enable_videos")
        self._check(page, "Audio visualizer", "enable_audio_visualizer")
        page.addStretch(1)

    def _build_media(self):
        page = self._page("Media", "Choose where your images come from: your own folders, and space telescopes.")
        self._section(page, "Your folders")
        self.no_folder_label = QLabel("Add a folder to get started.")
        self.no_folder_label.setObjectName("warning")
        page.addWidget(self.no_folder_label)
        self.folder_list = QListWidget()
        self.folder_list.setObjectName("folders")
        self.folder_list.setSelectionMode(QAbstractItemView.NoSelection)
        self.folder_list.setMinimumHeight(190)
        self.folder_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page.addWidget(self.folder_list)
        buttons = QHBoxLayout()
        add = QPushButton("Add folder...")
        add.setObjectName("primary")
        add.clicked.connect(self._add_folder)
        rescan = QPushButton("Look for new files")
        rescan.clicked.connect(self._rescan)
        buttons.addWidget(add)
        buttons.addWidget(rescan)
        buttons.addStretch(1)
        page.addLayout(buttons)
        self.media_summary_label = QLabel()
        self.media_summary_label.setObjectName("hint")
        page.addWidget(self.media_summary_label)
        self._on_sync(self._rebuild_folder_rows)
        self._section(page, "New folders")
        self._check(page, "Include subfolders when I add a folder", "include_subfolders_default")
        self._section(page, "Space telescopes")
        self._space_switch(page)
        self._telescope_checks(page, show_if=self._space_on)
        self._space_buttons(page)
        page.addStretch(1)

    def _rebuild_folder_rows(self):
        self.folder_list.clear()
        entries = parse_folders(self.cfg.get("folder", ""))
        self.no_folder_label.setVisible(not entries)
        for index, (path, recursive) in enumerate(entries):
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(12, 8, 8, 8)
            shown = QFontMetrics(self.font()).elidedText(path, Qt.ElideMiddle, 380)
            name = QLabel(shown if os.path.isdir(path) else f"{shown}   (not found)")
            name.setTextFormat(Qt.PlainText)
            name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            name.setToolTip(path)
            name.setToolTipDuration(10000)
            if not os.path.isdir(path):
                name.setObjectName("warning")
            line.addWidget(name, 1)
            subfolders = QCheckBox("Include subfolders")
            subfolders.setChecked(recursive)
            subfolders.toggled.connect(lambda v, i=index: self._set_folder_recursive(i, v))
            line.addWidget(subfolders)
            remove = QPushButton("Remove")
            remove.clicked.connect(lambda _checked=False, i=index: self._remove_folder(i))
            line.addWidget(remove)
            item = QListWidgetItem()
            item.setSizeHint(row.sizeHint() + QSize(0, 4))
            self.folder_list.addItem(item)
            self.folder_list.setItemWidget(item, row)

    def _save_folders(self, entries):
        self._set("folder", format_folders(entries))
        # A checkbox can't be removed from inside its own signal.
        QTimer.singleShot(0, self._rebuild_folder_rows)

    def _add_folder(self):
        entries = parse_folders(self.cfg.get("folder", ""))
        start = entries[-1][0] if entries else ""
        folder = QFileDialog.getExistingDirectory(self, "Add a folder", start)
        if folder and folder not in [path for path, _ in entries]:
            entries.append((folder, bool(self.cfg.get("include_subfolders_default", True))))
            self._save_folders(entries)

    def _remove_folder(self, index):
        entries = parse_folders(self.cfg.get("folder", ""))
        if 0 <= index < len(entries):
            del entries[index]
            self._save_folders(entries)

    def _set_folder_recursive(self, index, recursive):
        entries = parse_folders(self.cfg.get("folder", ""))
        if 0 <= index < len(entries):
            entries[index] = (entries[index][0], recursive)
            self._set("folder", format_folders(entries))

    def _rescan(self):
        self.actions["rescan"]()
        self.refresh_status()

    def _build_floating(self):
        page = self._page("Floating", "How your photos, GIFs and videos move around the desktop.")
        on_screen = lambda: self.cfg.get("motion_style") in ("bounce", "fade", "mixed")
        self._combo(page, "Movement", "motion_style", MOTION_CHOICES)
        self._slider(page, "How many at once", "item_count", 1, 60)
        self._slider(page, "Size", "scale_multiplier", 50, 300, suffix="x", factor=100)
        self._slider(page, "Speed", "speed_multiplier", 5, 300, suffix="x", factor=100)
        self._section(page, "Coming and going")
        self._slider(page, "Time on screen", "item_display_seconds", 0, 300, suffix=" s", as_float=True,
                     hint="How long each one stays. 0 = keep it.", show_if=on_screen)
        self._slider(page, "Fade time", "item_fade_seconds", 0, 100, suffix=" s", factor=10,
                     hint="How long each one takes to fade in and out.")
        self._slider(page, "Random replacement", "item_half_life_minutes", 0, 60, suffix=" min", as_float=True,
                     hint="After about this long, half of the items have been swapped for new ones. 0 = off.")
        self._section(page, "Depth")
        self._slider(page, "Transparency variation", "transparency_variation", 0, 100, suffix="%",
                     hint="Makes some items see-through. These are drawn in front, so both still show.")
        page.addStretch(1)

    def _build_frames(self):
        page = self._page("Frames", "Dress up your photos. Frames are drawn once per photo, so they "
                                    "add no CPU cost while animating.")
        self.frame_preview = QLabel()
        self.frame_preview.setAlignment(Qt.AlignCenter)
        self.frame_preview.setMinimumHeight(250)
        self.frame_preview.setStyleSheet("background: #2b3038; border-radius: 8px;")
        page.addWidget(self.frame_preview)
        coloured = lambda: self.cfg.get("frame_style") in ("border", "mat", "polaroid", "tape")
        framed = lambda: self.cfg.get("frame_style") != "none"
        captioned = lambda: self.cfg.get("frame_style") in ("mat", "polaroid", "tape")
        rounded = lambda: self.cfg.get("frame_style") in ("none", "border")
        self._combo(page, "Frame", "frame_style", FRAME_CHOICES)
        self._color(page, "Frame colour", "frame_color", show_if=coloured)
        self._slider(page, "Frame thickness", "frame_thickness", 25, 300, suffix="%", show_if=framed)
        self._combo(page, "Caption", "photo_caption", CAPTION_CHOICES, show_if=captioned,
                    hint="Date comes from the file name when it holds one, like IMG_20240704, "
                         "otherwise from the file's own date.")
        self._slider(page, "Corner rounding", "corner_radius", 0, 100, suffix=" px", show_if=rounded)
        self._slider(page, "Random tilt", "photo_tilt", 0, 30, suffix="\N{DEGREE SIGN}",
                     hint="Still photos only: GIFs and videos stay straight.")
        self._check(page, "Soft drop shadow", "photo_shadow")
        page.addStretch(1)

    def _build_background(self):
        page = self._page("Background", "The full-screen image behind everything.")
        self._check(page, "Show background images", "enable_background")
        scroll = lambda: self.cfg.get("background_mode") == "scroll"
        slideshow = lambda: self.cfg.get("background_mode") == "slideshow"
        self._combo(page, "Style", "background_mode", BG_MODE_CHOICES)
        own_images = lambda: self.cfg.get("background_mode") != "space"
        self._space_controls(page)
        self._combo(page, "Fit", "background_fit", FIT_CHOICES, show_if=own_images)
        self._slider(page, "Blur", "background_blur", 0, 100, show_if=own_images,
                     hint="0 = sharp. With 'Show the whole photo', this only blurs the backdrop behind it. "
                          "Strong blur takes longer to prepare each image, but it's done in the background.")
        self._combo(page, "Order", "background_order", ORDER_CHOICES, show_if=own_images)
        self._section(page, "Scroll", show_if=scroll)
        self._slider(page, "Scroll speed", "background_scroll_speed", 0, 200, suffix=" px/s", as_float=True,
                     show_if=scroll)
        self._section(page, "Slideshow", show_if=slideshow)
        self._slider(page, "Change image every", "background_interval_seconds", 2, 600, suffix=" s", show_if=slideshow)
        self._combo(page, "Transition", "background_transition", TRANSITION_CHOICES, show_if=slideshow)
        self._slider(page, "Transition time", "background_transition_seconds", 0, 100, suffix=" s", factor=10,
                     show_if=slideshow)
        self._check(page, "Slow zoom on each image (Ken Burns)", "background_ken_burns", show_if=slideshow,
                    hint="Redraws the whole screen all the time, so it costs far more CPU than a still "
                         "slideshow. Background frame rate on the Performance page limits it.")
        page.addStretch(1)

    def _build_space(self):
        page = self._page("Space telescopes", "Pulls in the newest images as the observatories release them, then "
                                              "slowly zooms in and out on the detail. While this is on, the app "
                                              "connects to esawebb.org, esahubble.org, nasa.gov and, if you "
                                              "pick it, noirlab.edu.")
        self._space_switch(page)
        self._space_status(page)
        buttons = QHBoxLayout()
        for text, action in (("Next image", "space_next"), ("Check for new images", "space_check"),
                             ("Read about this image", "space_page")):
            button = QPushButton(text)
            button.clicked.connect(lambda _checked=False, a=action: (self.actions[a](), self.refresh_status()))
            buttons.addWidget(button)
        buttons.addStretch(1)
        page.addLayout(buttons)

        self._section(page, "Telescopes")
        self._telescope_checks(page)
        self._hint(page, "An image made by several space telescopes needs all of them switched on.")

        self._section(page, "Which images")
        recent_only = lambda: not self.cfg.get("space_show_older")
        self._check(page, "Show older images too", "space_show_older",
                    hint="On: new images first, then the whole archive. "
                         "Off: only recent ones, and older saved images are deleted.")
        self._slider(page, "Recent means the last", "space_recent_days", 7, 365, suffix=" days", show_if=recent_only,
                     hint="If nothing is that new, the latest five are shown.")
        self._slider(page, "Check for new ones every", "space_check_hours", 1, 72, suffix=" h")

        self._section(page, "Camera")
        wander = lambda: self.cfg.get("space_motion") == "wander"
        self._combo(page, "Motion", "space_motion", SPACE_MOTION_CHOICES)
        self._slider(page, "Change image every", "space_image_seconds", 20, 3600, suffix=" s")
        self._slider(page, "Camera speed", "space_speed", 25, 300, suffix="%", show_if=wander)
        self._slider(page, "Slow spin", "space_spin", 0, 120, suffix="\u00b0/min", show_if=wander,
                     hint="0 = none. Smaller images spin less, so their corners never show.")
        self._slider(page, "Float between zooms", "space_float_seconds", 3, 60, suffix=" s", as_float=True,
                     show_if=wander)
        self._slider(page, "Closest zoom", "space_closest_zoom", 25, 100, suffix="%", show_if=wander,
                     hint="100% is one image pixel on each physical pixel of your screen, so it's never "
                          "stretched. Just under that keeps stars steadier while it floats.")

        self._section(page, "Caption")
        self._check(page, "Show the image's name and date", "space_show_title",
                    hint="The credit always shows, because the observatories require it.")
        self._combo(page, "Position", "space_caption_position", CORNER_CHOICES)

        self._section(page, "Power and downloads")
        self._combo(page, "On battery", "space_battery", SPACE_BATTERY_CHOICES,
                    hint="Works with Battery saver on the Performance page.")
        self._check(page, "Only show saved images (never connect)", "space_saved_only")
        online = lambda: not self.cfg.get("space_saved_only")
        self._slider(page, "Older images per day", "space_daily_older", 0, 100, show_if=online,
                     hint="How many to download from the archive each day. Beyond that, saved ones are shown "
                          "again. New releases don't count.")
        self._slider(page, "Download per day", "space_daily_download_mb", 50, 5000, suffix=" MB",
                     hint="After that it shows saved images until tomorrow.")
        self._slider(page, "Space for saved images", "space_cache_mb", 100, 10000, suffix=" MB")
        self._slider(page, "Largest image", "space_max_megapixels", 20, 400, suffix=" MP",
                     hint="Larger ones are opened at half size, to save memory. Higher allows deeper zooms "
                          "into the giants, but each 100 MP needs about 300 MB for a moment.")
        self._hint(page, "The frame rate limit is on the Performance page.")
        page.addStretch(1)

    # ---- parts of the Space page that also show under Media, Background and presets
    def _space_switch(self, page):
        use = QCheckBox("Use space telescope images as my background")
        use.toggled.connect(self._set_space_mode)
        self._on_sync(lambda: use.setChecked(self._space_on()), "enable_background", "background_mode")
        page.addWidget(use)

    def _space_status(self, page, show_if=None):
        label = QLabel()
        label.setObjectName("hint")
        label.setTextFormat(Qt.PlainText)  # titles come from the internet
        label.setWordWrap(True)
        page.addWidget(label)
        self._space_status_labels.append(label)
        if show_if:
            self._conditional.append((self._building, label, show_if))

    def _telescope_checks(self, page, show_if=None):
        for label, key in (("James Webb", "space_webb"), ("Hubble", "space_hubble"),
                           ("Nancy Grace Roman", "space_roman"),
                           ("Euclid, Chandra, Spitzer and other space telescopes", "space_other"),
                           ("Telescopes on the ground (NOIRLab)", "space_ground")):
            self._check(page, label, key, show_if=show_if)

    def _space_camera(self, page, show_if):
        moving = lambda store=self._store: show_if() and store.get("space_motion") == "wander"
        self._slider(page, "Change image every", "space_image_seconds", 20, 3600, suffix=" s", show_if=show_if)
        self._combo(page, "Motion", "space_motion", SPACE_MOTION_CHOICES, show_if=show_if)
        self._slider(page, "Camera speed", "space_speed", 25, 300, suffix="%", show_if=moving)
        self._slider(page, "Slow spin", "space_spin", 0, 120, suffix="\u00b0/min", show_if=moving)

    def _space_buttons(self, page, show_if=None, next_image=False):
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 4, 0, 0)
        if next_image:
            button = QPushButton("Next image")
            button.clicked.connect(lambda: (self.actions["space_next"](), self.refresh_status()))
            line.addWidget(button)
        more = QPushButton("All space settings")
        more.clicked.connect(lambda: self.show_page("Space"))
        line.addWidget(more)
        line.addStretch(1)
        page.addWidget(row)
        if show_if:
            self._conditional.append((self._building, row, show_if))

    def _space_controls(self, page):
        chosen = lambda: self.cfg.get("background_mode") == "space"
        self._space_status(page, show_if=chosen)
        self._space_camera(page, chosen)
        self._space_buttons(page, show_if=chosen, next_image=True)

    # ---- saved presets
    def _build_preset(self, preset):
        """A tab with the settings this preset makes use of. They change the
        preset, and the desktop too while it's the one in use."""
        values = preset["values"]
        key = self._building = f"preset:{preset['name']}"
        self._store = values
        page = self._page(preset["name"], "Your saved preset. Changes here are kept in it.")
        state = QLabel()
        state.setObjectName("hint")
        state.setWordWrap(True)
        page.addWidget(state)
        use, keep, back = (QPushButton(text) for text in ("Use this preset", "Save changes", "Undo changes"))
        rename, delete = QPushButton("Rename"), QPushButton("Delete")
        use.setObjectName("primary")
        keep.setObjectName("primary")
        buttons = QHBoxLayout()
        for button, action in ((use, self._use_preset), (keep, self._update_preset), (back, self._use_preset),
                               (rename, self._rename_preset), (delete, self._delete_preset)):
            button.clicked.connect(lambda _checked=False, act=action: act(preset))
            buttons.addWidget(button)
        buttons.addStretch(1)
        page.addLayout(buttons)

        def refresh():
            active = self._is_active(preset)
            changed = active and any(self.cfg.get(k) != v for k, v in values.items())
            state.setText("In use, but you've changed the look on other pages since. Save the changes to keep them "
                          "in this preset." if changed else "In use now. Changes show on your desktop right away."
                          if active else "Not in use right now. You can still change it here.")
            use.setVisible(not active)
            keep.setVisible(changed)
            back.setVisible(changed)
        self._preset_headers[key] = refresh

        self._section(page, "What it shows")
        self._check(page, "Floating photos and GIFs", "enable_images")
        self._check(page, "Floating videos (silent)", "enable_videos")
        self._check(page, "Background images", "enable_background")
        self._check(page, "Audio visualizer", "enable_audio_visualizer")

        background = lambda: bool(values["enable_background"])
        style = lambda *modes: lambda: background() and values["background_mode"] in modes
        space, slideshow = style("space"), style("slideshow")
        self._section(page, "Background", show_if=background)
        self._combo(page, "Style", "background_mode", BG_MODE_CHOICES, show_if=background)
        self._space_camera(page, space)
        self._telescope_checks(page, show_if=space)
        self._slider(page, "Change image every", "background_interval_seconds", 2, 600, suffix=" s", show_if=slideshow)
        self._combo(page, "Transition", "background_transition", TRANSITION_CHOICES, show_if=slideshow)
        self._slider(page, "Scroll speed", "background_scroll_speed", 0, 200, suffix=" px/s", as_float=True,
                     show_if=style("scroll"))
        self._slider(page, "Blur", "background_blur", 0, 100, show_if=style("scroll", "slideshow"))

        photos = lambda: values["enable_images"] or values["enable_videos"]
        self._section(page, "Floating", show_if=photos)
        self._combo(page, "Movement", "motion_style", MOTION_CHOICES, show_if=photos)
        self._slider(page, "How many at once", "item_count", 1, 60, show_if=photos)
        self._slider(page, "Size", "scale_multiplier", 50, 300, suffix="x", factor=100, show_if=photos)
        self._slider(page, "Speed", "speed_multiplier", 5, 300, suffix="x", factor=100, show_if=photos)
        self._slider(page, "Time on screen", "item_display_seconds", 0, 300, suffix=" s", as_float=True,
                     show_if=lambda: photos() and values["motion_style"] in ("bounce", "fade", "mixed"))
        self._combo(page, "Frame", "frame_style", FRAME_CHOICES, show_if=photos)
        self._combo(page, "Caption", "photo_caption", CAPTION_CHOICES,
                    show_if=lambda: photos() and values["frame_style"] in ("mat", "polaroid", "tape"))
        self._slider(page, "Random tilt", "photo_tilt", 0, 30, suffix="\N{DEGREE SIGN}", show_if=photos)

        music = lambda: values["enable_audio_visualizer"]
        self._section(page, "Visualizer", show_if=music)
        self._combo(page, "Style", "audio_visualizer_style", VIZ_STYLE_CHOICES, show_if=music)
        self._slider(page, "Size", "audio_visualizer_size", 25, 300, suffix="%", show_if=music)
        self._combo(page, "Colours", "audio_visualizer_color_mode", VIZ_COLOR_CHOICES, show_if=music)
        page.addSpacing(8)
        self._hint(page, "For anything else, use the preset, change it on the other pages, then come back and "
                         "press Save changes.")
        page.addStretch(1)
        self._building, self._store = None, self.cfg

    def _remove_page(self, key):
        self._syncers = [entry for entry in self._syncers if entry[0] != key]
        self._conditional = [entry for entry in self._conditional if entry[0] != key]
        self._preset_headers.pop(key, None)
        widget = self._page_widgets.pop(key)
        self.stack.removeWidget(widget)
        widget.deleteLater()

    def _is_active(self, preset):
        return self.cfg.get("active_preset", "") == preset["name"]

    def _ask_preset_name(self, title, current=""):
        """A name that's free to use, or None."""
        text, note = current, ""
        while True:
            text, ok = QInputDialog.getText(self, title, f"{note}Name:", QLineEdit.Normal, text)
            if not ok:
                return None
            name = clean_preset_name(text)
            taken = find_preset(self.presets, name)
            if name and (taken is None or taken["name"] == current):
                return name
            note = "There's already a preset with that name.\n\n" if name else "Give it a name first.\n\n"

    def _presets_saved(self):
        if save_presets(self.presets):
            return True
        QMessageBox.warning(self, APP_NAME, "The preset couldn't be saved. Check that the app's folder can be "
                                            "written to.")
        return False

    def _save_new_preset(self):
        if len(self.presets) >= MAX_PRESETS:
            QMessageBox.information(self, APP_NAME, f"You have {MAX_PRESETS} presets, which is the most there can "
                                                    "be. Delete one first.")
            return
        name = self._ask_preset_name("Save current look")
        if name is None:
            return
        preset = {"name": name, "values": clean_preset_values(self.cfg)}
        self.presets.append(preset)
        if not self._presets_saved():
            self.presets.remove(preset)
            return
        self._build_preset(preset)
        self._use_preset(preset)
        self.show_page(f"preset:{name}")

    def _use_preset(self, preset):
        self.cfg.update(preset["values"])
        self.cfg["active_preset"] = preset["name"]
        write_config_file(self.cfg)
        self.apply_cb()
        self.refresh_from_cfg()
        self._fill_favourites()

    def _update_preset(self, preset):
        preset["values"].update(clean_preset_values(self.cfg))  # in place: the page's controls read it
        self._presets_saved()
        self.refresh_from_cfg()

    def _rename_preset(self, preset):
        name = self._ask_preset_name("Rename preset", preset["name"])
        if name is None or name == preset["name"]:
            return
        active = self._is_active(preset)
        self._remove_page(f"preset:{preset['name']}")
        preset["name"] = name
        self._presets_saved()
        if active:
            self.cfg["active_preset"] = name
            write_config_file(self.cfg)
        self._build_preset(preset)
        self._fill_favourites()
        self.refresh_from_cfg()
        self.show_page(f"preset:{name}")

    def _delete_preset(self, preset):
        box = QMessageBox(QMessageBox.Question, APP_NAME, "", QMessageBox.Yes | QMessageBox.No, self)
        box.setTextFormat(Qt.PlainText)
        box.setText(f"Delete the preset \"{preset['name']}\"? Your desktop stays as it is.")
        box.setDefaultButton(QMessageBox.No)
        if box.exec_() != QMessageBox.Yes:
            return
        self.presets.remove(preset)
        self._presets_saved()
        if self._is_active(preset):
            self.cfg["active_preset"] = ""
            write_config_file(self.cfg)
        self._remove_page(f"preset:{preset['name']}")
        self._fill_favourites()
        self.show_page("Looks")

    # ---- tabs
    def _add_tab(self, tabs, text, key, icon=None):
        item = QListWidgetItem(text)
        item.setData(Qt.UserRole, key)
        if icon is not None:
            item.setIcon(icon)
        tabs.addItem(item)

    def _fill_favourites(self):
        current = self.favourites.currentItem()
        selected = current.data(Qt.UserRole) if current else None
        self.favourites.blockSignals(True)
        self.favourites.clear()
        self._add_tab(self.favourites, "Space", "Space", tab_icon("space", True))
        for preset in self.presets:
            self._add_tab(self.favourites, preset["name"], f"preset:{preset['name']}",
                          tab_icon("preset", self._is_active(preset)))
        # As tall as its tabs, up to six. Past that it scrolls.
        row = max(self.favourites.sizeHintForRow(0), 36)
        self.favourites.setFixedHeight(row * min(6, self.favourites.count()) + 4)
        self.favourites.blockSignals(False)
        if selected in self._page_widgets:
            self.show_page(selected)

    def _tab_changed(self, item, _previous):
        if item is None:
            return
        tabs = item.listWidget()
        other = self.nav if tabs is self.favourites else self.favourites
        other.blockSignals(True)
        other.setCurrentRow(-1)
        other.clearSelection()
        other.blockSignals(False)
        self.stack.setCurrentWidget(self._page_widgets[item.data(Qt.UserRole)])

    def _space_on(self):
        return bool(self.cfg.get("enable_background")) and self.cfg.get("background_mode") == "space"

    def _set_space_mode(self, on):
        if self._syncing or on == self._space_on():
            return
        if on:
            self._before_space = (self.cfg.get("enable_background"), self.cfg.get("background_mode"))
        enabled, mode = (True, "space") if on else getattr(self, "_before_space", (False, "space"))
        if not on and mode == "space":
            enabled, mode = False, DEFAULT_CONFIG["background_mode"]
        self.cfg["enable_background"], self.cfg["background_mode"] = enabled, mode
        write_config_file(self.cfg)
        self.apply_cb()
        self.refresh_from_cfg()

    def _build_visualizer(self):
        page = self._page("Audio visualizer", "Reacts to whatever your PC is playing. It stays clear of the taskbar.")
        self._check(page, "Show the visualizer", "enable_audio_visualizer")
        self.viz_preview = QLabel()
        self.viz_preview.setAlignment(Qt.AlignCenter)
        self.viz_preview.setMinimumHeight(170)
        self.viz_preview.setStyleSheet("background: #101114; border-radius: 8px;")
        page.addWidget(self.viz_preview)
        self._combo(page, "Style", "audio_visualizer_style", VIZ_STYLE_CHOICES)
        self._slider(page, "Size", "audio_visualizer_size", 25, 300, suffix="%")
        self._slider(page, "Bars or points", "audio_visualizer_bars", 8, 128)
        self._section(page, "Position")
        self.position_pad = PositionPad()
        self.position_pad.moved.connect(self._position_dragged)
        self.position_pad.released.connect(lambda: write_config_file(self.cfg))
        self._row(page, "Drag to place it", self.position_pad)
        self._on_sync(self._sync_position_pad)
        self._section(page, "Colour")
        two_colours = lambda: self.cfg.get("audio_visualizer_color_mode") == "gradient"
        not_rainbow = lambda: self.cfg.get("audio_visualizer_color_mode") != "rainbow"
        self._combo(page, "Colours", "audio_visualizer_color_mode", VIZ_COLOR_CHOICES)
        self._color(page, "Colour", "audio_visualizer_color", show_if=not_rainbow)
        self._color(page, "Second colour", "audio_visualizer_color2", show_if=two_colours)
        self._slider(page, "Opacity", "audio_visualizer_opacity", 10, 100, suffix="%")
        self._section(page, "Feel")
        self._slider(page, "Smoothing", "audio_visualizer_smoothing", 0, 95, suffix="%",
                     hint="How slowly it falls back after a peak.")
        self._check(page, "Soft glow", "audio_visualizer_glow", hint="Costs a little more CPU.")
        page.addStretch(1)

    def _sync_position_pad(self):
        width, height = visualizer_size(self.cfg)
        screen = QApplication.primaryScreen()
        size = screen.size() if screen else QSize(1920, 1080)
        fraction = (min(1.0, width / max(1, size.width())), min(1.0, height / max(1, size.height())))
        self.position_pad.set_position(self.cfg.get("audio_visualizer_x", 50),
                                       self.cfg.get("audio_visualizer_y", 100), fraction)

    def _position_dragged(self, x_percent, y_percent):
        self.cfg["audio_visualizer_x"] = x_percent
        self.cfg["audio_visualizer_y"] = y_percent
        self.apply_cb()

    def _build_performance(self):
        page = self._page("Performance", "Limits for everything that costs CPU. Lower numbers use less.")
        self._section(page, "Overall")
        self._slider(page, "Animation frame rate", "fps", 10, 60, suffix=" fps")
        self._slider(page, "CPU limit", "cpu_limit_percent", 0, 100, suffix="%", as_float=True,
                     hint="Lowers the frame rate when the app uses more than this. 0 = off.")
        self._check(page, "Pause while windows cover the whole desktop", "pause_when_covered")
        self._section(page, "Costly items")
        self._slider(page, "Most videos at once", "max_videos", 0, 20, hint="0 = no limit.")
        self._slider(page, "Video frame rate", "video_fps", 5, 60, suffix=" fps")
        self._slider(page, "Most GIFs at once", "max_gifs", 0, 30, hint="0 = no limit.")
        self._slider(page, "Background frame rate", "background_fps", 5, 60, suffix=" fps",
                     hint="Applies to scrolling, transitions and slow zoom. A still slideshow doesn't redraw.")
        self._slider(page, "Space telescope frame rate", "space_fps", 5, 60, suffix=" fps",
                     hint="Still images don't redraw at all.")
        self._check(page, "Draw space images on the graphics chip", "space_gpu",
                    hint="Uses far less CPU. Turn it off if the images look wrong.")
        self._slider(page, "Visualizer frame rate", "audio_visualizer_fps", 5, 60, suffix=" fps")
        self._section(page, "On battery")
        self._check(page, "Battery saver", "battery_saver_enabled",
                    hint="On battery, turns off the background, videos and visualizer and applies these limits. "
                         "Space telescopes have their own battery setting.")
        self._slider(page, "Frame rate on battery", "battery_saver_fps", 5, 30, suffix=" fps")
        self._slider(page, "Items on battery", "battery_saver_item_count", 1, 20)
        page.addStretch(1)

    def _build_general(self):
        page = self._page("General", "How the app runs on your PC.")
        startup = QCheckBox("Start with Windows")
        startup.toggled.connect(lambda v: None if self._syncing else set_start_with_windows(v))
        self._on_sync(lambda: startup.setChecked(start_with_windows_enabled()))
        page.addWidget(startup)
        self._check(page, "Stay on top instead of behind the desktop icons", "wallpaper_attach_mode",
                    on_value="top", off_value="auto",
                    hint="A fallback for when attaching behind the icons doesn't work on your PC.")
        self._section(page, "Status")
        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.PlainText)
        self.status_label.setWordWrap(True)
        page.addWidget(self.status_label)
        tools = QHBoxLayout()
        retry = QPushButton("Retry attaching")
        retry.clicked.connect(self.actions["retry_attach"])
        reload_button = QPushButton("Reload config.txt")
        reload_button.clicked.connect(self.actions["reload"])
        open_config = QPushButton("Open config.txt")
        open_config.clicked.connect(self._open_config)
        tools.addWidget(retry)
        tools.addWidget(reload_button)
        tools.addWidget(open_config)
        tools.addStretch(1)
        page.addLayout(tools)
        self._section(page, "About")
        version = QLabel(f"{APP_NAME} {APP_VERSION}")
        version.setTextFormat(Qt.PlainText)
        page.addWidget(version)
        credit = QLabel(f'Built by <a style="color:{ACCENT}" href="https://jongle.me">Jongle</a>')
        credit.setOpenExternalLinks(True)
        page.addWidget(credit)
        source = f' <a style="color:{ACCENT}" href="{SOURCE_URL}">Source code</a>.' if SOURCE_URL else ""
        licence = QLabel(f'Free software under the <a style="color:{ACCENT}" '
                         f'href="https://www.gnu.org/licenses/gpl-3.0.html">GNU GPL v3</a>, '
                         f'with no warranty.{source}')
        licence.setOpenExternalLinks(True)
        licence.setWordWrap(True)
        page.addWidget(licence)
        page.addStretch(1)

    # ---- behaviour
    def _set(self, key, value, store=None):
        store = self.cfg if store is None else store
        if self._syncing or store.get(key) == value:
            return
        store[key] = value
        live = store is self.cfg
        if not live:
            self._presets_saved()
            live = any(p["values"] is store and self._is_active(p) for p in self.presets)
        if live:
            self.cfg[key] = value
            write_config_file(self.cfg)
            self.apply_cb()
        self._sync(key)
        self._after_change()

    def _sync(self, key=None):
        """Put controls back in line with their settings: all of them, or just
        those for one key, since some show on several pages."""
        self._syncing = True
        try:
            for _page, keys, function in self._syncers:
                if key is None or key in keys:
                    function()
        finally:
            self._syncing = False

    def _after_change(self):
        for _page, row, applies in self._conditional:
            row.setVisible(bool(applies()))
        for refresh in self._preset_headers.values():
            refresh()
        if self.cfg.get("audio_visualizer_style") is not None:
            self._sync_position_pad()
        self._preview_timer.start()
        self.refresh_status()

    def _apply_preset(self, name):
        self.cfg.update(PRESET_BASE)
        self.cfg.update(PRESETS[name][1])
        self.cfg["active_preset"] = ""
        write_config_file(self.cfg)
        self.apply_cb()
        self.refresh_from_cfg()
        self._fill_favourites()

    def _toggle_pause(self):
        self.actions["toggle_pause"]()
        self.refresh_status()

    def _open_config(self):
        try:
            os.startfile(str(CONFIG_PATH))
        except OSError as e:
            print("Could not open config.txt:", e)

    def show_page(self, name):
        for tabs in (self.favourites, self.nav):
            for row in range(tabs.count()):
                if tabs.item(row).data(Qt.UserRole) == name:
                    tabs.setCurrentRow(row)
                    self._tab_changed(tabs.item(row), None)
                    return

    def _refresh_previews(self):
        self._refresh_frame_preview()
        self._refresh_viz_preview()

    def _refresh_frame_preview(self):
        frame = {"style": self.cfg.get("frame_style", "none"), "color": self.cfg.get("frame_color", "#ffffff"),
                 "thickness": self.cfg.get("frame_thickness", 100), "caption": self.cfg.get("photo_caption", "none"),
                 "shadow": bool(self.cfg.get("photo_shadow", False)), "radius": self.cfg.get("corner_radius", 0)}
        caption = {"date": "July 4, 2024", "filename": "beach_day", "folder": "Summer trip"}.get(frame["caption"], "")
        tilt = self.cfg.get("photo_tilt", 0)
        image = finish_photo(_sample_photo(260, 170), caption, frame["radius"], frame, -tilt * 0.7)
        self.frame_preview.setPixmap(QPixmap.fromImage(image))

    def _refresh_viz_preview(self):
        count = self.cfg.get("audio_visualizer_bars", 32)
        half = [0.25 + 0.7 * abs(math.sin(i * 0.55) * math.cos(i * 0.17)) * (1 - i / (count * 0.7))
                for i in range(count // 2)]
        half = [max(0.08, v) for v in half]
        bars = list(reversed(half)) + half
        round_style = self.cfg.get("audio_visualizer_style") in ROUND_VISUALIZERS
        size = (160, 160) if round_style else (440, 100)
        self.viz_preview.setPixmap(render_visualizer(bars, size[0], size[1], self.cfg))

    def refresh_status(self):
        self.status_label.setText(f"{self.status_cb()}")
        paused = self.actions["is_paused"]()
        self.pause_button.setText("Resume" if paused else "Pause")
        space_status = self.actions["space_status"]() if self._space_on() else ""
        for label in self._space_status_labels:
            label.setText(space_status)
        summary = self.actions["media_summary"]()
        if summary is None:
            self.media_summary_label.setText("Looking through your folders...")
        else:
            photos, videos = summary
            self.media_summary_label.setText(f"Found {photos:,} photos and GIFs, and {videos:,} videos.")

    def showEvent(self, event):
        self._status_timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._status_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        event.ignore()  # closing the window keeps the wallpaper running
        self.hide()

    def refresh_from_cfg(self):
        """Put every control back in line with cfg (a preset, or a manual edit
        applied with Reload)."""
        self._sync()
        self._after_change()
        self._refresh_previews()


# --------------------------------------------------------------------------
# Tray icon — a left click opens Settings. The popup menu itself stays plain
# (no embedded widgets).
# --------------------------------------------------------------------------
class TrayController(QSystemTrayIcon):
    def __init__(self, app, open_settings_cb, toggle_pause_cb, is_paused_cb, next_background_cb):
        super().__init__()
        self.open_settings_cb = open_settings_cb
        self.is_paused_cb = is_paused_cb

        self.setIcon(build_tray_icon())
        self.setToolTip(APP_NAME)
        self.activated.connect(self._on_activated)

        self.menu = QMenu()
        settings_action = QAction("Open settings", self.menu)
        settings_action.triggered.connect(lambda: self.open_settings_cb())
        self.menu.addAction(settings_action)
        self.menu.addSeparator()
        self.pause_action = QAction("Pause", self.menu)
        self.pause_action.triggered.connect(toggle_pause_cb)
        self.menu.addAction(self.pause_action)
        next_action = QAction("Next background image", self.menu)
        next_action.triggered.connect(next_background_cb)
        self.menu.addAction(next_action)
        self.menu.addSeparator()
        quit_action = QAction("Exit", self.menu)
        quit_action.triggered.connect(app.quit)
        self.menu.addAction(quit_action)
        self.menu.aboutToShow.connect(self._refresh_menu)

        self.setContextMenu(self.menu)
        self.show()

    def _refresh_menu(self):
        self.pause_action.setText("Resume" if self.is_paused_cb() else "Pause")

    def _on_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.open_settings_cb()


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def _make_dpi_aware():
    """Without this, a PyInstaller-built exe can be treated by Windows as
    DPI-unaware, which makes Windows silently virtualize/scale the whole
    window into a shrunken box (often confined near the top-left) instead
    of using the real screen resolution — rather than an actual sizing
    bug in our own geometry code. Running via python.exe directly doesn't
    hit this, since python.org's own executable already declares DPI
    awareness; a bundled exe needs to declare it itself, and needs to do
    so before QApplication is created."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


WINDOWS_TIMER_TICK_MS = 15.625


def main():
    if "--diagnose-workerw" in sys.argv:
        dump_workerw_diagnostics()
        sys.exit(0)

    debug_mode = "--debug" in sys.argv

    # Two copies would fight over the same spot behind the icons. It keeps the old name so that
    # versions from before the rename count too.
    instance_mutex = win32event.CreateMutex(None, False, "Local\\FloatingMediaWallpaper")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        print(f"{APP_NAME} is already running: see its tray icon.")
        sys.exit(0)

    _make_dpi_aware()

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(build_tray_icon())

    cfg = load_config()
    needs_folder = not any(os.path.isdir(path) for path, _ in parse_folders(cfg["folder"]))

    virtual_rect = app.primaryScreen().virtualGeometry()  # spans all monitors

    def window_rect_of(geometry: QRect):
        return (geometry.x(), geometry.y(), geometry.width(), geometry.height())

    scene = WallpaperScene(QRectF(0, 0, virtual_rect.width(), virtual_rect.height()), cfg)
    desktop = DesktopAttachment(lambda: WallpaperView(scene, QRectF(virtual_rect)),
                                window_rect_of(virtual_rect))

    attach_mode = cfg.get("wallpaper_attach_mode", "auto")
    if debug_mode:
        print("[debug] --debug mode: skipping desktop-icon attachment. "
              "This window will show as a normal window on top of "
              "everything else so you can confirm rendering works at "
              "all. Close it from the tray icon's Exit when done.")
        desktop.status = "on top (--debug)"
    elif attach_mode == "top":
        print("[wallpaper] wallpaper_attach_mode is 'top': staying on "
              "top by choice, not attempting to attach behind icons.")
        desktop.status = "on top (by choice)"
    else:
        # Before show(), so the window doesn't flash over everything first.
        desktop.attach(wait=True)
    desktop.widget.show()

    last_tick = time.monotonic()

    def on_tick():
        nonlocal last_tick
        now = time.monotonic()
        # Real elapsed time, so speed doesn't depend on the timer keeping up.
        # Capped so a long stall doesn't make everything jump.
        dt = min(now - last_tick, 0.25)
        last_tick = now
        try:
            scene.tick(dt)
        except Exception as e:
            # Last-resort net: nothing per-item or per-tick should reach
            # here (those are already caught inside), but if it somehow
            # does, print and keep the app alive rather than crashing.
            print(f"[tick] unexpected error, continuing: {e}")

    timer = QTimer()
    timer.timeout.connect(on_tick)

    def set_frame_interval():
        # Windows' normal timers fire on a 15.625 ms clock, rounding up: asking
        # for 33 ms (30 fps) really gets 47 ms (21 fps). So ask for a whole
        # number of clock ticks. PreciseTimer would also fix it, but costs about
        # twice the CPU, measured.
        wanted_ms = 1000 / max(scene.governor.effective_fps(), 1)
        interval = int(max(1, wanted_ms // WINDOWS_TIMER_TICK_MS) * WINDOWS_TIMER_TICK_MS)
        if interval != timer.interval():  # setInterval restarts a running timer
            timer.setInterval(interval)

    set_frame_interval()
    timer.start()

    def rebuild_signature():
        """Everything that needs the on-screen items rebuilt when it changes."""
        return (
            cfg.get("folder"), cfg.get("enable_images"), cfg.get("corner_radius"),
            cfg.get("scale_multiplier"), cfg.get("speed_multiplier"),
            cfg.get("transparency_variation"), cfg.get("item_half_life_minutes"),
            cfg.get("max_videos"), cfg.get("max_gifs"), scene.governor.effective_item_count(),
            cfg.get("motion_style"), cfg.get("frame_style"), cfg.get("frame_color"),
            cfg.get("frame_thickness"), cfg.get("photo_caption"), cfg.get("photo_tilt"),
            cfg.get("photo_shadow"), cfg.get("item_display_seconds"), cfg.get("item_fade_seconds"),
            scene.governor.background_allowed(), scene.governor.videos_allowed(), scene.space_allowed(),
        )

    applied_signature = None

    def apply_settings(force_rebuild=False):
        """Apply the current cfg and governor state, doing no more work than
        what changed calls for: a new frame rate shouldn't respawn everything."""
        nonlocal applied_signature
        set_frame_interval()
        scene.update_audio_visualizer()
        scene.background.refresh_config()
        scene.space.refresh_config()
        signature = rebuild_signature()
        if force_rebuild or signature != applied_signature:
            applied_signature = signature
            scene.populate(rescan=force_rebuild)

    def update_work_areas():
        screen = app.primaryScreen()
        if screen is None:
            return
        origin = screen.virtualGeometry().topLeft()
        motion = QRectF(screen.availableVirtualGeometry().translated(-origin))
        visualizer = QRectF(screen.availableGeometry().translated(-origin))
        if (motion, visualizer) != (scene.motion_area, scene.visualizer_area):
            scene.set_work_areas(motion, visualizer)

    update_work_areas()
    scene.governor.check()
    apply_settings()

    settings_window = None

    def reload_from_config():
        """Re-read config.txt and apply every setting live, without
        restarting the app. Also rescans the folder."""
        new_cfg = load_config()
        cfg.clear()
        cfg.update(new_cfg)
        apply_settings(force_rebuild=True)
        if settings_window is not None:
            settings_window.refresh_from_cfg()

    user_paused = False

    def toggle_pause():
        nonlocal user_paused
        user_paused = not user_paused
        check_covered()

    def rescan():
        apply_settings(force_rebuild=True)

    def space_status():
        tour = scene.space.tour
        lines = []
        if tour is not None:
            lines.append(f"Showing: {tour.entry['title']} ({tour.entry['width']:,} x {tour.entry['height']:,})")
        lines.append(scene.space.feed.status())
        return "\n".join(line for line in lines if line)

    def space_page():
        tour = scene.space.tour
        if tour is not None and _space_url_ok(tour.entry["page"]):
            webbrowser.open(tour.entry["page"])

    def open_settings(page=None):
        nonlocal settings_window
        if settings_window is None:
            settings_window = SettingsWindow(cfg, apply_settings, lambda: desktop.status, {
                "reload": reload_from_config, "retry_attach": retry_attach, "rescan": rescan,
                "media_summary": scene.media_summary, "toggle_pause": toggle_pause,
                "is_paused": lambda: user_paused, "space_status": space_status, "space_page": space_page,
                "space_next": scene.space.next_now, "space_check": scene.space.feed.check_now,
            })
        else:
            settings_window.refresh_from_cfg()
        if page:
            settings_window.show_page(page)
        settings_window.show()
        settings_window.raise_()
        settings_window.activateWindow()

    def retry_attach():
        if debug_mode:
            return
        if cfg.get("wallpaper_attach_mode", "auto") == "top":
            print("[wallpaper] wallpaper_attach_mode is 'top': not attaching.")
            return
        desktop.check()
        if not desktop.attached:
            desktop.attach()
        tray.setToolTip(f"{APP_NAME}: {desktop.status}")

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("[tray] Windows reports no system tray is available — the "
              "tray menu (reload/exit) can't be shown. This is unusual; "
              "check that your taskbar's notification area is enabled.")

    tray = TrayController(app, open_settings, toggle_pause, lambda: user_paused,
                          lambda: scene.next_background())
    tray.setToolTip(f"{APP_NAME}: {desktop.status}")

    # Periodically re-check battery/CPU state and apply any resulting caps.
    # Cheap and infrequent (every 5s): never runs per-frame.
    def governor_tick():
        scene.governor.check()
        apply_settings()

    governor_timer = QTimer()
    governor_timer.setInterval(5000)
    governor_timer.timeout.connect(governor_tick)
    governor_timer.start()

    # Stop rendering entirely while nothing of the wallpaper can be seen.
    def check_covered():
        nonlocal last_tick
        paused = user_paused or (bool(cfg.get("pause_when_covered", True)) and desktop_is_covered())
        if paused == scene.paused:
            return
        scene.set_paused(paused)
        if paused:
            timer.stop()
        else:
            last_tick = time.monotonic()
            timer.start()

    cover_timer = QTimer()
    cover_timer.setInterval(1500)
    cover_timer.timeout.connect(check_covered)
    cover_timer.start()

    # Follow monitor/resolution changes.
    def check_screen_geometry():
        nonlocal virtual_rect
        screen = app.primaryScreen()
        if screen is None:
            return  # all displays momentarily gone (e.g. a monitor power-off)
        update_work_areas()  # the taskbar can move or resize at any time
        geometry = screen.virtualGeometry()
        if geometry == virtual_rect or geometry.isEmpty():
            return
        virtual_rect = geometry
        print(f"[wallpaper] Screen layout changed: {window_rect_of(geometry)}")
        scene.set_rect(QRectF(0, 0, geometry.width(), geometry.height()))
        desktop.widget.setSceneRect(scene.sceneRect())
        desktop.set_window_rect(window_rect_of(geometry))

    # Re-attach periodically in case explorer.exe restarts, and follow live
    # switches of wallpaper_attach_mode from Settings without a restart.
    def check_attachment():
        check_screen_geometry()
        if not debug_mode:
            if cfg.get("wallpaper_attach_mode", "auto") == "top":
                if desktop.attached or desktop.hidden:
                    desktop.detach()
            else:
                desktop.check()
        tray.setToolTip(f"{APP_NAME}: {desktop.status}")

    reattach_timer = QTimer()
    reattach_timer.setInterval(5000)
    reattach_timer.timeout.connect(check_attachment)
    reattach_timer.start()

    def on_quit():
        timer.stop()
        tray.hide()  # or its icon would stay behind until the mouse passes over it
        scene.shutdown()
        desktop.restore_desktop()
        win32api.CloseHandle(instance_mutex)

    app.aboutToQuit.connect(on_quit)

    if needs_folder and not scene.space_allowed():
        open_settings("Media")

    code = app.exec_()
    # Everything is saved and shut down by now. Exiting the normal way would wait for the
    # worker threads, and one stuck on a slow or missing network drive keeps the process alive.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.flush()
    os._exit(code)


if __name__ == "__main__":
    main()
