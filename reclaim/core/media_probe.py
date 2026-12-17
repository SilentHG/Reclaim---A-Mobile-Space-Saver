"""Media probing: ffprobe for videos, EXIF/XMP/JPEG-segment inspection for photos (FR-23, V-7)."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image, UnidentifiedImageError

from reclaim import __legacy_markers__, __marker__
from reclaim.core.tools import resolve_tool
from reclaim.core.types import MediaProbeInfo, MediaType, classify_extension

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass

_ALL_MARKERS = (__marker__, *__legacy_markers__)

# XMP / binary signatures for Motion Photos, Ultra HDR, depth maps, and 360 panoramas (V-7)
_MOTION_PHOTO_PATTERNS = (
    b"MotionPhoto",
    b"MicroVideo",
    b"MotionPhoto_Data",
    b"EmbeddedVideo",
    b"Item:Mime=\"video/",
    b"Item:Semantic=\"MotionPhoto\"",
)
_ULTRA_HDR_PATTERNS = (
    b"hdrgm:Version",
    b"GainMap",
    b"Item:Semantic=\"GainMap\"",
    b"tmap",  # ISO 21496-1 tone map / gain map box in HEIF/JPEG
)
_DEPTH_PATTERNS = (
    b"GDepth:",
    b"GCamera:Depth",
    b"Item:Semantic=\"Depth\"",
    b"Device:DepthMap",
)
_PANORAMA_PATTERNS = (
    b"GPano:UsePanoramaViewer",
    b"GPano:ProjectionType",
    b"equirectangular",
)


def _find_jpeg_eoi_offset(data: bytes) -> tuple[int | None, bool]:
    """Walk JPEG markers to locate the true EOI (0xFFD9) and detect MPF APP2 segments.

    Returns (offset_after_eoi, has_mpf).
    """
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None, False
    pos = 2
    n = len(data)
    has_mpf = False

    while pos + 1 < n:
        if data[pos] != 0xFF:
            pos += 1
            continue
        # Skip fill bytes 0xFF
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1

        if marker == 0xD9:  # EOI
            return pos, has_mpf
        if marker == 0x00 or (0xD0 <= marker <= 0xD7) or marker == 0x01:
            continue
        if marker == 0xDA:  # SOS: entropy-coded scan follows until real marker (not FF00 or RSTn)
            if pos + 2 > n:
                return None, has_mpf
            seg_len = int.from_bytes(data[pos : pos + 2], "big")
            pos += seg_len
            while pos + 1 < n:
                idx = data.find(b"\xff", pos)
                if idx == -1 or idx + 1 >= n:
                    return None, has_mpf
                nxt = data[idx + 1]
                if nxt == 0x00 or (0xD0 <= nxt <= 0xD7) or nxt == 0xFF:
                    pos = idx + 2
                    continue
                if nxt == 0xD9:  # Real EOI
                    return idx + 2, has_mpf
                # Another segment marker (e.g. DHT/DRI/SOS in progressive JPEG)
                pos = idx
                break
            continue

        if pos + 2 > n:
            return None, has_mpf
        seg_len = int.from_bytes(data[pos : pos + 2], "big")
        if seg_len < 2 or pos + seg_len > n:
            return None, has_mpf
        if marker == 0xE2:  # APP2 -> check for MPF (Multi-Picture Format)
            seg_payload = data[pos + 2 : pos + min(seg_len, 16)]
            if seg_payload.startswith(b"MPF\x00"):
                has_mpf = True
        pos += seg_len
    return None, has_mpf


def _extract_exif_fields(img: Image.Image) -> tuple[int, str | None, bool, str | None, str | None]:
    """Return (orientation, capture_date, has_gps, gps_summary, marker_in_exif)."""
    orientation = 1
    capture_date: str | None = None
    has_gps = False
    gps_summary: str | None = None
    found_marker: str | None = None

    try:
        exif = img.getexif()
    except Exception:
        return orientation, capture_date, has_gps, gps_summary, found_marker

    if not exif:
        return orientation, capture_date, has_gps, gps_summary, found_marker

    tag_map = {ExifTags.TAGS.get(k, str(k)): v for k, v in exif.items()}
    if "Orientation" in tag_map and isinstance(tag_map["Orientation"], int):
        orientation = tag_map["Orientation"]
    capture_date = tag_map.get("DateTimeOriginal") or tag_map.get("DateTime")
    if isinstance(capture_date, bytes):
        capture_date = capture_date.decode("utf-8", errors="ignore").strip("\x00 ")

    # Check EXIF IFD (34665) for DateTimeOriginal / UserComment
    try:
        exif_ifd = exif.get_ifd(0x8769)
        if exif_ifd:
            if 0x9003 in exif_ifd:  # DateTimeOriginal
                val = exif_ifd[0x9003]
                capture_date = val.decode("utf-8", errors="ignore") if isinstance(val, bytes) else str(val)
            if 0x9286 in exif_ifd:  # UserComment
                uc = exif_ifd[0x9286]
                uc_str = uc.decode("utf-8", errors="ignore") if isinstance(uc, bytes) else str(uc)
                for m in _ALL_MARKERS:
                    if m in uc_str:
                        found_marker = m
    except Exception:
        pass

    # Check ImageDescription / Software for marker
    for key in ("ImageDescription", "Software"):
        val = tag_map.get(key)
        if val:
            s = val.decode("utf-8", errors="ignore") if isinstance(val, bytes) else str(val)
            for m in _ALL_MARKERS:
                if m in s:
                    found_marker = m

    # Check GPS IFD (34853)
    try:
        gps_ifd = exif.get_ifd(0x8825)
        if gps_ifd and (2 in gps_ifd or 4 in gps_ifd):
            has_gps = True
            gps_summary = f"{gps_ifd.get(1, '')}{gps_ifd.get(2, '')},{gps_ifd.get(3, '')}{gps_ifd.get(4, '')}"
    except Exception:
        pass

    return orientation, capture_date, has_gps, gps_summary, found_marker


def probe_photo(path: Path) -> MediaProbeInfo:
    """Inspect a local photo for format, EXIF/XMP/ICC, Motion Photo, Ultra HDR, MPF, panorama."""
    size_bytes = path.stat().st_size if path.exists() else 0
    info = MediaProbeInfo(media_type=MediaType.PHOTO, size_bytes=size_bytes)
    if size_bytes == 0:
        info.corrupt = True
        info.error = "Zero-byte file"
        return info

    raw_bytes = path.read_bytes()

    # Check JPEG segment structure and trailing data (crucial for V-7 zero false negatives)
    is_jpeg_bytes = raw_bytes[:2] == b"\xff\xd8"
    if is_jpeg_bytes:
        eoi_end, has_mpf = _find_jpeg_eoi_offset(raw_bytes)
        if has_mpf:
            info.has_depth_or_mpf = True
        if eoi_end is not None:
            trailing = len(raw_bytes) - eoi_end
            info.trailing_bytes = trailing
            if trailing > 512:
                info.has_trailing_data = True
                tail = raw_bytes[eoi_end : eoi_end + 65536]
                if b"ftyp" in tail or b"MotionPhoto_Data" in tail:
                    info.is_motion_photo = True
                if b"\xff\xd8" in tail:
                    # Secondary embedded JPEG after EOI (gain map / depth / MPF)
                    info.has_depth_or_mpf = True

    # Scan header/metadata regions (first 512 KB + last 64 KB) for XMP/vendor signatures
    scan_slice = raw_bytes[: 512 * 1024] + (raw_bytes[-65536:] if len(raw_bytes) > 512 * 1024 else b"")
    if b"<x:xmpmeta" in scan_slice or b"http://ns.adobe.com/xap/" in scan_slice:
        info.has_xmp = True
    if any(pat in scan_slice for pat in _MOTION_PHOTO_PATTERNS):
        info.is_motion_photo = True
    if any(pat in scan_slice for pat in _ULTRA_HDR_PATTERNS):
        info.is_ultra_hdr = True
    if any(pat in scan_slice for pat in _DEPTH_PATTERNS):
        info.has_depth_or_mpf = True
        info.has_explicit_depth = True
    if any(pat in scan_slice for pat in _PANORAMA_PATTERNS):
        info.is_panorama_360 = True

    for m in _ALL_MARKERS:
        if m.encode("ascii") in scan_slice:
            info.processed_marker = m
            break

    # Decode via Pillow to validate integrity, dimensions, EXIF, ICC
    try:
        with Image.open(path) as img:
            img.load()
            info.width, info.height = img.size
            info.format_name = (img.format or "").upper()
            info.color_mode = img.mode
            info.has_icc_profile = bool(img.info.get("icc_profile"))
            if img.info.get("xmp"):
                info.has_xmp = True
            orient, cap_date, has_gps, gps_sum, exif_marker = _extract_exif_fields(img)
            info.orientation = orient
            info.capture_date = cap_date
            info.has_gps = has_gps
            info.gps_summary = gps_sum
            if exif_marker and not info.processed_marker:
                info.processed_marker = exif_marker
            # Check pillow-heif auxiliary images (gain maps / depth maps in HEIC)
            if img.info.get("depth_images"):
                info.has_depth_or_mpf = True
                info.has_explicit_depth = True
            elif img.info.get("primary") is False:
                info.has_depth_or_mpf = True
            if img.info.get("hdr_gain_map"):
                info.is_ultra_hdr = True
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        info.corrupt = True
        info.error = f"Image decode failed: {exc}"

    return info


def _parse_rational(val: str | None) -> float:
    if not val or val in ("0/0", "N/A"):
        return 0.0
    if "/" in val:
        num, den = val.split("/", 1)
        try:
            d = float(den)
            return float(num) / d if d != 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return float(val)
    except ValueError:
        return 0.0


def _extract_rotation(vstream: dict[str, Any]) -> int:
    tags = vstream.get("tags") or {}
    if "rotate" in tags:
        try:
            return int(float(tags["rotate"])) % 360
        except ValueError:
            pass
    for sd in vstream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return int(round(float(sd["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    return 0


def _extract_bit_depth(vstream: dict[str, Any]) -> int:
    bpc = vstream.get("bits_per_raw_sample")
    if bpc and str(bpc).isdigit():
        return int(bpc)
    pix = (vstream.get("pix_fmt") or "").lower()
    if any(tok in pix for tok in ("10le", "10be", "p010")):
        return 10
    if any(tok in pix for tok in ("12le", "12be", "p012")):
        return 12
    return 8


_BENIGN_DATA_CODEC_TAGS = frozenset(
    {"mett", "mebx", "meta", "tmcd", "gpmd", "rtmd", "camm", "fdsc"}
)
_BENIGN_DATA_HANDLER_TOKENS = (
    "meta",
    "timecode",
    "android",
    "gopro",
    "camera",
    "sensor",
    "gyro",
    "imu",
    "gps",
)
_ISO6709_RE = re.compile(
    r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?(?:CRS[^/]*)?/?$",
    re.IGNORECASE,
)


def _is_benign_camera_data_stream(stream: dict[str, Any]) -> bool:
    """Return True for standard phone/action-camera telemetry or timecode data tracks.

    Google Pixel (``mett`` / ``MetaHandle``), Apple (``mebx`` / ``Core Media Metadata``),
    GoPro (``gpmd``), Sony (``rtmd``), and timecode (``tmcd``) tracks are present in every
    regular camera video and are safe to drop during re-encoding while keeping container
    date/GPS metadata intact.
    """
    tag = str(stream.get("codec_tag_string") or "").strip().lower()
    if tag in _BENIGN_DATA_CODEC_TAGS:
        return True
    tags = stream.get("tags") or {}
    handler = str(tags.get("handler_name") or tags.get("HANDLER_NAME") or "").lower()
    return any(tok in handler for tok in _BENIGN_DATA_HANDLER_TOKENS)


def parse_ffprobe_json(payload: dict[str, Any], size_bytes: int) -> MediaProbeInfo:
    """Pure parser for ffprobe JSON output (unit-testable without invoking ffprobe)."""
    info = MediaProbeInfo(media_type=MediaType.VIDEO, size_bytes=size_bytes)
    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []
    info.raw_metadata = payload

    try:
        info.duration_sec = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        info.duration_sec = 0.0
    try:
        info.overall_bitrate_bps = int(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        info.overall_bitrate_bps = 0

    fmt_tags = {k.lower(): str(v) for k, v in (fmt.get("tags") or {}).items()}
    info.creation_time = fmt_tags.get("creation_time")
    info.location_tag = (
        fmt_tags.get("location")
        or fmt_tags.get("location-eng")
        or fmt_tags.get("com.apple.quicktime.location.iso6709")
    )
    comment = fmt_tags.get("comment") or fmt_tags.get("description") or ""
    for m in _ALL_MARKERS:
        if m in comment:
            info.processed_marker = m
            break

    # Slow-motion metadata checks in format tags
    for k, v in fmt_tags.items():
        if any(tok in k for tok in ("capture.fps", "slowmotion", "smta", "speed")):
            if "fps" in k:
                try:
                    if float(v) >= 100.0:
                        info.is_slow_motion = True
                except ValueError:
                    pass
            else:
                info.is_slow_motion = True

    video_streams = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    data_streams = [s for s in streams if s.get("codec_type") == "data"]
    sub_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    info.video_stream_count = len(video_streams)
    info.audio_stream_count = len(audio_streams)
    info.data_stream_count = len(data_streams)
    info.unknown_data_stream_count = sum(
        1 for s in data_streams if not _is_benign_camera_data_stream(s)
    )
    info.subtitle_stream_count = len(sub_streams)

    if not video_streams:
        info.corrupt = True
        info.error = "No video stream found"
        return info

    vs = video_streams[0]
    info.width = int(vs.get("width") or 0)
    info.height = int(vs.get("height") or 0)
    info.video_codec = (vs.get("codec_name") or "").lower()
    if audio_streams:
        info.audio_codec = (audio_streams[0].get("codec_name") or "").lower()
    try:
        info.video_bitrate_bps = int(vs.get("bit_rate") or 0)
    except (TypeError, ValueError):
        info.video_bitrate_bps = 0
    if info.video_bitrate_bps == 0 and info.overall_bitrate_bps > 0:
        info.video_bitrate_bps = info.overall_bitrate_bps

    r_fps = _parse_rational(vs.get("r_frame_rate"))
    avg_fps = _parse_rational(vs.get("avg_frame_rate"))
    info.fps = avg_fps if avg_fps > 0 else r_fps
    if r_fps > 0 and avg_fps > 0 and abs(r_fps - avg_fps) / max(r_fps, avg_fps) > 0.05:
        info.is_vfr = True
    if info.fps >= 100.0:
        info.is_slow_motion = True

    info.rotation = _extract_rotation(vs)
    info.pix_fmt = (vs.get("pix_fmt") or "").lower()
    info.bit_depth = _extract_bit_depth(vs)
    info.color_primaries = (vs.get("color_primaries") or "").lower()
    info.color_transfer = (vs.get("color_transfer") or "").lower()
    info.color_space = (vs.get("color_space") or "").lower()

    # Check side data for Dolby Vision, HDR10+, HDR10 mastering display & MaxCLL
    side_data = vs.get("side_data_list") or []
    has_dovi = False
    has_hdr10_plus = False
    codec_tag = (vs.get("codec_tag_string") or "").lower()
    if codec_tag in ("dvhe", "dvh1", "dvav", "dva1"):
        has_dovi = True

    for sd in side_data:
        sd_type = str(sd.get("side_data_type") or "").lower()
        if "dovi" in sd_type or "dolby vision" in sd_type:
            has_dovi = True
        if "hdr10+" in sd_type or "smpte2094" in sd_type or "dynamic hdr" in sd_type:
            has_hdr10_plus = True
        if "mastering display" in sd_type:
            info.master_display = _format_master_display(sd)
        if "content light level" in sd_type:
            max_c = sd.get("max_content")
            max_a = sd.get("max_average")
            if max_c is not None and max_a is not None:
                info.max_cll = f"{max_c},{max_a}"

    if has_dovi:
        info.is_hdr = True
        info.hdr_format = "Dolby Vision"
    elif has_hdr10_plus:
        info.is_hdr = True
        info.hdr_format = "HDR10+"
    elif info.color_transfer in ("smpte2084", "smpte428"):
        info.is_hdr = True
        info.hdr_format = "HDR10"
    elif info.color_transfer == "arib-std-b67":
        info.is_hdr = True
        info.hdr_format = "HLG"
    elif info.bit_depth >= 10 and info.color_primaries == "bt2020":
        info.is_hdr = True
        info.hdr_format = "HDR10"

    if not info.creation_time:
        vtags = {k.lower(): str(v) for k, v in (vs.get("tags") or {}).items()}
        info.creation_time = vtags.get("creation_time")

    return info


def _format_master_display(sd: dict[str, Any]) -> str | None:
    """Convert ffprobe mastering display side-data into x265 master-display format."""
    required = ("green_x", "green_y", "blue_x", "blue_y", "red_x", "red_y", "white_point_x", "white_point_y", "max_luminance", "min_luminance")
    if not all(k in sd for k in required):
        return None
    try:
        def chroma(k: str) -> int:
            return int(round(_parse_rational(str(sd[k])) * 50000))

        def lum(k: str) -> int:
            return int(round(_parse_rational(str(sd[k])) * 10000))

        return (
            f"G({chroma('green_x')},{chroma('green_y')})"
            f"B({chroma('blue_x')},{chroma('blue_y')})"
            f"R({chroma('red_x')},{chroma('red_y')})"
            f"WP({chroma('white_point_x')},{chroma('white_point_y')})"
            f"L({lum('max_luminance')},{lum('min_luminance')})"
        )
    except (TypeError, ValueError):
        return None


def probe_video(path: Path, ffprobe_path: Path | None = None) -> MediaProbeInfo:
    """Run ffprobe -show_streams -show_format -of json on a video file."""
    size_bytes = path.stat().st_size if path.exists() else 0
    if size_bytes == 0:
        return MediaProbeInfo(
            media_type=MediaType.VIDEO, size_bytes=0, corrupt=True, error="Zero-byte file"
        )
    exe = ffprobe_path
    if exe is None:
        res = resolve_tool("ffprobe")
        if res.path is None:
            return MediaProbeInfo(
                media_type=MediaType.VIDEO,
                size_bytes=size_bytes,
                corrupt=True,
                error="ffprobe binary not found",
            )
        exe = res.path

    cmd = [
        str(exe),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_streams",
        "-show_format",
        str(path),
    ]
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
    except (OSError, subprocess.TimeoutExpired) as exc:
        return MediaProbeInfo(
            media_type=MediaType.VIDEO,
            size_bytes=size_bytes,
            corrupt=True,
            error=f"ffprobe failed: {exc}",
        )

    if proc.returncode != 0 or not proc.stdout.strip():
        return MediaProbeInfo(
            media_type=MediaType.VIDEO,
            size_bytes=size_bytes,
            corrupt=True,
            error=proc.stderr.strip() or f"ffprobe exit {proc.returncode}",
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return MediaProbeInfo(
            media_type=MediaType.VIDEO,
            size_bytes=size_bytes,
            corrupt=True,
            error=f"Invalid ffprobe JSON: {exc}",
        )

    return parse_ffprobe_json(payload, size_bytes)


def probe_media(path: Path, ffprobe_path: Path | None = None) -> MediaProbeInfo:
    """Dispatch media probing based on file extension."""
    mtype = classify_extension(path.name)
    if mtype == MediaType.RAW:
        return MediaProbeInfo(
            media_type=MediaType.RAW,
            size_bytes=path.stat().st_size if path.exists() else 0,
        )
    if mtype == MediaType.PHOTO:
        return probe_photo(path)
    if mtype == MediaType.VIDEO:
        return probe_video(path, ffprobe_path=ffprobe_path)
    return MediaProbeInfo(
        media_type=MediaType.UNKNOWN,
        size_bytes=path.stat().st_size if path.exists() else 0,
        error="Unsupported extension",
    )


def _parse_iso6709(val: str) -> tuple[float, float, float | None] | None:
    cleaned = re.sub(r"\s+", "", val)
    m = _ISO6709_RE.match(cleaned)
    if not m:
        return None
    try:
        lat = float(m.group(1))
        lon = float(m.group(2))
        alt = float(m.group(3)) if m.group(3) is not None else None
        return lat, lon, alt
    except ValueError:
        return None


def extract_gps_match(a: str | None, b: str | None) -> bool:
    """Compare ISO 6709 location tags numerically (tolerating FFmpeg zero-padding & +000.000 alt)."""
    if not a:
        return True
    if not b:
        return False
    pa = _parse_iso6709(a)
    pb = _parse_iso6709(b)
    if pa is not None and pb is not None:
        lat_a, lon_a, alt_a = pa
        lat_b, lon_b, alt_b = pb
        if abs(lat_a - lat_b) > 1e-4 or abs(lon_a - lon_b) > 1e-4:
            return False
        if alt_a is not None and alt_b is not None and abs(alt_a - alt_b) > 0.5:
            return False
        if alt_a is None and alt_b is not None and abs(alt_b) > 0.5:
            return False
        return True
    na = re.sub(r"\s+", "", a).rstrip("/")
    nb = re.sub(r"\s+", "", b).rstrip("/")
    return na == nb
