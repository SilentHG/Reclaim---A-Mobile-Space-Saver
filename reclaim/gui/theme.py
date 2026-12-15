"""Adaptive light/dark modern stylesheet for Reclaim PySide6 GUI."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication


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
        bg = "#141820"
        surface = "#1c222d"
        surface_alt = "#222938"
        border = "#2e3748"
        text = "#edf2f7"
        subtle = "#9aa7b8"
        accent = "#3b82f6"
        accent_hover = "#2563eb"
        accent_soft = "rgba(59, 130, 246, 0.16)"
        danger = "#ef4444"
    else:
        bg = "#f5f7fb"
        surface = "#ffffff"
        surface_alt = "#edf1f7"
        border = "#d8e0ec"
        text = "#162032"
        subtle = "#5c6b80"
        accent = "#2563eb"
        accent_hover = "#1d4ed8"
        accent_soft = "rgba(37, 99, 235, 0.10)"
        danger = "#dc2626"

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
    QCheckBox::indicator, QRadioButton::indicator {{
        width: 16px;
        height: 16px;
    }}
    QCheckBox::indicator {{
        border: 1.5px solid {border};
        border-radius: 4px;
        background-color: {surface};
    }}
    QCheckBox::indicator:checked {{
        border-color: {accent};
        background-color: {accent};
    }}
    QRadioButton::indicator {{
        border: 1.5px solid {border};
        border-radius: 9px;
        background-color: {surface};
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
    QListWidget#SidebarList {{
        background-color: {surface};
        border: none;
        border-right: 1px solid {border};
        padding: 10px 8px;
        outline: none;
    }}
    QListWidget#SidebarList::item {{
        padding: 10px 12px;
        margin: 2px 0px;
        border-radius: 8px;
        color: {subtle};
        font-weight: 500;
    }}
    QListWidget#SidebarList::item:hover {{
        background-color: {surface_alt};
        color: {text};
    }}
    QListWidget#SidebarList::item:selected {{
        background-color: {accent_soft};
        color: {accent};
        font-weight: 700;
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
        border: 1px solid {border};
        border-radius: 7px;
        padding: 6px 14px;
        min-height: 20px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {surface_alt};
        border-color: {accent};
    }}
    QPushButton:disabled {{
        opacity: 0.45;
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
        color: {subtle};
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
        border: 1px solid {border};
        border-radius: 14px;
        padding: 4px 12px;
        font-size: 12px;
    }}
    QPushButton#PillButton:hover {{
        background-color: {accent_soft};
        border-color: {accent};
        color: {accent};
    }}
    QPushButton#PillButton[active="true"] {{
        background-color: {accent};
        border-color: {accent};
        color: #ffffff;
        font-weight: 600;
    }}
    QListWidget#SidebarList::item:disabled {{
        color: {border};
    }}
    QLineEdit, QComboBox, QSpinBox {{
        background-color: {surface};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 5px 8px;
        min-height: 20px;
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border-color: {accent};
    }}
    QTableView, QTreeWidget, QTableWidget, QPlainTextEdit {{
        background-color: {surface};
        alternate-background-color: {surface_alt};
        border: 1px solid {border};
        border-radius: 8px;
        gridline-color: {border};
    }}
    QHeaderView::section, QTableCornerButton::section {{
        background-color: {surface_alt};
        color: {subtle};
        border: none;
        border-bottom: 1px solid {border};
        padding: 6px 8px;
        font-weight: 600;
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
        padding: 6px 14px;
        margin-right: 3px;
        font-weight: 500;
    }}
    QTabBar::tab:selected {{
        background-color: {surface};
        color: {accent};
        font-weight: 700;
    }}
    QProgressBar {{
        background-color: {surface_alt};
        border: 1px solid {border};
        border-radius: 7px;
        text-align: center;
        min-height: 18px;
        font-weight: 600;
    }}
    QProgressBar::chunk {{
        background-color: {accent};
        border-radius: 6px;
    }}
    """


def apply_reclaim_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet(is_dark_mode(app)))
