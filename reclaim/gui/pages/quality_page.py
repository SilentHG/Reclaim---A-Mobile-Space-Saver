"""Step 3: Quality preset cards + Advanced Custom/Encoder/Format/Resource settings + Test on one file."""

from __future__ import annotations

import os

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.hw_detect import HardwareProbeReport, select_video_backend
from reclaim.core.profiles import (
    CompressionProfile,
    host_specs_summary,
    load_presets_catalog,
    profile_from_preset,
)
from reclaim.core.strings import (
    AV1_COMPATIBILITY_WARNING,
    CONCURRENT_JOBS_WARNING,
    HDR10_PLUS_WARNING,
    HEIC_CONVERSION_WARNING,
    HONEST_GPU_CPU_NOTICE,
    HONEST_LOSSY_NOTICE,
    ULTRA_HDR_PHOTO_WARNING,
)
from reclaim.core.types import EffortLevel, EncoderMode
from reclaim.gui.widgets import PresetCard


class QualityPage(QWidget):
    profileChanged = Signal(object)  # CompressionProfile
    testOneFileRequested = Signal()
    reprobeHwRequested = Signal()
    continueRequested = Signal()
    backRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._catalog = load_presets_catalog()
        self._profile = profile_from_preset(self._catalog.default_preset, self._catalog)
        self._hw_report: HardwareProbeReport | None = None
        self._cards: dict[str, PresetCard] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(14)

        root.addWidget(QLabel("<h2>3. Choose compression quality</h2>"))
        lbl_lossy = QLabel(HONEST_LOSSY_NOTICE)
        lbl_lossy.setWordWrap(True)
        lbl_lossy.setStyleSheet("opacity: 0.85;")
        root.addWidget(lbl_lossy)

        # Preset cards (Basic + Advanced)
        cards_row = QHBoxLayout()
        for pid in ("light", "balanced", "aggressive"):
            p = self._catalog.presets[pid]
            card = PresetCard(pid, p.name, p.subtitle, p.description)
            card.clicked.connect(self.select_preset)
            self._cards[pid] = card
            cards_row.addWidget(card)
        root.addLayout(cards_row)

        # Always-visible skip-limit card (default 500 KB photo min size, 15% min savings, optional reprocess)
        skip_card = QFrame()
        skip_card.setObjectName("CardFrame")
        skip_outer = QVBoxLayout(skip_card)
        skip_outer.setContentsMargins(14, 10, 14, 10)
        skip_outer.setSpacing(8)
        skip_lay = QHBoxLayout()
        skip_lay.setSpacing(14)

        skip_lay.addWidget(QLabel("<b>Skip photos smaller than:</b>"))
        self.spin_min_photo_kb = QSpinBox()
        self.spin_min_photo_kb.setRange(0, 50000)
        self.spin_min_photo_kb.setSingleStep(100)
        self.spin_min_photo_kb.setSuffix(" KB")
        self.spin_min_photo_kb.setValue(self._profile.min_photo_size_bytes // 1024)
        self.spin_min_photo_kb.setToolTip("Photos already smaller than this size will be skipped (default: 500 KB).")
        self.spin_min_photo_kb.valueChanged.connect(self._sync_profile_from_ui)
        skip_lay.addWidget(self.spin_min_photo_kb)

        skip_lay.addWidget(QLabel("<b>Min space saving to keep:</b>"))
        self.spin_min_savings = QSpinBox()
        self.spin_min_savings.setRange(0, 80)
        self.spin_min_savings.setSuffix(" %")
        self.spin_min_savings.setValue(self._profile.min_savings_percent)
        self.spin_min_savings.setToolTip("If compression saves less than this percentage, keep the untouched original.")
        self.spin_min_savings.valueChanged.connect(self._sync_profile_from_ui)
        skip_lay.addWidget(self.spin_min_savings)
        skip_lay.addStretch(1)
        skip_outer.addLayout(skip_lay)

        self.chk_allow_reprocess = QCheckBox(
            "Re-compress files already processed by an earlier run (keeps original if savings are below minimum %)"
        )
        self.chk_allow_reprocess.setChecked(False)
        self.chk_allow_reprocess.setToolTip(
            "Off by default to avoid double-compressing. Enable to re-run with newer encoder settings or a stronger preset."
        )
        self.chk_allow_reprocess.toggled.connect(self._sync_profile_from_ui)
        skip_outer.addWidget(self.chk_allow_reprocess)
        root.addWidget(skip_card)

        # Active hardware & PC auto-tuning summary
        self.lbl_hw_summary = QLabel("Encoder: Auto (probing hardware...)")
        self.lbl_hw_summary.setWordWrap(True)
        root.addWidget(self.lbl_hw_summary)
        lbl_specs = QLabel(f"<b>PC auto-tuning:</b> {host_specs_summary()}")
        lbl_specs.setObjectName("SubtleLabel")
        lbl_specs.setWordWrap(True)
        root.addWidget(lbl_specs)

        # ---- Advanced panel (hidden in Basic view, safe defaults always active) ----
        self.adv_container = QWidget()
        adv_lay = QVBoxLayout(self.adv_container)
        adv_lay.setContentsMargins(0, 8, 0, 0)
        adv_lay.setSpacing(12)

        # Encoder selection group
        enc_box = QGroupBox("Encoder & Hardware Acceleration")
        enc_form = QFormLayout(enc_box)
        enc_row = QHBoxLayout()
        self.enc_mode_combo = QComboBox()
        self.enc_mode_combo.addItem("Auto (GPU if available, else CPU)", EncoderMode.AUTO)
        self.enc_mode_combo.addItem("GPU only", EncoderMode.GPU)
        self.enc_mode_combo.addItem("CPU only (smallest size)", EncoderMode.CPU)
        self.enc_mode_combo.currentIndexChanged.connect(self._sync_profile_from_ui)
        enc_row.addWidget(self.enc_mode_combo, 1)
        btn_reprobe = QPushButton("Re-probe GPU")
        btn_reprobe.clicked.connect(self.reprobeHwRequested.emit)
        enc_row.addWidget(btn_reprobe)
        enc_form.addRow("Backend:", enc_row)
        lbl_honest_gpu = QLabel(HONEST_GPU_CPU_NOTICE)
        lbl_honest_gpu.setWordWrap(True)
        lbl_honest_gpu.setStyleSheet("opacity: 0.8; font-size: 12px;")
        enc_form.addRow(lbl_honest_gpu)
        adv_lay.addWidget(enc_box)

        # Custom quality settings group
        cust_box = QGroupBox("Custom Quality & Format Options")
        cust_form = QFormLayout(cust_box)

        self.codec_combo = QComboBox()
        self.codec_combo.addItem("H.265 / HEVC (default)", "hevc")
        self.codec_combo.addItem("H.264 (maximum compatibility)", "h264")
        self.codec_combo.addItem("AV1 (enable 'Allow AV1' below)", "av1")
        self._set_av1_option_enabled(False)
        self.codec_combo.currentIndexChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("Video codec:", self.codec_combo)

        self.effort_combo = QComboBox()
        self.effort_combo.addItem("Fast", EffortLevel.FAST)
        self.effort_combo.addItem("Balanced", EffortLevel.BALANCED)
        self.effort_combo.addItem("Thorough", EffortLevel.THOROUGH)
        self.effort_combo.setCurrentIndex(1)
        self.effort_combo.currentIndexChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("Encoding effort:", self.effort_combo)

        self.spin_crf = QSpinBox()
        self.spin_crf.setRange(16, 40)
        self.spin_crf.setValue(self._profile.video_cpu_crf)
        self.spin_crf.valueChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("CPU quality (CRF, lower=better):", self.spin_crf)

        self.spin_cq = QSpinBox()
        self.spin_cq.setRange(16, 45)
        self.spin_cq.setValue(self._profile.video_gpu_cq)
        self.spin_cq.valueChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("GPU quality (CQ/QP, lower=better):", self.spin_cq)

        self.res_combo = QComboBox()
        for lbl, val in (("Keep original", 0), ("2160p (4K)", 2160), ("1440p", 1440), ("1080p", 1080), ("720p", 720)):
            self.res_combo.addItem(lbl, val)
        self.res_combo.currentIndexChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("Video resolution cap (never upscales):", self.res_combo)

        self.audio_combo = QComboBox()
        self.audio_combo.addItem("Copy original audio", "copy")
        self.audio_combo.addItem("Re-encode AAC 96 kbps", "aac")
        self.audio_combo.currentIndexChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("Audio:", self.audio_combo)

        self.spin_photo_q = QSpinBox()
        self.spin_photo_q.setRange(50, 95)
        self.spin_photo_q.setValue(self._profile.photo_jpeg_quality)
        self.spin_photo_q.valueChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("Photo JPEG quality (50–95):", self.spin_photo_q)

        self.spin_photo_edge = QSpinBox()
        self.spin_photo_edge.setRange(0, 12000)
        self.spin_photo_edge.setSingleStep(500)
        self.spin_photo_edge.setSpecialValueText("Keep original")
        self.spin_photo_edge.valueChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("Photo max long edge (px):", self.spin_photo_edge)

        self.chk_hdr = QCheckBox("Include HDR videos (10-bit HEVC Main10; Dolby Vision always skipped)")
        self.chk_hdr.toggled.connect(self._sync_profile_from_ui)
        cust_form.addRow(self.chk_hdr)

        self.chk_hdr10_plus = QCheckBox("Allow HDR10+ videos (dynamic metadata will be lost)")
        self.chk_hdr10_plus.toggled.connect(self._on_hdr10_plus_toggled)
        cust_form.addRow(self.chk_hdr10_plus)

        self.chk_ultra_hdr = QCheckBox(
            "Include Ultra HDR / gain-map photos (converts to standard SDR; HDR boost will be lost)"
        )
        self.chk_ultra_hdr.toggled.connect(self._on_ultra_hdr_toggled)
        cust_form.addRow(self.chk_ultra_hdr)

        self.chk_av1 = QCheckBox("Allow AV1 codec (slower; older phones may not play smoothly)")
        self.chk_av1.toggled.connect(self._on_av1_toggled)
        cust_form.addRow(self.chk_av1)

        self.chk_heic_jpg = QCheckBox("Convert HEIC/HEIF to JPEG (changes filename; may cause cloud duplicates)")
        self.chk_heic_jpg.toggled.connect(self._on_heic_toggled)
        cust_form.addRow(self.chk_heic_jpg)

        self.chk_drop_data = QCheckBox("Allow dropping extra vendor metadata streams in videos")
        self.chk_drop_data.toggled.connect(self._sync_profile_from_ui)
        cust_form.addRow(self.chk_drop_data)

        self.verify_combo = QComboBox()
        self.verify_combo.addItem("Full decode + SSIM (default, safest)", "full")
        self.verify_combo.addItem("Quick sampled decode + SSIM", "quick")
        self.verify_combo.currentIndexChanged.connect(self._sync_profile_from_ui)
        cust_form.addRow("Verification strictness:", self.verify_combo)

        adv_lay.addWidget(cust_box)

        # Resource Limits group (FR-56..FR-60)
        res_box = QGroupBox("Resource Limits (Background-Friendly Defaults)")
        res_form = QFormLayout(res_box)

        self.chk_low_prio = QCheckBox("Run encoders at below-normal CPU priority")
        self.chk_low_prio.setChecked(True)
        self.chk_low_prio.toggled.connect(self._sync_profile_from_ui)
        res_form.addRow(self.chk_low_prio)

        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, max(1, os.cpu_count() or 8))
        self.spin_threads.setValue(self._profile.resources.cpu_threads)
        self.spin_threads.valueChanged.connect(self._sync_profile_from_ui)
        res_form.addRow("CPU threads budget:", self.spin_threads)

        self.speed_combo = QComboBox()
        for lbl, val in (("Unlimited", None), ("8× real time", 8.0), ("4× real time", 4.0), ("2× real time", 2.0), ("1× real time", 1.0)):
            self.speed_combo.addItem(lbl, val)
        self.speed_combo.currentIndexChanged.connect(self._sync_profile_from_ui)
        res_form.addRow("Video speed cap (-readrate):", self.speed_combo)

        self.chk_pause_battery = QCheckBox("Pause automatically when laptop is on battery power")
        self.chk_pause_battery.toggled.connect(self._sync_profile_from_ui)
        res_form.addRow(self.chk_pause_battery)

        self.spin_conc_vids = QSpinBox()
        self.spin_conc_vids.setRange(1, 4)
        self.spin_conc_vids.setValue(1)
        self.spin_conc_vids.setToolTip(CONCURRENT_JOBS_WARNING)
        self.spin_conc_vids.valueChanged.connect(self._sync_profile_from_ui)
        res_form.addRow("Concurrent video jobs:", self.spin_conc_vids)

        self.spin_photo_workers = QSpinBox()
        self.spin_photo_workers.setRange(1, max(1, os.cpu_count() or 8))
        self.spin_photo_workers.setValue(self._profile.resources.max_photo_workers)
        self.spin_photo_workers.valueChanged.connect(self._sync_profile_from_ui)
        res_form.addRow("Photo worker threads:", self.spin_photo_workers)

        adv_lay.addWidget(res_box)

        # Test on one file button (FR-16)
        self.btn_test_one = QPushButton("Test on one file (local before/after preview, phone untouched)")
        self.btn_test_one.clicked.connect(self.testOneFileRequested.emit)
        adv_lay.addWidget(self.btn_test_one)

        self.adv_container.setVisible(False)
        root.addWidget(self.adv_container)

        # Nav row
        nav = QHBoxLayout()
        btn_back = QPushButton("<- Back")
        btn_back.clicked.connect(self.backRequested.emit)
        nav.addWidget(btn_back)
        nav.addStretch(1)
        btn_next = QPushButton("Next: Cloud check ->")
        btn_next.setObjectName("PrimaryButton")
        btn_next.clicked.connect(self.continueRequested.emit)
        nav.addWidget(btn_next)
        root.addLayout(nav)
        root.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        self.select_preset("balanced")

    def set_advanced_mode(self, enabled: bool) -> None:
        self.adv_container.setVisible(enabled)

    def set_hardware_report(self, hw: HardwareProbeReport) -> None:
        self._hw_report = hw
        self._refresh_hw_label()

    def _refresh_hw_label(self) -> None:
        if self._hw_report is None:
            self.lbl_hw_summary.setText("Encoder: Auto (FFmpeg not probed yet)")
            return
        try:
            backend, _, reason = select_video_backend(self._hw_report, self._profile)
            self.lbl_hw_summary.setText(f"<b>Active video encoder:</b> {backend.display_name} — {reason}")
        except Exception as exc:
            self.lbl_hw_summary.setText(f"<b>Video encoder status:</b> {exc}")

    def select_preset(self, preset_id: str) -> None:
        p = self._catalog.presets[preset_id]
        for pid, card in self._cards.items():
            card.set_selected(pid == preset_id)
        self._profile.preset_id = preset_id
        self._profile.video_ssim_threshold = p.video_ssim_threshold
        self.spin_photo_q.blockSignals(True)
        self.spin_photo_edge.blockSignals(True)
        self.spin_crf.blockSignals(True)
        self.spin_cq.blockSignals(True)
        self.res_combo.blockSignals(True)
        self.audio_combo.blockSignals(True)
        self.spin_min_savings.blockSignals(True)

        self.spin_photo_q.setValue(p.photo_jpeg_quality)
        self.spin_photo_edge.setValue(p.photo_max_long_edge)
        self.spin_crf.setValue(p.video_cpu_crf)
        self.spin_cq.setValue(p.video_gpu_cq)
        idx_res = self.res_combo.findData(p.video_max_height)
        if idx_res >= 0:
            self.res_combo.setCurrentIndex(idx_res)
        idx_aud = self.audio_combo.findData(p.video_audio_mode)
        if idx_aud >= 0:
            self.audio_combo.setCurrentIndex(idx_aud)
        self.spin_min_savings.setValue(p.min_savings_percent)

        for w in (self.spin_photo_q, self.spin_photo_edge, self.spin_crf, self.spin_cq, self.res_combo, self.audio_combo, self.spin_min_savings):
            w.blockSignals(False)

        self._sync_profile_from_ui()

    def _set_av1_option_enabled(self, enabled: bool) -> None:
        model = self.codec_combo.model()
        idx_av1 = self.codec_combo.findData("av1")
        if idx_av1 >= 0 and hasattr(model, "item"):
            item = model.item(idx_av1)
            if item is not None:
                item.setEnabled(enabled)
        if not enabled and self.codec_combo.currentData() == "av1":
            self.codec_combo.blockSignals(True)
            self.codec_combo.setCurrentIndex(0)
            self.codec_combo.blockSignals(False)

    def _on_av1_toggled(self, checked: bool) -> None:
        self._set_av1_option_enabled(checked)
        if checked:
            QMessageBox.information(self, "AV1 Compatibility Note", AV1_COMPATIBILITY_WARNING)
        self._sync_profile_from_ui()

    def _on_hdr10_plus_toggled(self, checked: bool) -> None:
        if checked:
            QMessageBox.information(self, "HDR10+ Dynamic Metadata", HDR10_PLUS_WARNING)
        self._sync_profile_from_ui()

    def _on_ultra_hdr_toggled(self, checked: bool) -> None:
        if checked:
            QMessageBox.information(self, "Ultra HDR / Gain-Map Photos", ULTRA_HDR_PHOTO_WARNING)
        self._sync_profile_from_ui()

    def _on_heic_toggled(self, checked: bool) -> None:
        if checked:
            QMessageBox.warning(self, "HEIC to JPEG Conversion", HEIC_CONVERSION_WARNING)
        self._sync_profile_from_ui()

    def _sync_profile_from_ui(self) -> None:
        codec = str(self.codec_combo.currentData() or "hevc")
        allow_av1 = self.chk_av1.isChecked()
        if codec == "av1" and not allow_av1:
            codec = "hevc"

        self._profile.photo_jpeg_quality = self.spin_photo_q.value()
        self._profile.photo_max_long_edge = self.spin_photo_edge.value()
        self._profile.video_codec = codec
        self._profile.video_cpu_crf = self.spin_crf.value()
        self._profile.video_gpu_cq = self.spin_cq.value()
        self._profile.video_max_height = int(self.res_combo.currentData() or 0)
        self._profile.video_audio_mode = str(self.audio_combo.currentData() or "copy")
        self._profile.video_audio_bitrate_kbps = 96 if self._profile.video_audio_mode == "aac" else 0
        self._profile.video_effort = EffortLevel(str(self.effort_combo.currentData() or EffortLevel.BALANCED.value))
        self._profile.encoder_mode = EncoderMode(str(self.enc_mode_combo.currentData() or EncoderMode.AUTO.value))
        self._profile.include_hdr = self.chk_hdr.isChecked()
        self._profile.allow_hdr10_plus = self.chk_hdr10_plus.isChecked()
        self._profile.include_ultra_hdr_photos = self.chk_ultra_hdr.isChecked()
        self._profile.allow_av1 = allow_av1
        self._profile.convert_heic_to_jpeg = self.chk_heic_jpg.isChecked()
        self._profile.allow_drop_extra_streams = self.chk_drop_data.isChecked()
        self._profile.allow_reprocess = self.chk_allow_reprocess.isChecked()
        self._profile.min_savings_percent = self.spin_min_savings.value()
        self._profile.min_photo_size_bytes = self.spin_min_photo_kb.value() * 1024
        self._profile.verify_mode = str(self.verify_combo.currentData() or "full")

        self._profile.resources.below_normal_priority = self.chk_low_prio.isChecked()
        self._profile.resources.cpu_threads = self.spin_threads.value()
        self._profile.resources.gpu_usage_limit_percent = None
        self._profile.resources.speed_cap_rate = self.speed_combo.currentData()
        self._profile.resources.pause_on_battery = self.chk_pause_battery.isChecked()
        self._profile.resources.max_concurrent_videos = self.spin_conc_vids.value()
        self._profile.resources.max_photo_workers = min(
            self.spin_photo_workers.value(), self.spin_threads.value()
        )

        self._refresh_hw_label()
        self.profileChanged.emit(self._profile)

    def current_profile(self) -> CompressionProfile:
        return self._profile
