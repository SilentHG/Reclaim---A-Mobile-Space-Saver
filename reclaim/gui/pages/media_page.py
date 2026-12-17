"""Step 2: Choose media page — clean browsing, explicit selection, WhatsApp quick picks, 50k+ virtualized list."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableView,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from reclaim.core.device_scan import MediaFilter, SelectionModel
from reclaim.core.profiles import CompressionProfile, SavingsEstimator
from reclaim.core.types import CheckState, FolderEntry, MediaType, RemoteFile
from reclaim.gui.models import MediaFileTableModel, format_bytes


def _check_to_qt(state: CheckState) -> Qt.CheckState:
    if state == CheckState.ALL:
        return Qt.CheckState.Checked
    if state == CheckState.PARTIAL:
        return Qt.CheckState.PartiallyChecked
    return Qt.CheckState.Unchecked


class MediaPage(QWidget):
    expandFolderRequested = Signal(str)
    loadFolderFilesRequested = Signal(str)
    thumbnailRequested = Signal(str, int)  # (remote_path, size)
    continueRequested = Signal()
    backRequested = Signal()

    def __init__(self, selection: SelectionModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.selection = selection
        self._profile = CompressionProfile()
        self._tree_items: dict[str, QTreeWidgetItem] = {}
        self._shortcut_buttons: dict[str, QPushButton] = {}
        self._loaded_subfolders: set[str] = set()
        self._files_by_path: dict[str, RemoteFile] = {}
        self._current_folder: str = ""
        self._last_checked_tree_path: str | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title_box.addWidget(QLabel("<h2>2. Choose photos and videos</h2>"))
        sub = QLabel("Click any shortcut or folder to browse its files. Tick checkboxes for the folders or individual files you want to shrink.")
        sub.setObjectName("SubtleLabel")
        sub.setWordWrap(True)
        title_box.addWidget(sub)
        header.addLayout(title_box, 1)
        self.lbl_loading = QLabel("")
        self.lbl_loading.setObjectName("SubtleLabel")
        header.addWidget(self.lbl_loading)
        root.addLayout(header)

        # Quick-pick shortcuts bar (browses folder cleanly WITHOUT auto-selecting all files!)
        shortcuts_frame = QFrame()
        shortcuts_frame.setObjectName("SoftBar")
        self.shortcuts_bar = QHBoxLayout(shortcuts_frame)
        self.shortcuts_bar.setContentsMargins(10, 6, 10, 6)
        self.shortcuts_bar.setSpacing(6)
        lbl_qp = QLabel("<b>Shortcuts:</b>")
        self.shortcuts_bar.addWidget(lbl_qp)
        self.shortcuts_bar.addStretch(1)
        root.addWidget(shortcuts_frame)

        # Main splitter: Left folder tree | Right virtualized file table + filters
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(6)

        # Left pane: lazy-loaded folder tree with explicit (non-auto-fighting) checkboxes
        left_w = QWidget()
        left_lay = QVBoxLayout(left_w)
        left_lay.setContentsMargins(0, 0, 4, 0)
        left_lay.setSpacing(4)
        left_lay.addWidget(QLabel("<b>Folders on phone</b>"))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(18)
        self.tree.itemExpanded.connect(self._on_tree_expanded)
        self.tree.itemClicked.connect(self._on_tree_clicked)
        self.tree.itemChanged.connect(self._on_tree_item_changed)
        left_lay.addWidget(self.tree, 1)
        splitter.addWidget(left_w)

        # Right pane: filters + clear selection action bar + virtualized QTableView
        right_w = QWidget()
        right_lay = QVBoxLayout(right_w)
        right_lay.setContentsMargins(4, 0, 0, 0)
        right_lay.setSpacing(8)

        # Search & filter row
        fbar = QHBoxLayout()
        fbar.setSpacing(6)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search filenames in this folder...")
        self.search_edit.textChanged.connect(self._apply_filters)
        fbar.addWidget(self.search_edit, 2)

        self.type_combo = QComboBox()
        self.type_combo.addItem("All media", None)
        self.type_combo.addItem("Photos only", MediaType.PHOTO)
        self.type_combo.addItem("Videos only", MediaType.VIDEO)
        self.type_combo.currentIndexChanged.connect(self._apply_filters)
        fbar.addWidget(self.type_combo)

        self.sort_combo = QComboBox()
        self.sort_combo.addItem("Largest first", "largest")
        self.sort_combo.addItem("Newest first", "newest")
        self.sort_combo.addItem("Oldest first", "oldest")
        self.sort_combo.addItem("Name A–Z", "name")
        self.sort_combo.currentIndexChanged.connect(self._apply_filters)
        fbar.addWidget(self.sort_combo)

        self.chk_unprocessed = QCheckBox("Hide already compressed")
        self.chk_unprocessed.toggled.connect(self._apply_filters)
        fbar.addWidget(self.chk_unprocessed)
        right_lay.addLayout(fbar)

        # Explicit selection helper bar (so users never wonder why files are/aren't checked!)
        sel_bar = QHBoxLayout()
        sel_bar.setSpacing(6)
        self.lbl_folder_info = QLabel("Click a shortcut or folder on the left to view files.")
        self.lbl_folder_info.setObjectName("SubtleLabel")
        sel_bar.addWidget(self.lbl_folder_info, 1)

        btn_sel_vis = QPushButton("Select all shown")
        btn_sel_vis.clicked.connect(self._select_all_visible)
        sel_bar.addWidget(btn_sel_vis)

        btn_desel_vis = QPushButton("Unselect shown")
        btn_desel_vis.clicked.connect(self._deselect_all_visible)
        sel_bar.addWidget(btn_desel_vis)

        btn_clear_all = QPushButton("Clear all")
        btn_clear_all.clicked.connect(self._clear_all_selections)
        sel_bar.addWidget(btn_clear_all)

        self.btn_bulk = QPushButton("More...")
        bulk_menu = QMenu(self)
        bulk_menu.addAction("Select all videos shown", self._bulk_select_videos)
        bulk_menu.addAction("Select files larger than N MB...", self._bulk_select_larger)
        bulk_menu.addAction("Invert selection shown", self._bulk_invert)
        self.btn_bulk.setMenu(bulk_menu)
        sel_bar.addWidget(self.btn_bulk)
        right_lay.addLayout(sel_bar)

        # Advanced size-range filter bar
        self.adv_filter_bar = QWidget()
        adv_lay = QHBoxLayout(self.adv_filter_bar)
        adv_lay.setContentsMargins(0, 0, 0, 0)
        adv_lay.addWidget(QLabel("Min size (MB):"))
        self.spin_min_mb = QSpinBox()
        self.spin_min_mb.setRange(0, 100000)
        self.spin_min_mb.valueChanged.connect(self._apply_filters)
        adv_lay.addWidget(self.spin_min_mb)
        adv_lay.addWidget(QLabel("Max size (MB, 0=any):"))
        self.spin_max_mb = QSpinBox()
        self.spin_max_mb.setRange(0, 100000)
        self.spin_max_mb.valueChanged.connect(self._apply_filters)
        adv_lay.addWidget(self.spin_max_mb)
        adv_lay.addStretch(1)
        self.adv_filter_bar.setVisible(False)
        right_lay.addWidget(self.adv_filter_bar)

        # Virtualized table view (handles 50,000+ rows smoothly)
        self.table_model = MediaFileTableModel(self.selection, self)
        self.table_model.selectionChanged.connect(self._update_summary_and_tree)
        self.table_model.thumbnailRequested.connect(self._on_thumb_requested)

        self.table = QTableView()
        self.table.setModel(self.table_model)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        self.table.setColumnWidth(0, 38)
        self.table.setColumnWidth(1, 320)
        self.table.setColumnWidth(2, 74)
        self.table.setColumnWidth(3, 96)
        self.table.setColumnWidth(4, 134)
        self.table.setColumnWidth(5, 220)
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        self.table.installEventFilter(self)
        right_lay.addWidget(self.table, 1)

        splitter.addWidget(right_w)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([230, 700])
        root.addWidget(splitter, 1)

        # Running summary bar (FR-15)
        summary_frame = QFrame()
        summary_frame.setObjectName("CardFrame")
        sum_lay = QHBoxLayout(summary_frame)
        sum_lay.setContentsMargins(14, 10, 14, 10)
        self.lbl_summary = QLabel("No files selected yet — browse a folder and tick the files or folders you want to shrink.")
        self.lbl_summary.setWordWrap(True)
        sum_lay.addWidget(self.lbl_summary, 1)

        btn_back = QPushButton("<- Back")
        btn_back.clicked.connect(self.backRequested.emit)
        sum_lay.addWidget(btn_back)

        self.btn_next = QPushButton("Next: Quality ->")
        self.btn_next.setObjectName("PrimaryButton")
        self.btn_next.setEnabled(False)
        self.btn_next.clicked.connect(self.continueRequested.emit)
        sum_lay.addWidget(self.btn_next)
        root.addWidget(summary_frame)

    def set_advanced_mode(self, enabled: bool) -> None:
        self.adv_filter_bar.setVisible(enabled)

    def set_profile(self, profile: CompressionProfile) -> None:
        self._profile = profile
        self._update_summary_and_tree()

    def set_storage_roots_and_shortcuts(
        self, roots: list[str], shortcuts: list[FolderEntry]
    ) -> None:
        # Clear previous shortcuts
        self._shortcut_buttons.clear()
        while self.shortcuts_bar.count() > 2:
            item = self.shortcuts_bar.takeAt(1)
            if item.widget():
                item.widget().deleteLater()
        for sc in shortcuts:
            btn = QPushButton(sc.shortcut_label)
            btn.setObjectName("PillButton")
            btn.setProperty("active", False)
            btn.setToolTip(f"Open {sc.path}")
            btn.clicked.connect(lambda _=False, p=sc.path: self._open_shortcut(p))
            self._shortcut_buttons[sc.path] = btn
            self.shortcuts_bar.insertWidget(self.shortcuts_bar.count() - 1, btn)

        self.tree.blockSignals(True)
        self.tree.clear()
        self._tree_items.clear()
        self._loaded_subfolders.clear()
        for r in roots:
            label = "Internal storage" if r in ("/sdcard", "/storage/emulated/0") else f"SD card ({r.rsplit('/', 1)[-1]})"
            item = QTreeWidgetItem([label])
            item.setData(0, Qt.ItemDataRole.UserRole, r)
            # Explicit checkbox without ItemIsAutoTristate so Qt never fights SelectionModel!
            item.setFlags(
                (item.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsAutoTristate
            )
            item.setCheckState(0, _check_to_qt(self.selection.folder_check_state(r)))
            placeholder = QTreeWidgetItem(["Loading..."])
            placeholder.setData(0, Qt.ItemDataRole.UserRole, "__placeholder__")
            item.addChild(placeholder)
            self.tree.addTopLevelItem(item)
            self._tree_items[r] = item
        self.tree.blockSignals(False)

    def populate_subfolders(self, parent_path: str, subs: list[FolderEntry]) -> None:
        parent_item = self._tree_items.get(parent_path)
        if not parent_item:
            return
        self._loaded_subfolders.add(parent_path)
        self.tree.blockSignals(True)
        parent_item.takeChildren()
        for sub in subs:
            child = QTreeWidgetItem([sub.name])
            child.setData(0, Qt.ItemDataRole.UserRole, sub.path)
            child.setFlags(
                (child.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsAutoTristate
            )
            child.setCheckState(0, _check_to_qt(self.selection.folder_check_state(sub.path)))
            ph = QTreeWidgetItem(["Loading..."])
            ph.setData(0, Qt.ItemDataRole.UserRole, "__placeholder__")
            child.addChild(ph)
            parent_item.addChild(child)
            self._tree_items[sub.path] = child
        self.tree.blockSignals(False)

    def set_folder_files(self, folder_path: str, files: list[RemoteFile]) -> None:
        self._current_folder = folder_path
        self._highlight_active_shortcut(folder_path)
        for f in files:
            self._files_by_path[f.path] = f
        self.table_model.set_files(files)
        self.lbl_loading.setText("")
        self._update_summary_and_tree()

    def _highlight_active_shortcut(self, folder_path: str) -> None:
        for path, btn in self._shortcut_buttons.items():
            is_act = path == folder_path
            if btn.property("active") != is_act:
                btn.setProperty("active", is_act)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

    def set_loading(self, text: str) -> None:
        self.lbl_loading.setText(text)
        if text:
            self.lbl_folder_info.setText(text)

    def _open_shortcut(self, path: str) -> None:
        """Browse a quick-pick folder WITHOUT blindly checking all files inside it."""
        self._highlight_active_shortcut(path)
        self.loadFolderFilesRequested.emit(path)

    def _on_tree_expanded(self, item: QTreeWidgetItem) -> None:
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path and path != "__placeholder__" and path not in self._loaded_subfolders:
            self.expandFolderRequested.emit(str(path))

    def _on_tree_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if not path or path == "__placeholder__":
            return
        # Avoid double-loading when clicking the checkbox already triggered itemChanged
        if self._last_checked_tree_path == str(path):
            self._last_checked_tree_path = None
            return
        if str(path) != self._current_folder:
            self.loadFolderFilesRequested.emit(str(path))

    def _on_tree_item_changed(self, item: QTreeWidgetItem, _col: int) -> None:
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if not path or path == "__placeholder__":
            return
        p_str = str(path)
        self._last_checked_tree_path = p_str
        state = item.checkState(0)
        if state == Qt.CheckState.Checked:
            self.selection.select_folder(p_str)
            if p_str != self._current_folder:
                self.loadFolderFilesRequested.emit(p_str)
        elif state == Qt.CheckState.Unchecked:
            self.selection.deselect_folder(p_str)
        self.table_model.refresh_checks()

    def _on_table_double_clicked(self, index) -> None:
        if not index.isValid():
            return
        f = self.table_model.file_at(index.row())
        if f is None:
            return
        if self.selection.is_file_selected(f.path):
            self.selection.deselect_file(f.path)
        else:
            self.selection.select_file(f.path)
        self.table_model.refresh_checks()

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        if watched is self.table and event.type() == QEvent.Type.KeyPress:
            key_ev = event
            if isinstance(key_ev, QKeyEvent) and key_ev.key() == Qt.Key.Key_Space:
                rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
                if rows:
                    files = [f for r in rows if (f := self.table_model.file_at(r)) is not None]
                    any_unchecked = any(not self.selection.is_file_selected(f.path) for f in files)
                    for f in files:
                        if any_unchecked:
                            self.selection.select_file(f.path)
                        else:
                            self.selection.deselect_file(f.path)
                    self.table_model.refresh_checks()
                    return True
        return super().eventFilter(watched, event)

    def _apply_filters(self) -> None:
        min_mb = self.spin_min_mb.value()
        max_mb = self.spin_max_mb.value()
        raw_type = self.type_combo.currentData()
        mtype = MediaType(raw_type) if raw_type else None
        mf = MediaFilter(
            media_type=mtype,
            min_size_bytes=min_mb * 1024 * 1024 if min_mb > 0 else None,
            max_size_bytes=max_mb * 1024 * 1024 if max_mb > 0 else None,
            name_query=self.search_edit.text().strip(),
            only_unprocessed=self.chk_unprocessed.isChecked(),
            sort_by=str(self.sort_combo.currentData() or "largest"),
        )
        self.table_model.set_filter(mf)
        self._update_summary_and_tree()

    def _select_all_visible(self) -> None:
        for f in self.table_model.visible_files():
            self.selection.select_file(f.path)
        self.table_model.refresh_checks()

    def _deselect_all_visible(self) -> None:
        for f in self.table_model.visible_files():
            self.selection.deselect_file(f.path)
        self.table_model.refresh_checks()

    def _clear_all_selections(self) -> None:
        self.selection.included_folders.clear()
        self.selection.excluded_folders.clear()
        self.selection.included_files.clear()
        self.selection.excluded_files.clear()
        self.table_model.refresh_checks()

    def _bulk_select_videos(self) -> None:
        self.selection.select_all_videos(self.table_model.visible_files())
        self.table_model.refresh_checks()

    def _bulk_select_larger(self) -> None:
        mb, ok = QInputDialog.getInt(self, "Select large files", "Select files larger than (MB):", 25, 1, 50000)
        if ok:
            self.selection.select_larger_than(self.table_model.visible_files(), mb * 1024 * 1024)
            self.table_model.refresh_checks()

    def _bulk_invert(self) -> None:
        self.selection.invert_selection(self.table_model.visible_files())
        self.table_model.refresh_checks()

    def _on_thumb_requested(self, remote_path: str) -> None:
        f = self._files_by_path.get(remote_path)
        if f is not None:
            self.thumbnailRequested.emit(remote_path, f.size)

    def _active_media_type(self) -> MediaType | None:
        raw_type = self.type_combo.currentData()
        return MediaType(raw_type) if raw_type else None

    def selected_files(self) -> list[RemoteFile]:
        sel = self.selection.selected_files(self._files_by_path.values())
        mtype = self._active_media_type()
        if mtype is not None:
            sel = [f for f in sel if f.media_type == mtype]
        if self.chk_unprocessed.isChecked():
            sel = [f for f in sel if not f.already_processed]
        return sel

    def current_highlighted_file(self) -> RemoteFile | None:
        idx = self.table.currentIndex()
        if idx.isValid():
            return self.table_model.file_at(idx.row())
        sel = self.selected_files()
        return sel[0] if sel else None

    def _update_summary_and_tree(self) -> None:
        vis = self.table_model.visible_files()
        vis_sel = sum(1 for f in vis if self.selection.is_file_selected(f.path))
        if self._current_folder:
            self.lbl_folder_info.setText(
                f"Folder: <b>{self._current_folder}</b> · Showing {len(vis):,} files ({vis_sel:,} selected here)"
            )

        selected = self.selected_files()
        est = SavingsEstimator.from_profile(self._profile).estimate_files(selected)
        if selected:
            mins = max(1, int(round(est.estimated_seconds / 60.0)))
            n_photos = sum(1 for f in selected if f.media_type == MediaType.PHOTO)
            n_videos = sum(1 for f in selected if f.media_type == MediaType.VIDEO)
            parts: list[str] = []
            if n_photos:
                parts.append(f"{n_photos:,} photo{'s' if n_photos != 1 else ''}")
            if n_videos:
                parts.append(f"{n_videos:,} video{'s' if n_videos != 1 else ''}")
            breakdown = ", ".join(parts) if parts else f"{len(selected):,} files"
            self.lbl_summary.setText(
                f"<b>{breakdown} selected</b> ({format_bytes(est.total_input_bytes)}) · "
                f"Estimated space freed (estimate): <b>{format_bytes(est.estimated_saved_low_bytes)} – "
                f"{format_bytes(est.estimated_saved_high_bytes)}</b> · Est. time: ~{mins} min"
            )
            self.btn_next.setEnabled(True)
        else:
            self.lbl_summary.setText(
                "No files selected yet — browse a folder and tick checkboxes (or click 'Select all shown')."
            )
            self.btn_next.setEnabled(False)

        # Sync tri-state badges in tree cleanly without firing itemChanged
        mtype = self._active_media_type()
        all_known = [
            f
            for f in self._files_by_path.values()
            if (mtype is None or f.media_type == mtype)
            and (not self.chk_unprocessed.isChecked() or not f.already_processed)
        ]
        self.tree.blockSignals(True)
        for path, item in self._tree_items.items():
            st = self.selection.folder_check_state(path, all_known)
            item.setCheckState(0, _check_to_qt(st))
        self.tree.blockSignals(False)
