"""Step 1: Connect Android phone page (FR-2, Section 10)."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.strings import DEVICE_STATE_HELP
from reclaim.core.types import DeviceConnectionState, DeviceInfo
from reclaim.gui.models import format_bytes
from reclaim.gui.widgets import UsbHelpDialog


class ConnectPage(QWidget):
    refreshRequested = Signal()
    deviceSelected = Signal(object)  # DeviceInfo | None
    continueRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._devices: list[DeviceInfo] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        title = QLabel("<h2>1. Connect your Android phone</h2>")
        subtitle = QLabel("Plug your phone into this PC with a USB cable and turn on USB debugging.")
        subtitle.setWordWrap(True)
        root.addWidget(title)
        root.addWidget(subtitle)

        # Device selector row (multi-device support FR-3)
        sel_row = QHBoxLayout()
        sel_row.addWidget(QLabel("Connected devices:"))
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(300)
        self.device_combo.currentIndexChanged.connect(self._on_combo_changed)
        sel_row.addWidget(self.device_combo, 1)

        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.refreshRequested.emit)
        sel_row.addWidget(self.btn_refresh)
        root.addLayout(sel_row)

        # Device card
        self.card = QFrame()
        self.card.setObjectName("CardFrame")
        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(18, 16, 18, 16)
        card_lay.setSpacing(6)
        self.lbl_model = QLabel("<b>No Android phone detected</b>")
        self.lbl_details = QLabel("Connect your phone via USB and click Refresh.")
        self.lbl_details.setWordWrap(True)
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        card_lay.addWidget(self.lbl_model)
        card_lay.addWidget(self.lbl_details)
        card_lay.addWidget(self.lbl_status)
        root.addWidget(self.card)

        # Help + Next row
        btn_row = QHBoxLayout()
        self.btn_help = QPushButton("Having trouble? Step-by-step USB guide")
        self.btn_help.clicked.connect(self._open_help)
        btn_row.addWidget(self.btn_help)
        btn_row.addStretch(1)

        self.btn_next = QPushButton("Next: Choose media ->")
        self.btn_next.setObjectName("PrimaryButton")
        self.btn_next.setEnabled(False)
        self.btn_next.setMinimumHeight(36)
        self.btn_next.clicked.connect(self.continueRequested.emit)
        btn_row.addWidget(self.btn_next)
        root.addLayout(btn_row)
        root.addStretch(1)

    def _open_help(self) -> None:
        UsbHelpDialog(self).exec()

    def set_busy(self, busy: bool) -> None:
        self.btn_refresh.setEnabled(not busy)
        if busy:
            self.lbl_status.setText("Scanning USB devices...")

    def set_error(self, message: str) -> None:
        self.lbl_model.setText("<b>ADB connection check failed</b>")
        self.lbl_details.setText(message)
        self.lbl_status.setText("Open Diagnostics to check ADB installation or connect your phone.")
        self.btn_next.setEnabled(False)

    def set_devices(self, devices: list[DeviceInfo]) -> None:
        self._devices = devices
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        for dev in devices:
            self.device_combo.addItem(f"{dev.display_name} [{dev.serial}] ({dev.state.value})", dev.serial)
        self.device_combo.blockSignals(False)

        if not devices:
            headline, tip = DEVICE_STATE_HELP["no_device"]
            self.lbl_model.setText(f"<b>{headline}</b>")
            self.lbl_details.setText(tip)
            self.lbl_status.setText("")
            self.btn_next.setEnabled(False)
            self.deviceSelected.emit(None)
            return

        self.device_combo.setCurrentIndex(0)
        self._show_device(devices[0])

    def _on_combo_changed(self, idx: int) -> None:
        if 0 <= idx < len(self._devices):
            self._show_device(self._devices[idx])

    def _show_device(self, dev: DeviceInfo) -> None:
        self.lbl_model.setText(f"<h3>{dev.display_name}</h3>")
        space_txt = ""
        if dev.free_bytes_internal is not None and dev.total_bytes_internal is not None:
            space_txt = f" | Storage: {format_bytes(dev.free_bytes_internal)} free of {format_bytes(dev.total_bytes_internal)}"
        roots_txt = f" | Volumes: {', '.join(dev.storage_roots)}" if dev.storage_roots else ""
        self.lbl_details.setText(f"Serial: <code>{dev.serial}</code>{space_txt}{roots_txt}")

        key = dev.state.value if dev.state.value in DEVICE_STATE_HELP else "offline"
        headline, tip = DEVICE_STATE_HELP[key]
        color = "#16a34a" if dev.state == DeviceConnectionState.DEVICE else "#d97706"
        self.lbl_status.setText(f"<span style='color:{color}; font-weight:bold;'>{headline}</span><br>{tip}")
        ready = dev.state == DeviceConnectionState.DEVICE
        self.btn_next.setEnabled(ready)
        self.deviceSelected.emit(dev if ready else None)
