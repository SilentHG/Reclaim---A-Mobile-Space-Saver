"""Reusable PySide6 widgets: PresetCard, LiveLoadGraph, BeforeAfterDialog, UsbHelpDialog, AboutDialog."""

from __future__ import annotations

from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from reclaim import __app_name__, __version__
from reclaim.core.pipeline import SingleFileTestResult
from reclaim.core.strings import USB_HELP_STEPS, format_skip_reason
from reclaim.core.types import MediaType
from reclaim.gui.models import format_bytes


class PresetCard(QFrame):
    """Selectable quality preset card with plain-language description (Section 5.1)."""

    clicked = Signal(str)

    def __init__(
        self,
        preset_id: str,
        title: str,
        subtitle: str,
        description: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.preset_id = preset_id
        self._selected = False
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("PresetCard")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)

        lbl_title = QLabel(f"<b>{title}</b>  <span style='opacity:0.75;'>({subtitle})</span>")
        lbl_desc = QLabel(description)
        lbl_desc.setWordWrap(True)
        layout.addWidget(lbl_title)
        layout.addWidget(lbl_desc)
        self._update_style()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._update_style()

    def _update_style(self) -> None:
        if self._selected:
            self.setStyleSheet(
                "#PresetCard { border: 2px solid #2563eb; border-radius: 8px; background: rgba(37,99,235,0.10); }"
            )
        else:
            self.setStyleSheet(
                "#PresetCard { border: 1px solid rgba(128,128,128,0.4); border-radius: 8px; }"
            )

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.clicked.emit(self.preset_id)
        super().mousePressEvent(event)


