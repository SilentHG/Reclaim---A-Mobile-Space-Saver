"""Base abstractions for per-encoder ffmpeg argument builders (FR-52, FR-54)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from reclaim import __marker__
from reclaim.core.profiles import CompressionProfile
from reclaim.core.types import MediaProbeInfo


@dataclass(slots=True)
class EncodeRequest:
    input_path: Path
    output_path: Path
    probe: MediaProbeInfo
    profile: CompressionProfile
    threads: int = 4
    speed_cap_rate: float | None = None


@dataclass(slots=True)
class EncodeProgress:
    out_time_sec: float = 0.0
    percent: float = 0.0
    speed_x: float = 0.0
    fps: float = 0.0


@dataclass(slots=True)
class EncodeResult:
    success: bool
    output_path: Path
    encoder_name: str
    used_cpu_fallback: bool = False
    fallback_reason: str = ""
    elapsed_sec: float = 0.0
    error: str = ""
    ffmpeg_cmd: list[str] | None = None


def compute_expected_video_dimensions(
    width: int, height: int, max_height: int
) -> tuple[int, int]:
    """Compute target (width, height) respecting max_height on the short edge; never upscale."""
    if width <= 0 or height <= 0 or max_height <= 0:
        return width, height
    short_edge = min(width, height)
    if short_edge <= max_height:
        return width, height
    scale = max_height / float(short_edge)
    new_w = max(2, int(round(width * scale / 2.0)) * 2)
    new_h = max(2, int(round(height * scale / 2.0)) * 2)
    return new_w, new_h


def build_scale_filter(probe: MediaProbeInfo, profile: CompressionProfile) -> str | None:
    """Return an ffmpeg scale filter that caps resolution without upscaling.

    FFmpeg auto-rotates frames with 90/270-degree display matrices BEFORE applying `-vf`,
    so we use the post-rotation display dimensions to avoid squashing portrait videos.
    """
    if profile.video_max_height <= 0:
        return None
    disp_w, disp_h = (
        (probe.height, probe.width) if (probe.rotation % 180 == 90) else (probe.width, probe.height)
    )
    target_w, target_h = compute_expected_video_dimensions(
        disp_w, disp_h, profile.video_max_height
    )
    if target_w == disp_w and target_h == disp_h:
        return None
    return f"scale={target_w}:{target_h}:flags=lanczos"


def parse_ffmpeg_progress_line(
    line: str, duration_sec: float, current: EncodeProgress
) -> EncodeProgress:
    """Parse key=value lines emitted by `ffmpeg -progress pipe:1` (FR-54)."""
    if "=" not in line:
        return current
    k, v = line.strip().split("=", 1)
    if k == "out_time_us":
        try:
            current.out_time_sec = max(0.0, int(v) / 1_000_000.0)
            if duration_sec > 0:
                current.percent = min(99.9, (current.out_time_sec / duration_sec) * 100.0)
        except ValueError:
            pass
    elif k == "out_time_ms":
        # Note: ffmpeg historically emits microseconds in out_time_ms too
        try:
            sec = max(0.0, int(v) / 1_000_000.0)
            if sec > current.out_time_sec:
                current.out_time_sec = sec
                if duration_sec > 0:
                    current.percent = min(99.9, (current.out_time_sec / duration_sec) * 100.0)
        except ValueError:
            pass
    elif k == "fps":
        try:
            current.fps = float(v)
        except ValueError:
            pass
    elif k == "speed":
        s = v.rstrip("x").strip()
        try:
            current.speed_x = float(s)
        except ValueError:
            pass
    elif k == "progress" and v == "end":
        current.percent = 100.0
    return current


class VideoEncoderBackend(ABC):
    """Abstract per-encoder ffmpeg argument builder (FR-52)."""

    encoder_name: str  # e.g. "hevc_nvenc", "libx265"
    family: str        # "nvenc", "qsv", "amf", "vaapi", "cpu"
    codec: str         # "hevc", "h264", "av1"
    display_name: str
    is_gpu: bool = False
    supports_hdr10_passthrough: bool = False
    supports_hlg_passthrough: bool = False

    def build_probe_args(self, ffmpeg_path: Path) -> list[str]:
        """Minimal real test encode command (FR-50)."""
        return [
            str(ffmpeg_path),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=1280x720:rate=30",
            "-frames:v",
            "15",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            self.encoder_name,
            "-f",
            "null",
            "-",
        ]

    @abstractmethod
    def build_video_codec_args(self, req: EncodeRequest) -> list[str]:
        """Return encoder-specific `-c:v ...` and quality/preset/HDR flags."""

    def build_input_args(self, req: EncodeRequest) -> list[str]:
        """Return input args placed before `-i`, including `-readrate` speed cap (FR-58)."""
        args: list[str] = []
        if req.speed_cap_rate is not None and req.speed_cap_rate > 0:
            args.extend(["-readrate", f"{req.speed_cap_rate:g}"])
        return args

    def build_filter_args(self, req: EncodeRequest) -> list[str]:
        vf = build_scale_filter(req.probe, req.profile)
        return ["-vf", vf] if vf else []

    def build_full_args(self, ffmpeg_path: Path, req: EncodeRequest) -> list[str]:
        """Assemble the full subprocess argument list (never shell=True)."""
        args: list[str] = [
            str(ffmpeg_path),
            "-hide_banner",
            "-y",
            "-nostdin",
            "-loglevel",
            "error",
            "-progress",
            "pipe:1",
            *self.build_input_args(req),
            "-i",
            str(req.input_path),
        ]

        # Stream mapping: keep video + all audio streams; optionally keep or drop data/subtitles
        args.extend(["-map", "0:v:0"])
        if req.probe.audio_stream_count > 0:
            args.extend(["-map", "0:a"])
        if req.probe.subtitle_stream_count > 0:
            args.extend(["-map", "0:s?"])

        # Preserve source VFR frame timing with strictly monotonic DTS (Android camera MP4s
        # are slightly VFR; `vfr` prevents CFR frame duplication/drops and non-monotonic DTS).
        args.extend(["-fps_mode", "vfr"])

        # Video filters & codec args
        args.extend(self.build_filter_args(req))
        args.extend(self.build_video_codec_args(req))

        # Preserve colour signalling for both HDR (FR-27) and SDR (e.g. bt709)
        if req.probe.is_hdr and req.profile.include_hdr:
            args.extend(self._hdr_color_flags(req.probe))
        else:
            args.extend(self._sdr_color_flags(req.probe))

        # Audio handling (Section 5.1)
        if req.probe.audio_stream_count > 0:
            if req.profile.video_audio_mode == "aac":
                br = req.profile.video_audio_bitrate_kbps or 96
                args.extend(["-c:a", "aac", "-b:a", f"{br}k"])
            else:
                args.extend(["-c:a", "copy"])
        if req.probe.subtitle_stream_count > 0:
            args.extend(["-c:s", "copy"])

        # Metadata preservation (FR-24) + Reclaim processed marker (FR-26)
        args.extend(["-map_metadata", "0"])
        if req.probe.creation_time:
            args.extend(["-metadata", f"creation_time={req.probe.creation_time}"])
        if req.probe.location_tag:
            args.extend(["-metadata", f"location={req.probe.location_tag}"])
            args.extend(["-metadata", f"location-eng={req.probe.location_tag}"])
        args.extend(["-metadata", f"comment={__marker__}"])

        # Container-specific flags: keep MP4/MOV faststart, 90kHz VFR timescale & hvc1 tag
        ext = req.output_path.suffix.lower()
        if ext in (".mp4", ".mov", ".3gp"):
            args.extend(["-video_track_timescale", "90000"])
            args.extend(["-movflags", "+faststart+use_metadata_tags"])
            if self.codec == "hevc":
                args.extend(["-tag:v", "hvc1"])

        args.append(str(req.output_path))
        return args

    @staticmethod
    def _sdr_color_flags(probe: MediaProbeInfo) -> list[str]:
        invalid = {"", "unknown", "reserved", "unspecified"}
        flags: list[str] = []
        if probe.color_primaries not in invalid:
            flags.extend(["-color_primaries", probe.color_primaries])
        if probe.color_transfer not in invalid:
            flags.extend(["-color_trc", probe.color_transfer])
        if probe.color_space not in invalid:
            flags.extend(["-colorspace", probe.color_space])
        return flags

    @staticmethod
    def _hdr_color_flags(probe: MediaProbeInfo) -> list[str]:
        transfer = probe.color_transfer or ("arib-std-b67" if probe.hdr_format == "HLG" else "smpte2084")
        primaries = probe.color_primaries or "bt2020"
        space = probe.color_space or "bt2020nc"
        return [
            "-color_primaries",
            primaries,
            "-color_trc",
            transfer,
            "-colorspace",
            space,
        ]
