"""Step 5: Review summary page (counts, space requirements, archive path, Start & Dry run)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.profiles import CompressionProfile, SavingsEstimator
from reclaim.core.tools import default_archive_dir, disk_free_bytes
from reclaim.core.types import CloudPolicy, DeviceInfo, RemoteFile
from reclaim.gui.models import format_bytes


class ReviewPage(QWidget):
    startRequested = Signal()
    dryRunRequested = Signal()
    backRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(14)

        root.addWidget(QLabel("<h2>5. Review and start</h2>"))
        root.addWidget(
            QLabel("Check the summary below. Every replacement is verified on your phone before the original is touched.")
        )

        card = QFrame()
        card.setObjectName("CardFrame")
        form = QFormLayout(card)
        form.setContentsMargins(18, 16, 18, 16)
        form.setSpacing(10)

        self.lbl_device = QLabel("—")
        self.lbl_counts = QLabel("—")
        self.lbl_savings = QLabel("—")
        self.lbl_time = QLabel("—")
        self.lbl_phone_space = QLabel("—")
        self.lbl_host_space = QLabel("—")
        self.lbl_archive = QLabel("—")
        self.lbl_policy = QLabel("—")
        self.lbl_preset = QLabel("—")

        form.addRow("<b>Phone:</b>", self.lbl_device)
        form.addRow("<b>Selected media:</b>", self.lbl_counts)
        form.addRow("<b>Estimated savings (estimate):</b>", self.lbl_savings)
        form.addRow("<b>Estimated duration (estimate):</b>", self.lbl_time)
        form.addRow("<b>Phone temporary space needed:</b>", self.lbl_phone_space)
        form.addRow("<b>PC backup space needed:</b>", self.lbl_host_space)
        form.addRow("<b>Originals backup folder (on PC):</b>", self.lbl_archive)
        form.addRow("<b>Cloud policy:</b>", self.lbl_policy)
        form.addRow("<b>Quality preset / mode:</b>", self.lbl_preset)
        root.addWidget(card)

        self.lbl_space_warn = QLabel("")
        self.lbl_space_warn.setWordWrap(True)
        self.lbl_space_warn.setStyleSheet("color: #dc2626; font-weight: bold;")
        root.addWidget(self.lbl_space_warn)

        btn_row = QHBoxLayout()
        btn_back = QPushButton("<- Back")
        btn_back.clicked.connect(self.backRequested.emit)
        btn_row.addWidget(btn_back)
        btn_row.addStretch(1)

        self.btn_dry_run = QPushButton("Dry run (simulate only)")
        self.btn_dry_run.clicked.connect(self.dryRunRequested.emit)
        btn_row.addWidget(self.btn_dry_run)

        self.btn_start = QPushButton("Start Compression")
        self.btn_start.setObjectName("PrimaryButton")
        self.btn_start.setMinimumHeight(38)
        self.btn_start.clicked.connect(self.startRequested.emit)
        btn_row.addWidget(self.btn_start)
        root.addLayout(btn_row)
        root.addStretch(1)

    def set_advanced_mode(self, enabled: bool) -> None:
        self.btn_dry_run.setVisible(enabled)

    def populate(
        self,
        device: DeviceInfo | None,
        files: list[RemoteFile],
        profile: CompressionProfile,
        archive_dir: Path | None = None,
        is_gpu: bool = False,
    ) -> None:
        self.lbl_device.setText(f"{device.display_name} [{device.serial}]" if device else "None")
        est = SavingsEstimator.from_profile(profile, is_gpu=is_gpu).estimate_files(files)
        largest = max((f.size for f in files), default=0)

        n_photos = sum(1 for f in files if f.media_type.value == "photo")
        n_videos = sum(1 for f in files if f.media_type.value == "video")
        parts: list[str] = []
        if n_photos:
            parts.append(f"{n_photos:,} photo{'s' if n_photos != 1 else ''}")
        if n_videos:
            parts.append(f"{n_videos:,} video{'s' if n_videos != 1 else ''}")
        detail = f" ({', '.join(parts)})" if parts else ""
        self.lbl_counts.setText(f"{len(files):,} files{detail} · {format_bytes(est.total_input_bytes)}")
        self.lbl_savings.setText(
            f"{format_bytes(est.estimated_saved_low_bytes)} – {format_bytes(est.estimated_saved_high_bytes)}"
        )
        mins = max(1, int(round(est.estimated_seconds / 60.0)))
        self.lbl_time.setText(f"~{mins} min")

        # Phone only ever stages 1 compressed file at a time — space is freed as each file finishes!
        phone_needed = largest + 50 * 1024 * 1024
        phone_free = device.free_bytes_internal if device else None
        if phone_free is not None:
            self.lbl_phone_space.setText(
                f"{format_bytes(phone_needed)} temporary ({format_bytes(phone_free)} free — "
                "replaces 1 file at a time & frees space as it goes)"
            )
        else:
            self.lbl_phone_space.setText(f"{format_bytes(phone_needed)} temporary (1 file at a time)")

        arch_path = archive_dir or default_archive_dir()
        host_needed = (est.total_input_bytes if profile.archive_originals else largest * 2) + 100 * 1024 * 1024
        try:
            host_free = disk_free_bytes(arch_path)
            self.lbl_host_space.setText(
                f"{format_bytes(host_needed)} needed ({format_bytes(host_free)} available)"
            )
        except OSError:
            host_free = None
            self.lbl_host_space.setText(f"{format_bytes(host_needed)} needed")

        if profile.cloud_policy == CloudPolicy.EXPORT_ONLY:
            self.lbl_archive.setText(f"Export-only -> {profile.export_dir or '(default Export folder)'}")
        elif profile.archive_originals:
            self.lbl_archive.setText(str(arch_path))
        else:
            self.lbl_archive.setText("Disabled (originals will NOT be archived)")

        self.lbl_policy.setText(str(profile.cloud_policy).replace("_", " ").title())
        self.lbl_preset.setText(
            f"{profile.preset_id.title()} | Video: {profile.video_codec.upper()} | Encoder: {str(profile.encoder_mode).upper()}"
        )

        warnings: list[str] = []
        if phone_free is not None and phone_free < phone_needed and profile.cloud_policy != CloudPolicy.EXPORT_ONLY:
            warnings.append("Warning: Phone free space may be insufficient for staging the largest file.")
        if host_free is not None and host_free < host_needed:
            warnings.append("Warning: PC free space may be insufficient for archiving all selected originals.")
        self.lbl_space_warn.setText("\n".join(warnings))
        self.btn_start.setEnabled(bool(device and files))
        self.btn_dry_run.setEnabled(bool(device and files))
