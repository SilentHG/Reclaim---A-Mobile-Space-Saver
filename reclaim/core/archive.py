"""Original file archiving, retention pruning, and verified restore (FR-31, FR-32)."""

from __future__ import annotations

import hashlib
import logging
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from reclaim import __staging_dirname__
from reclaim.core.adb import (
    AdbClient,
    AdbError,
    quote_remote_path,
    safe_remove_remote_staging_dir,
    safe_remove_remote_temp_file,
)
from reclaim.core.db import Database, FileRow
from reclaim.core.device_scan import get_volume_root_for_path
from reclaim.core.tools import (
    default_archive_dir,
    ensure_user_private_dir,
    sanitize_host_relpath,
    sha256_file,
    to_long_path,
)
from reclaim.core.types import DeviceInfo, FileState

logger = logging.getLogger(__name__)


def build_archive_path(
    archive_root: Path,
    device: DeviceInfo,
    run_id: str,
    remote_path: str,
) -> Path:
    """FR-31: Archive/<device-model-serial>/<run-id>/<original relative path>."""
    rel = sanitize_host_relpath(remote_path)
    return archive_root / device.safe_folder_id / run_id / rel


def archive_original_file(
    local_original: Path,
    archive_root: Path,
    device: DeviceInfo,
    run_id: str,
    remote_path: str,
    expected_sha256: str | None = None,
) -> tuple[Path, str]:
    """Stream-copy original to the host archive and verify its SHA-256 hash (FR-31)."""
    dest = build_archive_path(archive_root, device, run_id, remote_path)
    dest_long = to_long_path(dest)
    ensure_user_private_dir(dest_long.parent)

    # Stream copy + hash in one pass (never loads whole file into memory)
    h_src = hashlib.sha256()
    tmp_dest = dest_long.with_name(dest_long.name + ".reclaim_arch_tmp")
    with local_original.open("rb") as rf, tmp_dest.open("wb") as wf:
        while True:
            chunk = rf.read(1024 * 1024)
            if not chunk:
                break
            h_src.update(chunk)
            wf.write(chunk)
    shutil.copystat(local_original, tmp_dest)
    digest = h_src.hexdigest()
    if expected_sha256 and digest != expected_sha256:
        tmp_dest.unlink(missing_ok=True)
        raise OSError(f"Archive hash mismatch during copy for {remote_path}")

    # Re-read archived file to verify write integrity on disk
    verify_digest = sha256_file(tmp_dest)
    if verify_digest != digest:
        tmp_dest.unlink(missing_ok=True)
        raise OSError(f"Archive post-write verification failed for {dest}")

    tmp_dest.replace(dest_long)
    return dest, digest


def prune_expired_archives(
    archive_root: Path | None = None,
    retention_days: int | None = None,
    now: float | None = None,
) -> list[Path]:
    """Remove run archive folders older than retention_days (FR-31)."""
    if retention_days is None or retention_days <= 0:
        return []
    root = archive_root or default_archive_dir()
    if not root.is_dir():
        return []
    cutoff = (now if now is not None else time.time()) - (retention_days * 86400)
    removed: list[Path] = []
    for device_dir in root.iterdir():
        if not device_dir.is_dir():
            continue
        for run_dir in device_dir.iterdir():
            if not run_dir.is_dir():
                continue
            try:
                if run_dir.stat().st_mtime < cutoff:
                    shutil.rmtree(run_dir)
                    removed.append(run_dir)
            except OSError as exc:
                logger.warning("Failed to prune archive %s: %s", run_dir, exc)
    return removed


def compute_remote_hash(
    adb: AdbClient, serial: str, remote_path: str
) -> tuple[str, str]:
    """Compute hash on the Android device: sha256sum -> sha1sum -> md5sum (Section 7.2, V-6)."""
    q = quote_remote_path(remote_path)
    for algo, tool in (("sha256", "sha256sum"), ("sha1", "sha1sum"), ("md5", "md5sum")):
        res = adb.shell(serial, f"{tool} {q} 2>/dev/null", timeout=120.0, check=False)
        if res.returncode == 0 and res.stdout.strip():
            tok = res.stdout.strip().split()[0].lower()
            expected_len = {"sha256": 64, "sha1": 40, "md5": 32}[algo]
            if len(tok) == expected_len and all(c in "0123456789abcdef" for c in tok):
                return algo, tok
    raise AdbError(
        f"No working hash utility (sha256sum/sha1sum/md5sum) available on device for {remote_path}."
    )


