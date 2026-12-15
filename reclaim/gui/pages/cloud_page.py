"""Step 4: Cloud backup & PC backup options — clean plain English, simple backup toggle (off by default)."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.cloud_safety import CloudAppInfo, get_google_photos_advice
from reclaim.core.profiles import CompressionProfile
from reclaim.core.strings import (
    CLOUD_POLICY_INFO,
    NETWORK_PAUSE_WARNING,
)
from reclaim.core.tools import default_archive_dir
from reclaim.core.types import CloudPolicy


class CloudPage(QWidget):
    settingsChanged = Signal()
    continueRequested = Signal()
    backRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._detected_apps: list[CloudAppInfo] = []
        self._profile: CompressionProfile = CompressionProfile()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(14)

        root.addWidget(QLabel("<h2>4. Cloud & backup options</h2>"))
        intro = QLabel(
            "Choose how Reclaim saves compressed files and whether you want a backup copy of originals on this PC."
        )
        intro.setObjectName("SubtleLabel")
        intro.setWordWrap(True)
        root.addWidget(intro)

        # Detected cloud apps summary (C1 & 9.4)
        self.apps_box = QGroupBox("Cloud apps found on your phone")
        self.apps_lay = QVBoxLayout(self.apps_box)
        self.lbl_detected = QLabel("No cloud photo apps detected on this phone.")
        self.lbl_detected.setWordWrap(True)
        self.apps_lay.addWidget(self.lbl_detected)
        root.addWidget(self.apps_box)

        # C8 Google Photos tip banner
        self.gphotos_banner = QFrame()
        self.gphotos_banner.setObjectName("InfoBanner")
        gp_lay = QVBoxLayout(self.gphotos_banner)
        gp_lay.setContentsMargins(12, 10, 12, 10)
        self.lbl_gphotos = QLabel("")
        self.lbl_gphotos.setWordWrap(True)
        gp_lay.addWidget(self.lbl_gphotos)
        self.gphotos_banner.setVisible(False)
        root.addWidget(self.gphotos_banner)

        # Plain-English policy selection ('Replace directly on phone' as default)
        pol_box = QGroupBox("How should Reclaim save your compressed files?")
        pol_lay = QVBoxLayout(pol_box)
        pol_lay.setSpacing(10)
        self.policy_group = QButtonGroup(self)

        self.rb_accept = QRadioButton(CLOUD_POLICY_INFO["accept_duplicates"][0])
        self.rb_accept.setStyleSheet("font-weight: 600;")
        self.lbl_ac_desc = QLabel(CLOUD_POLICY_INFO["accept_duplicates"][1])
        self.lbl_ac_desc.setWordWrap(True)
        self.lbl_ac_desc.setObjectName("SubtleLabel")
        self.lbl_ac_desc.setStyleSheet("margin-left: 24px;")

        self.rb_backup_first = QRadioButton(CLOUD_POLICY_INFO["backup_first"][0])
        self.rb_backup_first.setStyleSheet("font-weight: 600;")
        self.lbl_bf_desc = QLabel(CLOUD_POLICY_INFO["backup_first"][1])
        self.lbl_bf_desc.setWordWrap(True)
        self.lbl_bf_desc.setObjectName("SubtleLabel")
        self.lbl_bf_desc.setStyleSheet("margin-left: 24px;")

        self.rb_export_only = QRadioButton(CLOUD_POLICY_INFO["export_only"][0])
        self.rb_export_only.setStyleSheet("font-weight: 600;")
        self.lbl_eo_desc = QLabel(CLOUD_POLICY_INFO["export_only"][1])
        self.lbl_eo_desc.setWordWrap(True)
        self.lbl_eo_desc.setObjectName("SubtleLabel")
        self.lbl_eo_desc.setStyleSheet("margin-left: 24px;")

        self.policy_group.addButton(self.rb_accept)
        self.policy_group.addButton(self.rb_backup_first)
        self.policy_group.addButton(self.rb_export_only)
        self.rb_accept.setChecked(True)

        pol_lay.addWidget(self.rb_accept)
        pol_lay.addWidget(self.lbl_ac_desc)
        pol_lay.addWidget(self.rb_backup_first)
        pol_lay.addWidget(self.lbl_bf_desc)
        pol_lay.addWidget(self.rb_export_only)
        pol_lay.addWidget(self.lbl_eo_desc)
        root.addWidget(pol_box)

        # Confirmation checkbox (shown when a cloud app is installed and replacing on phone)
        self.confirm_frame = QFrame()
        self.confirm_frame.setObjectName("CardFrame")
        cf_lay = QVBoxLayout(self.confirm_frame)
        cf_lay.setContentsMargins(14, 10, 14, 10)
        self.chk_accept_risk = QCheckBox(
            "I understand: replace files on my phone (if a cloud app uploads a duplicate, I'm okay with that)"
        )
        self.chk_accept_risk.setStyleSheet("font-weight: 600;")
        self.chk_attestation = QCheckBox(
            "I checked my cloud app and my cloud backup is complete and up to date"
        )
        self.chk_attestation.setStyleSheet("font-weight: 600;")
        self.chk_attestation.setVisible(False)
        cf_lay.addWidget(self.chk_accept_risk)
        cf_lay.addWidget(self.chk_attestation)
        root.addWidget(self.confirm_frame)

        # Export-only folder picker (shown when 'Save to PC only' selected)
        self.export_box = QGroupBox("Where to save compressed copies on this PC")
        exp_form = QFormLayout(self.export_box)
        exp_row = QHBoxLayout()
        self.edit_export_dir = QLineEdit(str(default_archive_dir().parent / "Export"))
        btn_browse_exp = QPushButton("Browse...")
        btn_browse_exp.clicked.connect(self._browse_export_dir)
        exp_row.addWidget(self.edit_export_dir, 1)
        exp_row.addWidget(btn_browse_exp)
        exp_form.addRow("PC export folder:", exp_row)
        self.edit_export_phone = QLineEdit("")
        self.edit_export_phone.setPlaceholderText("Optional: e.g. /sdcard/ReclaimExport (exclude from cloud backup)")
        exp_form.addRow("Also copy to phone folder:", self.edit_export_phone)
        self.export_box.setVisible(False)
        root.addWidget(self.export_box)

        # ---- Simple PC Backup Copy box: checkbox FIRST (off by default), enables folder picker ----
        self.backup_box = QGroupBox("PC Backup Copy of Originals (Optional)")
        bk_lay = QVBoxLayout(self.backup_box)
        bk_lay.setSpacing(8)

        self.chk_archive = QCheckBox("Save a backup copy of original files on this PC before replacing on phone")
        self.chk_archive.setStyleSheet("font-weight: 600;")
        self.chk_archive.setChecked(False)  # Disabled by default per user request; simple on/off
        bk_lay.addWidget(self.chk_archive)

        lbl_bk_hint = QLabel(
            "Backups are saved on this computer (never on your phone) so you can restore originals later if needed."
        )
        lbl_bk_hint.setObjectName("SubtleLabel")
        lbl_bk_hint.setWordWrap(True)
        lbl_bk_hint.setStyleSheet("margin-left: 24px;")
        bk_lay.addWidget(lbl_bk_hint)

        self.archive_folder_row = QWidget()
        arch_lay = QHBoxLayout(self.archive_folder_row)
        arch_lay.setContentsMargins(24, 2, 0, 0)
        arch_lay.addWidget(QLabel("PC backup folder:"))
        self.edit_archive_dir = QLineEdit(str(default_archive_dir()))
        self.btn_browse_arch = QPushButton("Browse...")
        self.btn_browse_arch.clicked.connect(self._browse_archive_dir)
        arch_lay.addWidget(self.edit_archive_dir, 1)
        arch_lay.addWidget(self.btn_browse_arch)
        self.archive_folder_row.setEnabled(False)
        bk_lay.addWidget(self.archive_folder_row)
        root.addWidget(self.backup_box)

        # ---- Advanced Phone Power & Settle Options (clean & separated) ----
        self.adv_box = QGroupBox("Phone Power & Advanced Options")
        adv_form = QFormLayout(self.adv_box)
        adv_form.setSpacing(8)

        self.chk_keep_awake = QCheckBox("Keep phone screen awake while plugged in (restored automatically)")
        adv_form.addRow(self.chk_keep_awake)

        self.chk_pause_net = QCheckBox("Temporarily turn off phone Wi-Fi & mobile data during run (restored automatically)")
        self.chk_pause_net.toggled.connect(self._on_net_pause_toggled)
        adv_form.addRow(self.chk_pause_net)

        self.spin_settle_days = QSpinBox()
        self.spin_settle_days.setRange(0, 60)
        self.spin_settle_days.setValue(3)
        self.spin_settle_days.setSuffix(" days")
        adv_form.addRow("Recent-file skip window (for 2nd option):", self.spin_settle_days)

        self.adv_box.setVisible(False)
        root.addWidget(self.adv_box)

        # Nav row
        nav = QHBoxLayout()
        btn_back = QPushButton("<- Back")
        btn_back.clicked.connect(self.backRequested.emit)
        nav.addWidget(btn_back)
        nav.addStretch(1)
        self.btn_next = QPushButton("Next: Review ->")
        self.btn_next.setObjectName("PrimaryButton")
        self.btn_next.clicked.connect(self.continueRequested.emit)
        nav.addWidget(self.btn_next)
        root.addLayout(nav)
        root.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        for sig in (
            self.rb_accept.toggled,
            self.rb_backup_first.toggled,
            self.rb_export_only.toggled,
            self.chk_attestation.toggled,
            self.chk_accept_risk.toggled,
            self.chk_archive.toggled,
            self.chk_keep_awake.toggled,
        ):
            sig.connect(self._sync)
        self.spin_settle_days.valueChanged.connect(self._sync)
        self.edit_export_dir.textChanged.connect(self._sync)
        self.edit_export_phone.textChanged.connect(self._sync)
        self.edit_archive_dir.textChanged.connect(self._sync)

    def set_advanced_mode(self, enabled: bool) -> None:
        self.adv_box.setVisible(enabled)

    def bind_profile(self, profile: CompressionProfile) -> None:
        self._profile = profile
        self._sync()

    def set_detected_apps(self, apps: list[CloudAppInfo]) -> None:
        self._detected_apps = apps
        if not apps:
            self.lbl_detected.setText("No cloud photo apps were detected on this phone.")
            self.gphotos_banner.setVisible(False)
        else:
            lines = []
            for a in apps:
                lines.append(
                    f"<b>• {a.name}</b> — <i>{a.display_behaviour}</i><br>"
                    f"<span style='opacity:0.8;'>How to check backup status: {a.check_instructions}</span>"
                )
            self.lbl_detected.setText("<br><br>".join(lines))
            advice = get_google_photos_advice(apps)
            if advice:
                self.lbl_gphotos.setText(f"<b>Tip for Google Photos users:</b> {advice}")
                self.gphotos_banner.setVisible(True)
            else:
                self.gphotos_banner.setVisible(False)
            self.rb_accept.setChecked(True)
        self._sync()

    def _browse_export_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose export folder on PC", self.edit_export_dir.text())
        if d:
            self.edit_export_dir.setText(d)

    def _browse_archive_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose backup folder on PC", self.edit_archive_dir.text())
        if d:
            self.edit_archive_dir.setText(d)

    def _on_net_pause_toggled(self, checked: bool) -> None:
        if checked:
            QMessageBox.information(self, "Network Pause Note", NETWORK_PAUSE_WARNING)
        self._sync()

    def archive_dir_text(self) -> str:
        return self.edit_archive_dir.text().strip()

    def can_proceed(self) -> bool:
        """C2 enforcement: requires explicit confirmation when a cloud sync app is detected."""
        if not self._detected_apps:
            return True
        if self.rb_export_only.isChecked():
            return True
        if self.rb_backup_first.isChecked():
            return self.chk_attestation.isChecked()
        if self.rb_accept.isChecked():
            return self.chk_accept_risk.isChecked()
        return False

    def _sync(self) -> None:
        is_bf = self.rb_backup_first.isChecked()
        is_eo = self.rb_export_only.isChecked()
        is_ac = self.rb_accept.isChecked()

        show_confirm = bool(self._detected_apps) and not is_eo
        self.confirm_frame.setVisible(show_confirm)
        self.chk_attestation.setVisible(is_bf and bool(self._detected_apps))
        self.chk_accept_risk.setVisible(is_ac and bool(self._detected_apps))
        self.export_box.setVisible(is_eo)

        # Backup box only applies when replacing on phone; folder row enabled only when backup is checked
        self.backup_box.setVisible(not is_eo)
        self.archive_folder_row.setEnabled(self.chk_archive.isChecked())

        if is_eo:
            self._profile.cloud_policy = CloudPolicy.EXPORT_ONLY
        elif is_bf:
            self._profile.cloud_policy = CloudPolicy.BACKUP_FIRST
        else:
            self._profile.cloud_policy = CloudPolicy.ACCEPT_DUPLICATES

        self._profile.cloud_attestation_confirmed = self.chk_attestation.isChecked()
        self._profile.accept_duplicates_confirmed = self.chk_accept_risk.isChecked()
        self._profile.settle_window_days = self.spin_settle_days.value()
        self._profile.archive_originals = self.chk_archive.isChecked()
        self._profile.archive_retention_days = None
        self._profile.keep_device_awake = self.chk_keep_awake.isChecked()
        self._profile.pause_network_during_run = self.chk_pause_net.isChecked()
        self._profile.export_dir = self.edit_export_dir.text().strip()
        self._profile.export_push_remote_folder = self.edit_export_phone.text().strip()

        self.btn_next.setEnabled(self.can_proceed())
        self.settingsChanged.emit()
