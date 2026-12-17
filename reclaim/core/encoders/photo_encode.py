"""Photo compression with EXIF/XMP/ICC preservation and processed marker (FR-22, FR-24, FR-26)."""

from __future__ import annotations

import logging
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import piexif
from PIL import Image

from reclaim import __marker__
from reclaim.core.profiles import CompressionProfile
from reclaim.core.tools import resolve_tool

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    _HEIF_AVAILABLE = True
except ImportError:
    _HEIF_AVAILABLE = False

logger = logging.getLogger(__name__)

_SUBSAMPLING_MAP = {
    "4:2:0": 2,
    "4:2:2": 1,
    "4:4:4": 0,
}


@dataclass(slots=True)
class PhotoEncodeResult:
    success: bool
    output_path: Path
    encoder_name: str
    expected_width: int = 0
    expected_height: int = 0
    elapsed_sec: float = 0.0
    used_exiftool: bool = False
    error: str = ""


def compute_expected_photo_dimensions(
    width: int, height: int, max_long_edge: int
) -> tuple[int, int]:
    """Compute target (width, height) capping long edge without ever upscaling."""
    if max_long_edge <= 0 or max(width, height) <= max_long_edge:
        return width, height
    scale = max_long_edge / float(max(width, height))
    return max(1, int(round(width * scale))), max(1, int(round(height * scale)))


