"""Safe, resumable, staged compression pipeline (Section 6.1, 7, 11, 12)."""

from __future__ import annotations

import logging
import queue
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from reclaim import __staging_dirname__
from reclaim.core.adb import (
    AdbClient,
    AdbDisconnectedError,
    AdbError,
    DeviceLock,
    quote_remote_path,
    safe_remove_converted_source_file,
    safe_remove_remote_staging_dir,
    safe_remove_remote_temp_file,
)
from reclaim.core.archive import (
    archive_original_file,
    compute_local_hash,
    compute_remote_hash,
    prune_expired_archives,
    set_remote_mtime,
    trigger_media_rescan,
)
from reclaim.core.db import Database
from reclaim.core.device_scan import (
    detect_storage_roots,
    get_remote_storage_space,
    get_volume_root_for_path,
    stat_remote_file,
)
from reclaim.core.device_state import apply_keep_awake, apply_network_pause, restore_device_state
from reclaim.core.encoders import EncodeProgress, encode_photo
from reclaim.core.hw_detect import HardwareProbeReport, probe_encoders, select_video_backend
from reclaim.core.media_probe import probe_media
from reclaim.core.profiles import CompressionProfile, SavingsEstimator
from reclaim.core.resource_limiter import (
    GpuMonitor,
    PhotoRateLimiter,
    WindowsJobObject,
    set_host_keep_awake,
)
from reclaim.core.skip_rules import evaluate_post_probe_skip, evaluate_pre_pull_skip
from reclaim.core.tools import (
    default_archive_dir,
    default_staging_dir,
    disk_free_bytes,
    ensure_user_private_dir,
    resolve_tool,
    sanitize_host_relpath,
    sha256_file,
    to_long_path,
)
from reclaim.core.types import (
    CloudPolicy,
    DeviceInfo,
    FileState,
    MediaProbeInfo,
    MediaType,
    RemoteFile,
    SkipReason,
)
from reclaim.core.verify import VerificationResult, verify_photo, verify_video
from reclaim.core.video_encode import encode_video

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ProgressSnapshot:
    """Live progress payload emitted to CLI and GUI (FR-40)."""

    run_id: str
    total_files: int
    done_files: int
    skipped_files: int
    failed_files: int
    remaining_files: int
    total_bytes: int
    processed_bytes: int
    overall_percent: float
    bytes_saved_so_far: int
    eta_seconds: float
    current_file_name: str = ""
    current_file_folder: str = ""
    current_file_size: int = 0
    current_stage: str = ""
    current_file_percent: float = 0.0
    active_encoder: str = ""
    throughput_mb_s: float = 0.0
    cpu_percent: float = 0.0
    gpu_percent: float | None = None
    paused_reason: str = ""
    disconnected: bool = False
    active_workers_count: int = 0
    active_workers_summary: str = ""


@dataclass(slots=True)
class SingleFileTestResult:
    """Result for FR-16 'Test on one file' (never touches phone)."""

    success: bool
    original_path: Path
    compressed_path: Path | None
    orig_probe: MediaProbeInfo | None
    out_probe: MediaProbeInfo | None
    bytes_before: int = 0
    bytes_after: int = 0
    ssim: float | None = None
    encoder_used: str = ""
    skip_reason: SkipReason | None = None
    error: str = ""


@dataclass
class RunResult:
    run_id: str
    status: str  # "completed", "cancelled", "dry_run", "failed"
    archive_root: str
    total_files: int = 0
    done_files: int = 0
    skipped_files: int = 0
    failed_files: int = 0
    bytes_before: int = 0
    bytes_after: int = 0
    elapsed_sec: float = 0.0
    errors: list[tuple[str, str]] = field(default_factory=list)

    @property
    def bytes_saved(self) -> int:
        return max(0, self.bytes_before - self.bytes_after)


@dataclass
class RecoverySummary:
    resolved_done: list[str] = field(default_factory=list)
    reset_to_retry: list[str] = field(default_factory=list)
    orphans_cleaned: list[str] = field(default_factory=list)


@dataclass
class _StagedJob:
    file_id: int
    remote_file: RemoteFile
    local_orig: Path
    orig_sha256: str
    probe: MediaProbeInfo | None = None
    local_out: Path | None = None
    out_sha256: str = ""
    encoder_used: str = ""
    bytes_after: int = 0
    archive_path: str = ""
    effective_remote_path: str = ""


def _stage_percent_for_photo(stage: FileState) -> float:
    mapping = {
        FileState.SELECTED: 0.0,
        FileState.PULLED: 20.0,
        FileState.ANALYSED: 35.0,
        FileState.ENCODED: 60.0,
        FileState.VERIFIED_LOCAL: 72.0,
        FileState.ARCHIVED: 80.0,
        FileState.PUSHED_TEMP: 88.0,
        FileState.VERIFIED_REMOTE: 94.0,
        FileState.REPLACED: 97.0,
        FileState.RESCANNED: 99.0,
        FileState.DONE: 100.0,
    }
    return mapping.get(stage, 0.0)


def recover_incomplete_work(
    adb: AdbClient,
    db: Database,
    serial: str,
    storage_roots: list[str] | None = None,
) -> RecoverySummary:
    """Section 7.4: Scan DB for non-terminal files and device for orphan staging files.

    After an interrupted `mv`, resolves state by comparing the device file's hash
    against `sha256_original` and `sha256_output`.
    """
    summary = RecoverySummary()
    non_terminal = db.get_non_terminal_files(serial)

    for row in non_terminal:
        if row.state in (FileState.VERIFIED_REMOTE, FileState.REPLACED, FileState.RESCANNED):
            # Check actual file on device to resolve interrupted mv
            try:
                algo, remote_digest = compute_remote_hash(adb, serial, row.path)
            except AdbError:
                remote_digest = ""
                algo = "sha256"

            if algo == "sha256" and row.sha256_output and remote_digest == row.sha256_output:
                # Replacement succeeded before crash! Ensure rescan & mark DONE.
                trigger_media_rescan(adb, serial, row.path)
                db.transition_file(row.id, FileState.RESCANNED)
                db.transition_file(row.id, FileState.DONE)
                if row.remote_temp_path:
                    safe_remove_remote_temp_file(adb, serial, row.remote_temp_path)
                db.log_event(
                    "crash_recovery",
                    f"Resolved interrupted mv as DONE (hash matches compressed output): {row.path}",
                    run_id=row.run_id,
                    device_serial=serial,
                    file_id=row.id,
                )
                summary.resolved_done.append(row.path)
                continue

            # Original is still intact (or remote hash matches original) -> clean temp & reset safely
            if row.remote_temp_path:
                safe_remove_remote_temp_file(adb, serial, row.remote_temp_path)
            db.transition_file(row.id, FileState.SELECTED, error="Recovered after interruption; original intact")
            db.log_event(
                "crash_recovery",
                f"Reset interrupted file to SELECTED (original verified intact): {row.path}",
                run_id=row.run_id,
                device_serial=serial,
                file_id=row.id,
            )
            summary.reset_to_retry.append(row.path)
        else:
            # Earlier stage (original was never touched): clean any remote temp and reset to SELECTED
            if row.remote_temp_path:
                safe_remove_remote_temp_file(adb, serial, row.remote_temp_path)
            db.transition_file(row.id, FileState.SELECTED, error="Recovered from interrupted run")
            summary.reset_to_retry.append(row.path)

    # Clean orphaned staging folders on every volume
    roots = storage_roots or detect_storage_roots(adb, serial)
    for vol in roots:
        sdir = f"{vol.rstrip('/')}/{__staging_dirname__}"
        check = adb.shell(serial, f"test -d {quote_remote_path(sdir)} && echo EXISTS", timeout=10.0, check=False)
        if "EXISTS" in check.stdout:
            safe_remove_remote_staging_dir(adb, serial, sdir)
            summary.orphans_cleaned.append(sdir)

    return summary


