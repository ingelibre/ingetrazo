# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Searchable community extension catalog and installer."""
from __future__ import annotations

import hashlib
import logging
import re
import sys
import time
from pathlib import Path

from PySide6.QtCore import (QEvent, QObject, QPoint, QRunnable, Qt,
                            QStandardPaths,
                            QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QInputDialog,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpacerItem,
    QSizePolicy,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.desktop_open import open_url
from core.extensions import builtin_plugin_version, is_newer_version
from core.i18n import current_language, tr
from core.extension_manager import (
    Extension,
    ExtensionManagerError,
    MAX_DOWNLOAD_BYTES,
    bundled_extensions,
    choose_entries,
    compatible_with_current,
    display_name,
    display_summary,
    extension_startup_state,
    hand_installed_ident,
    hand_installed_plugins,
    install_extension,
    installed_info,
    is_current,
    is_downgrade,
    is_extension_enabled,
    is_reviewed,
    installation_conflict,
    load_extension_sources,
    load_cached_catalog,
    normalize_extension_source,
    refresh_catalog,
    remove_hand_installed,
    replace_hand_installed,
    restart_required,
    retired_extensions,
    set_extension_enabled,
    save_extension_sources,
    tested_version_is_old,
    uninstall_extension,
)
from views.tray import FlowLayout

log = logging.getLogger("ingetrazo.extensions")
_SCREENSHOT_BASE = (
    "https://raw.githubusercontent.com/ingelibre/"
    "ingetrazo-extensions/main/screenshots/")
#: The same files through the website (Cloudflare-cached), as its own
#: extensions page shows them: the second try when GitHub fails.
_SCREENSHOT_MIRROR = "https://ingetrazo.com/extensiones-img/"
#: The catalog's small copies (512 × 320, 10–40 KB) of the screenshots,
#: what a card shows: the full screenshot, up to 600 KB, was fetched to
#: be shown at 256 × 160 (#1296). Same two sources.
_THUMB_BASE = (
    "https://raw.githubusercontent.com/ingelibre/"
    "ingetrazo-extensions/main/thumbs/")
_THUMB_MIRROR = "https://ingetrazo.com/extensiones-img/thumbs/"
#: Where the downloaded small copies are kept, beside the screenshots.
_THUMB_CACHE_DIR = "catalog-thumbs"
#: A screenshot that failed is asked for again on its own — before, it
#: stayed «Preview unavailable» until the list was scrolled (caza 2).
_SCREENSHOT_RETRIES = 3
_SCREENSHOT_RETRY_MS = 2000
_MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
_IMAGE_SIZE = (256, 160)  # 16:10
#: The screenshots already scaled for a card, kept while IngeTrazo runs, by
#: source file, its mtime and size. The manager is built anew each time it
#: opens, and each opening decoded the full screenshots again (some over
#: 3000 px wide): the cards came up «Preview unavailable» and filled in a
#: moment later (Marco, 18-10). Images, not pixmaps: they outlive dialogs.
_SCALED_SHOTS: dict[tuple, QImage] = {}
#: Between openings and runs, the scaled card image lives on disk beside
#: the screenshots: a few KB read at once instead of the full picture.
_THUMBS_DIR = "thumbs"
#: The rest of the screenshots already on disk are scaled in the
#: background a few at a time, once the visible ones are in, so scrolling
#: and the next opening find them ready.
_PREFETCH_DELAY_MS = 150
_PREFETCH_BATCH = 4
#: Once the visible cards are in, the images not yet on disk are fetched
#: in the background, this many at a time, so scrolling finds them ready.
_PREFETCH_DOWNLOADS = 3
_ROW_MAX_HEIGHT = 300
_ROW_MAX_WIDTH = 660
_RENDER_BATCH_SIZE = 3
_RENDER_BATCH_INTERVAL_MS = 1
_CARD_OVERSCAN_ROWS = 1
#: The width a column of cards asks for: two at the usual size, three on a
#: maximised Full HD window, more on a wider one — no empty band at the
#: right (Marco, 09-10).
_COLUMN_WIDTH = 560
#: Windows shows a new window, white, through its opening animation and
#: until the first paint — ~0.4 s for this dialog on Marco's machine
#: (#555, his recording of 12-10). It opens transparent and appears once
#: painted, dark and complete.
_HIDE_UNTIL_PAINTED = sys.platform == "win32"

#: Everything a card wears, set ONCE on each page's card area (below the
#: page's own «background: palette(window)», which would win from above). Each card used to set
#: about a dozen style sheets of its own, and on Windows every
#: setStyleSheet builds and applies a style: 24 ms per card, over a second
#: with the app frozen before the manager could appear (#555, Marco's
#: measurement of 12-10). Each rule names the card, so it wins over the
#: card's own QLabel rule exactly as the widget's own sheet did.
_ROW = "QWidget#extensionRow"
_CARD_RULES = {
    "": "background: palette(base); border: 1px solid palette(midlight);",
    " QLabel": "background: transparent; border: none; "
               "color: palette(text);",
    " QLabel#extImage": "background: palette(alternate-base); "
                        "color: palette(text); border: none;",
    " QWidget#extImageDetails": "background: transparent;",
    " QLabel#extByline": "color: palette(text); font-size: 13px;",
    " QPushButton#extRepository":
        "color: palette(link); background: palette(base); "
        "border: 1px solid palette(midlight); border-radius: 4px; "
        "padding: 3px 7px; font-size: 11px;",
    " QPushButton#extRepository:hover":
        "color: palette(link); background: palette(alternate-base); "
        "border-color: palette(mid);",
    " QPushButton#extSourceButton":
        "color: palette(text); background: palette(base); "
        "border: 1px solid palette(midlight); border-radius: 4px; "
        "padding: 3px 7px; font-size: 11px;",
    " QPushButton#extSourceButton:hover":
        "color: palette(text); background: palette(alternate-base); "
        "border-color: palette(mid);",
    " QLabel#extChip": "color: palette(link); "
                       "background: palette(alternate-base); "
                       "border-radius: 8px; padding: 2px 6px; "
                       "font-size: 10px;",
    " QLabel#extLicense": "color: palette(text); font-weight: bold; "
                          "font-size: 13px;",
    " QLabel#extVersions": "color: palette(text); font-size: 10px; "
                           "font-weight: bold;",
    " QLabel#extBadge": "color: palette(link); "
                        "border: 1px solid palette(link); "
                        "border-radius: 3px; padding: 2px 5px; "
                        "font-size: 9px; font-weight: bold;",
    " QLabel#extTitle": "font-weight: bold; font-size: 15px; "
                        "color: palette(text); background: transparent;",
    " QLabel#extCommunity": "color: palette(link); font-size: 11px;",
    " QLabel#extRestart": "color: palette(link); font-weight: bold; "
                          "font-size: 11px;",
    " QLabel#extWarning": "color: palette(link);",
    " QLabel#extError": "color: palette(bright-text); font-weight: bold;",
    " QLabel#extHandTitle": "font-weight: bold; font-size: 15px;",
    " QLabel#extHandWhere": "color: palette(mid); font-size: 11px;",
}
_CARD_STYLE = "".join(f"{_ROW}{selector} {{ {rule} }}"
                      for selector, rule in _CARD_RULES.items())

#: The catalog's fixed tags (tools/catalog.py TAGS), named as the web page
#: names them; an unknown tag falls back to its own words.
_TAG_LABELS = {
    "architecture": "Architecture", "bim": "BIM", "structures": "Structures",
    "terrain": "Terrain", "drawing": "Drawing", "analysis": "Analysis",
    "import-export": "Import/export", "rendering": "Rendering",
    "fabrication": "Fabrication", "productivity": "Productivity",
    "education": "Education", "gaming": "Gaming", "physics": "Physics",
    "other": "Other",
}


def _screenshot_key(source: Path) -> tuple | None:
    try:
        stat = source.stat()
    except OSError:
        return None
    return (str(source), stat.st_mtime_ns, stat.st_size)


def _tag_label(tag: str) -> str:
    return tr(_TAG_LABELS.get(tag, tag.replace("-", " ").title()))


def _source_title(extension: Extension) -> str:
    """The source of an entry as a card names it: the project for a catalog
    kept on GitHub, where every address starts with the same host."""
    if extension.source is None:
        return tr("IngeTrazo catalog")
    prefix = "https://raw.githubusercontent.com/"
    parts = extension.source.removeprefix(prefix).split("/")
    if extension.source.startswith(prefix) and len(parts) > 2:
        return "/".join(parts[:2])
    return extension.source_name or extension.source


class _CatalogWorker(QObject):
    completed = Signal(object, object)

    def __init__(self, sources: list[dict[str, str]]) -> None:
        super().__init__()
        self.sources = sources

    def refresh(self) -> None:
        try:
            snapshot = (refresh_catalog(self.sources) if self.sources
                        else refresh_catalog())
            self.completed.emit(snapshot, None)
        except (ExtensionManagerError, OSError) as exc:
            self.completed.emit(None, exc)
        except Exception as exc:
            log.exception("unexpected error refreshing extension catalog")
            self.completed.emit(None, exc)


class _CatalogTask(QRunnable):
    def __init__(self, sources: list[dict[str, str]] | None = None) -> None:
        super().__init__()
        self.signals = _CatalogWorker(sources or [])

    def run(self) -> None:
        self.signals.refresh()


class ExtensionManagerDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Manage extensions") + " — IngeTrazo")
        self.resize(1400, 860)
        self.setMinimumSize(1000, 650)
        self.setStyleSheet(
            "QDialog { background: palette(window); color: palette(window-text); }"
            "QScrollArea { background: palette(window); border: none; }"
            "QScrollArea > QWidget > QWidget { "
            "background: palette(window); }")
        self._extensions: list[Extension] = []
        self._reviewed: dict[str, dict] = {}
        self._custom_sources = load_extension_sources()
        #: Source picked on a card, until that extension is installed.
        self._chosen_sources: dict[str, str | None] = {}
        self._catalog_snapshot = None
        self._catalog_worker = None
        startup_state = getattr(parent, "_extension_startup_state", None)
        self._startup_state = (startup_state if startup_state is not None
                               else extension_startup_state())
        self._restart_candidates = set(self._startup_state)
        self._restart_requested = False
        self._requested_images: set[str] = set()
        self._image_failures: dict[str, int] = {}
        #: When a failed picture may be asked for again in the background.
        self._retry_at: dict[str, float] = {}
        # Screenshots already decoded and scaled, by extension id: a card
        # built again (a filter, an install) is born with its image instead
        # of «Preview unavailable» and then the picture (#555).
        self._screenshots: dict[str, QPixmap] = {}
        self._unreadable_shots: set[str] = set()
        # Which cards are on screen is asked once the layout has placed
        # them; asked right after building, every card still sat at the
        # top-left and all the screenshots were decoded at once (#555).
        self._images_timer = QTimer(self)
        self._images_timer.setSingleShot(True)
        self._images_timer.setInterval(0)
        self._images_timer.timeout.connect(self._load_visible_images)
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.setInterval(_PREFETCH_DELAY_MS)
        self._prefetch_timer.timeout.connect(self._prefetch_screenshots)
        self._initial_load_timer = QTimer(self)
        self._initial_load_timer.setSingleShot(True)
        self._initial_load_timer.setInterval(100)
        self._initial_load_timer.timeout.connect(self._load)
        self._waiting_first_paint = _HIDE_UNTIL_PAINTED
        if self._waiting_first_paint:
            self.setWindowOpacity(0.0)
        self._network = QNetworkAccessManager(self)
        self._pending_install: tuple[Extension, bool] | None = None
        self._active_install_reply = None
        self._install_cancelled = False
        self._install_download_error: str | None = None
        self._retry_install_request: tuple[Extension, bool] | None = None
        self._pages: dict[str, dict] = {}

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        heading = QLabel(tr("Extensions"))
        heading.setStyleSheet("font-size: 24px; font-weight: bold")
        header.addWidget(heading)
        header.addStretch(1)
        self._catalog_info = QLabel(tr("Loading extension catalog…"))
        self._catalog_info.setStyleSheet(
            "color: palette(text); font-size: 11px")
        header.addWidget(self._catalog_info)
        self._restart_button = QPushButton(tr("Restart to apply changes"))
        self._restart_button.clicked.connect(self._request_restart)
        self._restart_button.setVisible(False)
        header.addWidget(self._restart_button)
        self._sources_button = QPushButton(tr("Sources…"))
        self._sources_button.clicked.connect(self._manage_sources)
        header.addWidget(self._sources_button)
        self._refresh = QPushButton(tr("Refresh"))
        self._refresh.clicked.connect(self._load)
        header.addWidget(self._refresh)
        layout.addLayout(header)

        self._install_status = QLabel()
        self._install_status.setWordWrap(False)
        self._install_status.setSizePolicy(QSizePolicy.Ignored,
                                           QSizePolicy.Fixed)
        self._install_progress = QProgressBar()
        self._install_progress.setFixedWidth(110)
        self._install_progress.setTextVisible(True)
        self._install_cancel = QPushButton(tr("Cancel download"))
        self._install_cancel.clicked.connect(self._cancel_install_download)
        self._install_retry = QPushButton(tr("Retry"))
        self._install_retry.clicked.connect(self._retry_install)
        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(0, 0, 0, 0)
        progress_row.setSpacing(6)
        progress_row.addWidget(self._install_status, 1)
        progress_row.addWidget(self._install_progress)
        progress_row.addWidget(self._install_cancel)
        progress_row.addWidget(self._install_retry)
        self._install_progress_widget = QWidget()
        self._install_progress_widget.setLayout(progress_row)
        self._install_progress_widget.hide()

        intro = QLabel(tr(
            "Tools the community adds to IngeTrazo. All are free software "
            "with published code; install only the ones you need."))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_page("browse"), tr("Browse"))
        self._tabs.addTab(self._build_page("installed"), tr("Installed"))
        self._tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self._tabs, 1)

        footer = QHBoxLayout()
        warning = QLabel(tr(
            "Extensions are Python code. Only install extensions you trust."))
        warning.setWordWrap(False)
        warning.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        warning.setToolTip(warning.text())
        footer.addWidget(warning, 1)
        footer.addWidget(self._install_progress_widget, 2)
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)

    def _build_page(self, key: str) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 8, 0, 0)

        search = QLineEdit()
        search.setPlaceholderText(tr("Search extensions…"))
        search.setStyleSheet(
            "QLineEdit { background: palette(base); color: palette(text); "
            "border: 1px solid palette(midlight); border-radius: 5px; "
            "padding: 7px 9px; }"
            "QLineEdit:focus { border-color: palette(link); }")
        search_timer = QTimer(page)
        search_timer.setSingleShot(True)
        search_timer.setInterval(180)
        search_timer.timeout.connect(lambda page_key=key:
                                     self._render_page(page_key))
        search.textChanged.connect(lambda _text, timer=search_timer:
                                   timer.start())

        filters = QHBoxLayout()
        filters.setContentsMargins(0, 0, 10, 0)
        filters.addWidget(search, 1)
        reviewed = QCheckBox(tr("Reviewed only"))
        if key != "browse":
            # Hide only. setVisible(True) on a widget with no parent yet
            # makes it a window of its own and shows it (#555).
            reviewed.hide()
        reviewed.toggled.connect(
            lambda _checked, page_key=key: self._render_page(page_key))
        filters.addWidget(reviewed)
        sort = QComboBox()
        sort.addItem(tr("Catalog order"), "catalog")
        sort.addItem(tr("Recently updated"), "recent")
        sort.addItem(tr("Name A–Z"), "name")
        sort.addItem(tr("Reviewed first"), "reviewed")
        sort.addItem(tr("Installed first"), "installed")
        sort.addItem(tr("Updates available"), "updates")
        sort.setStyleSheet(
            "QComboBox { color: palette(text); background: palette(base); "
            "border: 1px solid palette(midlight); border-radius: 5px; "
            "padding: 5px 8px; }"
            "QComboBox:hover { color: palette(text); "
            "background: palette(base); }"
            "QComboBox QAbstractItemView { color: palette(text); "
            "background: palette(base); "
            "selection-color: palette(highlighted-text); "
            "selection-background-color: palette(highlight); }"
            "QComboBox QAbstractItemView::item:hover { "
            "color: palette(text); background: palette(alternate-base); }")
        sort.currentIndexChanged.connect(
            lambda _index, page_key=key: self._render_page(page_key))
        filters.addWidget(sort)
        page_layout.addLayout(filters)

        tags_scroll = QScrollArea()
        tags_scroll.setFrameShape(QFrame.NoFrame)
        tags_scroll.setWidgetResizable(True)
        tags_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        tags_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        tags_scroll.setFixedHeight(42)
        tags_scroll.setStyleSheet(
            "QScrollArea { background: palette(window); }")
        tags_content = QWidget()
        tags_content.setMinimumHeight(38)
        tags_content.setStyleSheet("background: palette(window);")
        tags_layout = QHBoxLayout(tags_content)
        tags_layout.setContentsMargins(1, 2, 1, 2)
        tags_layout.setSpacing(8)
        tags_layout.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        tags_group = QButtonGroup(page)
        tags_group.setExclusive(True)
        tags_scroll.setWidget(tags_content)
        page.setStyleSheet("background: palette(window);")
        page_layout.addWidget(tags_scroll)

        divider = QFrame()
        divider.setFrameShape(QFrame.HLine)
        divider.setFrameShadow(QFrame.Plain)
        divider.setStyleSheet("color: palette(midlight);")
        page_layout.addWidget(divider)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.verticalScrollBar().valueChanged.connect(
            lambda _value, page_key=key:
            self._schedule_visible_cards(page_key))
        cards = QWidget()
        cards.setStyleSheet(_CARD_STYLE)
        grid = QGridLayout(cards)
        grid.setContentsMargins(2, 2, 2, 12)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(18)
        grid.setAlignment(Qt.AlignTop)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        scroll.setWidget(cards)
        scroll.viewport().installEventFilter(self)   # columns follow width
        page_layout.addWidget(scroll, 1)
        render_timer = QTimer(page)
        render_timer.setSingleShot(True)
        render_timer.timeout.connect(lambda page_key=key:
                                     self._render_batch(page_key))

        self._pages[key] = {
            "search": search,
            "search_timer": search_timer,
            "filters": filters,
            "tags_scroll": tags_scroll,
            "tags_layout": tags_layout,
            "tags_group": tags_group,
            "tag": "",
            "reviewed": reviewed,
            "sort": sort,
            "divider": divider,
            "scroll": scroll,
            "cards": cards,
            "grid": grid,
            "image_labels": {},
            "rows": {},
            "hand_rows": {},
            "retired_rows": {},
            "render_timer": render_timer,
            "render_items": [],
            "render_index": 0,
            "pending_indices": [],
            "failed_indices": set(),
            "items_ready": False,
            "shown": 0,
            "total": 0,
            "dirty": True,
        }
        return page

    def _load(self) -> None:
        # A load asked for now stands for the one showEvent scheduled.
        self._initial_load_timer.stop()
        if self._catalog_worker is not None:
            return
        cached = load_cached_catalog()
        if cached is not None and self._catalog_snapshot is None:
            self._apply_catalog(cached)
        elif cached is None and not self._extensions:
            self._catalog_info.setText(tr("Loading extension catalog…"))
        self._catalog_info.setToolTip("")
        self._refresh.setEnabled(False)
        self._sources_button.setEnabled(False)
        worker = _CatalogTask(list(self._custom_sources))
        worker.signals.completed.connect(
            self._catalog_loaded, Qt.QueuedConnection)
        self._catalog_worker = worker
        QThreadPool.globalInstance().start(worker)

    def _manage_sources(self) -> None:
        source_dialog = QDialog(self)
        source_dialog.setWindowTitle(tr("Extension sources"))
        source_dialog.setMinimumWidth(640)
        layout = QVBoxLayout(source_dialog)
        entries = QListWidget()
        sources = [dict(source) for source in self._custom_sources]

        def append_source(source: dict[str, str]) -> None:
            if source in sources:
                QMessageBox.information(
                    source_dialog, tr("Extension sources"),
                    tr("That source has already been added."))
                return
            sources.append(source)
            kind = (tr("Catalog") if source["kind"] == "catalog"
                    else tr("Local folder"))
            item = QListWidgetItem(f"{kind} — {source['location']}")
            item.setData(Qt.UserRole, source)
            entries.addItem(item)

        for source in sources:
            kind = (tr("Catalog") if source["kind"] == "catalog"
                    else tr("Local folder"))
            item = QListWidgetItem(f"{kind} — {source['location']}")
            item.setData(Qt.UserRole, source)
            entries.addItem(item)
        layout.addWidget(entries)
        actions = QHBoxLayout()
        add_catalog = QPushButton(tr("Add catalog URL"))
        add_folder = QPushButton(tr("Add local folder"))
        remove = QPushButton(tr("Remove selected"))
        actions.addWidget(add_catalog)
        actions.addWidget(add_folder)
        actions.addWidget(remove)
        actions.addStretch(1)
        done = QPushButton(tr("Done"))
        actions.addWidget(done)
        layout.addLayout(actions)

        def add_catalog_source() -> None:
            url, accepted = QInputDialog.getText(
                source_dialog, tr("Add catalog URL"),
                tr("HTTPS URL to the catalog.json file:"))
            if not accepted:
                return
            try:
                append_source(normalize_extension_source("catalog", url))
            except ExtensionManagerError as exc:
                QMessageBox.warning(source_dialog, tr("Extension sources"),
                                    str(exc))

        def add_folder_source() -> None:
            folder = QFileDialog.getExistingDirectory(
                source_dialog, tr("Choose extension source folder"))
            if not folder:
                return
            try:
                append_source(normalize_extension_source("folder", folder))
            except ExtensionManagerError as exc:
                QMessageBox.warning(source_dialog, tr("Extension sources"),
                                    str(exc))

        def remove_source() -> None:
            row = entries.currentRow()
            if row < 0:
                return
            entries.takeItem(row)
            sources.pop(row)

        add_catalog.clicked.connect(add_catalog_source)
        add_folder.clicked.connect(add_folder_source)
        remove.clicked.connect(remove_source)
        done.clicked.connect(source_dialog.accept)
        source_dialog.exec()
        if sources != self._custom_sources:
            self._custom_sources = sources
            save_extension_sources(sources)
            self._load()

    def _apply_catalog(self, snapshot) -> None:
        previous = self._catalog_snapshot
        self._catalog_snapshot = snapshot
        if (previous is not None
                and snapshot.extensions == previous.extensions
                and snapshot.reviewed == previous.reviewed
                and snapshot.alternatives == previous.alternatives):
            self._show_count(self._active_page_key())
            return

        previous_extensions = self._extensions
        previous_reviewed = self._reviewed
        extensions = self._with_bundled(
            choose_entries(snapshot, self._chosen_sources))
        previous_by_id = {extension.id: extension
                          for extension in previous_extensions}
        current_by_id = {extension.id: extension for extension in extensions}
        changed_ids = {
            ident for ident in previous_by_id.keys() | current_by_id.keys()
            if previous_by_id.get(ident) != current_by_id.get(ident)
        }
        for ident in previous_by_id.keys() & current_by_id.keys():
            if (is_reviewed(previous_by_id[ident], previous_reviewed)
                    != is_reviewed(current_by_id[ident], snapshot.reviewed)):
                changed_ids.add(ident)
        # A card also names the other sources that list its extension.
        if previous is not None:
            before, after = previous.alternatives, snapshot.alternatives
            changed_ids |= {e.id for e in before if e not in after}
            changed_ids |= {e.id for e in after if e not in before}
        old_tags = {tag for extension in previous_extensions
                    for tag in extension.tags}
        new_tags = {tag for extension in extensions for tag in extension.tags}
        catalog_changed = (extensions != previous_extensions
                           or bool(changed_ids))
        self._extensions = extensions
        self._reviewed = snapshot.reviewed
        has_update_dates = any(
            extension.updated_at for extension in self._extensions)
        for key in self._pages:
            recent_index = self._pages[key]["sort"].findData("recent")
            if recent_index >= 0:
                recent_item = self._pages[key]["sort"].model().item(
                    recent_index)
                recent_item.setEnabled(has_update_dates)
            else:
                recent_item = None
            if recent_item is not None and not recent_item.isEnabled():
                self._pages[key]["sort"].setItemData(
                    recent_index,
                    tr("The catalog does not include per-extension update "
                       "dates."),
                    Qt.ToolTipRole)
            if catalog_changed:
                for ident in changed_ids:
                    self._discard_cached_rows(key, ident)
                if (old_tags != new_tags
                        or not self._pages[key]["tags_group"].buttons()):
                    self._populate_tags(key)
                self._pages[key]["dirty"] = True
        key = self._active_page_key()
        if self._pages[key]["dirty"]:
            self._render_page(key)
        else:
            self._show_count(key)

    def _catalog_loaded(self, snapshot, error) -> None:
        self._catalog_worker = None
        self._refresh.setEnabled(True)
        self._sources_button.setEnabled(True)
        if snapshot is not None:
            self._catalog_info.setToolTip("\n".join(snapshot.source_errors))
            self._apply_catalog(snapshot)
        elif self._catalog_snapshot is None:
            self._catalog_info.setToolTip(str(error))
            # Offline with no cached catalog: what ships with IngeTrazo
            # still installs from here.
            self._extensions = self._with_bundled([])
            for key in self._pages:
                self._populate_tags(key)
                self._pages[key]["dirty"] = True
            self._render_page(self._active_page_key())
            self._catalog_info.setText(
                tr("Could not load extensions: {error}", error=str(error)))
        else:
            self._catalog_info.setText(tr(
                "Could not refresh catalog. Showing the last cached catalog "
                "from {date}. {error}",
                date=self._catalog_snapshot.fetched_at, error=str(error)))

    @staticmethod
    def _with_bundled(catalog: list) -> list:
        """The catalog plus the extensions shipped with IngeTrazo that
        it does not list (Windowizer); a catalog entry wins over a bundled
        one with the same id (Levels, Polygon properties)."""
        known = {e.id for e in catalog}
        return list(catalog) + [b for b in bundled_extensions()
                                if b.id not in known]

    def _active_page_key(self) -> str:
        return "browse" if self._tabs.currentIndex() == 0 else "installed"

    def _active_page(self) -> dict:
        return self._pages[self._active_page_key()]

    def _populate_tags(self, key: str) -> None:
        page = self._pages[key]
        layout = page["tags_layout"]
        group = page["tags_group"]
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                group.removeButton(widget)
                widget.deleteLater()
        tags = sorted({tag for extension in self._extensions
                       for tag in extension.tags})
        self._add_tag_button(key, tr("All"), "")
        for tag in tags:
            self._add_tag_button(key, _tag_label(tag), tag)
        tags_content = page["tags_scroll"].widget()
        tags_content.adjustSize()
        tags_content.setFixedWidth(max(
            page["tags_scroll"].viewport().width(),
            tags_content.layout().sizeHint().width()))
        if page["tag"] and page["tag"] not in tags:
            page["tag"] = ""
        for button in group.buttons():
            if button.property("tag") == page["tag"]:
                button.setChecked(True)

    def _add_tag_button(self, key: str, label: str, tag: str) -> None:
        page = self._pages[key]
        button = QToolButton()
        button.setText(label)
        button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        button.setCheckable(True)
        button.setProperty("tag", tag)
        button.setStyleSheet(
            "QToolButton { color: palette(text); background: palette(base); "
            "border: 1px solid palette(midlight); border-radius: 12px; "
            "padding: 4px 10px; }"
            "QToolButton:checked { background: palette(highlight); "
            "color: palette(highlighted-text); "
            "border-color: palette(highlight); }")
        button.clicked.connect(
            lambda _checked=False, page_key=key, selected=tag:
            self._select_tag(page_key, selected))
        page["tags_group"].addButton(button)
        page["tags_layout"].addWidget(button)
        if tag == page["tag"]:
            button.setChecked(True)

    def _select_tag(self, key: str, tag: str) -> None:
        self._pages[key]["tag"] = tag
        self._render_page(key)

    def _clear_cards(self, key: str) -> None:
        page = self._pages[key]
        grid = page["grid"]
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
        for row in page["rows"].values():
            row.hide()
        for row in page["hand_rows"].values():
            row.hide()
        for row in page["retired_rows"].values():
            row.hide()

    def _discard_cached_rows(self, key: str, ident: str | None = None) -> None:
        page = self._pages[key]
        page["render_timer"].stop()
        page["render_items"] = []
        page["render_index"] = 0
        page["pending_indices"] = []
        page["items_ready"] = False
        if ident is None:
            rows = list(page["rows"].values())
            page["rows"].clear()
            page["image_labels"].clear()
        else:
            row = page["rows"].pop(ident, None)
            rows = [row] if row is not None else []
            page["image_labels"].pop(ident, None)
        if ident is None:
            hand_rows = list(page["hand_rows"].values())
            page["hand_rows"].clear()
            retired_rows = list(page["retired_rows"].values())
            page["retired_rows"].clear()
        else:
            hand_rows = []
            retired_rows = [
                row for path, row in list(page["retired_rows"].items())
                if path.name == ident
            ]
            for path in list(page["retired_rows"]):
                if path.name == ident:
                    del page["retired_rows"][path]
        page["pending_indices"] = []
        for row in rows + hand_rows + retired_rows:
            row.hide()
            row.deleteLater()

    def _filtered_extensions(self, key: str | None = None) -> list[Extension]:
        key = key or self._active_page_key()
        page = self._pages[key]
        query = page["search"].text().strip().casefold()
        installed_only = key == "installed"
        result = []
        for extension in self._extensions:
            info = installed_info(extension.id)
            if (installed_only and info is None
                    and not installation_conflict(extension.id)
                    and builtin_plugin_version(extension.id) is None):
                continue
            if page["tag"] and page["tag"] not in extension.tags:
                continue
            if page["reviewed"].isChecked() and not is_reviewed(
                    extension, self._reviewed):
                continue
            searchable = " ".join((
                extension.id, extension.author, extension.license,
                extension.version, " ".join(extension.name.values()),
                " ".join(extension.summary.values()),
                " ".join(extension.tags),
            )).casefold()
            if query and query not in searchable:
                continue
            result.append(extension)
        sort_key = page["sort"].currentData()
        if sort_key == "name":
            result.sort(key=lambda ext: display_name(
                ext, current_language()).casefold())
        elif sort_key == "reviewed":
            result.sort(key=lambda ext: (
                not is_reviewed(ext, self._reviewed),
                display_name(ext, current_language()).casefold()))
        elif sort_key == "installed":
            result.sort(key=lambda ext: (
                installed_info(ext.id) is None,
                display_name(ext, current_language()).casefold()))
        elif sort_key == "updates":
            result.sort(key=lambda ext: (
                not self._update_available(ext),
                display_name(ext, current_language()).casefold()))
        elif sort_key == "recent":
            result.sort(key=lambda ext: (
                ext.updated_at is not None, ext.updated_at or ""),
                reverse=True)
        return result

    @staticmethod
    def _update_available(extension: Extension) -> bool:
        info = installed_info(extension.id)
        return (info is not None and not is_current(extension, info)
                and not is_downgrade(extension, info))

    def _entries_of(self, ident: str) -> list[Extension]:
        """Every entry of ``ident``, the default one first."""
        snapshot = self._catalog_snapshot
        if snapshot is None:
            return []
        return [e for e in (*snapshot.extensions, *snapshot.alternatives)
                if e.id == ident]

    def _choose_source(self, extension: Extension) -> None:
        if self._pending_install is not None:
            return
        self._chosen_sources[extension.id] = extension.source
        self._reselect(extension.id)

    def _reselect(self, ident: str) -> None:
        """Show again the entry that now stands for ``ident``: another
        source was picked, or its copy was installed or removed."""
        if self._catalog_snapshot is not None and any(
                e.id == ident for e in self._catalog_snapshot.alternatives):
            self._extensions = self._with_bundled(choose_entries(
                self._catalog_snapshot, self._chosen_sources))
            for key in self._pages:
                self._populate_tags(key)
        self._invalidate_pages(ident)

    def _render_page(self, key: str, *_args) -> None:
        page = self._pages[key]
        cards = page["cards"]
        cards.setUpdatesEnabled(False)
        try:
            page["render_timer"].stop()
            page["pending_indices"] = []
            page["render_index"] = 0
            page["failed_indices"].clear()
            self._clear_cards(key)
            extensions = self._filtered_extensions(key)
            unknown = self._hand_only(key) if key == "installed" else []
            retired = self._retired(key) if key == "installed" else []
            items = ([("extension", extension) for extension in extensions]
                     + [("hand", path) for path in unknown]
                     + [("retired", path) for path in retired])
            page["render_items"] = items
            page["items_ready"] = True
            page["dirty"] = True
            page["shown"] = len(items)
            page["total"] = (
                sum(installed_info(e.id) is not None
                    or installation_conflict(e.id)
                    for e in self._extensions)
                + len(self._hand_only(key, filtered=False))
                + len(self._retired(key, filtered=False))
                if key == "installed" else len(self._extensions))
            self._install_card_placeholders(key)
        finally:
            cards.setUpdatesEnabled(True)
        self._schedule_visible_cards(key)

    def _render_batch(self, key: str) -> None:
        page = self._pages[key]
        items = page["render_items"]
        pending = page["pending_indices"]
        indices = pending[:_RENDER_BATCH_SIZE]
        del pending[:len(indices)]
        columns = self._columns(key)
        grid = page["grid"]
        for index in indices:
            if index in page["failed_indices"]:
                continue
            kind, item = items[index]
            if kind == "extension":
                row = page["rows"].get(item.id)
                if row is None:
                    row = self._card(
                        self._make_row, item, current_language(),
                        page["cards"], key)
                    if row is None:
                        page["failed_indices"].add(index)
                        continue
                    page["rows"][item.id] = row
            elif kind == "hand":
                row = page["hand_rows"].get(item)
                if row is None:
                    row = self._card(
                        self._make_hand_row, item, page["cards"])
                    if row is None:
                        page["failed_indices"].add(index)
                        continue
                    page["hand_rows"][item] = row
            else:
                row = page["retired_rows"].get(item)
                if row is None:
                    row = self._card(
                        self._make_retired_row, item, page["cards"])
                    if row is None:
                        page["failed_indices"].add(index)
                        continue
                    page["retired_rows"][item] = row
            cell = grid.itemAtPosition(index // columns, index % columns)
            if cell is not None and cell.widget() is not row:
                grid.removeItem(cell)
            if cell is None or cell.widget() is not row:
                grid.addWidget(row, index // columns, index % columns)
            row.show()
        page["columns"] = columns
        if pending:
            page["render_timer"].start(_RENDER_BATCH_INTERVAL_MS)
            return
        page["render_index"] = 0
        if page["dirty"]:
            self._finish_page_render(key, page)
        elif key == self._active_page_key():
            self._images_timer.start()

    def _install_card_placeholders(self, key: str) -> None:
        page = self._pages[key]
        grid = page["grid"]
        columns = self._columns(key)
        for column in range(max(columns, grid.columnCount())):
            grid.setColumnStretch(column, 1 if column < columns else 0)
        for index in range(len(page["render_items"])):
            grid.addItem(
                QSpacerItem(0, _ROW_MAX_HEIGHT, QSizePolicy.Minimum,
                            QSizePolicy.Fixed),
                index // columns, index % columns)
        page["columns"] = columns

    def _visible_card_indices(self, key: str) -> list[int]:
        page = self._pages[key]
        items = page["render_items"]
        if not items:
            return []
        columns = self._columns(key)
        viewport = page["scroll"].viewport()
        if viewport.height() <= 0:
            initial_rows = 2 + _CARD_OVERSCAN_ROWS
            return list(range(min(len(items), initial_rows * columns)))

        row_height = _ROW_MAX_HEIGHT + page["grid"].verticalSpacing()
        scroll_top = page["scroll"].verticalScrollBar().value()
        total_rows = (len(items) + columns - 1) // columns
        first_row = max(
            0, scroll_top // row_height - _CARD_OVERSCAN_ROWS)
        last_row = min(
            total_rows - 1,
            (scroll_top + viewport.height()) // row_height
            + _CARD_OVERSCAN_ROWS)
        start = first_row * columns
        end = min(len(items), (last_row + 1) * columns)
        return list(range(start, end))

    def _schedule_visible_cards(self, key: str) -> None:
        page = self._pages[key]
        if not page["items_ready"]:
            return
        if not page["render_items"]:
            if page["dirty"]:
                self._finish_page_render(key, page)
            if key == self._active_page_key():
                self._images_timer.start()
            return

        columns = self._columns(key)
        grid = page["grid"]
        pending = []
        for index in self._visible_card_indices(key):
            if index in page["failed_indices"]:
                continue
            cell = grid.itemAtPosition(index // columns, index % columns)
            if cell is None or cell.widget() is None:
                pending.append(index)
        page["pending_indices"] = pending
        page["render_index"] = 0
        if pending:
            page["render_timer"].start(0)
        elif page["dirty"]:
            self._finish_page_render(key, page)
        elif key == self._active_page_key():
            self._images_timer.start()

    def _finish_page_render(self, key: str, page: dict) -> None:
        page["dirty"] = False
        page["rendered"] = True
        if key == self._active_page_key():
            self._show_count(key)
            self._images_timer.start()

    @staticmethod
    def _card(build, subject, *args):
        """A card, or None and a note in the log: one extension must never
        keep the manager from showing the rest (#1152)."""
        try:
            return build(subject, *args)
        except Exception:  # noqa: BLE001
            from core.extensions import note_failure
            log.exception("could not build the card of %r", subject)
            note_failure(f"could not build the card of {subject!r}")
            return None

    def _show_count(self, key: str) -> None:
        page = self._pages[key]
        self._catalog_info.setText(
            tr("{shown} of {total} extensions",
               shown=page["shown"], total=page["total"])
            + self._catalog_status_suffix())

    def _sync_restart_button(self, ident: str | None = None) -> None:
        if ident is not None:
            self._restart_candidates.add(ident)
        self._restart_button.setVisible(any(
            restart_required(candidate, self._startup_state)
            for candidate in self._restart_candidates))

    def _request_restart(self) -> None:
        self._restart_requested = True
        self.accept()

    def _columns(self, key: str) -> int:
        """How many columns of cards fit the page's width."""
        width = self._pages[key]["scroll"].viewport().width()
        return max(1, width // _COLUMN_WIDTH)

    def eventFilter(self, obj, event) -> bool:
        # Reflow lightweight placeholders, then materialize the new viewport.
        if event.type() == QEvent.Resize:
            for key, page in getattr(self, "_pages", {}).items():
                if (obj is page["scroll"].viewport()
                        and self._columns(key) != page.get("columns")):
                    self._clear_cards(key)
                    self._install_card_placeholders(key)
                    self._schedule_visible_cards(key)
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._initial_load_timer.isActive():
            self._initial_load_timer.start()
        key = self._active_page_key()
        if self._pages[key]["render_items"]:
            self._schedule_visible_cards(key)
        self._images_timer.start()
        if self._waiting_first_paint:
            # Never left invisible, whatever happens to the first paint.
            QTimer.singleShot(600, self._reveal)

    def hideEvent(self, event) -> None:
        # A manager closed within 100 ms of opening must not start its
        # catalog refresh afterwards, hidden: in the test suite such a
        # dialog fired it inside a later test, with the real network and
        # none of that test's stubs, and held a thread of the global pool
        # the next manager's refresh then waited for (#1721).
        self._initial_load_timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._waiting_first_paint:
            # After this paint reaches the screen, not inside it.
            self._waiting_first_paint = False
            QTimer.singleShot(0, self._reveal)

    def _reveal(self) -> None:
        self.setWindowOpacity(1.0)

    def _on_tab_changed(self, _index: int) -> None:
        key = self._active_page_key()
        if self._pages[key]["dirty"]:
            self._render_page(key)
        else:
            self._show_count(key)
        self._images_timer.start()

    def _invalidate_pages(self, ident: str | None = None) -> None:
        for key, page in self._pages.items():
            self._discard_cached_rows(key, ident)
            page["dirty"] = True
        self._render_page(self._active_page_key())

    def _make_row(self, extension: Extension, language: str,
                  parent: QWidget, page_key: str) -> QWidget:
        info = installed_info(extension.id)
        managed = info is not None
        enabled = is_extension_enabled(extension.id) if managed else False
        current = managed and is_current(extension, info)
        compatible = compatible_with_current(extension)
        reviewed = is_reviewed(extension, self._reviewed)
        conflict = installation_conflict(extension.id)
        load_error = getattr(self.parent(), "_extension_load_errors", {}).get(
            extension.id)
        downgrade = managed and not current and is_downgrade(extension, info)
        update_available = managed and not current and not downgrade
        # Shipped inside IngeTrazo and loaded from there (Render Studio):
        # nothing to install unless the catalog has a newer version, which
        # then runs instead of the included one (core.extensions).
        builtin = builtin_plugin_version(extension.id)
        catalog_newer = (builtin is not None
                         and is_newer_version(extension.version, builtin))

        row = QWidget(parent)
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row.setMinimumWidth(400)
        row.setFixedHeight(_ROW_MAX_HEIGHT)
        row.setMaximumWidth(_ROW_MAX_WIDTH)
        row.setObjectName("extensionRow")
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(10, 10, 10, 8)
        row_layout.setSpacing(8)
        content = QHBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)

        image = QLabel(tr("Preview unavailable"))
        image.setAlignment(Qt.AlignCenter)
        image.setFixedSize(*_IMAGE_SIZE)
        image.setObjectName("extImage")
        self._pages[page_key]["image_labels"][extension.id] = image
        cached = self._screenshots.get(extension.id)
        if cached is None:
            cached = self._remembered_screenshot(extension)
        if cached is not None:
            image.setPixmap(cached)
            image.setText("")

        image_details = QWidget()
        image_details.setFixedWidth(_IMAGE_SIZE[0])
        image_details.setAutoFillBackground(False)
        image_details.setObjectName("extImageDetails")
        image_column = QVBoxLayout(image_details)
        image_column.setContentsMargins(0, 0, 0, 0)
        image_column.setSpacing(6)
        image_column.addWidget(image, 0, Qt.AlignTop)
        author_row = QHBoxLayout()
        author_row.setSpacing(6)
        byline = QLabel(tr("by {author}", author=extension.author))
        byline.setWordWrap(True)
        byline.setObjectName("extByline")
        author_row.addWidget(byline, 1)
        repository = QPushButton(tr("Repository ↗"))
        repository.setCursor(Qt.PointingHandCursor)
        repository.setObjectName("extRepository")
        # The catalog's check only admits https:// — enforced here too, so
        # a tampered cache cannot hand the browser a file:// or app link.
        repository.setEnabled(extension.repository.startswith("https://"))
        if extension.bundled or not extension.repository.startswith("https://"):
            # Hide only: setVisible(True) here, before the button is in the
            # card, made it a window of its own and showed it — on Windows
            # 43 little windows flashed while the manager was built, ~0.8 s
            # of the 0.9 s it took (#555, measured on Marco's machine).
            repository.hide()
        repository.clicked.connect(
            lambda _checked=False, url=extension.repository:
            open_url(url))
        author_row.addWidget(repository)
        image_column.addLayout(author_row)
        tags_row = FlowLayout(spacing=5)
        for tag in extension.tags:
            chip = QLabel(_tag_label(tag))
            chip.setObjectName("extChip")
            # One line, and a new row when it does not fit: only a tag
            # wider than the card wraps inside its chip. Word wrap on every
            # chip let Qt size each one narrow (its wrapped guess), so a
            # short tag broke in two with room to spare, and the chips
            # crowded onto one row with some fonts (macOS).
            chip.ensurePolished()           # its style sheet's padding
            chip.setWordWrap(chip.sizeHint().width() > _IMAGE_SIZE[0])
            chip.setMaximumWidth(_IMAGE_SIZE[0])
            tags_row.addWidget(chip)
        image_column.addLayout(tags_row)
        license_label = QLabel(
            tr("Included with IngeTrazo") if extension.bundled
            else tr("License: {license}", license=extension.license))
        license_label.setWordWrap(True)
        license_label.setObjectName("extLicense")
        image_column.addWidget(license_label)
        content.addWidget(image_details, 0, Qt.AlignTop)

        details = QVBoxLayout()
        details.setSpacing(5)
        version_row = QHBoxLayout()
        version_row.addStretch(1)
        versions = QLabel(
            tr("Ships with IngeTrazo {version}", version=extension.version)
            if extension.bundled else
            tr("v{version} · Tested with IngeTrazo {tested}",
               version=extension.version, tested=extension.minimum_version))
        versions.setObjectName("extVersions")
        version_row.addWidget(versions, 0, Qt.AlignTop)
        if reviewed or extension.bundled or builtin is not None:
            badge = QLabel(tr("INCLUDED")
                           if extension.bundled or builtin is not None
                           else tr("REVIEWED"))
            badge.setObjectName("extBadge")
            version_row.addWidget(badge, 0, Qt.AlignTop)
        details.addLayout(version_row)
        entries = self._entries_of(extension.id)
        if len(entries) > 1:
            details.addWidget(self._source_button(extension, entries), 0,
                              Qt.AlignLeft)
            newer = [e for e in entries
                     if is_newer_version(e.version, extension.version)]
            if newer:
                best = newer[0]
                for entry in newer[1:]:
                    if is_newer_version(entry.version, best.version):
                        best = entry
                hint = QLabel(tr("v{version} is available from {source}.",
                                 version=best.version,
                                 source=_source_title(best)))
                hint.setWordWrap(True)
                hint.setObjectName("extSource")
                details.addWidget(hint)
        elif extension.source_name:
            source_label = QLabel(
                tr("Source: {name}", name=extension.source_name))
            source_label.setObjectName("extSource")
            details.addWidget(source_label)

        title_row = QHBoxLayout()
        title = QLabel(display_name(extension, language))
        title.setWordWrap(False)
        title.setObjectName("extTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        details.addLayout(title_row)

        summary = QLabel(display_summary(extension, language))
        summary.setWordWrap(True)
        summary.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        summary.setMaximumHeight(100)
        details.addWidget(summary)
        if not reviewed and not extension.bundled:
            community = QLabel(tr(
                "Community extension — not reviewed by an IngeTrazo "
                "maintainer."))
            community.setWordWrap(True)
            community.setObjectName("extCommunity")
            details.addWidget(community)
        if restart_required(extension.id, self._startup_state):
            restart = QLabel(tr("Restart required to apply changes"))
            restart.setObjectName("extRestart")
            restart.setWordWrap(True)
            details.addWidget(restart)
        if not compatible:
            warning = QLabel(tr("Requires IngeTrazo {version} or later.",
                                version=extension.minimum_version))
            warning.setWordWrap(True)
            details.addWidget(warning)
        elif tested_version_is_old(extension):
            warning = QLabel(tr(
                "Compatibility is uncertain: this extension was tested with "
                "IngeTrazo {version}.",
                version=extension.minimum_version))
            warning.setWordWrap(True)
            warning.setObjectName("extWarning")
            details.addWidget(warning)
        if load_error:
            error_label = QLabel(tr("Failed to load at startup"))
            error_label.setObjectName("extError")
            details.addWidget(error_label)
            error_button = QPushButton(tr("View load error"))
            error_button.clicked.connect(
                lambda _checked=False, e=extension, failure=load_error:
                self._show_load_error(e, failure))
            details.addWidget(error_button)

        details.addStretch(1)
        if managed:
            if update_available:
                state = tr("Update available: v{installed} → v{available}",
                           installed=info.get("version", tr("unknown")),
                           available=extension.version)
            elif downgrade:
                state = tr("Installed v{installed}, newer than v{available} "
                           "from this source",
                           installed=info.get("version", tr("unknown")),
                           available=extension.version)
            else:
                state = tr("Up to date · v{version}",
                           version=extension.version)
            if not enabled:
                state += " · " + tr("Disabled")
            details.addWidget(QLabel(state))
            if (enabled and builtin is not None and not is_newer_version(
                    info.get("version"), builtin)):
                used = QLabel(tr(
                    "The copy included with IngeTrazo (v{version}) is the "
                    "one that runs.", version=builtin))
                used.setWordWrap(True)
                details.addWidget(used)
        elif builtin is not None and not conflict:
            details.addWidget(QLabel(tr("Included with IngeTrazo · v{version}",
                                        version=builtin)))
        elif conflict:
            hand = QLabel(tr("Installed by hand, outside the extension "
                             "manager."))
            hand.setWordWrap(True)
            details.addWidget(hand)

        actions = QHBoxLayout()
        if conflict and not managed:
            # Installed by hand before the manager existed (or copied in):
            # the catalog version replaces it, or it is set aside.
            if compatible:
                replace = QPushButton(
                    tr("Replace with the version included with IngeTrazo")
                    if extension.bundled else
                    tr("Replace with the local source version")
                    if extension.local_path else
                    tr("Replace with the catalog version"))
                replace.clicked.connect(
                    lambda _checked=False, e=extension: self._replace(e))
                actions.addWidget(replace)
            remove = QPushButton(tr("Uninstall"))
            remove.clicked.connect(
                lambda _checked=False, e=extension:
                self._uninstall_hand_ident(e.id, display_name(
                    e, current_language())))
            actions.addWidget(remove)
        elif compatible:
            install = QPushButton(
                tr("Update") if update_available
                else tr("Install v{version}", version=extension.version)
                if downgrade
                else tr("Up to date") if managed
                else tr("Install") if (extension.bundled
                                       or extension.local_path)
                else tr("Download"))
            if builtin is not None and not managed and not catalog_newer:
                install.setText(tr("Up to date"))
            install.setEnabled(not current and (managed or not conflict)
                               and (managed or builtin is None
                                    or catalog_newer))
            install.clicked.connect(
                lambda _checked=False, e=extension: self._install(e))
            actions.addWidget(install)
        if managed:
            if enabled or compatible:
                toggle = QPushButton(tr("Disable") if enabled else tr("Enable"))
                if load_error:
                    toggle.setText(tr("Disable extension"))
                toggle.clicked.connect(
                    lambda _checked=False, e=extension: self._toggle(e))
                actions.addWidget(toggle)
            uninstall = QPushButton(tr("Uninstall"))
            uninstall.clicked.connect(
                lambda _checked=False, e=extension: self._uninstall(e))
            actions.addWidget(uninstall)
        if load_error:
            folder_button = QPushButton(tr("Open extension folder"))
            folder_button.clicked.connect(
                lambda _checked=False, e=extension:
                self._open_extension_folder(e.id))
            actions.addWidget(folder_button)
            logs_button = QPushButton(tr("Open logs folder"))
            logs_button.clicked.connect(self._open_logs_folder)
            actions.addWidget(logs_button)
        actions.addStretch(1)
        details.addLayout(actions)
        content.addLayout(details, 1)
        content.setAlignment(details, Qt.AlignTop)
        row_layout.addLayout(content)

        # Names, summaries, authors and versions come from the catalog,
        # where a known author's entry publishes with no human in between:
        # as rich text, «<b>REVIEWED</b>» in a summary would pass for the
        # real badge. Every label on the card shows its text as written.
        for label in row.findChildren(QLabel):
            label.setTextFormat(Qt.PlainText)
        return row

    def _source_button(self, extension: Extension,
                       entries: list[Extension]) -> QPushButton:
        """Which source the card's version comes from, when several list the
        extension; its menu picks another. Picking installs nothing."""
        button = QPushButton(
            tr("Source: {name}", name=_source_title(extension))
            .replace("&", "&&"))
        button.setObjectName("extSourceButton")
        menu = QMenu(button)
        for entry in entries:
            text = f"{_source_title(entry)} · v{entry.version}"
            if is_reviewed(entry, self._reviewed):
                text += " · " + tr("REVIEWED")
            action = menu.addAction(text.replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(entry.source == extension.source)
            # Queued: the choice replaces the card this menu belongs to.
            action.triggered.connect(
                lambda _checked=False, e=entry: QTimer.singleShot(
                    0, self, lambda: self._choose_source(e)))
        button.setMenu(menu)
        return button

    def _catalog_status_suffix(self) -> str:
        snapshot = self._catalog_snapshot
        if snapshot is None:
            return ""
        date = snapshot.fetched_at.replace("T", " ").replace("+00:00", " UTC")
        if snapshot.from_cache:
            suffix = tr(" · Cached catalog from {date}", date=date)
        else:
            suffix = tr(" · Refreshed {date}", date=date)
        if snapshot.source_errors:
            suffix += tr(" · {count} sources unavailable",
                         count=len(snapshot.source_errors))
        return suffix

    def _show_load_error(self, extension: Extension, failure: dict) -> None:
        error = failure.get("error", tr("Unknown extension loading error"))
        path = failure.get("path")
        QMessageBox.warning(
            self, tr("Extension failed to load"),
            tr("{name} could not be loaded at startup.\n\n{error}\n\n"
               "Disable it or open its folder to investigate.",
               name=display_name(extension, current_language()),
               error=error)
            + (f"\n\n{path}" if path else ""))

    def _open_extension_folder(self, ident: str) -> None:
        from core.extensions import user_plugins_dir
        folder = user_plugins_dir() / ident
        if not folder.exists():
            folder = user_plugins_dir()
        open_url(folder)

    def _open_logs_folder(self, _checked=False) -> None:
        from core.paths import user_log_dir
        open_url(user_log_dir())


    @staticmethod
    def _remote_image(extension: Extension) -> tuple[str, str, str] | None:
        """The file a card's picture is fetched as, and its two sources:
        the catalog's small copy when it has one, else the screenshot."""
        if extension.thumb:
            return extension.thumb, _THUMB_BASE, _THUMB_MIRROR
        if extension.screenshot:
            return extension.screenshot, _SCREENSHOT_BASE, _SCREENSHOT_MIRROR
        return None

    def _screenshot_cache(self, extension: Extension) -> Path | None:
        if extension.bundled:
            if not extension.screenshot:
                return None
            # Shipped beside the extension: read from disk, never fetched.
            local = Path(extension.screenshot)
            return local if local.is_file() else None
        remote = self._remote_image(extension)
        if remote is None:
            return None
        base = Path(QStandardPaths.writableLocation(
            QStandardPaths.AppLocalDataLocation)) / "extension-screenshots"
        if extension.thumb:
            base = base / _THUMB_CACHE_DIR
        name = remote[0]
        if extension.screenshot_sha:
            # The print in the name: a new picture under the same name is
            # another file, fetched again (#1296).
            path = Path(name)
            name = f"{path.stem}-{extension.screenshot_sha}{path.suffix}"
        return base / name

    def _forget_old_copies(self, extension: Extension, cache: Path) -> None:
        """Remove the copies of this extension's picture kept under an
        older print (or none), and their scaled card images."""
        remote = self._remote_image(extension)
        if remote is None or not extension.screenshot_sha:
            return
        name = Path(remote[0])
        pattern = re.compile(re.escape(name.stem) + r"(-[0-9a-f]{16})?"
                             + re.escape(name.suffix))
        try:
            olds = [p for p in cache.parent.iterdir()
                    if p != cache and pattern.fullmatch(p.name)]
        except OSError:
            return
        for old in olds:
            for path in (old, self._thumb_path(old)):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log.warning("could not remove old extension image %s",
                                path, exc_info=True)

    def _request_image(self, extension: Extension, cache: Path) -> bool:
        """Ask for a card's picture unless it is on its way or out of
        tries; GitHub first, then the website, alternating."""
        if extension.id in self._requested_images:
            return False
        failures = self._image_failures.get(extension.id, 0)
        if failures > _SCREENSHOT_RETRIES:
            return False
        remote = self._remote_image(extension)
        if remote is None:
            return False
        name, primary, mirror = remote
        self._requested_images.add(extension.id)
        url = (mirror if failures % 2 else primary) + name
        if failures % 2 and not extension.thumb and extension.screenshot_sha:
            # The website's cache keeps an old screenshot under its name;
            # the print asks for this one.
            url += f"?v={extension.screenshot_sha}"
        request = QNetworkRequest(QUrl(url))
        request.setAttribute(
            QNetworkRequest.RedirectPolicyAttribute,
            QNetworkRequest.NoLessSafeRedirectPolicy)
        reply = self._network.get(request)
        reply.finished.connect(
            lambda extension=extension, target=cache, r=reply:
            self._screenshot_finished(extension, target, r))
        return True

    def _load_visible_images(self, *_args) -> None:
        page = self._active_page()
        if not page["scroll"].isVisible():
            return   # showEvent asks again once there is a screen to fill
        # Place the cards first: before the layout has run they all sit at
        # the top-left, every one looked visible and opening the manager
        # decoded all the screenshots (#555; ~0.25 s of white on Windows).
        page["cards"].layout().activate()
        visible = page["scroll"].viewport().rect()
        for extension in self._filtered_extensions():
            label = page["image_labels"].get(extension.id)
            if (label is None or not label.isVisible()
                    or extension.id in self._screenshots):
                continue
            label_rect = label.geometry()
            label_rect.moveTopLeft(label.mapTo(
                page["scroll"].viewport(), QPoint(0, 0)))
            if not visible.intersects(label_rect):
                continue
            cache = self._screenshot_cache(extension)
            if cache is None:
                continue
            if cache.is_file():
                self._set_screenshot(extension.id, cache)
                continue
            self._request_image(extension, cache)
        self._prefetch_timer.start()

    def _screenshot_finished(self, extension: Extension, cache: Path,
                             reply) -> None:
        ident = extension.id
        self._requested_images.discard(ident)
        try:
            data = bytes(reply.readAll())
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            if (reply.error() != QNetworkReply.NetworkError.NoError
                    or status is None or not 200 <= int(status) < 300
                    or len(data) > _MAX_SCREENSHOT_BYTES):
                log.info("could not fetch extension screenshot %s: %s",
                         ident, reply.errorString())
                self._retry_screenshot(ident)
                return
            # Decoded once: the same image is checked here and scaled for
            # the card (#1296: it was decoded twice on the UI thread).
            full = QImage()
            if not full.loadFromData(data):
                log.warning("invalid screenshot image for extension %s", ident)
                self._retry_screenshot(ident)
                return
            cache.parent.mkdir(parents=True, exist_ok=True)
            temporary = cache.with_suffix(cache.suffix + ".part")
            temporary.write_bytes(data)
            temporary.replace(cache)
            self._forget_old_copies(extension, cache)
            self._set_screenshot(ident, cache, decoded=full)
        except OSError:
            log.warning("could not cache extension screenshot %s",
                        ident, exc_info=True)
        finally:
            reply.deleteLater()
            if self.isVisible():
                self._prefetch_timer.start()

    def _retry_screenshot(self, ident: str) -> None:
        """Ask again, a little later and from the other source, while the
        tries last; the visible cards are looked at again then."""
        failures = self._image_failures.get(ident, 0) + 1
        self._image_failures[ident] = failures
        delay = _SCREENSHOT_RETRY_MS * failures
        self._retry_at[ident] = time.monotonic() + delay / 1000
        if failures <= _SCREENSHOT_RETRIES:
            QTimer.singleShot(delay, self, self._images_timer.start)

    def _prefetch_screenshots(self) -> None:
        """Scale a few more of the screenshots already on disk, off
        screen, and fetch a few of those not on disk yet (the cards in
        the order shown first); again a moment later while any is left."""
        if not self.isVisible():
            return
        done = 0
        missing = []
        # The cards of the page in view, in the order shown, come first.
        order = {ident: index for index, ident in enumerate(
            self._active_page()["image_labels"])}
        ordered = sorted(self._extensions,
                         key=lambda e: order.get(e.id, len(order)))
        for extension in ordered:
            if (extension.id in self._screenshots
                    or extension.id in self._unreadable_shots):
                continue
            cache = self._screenshot_cache(extension)
            if cache is None:
                continue
            if not cache.is_file():
                if not extension.bundled:
                    missing.append((extension, cache))
                continue
            if done == _PREFETCH_BATCH:
                self._prefetch_timer.start()
                return
            self._set_screenshot(extension.id, cache)
            if extension.id not in self._screenshots:
                self._unreadable_shots.add(extension.id)
            done += 1
        now = time.monotonic()
        for extension, cache in missing:
            if len(self._requested_images) >= _PREFETCH_DOWNLOADS:
                break
            if self._retry_at.get(extension.id, 0) > now:
                continue           # its retry timer asks again later
            self._request_image(extension, cache)

    @staticmethod
    def _thumb_path(source: Path) -> Path:
        base = Path(QStandardPaths.writableLocation(
            QStandardPaths.AppLocalDataLocation))
        name = hashlib.sha1(str(source).encode("utf-8")).hexdigest()[:16]
        return base / "extension-screenshots" / _THUMBS_DIR / f"{name}.png"

    def _remembered_screenshot(self, extension: Extension) -> QPixmap | None:
        """The card image scaled earlier in this run, if its screenshot
        has not changed since."""
        source = self._screenshot_cache(extension)
        key = _screenshot_key(source) if source is not None else None
        image = _SCALED_SHOTS.get(key) if key is not None else None
        if image is None:
            return None
        pixmap = QPixmap.fromImage(image)
        self._screenshots[extension.id] = pixmap
        return pixmap

    def _scaled_image(self, source: Path,
                      decoded: QImage | None = None) -> QImage | None:
        """The card image for ``source``: from this run's memory, the
        scaled copy on disk, or scaled from the picture — ``decoded`` when
        it was just downloaded and decoded, read from ``source`` if not."""
        key = _screenshot_key(source)
        if key is None:
            return None
        image = _SCALED_SHOTS.get(key)
        if image is not None:
            return image
        thumb = self._thumb_path(source)
        image = QImage()
        try:
            fresh = (decoded is None
                     and thumb.stat().st_mtime_ns >= key[1])
        except OSError:
            fresh = False
        if not (fresh and image.load(str(thumb)) and not image.isNull()):
            full = decoded
            if full is None:
                full = QImage()
                try:
                    data = source.read_bytes()
                except OSError:
                    log.warning("could not read extension screenshot cache %s",
                                source, exc_info=True)
                    return None
                if not full.loadFromData(data):
                    return None
            image = full.scaled(
                *_IMAGE_SIZE, Qt.KeepAspectRatioByExpanding,
                Qt.SmoothTransformation)
            try:
                thumb.parent.mkdir(parents=True, exist_ok=True)
                temporary = thumb.with_suffix(".part")
                if image.save(str(temporary), "PNG"):
                    temporary.replace(thumb)
            except OSError:
                log.warning("could not cache extension thumbnail %s",
                            thumb, exc_info=True)
        _SCALED_SHOTS[key] = image
        return image

    def _set_screenshot(self, ident: str, source: Path,
                        decoded: QImage | None = None) -> None:
        image = self._scaled_image(source, decoded)
        if image is None:
            return
        scaled = QPixmap.fromImage(image)
        self._screenshots[ident] = scaled
        for page in self._pages.values():
            label = page["image_labels"].get(ident)
            if label is not None:
                label.setPixmap(scaled)
                label.setText("")

    def _confirm_manual_copies(self, extension: Extension, paths) -> bool:
        answer = QMessageBox.question(
            self, tr("Extension manager"),
            tr("«{name}» seems to be installed by hand already, in: "
               "{folders}.\n\nIf you continue, that copy is set aside "
               "(renamed with a dot in front, not deleted) so the extension "
               "does not load twice.",
               name=display_name(extension, current_language()),
               folders=", ".join(p.name for p in paths)),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        return answer == QMessageBox.Yes

    def _confirm_unreviewed(self, extension: Extension) -> bool:
        """An extension nobody reviewed is its author's Python code, run with
        the user's own permissions: say so once more before installing it,
        with No as the default. Reviewed and bundled ones go straight on."""
        if extension.bundled or is_reviewed(extension, self._reviewed):
            return True
        origin = ""
        if extension.source and len(self._entries_of(extension.id)) > 1:
            # Name and author are what the source says they are; where the
            # copy comes from is what tells it from the other entry.
            origin = "\n\n" + tr(
                "Other sources also list this extension. This copy comes "
                "from {source}.", source=extension.source)
        answer = QMessageBox.warning(
            self, tr("Install an unreviewed extension?"),
            tr("«{name}» has not been reviewed by an IngeTrazo maintainer.\n\n"
               "Extensions are Python code: once installed it runs with your "
               "permissions and can read or change your files. Install it "
               "only if you trust its author ({author}).",
               name=display_name(extension, current_language()),
               author=extension.author) + origin,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return answer == QMessageBox.Yes

    def _install(self, extension: Extension) -> None:
        if self._pending_install is not None:
            return
        if not self._confirm_unreviewed(extension):
            return
        self._begin_install(extension)

    def _begin_install(self, extension: Extension, replace: bool = False) -> None:
        if self._pending_install is not None:
            return
        self._pending_install = (extension, replace)
        self._retry_install_request = (extension, replace)
        self._install_cancelled = False
        self._install_download_error = None
        self._set_install_actions_enabled(False)
        if extension.bundled or extension.local_path:
            self._show_install_progress(
                tr("Installing «{name}»…",
                   name=display_name(extension, current_language())),
                indeterminate=True)
            QTimer.singleShot(
                0, lambda: self._finish_install(extension, replace, None))
            return

        self._show_install_progress(
            tr("Connecting to download «{name}»…",
               name=display_name(extension, current_language())),
            indeterminate=True, cancellable=True)
        request = QNetworkRequest(QUrl(extension.download))
        request.setRawHeader(b"User-Agent", b"IngeTrazo")
        request.setAttribute(
            QNetworkRequest.RedirectPolicyAttribute,
            QNetworkRequest.NoLessSafeRedirectPolicy)
        reply = self._network.get(request)
        self._active_install_reply = reply
        reply.downloadProgress.connect(
            lambda received, total, r=reply:
            self._extension_download_progress(r, received, total))
        reply.finished.connect(
            lambda r=reply: self._extension_download_finished(r))

    def _show_install_progress(self, message: str, *, indeterminate: bool,
                               cancellable: bool = False,
                               retry: bool = False) -> None:
        self._install_status.setText(message)
        self._install_status.setToolTip(message)
        if indeterminate:
            self._install_progress.setRange(0, 0)
        else:
            self._install_progress.setRange(0, 100)
            if retry:
                self._install_progress.setValue(0)
        self._install_cancel.setVisible(cancellable)
        self._install_cancel.setEnabled(cancellable)
        self._install_retry.setVisible(retry)
        self._install_progress_widget.show()

    def _extension_download_progress(self, reply, received: int,
                                     total: int) -> None:
        if reply is not self._active_install_reply:
            return
        if received > MAX_DOWNLOAD_BYTES or total > MAX_DOWNLOAD_BYTES:
            self._install_download_error = tr(
                "The extension download exceeds the {size} MB size limit.",
                size=MAX_DOWNLOAD_BYTES // (1024 * 1024))
            reply.abort()
            return
        if total > 0:
            self._install_progress.setRange(0, 100)
            self._install_progress.setValue(min(100, received * 100 // total))
            message = tr(
                "Downloading extension… {received} of {total} MB",
                received=f"{received / 1048576:.1f}",
                total=f"{total / 1048576:.1f}")
        else:
            self._install_progress.setRange(0, 0)
            message = tr("Downloading extension… {received} MB",
                         received=f"{received / 1048576:.1f}")
        self._install_status.setText(message)
        self._install_status.setToolTip(message)

    def _extension_download_finished(self, reply) -> None:
        if reply is not self._active_install_reply:
            reply.deleteLater()
            return
        self._active_install_reply = None
        extension, replace = self._pending_install
        try:
            if self._install_cancelled:
                self._fail_install(tr("Download cancelled. You can retry."),
                                   retry=True)
                return
            if self._install_download_error:
                self._fail_install(self._install_download_error, retry=True)
                return
            status = reply.attribute(
                QNetworkRequest.HttpStatusCodeAttribute)
            if (reply.error() != QNetworkReply.NetworkError.NoError
                    or status is None or not 200 <= int(status) < 300):
                detail = reply.errorString()
                if status is not None:
                    detail = tr("HTTP {status}: {detail}",
                                status=status, detail=detail)
                self._fail_install(
                    tr("Download failed: {detail}. You can retry.",
                       detail=detail), retry=True)
                return
            if reply.url().scheme().lower() != "https":
                self._fail_install(
                    tr("The download redirected to a non-HTTPS address."),
                    retry=True)
                return
            data = bytes(reply.readAll())
            if len(data) > MAX_DOWNLOAD_BYTES:
                self._fail_install(
                    tr("The extension download exceeds the {size} MB size "
                       "limit.", size=MAX_DOWNLOAD_BYTES // (1024 * 1024)),
                    retry=True)
                return
            self._show_install_progress(
                tr("Installing «{name}»…",
                   name=display_name(extension, current_language())),
                indeterminate=True)
            QTimer.singleShot(
                0, lambda payload=data:
                self._finish_install(extension, replace, payload))
        finally:
            reply.deleteLater()

    def _finish_install(self, extension: Extension, replace: bool,
                        downloaded_data: bytes | None) -> None:
        try:
            confirm = lambda paths: self._confirm_manual_copies(
                extension, paths)
            catalog_ids = [item.id for item in self._extensions]
            if replace:
                if downloaded_data is None:
                    replace_hand_installed(
                        extension, confirm_manual_copies=confirm,
                        catalog_ids=catalog_ids)
                else:
                    replace_hand_installed(
                        extension, confirm_manual_copies=confirm,
                        catalog_ids=catalog_ids,
                        downloaded_data=downloaded_data)
            elif downloaded_data is None:
                install_extension(
                    extension, confirm_manual_copies=confirm,
                    catalog_ids=catalog_ids)
            else:
                install_extension(
                    extension, confirm_manual_copies=confirm,
                    catalog_ids=catalog_ids,
                    downloaded_data=downloaded_data)
        except (ExtensionManagerError, OSError) as exc:
            self._fail_install(
                tr("Could not install «{name}»: {error}. You can retry.",
                   name=display_name(extension, current_language()),
                   error=exc), retry=True)
            return
        self._pending_install = None
        self._retry_install_request = None
        self._set_install_actions_enabled(True)
        self._show_install_progress(
            tr("«{name}» is installed. Restart IngeTrazo to apply it.",
               name=display_name(extension, current_language())),
            indeterminate=False)
        self._install_progress.setRange(0, 100)
        self._install_progress.setValue(100)
        self._sync_restart_button(extension.id)
        # From now on the installed copy says which source it follows.
        self._chosen_sources.pop(extension.id, None)
        self._reselect(extension.id)

    def _fail_install(self, message: str, *, retry: bool) -> None:
        self._pending_install = None
        self._active_install_reply = None
        self._set_install_actions_enabled(True)
        self._show_install_progress(message, indeterminate=False, retry=retry)

    def _cancel_install_download(self) -> None:
        reply = self._active_install_reply
        if reply is None:
            return
        self._install_cancelled = True
        self._install_cancel.setEnabled(False)
        reply.abort()

    def _retry_install(self) -> None:
        request = self._retry_install_request
        if request is None:
            return
        self._retry_install_request = None
        self._begin_install(*request)

    def _set_install_actions_enabled(self, enabled: bool) -> None:
        action_labels = {
            tr("Install"), tr("Update"), tr("Replace"), tr("Uninstall"),
            tr("Enable"), tr("Disable")}
        for page in self._pages.values():
            for button in page["cards"].findChildren(QPushButton):
                if button.text() in action_labels:
                    button.setEnabled(enabled)
        self._restart_button.setEnabled(enabled)

    def _uninstall(self, extension: Extension) -> None:
        if self._pending_install is not None:
            return
        answer = QMessageBox.question(
            self, tr("Uninstall extension"),
            tr("Uninstall «{name}»? Its files will be removed.",
               name=display_name(extension, current_language())),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            uninstall_extension(extension.id)
        except (ExtensionManagerError, OSError) as exc:
            QMessageBox.warning(self, tr("Extension manager"), str(exc))
            return
        QMessageBox.information(
            self, tr("Extension uninstalled"),
            tr("«{name}» is uninstalled. Restart IngeTrazo to apply the "
               "change.", name=display_name(extension, current_language())))
        self._sync_restart_button(extension.id)
        self._chosen_sources.pop(extension.id, None)
        self._reselect(extension.id)

    # ---- Extensions that left the catalog ------------------------------
    # The manager installed them, so it can disable and uninstall them: the
    # catalog just no longer has a card to do it from (renamed or withdrawn).

    def _retired(self, key: str, filtered: bool = True) -> list:
        query = (self._pages[key]["search"].text().strip().casefold()
                 if filtered else "")
        return [path for path in retired_extensions(
                    e.id for e in self._extensions)
                if query in path.name.casefold()]

    def _make_retired_row(self, path, parent: QWidget) -> QWidget:
        ident = path.name
        row = QWidget(parent)
        row.setObjectName("extensionRow")
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row.setMinimumWidth(400)
        row.setMaximumWidth(_ROW_MAX_WIDTH)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)
        title = QLabel(ident)
        title.setObjectName("extHandTitle")
        layout.addWidget(title)
        version = str((installed_info(ident) or {}).get("version", "?"))
        note = QLabel(tr("No longer in the catalog · version {version}",
                         version=version))
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        enabled = is_extension_enabled(ident)
        toggle = QPushButton(tr("Disable") if enabled else tr("Enable"))
        toggle.clicked.connect(
            lambda _checked=False, name=ident: self._toggle_retired(name))
        actions.addWidget(toggle)
        folder = QPushButton(tr("Open extension folder"))
        folder.clicked.connect(
            lambda _checked=False, name=ident:
            self._open_extension_folder(name))
        actions.addWidget(folder)
        remove = QPushButton(tr("Uninstall"))
        remove.clicked.connect(
            lambda _checked=False, name=ident: self._uninstall_retired(name))
        actions.addWidget(remove)
        actions.addStretch(1)
        layout.addLayout(actions)
        for label in row.findChildren(QLabel):
            label.setTextFormat(Qt.PlainText)
        return row

    def _toggle_retired(self, ident: str) -> None:
        if self._pending_install is not None:
            return
        enabled = not is_extension_enabled(ident)
        try:
            set_extension_enabled(ident, enabled)
        except (ExtensionManagerError, OSError) as exc:
            QMessageBox.warning(self, tr("Extension manager"), str(exc))
            return
        QMessageBox.information(
            self, tr("Extension changed"),
            tr("«{name}» is {state}. Restart IngeTrazo for the change to "
               "take effect.", name=ident,
               state=tr("enabled") if enabled else tr("disabled")))
        self._sync_restart_button(ident)
        for key in self._pages:
            self._discard_cached_rows(key, ident)
            self._render_page(key)

    def _uninstall_retired(self, ident: str) -> None:
        if self._pending_install is not None:
            return
        answer = QMessageBox.question(
            self, tr("Uninstall extension"),
            tr("Uninstall «{name}»? Its files will be removed.", name=ident),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            uninstall_extension(ident)
        except (ExtensionManagerError, OSError) as exc:
            QMessageBox.warning(self, tr("Extension manager"), str(exc))
            return
        QMessageBox.information(
            self, tr("Extension uninstalled"),
            tr("«{name}» is uninstalled. Restart IngeTrazo to apply the "
               "change.", name=ident))
        self._sync_restart_button(ident)
        for key in self._pages:
            self._discard_cached_rows(key, ident)
            self._render_page(key)

    # ---- Extensions installed by hand ----------------------------------
    # Until 0.5.8 an extension was installed by copying its folder into the
    # plugins folder. The manager never deletes what it did not install: it
    # sets such a copy aside (renamed with a dot in front, the loader skips
    # it), so the user can still take it back.

    def _hand_only(self, key: str, filtered: bool = True) -> list:
        """Hand-installed plugins the catalog does not know, for the
        Installed tab (the ones it knows show on their catalog card)."""
        known = {e.id for e in self._extensions}
        query = (self._pages[key]["search"].text().strip().casefold()
                 if filtered else "")
        return [path for path in hand_installed_plugins()
                if hand_installed_ident(path) not in known
                and query in hand_installed_ident(path).casefold()]

    def _make_hand_row(self, path, parent: QWidget) -> QWidget:
        name = hand_installed_ident(path)
        row = QWidget(parent)
        row.setObjectName("extensionRow")
        row.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row.setMinimumWidth(400)
        row.setFixedHeight(_ROW_MAX_HEIGHT)
        row.setMaximumWidth(_ROW_MAX_WIDTH)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)
        title = QLabel(name)
        title.setObjectName("extHandTitle")
        layout.addWidget(title)
        note = QLabel(tr("Installed by hand · not in the catalog"))
        note.setWordWrap(True)
        layout.addWidget(note)
        where = QLabel(str(path))
        where.setWordWrap(True)
        where.setObjectName("extHandWhere")
        layout.addWidget(where)
        actions = QHBoxLayout()
        folder = QPushButton(tr("Open extension folder"))
        folder.clicked.connect(
            lambda _checked=False, ident=name:
            self._open_extension_folder(ident))
        actions.addWidget(folder)
        remove = QPushButton(tr("Uninstall"))
        remove.clicked.connect(
            lambda _checked=False, target=path, label=name:
            self._uninstall_hand(target, label))
        actions.addWidget(remove)
        actions.addStretch(1)
        layout.addLayout(actions)
        for label in row.findChildren(QLabel):
            label.setTextFormat(Qt.PlainText)
        return row

    def _uninstall_hand_ident(self, ident: str, name: str) -> None:
        for path in hand_installed_plugins():
            if hand_installed_ident(path) == ident:
                self._uninstall_hand(path, name)
                return

    def _uninstall_hand(self, path, name: str) -> None:
        if self._pending_install is not None:
            return
        answer = QMessageBox.question(
            self, tr("Uninstall extension"),
            tr("«{name}» was installed by hand. Uninstalling sets it aside "
               "instead of deleting it: it is renamed with a dot in front, "
               "in the same folder, and IngeTrazo no longer loads it.",
               name=name),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            aside = remove_hand_installed(path)
        except (ExtensionManagerError, OSError) as exc:
            QMessageBox.warning(self, tr("Extension manager"), str(exc))
            return
        QMessageBox.information(
            self, tr("Extension uninstalled"),
            tr("«{name}» is set aside as {folder}. Restart IngeTrazo to "
               "apply the change.", name=name, folder=aside.name))
        self._invalidate_pages(name)

    def _replace(self, extension: Extension) -> None:
        if self._pending_install is not None:
            return
        if not self._confirm_unreviewed(extension):
            return
        name = display_name(extension, current_language())
        answer = QMessageBox.question(
            self, tr("Extension manager"),
            (tr("Replace the copy of «{name}» installed by hand with the "
                "version included with IngeTrazo? The copy is set aside "
                "(renamed with a dot in front), not deleted, and the "
                "included version can then be disabled and uninstalled from "
                "here.", name=name) if extension.bundled else
             tr("Replace the copy of «{name}» installed by hand with the "
                "{source} version? The copy is set aside (renamed with a dot "
                "in front), not deleted, and the installed version can then be "
                "updated, disabled and uninstalled from here.", name=name,
                source=tr("local source") if extension.local_path
                else tr("catalog"))),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        if answer != QMessageBox.Yes:
            return
        self._begin_install(extension, replace=True)

    def _toggle(self, extension: Extension) -> None:
        if self._pending_install is not None:
            return
        enabled = not is_extension_enabled(extension.id)
        try:
            set_extension_enabled(extension.id, enabled)
        except (ExtensionManagerError, OSError) as exc:
            QMessageBox.warning(self, tr("Extension manager"), str(exc))
            return
        action = tr("enabled") if enabled else tr("disabled")
        QMessageBox.information(
            self, tr("Extension changed"),
            tr("«{name}» is {state}. Restart IngeTrazo for the change to "
               "take effect.", name=display_name(extension, current_language()),
               state=action))
        self._sync_restart_button(extension.id)
        self._invalidate_pages(extension.id)