def compute_local_hash(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def set_remote_mtime(adb: AdbClient, serial: str, remote_path: str, mtime: int) -> bool:
    """Set mtime on device via toybox `touch -d @<epoch>`, falling back to `touch -t` (V-3)."""
    q = quote_remote_path(remote_path)
    res = adb.shell(serial, f"touch -d @{int(mtime)} {q} 2>/dev/null", timeout=15.0, check=False)
    if res.returncode == 0:
        return True
    # Fallback: UTC timestamp YYYYMMDDhhmm.ss
    t_str = time.strftime("%Y%m%d%H%M.%S", time.gmtime(mtime))
    res2 = adb.shell(serial, f"touch -t {t_str} {q} 2>/dev/null", timeout=15.0, check=False)
    return res2.returncode == 0


def trigger_media_rescan(adb: AdbClient, serial: str, remote_path: str) -> str:
    """Trigger Android MediaStore rescan in validated order (Section 16, V-2)."""
    q = quote_remote_path(remote_path)
    r1 = adb.shell(
        serial,
        f"content call --uri content://media/ --method scan_file --arg {q} 2>/dev/null",
        timeout=30.0,
        check=False,
    )
    if r1.returncode == 0 and "Error" not in r1.stdout:
        return "content_scan_file"

    r2 = adb.shell(
        serial,
        f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d {quote_remote_path('file://' + remote_path)} 2>/dev/null",
        timeout=30.0,
        check=False,
    )
    if r2.returncode == 0:
        return "media_scanner_broadcast"

    r3 = adb.shell(
        serial,
        "content call --uri content://media/ --method scan_volume --arg external_primary 2>/dev/null",
        timeout=60.0,
        check=False,
    )
    if r3.returncode == 0:
        return "content_scan_volume"
    return "rescan_unavailable"


@dataclass(slots=True)
class RestoreReport:
    restored: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def restore_run_originals(
    adb: AdbClient,
    db: Database,
    serial: str,
    run_id: str,
    *,
    selected_paths: set[str] | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> RestoreReport:
    """FR-32: Safely push archived originals back over compressed files with hash verify + atomic mv."""
    report = RestoreReport()
    rows: list[FileRow] = db.get_run_files(run_id)
    targets = [
        r
        for r in rows
        if r.state == FileState.DONE
        and r.archive_path
        and (selected_paths is None or r.path in selected_paths)
    ]

    total = len(targets)
    staging_dirs_used: set[str] = set()

    for idx, row in enumerate(targets, start=1):
        if progress_cb:
            progress_cb(idx, total, row.path)

        arch_path = to_long_path(Path(row.archive_path))
        if not arch_path.is_file():
            report.failed.append((row.path, f"Archive file missing on host: {row.archive_path}"))
            continue

        # Verify local archive matches recorded original hash before pushing
        if row.sha256_original:
            actual_arch_sha = sha256_file(arch_path)
            if actual_arch_sha != row.sha256_original:
                report.failed.append((row.path, "Archived original failed local SHA-256 check."))
                continue

        vol_root = get_volume_root_for_path(row.path)
        staging_dir = f"{vol_root}/{__staging_dirname__}"
        staging_dirs_used.add(staging_dir)
        remote_tmp = f"{staging_dir}/restore_{row.id}_{Path(row.path).name}"

        try:
            adb.shell(serial, f"mkdir -p {quote_remote_path(staging_dir)} && touch {quote_remote_path(staging_dir + '/.nomedia')}")
            adb.push(serial, arch_path, remote_tmp)

            # Verify remote hash + size before atomic mv
            algo, remote_digest = compute_remote_hash(adb, serial, remote_tmp)
            local_digest = compute_local_hash(arch_path, algo)
            if remote_digest != local_digest:
                safe_remove_remote_temp_file(adb, serial, remote_tmp)
                report.failed.append((row.path, "Remote hash verification failed during restore."))
                continue

            set_remote_mtime(adb, serial, remote_tmp, row.mtime)
            adb.shell(serial, f"mv -f {quote_remote_path(remote_tmp)} {quote_remote_path(row.path)}")
            trigger_media_rescan(adb, serial, row.path)
            db.log_event(
                "restore_file",
                f"Restored original for {row.path}",
                run_id=run_id,
                device_serial=serial,
                file_id=row.id,
            )
            report.restored.append(row.path)
        except (AdbError, OSError) as exc:
            report.failed.append((row.path, str(exc)))

    for sdir in staging_dirs_used:
        safe_remove_remote_staging_dir(adb, serial, sdir)

    return report
