"""Per-file skip rules with recorded reasons (FR-23, FR-27, Section 9.2 C3)."""

from __future__ import annotations

import time

from reclaim.core.profiles import CompressionProfile, PresetsCatalog, load_presets_catalog
from reclaim.core.types import CloudPolicy, MediaProbeInfo, MediaType, RemoteFile, SkipReason


def evaluate_pre_pull_skip(
    remote_file: RemoteFile,
    profile: CompressionProfile,
    *,
    now: float | None = None,
    already_in_db: bool = False,
) -> SkipReason | None:
    """Fast skip checks that can run BEFORE pulling the file from the phone."""
    ts = now if now is not None else time.time()

    if remote_file.media_type == MediaType.RAW:
        return SkipReason.RAW_FORMAT
    if remote_file.media_type == MediaType.UNKNOWN:
        return SkipReason.UNSUPPORTED_FORMAT
    if remote_file.size <= 0:
        return SkipReason.ZERO_BYTE
    if not profile.allow_reprocess and (already_in_db or remote_file.already_processed):
        return SkipReason.ALREADY_PROCESSED

    # Recently modified / still being written (FR-23, default 10 min)
    if profile.recent_modify_minutes > 0 and remote_file.mtime > 0:
        age_sec = ts - remote_file.mtime
        if age_sec < profile.recent_modify_minutes * 60:
            return SkipReason.RECENTLY_MODIFIED

    # Cloud settle window (Section 9.2 C3: default 3 days when Backup-first policy active)
    if (
        profile.cloud_policy == CloudPolicy.BACKUP_FIRST
        and profile.settle_window_days > 0
        and remote_file.mtime > 0
    ):
        age_sec = ts - remote_file.mtime
        if age_sec < profile.settle_window_days * 86400:
            return SkipReason.SETTLE_WINDOW

    # Photos under minimum size (FR-23, default 300 KB)
    if remote_file.media_type == MediaType.PHOTO and remote_file.size < profile.min_photo_size_bytes:
        return SkipReason.BELOW_MIN_SIZE

    return None


def _resolution_bucket(width: int, height: int) -> str:
    short_edge = min(width, height)
    if short_edge >= 1800:
        return "2160p"
    if short_edge >= 1200:
        return "1440p"
    if short_edge >= 900:
        return "1080p"
    return "720p"


def _is_video_already_efficient(
    probe: MediaProbeInfo,
    profile: CompressionProfile,
    catalog: PresetsCatalog,
) -> bool:
    """Check if video bitrate is already below efficiency threshold for its resolution/codec."""
    if probe.video_bitrate_bps <= 0 or probe.width <= 0 or probe.height <= 0:
        return False
    # If Aggressive preset downscales the resolution, do not skip based on original resolution bitrate
    short_edge = min(probe.width, probe.height)
    if profile.video_max_height > 0 and short_edge > profile.video_max_height:
        return False

    bucket = _resolution_bucket(probe.width, probe.height)
    codec_key = "hevc" if probe.video_codec in ("hevc", "h265", "av1", "vp9") else "h264"
    threshold_kbps = catalog.bitrate_thresholds_kbps.get(f"{bucket}_{codec_key}")
    if threshold_kbps is None:
        return False
    actual_kbps = probe.video_bitrate_bps / 1000.0
    return actual_kbps < threshold_kbps


def evaluate_post_probe_skip(
    probe: MediaProbeInfo,
    profile: CompressionProfile,
    catalog: PresetsCatalog | None = None,
) -> SkipReason | None:
    """Full skip checks after local probing (EXIF/XMP/ffprobe)."""
    if probe.media_type == MediaType.RAW:
        return SkipReason.RAW_FORMAT
    if probe.media_type == MediaType.UNKNOWN:
        return SkipReason.UNSUPPORTED_FORMAT
    if probe.size_bytes <= 0:
        return SkipReason.ZERO_BYTE
    if probe.corrupt:
        return SkipReason.UNREADABLE_OR_CORRUPT
    if not profile.allow_reprocess and probe.processed_marker:
        return SkipReason.ALREADY_PROCESSED

    if probe.media_type == MediaType.PHOTO:
        if probe.size_bytes < profile.min_photo_size_bytes:
            return SkipReason.BELOW_MIN_SIZE
        if probe.is_motion_photo:
            return SkipReason.MOTION_PHOTO
        if probe.is_ultra_hdr and not profile.include_ultra_hdr_photos:
            return SkipReason.ULTRA_HDR_GAIN_MAP
        # Android Ultra HDR JPEGs store the gain map in an MPF APP2 + trailing secondary JPEG;
        # when the user explicitly opts in, waive MPF/trailing checks unless an explicit depth map exists.
        allow_uhdr_aux = (
            probe.is_ultra_hdr
            and profile.include_ultra_hdr_photos
            and not probe.has_explicit_depth
        )
        if probe.has_depth_or_mpf and not allow_uhdr_aux:
            return SkipReason.DEPTH_OR_MPF
        if probe.has_trailing_data and not allow_uhdr_aux:
            return SkipReason.TRAILING_DATA_JPEG
        if probe.is_panorama_360:
            return SkipReason.PANORAMA_360
        return None

    if probe.media_type == MediaType.VIDEO:
        if probe.is_hdr:
            if probe.hdr_format == "Dolby Vision":
                return SkipReason.DOLBY_VISION
            if not profile.include_hdr:
                return SkipReason.HDR_VIDEO_DISABLED
            if probe.hdr_format == "HDR10+" and not profile.allow_hdr10_plus:
                return SkipReason.HDR10_PLUS_UNCONFIRMED

        if probe.is_slow_motion:
            return SkipReason.SLOW_MOTION_VIDEO

        if probe.unknown_data_stream_count > 0 and not profile.allow_drop_extra_streams:
            return SkipReason.EXTRA_DATA_STREAMS

        cat = catalog or load_presets_catalog()
        if _is_video_already_efficient(probe, profile, cat):
            return SkipReason.ALREADY_EFFICIENT

    return None


def evaluate_post_encode_skip(
    original_bytes: int,
    output_bytes: int,
    min_savings_percent: int,
) -> SkipReason | None:
    """FR-23 & Section 7.3: Output must be at least min_savings_percent smaller."""
    if original_bytes <= 0:
        return SkipReason.ZERO_BYTE
    max_allowed = original_bytes * (1.0 - min_savings_percent / 100.0)
    if output_bytes > max_allowed:
        return SkipReason.NO_GAIN
    return None
