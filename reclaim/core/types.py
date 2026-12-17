"""Shared domain types, enums, and dataclasses for Reclaim core."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class FileState(StrEnum):
    """Per-file pipeline state machine (Section 7.1)."""

    DISCOVERED = "DISCOVERED"
    SELECTED = "SELECTED"
    SKIPPED = "SKIPPED"
    PULLED = "PULLED"
    ANALYSED = "ANALYSED"
    ENCODED = "ENCODED"
    VERIFIED_LOCAL = "VERIFIED_LOCAL"
    ARCHIVED = "ARCHIVED"
    PUSHED_TEMP = "PUSHED_TEMP"
    VERIFIED_REMOTE = "VERIFIED_REMOTE"
    REPLACED = "REPLACED"
    RESCANNED = "RESCANNED"
    DONE = "DONE"
    FAILED = "FAILED"

    @property
    def is_terminal(self) -> bool:
        return self in (FileState.DONE, FileState.SKIPPED, FileState.FAILED)


class DeviceConnectionState(StrEnum):
    """ADB device connection states (FR-2)."""

    DEVICE = "device"
    UNAUTHORIZED = "unauthorized"
    AUTHORIZING = "authorizing"
    OFFLINE = "offline"
    RECOVERY = "recovery"
    NO_PERMISSIONS = "no permissions"
    UNKNOWN = "unknown"


class MediaType(StrEnum):
    PHOTO = "photo"
    VIDEO = "video"
    RAW = "raw"
    UNKNOWN = "unknown"


class CloudPolicy(StrEnum):
    """Cloud backup safety policies (Section 9.3)."""

    BACKUP_FIRST = "backup_first"
    EXPORT_ONLY = "export_only"
    ACCEPT_DUPLICATES = "accept_duplicates"


class EncoderMode(StrEnum):
    AUTO = "auto"
    GPU = "gpu"
    CPU = "cpu"


class EffortLevel(StrEnum):
    FAST = "fast"
    BALANCED = "balanced"
    THOROUGH = "thorough"


class CheckState(StrEnum):
    NONE = "none"
    PARTIAL = "partial"
    ALL = "all"


class SkipReason(StrEnum):
    NO_GAIN = "no_gain"
    ALREADY_EFFICIENT = "already_efficient"
    BELOW_MIN_SIZE = "below_min_size"
    RECENTLY_MODIFIED = "recently_modified"
    ALREADY_PROCESSED = "already_processed"
    MOTION_PHOTO = "motion_photo"
    ULTRA_HDR_GAIN_MAP = "ultra_hdr_gain_map"
    DEPTH_OR_MPF = "depth_or_mpf"
    TRAILING_DATA_JPEG = "trailing_data_jpeg"
    PANORAMA_360 = "panorama_360"
    HDR_VIDEO_DISABLED = "hdr_video_disabled"
    DOLBY_VISION = "dolby_vision"
    HDR10_PLUS_UNCONFIRMED = "hdr10_plus_unconfirmed"
    EXTRA_DATA_STREAMS = "extra_data_streams"
    SLOW_MOTION_VIDEO = "slow_motion_video"
    RAW_FORMAT = "raw_format"
    ZERO_BYTE = "zero_byte"
    UNREADABLE_OR_CORRUPT = "unreadable_or_corrupt"
    SETTLE_WINDOW = "settle_window"
    SOURCE_CHANGED = "source_changed"
    UNSUPPORTED_FORMAT = "unsupported_format"


PHOTO_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".heic", ".heif", ".png", ".webp"}
)
VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".3gp", ".mkv"})
RAW_EXTENSIONS: frozenset[str] = frozenset(
    {".dng", ".raw", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf"}
)
ALL_MEDIA_EXTENSIONS: frozenset[str] = PHOTO_EXTENSIONS | VIDEO_EXTENSIONS | RAW_EXTENSIONS


def classify_extension(filename: str) -> MediaType:
    """Classify a file by its extension (case-insensitive)."""
    ext = Path(filename).suffix.lower()
    if ext in PHOTO_EXTENSIONS:
        return MediaType.PHOTO
    if ext in VIDEO_EXTENSIONS:
        return MediaType.VIDEO
    if ext in RAW_EXTENSIONS:
        return MediaType.RAW
    return MediaType.UNKNOWN


@dataclass(slots=True)
class DeviceInfo:
    serial: str
    state: DeviceConnectionState
    model: str = "Unknown"
    product: str = ""
    device_code: str = ""
    android_version: str = ""
    sdk_int: int = 0
    free_bytes_internal: int | None = None
    total_bytes_internal: int | None = None
    storage_roots: list[str] = field(default_factory=list)

    @property
    def display_name(self) -> str:
        model_clean = self.model.replace("_", " ").strip() or "Android Device"
        if self.android_version:
            return f"{model_clean} (Android {self.android_version})"
        return model_clean

    @property
    def safe_folder_id(self) -> str:
        raw = f"{self.model}-{self.serial}".strip("-")
        safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in raw)
        return safe or "unknown_device"


@dataclass(slots=True)
class RemoteFile:
    path: str
    size: int
    mtime: int
    media_type: MediaType
    folder: str = ""
    name: str = ""
    already_processed: bool = False
    skip_preview_reason: str | None = None

    def __post_init__(self) -> None:
        if not self.name or not self.folder:
            parts = self.path.rsplit("/", 1)
            if len(parts) == 2:
                self.folder = self.folder or parts[0]
                self.name = self.name or parts[1]
            else:
                self.folder = self.folder or "/"
                self.name = self.name or self.path


@dataclass(slots=True)
class FolderEntry:
    path: str
    name: str
    has_subdirs: bool = True
    is_shortcut: bool = False
    shortcut_label: str = ""


@dataclass(slots=True)
class MediaProbeInfo:
    media_type: MediaType
    size_bytes: int
    width: int = 0
    height: int = 0
    # Photo fields
    format_name: str = ""
    color_mode: str = ""
    orientation: int = 1
    capture_date: str | None = None
    has_gps: bool = False
    gps_summary: str | None = None
    has_icc_profile: bool = False
    has_xmp: bool = False
    is_motion_photo: bool = False
    is_ultra_hdr: bool = False
    has_depth_or_mpf: bool = False
    has_explicit_depth: bool = False
    has_trailing_data: bool = False
    trailing_bytes: int = 0
    is_panorama_360: bool = False
    processed_marker: str | None = None
    # Video fields
    duration_sec: float = 0.0
    video_codec: str = ""
    audio_codec: str = ""
    video_bitrate_bps: int = 0
    overall_bitrate_bps: int = 0
    fps: float = 0.0
    video_stream_count: int = 0
    audio_stream_count: int = 0
    data_stream_count: int = 0
    unknown_data_stream_count: int = 0
    subtitle_stream_count: int = 0
    rotation: int = 0
    pix_fmt: str = ""
    bit_depth: int = 8
    color_primaries: str = ""
    color_transfer: str = ""
    color_space: str = ""
    is_hdr: bool = False
    hdr_format: str = ""  # "", "HDR10", "HLG", "HDR10+", "Dolby Vision"
    master_display: str | None = None
    max_cll: str | None = None
    is_slow_motion: bool = False
    is_vfr: bool = False
    creation_time: str | None = None
    location_tag: str | None = None
    corrupt: bool = False
    error: str | None = None
    raw_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DoctorCheck:
    name: str
    ok: bool
    status: str  # "ok", "warn", "error"
    detail: str
    suggestion: str = ""


@dataclass(slots=True)
class DoctorReport:
    checks: list[DoctorCheck] = field(default_factory=list)
    platform_info: str = ""
    python_version: str = ""

    @property
    def all_critical_ok(self) -> bool:
        return all(c.status != "error" for c in self.checks)
