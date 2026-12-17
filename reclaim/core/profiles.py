"""Preset loading (TOML), compression profile validation, and dynamic savings estimation."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil
from pydantic import BaseModel, Field, model_validator

from reclaim.core.tools import resources_dir
from reclaim.core.types import CloudPolicy, EffortLevel, EncoderMode, MediaType, RemoteFile


def default_cpu_threads() -> int:
    """FR-56: CPU threads dynamically derived from host CPU cores minus 2 (minimum 1)."""
    cores = os.cpu_count() or 4
    return max(1, cores - 2)


def default_photo_workers() -> int:
    """Empirically tuned dynamic photo worker count based on CPU cores and RAM.

    Benchmarked on 24-thread / 32 GB RAM host: throughput scales steeply up to
    cores // 2 (knee at 8-12 workers = 28 photos/s, ~48 MB RSS) with diminishing
    returns beyond 12 workers.
    """
    cores = os.cpu_count() or 4
    threads = default_cpu_threads()
    try:
        ram_gb = psutil.virtual_memory().total / (1024**3)
    except Exception:
        ram_gb = 8.0
    # Reserve ~1.5 GB RAM headroom per 2 parallel full-res photo workers
    ram_cap = max(2, int(ram_gb // 1.5))
    core_sweet_spot = max(2, cores // 2)
    return max(2, min(12, threads, core_sweet_spot, ram_cap))


def recommended_video_jobs(has_gpu: bool = False) -> int:
    """Recommended concurrent video encodes based on host specs (default stays 1 per FR-53)."""
    cores = os.cpu_count() or 4
    try:
        ram_gb = psutil.virtual_memory().total / (1024**3)
    except Exception:
        ram_gb = 8.0
    if has_gpu and cores >= 8 and ram_gb >= 16.0:
        return 2
    if not has_gpu and cores >= 16 and ram_gb >= 16.0:
        return 2
    return 1


def host_specs_summary(has_gpu: bool = False) -> str:
    """Human-readable summary of auto-detected host specs and empirical tuning for the UI."""
    cores = os.cpu_count() or 4
    try:
        ram_gb = psutil.virtual_memory().total / (1024**3)
        ram_txt = f"{ram_gb:.0f} GB RAM"
    except Exception:
        ram_txt = ""
    rec_vid = recommended_video_jobs(has_gpu=has_gpu)
    parts = [
        f"{cores} CPU threads (budget: {default_cpu_threads()})",
        f"{default_photo_workers()} photo workers",
        f"1 video job (up to {rec_vid} recommended on this PC)" if rec_vid > 1 else "1 video job",
    ]
    if ram_txt:
        parts.append(ram_txt)
    return " · ".join(parts)


class ResourceLimits(BaseModel):
    """Live-adjustable host resource limits (FR-53, FR-56..FR-60)."""

    below_normal_priority: bool = True
    cpu_threads: int = Field(default_factory=default_cpu_threads, ge=1, le=256)
    gpu_usage_limit_percent: int | None = Field(default=None, ge=10, le=100)
    gpu_limit_scope: str = Field(default="total")  # "total" or "encode_engine"
    speed_cap_rate: float | None = Field(default=None, gt=0.0, le=32.0)  # None=unlimited, 8/4/2/1
    photo_rate_limit_ips: float | None = Field(default=None, gt=0.0, le=200.0)
    pause_when_gpu_busy_percent: int | None = Field(default=None, ge=20, le=100)
    pause_on_battery: bool = False
    max_concurrent_videos: int = Field(default=1, ge=1, le=8)
    max_photo_workers: int = Field(default_factory=default_photo_workers, ge=1, le=64)

    @model_validator(mode="after")
    def _cap_photo_workers(self) -> ResourceLimits:
        if self.max_photo_workers > self.cpu_threads:
            self.max_photo_workers = self.cpu_threads
        return self


class PresetDefinition(BaseModel):
    id: str
    name: str
    subtitle: str
    description: str
    photo_jpeg_quality: int = Field(ge=50, le=95)
    photo_max_long_edge: int = Field(default=0, ge=0)
    video_codec: str = "hevc"
    video_cpu_crf: int = Field(ge=14, le=45)
    video_gpu_cq: int = Field(ge=14, le=45)
    video_max_height: int = Field(default=0, ge=0)
    video_audio_mode: str = "copy"
    video_audio_bitrate_kbps: int = Field(default=0, ge=0)
    video_effort: EffortLevel = EffortLevel.BALANCED
    video_ssim_threshold: float = Field(default=0.90, ge=0.5, le=1.0)
    min_savings_percent: int = Field(default=15, ge=0, le=90)
    estimated_photo_ratio: float = Field(default=0.5, gt=0.05, le=1.0)
    estimated_video_ratio: float = Field(default=0.4, gt=0.05, le=1.0)


class CompressionProfile(BaseModel):
    """Complete compression & safety configuration for a run (persisted as JSON in SQLite)."""

    preset_id: str = "balanced"  # "light", "balanced", "aggressive", "custom"
    # Photo settings
    photo_jpeg_quality: int = Field(default=82, ge=50, le=95)
    photo_max_long_edge: int = Field(default=0, ge=0)
    photo_progressive: bool = True
    photo_chroma_subsampling: str = "4:2:0"  # "4:2:0", "4:2:2", "4:4:4"
    convert_heic_to_jpeg: bool = False  # FR-22: off by default
    # Video settings
    video_codec: str = "hevc"  # "hevc", "h264", "av1"
    video_cpu_crf: int = Field(default=26, ge=14, le=45)
    video_gpu_cq: int = Field(default=32, ge=14, le=45)
    video_max_height: int = Field(default=0, ge=0)  # 0=keep, 2160, 1440, 1080, 720
    video_audio_mode: str = "copy"  # "copy" or "aac"
    video_audio_bitrate_kbps: int = Field(default=0, ge=0)
    video_effort: EffortLevel = EffortLevel.BALANCED
    # Encoder selection
    encoder_mode: EncoderMode = EncoderMode.AUTO
    manual_encoder: str | None = None
    # Explicit opt-in Advanced flags (FR-27, FR-28, FR-29: safe defaults OFF)
    include_hdr: bool = False
    allow_hdr10_plus: bool = False
    include_ultra_hdr_photos: bool = False  # Opt-in: convert Ultra HDR / gain-map photos to SDR
    allow_av1: bool = False
    allow_drop_extra_streams: bool = False
    allow_reprocess: bool = False  # Opt-in: re-compress files already processed in an earlier run
    # Skip thresholds
    min_savings_percent: int = Field(default=15, ge=0, le=90)
    min_photo_size_bytes: int = Field(default=512000, ge=0)
    recent_modify_minutes: int = Field(default=10, ge=0)
    settle_window_days: int = Field(default=3, ge=0)
    # Verification
    verify_mode: str = "full"  # "full" or "quick"
    ssim_threshold: float = Field(default=0.95, ge=0.5, le=1.0)
    video_ssim_threshold: float = Field(default=0.90, ge=0.5, le=1.0)
    # Archive & Cloud
    archive_originals: bool = True
    archive_retention_days: int | None = None  # None = keep until deleted
    cloud_policy: CloudPolicy = CloudPolicy.BACKUP_FIRST
    cloud_attestation_confirmed: bool = False
    accept_duplicates_confirmed: bool = False
    pause_network_during_run: bool = False
    keep_device_awake: bool = False
    export_dir: str = ""
    export_push_remote_folder: str = ""
    # Retries & resources
    max_retries: int = Field(default=2, ge=0, le=5)
    resources: ResourceLimits = Field(default_factory=ResourceLimits)

    @model_validator(mode="after")
    def _enforce_safe_defaults(self) -> CompressionProfile:
        # FR-28/FR-29: AV1 requires explicit opt-in
        if self.video_codec == "av1" and not self.allow_av1:
            raise ValueError("AV1 codec requires allow_av1=True (opt-in in Advanced settings).")
        if self.preset_id in ("light", "balanced", "aggressive"):
            if self.video_codec == "av1" and not self.allow_av1:
                self.video_codec = "hevc"
        return self


@dataclass(slots=True)
class PresetsCatalog:
    presets: dict[str, PresetDefinition]
    default_preset: str
    defaults: dict[str, Any]
    bitrate_thresholds_kbps: dict[str, int]


def load_presets_catalog(path: Path | None = None) -> PresetsCatalog:
    """Load presets from resources/presets.toml (Section 5.1: must live in TOML, not code)."""
    toml_path = path or (resources_dir() / "presets.toml")
    with toml_path.open("rb") as fh:
        raw = tomllib.load(fh)
    presets: dict[str, PresetDefinition] = {}
    for pid, pdata in raw.get("presets", {}).items():
        presets[pid] = PresetDefinition(id=pid, **pdata)
    defaults = raw.get("defaults", {})
    default_id = str(defaults.get("default_preset", "balanced"))
    thresholds = {k: int(v) for k, v in raw.get("bitrate_thresholds_kbps", {}).items()}
    return PresetsCatalog(
        presets=presets,
        default_preset=default_id,
        defaults=defaults,
        bitrate_thresholds_kbps=thresholds,
    )


def profile_from_preset(preset_id: str = "balanced", catalog: PresetsCatalog | None = None) -> CompressionProfile:
    """Create a safe CompressionProfile initialized from a named TOML preset."""
    cat = catalog or load_presets_catalog()
    if preset_id not in cat.presets:
        raise KeyError(f"Unknown preset '{preset_id}'. Available: {', '.join(cat.presets)}")
    p = cat.presets[preset_id]
    return CompressionProfile(
        preset_id=p.id,
        photo_jpeg_quality=p.photo_jpeg_quality,
        photo_max_long_edge=p.photo_max_long_edge,
        video_codec=p.video_codec,
        video_cpu_crf=p.video_cpu_crf,
        video_gpu_cq=p.video_gpu_cq,
        video_max_height=p.video_max_height,
        video_audio_mode=p.video_audio_mode,
        video_audio_bitrate_kbps=p.video_audio_bitrate_kbps,
        video_effort=p.video_effort,
        min_savings_percent=p.min_savings_percent,
        min_photo_size_bytes=int(cat.defaults.get("min_photo_size_bytes", 512000)),
        recent_modify_minutes=int(cat.defaults.get("recent_modify_minutes", 10)),
        settle_window_days=int(cat.defaults.get("settle_window_days", 3)),
        ssim_threshold=float(cat.defaults.get("ssim_threshold", 0.95)),
        video_ssim_threshold=float(p.video_ssim_threshold),
    )


@dataclass
class SavingsEstimate:
    total_input_bytes: int
    estimated_output_bytes: int
    estimated_saved_bytes: int
    estimated_saved_low_bytes: int
    estimated_saved_high_bytes: int
    estimated_seconds: float
    is_measured: bool


@dataclass
class SavingsEstimator:
    """Section 5.4: estimates savings from preset ratios, then refines with measured results."""

    photo_ratio: float = 0.50
    video_ratio: float = 0.40
    photo_bytes_per_sec: float = 12 * 1024 * 1024  # ~12 MB/s initial estimate
    video_bytes_per_sec: float = 4 * 1024 * 1024   # ~4 MB/s initial estimate
    _photo_samples: list[tuple[int, int, float]] = field(default_factory=list)
    _video_samples: list[tuple[int, int, float]] = field(default_factory=list)

    @classmethod
    def from_profile(cls, profile: CompressionProfile, is_gpu: bool = False) -> SavingsEstimator:
        cat = load_presets_catalog()
        preset = cat.presets.get(profile.preset_id)
        if preset:
            p_ratio = preset.estimated_photo_ratio
            v_ratio = preset.estimated_video_ratio
        else:
            p_ratio = max(0.25, min(0.85, profile.photo_jpeg_quality / 145.0))
            v_ratio = max(0.20, min(0.80, (45 - profile.video_cpu_crf) / 38.0))
        if is_gpu:
            # Section 5.3: GPU is much faster, slightly larger output at same visual quality
            v_ratio = min(0.85, v_ratio * 1.12)
            v_speed = 18 * 1024 * 1024
        else:
            v_speed = 4 * 1024 * 1024
        return cls(photo_ratio=p_ratio, video_ratio=v_ratio, video_bytes_per_sec=v_speed)

    def record_measurement(
        self, media_type: MediaType, bytes_before: int, bytes_after: int, elapsed_sec: float
    ) -> None:
        if bytes_before <= 0 or bytes_after <= 0 or elapsed_sec <= 0:
            return
        if media_type == MediaType.PHOTO:
            self._photo_samples.append((bytes_before, bytes_after, elapsed_sec))
        elif media_type == MediaType.VIDEO:
            self._video_samples.append((bytes_before, bytes_after, elapsed_sec))

    @property
    def current_photo_ratio(self) -> float:
        if len(self._photo_samples) >= 3:
            tot_in = sum(s[0] for s in self._photo_samples)
            tot_out = sum(s[1] for s in self._photo_samples)
            if tot_in > 0:
                return max(0.05, min(1.0, tot_out / tot_in))
        return self.photo_ratio

    @property
    def current_video_ratio(self) -> float:
        if len(self._video_samples) >= 2:
            tot_in = sum(s[0] for s in self._video_samples)
            tot_out = sum(s[1] for s in self._video_samples)
            if tot_in > 0:
                return max(0.05, min(1.0, tot_out / tot_in))
        return self.video_ratio

    @property
    def current_photo_bps(self) -> float:
        if self._photo_samples:
            tot_in = sum(s[0] for s in self._photo_samples)
            tot_t = sum(s[2] for s in self._photo_samples)
            if tot_t > 0:
                return tot_in / tot_t
        return self.photo_bytes_per_sec

    @property
    def current_video_bps(self) -> float:
        if self._video_samples:
            tot_in = sum(s[0] for s in self._video_samples)
            tot_t = sum(s[2] for s in self._video_samples)
            if tot_t > 0:
                return tot_in / tot_t
        return self.video_bytes_per_sec

    def estimate_files(self, files: list[RemoteFile]) -> SavingsEstimate:
        photo_in = sum(f.size for f in files if f.media_type == MediaType.PHOTO)
        video_in = sum(f.size for f in files if f.media_type == MediaType.VIDEO)
        total_in = photo_in + video_in

        est_out = int(photo_in * self.current_photo_ratio + video_in * self.current_video_ratio)
        est_saved = max(0, total_in - est_out)
        # Provide an honest range (±20% around estimate, tighter when measured)
        measured = len(self._photo_samples) >= 3 or len(self._video_samples) >= 2
        spread = 0.12 if measured else 0.25
        low = max(0, int(est_saved * (1.0 - spread)))
        high = min(total_in, int(est_saved * (1.0 + spread)))
        est_sec = (photo_in / self.current_photo_bps) + (video_in / self.current_video_bps)
        return SavingsEstimate(
            total_input_bytes=total_in,
            estimated_output_bytes=est_out,
            estimated_saved_bytes=est_saved,
            estimated_saved_low_bytes=low,
            estimated_saved_high_bytes=high,
            estimated_seconds=est_sec,
            is_measured=measured,
        )
