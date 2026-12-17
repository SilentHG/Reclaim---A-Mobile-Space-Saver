"""Step 6: Live Progress page — Basic (FR-40 a-d) + Advanced (encoder, graph, live files & logs)."""

from __future__ import annotations

import psutil
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.pipeline import ProgressSnapshot
from reclaim.core.profiles import ResourceLimits
from reclaim.core.strings import STAGE_LABELS
from reclaim.gui.models import format_bytes
from reclaim.gui.widgets import LiveLoadGraph

_MAX_LIVE_QUEUE_ROWS = 1000
_MAX_LOG_LINES = 5000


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
        # Ordered list of keys currently shown in queue_table (index 0 = most recent active file)
        self._queue_keys: list[str] = []
        self._log_count = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 16)
        root.setSpacing(10)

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
        cur_lay.setContentsMargins(14, 10, 14, 10)
        cur_lay.setSpacing(4)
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
        adv_lay.setContentsMargins(0, 4, 0, 0)
        adv_lay.setSpacing(8)

        # Top telemetry bar + speed cap on a single compact row
        top_row = QHBoxLayout()
        self.lbl_encoder_tput = QLabel("Encoder: — | Throughput: 0.0 MB/s")
        top_row.addWidget(self.lbl_encoder_tput, 1)
        top_row.addWidget(QLabel("Video speed cap:"))
        self.combo_live_speed = QComboBox()
        for lbl, val in (
            ("Unlimited", None),
            ("8× real time", 8.0),
            ("4× real time", 4.0),
            ("2× real time", 2.0),
            ("1× real time", 1.0),
        ):
            self.combo_live_speed.addItem(lbl, val)
        self.combo_live_speed.currentIndexChanged.connect(self._apply_live_limits)
        top_row.addWidget(self.combo_live_speed)
        adv_lay.addLayout(top_row)

        # Draggable vertical splitter: compact CPU/GPU graph above, spacious Live tabs below
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(6)

        self.load_graph = LiveLoadGraph()
        self.load_graph.setMinimumHeight(52)
        self.load_graph.setMaximumHeight(140)
        splitter.addWidget(self.load_graph)

        # Tabbed Live files + Live log so both get full height and are never squished off-screen
        self.live_tabs = QTabWidget()

        # Tab 1: Live files (newest at top, rolling 1,000 rows, draggable columns)
        self.queue_table = QTableWidget(0, 4)
        self.queue_table.setHorizontalHeaderLabels(["File", "Stage", "Size", "Folder"])
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.queue_table.setWordWrap(False)
        qhdr = self.queue_table.horizontalHeader()
        qhdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        qhdr.setStretchLastSection(True)
        self.queue_table.setColumnWidth(0, 260)
        self.queue_table.setColumnWidth(1, 140)
        self.queue_table.setColumnWidth(2, 90)
        self.queue_table.setColumnWidth(3, 260)
        self.live_tabs.addTab(self.queue_table, "Live files (0)")

        # Tab 2: Spacious Live log with Auto-scroll & Copy controls
        log_tab = QWidget()
        log_lay = QVBoxLayout(log_tab)
        log_lay.setContentsMargins(8, 8, 8, 8)
        log_lay.setSpacing(6)
        log_bar = QHBoxLayout()
        self.chk_autoscroll = QCheckBox("Auto-scroll")
        self.chk_autoscroll.setChecked(True)
        btn_copy_log = QPushButton("Copy log")
        btn_copy_log.clicked.connect(self._copy_log)
        btn_clear_log = QPushButton("Clear")
        btn_clear_log.clicked.connect(self._clear_log)
        log_bar.addWidget(self.chk_autoscroll)
        log_bar.addStretch(1)
        log_bar.addWidget(btn_copy_log)
        log_bar.addWidget(btn_clear_log)
        log_lay.addLayout(log_bar)

        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setMaximumBlockCount(_MAX_LOG_LINES)
        self.log_text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        log_lay.addWidget(self.log_text, 1)
        self.live_tabs.addTab(log_tab, "Live log (0)")

        splitter.addWidget(self.live_tabs)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([68, 280])
        adv_lay.addWidget(splitter, 1)

        self.adv_panel.setVisible(False)
        root.addWidget(self.adv_panel, 1)

    def set_advanced_mode(self, enabled: bool) -> None:
        self.adv_panel.setVisible(enabled)

    def reset_for_run(self, total_files: int, limits: ResourceLimits) -> None:
        self._paused = False
        self._live_limits = limits
        self._queue_keys.clear()
        self._log_count = 0
        self.queue_table.setRowCount(0)
        self.live_tabs.setTabText(0, "Live files (0)")
        self.live_tabs.setTabText(1, "Live log (0)")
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

    def _copy_log(self) -> None:
        QGuiApplication.clipboard().setText(self.log_text.toPlainText())

    def _clear_log(self) -> None:
        self.log_text.clear()
        self._log_count = 0
        self.live_tabs.setTabText(1, "Live log (0)")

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
            if key in self._queue_keys:
                row = self._queue_keys.index(key)
                item = self.queue_table.item(row, 1)
                if item is not None:
                    item.setText(stage_label)
                    item.setToolTip(stage_label)
                else:
                    self.queue_table.setItem(row, 1, QTableWidgetItem(stage_label))
            else:
                # Always prepend newest active file at row 0 and keep a rolling window (never stuck at 200!)
                self.queue_table.insertRow(0)
                self._queue_keys.insert(0, key)
                vals = (
                    snap.current_file_name,
                    stage_label,
                    format_bytes(snap.current_file_size),
                    snap.current_file_folder,
                )
                for col, text in enumerate(vals):
                    it = QTableWidgetItem(text)
                    it.setToolTip(text)
                    self.queue_table.setItem(0, col, it)
                if len(self._queue_keys) > _MAX_LIVE_QUEUE_ROWS:
                    self._queue_keys.pop()
                    self.queue_table.removeRow(self.queue_table.rowCount() - 1)
                self.live_tabs.setTabText(0, f"Live files ({len(self._queue_keys)})")

    def append_log(self, level: str, message: str) -> None:
        self._log_count += 1
        sb = self.log_text.verticalScrollBar()
        prev_val = sb.value()
        self.log_text.appendPlainText(f"[{level}] {message}")
        if self.chk_autoscroll.isChecked():
            sb.setValue(sb.maximum())
        else:
            sb.setValue(prev_val)
        self.live_tabs.setTabText(1, f"Live log ({self._log_count})")
