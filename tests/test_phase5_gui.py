"""Phase 5 GUI acceptance tests: Basic/Advanced toggle, 50,000-file responsiveness, cloud wizard, E2E flow."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QHeaderView

from reclaim.core.db import Database
from reclaim.core.device_scan import SelectionModel
from reclaim.core.pipeline import ProgressSnapshot
from reclaim.core.profiles import ResourceLimits
from reclaim.core.types import MediaType, RemoteFile
from reclaim.gui.main_window import ReclaimMainWindow
from reclaim.gui.models import MediaFileTableModel
from tests.fake_adb import FakeAdbClient
from tests.test_phase3_fault_injection import _create_compressible_jpeg_bytes


def test_core_has_zero_qt_imports() -> None:
    """Section 8 architectural invariant: reclaim/core/ must remain headless with zero Qt imports."""
    core_dir = Path(__file__).resolve().parent.parent / "reclaim" / "core"
    for py_file in core_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        assert "PySide6" not in text, f"Forbidden PySide6 import in {py_file}"
        assert "PyQt" not in text, f"Forbidden PyQt import in {py_file}"


def test_50000_files_virtualized_table_responsiveness(qtbot) -> None:
    """Phase 5 acceptance criteria & Section 11: UI stays responsive with 50,000 files listed."""
    sel = SelectionModel()
    model = MediaFileTableModel(sel)
    files = [
        RemoteFile(
            path=f"/sdcard/DCIM/Camera/IMG_{i:05d}.jpg",
            size=1_500_000 + (i % 5000),
            mtime=1_700_000_000 + i,
            media_type=MediaType.PHOTO if i % 5 else MediaType.VIDEO,
        )
        for i in range(50_000)
    ]
    t0 = time.perf_counter()
    model.set_files(files)
    elapsed = time.perf_counter() - t0
    assert model.rowCount() == 50_000
    assert elapsed < 3.0, f"Loading 50,000 rows took {elapsed:.2f}s (too slow)"

    # Access a few visible indices (virtualized lookup must be O(1))
    t1 = time.perf_counter()
    for row in (0, 100, 25_000, 49_999):
        val = model.data(model.index(row, MediaFileTableModel.COL_NAME), Qt.ItemDataRole.DisplayRole)
        assert val.startswith("IMG_")
    assert time.perf_counter() - t1 < 0.05


def test_basic_and_advanced_toggle_and_cloud_wizard_gate(qtbot, tmp_path: Path) -> None:
    adb = FakeAdbClient(tmp_path / "adb_gui")
    adb.add_device("GUI001", model="Pixel_8", android_version="14", installed_packages=["com.google.android.apps.photos"])
    adb.put_file(
        "GUI001",
        "/sdcard/DCIM/Camera/pic1.jpg",
        _create_compressible_jpeg_bytes(seed=20, width=1600, height=1200),
        mtime=int(time.time()) - 10 * 86400,
    )
    adb.put_file(
        "GUI001",
        "/sdcard/DCIM/Camera/clip1.mp4",
        b"0" * 500_000,
        mtime=int(time.time()) - 10 * 86400,
    )
    db = Database(tmp_path / "gui.db")
    win = ReclaimMainWindow(adb_client=adb, db=db, auto_start_probes=False)
    qtbot.addWidget(win)
    win.show()

    # Basic view by default (ensure unchecked regardless of QSettings)
    win.chk_advanced.setChecked(False)
    assert win.quality_page.adv_container.isHidden()
    assert win.cloud_page.adv_box.isHidden()
    assert win.review_page.btn_dry_run.isHidden()
    assert win.progress_page.adv_panel.isHidden()
    # Min photo size (default 500 KB) is visible even in Basic mode; Live GPU cap is removed
    assert win.quality_page.spin_min_photo_kb.value() == 500
    assert not win.quality_page.spin_min_photo_kb.isHidden()
    assert not hasattr(win.progress_page, "slider_live_gpu")
    assert not hasattr(win.quality_page, "slider_gpu_cap")
    # PC backup is off by default and its folder row is disabled until enabled
    assert not win.cloud_page.chk_archive.isChecked()
    assert not win.cloud_page.archive_folder_row.isEnabled()
    win.cloud_page.chk_archive.setChecked(True)
    assert win.cloud_page.archive_folder_row.isEnabled()

    # Flipping Advanced toggle reveals extra controls
    win.chk_advanced.setChecked(True)
    assert not win.quality_page.adv_container.isHidden()
    assert not win.cloud_page.adv_box.isHidden()
    assert not win.review_page.btn_dry_run.isHidden()
    assert not win.progress_page.adv_panel.isHidden()

    # Load connected device & check cloud safety gate (C2: cannot be bypassed)
    win._refresh_devices()
    qtbot.waitUntil(lambda: win._device is not None, timeout=5000)
    assert win._device.serial == "GUI001"
    assert not win.cloud_page.gphotos_banner.isHidden()
    assert not win.cloud_page.can_proceed()

    # Trying to jump to Review via sidebar is blocked and redirects to Cloud page
    win.sidebar.setCurrentRow(win.IDX_REVIEW)
    assert win.stack.currentIndex() == win.IDX_CLOUD

    # Default policy is 'Replace directly on phone' (rb_accept); ticking confirmation unlocks Review
    assert win.cloud_page.rb_accept.isChecked()
    win.cloud_page.chk_accept_risk.setChecked(True)
    assert win.cloud_page.can_proceed()

    # Opening a shortcut browses the folder WITHOUT blindly auto-selecting all files
    win.media_page._open_shortcut("/sdcard/DCIM/Camera")
    qtbot.waitUntil(lambda: win.media_page.table_model.rowCount() == 2, timeout=5000)
    assert len(win.media_page.selected_files()) == 0

    # Selecting 'Videos only' and ticking the whole folder must ONLY return videos (zero photos)
    win.media_page.selection.select_folder("/sdcard/DCIM/Camera")
    idx_vid = win.media_page.type_combo.findData(MediaType.VIDEO)
    win.media_page.type_combo.setCurrentIndex(idx_vid)
    sel_vids = win.media_page.selected_files()
    assert len(sel_vids) == 1 and sel_vids[0].media_type == MediaType.VIDEO

    # Switching to 'Photos only' returns only the photo; clearing resets selection cleanly
    idx_pho = win.media_page.type_combo.findData(MediaType.PHOTO)
    win.media_page.type_combo.setCurrentIndex(idx_pho)
    sel_photos = win.media_page.selected_files()
    assert len(sel_photos) == 1 and sel_photos[0].media_type == MediaType.PHOTO
    win.media_page._clear_all_selections()
    assert len(win.media_page.selected_files()) == 0

    # Double-clicking toggles selection cleanly on the shown photo
    win.media_page._on_table_double_clicked(win.media_page.table_model.index(0, 1))
    assert len(win.media_page.selected_files()) == 1

    # Lower min photo size for synthetic test image and set temp archive dir
    win.quality_page.spin_min_photo_kb.setValue(10)
    win.cloud_page.edit_archive_dir.setText(str(tmp_path / "Archive"))

    win._go_to_review()
    assert win.stack.currentIndex() == win.IDX_REVIEW

    # Verify sidebar navigation locking during active run
    win._set_run_locked(True)
    assert not bool(win.sidebar.item(win.IDX_MEDIA).flags() & Qt.ItemFlag.ItemIsEnabled)
    assert bool(win.sidebar.item(win.IDX_PROGRESS).flags() & Qt.ItemFlag.ItemIsEnabled)
    win._set_run_locked(False)

    win._start_run(dry_run=False)
    qtbot.waitUntil(lambda: win.stack.currentIndex() == win.IDX_RESULTS, timeout=15000)
    assert win.results_page.tbl_done.rowCount() == 1
    assert bool(win.sidebar.item(win.IDX_MEDIA).flags() & Qt.ItemFlag.ItemIsEnabled)

    # UI polish assertions: no spinbox +/- buttons, wheel scrolling never mutates values,
    # interactive resizable columns on Media/Progress/Results, and live queue > 200 files
    assert win.quality_page.spin_min_photo_kb.buttonSymbols() == QAbstractSpinBox.ButtonSymbols.NoButtons
    before_kb = win.quality_page.spin_min_photo_kb.value()
    wheel = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(win.quality_page.spin_min_photo_kb, wheel)
    assert win.quality_page.spin_min_photo_kb.value() == before_kb

    before_codec = win.quality_page.codec_combo.currentIndex()
    QApplication.sendEvent(win.quality_page.codec_combo, wheel)
    assert win.quality_page.codec_combo.currentIndex() == before_codec

    assert win.results_page.tbl_done.horizontalHeader().sectionResizeMode(0) == QHeaderView.ResizeMode.Interactive
    assert win.media_page.table.horizontalHeader().sectionResizeMode(1) == QHeaderView.ResizeMode.Interactive
    assert win.progress_page.queue_table.horizontalHeader().sectionResizeMode(0) == QHeaderView.ResizeMode.Interactive

    # Verify live files table never gets stuck at first 200 files (newest prepended at row 0)
    win.progress_page.reset_for_run(250, ResourceLimits())
    for i in range(250):
        win.progress_page.update_progress(
            ProgressSnapshot(
                run_id="r1",
                total_files=250,
                done_files=i,
                skipped_files=0,
                failed_files=0,
                remaining_files=250 - i,
                total_bytes=250_000_000,
                processed_bytes=i * 1_000_000,
                overall_percent=(i / 250.0) * 100.0,
                bytes_saved_so_far=i * 400_000,
                eta_seconds=10.0,
                current_file_name=f"IMG_{i:04d}.jpg",
                current_file_folder="/sdcard/DCIM/Camera",
                current_file_size=1_000_000,
                current_stage="DONE",
            )
        )
    assert win.progress_page.queue_table.rowCount() == 250
    assert win.progress_page.queue_table.item(0, 0).text() == "IMG_0249.jpg"
    win.close()
