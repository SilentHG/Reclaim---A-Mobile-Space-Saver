"""ADB subprocess wrapper with safe quoting, retries, timeouts, and per-device locking."""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

import psutil

from reclaim.core.tools import app_cache_dir, ensure_user_private_dir, resolve_tool
from reclaim.core.types import DeviceConnectionState, DeviceInfo

logger = logging.getLogger(__name__)

_DISCONNECT_MARKERS = (
    "device not found",
    "device offline",
    "error: closed",
    "protocol fault",
    "no devices/emulators found",
    "cannot connect to daemon",
    "error: device '",
    "adb: error: failed to get feature set",
)
_UNAUTHORIZED_MARKERS = ("device unauthorized", "unauthorized")


class AdbError(RuntimeError):
    """Base error for ADB operations."""


class AdbNotFoundError(AdbError):
    """Raised when adb binary cannot be located."""


class AdbDisconnectedError(AdbError):
    """Raised when a device disconnects mid-operation."""


class AdbUnauthorizedError(AdbError):
    """Raised when USB debugging authorization is missing or revoked."""


class AdbTimeoutError(AdbError):
    """Raised when an ADB command exceeds its timeout."""


class DeviceLockedError(AdbError):
    """Raised when another Reclaim run is already active for the same serial."""


@dataclass(slots=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


def quote_remote_path(path: str) -> str:
    """Safely shell-quote an Android device path for `adb shell` (Section 7.2).

    Because `adb shell` joins arguments into a single remote sh command string,
    every device path MUST be quoted with shlex.quote.
    """
    return shlex.quote(path)


_ALLOWED_STAGING_NAMES = frozenset({".reclaim_tmp", ".mediashrink_tmp"})


def _validate_clean_posix_path(path: str) -> list[str]:
    if not path or not path.startswith("/"):
        raise ValueError(f"Refusing remote delete on non-absolute path: {path!r}")
    parts = [p for p in path.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise ValueError(f"Refusing remote delete on unsafe path: {path!r}")
    return parts


def safe_remove_remote_staging_dir(adb: AdbClient, serial: str, staging_dir: str) -> None:
    """Strictly remove ONLY a verified Reclaim staging directory (`.../.reclaim_tmp`)."""
    norm = staging_dir.rstrip("/")
    parts = _validate_clean_posix_path(norm)
    if len(parts) < 2 or parts[-1] not in _ALLOWED_STAGING_NAMES:
        raise ValueError(
            f"Refusing recursive remote delete on non-staging directory: {staging_dir!r}"
        )
    adb.shell(serial, f"rm -rf {quote_remote_path(norm)}", timeout=30.0, check=False)


def safe_remove_remote_temp_file(adb: AdbClient, serial: str, remote_temp_path: str) -> None:
    """Strictly remove ONLY a single file located inside a `.reclaim_tmp/` staging folder."""
    norm = remote_temp_path.rstrip("/")
    parts = _validate_clean_posix_path(norm)
    if len(parts) < 3 or parts[-2] not in _ALLOWED_STAGING_NAMES:
        raise ValueError(
            f"Refusing temp file delete outside staging directory: {remote_temp_path!r}"
        )
    adb.shell(serial, f"rm -f {quote_remote_path(norm)}", timeout=15.0, check=False)


def safe_remove_converted_source_file(
    adb: AdbClient, serial: str, old_path: str, verified_new_path: str
) -> None:
    """Remove the old extension file ONLY after opt-in format conversion verified the new file exists."""
    norm_old = old_path.rstrip("/")
    norm_new = verified_new_path.rstrip("/")
    old_parts = _validate_clean_posix_path(norm_old)
    _validate_clean_posix_path(norm_new)
    if norm_old == norm_new or len(old_parts) < 2 or "." not in old_parts[-1]:
        raise ValueError(f"Refusing source cleanup for invalid conversion paths: {old_path!r} -> {verified_new_path!r}")
    # Confirm new file is actually present on device before removing old file
    chk = adb.shell(serial, f"test -f {quote_remote_path(norm_new)} && echo OK", timeout=10.0, check=False)
    if "OK" not in chk.stdout:
        raise AdbError(f"Refusing to delete {old_path!r}: converted replacement {verified_new_path!r} not found.")
    adb.shell(serial, f"rm -f {quote_remote_path(norm_old)}", timeout=15.0, check=False)


def parse_adb_devices_output(stdout: str) -> list[DeviceInfo]:
    """Parse `adb devices -l` output into DeviceInfo objects (FR-2)."""
    devices: list[DeviceInfo] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices attached") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        raw_state = parts[1]
        if raw_state == "no" and len(parts) >= 3 and parts[2] == "permissions":
            state = DeviceConnectionState.NO_PERMISSIONS
            kv_tokens = parts[3:]
        else:
            try:
                state = DeviceConnectionState(raw_state)
            except ValueError:
                state = DeviceConnectionState.UNKNOWN
            kv_tokens = parts[2:]

        kv: dict[str, str] = {}
        for tok in kv_tokens:
            if ":" in tok:
                k, v = tok.split(":", 1)
                kv[k] = v

        devices.append(
            DeviceInfo(
                serial=serial,
                state=state,
                model=kv.get("model", "Unknown"),
                product=kv.get("product", ""),
                device_code=kv.get("device", ""),
            )
        )
    return devices


@runtime_checkable
class AdbClient(Protocol):
    """Protocol implemented by SubprocessAdbClient and FakeAdbClient."""

    def version(self) -> str: ...

    def list_devices(self, enrich: bool = True) -> list[DeviceInfo]: ...

    def shell(
        self,
        serial: str,
        command: str,
        timeout: float = 30.0,
        check: bool = True,
    ) -> CommandResult: ...

    def pull(
        self,
        serial: str,
        remote_path: str,
        local_path: Path,
        timeout: float = 600.0,
    ) -> None: ...

    def push(
        self,
        serial: str,
        local_path: Path,
        remote_path: str,
        timeout: float = 600.0,
    ) -> None: ...

    def get_prop(self, serial: str, prop: str) -> str: ...

    def is_device_connected(self, serial: str) -> bool: ...


class SubprocessAdbClient:
    """Real ADB client using subprocess argument lists (never shell=True, FR-3, FR-54)."""

    def __init__(
        self,
        adb_path: Path | str | None = None,
        retries: int = 2,
        retry_delay: float = 0.5,
    ) -> None:
        if adb_path is not None:
            self.adb_path = Path(adb_path)
        else:
            res = resolve_tool("adb")
            if res.path is None or res.checksum_ok is False:
                raise AdbNotFoundError(res.error or "adb binary not found")
            self.adb_path = res.path
        self.retries = max(0, retries)
        self.retry_delay = retry_delay

    def _run(
        self,
        args: list[str],
        timeout: float = 30.0,
        allow_retry: bool = False,
    ) -> CommandResult:
        cmd = [str(self.adb_path), *args]
        attempts = 1 + (self.retries if allow_retry else 0)
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    shell=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except subprocess.TimeoutExpired as exc:
                last_exc = AdbTimeoutError(
                    f"ADB command timed out after {timeout:.0f}s: {' '.join(args[:4])}"
                )
                if attempt + 1 < attempts:
                    time.sleep(self.retry_delay)
                    continue
                raise last_exc from exc
            except OSError as exc:
                raise AdbError(f"Failed to launch adb: {exc}") from exc

            # Only inspect stderr for ADB transport errors — never stdout, which carries
            # remote command output (e.g. filenames like "Closed_Open.png" during `find`).
            stderr_low = (proc.stderr or "").lower()
            if proc.returncode != 0 and stderr_low:
                if any(m in stderr_low for m in _UNAUTHORIZED_MARKERS):
                    raise AdbUnauthorizedError(
                        proc.stderr.strip() or "Device unauthorized: accept the USB debugging prompt."
                    )
                if any(m in stderr_low for m in _DISCONNECT_MARKERS):
                    raise AdbDisconnectedError(
                        proc.stderr.strip() or "Android device disconnected."
                    )
            return CommandResult(proc.returncode, proc.stdout, proc.stderr)
        assert last_exc is not None
        raise last_exc

    def version(self) -> str:
        res = self._run(["version"], timeout=10.0)
        if res.returncode != 0:
            raise AdbError(res.stderr.strip() or "Unable to query adb version")
        first_line = res.stdout.strip().splitlines()[0] if res.stdout.strip() else "adb"
        return first_line

    def list_devices(self, enrich: bool = True) -> list[DeviceInfo]:
        res = self._run(["devices", "-l"], timeout=15.0, allow_retry=True)
        if res.returncode != 0:
            raise AdbError(res.stderr.strip() or "adb devices failed")
        devices = parse_adb_devices_output(res.stdout)
        if enrich:
            for dev in devices:
                if dev.state == DeviceConnectionState.DEVICE:
                    try:
                        ver = self.get_prop(dev.serial, "ro.build.version.release")
                        sdk = self.get_prop(dev.serial, "ro.build.version.sdk")
                        model_prop = self.get_prop(dev.serial, "ro.product.model")
                        if ver:
                            dev.android_version = ver
                        if sdk.isdigit():
                            dev.sdk_int = int(sdk)
                        if model_prop and dev.model in ("", "Unknown"):
                            dev.model = model_prop
                    except AdbError:
                        pass
        return devices

    def get_prop(self, serial: str, prop: str) -> str:
        res = self.shell(serial, f"getprop {shlex.quote(prop)}", timeout=10.0, check=False)
        return res.stdout.strip()

    def is_device_connected(self, serial: str) -> bool:
        try:
            devices = self.list_devices(enrich=False)
        except AdbError:
            return False
        return any(
            d.serial == serial and d.state == DeviceConnectionState.DEVICE for d in devices
        )

    def shell(
        self,
        serial: str,
        command: str,
        timeout: float = 30.0,
        check: bool = True,
    ) -> CommandResult:
        # Always pass -s <serial> (FR-3). Append exit status sentinel because older adb
        # versions did not propagate remote shell exit codes reliably.
        res = self._run(["-s", serial, "shell", command], timeout=timeout, allow_retry=False)
        if check and res.returncode != 0:
            raise AdbError(
                f"adb shell failed (exit {res.returncode}): {res.stderr.strip() or res.stdout.strip()}"
            )
        return res

    def pull(
        self,
        serial: str,
        remote_path: str,
        local_path: Path,
        timeout: float = 600.0,
    ) -> None:
        local_path.parent.mkdir(parents=True, exist_ok=True)
        res = self._run(
            ["-s", serial, "pull", "-a", remote_path, str(local_path)],
            timeout=timeout,
            allow_retry=False,
        )
        if res.returncode != 0:
            raise AdbError(
                f"adb pull failed for {remote_path}: {res.stderr.strip() or res.stdout.strip()}"
            )

    def push(
        self,
        serial: str,
        local_path: Path,
        remote_path: str,
        timeout: float = 600.0,
    ) -> None:
        if not local_path.is_file():
            raise FileNotFoundError(f"Local file not found for adb push: {local_path}")
        res = self._run(
            ["-s", serial, "push", str(local_path), remote_path],
            timeout=timeout,
            allow_retry=False,
        )
        if res.returncode != 0:
            raise AdbError(
                f"adb push failed for {remote_path}: {res.stderr.strip() or res.stdout.strip()}"
            )


class DeviceLock:
    """Per-serial lock file preventing two concurrent runs on the same device (Section 12)."""

    def __init__(self, serial: str, lock_dir: Path | None = None) -> None:
        self.serial = serial
        safe_serial = re.sub(r"[^A-Za-z0-9_.-]", "_", serial)
        base = lock_dir or (app_cache_dir() / "locks")
        ensure_user_private_dir(base)
        self.lock_path = base / f"device_{safe_serial}.lock"
        self._acquired = False

    def acquire(self) -> None:
        if self._acquired:
            return
        for _ in range(2):
            try:
                fd = os.open(
                    str(self.lock_path),
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                )
                try:
                    os.write(fd, f"{os.getpid()}\n{self.serial}\n".encode())
                finally:
                    os.close(fd)
                self._acquired = True
                return
            except FileExistsError as exc:
                if self._is_stale():
                    try:
                        self.lock_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
                raise DeviceLockedError(
                    f"Another Reclaim run is already active for device '{self.serial}'."
                ) from exc
        raise DeviceLockedError(
            f"Another Reclaim run is already active for device '{self.serial}'."
        )

    def _is_stale(self) -> bool:
        try:
            text = self.lock_path.read_text(encoding="utf-8").strip()
            first = text.splitlines()[0] if text else ""
            pid = int(first)
            return not psutil.pid_exists(pid)
        except (OSError, ValueError):
            return True

    def release(self) -> None:
        if self._acquired:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._acquired = False

    def __enter__(self) -> DeviceLock:
        self.acquire()
        return self

    def __exit__(self, *_: object) -> None:
        self.release()
