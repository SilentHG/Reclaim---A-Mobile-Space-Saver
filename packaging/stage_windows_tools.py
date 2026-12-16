"""Download and stage official Windows external binaries into ./bin/ for all-in-one builds.

Downloads:
  - Android Platform-Tools (adb.exe + DLLs) from dl.google.com
  - FFmpeg + FFprobe (official Gyan essentials build) from gyan.dev
  - ExifTool (official 64-bit Windows build) from exiftool.org
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

PLATFORM_TOOLS_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
FFMPEG_ESSENTIALS_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
EXIFTOOL_VER_URL = "https://exiftool.org/ver.txt"


def _curl_download(url: str, dest: Path) -> None:
    print(f"Downloading {url} -> {dest.name} ...", flush=True)
    subprocess.run(
        ["curl.exe", "-fsSL", "--retry", "3", "--retry-delay", "5", "-o", str(dest), url],
        check=True,
    )


def _fetch_text(url: str) -> str:
    proc = subprocess.run(
        ["curl.exe", "-fsSL", "--retry", "3", "--retry-delay", "5", url],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    bin_dir = root / "bin"
    pt_dir = bin_dir / "platform-tools"
    ff_dir = bin_dir / "ffmpeg"
    et_dir = bin_dir / "exiftool"
    for d in (pt_dir, ff_dir, et_dir):
        d.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="reclaim_stage_") as td:
        dl = Path(td)

        # 1. Android Platform-Tools (ADB)
        pt_zip = dl / "platform-tools.zip"
        _curl_download(PLATFORM_TOOLS_URL, pt_zip)
        with zipfile.ZipFile(pt_zip) as zf:
            zf.extractall(dl / "pt")
        for fname in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt"):
            src = dl / "pt" / "platform-tools" / fname
            if src.is_file():
                shutil.copy2(src, pt_dir / fname)
        assert (pt_dir / "adb.exe").is_file(), "adb.exe missing after extraction"

        # 2. FFmpeg + FFprobe (essentials build: x265, SVT-AV1, NVENC/QSV/AMF, ssim)
        ff_zip = dl / "ffmpeg.zip"
        _curl_download(FFMPEG_ESSENTIALS_URL, ff_zip)
        with zipfile.ZipFile(ff_zip) as zf:
            zf.extractall(dl / "ff")
        for exe in ("ffmpeg.exe", "ffprobe.exe"):
            matches = list((dl / "ff").rglob(exe))
            assert matches, f"{exe} missing in FFmpeg archive"
            shutil.copy2(matches[0], ff_dir / exe)

        # 3. ExifTool (official 64-bit Windows build)
        exif_ver = _fetch_text(EXIFTOOL_VER_URL)
        print(f"Latest ExifTool version: {exif_ver}", flush=True)
        et_zip = dl / "exiftool.zip"
        _curl_download(f"https://exiftool.org/exiftool-{exif_ver}_64.zip", et_zip)
        with zipfile.ZipFile(et_zip) as zf:
            zf.extractall(dl / "et")
        et_exes = list((dl / "et").rglob("exiftool*.exe"))
        assert et_exes, "exiftool executable missing in archive"
        shutil.copy2(et_exes[0], et_dir / "exiftool.exe")
        et_files = [p for p in (dl / "et").rglob("exiftool_files") if p.is_dir()]
        assert et_files, "exiftool_files directory missing in archive"
        shutil.copytree(et_files[0], et_dir / "exiftool_files", dirs_exist_ok=True)

    print("Staged all Windows binaries into ./bin/ successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
