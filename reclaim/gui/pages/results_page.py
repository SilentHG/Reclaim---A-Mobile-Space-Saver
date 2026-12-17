"""Step 7: End-of-run Results page (space saved, skipped/failed lists, export reports, archive, restore)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.reporting import (
    RunReport,
    export_cloud_duplicate_csv,
    export_report_csv,
    export_report_json,
)
from reclaim.core.strings import format_skip_reason
from reclaim.gui.models import format_bytes


class ResultsPage(QWidget):
    restoreRequested = Signal(str)  # run_id
    newRunRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._report: RunReport | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        root.addWidget(QLabel("<h2>7. Results</h2>"))
        self.lbl_headline = QLabel("Run complete.")
        self.lbl_headline.setWordWrap(True)
        root.addWidget(self.lbl_headline)

        self.lbl_archive = QLabel("")
        self.lbl_archive.setWordWrap(True)
        root.addWidget(self.lbl_archive)

        # Tabs: Processed | Skipped | Failed
        self.tabs = QTabWidget()
        self.tbl_done = self._make_table(["File", "Before", "After", "Saved", "Encoder"], [420, 95, 95, 95, 140])
        self.tbl_skipped = self._make_table(["File", "Size", "Reason"], [420, 95, 340])
        self.tbl_failed = self._make_table(["File", "Error"], [380, 460])
        self.tabs.addTab(self.tbl_done, "Processed (0)")
        self.tabs.addTab(self.tbl_skipped, "Skipped (0)")
        self.tabs.addTab(self.tbl_failed, "Failed (0)")
        root.addWidget(self.tabs, 1)

        # Actions row (Section 10 Step 7)
        btn_row = QHBoxLayout()
        self.btn_export_csv = QPushButton("Export Report (CSV)")
        self.btn_export_csv.clicked.connect(self._export_csv)
        self.btn_export_json = QPushButton("Export Report (JSON)")
        self.btn_export_json.clicked.connect(self._export_json)
        self.btn_cloud_csv = QPushButton("Export Cloud Duplicate List (CSV)")
        self.btn_cloud_csv.clicked.connect(self._export_cloud_csv)
        self.btn_open_archive = QPushButton("Open archive")
        self.btn_open_archive.clicked.connect(self._open_archive)
        self.btn_restore = QPushButton("Restore originals")
        self.btn_restore.clicked.connect(self._on_restore)
        self.btn_new = QPushButton("Start new run")
        self.btn_new.clicked.connect(self.newRunRequested.emit)

        for b in (
            self.btn_export_csv,
            self.btn_export_json,
            self.btn_cloud_csv,
            self.btn_open_archive,
            self.btn_restore,
        ):
            btn_row.addWidget(b)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_new)
        root.addLayout(btn_row)

    @staticmethod
    def _make_table(headers: list[str], widths: list[int] | None = None) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.verticalHeader().setVisible(False)
        tbl.setAlternatingRowColors(True)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        tbl.setWordWrap(False)
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        if widths:
            for col, w in enumerate(widths):
                tbl.setColumnWidth(col, w)
        return tbl

    @staticmethod
    def _item(text: str) -> QTableWidgetItem:
        it = QTableWidgetItem(text)
        it.setToolTip(text)
        return it

    def set_report(self, report: RunReport) -> None:
        self._report = report
        pct = (
            (report.bytes_saved_total / report.bytes_before_total) * 100.0
            if report.bytes_before_total > 0
            else 0.0
        )
        self.lbl_headline.setText(
            f"<h3>Space saved: {format_bytes(report.bytes_saved_total)} ({pct:.1f}%)</h3>"
            f"Run <code>{report.run_id}</code> ({report.status}, mode: {report.mode}) — "
            f"<b>{len(report.done_files)}</b> processed, <b>{len(report.skipped_files)}</b> skipped, "
            f"<b>{len(report.failed_files)}</b> failed."
        )
        self.lbl_archive.setText(
            f"<b>Originals archive:</b> {report.archive_root}"
            if report.archive_root
            else "No archive created for this run."
        )
        self.btn_open_archive.setEnabled(bool(report.archive_root and Path(report.archive_root).exists()))
        self.btn_restore.setEnabled(bool(report.done_files and report.mode == "replace" and report.archive_root))
        self.btn_cloud_csv.setEnabled(bool(report.replaced_paths))

        # Populate tables (every cell carries a full-text tooltip for long paths/errors)
        self.tbl_done.setRowCount(len(report.done_files))
        for i, r in enumerate(report.done_files):
            saved = max(0, r.bytes_before - r.bytes_after)
            self.tbl_done.setItem(i, 0, self._item(r.path))
            self.tbl_done.setItem(i, 1, self._item(format_bytes(r.bytes_before)))
            self.tbl_done.setItem(i, 2, self._item(format_bytes(r.bytes_after)))
            self.tbl_done.setItem(i, 3, self._item(format_bytes(saved)))
            self.tbl_done.setItem(i, 4, self._item(r.encoder_used))

        self.tbl_skipped.setRowCount(len(report.skipped_files))
        for i, r in enumerate(report.skipped_files):
            self.tbl_skipped.setItem(i, 0, self._item(r.path))
            self.tbl_skipped.setItem(i, 1, self._item(format_bytes(r.bytes_before)))
            self.tbl_skipped.setItem(i, 2, self._item(format_skip_reason(r.skip_reason)))

        self.tbl_failed.setRowCount(len(report.failed_files))
        for i, r in enumerate(report.failed_files):
            self.tbl_failed.setItem(i, 0, self._item(r.path))
            self.tbl_failed.setItem(i, 1, self._item(r.error))

        self.tabs.setTabText(0, f"Processed ({len(report.done_files)})")
        self.tabs.setTabText(1, f"Skipped ({len(report.skipped_files)})")
        self.tabs.setTabText(2, f"Failed ({len(report.failed_files)})")

    def _export_csv(self) -> None:
        if not self._report:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save CSV Report", f"reclaim_{self._report.run_id}.csv", "CSV (*.csv)")
        if path:
            export_report_csv(self._report, Path(path))
            QMessageBox.information(self, "Exported", f"Saved CSV report to:\n{path}")

    def _export_json(self) -> None:
        if not self._report:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save JSON Report", f"reclaim_{self._report.run_id}.json", "JSON (*.json)")
        if path:
            export_report_json(self._report, Path(path))
            QMessageBox.information(self, "Exported", f"Saved JSON report to:\n{path}")

    def _export_cloud_csv(self) -> None:
        if not self._report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Cloud Duplicate Report (CSV)", f"reclaim_cloud_check_{self._report.run_id}.csv", "CSV (*.csv)"
        )
        if path:
            export_cloud_duplicate_csv(self._report, Path(path))
            QMessageBox.information(
                self,
                "Cloud Duplicate List Saved",
                f"Saved list of replaced files to:\n{path}\n\n"
                "You can use this list to search your cloud gallery for duplicates if needed. Reclaim never deletes cloud items.",
            )

    def _open_archive(self) -> None:
        if not self._report or not self._report.archive_root:
            return
        p = Path(self._report.archive_root)
        if not p.exists():
            return
        if os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)])

    def _on_restore(self) -> None:
        if not self._report:
            return
        ans = QMessageBox.question(
            self,
            "Restore Archived Originals?",
            f"Push all {len(self._report.done_files)} archived original files from run {self._report.run_id} "
            "back to the phone over the compressed versions?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.restoreRequested.emit(self._report.run_id)
