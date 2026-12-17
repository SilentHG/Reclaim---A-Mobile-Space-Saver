"""Adaptive light/dark modern stylesheet and UX polish helpers for Reclaim PySide6 GUI."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QSlider,
    QWidget,
)


class _NoWheelOnInputsFilter(QObject):
    """Ignore mouse-wheel events on combo boxes, spinboxes, and sliders so scrolling pages never mutates values."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if event.type() == QEvent.Type.Wheel and isinstance(
            watched, (QComboBox, QAbstractSpinBox, QSlider)
        ):
            event.ignore()
            return True
        return super().eventFilter(watched, event)


_WHEEL_FILTER: _NoWheelOnInputsFilter | None = None


def _get_wheel_filter() -> _NoWheelOnInputsFilter:
    global _WHEEL_FILTER
    if _WHEEL_FILTER is None:
        _WHEEL_FILTER = _NoWheelOnInputsFilter()
    return _WHEEL_FILTER


def polish_input_widgets(root: QWidget) -> None:
    """Apply clean numeric box styling (no blank +/- buttons) and block accidental wheel changes."""
    wf = _get_wheel_filter()
    for w in root.findChildren(QAbstractSpinBox):
        w.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        w.installEventFilter(wf)
    for w in root.findChildren(QComboBox):
        w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        w.installEventFilter(wf)
    for w in root.findChildren(QSlider):
        w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        w.installEventFilter(wf)


def is_dark_mode(app: QApplication | None = None) -> bool:
    inst = app or QApplication.instance()
    if isinstance(inst, QApplication):
        try:
            return inst.styleHints().colorScheme() == Qt.ColorScheme.Dark
        except Exception:
            pass
    return False


