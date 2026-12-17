"""Main Reclaim PySide6 window with persistent sidebar, Basic/Advanced toggle, and 7 wizard steps."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from reclaim import __app_name__, __version__
from reclaim.core.adb import AdbClient, AdbError, SubprocessAdbClient
from reclaim.core.cloud_safety import CloudAppInfo
from reclaim.core.db import Database
from reclaim.core.device_scan import SelectionModel
from reclaim.core.device_state import restore_device_state
from reclaim.core.hw_detect import HardwareProbeReport
from reclaim.core.pipeline import RunResult, SingleFileTestResult
from reclaim.core.reporting import build_run_report, configure_logging
from reclaim.core.types import DeviceInfo, DoctorReport, FolderEntry
from reclaim.gui.pages.cloud_page import CloudPage
from reclaim.gui.pages.connect_page import ConnectPage
from reclaim.gui.pages.diagnostics_page import DiagnosticsPage
from reclaim.gui.pages.media_page import MediaPage
from reclaim.gui.pages.progress_page import ProgressPage
from reclaim.gui.pages.quality_page import QualityPage
from reclaim.gui.pages.results_page import ResultsPage
from reclaim.gui.pages.review_page import ReviewPage
from reclaim.gui.theme import polish_input_widgets
from reclaim.gui.widgets import AboutDialog, BeforeAfterDialog
from reclaim.gui.workers import (
    DeviceRefreshWorker,
    DoctorWorker,
    FolderFilesWorker,
    HwProbeWorker,
    PipelineWorker,
    RestoreWorker,
    SingleFileTestWorker,
    SubfolderWorker,
    ThumbnailLoaderWorker,
    pixmap_from_qimage,
)


class ReclaimMainWindow(QMainWindow):
    """Wizard-style main window following Section 10."""

    IDX_CONNECT = 0
    IDX_MEDIA = 1
    IDX_QUALITY = 2
    IDX_CLOUD = 3
    IDX_REVIEW = 4
    IDX_PROGRESS = 5
    IDX_RESULTS = 6
    IDX_DIAGNOSTICS = 7

    def __init__(
        self,
        adb_client: AdbClient | None = None,
        db: Database | None = None,
        auto_start_probes: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        configure_logging()
        self.setWindowTitle(f"{__app_name__} v{__version__}")
        self.resize(1120, 740)

        self._settings = QSettings("Reclaim", "ReclaimDesktop")
        self._db = db or Database()
        self._adb: AdbClient | None = adb_client
        if self._adb is None:
            try:
                self._adb = SubprocessAdbClient()
            except AdbError:
                self._adb = None

        self._device: DeviceInfo | None = None
        self._device_details: dict[str, dict[str, object]] = {}
        self._hw_report: HardwareProbeReport | None = None
        self._selection = SelectionModel()
        self._workers: list[object] = []
        self._pipeline_worker: PipelineWorker | None = None

        self._build_ui()
        polish_input_widgets(self)
        self._restore_ui_preferences()

        if auto_start_probes:
            self._start_hw_probe(force=False)
            self._refresh_devices()
            self._run_diagnostics()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- Header bar with Basic / Advanced switch (Section 3 & 10) ----
        header = QFrame()
        header.setObjectName("HeaderBar")
        hdr_lay = QHBoxLayout(header)
        hdr_lay.setContentsMargins(18, 12, 18, 12)
        lbl_brand = QLabel(
            f"<span style='font-size:18px; font-weight:700;'>{__app_name__}</span>"
            f"  <span style='opacity:0.65; font-size:12px;'>Free up Android storage safely</span>"
        )
        hdr_lay.addWidget(lbl_brand)
        hdr_lay.addStretch(1)

        self.chk_advanced = QCheckBox("Advanced options")
        self.chk_advanced.setToolTip("Show encoder selection, GPU/CPU limits, custom quality, HDR/AV1, and diagnostics.")
        self.chk_advanced.toggled.connect(self._on_advanced_toggled)
        hdr_lay.addWidget(self.chk_advanced)

        btn_about = QPushButton("About")
        btn_about.clicked.connect(lambda: AboutDialog(self).exec())
        hdr_lay.addWidget(btn_about)
        outer.addWidget(header)

        # ---- Body: persistent sidebar + stacked wizard pages ----
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("SidebarList")
        self.sidebar.setFixedWidth(210)
        self.sidebar.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.sidebar.setMouseTracking(True)
        for label in (
            "1. Connect",
            "2. Choose media",
            "3. Quality",
            "4. Cloud check",
            "5. Review",
            "6. Progress",
            "7. Results",
            "Diagnostics",
        ):
            self.sidebar.addItem(QListWidgetItem(label))
        self.sidebar.currentRowChanged.connect(self._on_sidebar_changed)
        body.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.connect_page = ConnectPage()
        self.media_page = MediaPage(self._selection)
        self.quality_page = QualityPage()
        self.cloud_page = CloudPage()
        self.review_page = ReviewPage()
        self.progress_page = ProgressPage()
        self.results_page = ResultsPage()
        self.diagnostics_page = DiagnosticsPage()

        for page in (
            self.connect_page,
            self.media_page,
            self.quality_page,
            self.cloud_page,
            self.review_page,
            self.progress_page,
            self.results_page,
            self.diagnostics_page,
        ):
            self.stack.addWidget(page)
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)

        self._wire_signals()
        self.sidebar.setCurrentRow(self.IDX_CONNECT)

    def _wire_signals(self) -> None:
        # Step 1: Connect
        self.connect_page.refreshRequested.connect(self._refresh_devices)
        self.connect_page.deviceSelected.connect(self._on_device_selected)
        self.connect_page.continueRequested.connect(lambda: self._go_to(self.IDX_MEDIA))

        # Step 2: Media
        self.media_page.expandFolderRequested.connect(self._load_subfolders)
        self.media_page.loadFolderFilesRequested.connect(self._load_folder_files)
        self.media_page.thumbnailRequested.connect(self._load_thumbnail)
        self.media_page.backRequested.connect(lambda: self._go_to(self.IDX_CONNECT))
        self.media_page.continueRequested.connect(lambda: self._go_to(self.IDX_QUALITY))

        # Step 3: Quality
        self.quality_page.profileChanged.connect(self._on_profile_changed)
        self.quality_page.reprobeHwRequested.connect(lambda: self._start_hw_probe(force=True))
        self.quality_page.testOneFileRequested.connect(self._run_test_one_file)
        self.quality_page.backRequested.connect(lambda: self._go_to(self.IDX_MEDIA))
        self.quality_page.continueRequested.connect(lambda: self._go_to(self.IDX_CLOUD))

        # Step 4: Cloud
        self.cloud_page.backRequested.connect(lambda: self._go_to(self.IDX_QUALITY))
        self.cloud_page.continueRequested.connect(self._go_to_review)

        # Step 5: Review
        self.review_page.backRequested.connect(lambda: self._go_to(self.IDX_CLOUD))
        self.review_page.startRequested.connect(lambda: self._start_run(dry_run=False))
        self.review_page.dryRunRequested.connect(lambda: self._start_run(dry_run=True))

        # Step 6: Progress
        self.progress_page.pauseToggled.connect(self._on_pause_toggled)
        self.progress_page.cancelRequested.connect(self._on_cancel_run)

        # Step 7: Results
        self.results_page.restoreRequested.connect(self._start_restore)
        self.results_page.newRunRequested.connect(lambda: self._go_to(self.IDX_MEDIA))

        # Diagnostics
        self.diagnostics_page.rerunRequested.connect(self._run_diagnostics)
        self.diagnostics_page.reprobeGpuRequested.connect(lambda: self._start_hw_probe(force=True))
        self.diagnostics_page.restoreDeviceStateRequested.connect(self._restore_device_state_now)

        self.cloud_page.bind_profile(self.quality_page.current_profile())

    def _restore_ui_preferences(self) -> None:
        adv = bool(self._settings.value("advanced_mode", False, type=bool))
        self.chk_advanced.setChecked(adv)
        self._on_advanced_toggled(adv)

    def _on_advanced_toggled(self, enabled: bool) -> None:
        self._settings.setValue("advanced_mode", enabled)
        self.media_page.set_advanced_mode(enabled)
        self.quality_page.set_advanced_mode(enabled)
        self.cloud_page.set_advanced_mode(enabled)
        self.review_page.set_advanced_mode(enabled)
        self.progress_page.set_advanced_mode(enabled)

    def _go_to(self, idx: int) -> None:
        if idx == self.IDX_REVIEW:
            self._go_to_review()
            return
        self.sidebar.setCurrentRow(idx)

    def _go_to_review(self) -> None:
        # C2 enforcement: never allow advancing past Cloud check without satisfying attestation
        if not self.cloud_page.can_proceed():
            QMessageBox.warning(
                self,
                "Cloud Safety Check Required",
                "Please complete the cloud backup safety check (or choose Export-only) before reviewing.",
            )
            self.sidebar.setCurrentRow(self.IDX_CLOUD)
            return
        arch_dir_str = self.cloud_page.archive_dir_text()
        arch_path = Path(arch_dir_str) if arch_dir_str else None
        is_gpu = bool(self._hw_report and self._hw_report.working_gpu_encoders)
        self.review_page.populate(
            self._device,
            self.media_page.selected_files(),
            self.quality_page.current_profile(),
            archive_dir=arch_path,
            is_gpu=is_gpu,
        )
        self.sidebar.setCurrentRow(self.IDX_REVIEW)

    def _is_run_active(self) -> bool:
        return self._pipeline_worker is not None and self._pipeline_worker.isRunning()

    def _set_run_locked(self, locked: bool) -> None:
        """Prevent navigating back to previous pages or changing selection while a run is active."""
        for row in range(self.sidebar.count()):
            item = self.sidebar.item(row)
            if item is None:
                continue
            if locked and row != self.IDX_PROGRESS:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setToolTip("Pause/cancel or wait for the current run to finish first.")
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEnabled)
                item.setToolTip("")

    def _on_sidebar_changed(self, row: int) -> None:
        if self._is_run_active() and row != self.IDX_PROGRESS:
            self.sidebar.blockSignals(True)
            self.sidebar.setCurrentRow(self.IDX_PROGRESS)
            self.sidebar.blockSignals(False)
            self.stack.setCurrentIndex(self.IDX_PROGRESS)
            return
        if row == self.IDX_REVIEW and not self.cloud_page.can_proceed():
            self.sidebar.blockSignals(True)
            self.sidebar.setCurrentRow(self.IDX_CLOUD)
            self.sidebar.blockSignals(False)
            self.stack.setCurrentIndex(self.IDX_CLOUD)
            return
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)

    def _track_worker(self, w: object) -> None:
        self._workers.append(w)

        def _cleanup() -> None:
            if w in self._workers:
                self._workers.remove(w)

        if hasattr(w, "finished"):
            w.finished.connect(_cleanup)

    # ---- Device & Media Workers ----

    def _refresh_devices(self) -> None:
        if self._adb is None:
            self.connect_page.set_error("ADB binary was not found. Open Diagnostics for setup instructions.")
            return
        self.connect_page.set_busy(True)
        w = DeviceRefreshWorker(self._adb, self)
        w.finished_ok.connect(self._on_devices_loaded)
        w.failed.connect(self._on_devices_failed)
        self._track_worker(w)
        w.start()

    def _on_devices_loaded(self, devices: list[DeviceInfo], details: dict[str, dict[str, object]]) -> None:
        self._device_details = details
        self.connect_page.set_busy(False)
        self.connect_page.set_devices(devices)

    def _on_devices_failed(self, err: str) -> None:
        self.connect_page.set_busy(False)
        self.connect_page.set_error(err)

    def _on_device_selected(self, device: DeviceInfo | None) -> None:
        self._device = device
        if device is None:
            return
        self._db.upsert_device(device)
        prefs = self._db.get_device_preferences(device.serial)
        if prefs.get("last_profile") in ("light", "balanced", "aggressive"):
            self.quality_page.select_preset(prefs["last_profile"])

        det = self._device_details.get(device.serial, {})
        roots: list[str] = det.get("roots", device.storage_roots)  # type: ignore[assignment]
        shortcuts: list[FolderEntry] = det.get("shortcuts", [])  # type: ignore[assignment]
        cloud_apps: list[CloudAppInfo] = det.get("cloud_apps", [])  # type: ignore[assignment]

        self.media_page.set_storage_roots_and_shortcuts(roots, shortcuts)
        self.cloud_page.set_detected_apps(cloud_apps)

    def _load_subfolders(self, parent_path: str) -> None:
        if not self._adb or not self._device:
            return
        w = SubfolderWorker(self._adb, self._device.serial, parent_path, self)
        w.loaded.connect(self.media_page.populate_subfolders)
        self._track_worker(w)
        w.start()

    def _load_folder_files(self, folder_path: str) -> None:
        if not self._adb or not self._device:
            return
        self.media_page.set_loading(f"Scanning {folder_path}...")
        w = FolderFilesWorker(self._adb, self._db, self._device.serial, folder_path, True, self)
        w.loaded.connect(self.media_page.set_folder_files)
        w.failed.connect(lambda e: self.media_page.set_loading(f"Scan failed: {e}"))
        self._track_worker(w)
        w.start()

    def _load_thumbnail(self, remote_path: str, size: int) -> None:
        if not self._adb or not self._device:
            return
        w = ThumbnailLoaderWorker(self._adb, self._device.serial, remote_path, size, parent=self)
        w.thumbnailReady.connect(lambda rp, qimg: self.media_page.table_model.set_thumbnail(rp, pixmap_from_qimage(qimg)))
        self._track_worker(w)
        w.start()

    # ---- Hardware / Diagnostics / Preview ----

    def _start_hw_probe(self, force: bool = False) -> None:
        w = HwProbeWorker(force_reprobe=force, parent=self)
        w.finished_ok.connect(self._on_hw_probed)
        self._track_worker(w)
        w.start()

    def _on_hw_probed(self, hw: HardwareProbeReport) -> None:
        self._hw_report = hw
        self.quality_page.set_hardware_report(hw)

    def _on_profile_changed(self, profile) -> None:
        self.media_page.set_profile(profile)
        self.cloud_page.bind_profile(profile)
        if self._device:
            self._db.save_device_preferences(self._device.serial, last_profile=profile.preset_id)

    def _run_diagnostics(self) -> None:
        w = DoctorWorker(adb=self._adb, probe_hw=True, parent=self)
        w.finished_ok.connect(self._on_diagnostics_ready)
        self._track_worker(w)
        w.start()

    def _on_diagnostics_ready(self, report: DoctorReport) -> None:
        self.diagnostics_page.set_report(report)

    def _restore_device_state_now(self) -> None:
        if not self._adb or not self._device:
            QMessageBox.information(self, "No Device", "Connect a phone first to restore its settings.")
            return
        restored = restore_device_state(self._adb, self._db, self._device.serial)
        msg = f"Restored: {', '.join(restored)}" if restored else "No pending phone settings needed restoring."
        QMessageBox.information(self, "Phone Settings Restored", msg)

    def _run_test_one_file(self) -> None:
        if not self._adb or not self._device:
            QMessageBox.information(self, "Connect a Phone", "Connect a phone and select a file first.")
            return
        target = self.media_page.current_highlighted_file()
        if target is None:
            QMessageBox.information(self, "No File Selected", "Select or highlight a file in Step 2 first.")
            return
        self.quality_page.btn_test_one.setEnabled(False)
        self.quality_page.btn_test_one.setText("Compressing preview locally...")
        w = SingleFileTestWorker(
            self._adb, self._device.serial, target, self.quality_page.current_profile(), self._hw_report, self
        )
        w.finished_ok.connect(self._on_test_one_done)
        w.failed.connect(self._on_test_one_failed)
        self._track_worker(w)
        w.start()

    def _on_test_one_done(self, res: SingleFileTestResult) -> None:
        self.quality_page.btn_test_one.setEnabled(True)
        self.quality_page.btn_test_one.setText("Test on one file (local before/after preview, phone untouched)")
        BeforeAfterDialog(res, self).exec()

    def _on_test_one_failed(self, err: str) -> None:
        self.quality_page.btn_test_one.setEnabled(True)
        self.quality_page.btn_test_one.setText("Test on one file (local before/after preview, phone untouched)")
        QMessageBox.warning(self, "Preview Failed", err)

    # ---- Pipeline Run & Restore ----

    def _start_run(self, dry_run: bool = False) -> None:
        if not self._adb or not self._device:
            return
        if not dry_run and not self.cloud_page.can_proceed():
            QMessageBox.warning(self, "Cloud Safety Required", "Complete the cloud check first.")
            self.sidebar.setCurrentRow(self.IDX_CLOUD)
            return

        files = self.media_page.selected_files()
        if not files:
            QMessageBox.information(self, "No Files Selected", "Select at least one folder or file first.")
            return

        profile = self.quality_page.current_profile()
        arch_str = self.cloud_page.archive_dir_text()
        arch_root = Path(arch_str) if arch_str else None

        self.progress_page.reset_for_run(len(files), profile.resources)
        self.sidebar.setCurrentRow(self.IDX_PROGRESS)

        w = PipelineWorker(
            self._adb,
            self._db,
            self._device,
            profile,
            files,
            dry_run=dry_run,
            archive_root=arch_root,
            hw_report=self._hw_report,
            parent=self,
        )
        w.progressUpdated.connect(self.progress_page.update_progress)
        w.logEmitted.connect(self.progress_page.append_log)
        w.completed.connect(self._on_run_completed)
        w.failed.connect(self._on_run_failed)
        self._pipeline_worker = w
        self._track_worker(w)
        self._set_run_locked(True)
        w.start()

    def _on_pause_toggled(self, paused: bool) -> None:
        if self._pipeline_worker:
            if paused:
                self._pipeline_worker.pause()
            else:
                self._pipeline_worker.resume()

    def _on_cancel_run(self) -> None:
        if self._pipeline_worker:
            self._pipeline_worker.cancel()

    def _on_run_completed(self, result: RunResult) -> None:
        self._pipeline_worker = None
        self._set_run_locked(False)
        rep = build_run_report(self._db, result.run_id)
        self.results_page.set_report(rep)
        self.sidebar.setCurrentRow(self.IDX_RESULTS)

    def _on_run_failed(self, err: str) -> None:
        self._pipeline_worker = None
        self._set_run_locked(False)
        QMessageBox.critical(self, "Run Failed", f"Compression run stopped with an error:\n\n{err}")

    def _start_restore(self, run_id: str) -> None:
        if not self._adb or not self._device:
            return
        w = RestoreWorker(self._adb, self._db, self._device.serial, run_id, parent=self)
        w.completed.connect(
            lambda rep: QMessageBox.information(
                self,
                "Restore Complete",
                f"Restored {len(rep.restored)} original files to your phone.\nFailed: {len(rep.failed)}.",
            )
        )
        w.failed.connect(lambda err: QMessageBox.critical(self, "Restore Failed", err))
        self._track_worker(w)
        w.start()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._pipeline_worker and self._pipeline_worker.isRunning():
            ans = QMessageBox.question(
                self,
                "Compression in Progress",
                "A compression run is active. Cancel it cleanly and exit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._pipeline_worker.cancel()
            self._pipeline_worker.wait(5000)
        self._db.close()
        super().closeEvent(event)
