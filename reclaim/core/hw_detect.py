"""Hardware GPU and CPU encoder probing, caching, and Auto selection (FR-50, FR-51)."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from reclaim.core.encoders import ALL_VIDEO_BACKENDS, BACKENDS_BY_NAME, VideoEncoderBackend
from reclaim.core.profiles import CompressionProfile
from reclaim.core.tools import app_cache_dir, resolve_tool
from reclaim.core.types import EncoderMode, MediaProbeInfo

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class EncoderProbeResult:
    encoder_name: str
    family: str
    codec: str
    display_name: str
    is_gpu: bool
    listed: bool
    works: bool
    error: str = ""
    probe_ms: float = 0.0


@dataclass
class HardwareProbeReport:
    ffmpeg_path: str
    probed_at: float
    results: list[EncoderProbeResult] = field(default_factory=list)
    from_cache: bool = False

    @property
    def working_gpu_encoders(self) -> list[EncoderProbeResult]:
        return [r for r in self.results if r.is_gpu and r.works]

    @property
    def working_cpu_encoders(self) -> list[EncoderProbeResult]:
        return [r for r in self.results if not r.is_gpu and r.works]

    def works(self, encoder_name: str) -> bool:
        return any(r.encoder_name == encoder_name and r.works for r in self.results)

    def working_names(self) -> list[str]:
        return [r.encoder_name for r in self.results if r.works]

    def summary_reason(self, codec: str = "hevc") -> str:
        for r in self.results:
            if r.codec == codec and r.works:
                if r.is_gpu:
                    return f"{r.display_name} detected"
                return f"{r.display_name} (no working GPU {codec.upper()} encoder detected)"
        return f"No working {codec.upper()} encoder detected"


def list_ffmpeg_encoders(ffmpeg_path: Path) -> set[str]:
    """Run `ffmpeg -hide_banner -encoders` and return the set of listed video encoders."""
    try:
        proc = subprocess.run(
            [str(ffmpeg_path), "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if proc.returncode != 0:
        return set()
    encoders: set[str] = set()
    for line in proc.stdout.splitlines():
        s = line.strip()
        # Video encoder lines begin with 'V' (6-char flags field followed by encoder name)
        if len(s) > 8 and s[0] == "V":
            parts = s.split()
            if len(parts) >= 2:
                encoders.add(parts[1])
    return encoders


def _cache_file_path() -> Path:
    return app_cache_dir() / "hw_probe_cache.json"


def _ffmpeg_fingerprint(ffmpeg_path: Path) -> dict[str, object]:
    st = ffmpeg_path.stat()
    return {
        "path": str(ffmpeg_path.resolve()),
        "size": st.st_size,
        "mtime": int(st.st_mtime),
    }


def _load_cached_probe(ffmpeg_path: Path) -> HardwareProbeReport | None:
    cache_path = _cache_file_path()
    if not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if data.get("fingerprint") != _ffmpeg_fingerprint(ffmpeg_path):
            return None
        results = [EncoderProbeResult(**item) for item in data.get("results", [])]
        return HardwareProbeReport(
            ffmpeg_path=str(ffmpeg_path),
            probed_at=float(data.get("probed_at", 0.0)),
            results=results,
            from_cache=True,
        )
    except Exception:
        return None


def _save_cached_probe(ffmpeg_path: Path, report: HardwareProbeReport) -> None:
    cache_path = _cache_file_path()
    payload = {
        "fingerprint": _ffmpeg_fingerprint(ffmpeg_path),
        "probed_at": report.probed_at,
        "results": [asdict(r) for r in report.results],
    }
    try:
        cache_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass


def probe_encoders(
    ffmpeg_path: Path | None = None,
    *,
    use_cache: bool = True,
    force_reprobe: bool = False,
) -> HardwareProbeReport:
    """FR-50: List encoders and run a real tiny test encode for every candidate."""
    exe = ffmpeg_path
    if exe is None:
        res = resolve_tool("ffmpeg")
        if res.path is None:
            return HardwareProbeReport(ffmpeg_path="", probed_at=time.time(), results=[])
        exe = res.path

    if use_cache and not force_reprobe:
        cached = _load_cached_probe(exe)
        if cached is not None:
            return cached

    listed = list_ffmpeg_encoders(exe)
    results: list[EncoderProbeResult] = []
    for backend in ALL_VIDEO_BACKENDS:
        is_listed = backend.encoder_name in listed
        if not is_listed:
            results.append(
                EncoderProbeResult(
                    encoder_name=backend.encoder_name,
                    family=backend.family,
                    codec=backend.codec,
                    display_name=backend.display_name,
                    is_gpu=backend.is_gpu,
                    listed=False,
                    works=False,
                    error="Not listed in this ffmpeg build",
                )
            )
            continue

        t0 = time.perf_counter()
        cmd = backend.build_probe_args(exe)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15.0,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            ok = proc.returncode == 0
            err = "" if ok else (proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else f"exit {proc.returncode}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            ok = False
            err = str(exc)

        results.append(
            EncoderProbeResult(
                encoder_name=backend.encoder_name,
                family=backend.family,
                codec=backend.codec,
                display_name=backend.display_name,
                is_gpu=backend.is_gpu,
                listed=True,
                works=ok,
                error=err,
                probe_ms=round(elapsed_ms, 1),
            )
        )

    report = HardwareProbeReport(ffmpeg_path=str(exe), probed_at=time.time(), results=results)
    if use_cache:
        _save_cached_probe(exe, report)
    return report


def select_video_backend(
    hw: HardwareProbeReport,
    profile: CompressionProfile,
    probe: MediaProbeInfo | None = None,
) -> tuple[VideoEncoderBackend, VideoEncoderBackend | None, str]:
    """Choose the best working backend + CPU fallback and a human-readable reason (FR-21, FR-27, FR-28, FR-51)."""
    codec = profile.video_codec.lower()
    if codec == "av1" and not profile.allow_av1:
        codec = "hevc"

    # CPU fallback backend for the requested codec
    cpu_candidates = [
        BACKENDS_BY_NAME[r.encoder_name]
        for r in hw.results
        if not r.is_gpu and r.codec == codec and r.works and r.encoder_name in BACKENDS_BY_NAME
    ]
    cpu_fallback = cpu_candidates[0] if cpu_candidates else None

    # HDR10 with mastering-display / MaxCLL requires validated GPU passthrough or CPU x265 (FR-27)
    is_hdr10_metadata = bool(
        probe
        and probe.is_hdr
        and profile.include_hdr
        and probe.hdr_format in ("HDR10", "HDR10+")
        and (probe.master_display or probe.max_cll)
    )

    # Manual encoder override (Advanced view)
    if profile.manual_encoder and profile.manual_encoder in BACKENDS_BY_NAME:
        cand = BACKENDS_BY_NAME[profile.manual_encoder]
        if cand.codec == "av1" and not profile.allow_av1:
            raise ValueError("AV1 encoder selected without allow_av1 enabled.")
        if hw.works(cand.encoder_name):
            if is_hdr10_metadata and cand.is_gpu and not cand.supports_hdr10_passthrough:
                if cpu_fallback:
                    return (
                        cpu_fallback,
                        None,
                        f"Using {cpu_fallback.display_name} to preserve HDR10 mastering metadata",
                    )
            return cand, (cpu_fallback if cand.is_gpu else None), f"Manual selection: {cand.display_name}"

    if profile.encoder_mode == EncoderMode.CPU:
        if cpu_fallback:
            return cpu_fallback, None, f"CPU mode selected: {cpu_fallback.display_name}"
        raise RuntimeError(f"No working CPU encoder available for codec '{codec}'.")

    # GPU candidates in FR-51 preference order (NVENC -> QSV -> AMF -> VAAPI)
    gpu_candidates = [
        BACKENDS_BY_NAME[r.encoder_name]
        for r in hw.results
        if r.is_gpu and r.codec == codec and r.works and r.encoder_name in BACKENDS_BY_NAME
    ]

    if is_hdr10_metadata:
        gpu_candidates = [b for b in gpu_candidates if b.supports_hdr10_passthrough]
        if not gpu_candidates and cpu_fallback:
            return (
                cpu_fallback,
                None,
                f"{cpu_fallback.display_name} (CPU required for HDR10 static metadata passthrough)",
            )

    if gpu_candidates:
        chosen = gpu_candidates[0]
        return chosen, cpu_fallback, f"{chosen.display_name} detected"

    if profile.encoder_mode == EncoderMode.GPU:
        # User asked for GPU, none available -> still provide clear fallback if CPU exists?
        # Requirement FR-21: Auto falls back to CPU; GPU mode should fail loudly or explain missing GPU.
        raise RuntimeError(
            f"GPU encoding requested, but no working GPU encoder was found for '{codec}'. "
            "Switch to Auto or CPU mode, or update your graphics driver."
        )

    if cpu_fallback:
        return (
            cpu_fallback,
            None,
            f"{cpu_fallback.display_name} (no working GPU {codec.upper()} encoder found)",
        )
    raise RuntimeError(f"No working video encoder available for codec '{codec}'.")