def build_stylesheet(dark: bool) -> str:
    if dark:
        bg = "#12161f"
        surface = "#1a202c"
        surface_alt = "#222a3a"
        hover_bg = "#283246"
        border = "#2f3a4f"
        text = "#edf2f7"
        subtle = "#9aa7b8"
        disabled_text = "#5b677a"
        accent = "#3b82f6"
        accent_hover = "#2563eb"
        accent_soft = "#1d2d4a"
        accent_text = "#93c5fd"
        danger = "#ef4444"
        scroll_thumb = "#3a475f"
        scroll_hover = "#4d5e7c"
    else:
        bg = "#f4f6fb"
        surface = "#ffffff"
        surface_alt = "#eef2f8"
        hover_bg = "#e4ebf6"
        border = "#d5deec"
        text = "#162032"
        subtle = "#5b6a80"
        disabled_text = "#9aa7b8"
        accent = "#2563eb"
        accent_hover = "#1d4ed8"
        accent_soft = "#dbeafe"
        accent_text = "#1d4ed8"
        danger = "#dc2626"
        scroll_thumb = "#c1cde0"
        scroll_hover = "#9eb0cc"

    return f"""
    QMainWindow, QDialog {{
        background-color: {bg};
        color: {text};
        font-family: "Segoe UI", "Inter", system-ui, sans-serif;
        font-size: 13px;
    }}
    QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
        background-color: {bg};
        border: none;
    }}
    QWidget {{
        color: {text};
    }}
    QCheckBox {{
        spacing: 8px;
    }}
    QCheckBox::indicator, QRadioButton::indicator {{
        width: 16px;
        height: 16px;
    }}
    QCheckBox::indicator {{
        border: 1.5px solid {border};
        border-radius: 4px;
        background-color: {surface};
    }}
    QCheckBox::indicator:hover {{
        border-color: {accent};
    }}
    QCheckBox::indicator:checked {{
        border: 2px solid {accent};
        background-color: {accent};
    }}
    QRadioButton::indicator {{
        border: 1.5px solid {border};
        border-radius: 9px;
        background-color: {surface};
    }}
    QRadioButton::indicator:hover {{
        border-color: {accent};
    }}
    QRadioButton::indicator:checked {{
        border: 5px solid {accent};
        background-color: #ffffff;
    }}
    QLabel#SubtleLabel {{
        color: {subtle};
    }}
    QFrame#HeaderBar {{
        background-color: {surface};
        border-bottom: 1px solid {border};
    }}
    QFrame#CardFrame {{
        background-color: {surface};
        border: 1px solid {border};
        border-radius: 10px;
    }}
    QFrame#SoftBar {{
        background-color: {surface_alt};
        border: 1px solid {border};
        border-radius: 8px;
    }}
    QFrame#InfoBanner {{
        background-color: {accent_soft};
        border: 1px solid {accent};
        border-radius: 8px;
    }}
    /* Sidebar: solid colours for every state so hover/focus transitions never hide or flicker text */
    QListWidget#SidebarList {{
        background-color: {surface};
        border: none;
        border-right: 1px solid {border};
        padding: 10px 8px;
        outline: none;
    }}
    QListWidget#SidebarList::item {{
        background-color: transparent;
        color: {subtle};
        padding: 10px 14px;
        margin: 2px 0px;
        border-radius: 8px;
        font-weight: 500;
    }}
    QListWidget#SidebarList::item:hover {{
        background-color: {hover_bg};
        color: {text};
    }}
    QListWidget#SidebarList::item:selected,
    QListWidget#SidebarList::item:selected:active,
    QListWidget#SidebarList::item:selected:!active,
    QListWidget#SidebarList::item:selected:hover {{
        background-color: {accent_soft};
        color: {accent_text};
        font-weight: 700;
    }}
    QListWidget#SidebarList::item:disabled,
    QListWidget#SidebarList::item:disabled:hover {{
        background-color: transparent;
        color: {disabled_text};
    }}
    QGroupBox {{
        background-color: {surface};
        border: 1px solid {border};
        border-radius: 10px;
        margin-top: 14px;
        padding: 14px 14px 12px 14px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 12px;
        padding: 0 6px;
        color: {text};
    }}
    QPushButton {{
        background-color: {surface};
        color: {text};
        border: 1px solid {border};
        border-radius: 7px;
        padding: 6px 14px;
        min-height: 20px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {hover_bg};
        border-color: {accent};
    }}
    QPushButton:disabled {{
        color: {disabled_text};
        border-color: {border};
    }}
    QPushButton#PrimaryButton {{
        background-color: {accent};
        color: #ffffff;
        border: 1px solid {accent};
        font-weight: 600;
        padding: 7px 18px;
    }}
    QPushButton#PrimaryButton:hover {{
        background-color: {accent_hover};
        border-color: {accent_hover};
    }}
    QPushButton#PrimaryButton:disabled {{
        background-color: {border};
        border-color: {border};
        color: {disabled_text};
    }}
    QPushButton#DangerButton {{
        background-color: transparent;
        color: {danger};
        border: 1px solid {danger};
        font-weight: 600;
    }}
    QPushButton#DangerButton:hover {{
        background-color: {danger};
        color: #ffffff;
    }}
    QPushButton#PillButton {{
        background-color: {surface};
        color: {text};
        border: 1px solid {border};
        border-radius: 14px;
        padding: 4px 12px;
        font-size: 12px;
    }}
    QPushButton#PillButton:hover {{
        background-color: {accent_soft};
        border-color: {accent};
        color: {accent_text};
    }}
    QPushButton#PillButton[active="true"] {{
        background-color: {accent};
        border-color: {accent};
        color: #ffffff;
        font-weight: 600;
    }}
    /* Clean numeric & text inputs with no empty +/- arrow boxes */
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {surface};
        color: {text};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 5px 10px;
        min-height: 20px;
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border-color: {accent};
    }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
        width: 0px;
        height: 0px;
        border: none;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 24px;
        border-left: 1px solid {border};
        border-top-right-radius: 6px;
        border-bottom-right-radius: 6px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {surface};
        color: {text};
        border: 1px solid {border};
        selection-background-color: {accent_soft};
        selection-color: {accent_text};
        outline: none;
    }}
    QTableView, QTreeWidget, QTableWidget, QPlainTextEdit {{
        background-color: {surface};
        alternate-background-color: {surface_alt};
        color: {text};
        border: 1px solid {border};
        border-radius: 8px;
        gridline-color: {border};
        selection-background-color: {accent_soft};
        selection-color: {accent_text};
    }}
    QHeaderView::section, QTableCornerButton::section {{
        background-color: {surface_alt};
        color: {subtle};
        border: none;
        border-right: 1px solid {border};
        border-bottom: 1px solid {border};
        padding: 6px 10px;
        font-weight: 600;
    }}
    QHeaderView::section:hover {{
        background-color: {hover_bg};
        color: {text};
    }}
    QSplitter::handle {{
        background-color: {border};
        border-radius: 2px;
        margin: 2px;
    }}
    QSplitter::handle:hover {{
        background-color: {accent};
    }}
    QTabWidget::pane {{
        background-color: {surface};
        border: 1px solid {border};
        border-radius: 8px;
        top: -1px;
    }}
    QTabBar::tab {{
        background-color: {surface_alt};
        color: {subtle};
        border: 1px solid {border};
        border-bottom: none;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        padding: 7px 16px;
        margin-right: 3px;
        font-weight: 500;
    }}
    QTabBar::tab:hover {{
        background-color: {hover_bg};
        color: {text};
    }}
    QTabBar::tab:selected {{
        background-color: {surface};
        color: {accent_text};
        font-weight: 700;
    }}
    QProgressBar {{
        background-color: {surface_alt};
        color: {text};
        border: 1px solid {border};
        border-radius: 7px;
        text-align: center;
        min-height: 20px;
        font-weight: 600;
    }}
    QProgressBar::chunk {{
        background-color: {accent};
        border-radius: 6px;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {scroll_thumb};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {scroll_hover};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {scroll_thumb};
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {scroll_hover};
    }}
    """


def apply_reclaim_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet(is_dark_mode(app)))
    app.installEventFilter(_get_wheel_filter())
