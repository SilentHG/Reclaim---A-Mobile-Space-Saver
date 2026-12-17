"""Download and stage official external binaries into ./bin/ for release builds.

Supports:
  - Windows x64: ADB + FFmpeg/FFprobe (Gyan essentials) + ExifTool (all-in-one)
  - Linux x64:   ADB + static FFmpeg/FFprobe (BtbN GPL) + ExifTool (all-in-one)
  - macOS:       ADB + ExifTool (FFmpeg installed via `brew install ffmpeg`)
"""

from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

PLATFORM_TOOLS_URLS = {
    "windows": "https://dl.google.com/android/repository/platform-tools-latest-windows.zip",
    "linux": "https://dl.google.com/android/repository/platform-tools-latest-linux.zip",
    "macos": "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip",
}
FFMPEG_WIN_URLS = [
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
]
FFMPEG_LINUX_URL = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-linux64-gpl.tar.xz"
)
EXIFTOOL_VER_URL = "https://exiftool.org/ver.txt"


def _curl_bin() -> str:
    return "curl.exe" if os.name == "nt" else "curl"


def _curl_download(url: str, dest: Path) -> None:
    print(f"Downloading {url} -> {dest.name} ...", flush=True)
    subprocess.run(
        [_curl_bin(), "-fsSL", "--retry", "3", "--retry-delay", "5", "-o", str(dest), url],
        check=True,
    )


def _fetch_text(url: str) -> str:
    proc = subprocess.run(
        [_curl_bin(), "-fsSL", "--retry", "3", "--retry-delay", "5", url],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _make_executable(path: Path) -> None:
    if os.name != "nt" and path.is_file():
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _stage_platform_tools(plat: str, dl: Path, pt_dir: Path) -> None:
    pt_zip = dl / "platform-tools.zip"
    _curl_download(PLATFORM_TOOLS_URLS[plat], pt_zip)
    with zipfile.ZipFile(pt_zip) as zf:
        zf.extractall(dl / "pt")
    files = (
        ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt")
        if plat == "windows"
        else ("adb", "NOTICE.txt")
    )
    for fname in files:
        src = dl / "pt" / "platform-tools" / fname
        if src.is_file():
            dst = pt_dir / fname
            shutil.copy2(src, dst)
            if fname == "adb":
                _make_executable(dst)
    exe_name = "adb.exe" if plat == "windows" else "adb"
    assert (pt_dir / exe_name).is_file(), f"{exe_name} missing after extraction"


def _curl_download_any(urls: list[str], dest: Path) -> None:
    last_err: Exception | None = None
    for url in urls:
        try:
            _curl_download(url, dest)
            return
        except subprocess.CalledProcessError as exc:
            print(f"Mirror failed ({url}): {exc}; trying next...", flush=True)
            last_err = exc
    raise RuntimeError(f"All download mirrors failed for {dest.name}: {last_err}")


def _stage_exiftool_unix(dl: Path, et_dir: Path) -> None:
    exif_ver = _fetch_text(EXIFTOOL_VER_URL)
    print(f"Latest ExifTool version: {exif_ver}", flush=True)
    et_tar = dl / "exiftool.tar.gz"
    _curl_download_any(
        [
            f"https://github.com/exiftool/exiftool/archive/refs/tags/{exif_ver}.tar.gz",
            f"https://sourceforge.net/projects/exiftool/files/Image-ExifTool-{exif_ver}.tar.gz/download",
            "https://github.com/exiftool/exiftool/archive/refs/heads/master.tar.gz",
        ],
        et_tar,
    )
    with tarfile.open(et_tar, "r:gz") as tf:
        tf.extractall(dl / "et", filter="data")
    roots = [p for p in (dl / "et").iterdir() if p.is_dir()]
    assert roots, "ExifTool extracted folder missing"
    src_root = roots[0]
    shutil.copy2(src_root / "exiftool", et_dir / "exiftool")
    _make_executable(et_dir / "exiftool")
    shutil.copytree(src_root / "lib", et_dir / "lib", dirs_exist_ok=True)


def main() -> int:
    sys_name = platform.system().lower()
    plat = "windows" if sys_name.startswith("win") else ("macos" if sys_name == "darwin" else "linux")

    root = Path(__file__).resolve().parent.parent
    bin_dir = root / "bin"
    pt_dir = bin_dir / "platform-tools"
    ff_dir = bin_dir / "ffmpeg"
    et_dir = bin_dir / "exiftool"
    for d in (pt_dir, ff_dir, et_dir):
        d.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="reclaim_stage_") as td:
        dl = Path(td)

        # 1. Android Platform-Tools (all platforms)
        _stage_platform_tools(plat, dl, pt_dir)

        # 2. FFmpeg + FFprobe & ExifTool (platform-specific)
        if plat == "windows":
            ff_zip = dl / "ffmpeg.zip"
            _curl_download_any(FFMPEG_WIN_URLS, ff_zip)
            with zipfile.ZipFile(ff_zip) as zf:
                zf.extractall(dl / "ff")
            for exe in ("ffmpeg.exe", "ffprobe.exe"):
                matches = list((dl / "ff").rglob(exe))
                assert matches, f"{exe} missing in FFmpeg archive"
                shutil.copy2(matches[0], ff_dir / exe)

            exif_ver = _fetch_text(EXIFTOOL_VER_URL)
            print(f"Latest ExifTool version: {exif_ver}", flush=True)
            et_zip = dl / "exiftool.zip"
            _curl_download_any(
                [
                    f"https://exiftool.org/exiftool-{exif_ver}_64.zip",
                    f"https://sourceforge.net/projects/exiftool/files/exiftool-{exif_ver}_64.zip/download",
                ],
                et_zip,
            )
            with zipfile.ZipFile(et_zip) as zf:
                zf.extractall(dl / "et")
            et_exes = list((dl / "et").rglob("exiftool*.exe"))
            assert et_exes, "exiftool executable missing in archive"
            shutil.copy2(et_exes[0], et_dir / "exiftool.exe")
            et_files = [p for p in (dl / "et").rglob("exiftool_files") if p.is_dir()]
            assert et_files, "exiftool_files directory missing in archive"
            shutil.copytree(et_files[0], et_dir / "exiftool_files", dirs_exist_ok=True)

        elif plat == "linux":
            ff_tar = dl / "ffmpeg.tar.xz"
            _curl_download(FFMPEG_LINUX_URL, ff_tar)
            with tarfile.open(ff_tar, "r:xz") as tf:
                tf.extractall(dl / "ff", filter="data")
            for exe in ("ffmpeg", "ffprobe"):
                matches = [p for p in (dl / "ff").rglob(exe) if p.is_file() and p.parent.name == "bin"]
                assert matches, f"{exe} missing in Linux FFmpeg archive"
                dst = ff_dir / exe
                shutil.copy2(matches[0], dst)
                _make_executable(dst)

            _stage_exiftool_unix(dl, et_dir)

        elif plat == "macos":
            # macOS bundles ADB + ExifTool; FFmpeg is installed via `brew install ffmpeg`
            # (Homebrew's FFmpeg links dynamically against /opt/homebrew dylibs).
            _stage_exiftool_unix(dl, et_dir)

    print(f"Staged external binaries for {plat} into ./bin/ successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
