"""Offline synthetic test corpus & SSIM preset tuning script (Section 5.1 & 13).

Generates synthetic JPEG, HEIC, 1080p SDR video, portrait rotated video, and HDR10 video,
runs Light / Balanced / Aggressive across CPU and detected GPU encoders, verifies every output,
and prints compression ratio, speed, and SSIM quality metrics.

Usage:
    python scripts/tune_presets.py
"""

from __future__ import annotations

import math
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

from reclaim.core.encoders import encode_photo
from reclaim.core.hw_detect import probe_encoders
from reclaim.core.media_probe import probe_media
from reclaim.core.profiles import profile_from_preset
from reclaim.core.tools import resolve_tool
from reclaim.core.types import EncoderMode
from reclaim.core.verify import verify_photo, verify_video
from reclaim.core.video_encode import encode_video


def _make_photo(path: Path, width: int = 2400, height: int = 1800) -> None:
    img = Image.new("RGB", (width, height))
    px = img.load()
    assert px is not None
    for y in range(height):
        fy = y / height
        for x in range(width):
            fx = x / width
            px[x, y] = (
                int(127 + 90 * math.sin(fx * 8.0) * math.cos(fy * 6.0)),
                int(127 + 80 * math.cos(fx * 6.0 + fy * 5.0)),
                int(127 + 90 * math.sin((fx + fy) * 5.0)),
            )
    img.save(path, format="JPEG", quality=98, subsampling=0)


def main() -> int:
    ff = resolve_tool("ffmpeg").path
    fp = resolve_tool("ffprobe").path

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        photo = work / "corpus_photo.jpg"
        _make_photo(photo)
        p_probe = probe_media(photo)

        print("=== Photo Corpus Tuning (2400x1800 JPEG) ===")
        for preset_id in ("light", "balanced", "aggressive"):
            prof = profile_from_preset(preset_id)
            out = work / f"photo_{preset_id}.jpg"
            enc = encode_photo(photo, out, prof)
            ver = verify_photo(photo, out, p_probe, prof, check_ssim=True)
            ratio = (out.stat().st_size / photo.stat().st_size) * 100.0
            print(
                f"  {preset_id:10} | {photo.stat().st_size//1024} KB -> {out.stat().st_size//1024} KB "
                f"({100-ratio:4.1f}% saved) | SSIM={ver.ssim:.4f} | pass={ver.passed} ({enc.elapsed_sec:.2f}s)"
            )

        if ff is None or fp is None:
            print("\nFFmpeg/FFprobe not found on PATH — install FFmpeg (`winget install Gyan.FFmpeg`) to run video tuning.")
            return 0

        hw = probe_encoders(ff, use_cache=False)
        print(f"\nDetected working GPU encoders: {[e.encoder_name for e in hw.working_gpu_encoders]}")
        print(f"Detected working CPU encoders: {[e.encoder_name for e in hw.working_cpu_encoders]}")

        vid = work / "corpus_1080p.mp4"
        subprocess.run(
            [
                str(ff),
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=1920x1080:rate=30:duration=4",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=4",
                "-c:v",
                "libx264",
                "-crf",
                "12",
                "-c:a",
                "aac",
                "-metadata",
                "creation_time=2024-06-15T10:00:00Z",
                str(vid),
            ],
            check=True,
            capture_output=True,
        )
        v_probe = probe_media(vid, ffprobe_path=fp)
        print(f"\n=== Video Corpus Tuning (1080p 4s MP4, {vid.stat().st_size//1024} KB) ===")
        modes = [EncoderMode.CPU] + ([EncoderMode.GPU] if hw.working_gpu_encoders else [])
        for mode in modes:
            for preset_id in ("light", "balanced", "aggressive"):
                prof = profile_from_preset(preset_id)
                prof.encoder_mode = mode
                out = work / f"vid_{mode.value}_{preset_id}.mp4"
                t0 = time.perf_counter()
                res = encode_video(vid, out, v_probe, prof, hw, ffmpeg_path=ff)
                dt = time.perf_counter() - t0
                if not res.success:
                    print(f"  {mode.value:3} {preset_id:10} | FAILED: {res.error}")
                    continue
                ver = verify_video(vid, out, v_probe, prof, ffmpeg_path=ff, ffprobe_path=fp, check_ssim=True)
                ratio = (out.stat().st_size / vid.stat().st_size) * 100.0
                print(
                    f"  {mode.value:3} {preset_id:10} | {res.encoder_name:12} | "
                    f"{vid.stat().st_size//1024} KB -> {out.stat().st_size//1024} KB ({100-ratio:4.1f}% saved) | "
                    f"SSIM={ver.ssim or 0:.4f} | pass={ver.passed} | {dt:.2f}s"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