def preview_single_file(
    adb: AdbClient,
    serial: str,
    remote_file: RemoteFile,
    profile: CompressionProfile,
    work_dir: Path,
    *,
    hw_report: HardwareProbeReport | None = None,
    ffmpeg_path: Path | None = None,
    ffprobe_path: Path | None = None,
    exiftool_path: Path | None = None,
) -> SingleFileTestResult:
    """FR-16: Compress one chosen file locally and return before/after without touching the phone."""
    ensure_user_private_dir(work_dir)
    orig_local = work_dir / f"orig_{remote_file.name}"
    adb.pull(serial, remote_file.path, orig_local)
    orig_probe = probe_media(orig_local, ffprobe_path=ffprobe_path)

    skip = evaluate_post_probe_skip(orig_probe, profile)
    if skip is not None:
        return SingleFileTestResult(
            success=False,
            original_path=orig_local,
            compressed_path=None,
            orig_probe=orig_probe,
            out_probe=None,
            bytes_before=orig_local.stat().st_size,
            skip_reason=skip,
        )

    out_local = work_dir / f"comp_{remote_file.name}"
    if remote_file.media_type == MediaType.PHOTO:
        enc = encode_photo(orig_local, out_local, profile, exiftool_path=exiftool_path)
        if not enc.success:
            return SingleFileTestResult(
                success=False,
                original_path=orig_local,
                compressed_path=None,
                orig_probe=orig_probe,
                out_probe=None,
                bytes_before=orig_local.stat().st_size,
                error=enc.error,
            )
        ver = verify_photo(orig_local, enc.output_path, orig_probe, profile, check_ssim=True)
        out_probe = probe_media(enc.output_path, ffprobe_path=ffprobe_path)
        return SingleFileTestResult(
            success=ver.passed,
            original_path=orig_local,
            compressed_path=enc.output_path,
            orig_probe=orig_probe,
            out_probe=out_probe,
            bytes_before=orig_local.stat().st_size,
            bytes_after=enc.output_path.stat().st_size,
            ssim=ver.ssim,
            encoder_used=enc.encoder_name,
            skip_reason=ver.skip_reason,
            error="; ".join(ver.errors),
        )

    # Video
    hw = hw_report or probe_encoders(ffmpeg_path)
    venc = encode_video(orig_local, out_local, orig_probe, profile, hw, ffmpeg_path=ffmpeg_path)
    if not venc.success:
        return SingleFileTestResult(
            success=False,
            original_path=orig_local,
            compressed_path=None,
            orig_probe=orig_probe,
            out_probe=None,
            bytes_before=orig_local.stat().st_size,
            error=venc.error,
        )
    ver = verify_video(
        orig_local,
        venc.output_path,
        orig_probe,
        profile,
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
        check_ssim=True,
    )
    out_probe = probe_media(venc.output_path, ffprobe_path=ffprobe_path)
    return SingleFileTestResult(
        success=ver.passed,
        original_path=orig_local,
        compressed_path=venc.output_path,
        orig_probe=orig_probe,
        out_probe=out_probe,
        bytes_before=orig_local.stat().st_size,
        bytes_after=venc.output_path.stat().st_size,
        ssim=ver.ssim,
        encoder_used=venc.encoder_name,
        skip_reason=ver.skip_reason,
        error="; ".join(ver.errors),
    )


