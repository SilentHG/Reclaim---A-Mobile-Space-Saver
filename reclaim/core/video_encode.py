"""Video encode runner with progress parsing, resource limiting, and automatic GPU->CPU fallback (FR-21, FR-54)."""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from reclaim.core.encoders import (
    EncodeProgress,
    EncodeRequest,
    EncodeResult,
    VideoEncoderBackend,
    parse_ffmpeg_progress_line,
)
from reclaim.core.hw_detect import HardwareProbeReport, select_video_backend
from reclaim.core.profiles import CompressionProfile
from reclaim.core.resource_limiter import (
    GpuMonitor,
    ProcessDutyCycleLimiter,
    WindowsJobObject,
    apply_below_normal_priority,
)
from reclaim.core.tools import resolve_tool
from reclaim.core.types import MediaProbeInfo

logger = logging.getLogger(__name__)


def _run_single_encode(
    ffmpeg_path: Path,
    backend: VideoEncoderBackend,
    req: EncodeRequest,
    *,
    gpu_monitor: GpuMonitor | None = None,
    job_object: WindowsJobObject | None = None,
    pause_event: threading.Event | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[EncodeProgress], None] | None = None,
) -> EncodeResult:
    t0 = time.perf_counter()
    req.output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = backend.build_full_args(ffmpeg_path, req)

    popen_kwargs: dict[str, object] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "shell": False,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]
    except OSError as exc:
        return EncodeResult(
            success=False,
            output_path=req.output_path,
            encoder_name=backend.encoder_name,
            elapsed_sec=time.perf_counter() - t0,
            error=f"Failed to start ffmpeg: {exc}",
            ffmpeg_cmd=cmd,
        )

    if job_object is not None:
        job_object.assign_process(proc)
    if req.profile.resources.below_normal_priority:
        apply_below_normal_priority(proc.pid)

    limiter: ProcessDutyCycleLimiter | None = None
    if gpu_monitor is not None:
        limiter = ProcessDutyCycleLimiter(
            proc.pid,
            req.profile.resources,
            gpu_monitor,
            is_gpu_encode=backend.is_gpu,
            pause_event=pause_event,
            cancel_event=cancel_event,
        )
        limiter.start()

    stderr_chunks: list[str] = []

    def _drain_stderr() -> None:
        if proc.stderr:
            for line in proc.stderr:
                stderr_chunks.append(line)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    progress = EncodeProgress()
    try:
        if proc.stdout:
            for line in proc.stdout:
                if cancel_event and cancel_event.is_set():
                    proc.terminate()
                    break
                parse_ffmpeg_progress_line(line, req.probe.duration_sec, progress)
                if progress_cb and line.startswith("progress="):
                    progress_cb(progress)
        proc.wait(timeout=30.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    finally:
        if limiter is not None:
            limiter.stop()
        stderr_thread.join(timeout=2.0)

    elapsed = time.perf_counter() - t0
    if cancel_event and cancel_event.is_set():
        req.output_path.unlink(missing_ok=True)
        return EncodeResult(
            success=False,
            output_path=req.output_path,
            encoder_name=backend.encoder_name,
            elapsed_sec=elapsed,
            error="Cancelled",
            ffmpeg_cmd=cmd,
        )

    if proc.returncode != 0 or not req.output_path.is_file() or req.output_path.stat().st_size == 0:
        err_msg = "".join(stderr_chunks).strip() or f"ffmpeg exited with code {proc.returncode}"
        req.output_path.unlink(missing_ok=True)
        return EncodeResult(
            success=False,
            output_path=req.output_path,
            encoder_name=backend.encoder_name,
            elapsed_sec=elapsed,
            error=err_msg,
            ffmpeg_cmd=cmd,
        )

    return EncodeResult(
        success=True,
        output_path=req.output_path,
        encoder_name=backend.encoder_name,
        elapsed_sec=elapsed,
        ffmpeg_cmd=cmd,
    )


def encode_video(
    input_path: Path,
    output_path: Path,
    probe: MediaProbeInfo,
    profile: CompressionProfile,
    hw_report: HardwareProbeReport,
    *,
    ffmpeg_path: Path | None = None,
    gpu_monitor: GpuMonitor | None = None,
    job_object: WindowsJobObject | None = None,
    pause_event: threading.Event | None = None,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[EncodeProgress], None] | None = None,
    force_backend: VideoEncoderBackend | None = None,
) -> EncodeResult:
    """Encode a video with automatic single CPU retry if a GPU encode fails (FR-21)."""
    exe = ffmpeg_path
    if exe is None:
        res = resolve_tool("ffmpeg")
        if res.path is None:
            return EncodeResult(
                success=False,
                output_path=output_path,
                encoder_name="none",
                error="ffmpeg binary not found",
            )
        exe = res.path

    if force_backend is not None:
        backend = force_backend
        sel_primary, cpu_fallback, _ = select_video_backend(hw_report, profile, probe)
        if cpu_fallback is None and backend.is_gpu and not sel_primary.is_gpu:
            cpu_fallback = sel_primary
    else:
        backend, cpu_fallback, _reason = select_video_backend(hw_report, profile, probe)

    per_job_threads = max(
        1,
        profile.resources.cpu_threads // max(1, profile.resources.max_concurrent_videos),
    )
    req = EncodeRequest(
        input_path=input_path,
        output_path=output_path,
        probe=probe,
        profile=profile,
        threads=per_job_threads,
        speed_cap_rate=profile.resources.speed_cap_rate,
    )

    result = _run_single_encode(
        exe,
        backend,
        req,
        gpu_monitor=gpu_monitor,
        job_object=job_object,
        pause_event=pause_event,
        cancel_event=cancel_event,
        progress_cb=progress_cb,
    )

    # FR-21: If a GPU encode fails for a file, retry that file once on CPU and record it.
    if (
        not result.success
        and backend.is_gpu
        and cpu_fallback is not None
        and not (cancel_event and cancel_event.is_set())
    ):
        logger.warning(
            "GPU encode (%s) failed for %s (%s); retrying once on CPU (%s).",
            backend.encoder_name,
            input_path.name,
            result.error,
            cpu_fallback.encoder_name,
        )
        gpu_error = result.error
        fallback_res = _run_single_encode(
            exe,
            cpu_fallback,
            req,
            gpu_monitor=gpu_monitor,
            job_object=job_object,
            pause_event=pause_event,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
        )
        fallback_res.used_cpu_fallback = True
        fallback_res.fallback_reason = f"{backend.encoder_name} failed: {gpu_error}"
        return fallback_res

    return result