def _copy_metadata_with_exiftool(
    src: Path,
    dst: Path,
    exiftool_path: Path,
    resized: bool,
    strip_ultra_hdr: bool = False,
) -> bool:
    """Copy EXIF/XMP/ICC/IPTC via persistent ExifTool pool (40-80x faster than spawning per photo)."""
    try:
        from reclaim.core.exiftool_pool import get_exiftool_pool

        pool = get_exiftool_pool(exiftool_path, max_workers=min(6, max(2, (os.cpu_count() or 4) // 2)))
        if pool.copy_metadata(src, dst, resized=resized, strip_ultra_hdr=strip_ultra_hdr):
            return True
    except Exception:
        pass

    # Fallback to one-shot subprocess if persistent worker failed
    cmd = [
        str(exiftool_path),
        "-overwrite_original",
        "-TagsFromFile",
        str(src),
        "-all:all",
        "-unsafe",
        f"-XMP:CreatorTool={__marker__}",
        f"-EXIF:UserComment={__marker__}",
    ]
    if resized:
        cmd.extend(["-ExifImageWidth=", "-ExifImageHeight="])
    if strip_ultra_hdr:
        cmd.extend(["-XMP-hdrgm:all=", "-XMP-Container:all=", "-MPF:all="])
    cmd.append(str(dst))
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30.0,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _inject_marker_into_exif_bytes(exif_bytes: bytes | None) -> bytes | None:
    """Embed reclaim:v1 in EXIF UserComment while preserving all existing EXIF/GPS tags."""
    try:
        exif_dict = piexif.load(exif_bytes) if exif_bytes else {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
        # Strip embedded thumbnail to avoid wasting space / stale preview
        exif_dict["thumbnail"] = None
        exif_dict["1st"] = {}
        exif_dict.setdefault("Exif", {})[piexif.ExifIFD.UserComment] = (
            b"ASCII\x00\x00\x00" + __marker__.encode("ascii")
        )
        return piexif.dump(exif_dict)
    except Exception:
        return exif_bytes


def encode_photo(
    src: Path,
    dst: Path,
    profile: CompressionProfile,
    *,
    exiftool_path: Path | None = None,
) -> PhotoEncodeResult:
    """Compress a photo (JPEG, HEIC/HEIF, PNG, WebP) preserving metadata and orientation."""
    t0 = time.perf_counter()
    dst.parent.mkdir(parents=True, exist_ok=True)
    ext = src.suffix.lower()
    target_ext = ".jpg" if (ext in (".heic", ".heif") and profile.convert_heic_to_jpeg) else ext
    if dst.suffix.lower() != target_ext:
        dst = dst.with_suffix(target_ext)

    try:
        with Image.open(src) as img:
            img.load()
            orig_w, orig_h = img.size
            icc_profile = img.info.get("icc_profile")
            raw_exif = img.info.get("exif")
            raw_xmp = img.info.get("xmp")
            is_uhdr_xmp = bool(
                raw_xmp and (b"hdrgm:" in raw_xmp or b"GainMap" in raw_xmp)
            )
            strip_ultra_hdr = bool(profile.include_ultra_hdr_photos or is_uhdr_xmp)
            if strip_ultra_hdr and is_uhdr_xmp:
                # Drop stale gain-map/Container XMP when converting Ultra HDR to clean SDR
                raw_xmp = None

            target_w, target_h = compute_expected_photo_dimensions(
                orig_w, orig_h, profile.photo_max_long_edge
            )
            resized = (target_w, target_h) != (orig_w, orig_h)
            work = img.resize((target_w, target_h), Image.Resampling.LANCZOS) if resized else img

            if target_ext in (".jpg", ".jpeg"):
                if work.mode not in ("RGB", "L"):
                    # Handle CMYK / RGBA / P cleanly (Section 12)
                    work = work.convert("RGB")
                exif_out = _inject_marker_into_exif_bytes(raw_exif)
                save_kwargs: dict[str, object] = {
                    "format": "JPEG",
                    "quality": profile.photo_jpeg_quality,
                    "optimize": True,
                    "progressive": profile.photo_progressive,
                    "subsampling": _SUBSAMPLING_MAP.get(profile.photo_chroma_subsampling, 2),
                }
                if exif_out:
                    save_kwargs["exif"] = exif_out
                if icc_profile:
                    save_kwargs["icc_profile"] = icc_profile
                if raw_xmp:
                    save_kwargs["xmp"] = raw_xmp
                work.save(dst, **save_kwargs)
                encoder_name = "pillow_jpeg"

            elif target_ext in (".heic", ".heif"):
                if not _HEIF_AVAILABLE:
                    return PhotoEncodeResult(
                        success=False,
                        output_path=dst,
                        encoder_name="pillow_heif",
                        error="pillow-heif is not installed.",
                    )
                if work.mode not in ("RGB", "RGBA"):
                    work = work.convert("RGB")
                exif_out = _inject_marker_into_exif_bytes(raw_exif)
                save_kwargs = {
                    "format": "HEIF",
                    "quality": profile.photo_jpeg_quality,
                }
                if exif_out:
                    save_kwargs["exif"] = exif_out
                if icc_profile:
                    save_kwargs["icc_profile"] = icc_profile
                if raw_xmp:
                    save_kwargs["xmp"] = raw_xmp
                work.save(dst, **save_kwargs)
                encoder_name = "pillow_heif"

            elif target_ext == ".png":
                save_kwargs = {"format": "PNG", "optimize": True, "compress_level": 9}
                if icc_profile:
                    save_kwargs["icc_profile"] = icc_profile
                if raw_exif:
                    save_kwargs["exif"] = raw_exif
                work.save(dst, **save_kwargs)
                encoder_name = "pillow_png"

            elif target_ext == ".webp":
                exif_out = _inject_marker_into_exif_bytes(raw_exif)
                save_kwargs = {
                    "format": "WEBP",
                    "quality": profile.photo_jpeg_quality,
                    "method": 4,
                }
                if exif_out:
                    save_kwargs["exif"] = exif_out
                if icc_profile:
                    save_kwargs["icc_profile"] = icc_profile
                if raw_xmp:
                    save_kwargs["xmp"] = raw_xmp
                work.save(dst, **save_kwargs)
                encoder_name = "pillow_webp"
            else:
                return PhotoEncodeResult(
                    success=False,
                    output_path=dst,
                    encoder_name="none",
                    error=f"Unsupported photo target format: {target_ext}",
                )
    except Exception as exc:
        return PhotoEncodeResult(
            success=False,
            output_path=dst,
            encoder_name="pillow",
            elapsed_sec=time.perf_counter() - t0,
            error=str(exc),
        )

    # Prefer exiftool for rich EXIF/XMP/IPTC fidelity when available (FR-24)
    used_exiftool = False
    et_path = exiftool_path
    if et_path is None:
        res = resolve_tool("exiftool")
        et_path = res.path
    if et_path and et_path.is_file() and target_ext in (".jpg", ".jpeg", ".heic", ".heif", ".webp"):
        used_exiftool = _copy_metadata_with_exiftool(
            src, dst, et_path, resized=resized, strip_ultra_hdr=strip_ultra_hdr
        )

    return PhotoEncodeResult(
        success=True,
        output_path=dst,
        encoder_name=encoder_name,
        expected_width=target_w,
        expected_height=target_h,
        elapsed_sec=time.perf_counter() - t0,
        used_exiftool=used_exiftool,
    )
