# Third-Party Software Notices

Reclaim invokes external command-line tools as separate processes (never linked into the Python binary). When redistributed inside an official Reclaim installer, the following licences apply:

## FFmpeg & FFprobe (GPL-3.0)
- **Website / Source**: https://ffmpeg.org/ | Windows builds: https://www.gyan.dev/ffmpeg/builds/
- **Licence**: GNU General Public License v3.0 (GPL-3.0) because the bundled build includes `libx265`.
- **Compliance**: `ffmpeg` and `ffprobe` are shipped as standalone executables invoked via `subprocess`. Corresponding FFmpeg/x265 build source code and configuration flags are available upon request and via the upstream release archive pinned in `reclaim/resources/tools.toml`.

## Android Debug Bridge (`adb` — Android Platform-Tools)
- **Website**: https://developer.android.com/tools/releases/platform-tools
- **Licence**: Apache License 2.0 (confirm Google SDK Platform-Tools redistribution terms before public installer release).

## ExifTool
- **Website**: https://exiftool.org/
- **Licence**: Artistic License 1.0 / GNU GPL v1.0+ (Perl dual licence).

## Python Libraries
- **PySide6 / Qt**: GNU LGPL v3.0 (https://www.qt.io/licensing/)
- **Pillow**: MIT-CMU / HPND License
- **pillow-heif**: BSD-3-Clause (bundles libheif under LGPL-3.0)
- **psutil**: BSD-3-Clause
- **pydantic**: MIT License
- **platformdirs**: MIT License
- **piexif**: MIT License
- **nvidia-ml-py**: BSD-3-Clause
