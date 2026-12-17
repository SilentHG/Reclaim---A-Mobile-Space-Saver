"""Diagnostics / Doctor page (FR-6, FR-42)."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.doctor import format_doctor_report
from reclaim.core.types import DoctorReport


class DiagnosticsPage(QWidget):
    rerunRequested = Signal()
    reprobeGpuRequested = Signal()
    restoreDeviceStateRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._report: DoctorReport | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        root.addWidget(QLabel("<h2>Diagnostics & Environment Check</h2>"))
        self.lbl_meta = QLabel("Click 'Run checks' to inspect ADB, FFmpeg, GPU encoders, ExifTool, and disk space.")
        root.addWidget(self.lbl_meta)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Component", "Status", "Details", "Next Step"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        dhdr = self.table.horizontalHeader()
        dhdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        dhdr.setStretchLastSection(True)
        self.table.setColumnWidth(0, 150)
        self.table.setColumnWidth(1, 80)
        self.table.setColumnWidth(2, 340)
        self.table.setColumnWidth(3, 280)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        self.btn_run = QPushButton("Run checks")
        self.btn_run.clicked.connect(self.rerunRequested.emit)
        self.btn_reprobe = QPushButton("Re-probe GPU encoders")
        self.btn_reprobe.clicked.connect(self.reprobeGpuRequested.emit)
        self.btn_restore_state = QPushButton("Restore phone settings")
        self.btn_restore_state.clicked.connect(self.restoreDeviceStateRequested.emit)
        self.btn_copy = QPushButton("Copy diagnostics")
        self.btn_copy.clicked.connect(self._copy)
        btn_row.addWidget(self.btn_run)
        btn_row.addWidget(self.btn_reprobe)
        btn_row.addWidget(self.btn_restore_state)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_copy)
        root.addLayout(btn_row)

    def set_report(self, report: DoctorReport) -> None:
        self._report = report
        self.lbl_meta.setText(f"Host: {report.platform_info} | Python {report.python_version}")
        self.table.setRowCount(len(report.checks))
        colors = {"ok": QColor("#16a34a"), "warn": QColor("#d97706"), "error": QColor("#dc2626")}
        for i, c in enumerate(report.checks):
            self.table.setItem(i, 0, QTableWidgetItem(c.name))
            st_item = QTableWidgetItem(c.status.upper())
            st_item.setForeground(colors.get(c.status, QColor("#64748b")))
            self.table.setItem(i, 1, st_item)
            self.table.setItem(i, 2, QTableWidgetItem(c.detail))
            self.table.setItem(i, 3, QTableWidgetItem(c.suggestion))

    def _copy(self) -> None:
        if not self._report:
            return
        text = format_doctor_report(self._report)
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(self, "Copied", "Diagnostics summary copied to clipboard.")
