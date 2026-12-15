"""Qt worker threads keeping all ADB, FFmpeg, and hashing off the UI thread (FR-17)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PIL import Image, ImageOps
from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtGui import QImage, QPixmap

from reclaim.core.adb import AdbClient, AdbError
from reclaim.core.archive import RestoreReport, restore_run_originals
from reclaim.core.cloud_safety import detect_cloud_apps
from reclaim.core.db import Database
from reclaim.core.device_scan import (
    detect_storage_roots,
    discover_media_files,
    find_quick_pick_shortcuts,
    get_remote_storage_space,
    list_subfolders,
)
from reclaim.core.doctor import run_doctor
from reclaim.core.hw_detect import HardwareProbeReport, probe_encoders
from reclaim.core.pipeline import (
    CompressionPipeline,
    ProgressSnapshot,
    RunResult,
    SingleFileTestResult,
    preview_single_file,
    recover_incomplete_work,
)
from reclaim.core.profiles import CompressionProfile
from reclaim.core.tools import app_cache_dir, ensure_user_private_dir
from reclaim.core.types import (
    DeviceConnectionState,
    DeviceInfo,
    DoctorReport,
    FolderEntry,
    RemoteFile,
)


class DeviceRefreshWorker(QThread):
    """Detects connected devices, storage info, shortcuts, and installed cloud apps."""

    finished_ok = Signal(list, dict)  # (devices, details_by_serial)
    failed = Signal(str)

    def __init__(self, adb: AdbClient, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._adb = adb

    def run(self) -> None:
        try:
            devices = self._adb.list_devices(enrich=True)
            details: dict[str, dict[str, object]] = {}
            for dev in devices:
                if dev.state == DeviceConnectionState.DEVICE:
                    roots = detect_storage_roots(self._adb, dev.serial)
                    dev.storage_roots = roots
                    space = get_remote_storage_space(self._adb, dev.serial, roots[0]) if roots else None
                    if space:
                        dev.total_bytes_internal, dev.free_bytes_internal = space
                    shortcuts = find_quick_pick_shortcuts(self._adb, dev.serial, roots)
                    cloud_apps = detect_cloud_apps(self._adb, dev.serial)
                    details[dev.serial] = {
                        "roots": roots,
                        "shortcuts": shortcuts,
                        "cloud_apps": cloud_apps,
                    }
            self.finished_ok.emit(devices, details)
        except Exception as exc:
            self.failed.emit(str(exc))


class SubfolderWorker(QThread):
    """Lazy-loads immediate subfolders for a single tree node (FR-10)."""

    loaded = Signal(str, list)  # (parent_path, list[FolderEntry])
    failed = Signal(str)

    def __init__(self, adb: AdbClient, serial: str, folder_path: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._adb = adb
        self._serial = serial
        self._folder_path = folder_path

    def run(self) -> None:
        try:
            subs: list[FolderEntry] = list_subfolders(self._adb, self._serial, self._folder_path)
            self.loaded.emit(self._folder_path, subs)
        except Exception as exc:
            self.failed.emit(str(exc))


class FolderFilesWorker(QThread):
    """Discovers media files under a folder off the UI thread."""

    loaded = Signal(str, list)  # (folder_path, list[RemoteFile])
    failed = Signal(str)

    def __init__(
        self,
        adb: AdbClient,
        db: Database,
        serial: str,
        folder_path: str,
        recursive: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._adb = adb
        self._db = db
        self._serial = serial
        self._folder_path = folder_path
        self._recursive = recursive

    def run(self) -> None:
        try:
            files = discover_media_files(
                self._adb, self._serial, self._folder_path, recursive=self._recursive
            )
            processed = self._db.get_processed_paths(self._serial)
            for f in files:
                if f.path in processed:
                    f.already_processed = True
            self.loaded.emit(self._folder_path, files)
        except Exception as exc:
            self.failed.emit(str(exc))


class ThumbnailLoaderWorker(QThread):
    """Lazily pulls and caches small photo thumbnails with a configurable size cap (FR-14)."""

    thumbnailReady = Signal(str, QImage)

    def __init__(
        self,
        adb: AdbClient,
        serial: str,
        remote_path: str,
        file_size: int,
        max_pull_bytes: int = 8 * 1024 * 1024,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._adb = adb
        self._serial = serial
        self._remote_path = remote_path
        self._file_size = file_size
        self._max_pull_bytes = max_pull_bytes

    def run(self) -> None:
        if self._file_size <= 0 or self._file_size > self._max_pull_bytes:
            return
        cache_dir = ensure_user_private_dir(app_cache_dir() / "thumbs")
        key = hashlib.sha256(f"{self._serial}:{self._remote_path}:{self._file_size}".encode()).hexdigest()[:24]
        thumb_path = cache_dir / f"{key}.jpg"
        try:
            if not thumb_path.is_file():
                raw_tmp = cache_dir / f"raw_{key}{Path(self._remote_path).suffix}"
                self._adb.pull(self._serial, self._remote_path, raw_tmp, timeout=20.0)
                try:
                    with Image.open(raw_tmp) as im:
                        im = ImageOps.exif_transpose(im)
                        im.thumbnail((96, 96))
                        if im.mode != "RGB":
                            im = im.convert("RGB")
                        im.save(thumb_path, format="JPEG", quality=75)
                finally:
                    raw_tmp.unlink(missing_ok=True)
            img = QImage(str(thumb_path))
            if not img.isNull():
                self.thumbnailReady.emit(self._remote_path, img)
        except Exception:
            pass


class HwProbeWorker(QThread):
    finished_ok = Signal(object)  # HardwareProbeReport

    def __init__(self, force_reprobe: bool = False, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._force = force_reprobe

    def run(self) -> None:
        rep: HardwareProbeReport = probe_encoders(use_cache=True, force_reprobe=self._force)
        self.finished_ok.emit(rep)


class DoctorWorker(QThread):
    finished_ok = Signal(object)  # DoctorReport

    def __init__(self, adb: AdbClient | None = None, probe_hw: bool = True, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._adb = adb
        self._probe_hw = probe_hw

    def run(self) -> None:
        rep: DoctorReport = run_doctor(adb_client=self._adb, probe_encoders=self._probe_hw)
        self.finished_ok.emit(rep)


class SingleFileTestWorker(QThread):
    """FR-16: Compress one chosen file locally without modifying the phone."""

    finished_ok = Signal(object)  # SingleFileTestResult
    failed = Signal(str)

    def __init__(
        self,
        adb: AdbClient,
        serial: str,
        remote_file: RemoteFile,
        profile: CompressionProfile,
        hw_report: HardwareProbeReport | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._adb = adb
        self._serial = serial
        self._file = remote_file
        self._profile = profile
        self._hw = hw_report

    def run(self) -> None:
        try:
            work_dir = ensure_user_private_dir(app_cache_dir() / "test_preview")
            res: SingleFileTestResult = preview_single_file(
                self._adb,
                self._serial,
                self._file,
                self._profile,
                work_dir,
                hw_report=self._hw,
            )
            self.finished_ok.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class PipelineWorker(QThread):
    """Executes CompressionPipeline off the UI thread and streams ProgressSnapshot via Qt signals."""

    progressUpdated = Signal(object)  # ProgressSnapshot
    logEmitted = Signal(str, str)     # (level, message)
    completed = Signal(object)        # RunResult
    failed = Signal(str)

    def __init__(
        self,
        adb: AdbClient,
        db: Database,
        device: DeviceInfo,
        profile: CompressionProfile,
        files: list[RemoteFile],
        *,
        dry_run: bool = False,
        archive_root: Path | None = None,
        hw_report: HardwareProbeReport | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._dry_run = dry_run
        self._files = files
        self.pipeline = CompressionPipeline(
            adb,
            db,
            device,
            profile,
            archive_root=archive_root,
            hw_report=hw_report,
            progress_cb=self._on_progress,
            log_cb=self._on_log,
        )
        self._adb = adb
        self._db = db
        self._device = device

    def _on_progress(self, snap: ProgressSnapshot) -> None:
        self.progressUpdated.emit(snap)

    def _on_log(self, level: str, msg: str) -> None:
        self.logEmitted.emit(level, msg)

    def pause(self) -> None:
        self.pipeline.pause()

    def resume(self) -> None:
        self.pipeline.resume()

    def cancel(self) -> None:
        self.pipeline.cancel()

    def run(self) -> None:
        try:
            if not self._dry_run:
                recover_incomplete_work(self._adb, self._db, self._device.serial)
            result: RunResult = self.pipeline.run(self._files, dry_run=self._dry_run)
            self.completed.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


class RestoreWorker(QThread):
    """FR-32: Restores archived originals back onto the phone off the UI thread."""

    progressUpdated = Signal(int, int, str)
    completed = Signal(object)  # RestoreReport
    failed = Signal(str)

    def __init__(
        self,
        adb: AdbClient,
        db: Database,
        serial: str,
        run_id: str,
        selected_paths: set[str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._adb = adb
        self._db = db
        self._serial = serial
        self._run_id = run_id
        self._selected = selected_paths

    def run(self) -> None:
        try:
            rep: RestoreReport = restore_run_originals(
                self._adb,
                self._db,
                self._serial,
                self._run_id,
                selected_paths=self._selected,
                progress_cb=lambda i, n, p: self.progressUpdated.emit(i, n, p),
            )
            self.completed.emit(rep)
        except (AdbError, OSError) as exc:
            self.failed.emit(str(exc))


def pixmap_from_qimage(img: QImage) -> QPixmap:
    return QPixmap.fromImage(img)