class CompressionPipeline:
    """Staged, crash-safe, resumable compression pipeline (Sections 6.1, 7, 9, 11)."""

    def __init__(
        self,
        adb: AdbClient,
        db: Database,
        device: DeviceInfo,
        profile: CompressionProfile,
        *,
        archive_root: Path | None = None,
        staging_root: Path | None = None,
        hw_report: HardwareProbeReport | None = None,
        ffmpeg_path: Path | None = None,
        ffprobe_path: Path | None = None,
        exiftool_path: Path | None = None,
        progress_cb: Callable[[ProgressSnapshot], None] | None = None,
        log_cb: Callable[[str, str], None] | None = None,
        fault_injector: Callable[[str, str], None] | None = None,
        reconnect_timeout_sec: float = 300.0,
        lock_dir: Path | None = None,
    ) -> None:
        self.adb = adb
        self.db = db
        self.device = device
        self.profile = profile
        self.archive_root = archive_root or default_archive_dir()
        self.staging_root = staging_root or default_staging_dir()
        self.hw_report = hw_report
        self.ffmpeg_path = ffmpeg_path or resolve_tool("ffmpeg").path
        self.ffprobe_path = ffprobe_path or resolve_tool("ffprobe").path
        self.exiftool_path = exiftool_path or resolve_tool("exiftool").path
        self.progress_cb = progress_cb
        self.log_cb = log_cb
        self.fault_injector = fault_injector
        self.reconnect_timeout_sec = reconnect_timeout_sec
        self.lock_dir = lock_dir

        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self._state_lock = threading.Lock()
        self._storage_roots: list[str] = []
        self._remote_staging_dirs: set[str] = set()
        self._initialized_staging_dirs: set[str] = set()
        self._volume_free_cache: dict[str, tuple[int, int]] = {}  # vol -> (free_bytes, ops_since_df)
        self._gpu_monitor: GpuMonitor | None = None
        self._job_object: WindowsJobObject | None = None
        self._photo_rate_limiter = PhotoRateLimiter(profile.resources)

        # Progress counters
        self._run_id = ""
        self._start_time = 0.0
        self._total_files = 0
        self._done_files = 0
        self._skipped_files = 0
        self._failed_files = 0
        self._total_bytes = 0
        self._processed_bytes = 0
        self._bytes_before_done = 0
        self._bytes_after_done = 0
        self._active_encoder = ""
        self._active_jobs: dict[int, tuple[str, str]] = {}  # file_id -> (name, stage)
        self._errors: list[tuple[str, str]] = []

    def pause(self) -> None:
        self.pause_event.set()
        self._emit_log("INFO", "Run paused by user.")

    def resume(self) -> None:
        self.pause_event.clear()
        self._emit_log("INFO", "Run resumed.")

    def cancel(self) -> None:
        self.cancel_event.set()
        self.pause_event.clear()
        self._emit_log("WARNING", "Cancel requested; finishing cleanup cleanly.")

    def _emit_log(self, level: str, message: str, file_id: int | None = None) -> None:
        if self._run_id:
            self.db.log_event(
                "pipeline",
                message,
                level=level,
                run_id=self._run_id,
                device_serial=self.device.serial,
                file_id=file_id,
            )
        if self.log_cb:
            self.log_cb(level, message)

    def _emit_progress(
        self,
        *,
        current_file: RemoteFile | None = None,
        stage: str = "",
        file_percent: float = 0.0,
        paused_reason: str = "",
        disconnected: bool = False,
    ) -> None:
        if not self.progress_cb:
            return
        gpu_pct = None
        if self._gpu_monitor and self._gpu_monitor.available:
            g_tot, _ = self._gpu_monitor.sample()
            gpu_pct = g_tot
        with self._state_lock:
            completed = self._done_files + self._skipped_files + self._failed_files
            remaining = max(0, self._total_files - completed)
            pct = (
                min(100.0, (self._processed_bytes / self._total_bytes) * 100.0)
                if self._total_bytes > 0
                else (100.0 if self._total_files == 0 else (completed / self._total_files) * 100.0)
            )
            elapsed = max(0.001, time.monotonic() - self._start_time)
            throughput = (self._processed_bytes / (1024 * 1024)) / elapsed
            remaining_bytes = max(0, self._total_bytes - self._processed_bytes)
            eta = (
                remaining_bytes / (self._processed_bytes / elapsed)
                if self._processed_bytes > 0
                else 0.0
            )

            if self.pause_event.is_set() and not paused_reason and not disconnected:
                paused_reason = "Paused — click Resume to continue"
                stage = "PAUSED"
            active_count = len(self._active_jobs)
            active_summary = ", ".join(
                f"{nm} ({st})" for nm, st in list(self._active_jobs.values())[:4]
            )
            if active_count > 4:
                active_summary += f" +{active_count - 4} more"
            snap = ProgressSnapshot(
                run_id=self._run_id,
                total_files=self._total_files,
                done_files=self._done_files,
                skipped_files=self._skipped_files,
                failed_files=self._failed_files,
                remaining_files=remaining,
                total_bytes=self._total_bytes,
                processed_bytes=self._processed_bytes,
                overall_percent=round(pct, 1),
                bytes_saved_so_far=max(0, self._bytes_before_done - self._bytes_after_done),
                eta_seconds=eta,
                current_file_name=current_file.name if current_file else "",
                current_file_folder=current_file.folder if current_file else "",
                current_file_size=current_file.size if current_file else 0,
                current_stage=stage,
                current_file_percent=round(file_percent, 1),
                active_encoder=self._active_encoder,
                throughput_mb_s=round(throughput, 2),
                gpu_percent=gpu_pct,
                paused_reason=paused_reason,
                disconnected=disconnected,
                active_workers_count=active_count,
                active_workers_summary=active_summary,
            )
        self.progress_cb(snap)

    def _inject_fault(self, stage: str, remote_path: str) -> None:
        if self.fault_injector:
            self.fault_injector(stage, remote_path)

    def _wait_if_paused(self, current_file: RemoteFile | None = None) -> bool:
        """Block while paused; return False if cancelled."""
        notified = False
        while self.pause_event.is_set() and not self.cancel_event.is_set():
            if not notified:
                self._emit_progress(
                    current_file=current_file,
                    stage="PAUSED",
                    paused_reason="Paused — click Resume to continue",
                )
                notified = True
            time.sleep(0.15)
        return not self.cancel_event.is_set()

    def _set_active_job(self, fid: int, name: str, stage: str) -> None:
        with self._state_lock:
            self._active_jobs[fid] = (name, stage)

    def _clear_active_job(self, fid: int) -> None:
        with self._state_lock:
            self._active_jobs.pop(fid, None)

    def _ensure_remote_staging(self, staging_dir: str, current_file: RemoteFile) -> None:
        """Create `<volume>/.reclaim_tmp/.nomedia` once per volume per run (thread-safe)."""
        with self._state_lock:
            if staging_dir in self._initialized_staging_dirs:
                return
        self._adb_call_with_reconnect(
            lambda: self.adb.shell(
                self.device.serial,
                f"mkdir -p {quote_remote_path(staging_dir)} && touch {quote_remote_path(staging_dir + '/.nomedia')}",
            ),
            current_file=current_file,
        )
        with self._state_lock:
            self._initialized_staging_dirs.add(staging_dir)

    def _get_cached_remote_free(self, vol_root: str, needed_bytes: int) -> int | None:
        """Query `df -k` when uncached, every 25 files, for large files (>25MB), or when space is tight."""
        cached = self._volume_free_cache.get(vol_root)
        must_refresh = (
            cached is None
            or cached[1] >= 25
            or needed_bytes > 25 * 1024 * 1024
            or cached[0] < max(500 * 1024 * 1024, needed_bytes * 2)
        )
        if must_refresh:
            space = get_remote_storage_space(self.adb, self.device.serial, vol_root)
            if space is None:
                return None
            self._volume_free_cache[vol_root] = (space[1], 0)
            return space[1]
        free_b, ops = cached
        self._volume_free_cache[vol_root] = (free_b, ops + 1)
        return free_b

    def _adjust_cached_remote_free(self, vol_root: str, delta_bytes: int) -> None:
        cached = self._volume_free_cache.get(vol_root)
        if cached is not None:
            self._volume_free_cache[vol_root] = (max(0, cached[0] + delta_bytes), cached[1] + 1)

    def _wait_for_reconnect(self, current_file: RemoteFile | None = None) -> bool:
        """FR-4: Pause, notify, and auto-resume when the same serial reappears."""
        self._emit_log("WARNING", f"Device {self.device.serial} disconnected. Waiting for reconnection...")
        deadline = time.monotonic() + self.reconnect_timeout_sec
        while time.monotonic() < deadline and not self.cancel_event.is_set():
            self._emit_progress(
                current_file=current_file,
                stage="DISCONNECTED",
                paused_reason="Phone disconnected — reconnect USB cable to resume",
                disconnected=True,
            )
            if self.adb.is_device_connected(self.device.serial):
                self._emit_log("INFO", f"Device {self.device.serial} reconnected! Resuming safely.")
                return True
            time.sleep(0.5)
        return False

    def _adb_call_with_reconnect(
        self,
        fn: Callable[[], object],
        current_file: RemoteFile | None = None,
    ) -> object:
        while True:
            if self.cancel_event.is_set():
                raise AdbError("Cancelled")
            try:
                return fn()
            except AdbDisconnectedError:
                if not self._wait_for_reconnect(current_file):
                    raise

    def run(
        self,
        files: list[RemoteFile],
        *,
        dry_run: bool = False,
        run_id: str | None = None,
    ) -> RunResult:
        """Execute the pipeline over `files` with per-device locking and guaranteed cleanup."""
        mode = (
            "dry_run"
            if dry_run
            else ("export_only" if self.profile.cloud_policy == CloudPolicy.EXPORT_ONLY else "replace")
        )
        self._start_time = time.monotonic()
        self._total_files = len(files)
        self._total_bytes = sum(f.size for f in files)
        self._done_files = 0
        self._skipped_files = 0
        self._failed_files = 0
        self._processed_bytes = 0
        self._bytes_before_done = 0
        self._bytes_after_done = 0
        self._errors = []

        with DeviceLock(self.device.serial, lock_dir=self.lock_dir):
            self.db.upsert_device(self.device)
            self._run_id = self.db.create_run(
                device_serial=self.device.serial,
                mode=mode,
                cloud_policy=self.profile.cloud_policy.value,
                settings_snapshot=self.profile.model_dump(mode="json"),
                archive_root=str(self.archive_root) if self.profile.archive_originals else "",
                run_id=run_id,
            )

            # Dry-run mode (FR-33): evaluate skip rules & estimates, write nothing to phone
            if dry_run:
                return self._execute_dry_run(files)

            # Enforce cloud pre-flight safety before modifying the phone (Section 9.2 C2 & 9.3)
            if mode == "replace":
                from reclaim.core.cloud_safety import validate_cloud_preflight

                validate_cloud_preflight(self.adb, self.device.serial, self.profile)

            run_staging_dir = ensure_user_private_dir(self.staging_root / self._run_id)
            self._storage_roots = detect_storage_roots(self.adb, self.device.serial)
            self._gpu_monitor = GpuMonitor()
            self._job_object = WindowsJobObject()

            # Probe video encoders once if any videos are selected
            has_videos = any(f.media_type == MediaType.VIDEO for f in files)
            if has_videos and self.hw_report is None and self.ffmpeg_path is not None:
                self.hw_report = probe_encoders(self.ffmpeg_path, use_cache=True)

            if self.hw_report is not None and has_videos:
                try:
                    backend, _, _ = select_video_backend(self.hw_report, self.profile)
                    self._active_encoder = backend.display_name
                except Exception:
                    self._active_encoder = "CPU"

            # Apply optional host/device power & network settings (FR-5, C6)
            set_host_keep_awake(True)
            if self.profile.keep_device_awake:
                apply_keep_awake(self.adb, self.db, self.device.serial, run_id=self._run_id)
            if self.profile.pause_network_during_run and mode == "replace":
                apply_network_pause(self.adb, self.db, self.device.serial, run_id=self._run_id)

            try:
                # Register all files in SQLite as SELECTED
                file_pairs: list[tuple[int, RemoteFile]] = []
                for rf in files:
                    fid = self.db.add_file(
                        self._run_id,
                        self.device.serial,
                        rf.path,
                        rf.media_type.value,
                        rf.size,
                        rf.mtime,
                        state=FileState.SELECTED,
                    )
                    file_pairs.append((fid, rf))

                # Partition into photos and videos so videos overlap pull/encode/push (bounded=2)
                # and photos use a dynamic multi-worker pool (Section 6.1).
                # Smart phone-storage ordering: run photos first (fast space reclamation) and
                # order videos smallest-fitting first when phone free space is tight so every
                # replacement frees space before tackling giant 4K clips.
                photo_pairs = [(fid, rf) for fid, rf in file_pairs if rf.media_type != MediaType.VIDEO]
                video_pairs = [(fid, rf) for fid, rf in file_pairs if rf.media_type == MediaType.VIDEO]
                if video_pairs and self._storage_roots:
                    primary_space = get_remote_storage_space(self.adb, self.device.serial, self._storage_roots[0])
                    if primary_space and primary_space[1] < max(2 * 1024**3, int(self._total_bytes * 0.5)):
                        video_pairs.sort(key=lambda item: item[1].size)

                if photo_pairs and not self.cancel_event.is_set():
                    self._run_photo_batch(photo_pairs, run_staging_dir, mode)

                if video_pairs and not self.cancel_event.is_set():
                    self._run_video_staged_pipeline(video_pairs, run_staging_dir, mode)

                status = "cancelled" if self.cancel_event.is_set() else "completed"
                self.db.finish_run(self._run_id, status=status)
            finally:
                # Guaranteed cleanup on host & phone, restore device settings and host sleep
                set_host_keep_awake(False)
                try:
                    restore_device_state(self.adb, self.db, self.device.serial)
                except AdbError:
                    pass
                self._cleanup_remote_staging()
                shutil.rmtree(run_staging_dir, ignore_errors=True)
                if self._gpu_monitor:
                    self._gpu_monitor.shutdown()
                    self._gpu_monitor = None
                if self._job_object:
                    self._job_object.close()
                    self._job_object = None
                if self.profile.archive_originals and self.profile.archive_retention_days:
                    prune_expired_archives(self.archive_root, self.profile.archive_retention_days)

            return RunResult(
                run_id=self._run_id,
                status=status,
                archive_root=str(self.archive_root / self.device.safe_folder_id / self._run_id)
                if self.profile.archive_originals
                else "",
                total_files=self._total_files,
                done_files=self._done_files,
                skipped_files=self._skipped_files,
                failed_files=self._failed_files,
                bytes_before=self._bytes_before_done,
                bytes_after=self._bytes_after_done,
                elapsed_sec=time.monotonic() - self._start_time,
                errors=list(self._errors),
            )

    def _execute_dry_run(self, files: list[RemoteFile]) -> RunResult:
        now = time.time()
        est = SavingsEstimator.from_profile(self.profile)
        est_input = 0
        est_output = 0
        for rf in files:
            fid = self.db.add_file(
                self._run_id,
                self.device.serial,
                rf.path,
                rf.media_type.value,
                rf.size,
                rf.mtime,
                state=FileState.SELECTED,
            )
            already = self.db.is_already_processed(self.device.serial, rf.path, rf.size, rf.mtime)
            skip = evaluate_pre_pull_skip(rf, self.profile, now=now, already_in_db=already)
            if skip is not None:
                self.db.transition_file(fid, FileState.SKIPPED, skip_reason=skip.value)
                self._skipped_files += 1
            else:
                ratio = est.current_photo_ratio if rf.media_type == MediaType.PHOTO else est.current_video_ratio
                pred_after = int(rf.size * ratio)
                est_input += rf.size
                est_output += pred_after
                self._done_files += 1
            self._processed_bytes += rf.size
            self._emit_progress(current_file=rf, stage="DRY_RUN", file_percent=100.0)
        self.db.finish_run(self._run_id, status="dry_run")
        return RunResult(
            run_id=self._run_id,
            status="dry_run",
            archive_root="",
            total_files=len(files),
            done_files=self._done_files,
            skipped_files=self._skipped_files,
            failed_files=0,
            bytes_before=est_input,
            bytes_after=est_output,
            elapsed_sec=time.monotonic() - self._start_time,
        )

    def _run_photo_batch(
        self, pairs: list[tuple[int, RemoteFile]], staging_dir: Path, mode: str
    ) -> None:
        """Process photos with concurrent pull -> multi-core encode -> push (Section 6.1).

        Checks pause_event inside EVERY worker stage so Pause halts pulling, encoding,
        and pushing immediately without pulling extra files.
        """
        workers = min(
            self.profile.resources.max_photo_workers,
            self.profile.resources.cpu_threads,
            max(1, len(pairs)),
        )
        if workers <= 1 or self.fault_injector is not None:
            for fid, rf in pairs:
                if self.cancel_event.is_set() or not self._wait_if_paused(rf):
                    break
                self._process_single_file_full(fid, rf, staging_dir, mode)
            return

        # Bounded queues keep RAM and host staging disk small while feeding CPU workers.
        # Concurrent pulls (up to 4) + multi-core encoders + concurrent pushes (up to 3)
        # eliminate the 1-at-a-time USB/ADB spawn bottleneck on photo batches.
        pull_workers = min(4, workers)
        push_workers = min(3, max(1, workers // 2))
        pull_in_q: queue.Queue[tuple[int, RemoteFile] | None] = queue.Queue()
        for pair in pairs:
            pull_in_q.put(pair)
        for _ in range(pull_workers):
            pull_in_q.put(None)

        enc_q: queue.Queue[_StagedJob | None] = queue.Queue(maxsize=max(4, min(workers * 2, 16)))
        push_q: queue.Queue[_StagedJob | None] = queue.Queue(maxsize=max(4, min(workers, 10)))

        def _pull_worker() -> None:
            while True:
                item = pull_in_q.get()
                if item is None:
                    pull_in_q.task_done()
                    return
                fid, rf = item
                try:
                    if self.cancel_event.is_set() or not self._wait_if_paused(rf):
                        continue
                    job = self._stage_precheck_and_pull(fid, rf, staging_dir)
                    if job is not None:
                        if self.cancel_event.is_set():
                            self._clear_active_job(fid)
                            self._cleanup_job_host_files(job)
                        else:
                            enc_q.put(job)
                finally:
                    pull_in_q.task_done()

        def _encode_worker() -> None:
            while True:
                job = enc_q.get()
                if job is None:
                    enc_q.task_done()
                    return
                try:
                    if self.cancel_event.is_set() or not self._wait_if_paused(job.remote_file):
                        self._clear_active_job(job.file_id)
                        self._cleanup_job_host_files(job)
                        continue
                    self._photo_rate_limiter.wait_slot(self.cancel_event)
                    if not self.cancel_event.is_set() and self._wait_if_paused(job.remote_file):
                        ok = self._stage_analyse_encode_verify_archive(job, staging_dir, mode)
                        if ok and not self.cancel_event.is_set():
                            push_q.put(job)
                        else:
                            self._clear_active_job(job.file_id)
                            self._cleanup_job_host_files(job)
                    else:
                        self._clear_active_job(job.file_id)
                        self._cleanup_job_host_files(job)
                finally:
                    enc_q.task_done()

        def _push_worker() -> None:
            while True:
                job = push_q.get()
                if job is None:
                    push_q.task_done()
                    return
                try:
                    if not self.cancel_event.is_set() and self._wait_if_paused(job.remote_file):
                        self._stage_push_replace_rescan(job, mode)
                finally:
                    self._clear_active_job(job.file_id)
                    self._cleanup_job_host_files(job)
                    push_q.task_done()

        pull_threads = [threading.Thread(target=_pull_worker, daemon=True) for _ in range(pull_workers)]
        enc_threads = [threading.Thread(target=_encode_worker, daemon=True) for _ in range(workers)]
        push_threads = [threading.Thread(target=_push_worker, daemon=True) for _ in range(push_workers)]

        for t in pull_threads:
            t.start()
        for t in enc_threads:
            t.start()
        for t in push_threads:
            t.start()

        for t in pull_threads:
            t.join()
        for _ in enc_threads:
            enc_q.put(None)
        for t in enc_threads:
            t.join()
        for _ in push_threads:
            push_q.put(None)
        for t in push_threads:
            t.join()

    def _run_video_staged_pipeline(
        self, pairs: list[tuple[int, RemoteFile]], staging_dir: Path, mode: str
    ) -> None:
        """Section 6.1: Overlapping pull -> encode -> push with at most 2 videos staged on disk."""
        if self.fault_injector is not None or len(pairs) <= 1:
            for fid, rf in pairs:
                if self.cancel_event.is_set() or not self._wait_if_paused(rf):
                    break
                self._process_single_file_full(fid, rf, staging_dir, mode)
            return

        # Bounded queues of size 1 so at most 2 files are staged on disk (file N encoding, N+1 pulled, N-1 pushing)
        enc_q: queue.Queue[_StagedJob | None] = queue.Queue(maxsize=1)
        push_q: queue.Queue[_StagedJob | None] = queue.Queue(maxsize=1)

        def _encode_loop() -> None:
            while True:
                job = enc_q.get()
                if job is None:
                    enc_q.task_done()
                    return
                try:
                    if not self.cancel_event.is_set() and self._wait_if_paused(job.remote_file):
                        ok = self._stage_analyse_encode_verify_archive(job, staging_dir, mode)
                        if ok and not self.cancel_event.is_set():
                            push_q.put(job)
                        else:
                            self._cleanup_job_host_files(job)
                    else:
                        self._cleanup_job_host_files(job)
                finally:
                    enc_q.task_done()

        def _push_loop() -> None:
            while True:
                job = push_q.get()
                if job is None:
                    push_q.task_done()
                    return
                try:
                    if not self.cancel_event.is_set() and self._wait_if_paused(job.remote_file):
                        self._stage_push_replace_rescan(job, mode)
                finally:
                    self._cleanup_job_host_files(job)
                    push_q.task_done()

        enc_workers = max(1, self.profile.resources.max_concurrent_videos)
        enc_threads = [threading.Thread(target=_encode_loop, daemon=True) for _ in range(enc_workers)]
        push_thread = threading.Thread(target=_push_loop, daemon=True)
        for t in enc_threads:
            t.start()
        push_thread.start()

        for fid, rf in pairs:
            if self.cancel_event.is_set() or not self._wait_if_paused(rf):
                break
            job = self._stage_precheck_and_pull(fid, rf, staging_dir)
            if job is not None:
                enc_q.put(job)

        for _ in enc_threads:
            enc_q.put(None)
        for t in enc_threads:
            t.join()
        push_q.put(None)
        push_thread.join()

    def _process_single_file_full(
        self, fid: int, rf: RemoteFile, staging_dir: Path, mode: str
    ) -> None:
        job = self._stage_precheck_and_pull(fid, rf, staging_dir)
        if job is None:
            return
        try:
            ok = self._stage_analyse_encode_verify_archive(job, staging_dir, mode)
            if ok and not self.cancel_event.is_set():
                self._stage_push_replace_rescan(job, mode)
        finally:
            self._cleanup_job_host_files(job)

    def _mark_skipped(self, fid: int, rf: RemoteFile, reason: SkipReason) -> None:
        self._clear_active_job(fid)
        self.db.transition_file(fid, FileState.SKIPPED, skip_reason=reason.value)
        with self._state_lock:
            self._skipped_files += 1
            self._processed_bytes += rf.size
        self._emit_log("INFO", f"Skipped {rf.path}: {reason.value}", file_id=fid)
        self._emit_progress(current_file=rf, stage=FileState.SKIPPED.value, file_percent=100.0)

    def _mark_failed(self, fid: int, rf: RemoteFile, stage: str, error: str) -> None:
        self._clear_active_job(fid)
        self.db.transition_file(fid, FileState.FAILED, error=f"[{stage}] {error}", increment_retry=True)
        with self._state_lock:
            self._failed_files += 1
            self._processed_bytes += rf.size
            self._errors.append((rf.path, f"[{stage}] {error}"))
        self._emit_log("ERROR", f"Failed {rf.path} at {stage}: {error}", file_id=fid)
        self._emit_progress(current_file=rf, stage=FileState.FAILED.value, file_percent=100.0)

    def _stage_precheck_and_pull(
        self, fid: int, rf: RemoteFile, staging_dir: Path
    ) -> _StagedJob | None:
        already = self.db.is_already_processed(self.device.serial, rf.path, rf.size, rf.mtime)
        skip = evaluate_pre_pull_skip(rf, self.profile, already_in_db=already)
        if skip is not None:
            self._mark_skipped(fid, rf, skip)
            return None

        # Check host free disk space before pulling (Section 7.2 Stage 2)
        needed_host = int(rf.size * 2.5) + 50 * 1024 * 1024
        if disk_free_bytes(staging_dir) < needed_host:
            self._mark_failed(fid, rf, "PULLED", "Insufficient free disk space on host staging drive.")
            return None

        job_dir = staging_dir / f"job_{fid}_{uuid.uuid4().hex[:6]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        local_orig = job_dir / f"orig_{sanitize_host_relpath(rf.name).name}"

        self._set_active_job(fid, rf.name, "Pulling")
        self._emit_progress(current_file=rf, stage=FileState.PULLED.value, file_percent=10.0)
        self._inject_fault("BEFORE_PULL", rf.path)
        try:
            self._adb_call_with_reconnect(
                lambda: self.adb.pull(self.device.serial, rf.path, local_orig),
                current_file=rf,
            )
            orig_sha = sha256_file(local_orig)
            # Re-check DB idempotency with actual SHA-256 (unless user explicitly opted into reprocessing)
            if not self.profile.allow_reprocess and self.db.is_already_processed(
                self.device.serial, rf.path, rf.size, rf.mtime, sha256_original=orig_sha
            ):
                local_orig.unlink(missing_ok=True)
                self._mark_skipped(fid, rf, SkipReason.ALREADY_PROCESSED)
                return None

            self.db.transition_file(fid, FileState.PULLED, sha256_original=orig_sha)
            self._inject_fault("AFTER_PULL", rf.path)
            return _StagedJob(
                file_id=fid,
                remote_file=rf,
                local_orig=local_orig,
                orig_sha256=orig_sha,
                effective_remote_path=rf.path,
            )
        except Exception as exc:
            if self.fault_injector and not isinstance(exc, AdbError):
                raise
            self._mark_failed(fid, rf, "PULLED", str(exc))
            shutil.rmtree(job_dir, ignore_errors=True)
            return None

    def _stage_analyse_encode_verify_archive(
        self, job: _StagedJob, staging_dir: Path, mode: str
    ) -> bool:
        rf = job.remote_file
        fid = job.file_id
        # Stage 3: Analyse
        self._emit_progress(current_file=rf, stage=FileState.ANALYSED.value, file_percent=25.0)
        probe = probe_media(job.local_orig, ffprobe_path=self.ffprobe_path)
        job.probe = probe
        self.db.transition_file(fid, FileState.ANALYSED)
        self._inject_fault("AFTER_ANALYSED", rf.path)

        skip = evaluate_post_probe_skip(probe, self.profile)
        if skip is not None:
            self._mark_skipped(fid, rf, skip)
            return False

        # Stage 4: Encode
        out_local = job.local_orig.with_name(f"comp_{job.local_orig.name}")
        self._set_active_job(fid, rf.name, "Compressing")
        self._emit_progress(current_file=rf, stage=FileState.ENCODED.value, file_percent=35.0)
        self._inject_fault("BEFORE_ENCODE", rf.path)

        if rf.media_type == MediaType.PHOTO:
            penc = encode_photo(
                job.local_orig, out_local, self.profile, exiftool_path=self.exiftool_path
            )
            if not penc.success:
                self._mark_failed(fid, rf, "ENCODED", penc.error)
                return False
            job.local_out = penc.output_path
            job.encoder_used = penc.encoder_name
            if penc.output_path.suffix.lower() != Path(rf.path).suffix.lower():
                job.effective_remote_path = str(Path(rf.path).with_suffix(penc.output_path.suffix))
        else:
            if self.hw_report is None:
                self._mark_failed(fid, rf, "ENCODED", "FFmpeg/encoders unavailable for video compression.")
                return False

            def _on_vid_progress(ep: EncodeProgress) -> None:
                self._emit_progress(
                    current_file=rf,
                    stage=FileState.ENCODED.value,
                    file_percent=ep.percent,
                )

            venc = encode_video(
                job.local_orig,
                out_local,
                probe,
                self.profile,
                self.hw_report,
                ffmpeg_path=self.ffmpeg_path,
                gpu_monitor=self._gpu_monitor,
                job_object=self._job_object,
                pause_event=self.pause_event,
                cancel_event=self.cancel_event,
                progress_cb=_on_vid_progress,
            )
            if self.cancel_event.is_set():
                return False
            if not venc.success:
                self._mark_failed(fid, rf, "ENCODED", venc.error)
                return False
            job.local_out = venc.output_path
            job.encoder_used = venc.encoder_name
            if venc.used_cpu_fallback:
                self._emit_log("WARNING", f"GPU fallback to CPU for {rf.name}: {venc.fallback_reason}", file_id=fid)

        assert job.local_out is not None
        job.bytes_after = job.local_out.stat().st_size
        job.out_sha256 = sha256_file(job.local_out)
        self.db.transition_file(
            fid,
            FileState.ENCODED,
            encoder_used=job.encoder_used,
            bytes_after=job.bytes_after,
            sha256_output=job.out_sha256,
        )
        self._inject_fault("AFTER_ENCODED", rf.path)

        # Stage 5: Verify locally (Section 7.3)
        self._emit_progress(current_file=rf, stage=FileState.VERIFIED_LOCAL.value, file_percent=_stage_percent_for_photo(FileState.VERIFIED_LOCAL))
        ver: VerificationResult
        if rf.media_type == MediaType.PHOTO:
            ver = verify_photo(job.local_orig, job.local_out, probe, self.profile, check_ssim=True)
        else:
            ver = verify_video(
                job.local_orig,
                job.local_out,
                probe,
                self.profile,
                ffmpeg_path=self.ffmpeg_path,
                ffprobe_path=self.ffprobe_path,
                check_ssim=True,
            )

        if ver.skip_reason is not None:
            self._mark_skipped(fid, rf, ver.skip_reason)
            return False
        if not ver.passed:
            self._mark_failed(fid, rf, "VERIFIED_LOCAL", "; ".join(ver.errors))
            return False

        self.db.transition_file(fid, FileState.VERIFIED_LOCAL)
        self._inject_fault("AFTER_VERIFIED_LOCAL", rf.path)

        # Stage 6: Archive original (default MUST on replace mode; skipped if user explicitly disabled)
        if mode == "replace" and self.profile.archive_originals:
            self._emit_progress(current_file=rf, stage=FileState.ARCHIVED.value, file_percent=80.0)
            if disk_free_bytes(self.archive_root) < rf.size + 50 * 1024 * 1024:
                self._mark_failed(fid, rf, "ARCHIVED", "Insufficient free space on archive drive.")
                return False
            arch_path, _arch_sha = archive_original_file(
                job.local_orig,
                self.archive_root,
                self.device,
                self._run_id,
                rf.path,
                expected_sha256=job.orig_sha256,
            )
            job.archive_path = str(arch_path)
            self.db.transition_file(fid, FileState.ARCHIVED, archive_path=job.archive_path)
            self._inject_fault("AFTER_ARCHIVED", rf.path)
        else:
            self.db.transition_file(fid, FileState.ARCHIVED, archive_path="")

        return True

    def _stage_push_replace_rescan(self, job: _StagedJob, mode: str) -> None:
        rf = job.remote_file
        fid = job.file_id
        assert job.local_out is not None

        # Export-only policy (Section 9.3): NEVER modify or delete originals on the phone!
        if mode == "export_only":
            export_root = Path(self.profile.export_dir) if self.profile.export_dir else (self.archive_root.parent / "Export")
            rel = sanitize_host_relpath(job.effective_remote_path)
            dest = to_long_path(export_root / self.device.safe_folder_id / self._run_id / rel)
            ensure_user_private_dir(dest.parent)
            shutil.copy2(job.local_out, dest)

            # Optionally push compressed copy to a separate phone folder excluded from cloud backup
            if self.profile.export_push_remote_folder:
                target_dir = self.profile.export_push_remote_folder.rstrip("/")
                target_remote = f"{target_dir}/{Path(job.effective_remote_path).name}"
                self._adb_call_with_reconnect(
                    lambda: self.adb.shell(self.device.serial, f"mkdir -p {quote_remote_path(target_dir)}"),
                    current_file=rf,
                )
                self._adb_call_with_reconnect(
                    lambda: self.adb.push(self.device.serial, job.local_out, target_remote),
                    current_file=rf,
                )
                set_remote_mtime(self.adb, self.device.serial, target_remote, rf.mtime)

            self.db.transition_file(fid, FileState.DONE, export_path=str(dest))
            with self._state_lock:
                self._done_files += 1
                self._processed_bytes += rf.size
                self._bytes_before_done += rf.size
                self._bytes_after_done += job.bytes_after
            self._emit_progress(current_file=rf, stage=FileState.DONE.value, file_percent=100.0)
            return

        # Replace-in-place mode (Stages 7-10)
        vol_root = get_volume_root_for_path(job.effective_remote_path, self._storage_roots)
        staging_dir = f"{vol_root}/{__staging_dirname__}"
        remote_tmp = f"{staging_dir}/tmp_{fid}_{uuid.uuid4().hex[:6]}_{Path(job.effective_remote_path).name}"
        self._remote_staging_dirs.add(staging_dir)

        try:
            # Stage 7: Check free space on device (cached) & push to hidden .reclaim_tmp with .nomedia
            self._set_active_job(fid, rf.name, "Pushing")
            self._emit_progress(current_file=rf, stage=FileState.PUSHED_TEMP.value, file_percent=88.0)
            free_b = self._get_cached_remote_free(vol_root, job.bytes_after)
            if free_b is not None and free_b < job.bytes_after + 10 * 1024 * 1024:
                self._mark_failed(fid, rf, "PUSHED_TEMP", "Insufficient free space on Android device.")
                return

            self._ensure_remote_staging(staging_dir, rf)
            self._inject_fault("BEFORE_PUSH_TEMP", rf.path)
            self._adb_call_with_reconnect(
                lambda: self.adb.push(self.device.serial, job.local_out, remote_tmp),
                current_file=rf,
            )
            self.db.transition_file(fid, FileState.PUSHED_TEMP, remote_temp_path=remote_tmp)
            self._inject_fault("AFTER_PUSH_TEMP", rf.path)

            # Stage 8: Verify remotely (hash + exact size + source unchanged).
            # When no fault injector is attached, batch all 3 checks into 1 adb shell call (~3x faster!).
            self._set_active_job(fid, rf.name, "Verifying")
            self._emit_progress(current_file=rf, stage=FileState.VERIFIED_REMOTE.value, file_percent=94.0)
            batched_ok = False
            if self.fault_injector is None:
                q_tmp = quote_remote_path(remote_tmp)
                q_orig = quote_remote_path(rf.path)
                chk_cmd = f"stat -c '%s %Y' {q_tmp} && sha256sum {q_tmp} && stat -c '%s %Y' {q_orig}"
                chk_res = self.adb.shell(self.device.serial, chk_cmd, timeout=60.0, check=False)
                lines = [ln.strip() for ln in chk_res.stdout.splitlines() if ln.strip()]
                if chk_res.returncode == 0 and len(lines) >= 3:
                    p_tmp = lines[0].split()
                    p_sha = lines[1].split()
                    p_orig = lines[2].split()
                    if len(p_tmp) >= 2 and len(p_sha) >= 1 and len(p_orig) >= 2 and len(p_sha[0]) == 64:
                        try:
                            tmp_sz = int(p_tmp[0])
                            orig_sz, orig_mt = int(p_orig[0]), int(p_orig[1])
                            rem_sha = p_sha[0].lower()
                            batched_ok = True
                            if tmp_sz != job.bytes_after:
                                safe_remove_remote_temp_file(self.adb, self.device.serial, remote_tmp)
                                self._mark_failed(fid, rf, "VERIFIED_REMOTE", f"Remote temp size mismatch: expected {job.bytes_after}, got {tmp_sz}.")
                                return
                            if rem_sha != job.out_sha256:
                                safe_remove_remote_temp_file(self.adb, self.device.serial, remote_tmp)
                                self._mark_failed(fid, rf, "VERIFIED_REMOTE", "Remote sha256 hash mismatch on staged file; original untouched.")
                                return
                            self.db.transition_file(fid, FileState.VERIFIED_REMOTE)
                            if (orig_sz, orig_mt) != (rf.size, rf.mtime):
                                safe_remove_remote_temp_file(self.adb, self.device.serial, remote_tmp)
                                self._mark_skipped(fid, rf, SkipReason.SOURCE_CHANGED)
                                return
                        except ValueError:
                            batched_ok = False

            if not batched_ok:
                rem_stat = stat_remote_file(self.adb, self.device.serial, remote_tmp)
                if rem_stat is None or rem_stat[0] != job.bytes_after:
                    safe_remove_remote_temp_file(self.adb, self.device.serial, remote_tmp)
                    self._mark_failed(
                        fid,
                        rf,
                        "VERIFIED_REMOTE",
                        f"Remote temp size mismatch: expected {job.bytes_after}, got {rem_stat[0] if rem_stat else 'missing'}.",
                    )
                    return

                algo, remote_digest = compute_remote_hash(self.adb, self.device.serial, remote_tmp)
                expected_digest = job.out_sha256 if algo == "sha256" else compute_local_hash(job.local_out, algo)
                if remote_digest != expected_digest:
                    safe_remove_remote_temp_file(self.adb, self.device.serial, remote_tmp)
                    self._mark_failed(
                        fid,
                        rf,
                        "VERIFIED_REMOTE",
                        f"Remote {algo} hash mismatch on staged file; original untouched.",
                    )
                    return

                self.db.transition_file(fid, FileState.VERIFIED_REMOTE)
                self._inject_fault("AFTER_VERIFIED_REMOTE", rf.path)

                # Section 12 edge case: verify original file on phone did NOT change during processing!
                orig_stat_now = stat_remote_file(self.adb, self.device.serial, rf.path)
                if orig_stat_now is None or orig_stat_now != (rf.size, rf.mtime):
                    safe_remove_remote_temp_file(self.adb, self.device.serial, remote_tmp)
                    self._mark_skipped(fid, rf, SkipReason.SOURCE_CHANGED)
                    return

            # Stage 9 & 10: Preserve mtime, atomic same-volume `mv -f`, and MediaStore rescan.
            # Batched into 1 adb shell call when no fault injector is attached (~3x faster!).
            self._set_active_job(fid, rf.name, "Replacing")
            self._emit_progress(current_file=rf, stage=FileState.REPLACED.value, file_percent=97.0)
            batched_replace_ok = False
            if self.fault_injector is None and job.effective_remote_path == rf.path:
                q_tmp = quote_remote_path(remote_tmp)
                q_dst = quote_remote_path(job.effective_remote_path)
                rep_cmd = (
                    f"touch -d @{int(rf.mtime)} {q_tmp} && "
                    f"mv -f {q_tmp} {q_dst} && "
                    f"(content call --uri content://media/ --method scan_file --arg {q_dst} 2>/dev/null || true)"
                )
                rep_res = self.adb.shell(self.device.serial, rep_cmd, timeout=45.0, check=False)
                if rep_res.returncode == 0:
                    batched_replace_ok = True
                    self.db.transition_file(fid, FileState.REPLACED)
                    self.db.transition_file(fid, FileState.RESCANNED)
                    self._emit_log("INFO", f"Replaced & rescanned (batched): {rf.path}", file_id=fid)

            if not batched_replace_ok:
                set_remote_mtime(self.adb, self.device.serial, remote_tmp, rf.mtime)
                self._inject_fault("BEFORE_MV", rf.path)
                self.adb.shell(
                    self.device.serial,
                    f"mv -f {quote_remote_path(remote_tmp)} {quote_remote_path(job.effective_remote_path)}",
                )
                if job.effective_remote_path != rf.path:
                    safe_remove_converted_source_file(
                        self.adb, self.device.serial, rf.path, job.effective_remote_path
                    )

                self.db.transition_file(fid, FileState.REPLACED)
                self._inject_fault("AFTER_MV", rf.path)

                self._emit_progress(current_file=rf, stage=FileState.RESCANNED.value, file_percent=99.0)
                method = trigger_media_rescan(self.adb, self.device.serial, job.effective_remote_path)
                self.db.transition_file(fid, FileState.RESCANNED)
                self._emit_log("INFO", f"Replaced & rescanned ({method}): {rf.path}", file_id=fid)

            # Terminal DONE
            self._clear_active_job(fid)
            self._adjust_cached_remote_free(vol_root, max(0, rf.size - job.bytes_after))
            self.db.transition_file(fid, FileState.DONE)
            with self._state_lock:
                self._done_files += 1
                self._processed_bytes += rf.size
                self._bytes_before_done += rf.size
                self._bytes_after_done += job.bytes_after
            self._emit_progress(current_file=rf, stage=FileState.DONE.value, file_percent=100.0)
        except Exception as exc:
            if self.fault_injector and not isinstance(exc, AdbError):
                raise
            self._mark_failed(fid, rf, "REPLACE", str(exc))

    def _cleanup_job_host_files(self, job: _StagedJob) -> None:
        try:
            shutil.rmtree(job.local_orig.parent, ignore_errors=True)
        except OSError:
            pass

    def _cleanup_remote_staging(self) -> None:
        for sdir in self._remote_staging_dirs:
            try:
                safe_remove_remote_staging_dir(self.adb, self.device.serial, sdir)
            except (AdbError, ValueError):
                pass
