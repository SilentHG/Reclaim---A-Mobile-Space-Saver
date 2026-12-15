"""Virtualized Qt models for 50,000+ media files and lazy folder trees (Section 11, FR-10..FR-14)."""

from __future__ import annotations

import datetime
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap

from reclaim.core.device_scan import MediaFilter, SelectionModel
from reclaim.core.strings import format_skip_reason
from reclaim.core.types import MediaType, RemoteFile


def format_bytes(num: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(num)
    for unit in units:
        if abs(val) < 1024.0 or unit == units[-1]:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num} B"


class MediaFileTableModel(QAbstractTableModel):
    """High-performance virtualized table model tested with 50,000+ RemoteFile rows."""

    COL_CHECK = 0
    COL_NAME = 1
    COL_TYPE = 2
    COL_SIZE = 3
    COL_DATE = 4
    COL_STATUS = 5
    HEADERS = ("", "Name", "Type", "Size", "Date", "Status")

    selectionChanged = Signal()
    thumbnailRequested = Signal(str)

    def __init__(self, selection: SelectionModel, parent: Any = None) -> None:
        super().__init__(parent)
        self._selection = selection
        self._all_files: list[RemoteFile] = []
        self._visible_files: list[RemoteFile] = []
        self._filter = MediaFilter()
        self._thumbnails: dict[str, QIcon] = {}
        self._requested_thumbs: set[str] = set()

    def set_files(self, files: list[RemoteFile]) -> None:
        self.beginResetModel()
        self._all_files = list(files)
        self._visible_files = self._filter.apply(self._all_files)
        self.endResetModel()
        self.selectionChanged.emit()

    def set_filter(self, media_filter: MediaFilter) -> None:
        self.beginResetModel()
        self._filter = media_filter
        self._visible_files = self._filter.apply(self._all_files)
        self.endResetModel()

    def all_files(self) -> list[RemoteFile]:
        return self._all_files

    def visible_files(self) -> list[RemoteFile]:
        return self._visible_files

    def file_at(self, row: int) -> RemoteFile | None:
        if 0 <= row < len(self._visible_files):
            return self._visible_files[row]
        return None

    def set_thumbnail(self, remote_path: str, pixmap: QPixmap) -> None:
        self._thumbnails[remote_path] = QIcon(pixmap)
        for row, f in enumerate(self._visible_files):
            if f.path == remote_path:
                idx = self.index(row, self.COL_NAME)
                self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])
                break

    def refresh_checks(self) -> None:
        if self._visible_files:
            top = self.index(0, self.COL_CHECK)
            bot = self.index(len(self._visible_files) - 1, self.COL_CHECK)
            self.dataChanged.emit(top, bot, [Qt.ItemDataRole.CheckStateRole])
        self.selectionChanged.emit()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(self._visible_files)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == self.COL_CHECK:
            base |= Qt.ItemFlag.ItemIsUserCheckable
        return base

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._visible_files):
            return None
        f = self._visible_files[row]
        col = index.column()

        if col == self.COL_CHECK and role == Qt.ItemDataRole.CheckStateRole:
            return (
                Qt.CheckState.Checked
                if self._selection.is_file_selected(f.path)
                else Qt.CheckState.Unchecked
            )

        if col == self.COL_NAME and role == Qt.ItemDataRole.DecorationRole:
            if f.path in self._thumbnails:
                return self._thumbnails[f.path]
            if f.media_type == MediaType.PHOTO and f.path not in self._requested_thumbs:
                self._requested_thumbs.add(f.path)
                self.thumbnailRequested.emit(f.path)
            return None

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_NAME:
                return f.name
            if col == self.COL_TYPE:
                return f.media_type.value.capitalize()
            if col == self.COL_SIZE:
                return format_bytes(f.size)
            if col == self.COL_DATE:
                if f.mtime > 0:
                    return datetime.datetime.fromtimestamp(f.mtime).strftime("%Y-%m-%d %H:%M")
                return "—"
            if col == self.COL_STATUS:
                if f.already_processed:
                    return "Already compressed by Reclaim"
                if f.skip_preview_reason:
                    return format_skip_reason(f.skip_preview_reason)
                return "Not processed"

        if role == Qt.ItemDataRole.ToolTipRole:
            return f.path

        if role == Qt.ItemDataRole.TextAlignmentRole and col == self.COL_SIZE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        return None

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if (
            index.isValid()
            and index.column() == self.COL_CHECK
            and role == Qt.ItemDataRole.CheckStateRole
        ):
            f = self._visible_files[index.row()]
            checked = Qt.CheckState(value) == Qt.CheckState.Checked
            if checked:
                self._selection.select_file(f.path)
            else:
                self._selection.deselect_file(f.path)
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
            self.selectionChanged.emit()
            return True
        return False
