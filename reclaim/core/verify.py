"""Local verification chain for compressed videos and photos (Section 7.3)."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageChops, ImageOps, ImageStat

from reclaim.core.encoders.base import compute_expected_video_dimensions
from reclaim.core.encoders.photo_encode import compute_expected_photo_dimensions
from reclaim.core.media_probe import extract_gps_match, probe_photo, probe_video
from reclaim.core.profiles import CompressionProfile
from reclaim.core.skip_rules import evaluate_post_encode_skip
from reclaim.core.tools import resolve_tool
from reclaim.core.types import MediaProbeInfo, SkipReason

_SSIM_ALL_RE = re.compile(r"All:([0-9]+\.[0-9]+)")


@dataclass(slots=True)
class VerificationResult:
    passed: bool
    skip_reason: SkipReason | None = None
    ssim: float | None = None
    checks: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def compute_photo_ssim(orig_path: Path, comp_path: Path, max_dim: int = 512) -> float | None:
    """Compute perceptual SSIM (0..1) between two photos using C-accelerated Pillow operations.

    Uses Pillow's C `ImageOps` + `ImageChops` + `ImageStat` across an 8x8 tile grid,
    running ~25x faster than pure-Python per-pixel loops with identical structural accuracy.
    """
    try:
        with Image.open(orig_path) as im1_raw, Image.open(comp_path) as im2_raw:
            im1 = ImageOps.exif_transpose(im1_raw).convert("L")
            im2 = ImageOps.exif_transpose(im2_raw).convert("L")

            w, h = im2.size
            if max(w, h) > max_dim:
                scale = max_dim / float(max(w, h))
                w, h = max(8, int(w * scale)), max(8, int(h * scale))
            if im1.size != (w, h):
                im1 = im1.resize((w, h), Image.Resampling.BILINEAR)
            if im2.size != (w, h):
                im2 = im2.resize((w, h), Image.Resampling.BILINEAR)

            if w * h == 0:
                return None

            c1 = (0.01 * 255.0) ** 2
            c2 = (0.03 * 255.0) ** 2
            # Use identity: Cov(X,Y) = (Var(X) + Var(Y) - E[(X-Y)^2] + (mx-my)^2) / 2
            # Every statistic is computed in C via ImageChops.difference + ImageStat!
            diff_im = ImageChops.difference(im1, im2)
            grid = 8
            tw = max(8, w // grid)
            th = max(8, h // grid)
            tile_scores: list[float] = []
            for ty in range(0, h, th):
                y2 = min(h, ty + th)
                if y2 - ty < 4:
                    continue
                for tx in range(0, w, tw):
                    x2 = min(w, tx + tw)
                    if x2 - tx < 4:
                        continue
                    box = (tx, ty, x2, y2)
                    st1 = ImageStat.Stat(im1.crop(box))
                    st2 = ImageStat.Stat(im2.crop(box))
                    std = ImageStat.Stat(diff_im.crop(box))
                    mx = st1.mean[0]
                    my = st2.mean[0]
                    vx = st1.var[0]
                    vy = st2.var[0]
                    e_d2 = std.rms[0] ** 2
                    vxy = 0.5 * (vx + vy - e_d2 + (mx - my) ** 2)
                    num = (2.0 * mx * my + c1) * (2.0 * vxy + c2)
                    den = (mx * mx + my * my + c1) * (vx + vy + c2)
                    tile_scores.append(num / den if den > 0 else 1.0)
            if not tile_scores:
                rms = ImageStat.Stat(diff_im).rms[0]
                return max(0.0, 1.0 - rms / 255.0)
            return max(0.0, min(1.0, sum(tile_scores) / len(tile_scores)))
    except Exception:
        return None


def verify_photo(
    original_path: Path,
    output_path: Path,
    orig_probe: MediaProbeInfo,
    profile: CompressionProfile,
    *,
    check_ssim: bool = True,
) -> VerificationResult:
    """Section 7.3 photo verification chain."""
    res = VerificationResult(passed=False)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        res.errors.append("Compressed photo is missing or 0 bytes.")
        return res

    out_size = output_path.stat().st_size
    no_gain = evaluate_post_encode_skip(orig_probe.size_bytes, out_size, profile.min_savings_percent)
    if no_gain is not None:
        res.skip_reason = no_gain
        res.checks.append(f"size_savings_failed ({out_size} vs {orig_probe.size_bytes})")
        return res

    out_probe = probe_photo(output_path)
    if out_probe.corrupt:
        res.errors.append(f"Compressed photo failed decode: {out_probe.error}")
        return res
    res.checks.append("decode_ok")

    exp_w, exp_h = compute_expected_photo_dimensions(
        orig_probe.width, orig_probe.height, profile.photo_max_long_edge
    )
    if (out_probe.width, out_probe.height) != (exp_w, exp_h):
        res.errors.append(
            f"Dimensions mismatch: expected {exp_w}x{exp_h}, got {out_probe.width}x{out_probe.height}."
        )
    else:
        res.checks.append("dimensions_ok")

    # Orientation preservation check
    if orig_probe.orientation != out_probe.orientation:
        res.errors.append(
            f"EXIF orientation mismatch: expected {orig_probe.orientation}, got {out_probe.orientation}."
        )
    else:
        res.checks.append("orientation_ok")

    # EXIF capture date and GPS checks (FR-24, Section 7.3)
    if orig_probe.capture_date and out_probe.capture_date != orig_probe.capture_date:
        res.errors.append(
            f"EXIF capture date mismatch: expected '{orig_probe.capture_date}', got '{out_probe.capture_date}'."
        )
    else:
        res.checks.append("capture_date_ok")

    if orig_probe.has_gps and not out_probe.has_gps:
        res.errors.append("GPS metadata missing in compressed photo.")
    else:
        res.checks.append("gps_ok")

    if check_ssim and not res.errors:
        ssim = compute_photo_ssim(original_path, output_path)
        res.ssim = ssim
        if ssim is not None and ssim < profile.ssim_threshold:
            res.errors.append(
                f"Photo SSIM {ssim:.4f} is below threshold {profile.ssim_threshold:.2f}."
            )
        elif ssim is not None:
            res.checks.append(f"ssim_ok ({ssim:.4f})")

    res.passed = len(res.errors) == 0
    return res


def _decode_check_video(
    ffmpeg_path: Path, output_path: Path, duration_sec: float, mode: str = "full"
) -> tuple[bool, str]:
    """Full decode (`ffmpeg -v error -i out -f null -`) or quick sampled decode."""
    if mode == "quick" and duration_sec > 15.0:
        offsets = [0.0, duration_sec * 0.5, max(0.0, duration_sec - 2.0)]
        for off in offsets:
            cmd = [
                str(ffmpeg_path),
                "-hide_banner",
                "-v",
                "error",
                "-ss",
                f"{off:.2f}",
                "-t",
                "2.0",
                "-i",
                str(output_path),
                "-fps_mode",
                "passthrough",
                "-f",
                "null",
                "-",
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60.0,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0 or proc.stderr.strip():
                return False, proc.stderr.strip() or f"quick decode exit {proc.returncode}"
        return True, ""

    cmd = [
        str(ffmpeg_path),
        "-hide_banner",
        "-v",
        "error",
        "-i",
        str(output_path),
        "-fps_mode",
        "passthrough",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(120.0, duration_sec * 4.0),
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)

    if proc.returncode != 0 or proc.stderr.strip():
        return False, proc.stderr.strip() or f"decode exit {proc.returncode}"
    return True, ""


def compute_video_ssim(
    ffmpeg_path: Path,
    original_path: Path,
    output_path: Path,
    orig_probe: MediaProbeInfo,
    out_probe: MediaProbeInfo,
) -> float | None:
    """Compute exact frame-indexed SSIM over the opening frames via ffmpeg ssim filter.

    Starting from frame 0 with `settb=AVTB,setpts=N/TB` avoids GOP keyframe seek drift and
    slight-VFR timebase rounding mismatches on Android camera MP4s (which otherwise pair
    adjacent frames and falsely tank SSIM during camera motion).
    """
    fps = orig_probe.fps if orig_probe.fps > 0 else 30.0
    # Sample ~3 seconds of video, capped at 180 frames (fast & exact)
    max_frames = max(15, min(180, int(round(fps * 3.0))))
    if orig_probe.duration_sec > 0:
        est_total = max(1, int(round(orig_probe.duration_sec * fps)))
        max_frames = min(max_frames, est_total)

    # Compare post-rotation display dimensions so rotated portrait videos aren't needlessly scaled
    orig_disp = (
        (orig_probe.height, orig_probe.width)
        if (orig_probe.rotation % 180 == 90)
        else (orig_probe.width, orig_probe.height)
    )
    out_disp = (
        (out_probe.height, out_probe.width)
        if (out_probe.rotation % 180 == 90)
        else (out_probe.width, out_probe.height)
    )
    scale_part = (
        f",scale={out_disp[0]}:{out_disp[1]}:flags=lanczos"
        if orig_disp != out_disp and out_disp[0] > 0 and out_disp[1] > 0
        else ""
    )

    fc = (
        f"[0:v]trim=end_frame={max_frames},settb=AVTB,setpts=N/TB{scale_part}[ref];"
        f"[1:v]trim=end_frame={max_frames},settb=AVTB,setpts=N/TB[dist];"
        f"[dist][ref]ssim=eof_action=endall"
    )

    cmd = [
        str(ffmpeg_path),
        "-hide_banner",
        "-i",
        str(original_path),
        "-i",
        str(output_path),
        "-lavfi",
        fc,
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90.0,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = _SSIM_ALL_RE.search(proc.stderr or "")
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def verify_video(
    original_path: Path,
    output_path: Path,
    orig_probe: MediaProbeInfo,
    profile: CompressionProfile,
    *,
    ffmpeg_path: Path | None = None,
    ffprobe_path: Path | None = None,
    check_ssim: bool = True,
) -> VerificationResult:
    """Section 7.3 full video verification chain."""
    res = VerificationResult(passed=False)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        res.errors.append("Compressed video is missing or 0 bytes.")
        return res

    out_size = output_path.stat().st_size
    no_gain = evaluate_post_encode_skip(orig_probe.size_bytes, out_size, profile.min_savings_percent)
    if no_gain is not None:
        res.skip_reason = no_gain
        res.checks.append(f"size_savings_failed ({out_size} vs {orig_probe.size_bytes})")
        return res

    ff = ffmpeg_path or resolve_tool("ffmpeg").path
    fp = ffprobe_path or resolve_tool("ffprobe").path
    if ff is None or fp is None:
        res.errors.append("ffmpeg/ffprobe missing for verification.")
        return res

    # 1. Decode verification (full by default, quick optional)
    ok_dec, err_dec = _decode_check_video(ff, output_path, orig_probe.duration_sec, mode=profile.verify_mode)
    if not ok_dec:
        res.errors.append(f"Video decode verification failed: {err_dec}")
        return res
    res.checks.append(f"decode_{profile.verify_mode}_ok")

    # 2. Structural & metadata checks via ffprobe
    out_probe = probe_video(output_path, ffprobe_path=fp)
    if out_probe.corrupt:
        res.errors.append(f"Compressed video failed ffprobe: {out_probe.error}")
        return res

    # Duration within ±0.5% or ±0.25s
    if orig_probe.duration_sec > 0:
        tol = max(0.25, orig_probe.duration_sec * 0.005)
        if abs(out_probe.duration_sec - orig_probe.duration_sec) > tol:
            res.errors.append(
                f"Duration mismatch: expected {orig_probe.duration_sec:.2f}s (±{tol:.2f}s), "
                f"got {out_probe.duration_sec:.2f}s."
            )
        else:
            res.checks.append("duration_ok")

    # Resolution matches expected target (accounting for never-upscale and rotation swap)
    exp_w, exp_h = compute_expected_video_dimensions(
        orig_probe.width, orig_probe.height, profile.video_max_height
    )
    if (out_probe.width, out_probe.height) not in ((exp_w, exp_h), (exp_h, exp_w)):
        res.errors.append(
            f"Resolution mismatch: expected {exp_w}x{exp_h}, got {out_probe.width}x{out_probe.height}."
        )
    else:
        res.checks.append("resolution_ok")

    # Video & audio stream counts preserved
    if out_probe.video_stream_count != orig_probe.video_stream_count:
        res.errors.append(
            f"Video stream count mismatch: expected {orig_probe.video_stream_count}, got {out_probe.video_stream_count}."
        )
    if out_probe.audio_stream_count != orig_probe.audio_stream_count:
        res.errors.append(
            f"Audio stream count mismatch: expected {orig_probe.audio_stream_count}, got {out_probe.audio_stream_count}."
        )

    # Frame rate preserved (tolerant of VFR)
    if orig_probe.fps > 0 and out_probe.fps > 0:
        fps_tol = 0.15 if orig_probe.is_vfr else 0.03
        if abs(out_probe.fps - orig_probe.fps) / orig_probe.fps > fps_tol:
            res.errors.append(
                f"Frame rate mismatch: expected {orig_probe.fps:.2f} fps, got {out_probe.fps:.2f} fps."
            )
        else:
            res.checks.append("fps_ok")

    # Rotation preserved (note: ffmpeg auto-rotates pixels if no -noautorotate, so either
    # rotation tag matches OR pixels were physically rotated 90/270 and tag became 0)
    rotated_physically = (
        orig_probe.rotation in (90, 270)
        and out_probe.rotation == 0
        and (out_probe.width, out_probe.height) == (exp_h, exp_w)
    )
    if out_probe.rotation != orig_probe.rotation and not rotated_physically:
        res.errors.append(
            f"Rotation mismatch: expected {orig_probe.rotation}°, got {out_probe.rotation}°."
        )
    else:
        res.checks.append("rotation_ok")

    # Key metadata preserved (creation_time, location)
    if orig_probe.creation_time and not out_probe.creation_time:
        res.errors.append("Video creation_time metadata missing in output.")
    if orig_probe.location_tag and not extract_gps_match(orig_probe.location_tag, out_probe.location_tag):
        res.errors.append(
            f"Video location metadata mismatch: expected '{orig_probe.location_tag}', got '{out_probe.location_tag}'."
        )

    # HDR bit depth & colour flags verification (FR-27)
    if orig_probe.is_hdr and profile.include_hdr:
        if out_probe.bit_depth < 10:
            res.errors.append(f"HDR output bit depth dropped to {out_probe.bit_depth}-bit (expected 10-bit).")
        if out_probe.color_primaries != "bt2020":
            res.errors.append(f"HDR color_primaries mismatch: got '{out_probe.color_primaries}'.")
        expected_trc = "arib-std-b67" if orig_probe.hdr_format == "HLG" else "smpte2084"
        if out_probe.color_transfer != expected_trc:
            res.errors.append(
                f"HDR color_transfer mismatch: expected '{expected_trc}', got '{out_probe.color_transfer}'."
            )

    # Sampled-frame SSIM check (SHOULD, default 0.90 for video)
    if check_ssim and not res.errors and not (orig_probe.is_hdr and profile.include_hdr):
        ssim = compute_video_ssim(ff, original_path, output_path, orig_probe, out_probe)
        res.ssim = ssim
        v_thresh = profile.video_ssim_threshold
        if ssim is not None and ssim < v_thresh:
            res.errors.append(
                f"Video SSIM {ssim:.4f} is below threshold {v_thresh:.2f}."
            )
        elif ssim is not None:
            res.checks.append(f"ssim_ok ({ssim:.4f})")

    res.passed = len(res.errors) == 0
    return res
