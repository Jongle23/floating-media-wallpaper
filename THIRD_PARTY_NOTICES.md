# Third-party software

Floating Media Wallpaper is licensed under the GNU General Public License v3 (see
`LICENSE`). The Windows exe bundles the software below, each under its own licence.
Versions are those used for the 2.3.0 build.

| Software | Version | Licence |
|---|---|---|
| [PyQt5](https://www.riverbankcomputing.com/software/pyqt/) | 5.15.11 | GPL v3 |
| [Qt 5](https://www.qt.io/) (through PyQt5-Qt5) | 5.15.2 | LGPL v3 |
| PyQt5-sip | 12.20.1 | BSD-2-Clause |
| [OpenCV](https://opencv.org/) (opencv-python-headless) | 5.1.0.95 | Apache 2.0 |
| [FFmpeg](https://ffmpeg.org/) (inside OpenCV, for video) | bundled | LGPL v2.1 or later |
| [NumPy](https://numpy.org/) | 2.5.5 | BSD-3-Clause, with parts under 0BSD, MIT, Zlib and CC0-1.0 |
| [pywin32](https://github.com/mhammond/pywin32) | 312 | PSF |
| [psutil](https://github.com/giampaolo/psutil) | 7.2.2 | BSD-3-Clause |
| [SoundCard](https://github.com/bastibe/SoundCard) | 0.4.6 | BSD-3-Clause |
| cffi (used by SoundCard) | 2.1.1 | MIT-0 |
| [certifi](https://github.com/certifi/python-certifi) (trusted certificate list) | 2026.11.20 | MPL 2.0 |
| [Python](https://www.python.org/) | 3.12 | PSF |
| [PyInstaller](https://pyinstaller.org/) bootloader | 6.22.3 | GPL v2 or later, with an exception for bundled apps |

The Qt and FFmpeg source code is available from those projects' sites.

Space telescope images aren't bundled. The app downloads them from ESA/Webb, ESA/Hubble
and NOIRLab, which release them under CC BY 4.0, and from NASA, whose images generally
aren't under copyright in the United States. It shows each image's credit.
