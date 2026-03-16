"""
ui.py
Main PyQt6 desktop UI for Windows Update Catalog Assistant.
Displays:
  - OS summary and installed-update count
  - Results table: Title | Products | Classification | Version | Download
  - Per-row Download button with explicit confirmation dialog
  - Status bar for progress / errors
All network operations run in background QThread workers
to keep the UI responsive.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import List, Optional

from PyQt6.QtCore import (
    QAbstractTableModel, QModelIndex, QSortFilterProxyModel,
    Qt, QThread, pyqtSignal, QObject
)
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QDialogButtonBox,
    QFileDialog, QHeaderView, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QProgressBar, QPushButton, QSizePolicy,
    QStatusBar, QTableView, QToolBar, QVBoxLayout, QHBoxLayout,
    QWidget, QFrame
)

from winupdate.catalog_client import CatalogUpdate, search_updates, resolve_download_urls
from winupdate.download_manager import download_file, install_update
from winupdate.system_info import OSInfo, get_installed_kb_set, get_installed_updates, get_os_info

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Column definitions
# ---------------------------------------------------------------------------
_COLUMNS = ["Title", "Products", "Classification", "Version", "Size", "Last Updated", "Download"]
_COL_TITLE = 0
_COL_PRODUCTS = 1
_COL_CLASSIFICATION = 2
_COL_VERSION = 3
_COL_SIZE = 4
_COL_DATE = 5
_COL_DOWNLOAD = 6


# ---------------------------------------------------------------------------
# Table model
# ---------------------------------------------------------------------------

class UpdateTableModel(QAbstractTableModel):
    def __init__(self, updates: List[CatalogUpdate] | None = None):
        super().__init__()
        self._updates: List[CatalogUpdate] = updates or []

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._updates)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_COLUMNS)

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _COLUMNS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        update = self._updates[row]

        if role == Qt.ItemDataRole.DisplayRole:
            if col == _COL_TITLE:
                prefix = "[Installed] " if update.already_installed else ""
                return prefix + update.title
            if col == _COL_PRODUCTS:      return update.products
            if col == _COL_CLASSIFICATION: return update.classification
            if col == _COL_VERSION:        return update.version
            if col == _COL_SIZE:           return update.size
            if col == _COL_DATE:           return update.last_updated
            if col == _COL_DOWNLOAD:       return None   # handled by delegate/button

        if role == Qt.ItemDataRole.ForegroundRole:
            if update.already_installed:
                return QColor("#888888")

        if role == Qt.ItemDataRole.ToolTipRole:
            if col == _COL_TITLE:
                kbs = ", ".join(update.kb_ids) or "—"
                return f"KB IDs: {kbs}\nUpdate ID: {update.update_id}"

        if role == Qt.ItemDataRole.UserRole:
            return update   # raw object for button delegates

        return None

    def set_updates(self, updates: List[CatalogUpdate]):
        self.beginResetModel()
        self._updates = updates
        self.endResetModel()

    def get_update(self, row: int) -> Optional[CatalogUpdate]:
        if 0 <= row < len(self._updates):
            return self._updates[row]
        return None


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------

class SystemInfoWorker(QObject):
    finished = pyqtSignal(object, list, int)   # OSInfo, installed list, kb count
    error    = pyqtSignal(str)

    def run(self):
        try:
            os_info = get_os_info()
            installed = get_installed_updates()
            kb_set = {u.kb_id.upper() for u in installed}
            self.finished.emit(os_info, installed, len(kb_set))
        except Exception as exc:
            self.error.emit(str(exc))


class CatalogSearchWorker(QObject):
    progress = pyqtSignal(int)              # page number fetched
    finished = pyqtSignal(list)             # List[CatalogUpdate]
    error    = pyqtSignal(str)

    def __init__(self, query: str, installed_kb_set: set):
        super().__init__()
        self.query = query
        self.installed_kb_set = installed_kb_set

    def run(self):
        def _cb(page, _):
            self.progress.emit(page)

        try:
            updates = search_updates(
                self.query,
                installed_kb_set=self.installed_kb_set,
                progress_callback=_cb,
            )
            self.finished.emit(updates)
        except Exception as exc:
            self.error.emit(str(exc))


class DownloadWorker(QObject):
    progress = pyqtSignal(int, int)         # bytes_done, total
    finished = pyqtSignal(str)              # path to downloaded file
    error    = pyqtSignal(str)

    def __init__(self, url: str, dest_dir: str):
        super().__init__()
        self.url = url
        self.dest_dir = dest_dir

    def run(self):
        try:
            path = download_file(self.url, self.dest_dir,
                                 progress_callback=lambda d, t: self.progress.emit(d, t))
            self.finished.emit(str(path))
        except Exception as exc:
            self.error.emit(str(exc))


# ---------------------------------------------------------------------------
# Download confirmation dialog
# ---------------------------------------------------------------------------

class DownloadConfirmDialog(QDialog):
    def __init__(self, update: CatalogUpdate, urls: List[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Confirm Download")
        self.setMinimumWidth(520)
        self.selected_url: Optional[str] = None

        layout = QVBoxLayout(self)

        layout.addWidget(_bold_label("Update Details"))
        layout.addWidget(QLabel(f"<b>Title:</b> {_escape(update.title)}"))
        layout.addWidget(QLabel(f"<b>KB IDs:</b> {', '.join(update.kb_ids) or '—'}"))
        layout.addWidget(QLabel(f"<b>Classification:</b> {_escape(update.classification)}"))
        layout.addWidget(QLabel(f"<b>Size:</b> {_escape(update.size)}"))

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(sep)

        if len(urls) == 1:
            self.selected_url = urls[0]
            layout.addWidget(QLabel(f"<b>Download URL:</b> {_escape(urls[0])}"))
        else:
            layout.addWidget(_bold_label("Select download file:"))
            self._url_buttons: List[QPushButton] = []
            for url in urls:
                btn = QPushButton(Path(url.split("?")[0]).name or url)
                btn.setCheckable(True)
                btn.setStyleSheet("text-align:left;")
                btn.clicked.connect(lambda checked, u=url: self._select_url(u))
                self._url_buttons.append(btn)
                layout.addWidget(btn)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(sep2)

        layout.addWidget(QLabel(
            "<i>The file will be downloaded to the folder you choose next. "
            "Nothing will be installed automatically.</i>"
        ))

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("Download")
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

    def _select_url(self, url: str):
        self.selected_url = url

    def _on_accept(self):
        if self.selected_url:
            self.accept()
        else:
            QMessageBox.warning(self, "No File Selected", "Please select a file to download.")


# ---------------------------------------------------------------------------
# Install confirmation dialog
# ---------------------------------------------------------------------------

class InstallConfirmDialog(QDialog):
    def __init__(self, file_path: str, kb_id: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Confirm Installation")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.addWidget(_bold_label("Install Windows Update?"))
        layout.addWidget(QLabel(f"<b>File:</b> {_escape(file_path)}"))
        layout.addWidget(QLabel(f"<b>KB:</b> {_escape(kb_id or 'Unknown')}"))
        layout.addWidget(QLabel(
            "<b style='color:darkorange;'>This will install the update on this machine.<br>"
            "A system restart may be required afterwards.</b>"
        ))
        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("Yes, Install Now")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)


# ---------------------------------------------------------------------------
# Download progress dialog
# ---------------------------------------------------------------------------

class DownloadProgressDialog(QDialog):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Downloading Update")
        self.setMinimumWidth(420)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowCloseButtonHint)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Downloading: <b>{_escape(title)}</b>"))
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        layout.addWidget(self._progress)
        self._label = QLabel("Starting…")
        layout.addWidget(self._label)
        self._cancel_btn = QPushButton("Cancel")
        layout.addWidget(self._cancel_btn)
        self.cancelled = False
        self._cancel_btn.clicked.connect(self._on_cancel)

    def _on_cancel(self):
        self.cancelled = True
        self.reject()

    def update_progress(self, done: int, total: int):
        if total > 0:
            self._progress.setValue(int(done * 100 / total))
            self._label.setText(f"{done // 1024:,} KB / {total // 1024:,} KB")
        else:
            self._progress.setRange(0, 0)   # indeterminate
            self._label.setText(f"{done // 1024:,} KB downloaded")


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Windows Update Catalog Assistant")
        self.setMinimumSize(1100, 640)

        self._os_info: Optional[OSInfo] = None
        self._installed_kb_set: set = set()
        self._updates: List[CatalogUpdate] = []

        self._thread: Optional[QThread] = None
        self._worker = None

        self._build_ui()
        self._load_system_info()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setSpacing(8)
        root.setContentsMargins(12, 12, 12, 12)

        # ---- Header ----
        header_frame = QFrame()
        header_frame.setStyleSheet("QFrame { background:#0067b8; border-radius:6px; }")
        header_layout = QHBoxLayout(header_frame)
        header_layout.setContentsMargins(16, 10, 16, 10)

        app_title = QLabel("Windows Update Catalog Assistant")
        font = QFont()
        font.setPointSize(14)
        font.setBold(True)
        app_title.setFont(font)
        app_title.setStyleSheet("color:white;")
        header_layout.addWidget(app_title)
        header_layout.addStretch()

        self._os_label = QLabel("Detecting OS…")
        self._os_label.setStyleSheet("color:white;")
        header_layout.addWidget(self._os_label)

        root.addWidget(header_frame)

        # ---- Installed updates summary ----
        info_row = QHBoxLayout()
        self._installed_label = QLabel("Installed updates: detecting…")
        info_row.addWidget(self._installed_label)
        info_row.addStretch()
        self._refresh_btn = QPushButton("Refresh System Info")
        self._refresh_btn.clicked.connect(self._load_system_info)
        info_row.addWidget(self._refresh_btn)
        root.addLayout(info_row)

        # ---- Search bar ----
        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Catalog Search:"))
        self._search_box = QLineEdit()
        self._search_box.setPlaceholderText("e.g.  Windows 11 23H2  (auto-filled from OS)")
        self._search_box.returnPressed.connect(self._run_search)
        search_row.addWidget(self._search_box)
        self._search_btn = QPushButton("Search Catalog")
        self._search_btn.clicked.connect(self._run_search)
        self._search_btn.setEnabled(False)
        search_row.addWidget(self._search_btn)
        root.addLayout(search_row)

        # ---- Filter bar ----
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Filter:"))
        self._filter_box = QLineEdit()
        self._filter_box.setPlaceholderText("Type to filter visible results…")
        self._filter_box.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self._filter_box)
        root.addLayout(filter_row)

        # ---- Results table ----
        self._model = UpdateTableModel()
        self._proxy = QSortFilterProxyModel()
        self._proxy.setSourceModel(self._model)
        self._proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._proxy.setFilterKeyColumn(-1)   # search all columns

        self._table = QTableView()
        self._table.setModel(self._proxy)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSortingEnabled(True)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self._table.horizontalHeader().setStretchLastSection(False)
        self._table.verticalHeader().setVisible(False)
        self._table.setAlternatingRowColors(True)
        self._table.setWordWrap(False)

        # Column widths
        self._table.setColumnWidth(_COL_TITLE, 340)
        self._table.setColumnWidth(_COL_PRODUCTS, 180)
        self._table.setColumnWidth(_COL_CLASSIFICATION, 130)
        self._table.setColumnWidth(_COL_VERSION, 90)
        self._table.setColumnWidth(_COL_SIZE, 80)
        self._table.setColumnWidth(_COL_DATE, 100)
        self._table.setColumnWidth(_COL_DOWNLOAD, 100)

        root.addWidget(self._table)

        # Download button column via in-table button rendering
        self._table.setItemDelegateForColumn(_COL_DOWNLOAD, _DownloadButtonDelegate(self._table, self._on_download_clicked))

        # ---- Status bar ----
        self._status = QStatusBar()
        self.setStatusBar(self._status)
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 0)
        self._progress_bar.setVisible(False)
        self._progress_bar.setMaximumWidth(200)
        self._status.addPermanentWidget(self._progress_bar)
        self._status.showMessage("Ready")

    # ------------------------------------------------------------------
    # System info loading
    # ------------------------------------------------------------------

    def _load_system_info(self):
        self._set_busy(True, "Gathering system information…")
        self._refresh_btn.setEnabled(False)

        self._thread = QThread()
        self._worker = SystemInfoWorker()
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._on_system_info_ready)
        self._worker.error.connect(self._on_system_info_error)
        self._worker.finished.connect(self._thread.quit)
        self._worker.error.connect(self._thread.quit)
        self._thread.start()

    def _on_system_info_ready(self, os_info: OSInfo, installed, kb_count: int):
        self._os_info = os_info
        self._installed_kb_set = {u.kb_id.upper() for u in installed}
        self._os_label.setText(os_info.friendly_name)
        self._installed_label.setText(f"Installed Windows updates: {kb_count}")
        self._search_box.setText(os_info.search_term)
        self._search_btn.setEnabled(True)
        self._refresh_btn.setEnabled(True)
        self._set_busy(False)
        self._status.showMessage(f"OS detected: {os_info.friendly_name}  |  {kb_count} updates installed")

    def _on_system_info_error(self, msg: str):
        self._os_label.setText("OS detection failed")
        self._installed_label.setText("Installed updates: unavailable")
        self._search_btn.setEnabled(True)
        self._refresh_btn.setEnabled(True)
        self._set_busy(False)
        self._status.showMessage(f"System info error: {msg}")

    # ------------------------------------------------------------------
    # Catalog search
    # ------------------------------------------------------------------

    def _run_search(self):
        query = self._search_box.text().strip()
        if not query:
            QMessageBox.warning(self, "Search", "Please enter a search term.")
            return

        self._set_busy(True, f"Searching catalog for: {query}…")
        self._search_btn.setEnabled(False)

        self._thread = QThread()
        self._worker = CatalogSearchWorker(query, self._installed_kb_set)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_search_progress)
        self._worker.finished.connect(self._on_search_finished)
        self._worker.error.connect(self._on_search_error)
        self._worker.finished.connect(self._thread.quit)
        self._worker.error.connect(self._thread.quit)
        self._thread.start()

    def _on_search_progress(self, page: int):
        self._status.showMessage(f"Fetching results — page {page}…")

    def _on_search_finished(self, updates: List[CatalogUpdate]):
        self._updates = updates
        self._model.set_updates(updates)
        self._filter_box.clear()
        self._set_busy(False)
        self._search_btn.setEnabled(True)
        count = len(updates)
        installed_count = sum(1 for u in updates if u.already_installed)
        self._status.showMessage(
            f"{count} update(s) found  |  {installed_count} already installed on this machine"
        )

    def _on_search_error(self, msg: str):
        self._set_busy(False)
        self._search_btn.setEnabled(True)
        QMessageBox.critical(self, "Catalog Search Error",
                             f"Could not retrieve updates:\n\n{msg}")
        self._status.showMessage("Search failed — see error dialog")

    # ------------------------------------------------------------------
    # Filter
    # ------------------------------------------------------------------

    def _apply_filter(self, text: str):
        self._proxy.setFilterFixedString(text)

    # ------------------------------------------------------------------
    # Download flow  (explicit confirmation required)
    # ------------------------------------------------------------------

    def _on_download_clicked(self, proxy_row: int):
        source_row = self._proxy.mapToSource(self._proxy.index(proxy_row, 0)).row()
        update = self._model.get_update(source_row)
        if not update:
            return

        # Step 1: resolve download URLs (network call, quick)
        self._status.showMessage(f"Resolving download links for: {update.title}…")
        QApplication.processEvents()

        try:
            urls = resolve_download_urls(update)
            update.direct_urls = urls
        except Exception as exc:
            QMessageBox.critical(self, "Download Error",
                                 f"Could not resolve download links:\n\n{exc}\n\n"
                                 "Try opening the catalog page manually.")
            self._status.showMessage("Failed to resolve download links")
            return

        if not urls:
            QMessageBox.warning(self, "No Download Links",
                                "No direct download links were found for this update.\n"
                                "You can search for it manually at catalog.update.microsoft.com")
            return

        # Step 2: explicit confirmation dialog
        confirm = DownloadConfirmDialog(update, urls, parent=self)
        if confirm.exec() != QDialog.DialogCode.Accepted or not confirm.selected_url:
            self._status.showMessage("Download cancelled by user")
            return

        selected_url = confirm.selected_url

        # Step 3: choose destination folder
        dest_dir = QFileDialog.getExistingDirectory(
            self, "Select Download Destination",
            str(Path.home() / "Downloads")
        )
        if not dest_dir:
            self._status.showMessage("Download cancelled — no folder selected")
            return

        # Step 4: download with progress
        progress_dialog = DownloadProgressDialog(update.title, parent=self)
        dl_thread = QThread()
        dl_worker = DownloadWorker(selected_url, dest_dir)
        dl_worker.moveToThread(dl_thread)
        dl_thread.started.connect(dl_worker.run)

        downloaded_path: list = []   # mutable container for closure

        def _on_dl_progress(done: int, total: int):
            progress_dialog.update_progress(done, total)
            QApplication.processEvents()

        def _on_dl_finished(path: str):
            downloaded_path.append(path)
            progress_dialog.accept()

        def _on_dl_error(msg: str):
            progress_dialog.reject()
            QMessageBox.critical(self, "Download Failed", msg)
            self._status.showMessage("Download failed")

        dl_worker.progress.connect(_on_dl_progress)
        dl_worker.finished.connect(_on_dl_finished)
        dl_worker.error.connect(_on_dl_error)
        dl_worker.finished.connect(dl_thread.quit)
        dl_worker.error.connect(dl_thread.quit)
        dl_thread.start()
        progress_dialog.exec()

        if not downloaded_path:
            return   # cancelled or failed

        final_path = downloaded_path[0]
        self._status.showMessage(f"Downloaded: {final_path}")

        # Step 5: offer to install (only for .msu files; separate explicit confirmation)
        if final_path.lower().endswith(".msu"):
            reply = QMessageBox.question(
                self, "Install Update?",
                f"Download complete.\n\nFile saved to:\n{final_path}\n\n"
                "Would you like to install this update now?\n"
                "(You will be asked to confirm again before installation starts.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._install_update(final_path, update)
        else:
            QMessageBox.information(
                self, "Download Complete",
                f"File saved to:\n{final_path}\n\n"
                "To install, run the file manually."
            )

    def _install_update(self, file_path: str, update: CatalogUpdate):
        """Second confirmation gate before installation."""
        kb_id = update.kb_ids[0] if update.kb_ids else ""
        install_dialog = InstallConfirmDialog(file_path, kb_id, parent=self)
        if install_dialog.exec() != QDialog.DialogCode.Accepted:
            self._status.showMessage("Installation cancelled by user")
            return

        self._status.showMessage(f"Installing {kb_id}…")
        QApplication.processEvents()
        try:
            install_update(Path(file_path), kb_id)
            QMessageBox.information(self, "Installation Complete",
                                    f"{kb_id or 'Update'} installed successfully.")
            self._status.showMessage("Installation complete")
        except RuntimeError as exc:
            msg = str(exc)
            if "restart" in msg.lower():
                QMessageBox.warning(self, "Restart Required", msg)
            else:
                QMessageBox.critical(self, "Installation Error", msg)
            self._status.showMessage("Installation finished with a note — see dialog")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _set_busy(self, busy: bool, message: str = ""):
        self._progress_bar.setVisible(busy)
        if message:
            self._status.showMessage(message)


# ---------------------------------------------------------------------------
# Download button delegate
# ---------------------------------------------------------------------------

from PyQt6.QtWidgets import QStyledItemDelegate, QStyleOptionButton, QStyle
from PyQt6.QtCore import QRect, QPoint
from PyQt6.QtGui import QPainter


class _DownloadButtonDelegate(QStyledItemDelegate):
    def __init__(self, parent, on_click):
        super().__init__(parent)
        self._on_click = on_click

    def paint(self, painter: QPainter, option, index: QModelIndex):
        # Draw a "Download" button in the cell
        btn_option = QStyleOptionButton()
        btn_option.rect = option.rect.adjusted(4, 4, -4, -4)
        btn_option.text = "Download"
        btn_option.state = QStyle.StateFlag.State_Enabled
        QApplication.style().drawControl(
            QStyle.ControlElement.CE_PushButton, btn_option, painter
        )

    def editorEvent(self, event, model, option, index):
        from PyQt6.QtCore import QEvent
        from PyQt6.QtGui import QMouseEvent
        if (event.type() == QEvent.Type.MouseButtonRelease
                and isinstance(event, QMouseEvent)
                and option.rect.contains(event.pos())):
            self._on_click(index.row())
            return True
        return False

    def sizeHint(self, option, index):
        from PyQt6.QtCore import QSize
        return QSize(100, 32)


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def _bold_label(text: str) -> QLabel:
    lbl = QLabel(text)
    font = lbl.font()
    font.setBold(True)
    lbl.setFont(font)
    return lbl


def _escape(text: str) -> str:
    """Minimal HTML escape for display in QLabel rich text."""
    return (text
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))