class LiveLoadGraph(QWidget):
    """Compact real-time CPU & GPU load sparkline chart for Advanced Progress view (Section 10)."""

    def __init__(self, max_points: int = 60, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cpu: deque[float] = deque([0.0] * max_points, maxlen=max_points)
        self._gpu: deque[float] = deque([0.0] * max_points, maxlen=max_points)
        self.setMinimumHeight(88)
        self.setMaximumHeight(110)

    def add_sample(self, cpu_pct: float, gpu_pct: float | None) -> None:
        self._cpu.append(max(0.0, min(100.0, cpu_pct)))
        self._gpu.append(max(0.0, min(100.0, gpu_pct if gpu_pct is not None else 0.0)))
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        margin = 6

        # Background + grid lines
        painter.fillRect(0, 0, w, h, QColor(20, 24, 32, 35))
        grid_pen = QPen(QColor(130, 130, 130, 60), 1, Qt.PenStyle.DotLine)
        painter.setPen(grid_pen)
        for pct in (25, 50, 75):
            y = h - margin - (pct / 100.0) * (h - 2 * margin)
            painter.drawLine(margin, int(y), w - margin, int(y))

        def _draw_series(vals: deque[float], color: QColor) -> None:
            if len(vals) < 2:
                return
            path = QPainterPath()
            step_x = (w - 2 * margin) / float(len(vals) - 1)
            for i, val in enumerate(vals):
                x = margin + i * step_x
                y = h - margin - (val / 100.0) * (h - 2 * margin)
                if i == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            painter.setPen(QPen(color, 2.0))
            painter.drawPath(path)

        _draw_series(self._cpu, QColor("#3b82f6"))  # Blue = CPU
        _draw_series(self._gpu, QColor("#10b981"))  # Green = GPU

        # Legend
        painter.setPen(QColor("#3b82f6"))
        painter.drawText(10, 16, f"CPU {self._cpu[-1]:.0f}%")
        painter.setPen(QColor("#10b981"))
        painter.drawText(88, 16, f"GPU {self._gpu[-1]:.0f}%")


class UsbHelpDialog(QDialog):
    """FR-2: Step-by-step illustrated guide for enabling USB debugging & File transfer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Having trouble connecting your Android phone?")
        self.resize(620, 520)

        root = QVBoxLayout(self)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)

        # Clean inline SVG phone/cable diagram + plain-language steps
        steps_html = "".join(
            f"<div style='margin-bottom:12px; padding:10px; border:1px solid #8884; border-radius:6px;'>"
            f"<div style='font-weight:bold; font-size:14px;'>{title}</div>"
            f"<div style='margin-top:4px;'>{body}</div></div>"
            for title, body in USB_HELP_STEPS
        )
        html = f"""
        <h2>Connect your Android phone step by step</h2>
        <p>Reclaim uses USB debugging (ADB) to read and safely replace media files without modifying anything until verified.</p>
        {steps_html}
        """
        browser.setHtml(html)
        root.addWidget(browser)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        root.addWidget(btn_close, alignment=Qt.AlignmentFlag.AlignRight)


class BeforeAfterDialog(QDialog):
    """FR-16: 'Test on one file' side-by-side preview without touching the phone."""

    def __init__(self, res: SingleFileTestResult, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Test on one file — Before / After Preview")
        self.resize(820, 560)
        layout = QVBoxLayout(self)

        if res.skip_reason is not None:
            layout.addWidget(QLabel(f"<b>File would be skipped:</b> {format_skip_reason(res.skip_reason.value)}"))
        elif not res.success:
            layout.addWidget(QLabel(f"<b>Compression/Verification failed:</b> {res.error}"))
        else:
            saved = max(0, res.bytes_before - res.bytes_after)
            pct = (saved / res.bytes_before * 100.0) if res.bytes_before > 0 else 0.0
            ssim_str = f" | SSIM: {res.ssim:.4f}" if res.ssim is not None else ""
            summary = QLabel(
                f"<b>Encoder:</b> {res.encoder_used} | "
                f"<b>Before:</b> {format_bytes(res.bytes_before)} -> "
                f"<b>After:</b> {format_bytes(res.bytes_after)} "
                f"(<b>Saved {format_bytes(saved)} / {pct:.1f}%</b>){ssim_str}<br>"
                f"<span style='opacity:0.75;'>Phone was NOT modified — this preview ran locally on your PC.</span>"
            )
            summary.setWordWrap(True)
            layout.addWidget(summary)

            if res.orig_probe and res.orig_probe.media_type == MediaType.PHOTO and res.compressed_path:
                split = QHBoxLayout()
                for label_txt, path in (("Original", res.original_path), ("Compressed", res.compressed_path)):
                    box = QVBoxLayout()
                    box.addWidget(QLabel(f"<b>{label_txt}</b> ({format_bytes(path.stat().st_size)})"))
                    scroll = QScrollArea()
                    lbl_img = QLabel()
                    pix = QPixmap(str(path))
                    if not pix.isNull():
                        lbl_img.setPixmap(pix.scaled(360, 360, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                    scroll.setWidget(lbl_img)
                    box.addWidget(scroll)
                    split.addLayout(box)
                layout.addLayout(split)
            elif res.orig_probe and res.out_probe:
                info_tbl = QLabel(
                    f"<b>Video Comparison</b><br>"
                    f"Resolution: {res.orig_probe.width}x{res.orig_probe.height} -> {res.out_probe.width}x{res.out_probe.height}<br>"
                    f"Codec: {res.orig_probe.video_codec} -> {res.out_probe.video_codec}<br>"
                    f"Bitrate: {res.orig_probe.video_bitrate_bps // 1000} kbps -> {res.out_probe.video_bitrate_bps // 1000} kbps<br>"
                    f"Duration: {res.orig_probe.duration_sec:.2f}s -> {res.out_probe.duration_sec:.2f}s"
                )
                layout.addWidget(info_tbl)

        btn = QPushButton("Close")
        btn.clicked.connect(self.accept)
        layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignRight)


class AboutDialog(QDialog):
    """Section 14: About screen with third-party notices (FFmpeg GPL, ADB, ExifTool, Qt)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"About {__app_name__}")
        self.resize(560, 420)
        layout = QVBoxLayout(self)
        browser = QTextBrowser()
        notices_path = Path(__file__).resolve().parent.parent.parent / "packaging" / "THIRD_PARTY_NOTICES.md"
        notices_text = (
            notices_path.read_text(encoding="utf-8")
            if notices_path.is_file()
            else (
                "Reclaim uses external binaries invoked as separate processes:\n"
                "- FFmpeg / FFprobe (GPL-3.0 when built with libx265; source available per GPL)\n"
                "- Android Debug Bridge / platform-tools (Apache-2.0)\n"
                "- ExifTool (Artistic / GPL)\n"
                "- PySide6 / Qt (LGPL-3.0), Pillow (HPND), psutil (BSD-3-Clause)"
            )
        )
        browser.setMarkdown(
            f"# {__app_name__} v{__version__}\n\n"
            "Safe, resumable Android photo & video compression tool over USB (ADB).\n\n"
            "100% local & offline. Zero telemetry.\n\n"
            "## Third-Party Licences\n\n"
            f"{notices_text}"
        )
        layout.addWidget(browser)
        btn = QPushButton("Close")
        btn.clicked.connect(self.accept)
        layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignRight)
