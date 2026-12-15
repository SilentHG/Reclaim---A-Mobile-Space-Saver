"""Step 6: Live Progress page — Basic (FR-40 a-d) + Advanced (encoder, graph, live sliders, queue, log)."""

from __future__ import annotations

import psutil
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.pipeline import ProgressSnapshot
from reclaim.core.profiles import ResourceLimits
from reclaim.core.strings import STAGE_LABELS
from reclaim.gui.models import format_bytes
from reclaim.gui.widgets import LiveLoadGraph


def _format_eta(seconds: float) -> str:
    if seconds <= 0:
        return "Calculating..."
    s = int(round(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    if m > 0:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


class ProgressPage(QWidget):
    pauseToggled = Signal(bool)
    cancelRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._paused = False
        self._live_limits: ResourceLimits | None = None
        self._queue_rows: dict[str, int] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        root.addWidget(QLabel("<h2>6. Compression progress</h2>"))

        # (a) Total progress bar by bytes with percent
        self.lbl_overall = QLabel("Overall progress: 0%")
        self.bar_overall = QProgressBar()
        self.bar_overall.setRange(0, 1000)
        self.bar_overall.setFormat("%p%")
        root.addWidget(self.lbl_overall)
        root.addWidget(self.bar_overall)

        # (b) Counters & (d) ETA + space saved
        stats_row = QHBoxLayout()
        self.lbl_counters = QLabel("0 of 0 files done, 0 remaining")
        self.lbl_counters.setStyleSheet("font-weight: bold;")
        self.lbl_saved_eta = QLabel("Space saved so far: 0 B | ETA: —")
        stats_row.addWidget(self.lbl_counters, 1)
        stats_row.addWidget(self.lbl_saved_eta)
        root.addLayout(stats_row)

        # (c) Current file card + its own progress bar
        cur_frame = QFrame()
        cur_frame.setObjectName("CardFrame")
        cur_lay = QVBoxLayout(cur_frame)
        cur_lay.setContentsMargins(14, 12, 14, 12)
        self.lbl_current_file = QLabel("Waiting to start...")
        self.lbl_current_stage = QLabel("")
        self.lbl_parallel = QLabel("")
        self.lbl_parallel.setObjectName("SubtleLabel")
        self.lbl_parallel.setWordWrap(True)
        self.bar_file = QProgressBar()
        self.bar_file.setRange(0, 1000)
        cur_lay.addWidget(self.lbl_current_file)
        cur_lay.addWidget(self.lbl_current_stage)
        cur_lay.addWidget(self.lbl_parallel)
        cur_lay.addWidget(self.bar_file)
        root.addWidget(cur_frame)

        # Disconnect / pause status banner
        self.lbl_banner = QLabel("")
        self.lbl_banner.setWordWrap(True)
        self.lbl_banner.setStyleSheet("color: #d97706; font-weight: bold;")
        self.lbl_banner.setVisible(False)
        root.addWidget(self.lbl_banner)

        # Controls: Pause / Resume / Cancel (FR-34)
        ctrl_row = QHBoxLayout()
        self.btn_pause = QPushButton("Pause")
        self.btn_pause.setObjectName("PrimaryButton")
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_cancel = QPushButton("Cancel cleanly")
        self.btn_cancel.setObjectName("DangerButton")
        self.btn_cancel.clicked.connect(self.cancelRequested.emit)
        ctrl_row.addWidget(self.btn_pause)
        ctrl_row.addWidget(self.btn_cancel)
        ctrl_row.addStretch(1)
        root.addLayout(ctrl_row)

        # ---- Advanced telemetry & live controls (hidden in Basic view) ----
        self.adv_panel = QWidget()
        adv_lay = QVBoxLayout(self.adv_panel)
        adv_lay.setContentsMargins(0, 6, 0, 0)
        adv_lay.setSpacing(8)

        self.lbl_encoder_tput = QLabel("Encoder: — | Throughput: 0.0 MB/s")
        adv_lay.addWidget(self.lbl_encoder_tput)

        # Live speed cap control (Live GPU cap removed per user request)
        live_row = QHBoxLayout()
        live_row.addWidget(QLabel("Video speed cap:"))
        self.combo_live_speed = QComboBox()
        for lbl, val in (("Unlimited", None), ("8× real time", 8.0), ("4× real time", 4.0), ("2× real time", 2.0), ("1× real time", 1.0)):
            self.combo_live_speed.addItem(lbl, val)
        self.combo_live_speed.currentIndexChanged.connect(self._apply_live_limits)
        live_row.addWidget(self.combo_live_speed)
        live_row.addStretch(1)
        adv_lay.addLayout(live_row)

        # Live CPU/GPU load graph
        self.load_graph = LiveLoadGraph()
        adv_lay.addWidget(self.load_graph)

        # Queue table of upcoming/completed files
        self.queue_table = QTableWidget(0, 3)
        self.queue_table.setHorizontalHeaderLabels(["File", "Stage", "Size"])
        self.queue_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.queue_table.setMaximumHeight(140)
        adv_lay.addWidget(self.queue_table)

        # Collapsible live log
        self.log_box = QGroupBox("Live log")
        self.log_box.setCheckable(True)
        self.log_box.setChecked(True)
        log_lay = QVBoxLayout(self.log_box)
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMaximumHeight(120)
        self.log_box.toggled.connect(self.log_text.setVisible)
        log_lay.addWidget(self.log_text)
        adv_lay.addWidget(self.log_box)

        self.adv_panel.setVisible(False)
        root.addWidget(self.adv_panel, 1)
        root.addStretch(0)

    def set_advanced_mode(self, enabled: bool) -> None:
        self.adv_panel.setVisible(enabled)

    def reset_for_run(self, total_files: int, limits: ResourceLimits) -> None:
        self._paused = False
        self._live_limits = limits
        self._queue_rows.clear()
        self.queue_table.setRowCount(0)
        self.log_text.clear()
        self.btn_pause.setText("Pause")
        self.btn_pause.setEnabled(True)
        self.btn_cancel.setEnabled(True)
        self.bar_overall.setValue(0)
        self.bar_file.setValue(0)
        self.lbl_counters.setText(f"0 of {total_files} files done, {total_files} remaining")
        self.lbl_saved_eta.setText("Space saved so far: 0 B | ETA: Calculating...")
        self.lbl_parallel.setText("")
        self.lbl_banner.setVisible(False)

    def _apply_live_limits(self) -> None:
        if self._live_limits is None:
            return
        self._live_limits.speed_cap_rate = self.combo_live_speed.currentData()

    def _toggle_pause(self) -> None:
        self._paused = not self._paused
        self.btn_pause.setText("Resume" if self._paused else "Pause")
        self.pauseToggled.emit(self._paused)

    def update_progress(self, snap: ProgressSnapshot) -> None:
        self.bar_overall.setValue(int(snap.overall_percent * 10))
        self.lbl_overall.setText(
            f"Overall progress: {snap.overall_percent:.1f}% "
            f"({format_bytes(snap.processed_bytes)} / {format_bytes(snap.total_bytes)})"
        )
        self.lbl_counters.setText(
            f"{snap.done_files} of {snap.total_files} files done, {snap.remaining_files} remaining "
            f"(skipped: {snap.skipped_files}, failed: {snap.failed_files})"
        )
        self.lbl_saved_eta.setText(
            f"Space saved so far: <b>{format_bytes(snap.bytes_saved_so_far)}</b> | "
            f"ETA: {_format_eta(snap.eta_seconds)}"
        )

        if snap.current_file_name:
            self.lbl_current_file.setText(
                f"<b>{snap.current_file_name}</b> ({format_bytes(snap.current_file_size)}) — {snap.current_file_folder}"
            )
        stage_label = STAGE_LABELS.get(snap.current_stage, snap.current_stage)
        self.lbl_current_stage.setText(f"Stage: {stage_label}")
        if snap.active_workers_count > 1:
            self.lbl_parallel.setText(
                f"Running {snap.active_workers_count} files in parallel: {snap.active_workers_summary}"
            )
        else:
            self.lbl_parallel.setText("")
        self.bar_file.setValue(int(snap.current_file_percent * 10))

        if snap.disconnected or snap.paused_reason:
            self.lbl_banner.setText(snap.paused_reason or "Paused")
            self.lbl_banner.setVisible(True)
        else:
            self.lbl_banner.setVisible(False)

        self.lbl_encoder_tput.setText(
            f"Active encoder: <b>{snap.active_encoder or 'Photo worker / Auto'}</b> | "
            f"Throughput: {snap.throughput_mb_s:.2f} MB/s"
        )
        cpu = psutil.cpu_percent(interval=None)
        self.load_graph.add_sample(cpu, snap.gpu_percent)

        if snap.current_file_name:
            key = f"{snap.current_file_folder}/{snap.current_file_name}"
            if key not in self._queue_rows:
                row = self.queue_table.rowCount()
                if row < 200:
                    self.queue_table.insertRow(row)
                    self.queue_table.setItem(row, 0, QTableWidgetItem(snap.current_file_name))
                    self.queue_table.setItem(row, 1, QTableWidgetItem(stage_label))
                    self.queue_table.setItem(row, 2, QTableWidgetItem(format_bytes(snap.current_file_size)))
                    self._queue_rows[key] = row
            else:
                row = self._queue_rows[key]
                self.queue_table.setItem(row, 1, QTableWidgetItem(stage_label))

    def append_log(self, level: str, message: str) -> None:
        self.log_text.appendPlainText(f"[{level}] {message}")
