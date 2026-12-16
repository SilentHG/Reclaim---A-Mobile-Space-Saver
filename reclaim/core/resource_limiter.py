"""Host resource limits: job objects, priority, GPU load monitoring & suspend/resume cap (FR-56..FR-60)."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import subprocess
import threading
import time
from dataclasses import dataclass

import psutil

from reclaim.core.profiles import ResourceLimits

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SystemLoadSnapshot:
    cpu_percent: float = 0.0
    gpu_total_percent: float | None = None
    gpu_encode_percent: float | None = None
    on_battery: bool = False
    throttled: bool = False
    paused_reason: str = ""


class WindowsJobObject:
    """Assigns child processes to a Windows Job Object with KILL_ON_JOB_CLOSE (FR-56)."""

    def __init__(self) -> None:
        self._handle: int | None = None
        if os.name == "nt":
            try:
                k32 = ctypes.windll.kernel32
                handle = k32.CreateJobObjectW(None, None)
                if handle:
                    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION -> LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000)
                    class _IO_COUNTERS(ctypes.Structure):
                        _fields_ = [(f, ctypes.c_uint64) for f in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

                    class _BASIC_LIMIT(ctypes.Structure):
                        _fields_ = [
                            ("PerProcessUserTimeLimit", ctypes.c_int64),
                            ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", ctypes.c_uint32),
                            ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t),
                            ("ActiveProcessLimit", ctypes.c_uint32),
                            ("Affinity", ctypes.c_size_t),
                            ("PriorityClass", ctypes.c_uint32),
                            ("SchedulingClass", ctypes.c_uint32),
                        ]

                    class _EXT_LIMIT(ctypes.Structure):
                        _fields_ = [
                            ("BasicLimitInformation", _BASIC_LIMIT),
                            ("IoInfo", _IO_COUNTERS),
                            ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t),
                            ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t),
                        ]

                    info = _EXT_LIMIT()
                    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    ok = k32.SetInformationJobObject(
                        handle, 9, ctypes.byref(info), ctypes.sizeof(info)
                    )
                    if ok:
                        self._handle = int(handle)
                    else:
                        k32.CloseHandle(handle)
            except Exception as exc:
                logger.debug("Could not initialize Windows Job Object: %s", exc)

    def assign_process(self, proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
        if os.name != "nt" or not self._handle:
            return
        try:
            k32 = ctypes.windll.kernel32
            # _handle on Popen is an internal Win32 HANDLE
            proc_handle = getattr(proc, "_handle", None)
            if proc_handle:
                k32.AssignProcessToJobObject(self._handle, int(proc_handle))
        except Exception as exc:
            logger.debug("AssignProcessToJobObject failed: %s", exc)

    def close(self) -> None:
        if os.name == "nt" and self._handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


def apply_below_normal_priority(pid: int) -> None:
    """Set child process priority to below-normal (FR-56)."""
    try:
        p = psutil.Process(pid)
        if os.name == "nt":
            p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            p.nice(10)
    except (psutil.Error, OSError):
        pass


def set_host_keep_awake(enable: bool) -> None:
    """Prevent Windows host from sleeping during a run and restore on completion (FR-5)."""
    if os.name == "nt":
        try:
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            flags = (ES_CONTINUOUS | ES_SYSTEM_REQUIRED) if enable else ES_CONTINUOUS
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        except Exception:
            pass


def is_on_battery() -> bool:
    """Return True if the host is currently running on battery power (FR-59)."""
    try:
        bat = psutil.sensors_battery()
        if bat is None:
            return False
        return not bool(bat.power_plugged)
    except Exception:
        return False


class GpuMonitor:
    """Samples GPU total and video-encode engine utilisation across NVIDIA/Windows/Linux (FR-57)."""

    def __init__(self) -> None:
        self._nvml_ready = False
        self._nvml_handle = None
        self._backend = "none"
        self._supports_encode_engine = False
        self._cache_lock = threading.Lock()
        self._last_sample_ts = 0.0
        self._cached_sample: tuple[float | None, float | None] = (None, None)
        self._init_backend()

    def _init_backend(self) -> None:
        # 1. Try NVIDIA NVML via pynvml (provided by nvidia-ml-py)
        try:
            import pynvml

            pynvml.nvmlInit()
            count = pynvml.nvmlDeviceGetCount()
            if count > 0:
                self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                self._nvml_ready = True
                self._backend = "nvml"
                self._supports_encode_engine = True
                return
        except Exception:
            pass

        # 2. Linux sysfs fallback
        if platform.system() == "Linux":
            from pathlib import Path

            for p in Path("/sys/class/drm").glob("card*/device/gpu_busy_percent"):
                if p.is_file():
                    self._backend = f"sysfs:{p}"
                    self._supports_encode_engine = False
                    return

        # 3. Windows GPU Engine performance counters fallback (if non-NVIDIA GPU)
        if os.name == "nt":
            self._backend = "windows_perf"
            self._supports_encode_engine = True

    @property
    def available(self) -> bool:
        return self._backend != "none"

    @property
    def backend_name(self) -> str:
        return self._backend

    @property
    def supports_encode_engine(self) -> bool:
        return self._supports_encode_engine

    def sample(self) -> tuple[float | None, float | None]:
        """Return (total_gpu_percent, video_encode_engine_percent) with rate-limited caching."""
        if self._backend == "none":
            return None, None
        ttl = 3.0 if self._backend == "windows_perf" else 0.5
        now = time.monotonic()
        with self._cache_lock:
            if self._last_sample_ts > 0.0 and (now - self._last_sample_ts) < ttl:
                return self._cached_sample

        result: tuple[float | None, float | None] = (None, None)
        if self._nvml_ready and self._nvml_handle is not None:
            try:
                import pynvml

                rates = pynvml.nvmlDeviceGetUtilizationRates(self._nvml_handle)
                total = float(rates.gpu)
                try:
                    enc_util, _period = pynvml.nvmlDeviceGetEncoderUtilization(self._nvml_handle)
                    enc = float(enc_util)
                except Exception:
                    enc = None
                result = (total, enc)
            except Exception:
                result = (None, None)
        elif self._backend.startswith("sysfs:"):
            from pathlib import Path

            try:
                val = float(Path(self._backend[6:]).read_text(encoding="utf-8").strip())
                result = (val, None)
            except Exception:
                result = (None, None)
        elif self._backend == "windows_perf":
            result = self._sample_windows_gpu_engine()
            if result == (None, None):
                # Headless VM / no GPU performance counters available: disable to avoid repeated PowerShell spawns
                self._backend = "none"

        with self._cache_lock:
            self._cached_sample = result
            self._last_sample_ts = time.monotonic()
        return result

    @staticmethod
    def _sample_windows_gpu_engine() -> tuple[float | None, float | None]:
        """Query Windows GPU Engine performance counters via PowerShell/typeperf."""
        try:
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-Command",
                    "(Get-Counter '\\GPU Engine(*)\\Utilization Percentage' -ErrorAction SilentlyContinue).CounterSamples | "
                    "ForEach-Object { \"$($_.InstanceName)=$($_.CookedValue)\" }",
                ],
                capture_output=True,
                text=True,
                timeout=3.0,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None, None
            total = 0.0
            encode = 0.0
            for line in proc.stdout.splitlines():
                if "=" not in line:
                    continue
                inst, val_str = line.rsplit("=", 1)
                try:
                    v = float(val_str)
                except ValueError:
                    continue
                total += v
                if "engtype_videoencode" in inst.lower():
                    encode += v
            return min(100.0, total), min(100.0, encode)
        except Exception:
            return None, None

    def shutdown(self) -> None:
        if self._nvml_ready:
            try:
                import pynvml

                pynvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml_ready = False


class ProcessDutyCycleLimiter:
    """Closed-loop GPU usage cap & auto-pause controller for an active ffmpeg process (FR-57, FR-59).

    Uses 250-500ms suspend/resume slices with hysteresis and guarantees process resume
    in `finally` + watchdog so a crash or cancel can never leave a frozen encoder.
    """

    def __init__(
        self,
        pid: int,
        limits: ResourceLimits,
        gpu_monitor: GpuMonitor,
        *,
        is_gpu_encode: bool,
        pause_event: threading.Event | None = None,
        cancel_event: threading.Event | None = None,
        slice_sec: float = 0.30,
    ) -> None:
        self.pid = pid
        self.limits = limits
        self.gpu_monitor = gpu_monitor
        self.is_gpu_encode = is_gpu_encode
        self.pause_event = pause_event or threading.Event()
        self.cancel_event = cancel_event or threading.Event()
        self.slice_sec = max(0.20, min(0.50, slice_sec))
        self._stop = threading.Event()
        self._suspended = False
        self._thread: threading.Thread | None = None
        self.last_snapshot = SystemLoadSnapshot()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run_loop, name=f"reclaim-limiter-{self.pid}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._ensure_resumed()

    def _safe_suspend(self, proc: psutil.Process) -> None:
        if not self._suspended:
            try:
                proc.suspend()
                self._suspended = True
            except psutil.Error:
                pass

    def _ensure_resumed(self) -> None:
        if self._suspended:
            try:
                psutil.Process(self.pid).resume()
            except psutil.Error:
                pass
            self._suspended = False

    def _run_loop(self) -> None:
        try:
            proc = psutil.Process(self.pid)
        except psutil.Error:
            return

        hysteresis = 5.0
        try:
            while not self._stop.is_set():
                if self.cancel_event.is_set():
                    self._ensure_resumed()
                    try:
                        proc.terminate()
                    except psutil.Error:
                        pass
                    return

                if not proc.is_running():
                    return

                # 1. Explicit user pause
                if self.pause_event.is_set():
                    self._safe_suspend(proc)
                    self.last_snapshot.paused_reason = "Paused by user"
                    self._stop.wait(self.slice_sec)
                    continue

                # 2. Battery auto-pause (FR-59)
                on_bat = is_on_battery()
                self.last_snapshot.on_battery = on_bat
                if self.limits.pause_on_battery and on_bat:
                    self._safe_suspend(proc)
                    self.last_snapshot.paused_reason = "Paused (on battery power)"
                    self._stop.wait(1.0)
                    continue

                # 3. Sample GPU utilisation (FR-57, FR-59)
                total_gpu, enc_gpu = self.gpu_monitor.sample() if self.gpu_monitor.available else (None, None)
                self.last_snapshot.gpu_total_percent = total_gpu
                self.last_snapshot.gpu_encode_percent = enc_gpu
                self.last_snapshot.cpu_percent = psutil.cpu_percent(interval=None)
                self.last_snapshot.paused_reason = ""
                self.last_snapshot.throttled = False

                # Check external GPU-busy auto-pause (when suspended, high GPU means another app is busy)
                busy_cap = self.limits.pause_when_gpu_busy_percent
                if busy_cap is not None and total_gpu is not None:
                    if self._suspended and total_gpu >= busy_cap:
                        self.last_snapshot.paused_reason = f"Yielding to busy GPU ({total_gpu:.0f}%)"
                        self._stop.wait(0.5)
                        continue

                # Check GPU usage limit duty cycle (FR-57)
                cap = self.limits.gpu_usage_limit_percent
                if self.is_gpu_encode and cap is not None and cap < 100:
                    metric = (
                        enc_gpu
                        if (self.limits.gpu_limit_scope == "encode_engine" and enc_gpu is not None)
                        else total_gpu
                    )
                    if metric is not None:
                        if not self._suspended and metric > (cap + hysteresis):
                            self._safe_suspend(proc)
                            self.last_snapshot.throttled = True
                            # Sleep proportional to overshoot, bounded to 250-500ms slices
                            off_time = min(0.50, max(0.25, self.slice_sec * (1.0 - cap / 100.0) * 1.4))
                            self._stop.wait(off_time)
                            continue
                        if self._suspended and metric <= max(5.0, cap - hysteresis):
                            self._ensure_resumed()
                            self._stop.wait(self.slice_sec)
                            continue
                        if self._suspended:
                            # Duty-cycle resume window so encoder makes steady progress even if total GPU stays warm
                            self._ensure_resumed()
                            on_time = max(0.15, self.slice_sec * (cap / 100.0))
                            self._stop.wait(on_time)
                            continue

                self._ensure_resumed()
                self._stop.wait(self.slice_sec)
        finally:
            # Watchdog guarantee: never leave ffmpeg suspended on exit or exception
            self._ensure_resumed()


class PhotoRateLimiter:
    """Images-per-second speed cap for photo workers (FR-58)."""

    def __init__(self, limits: ResourceLimits) -> None:
        self.limits = limits
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait_slot(self, cancel_event: threading.Event | None = None) -> None:
        rate = self.limits.photo_rate_limit_ips
        if rate is None or rate <= 0:
            return
        interval = 1.0 / rate
        with self._lock:
            now = time.monotonic()
            wait_sec = max(0.0, self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + interval
        if wait_sec > 0:
            if cancel_event:
                cancel_event.wait(wait_sec)
            else:
                time.sleep(wait_sec)
