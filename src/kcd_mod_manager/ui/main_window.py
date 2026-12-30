"""Main window: mod list, profiles, categories, conflicts, Nexus account and game launch."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QByteArray,
    QEasingCurve,
    QEvent,
    QFileSystemWatcher,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPoint,
    QPropertyAnimation,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from kcd_mod_manager import __version__
from kcd_mod_manager.application.endorsement import record_launch, should_ask_for_endorsement
from kcd_mod_manager.application.library import (
    BACKUP_ROOT_NAME,
    InstallResult,
    InstallStatus,
    author_nexus_id,
    read_author_data,
    read_author_info,
)
from kcd_mod_manager.application.session import SessionError, UpdateCheckSummary
from kcd_mod_manager.application.setup_guide import (
    consume_tip,
    mark_whats_new_seen,
    needs_setup_wizard,
    needs_whats_new,
    tip_key_for_launch,
)
from kcd_mod_manager.bootstrap import AppContext
from kcd_mod_manager.domain import profiles as prof
from kcd_mod_manager.domain.author_info import AuthorInfo
from kcd_mod_manager.domain.library_view import (
    UNCATEGORIZED,
    QuickFilter,
    SortMode,
    next_sort_mode,
    visible_mods,
)
from kcd_mod_manager.domain.mod_checks import IssueKind, ModIssue
from kcd_mod_manager.domain.mod_order import renumber
from kcd_mod_manager.domain.models import ConflictGroup, GameInstall, GameType, Mod, ModProfile
from kcd_mod_manager.domain.naming import extract_mod_number
from kcd_mod_manager.i18n import current_language, tr
from kcd_mod_manager.infrastructure.app_updates import (
    MANAGER_MOD_NUMBERS,
    AppUpdate,
    check_for_app_update,
    manager_page,
)
from kcd_mod_manager.infrastructure.archives import is_supported_archive, rar_support_available
from kcd_mod_manager.infrastructure.conflict_scanner import ScanCancelled
from kcd_mod_manager.infrastructure.game_detection import (
    EXECUTABLE_NAME,
    is_usable_game_version,
    path_volume_missing,
)
from kcd_mod_manager.infrastructure.nexus import (
    NexusError,
    NexusPremiumRequired,
    NexusRateLimited,
    mod_files_page_url,
    mod_page_url,
)
from kcd_mod_manager.infrastructure.nexus_sso import SsoCancelled
from kcd_mod_manager.infrastructure.platform_actions import (
    LaunchError,
    is_game_running,
    launch_game,
    open_path,
    open_url,
    stop_game,
)
from kcd_mod_manager.infrastructure.self_update import InstallKind, detect_install_kind, prepare_update
from kcd_mod_manager.resources import resource_path
from kcd_mod_manager.ui import dialogs, icons
from kcd_mod_manager.ui.author_editor import AuthorEditorDialog
from kcd_mod_manager.ui.dialogs import (
    AssignCategoryDialog,
    BusyDialog,
    CategoryManagerDialog,
    ConflictActions,
    ConflictDialog,
    GameSelectionDialog,
)
from kcd_mod_manager.ui.mod_context_menu import build_mod_menu, remember_action, toggle_pin
from kcd_mod_manager.ui.mod_details_panel import ModDetailsPanel
from kcd_mod_manager.ui.mod_issues import ModIssuesDialog, author_summary, issue_text, nexus_target
from kcd_mod_manager.ui.mod_list import ModDelegate, ModListModel, ModListView
from kcd_mod_manager.ui.settings_dialog import SettingsDialog, SettingsHooks
from kcd_mod_manager.ui.setup_wizard import SetupWizard
from kcd_mod_manager.ui.tasks import GuiInvoker, TaskRunner
from kcd_mod_manager.ui.theme import apply_theme, current_palette, palette_for
from kcd_mod_manager.ui.whats_new_dialog import WhatsNewDialog
from kcd_mod_manager.ui.widgets import (
    Card,
    GameRunningOverlay,
    IconButton,
    LoadingOverlay,
    Pill,
    RoundedMenu,
    SearchBox,
    ThemedIcon,
    ToggleSwitch,
    footer_bar,
    hline,
    label,
    primary_button,
    refresh_theme,
    secondary_button,
    themed_icon,
)

PROFILE_BADGE_COLORS = ("#0078D4", "#107C10", "#D83B01", "#8764B8", "#C239B3", "#FFB900")

log = logging.getLogger(__name__)

SORT_LABELS = {
    SortMode.LOAD_ORDER: "ButtonSortLoadOrder",
    SortMode.TITLE: "ButtonSortTitle",
    SortMode.FOLDER: "ButtonSortFolder",
    SortMode.CATEGORY: "ButtonSortCategory",
}

LARGE_BACKUP_BYTES = 500 * 1024 * 1024
ARCHIVE_FILTER = "*.zip *.7z *.rar"
ENDORSE_PROMPT_DELAY_MS = 8000
CONFLICT_SCAN_DEFER_MS = 2000


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext, *, online: bool = True) -> None:
        super().__init__()
        self.ctx = ctx
        self.session = ctx.session
        self.settings = ctx.settings
        self.online = online
        self.tasks = TaskRunner(self)
        self.invoker = GuiInvoker(self)
        ctx.order_files.set_retry_prompt(self._retry_prompt)
        self.restart_requested = False

        self.search = ""
        self.category_filter: str | None = None
        self.quick_filter = QuickFilter.ALL
        self.sort_mode = SortMode.LOAD_ORDER
        self._updating = False
        self._scan_cancel: threading.Event | None = None
        self._install_queue: list[tuple[Path, int, bool]] = []
        self._install_total = 0
        self._cover_game: GameType | None = None
        self._app_update_offered = False
        self._game_running = False
        self._tray_for_game = False
        self._tray_message_action: Callable[[], None] | None = None
        self._game_timer = QTimer(self)
        self._game_timer.setInterval(2000)
        self._game_timer.timeout.connect(self._refresh_game_running)
        self._folder_watcher = QFileSystemWatcher(self)
        self._folder_watcher.directoryChanged.connect(self._mods_folder_changed)
        self._folder_watcher.fileChanged.connect(self._mods_folder_changed)
        self._folder_reload_timer = QTimer(self)
        self._folder_reload_timer.setSingleShot(True)
        self._folder_reload_timer.setInterval(1000)
        self._folder_reload_timer.timeout.connect(self._reload_after_folder_change)
        self._last_watched_change = ""
        self._apply_pulse: QPropertyAnimation | None = None

        self.setWindowTitle(f"KCD Mod Manager {__version__}")
        icon = resource_path("images", "logo.ico")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.setAcceptDrops(True)
        # Tall enough that the sidebar (hero + profile + nav + account) does not crush
        # and paint the profile block over the game card.
        self.setMinimumSize(1000, 720)
        self.resize(max(self.settings.window_width, 1000), max(self.settings.window_height, 720))
        self._build_ui()
        self._setup_tray()
        self.tasks.busy_changed.connect(self._set_busy)
        self._restore_geometry()
        self.apply_theme()

    # ================================================================== construction
    def _build_ui(self) -> None:
        self.menuBar().hide()
        self.settings_action = QAction(tr("MenuSettings"), self)
        self.settings_action.triggered.connect(self.open_settings)
        self._shortcuts: list[QShortcut] = []
        self.login_action = QAction(tr("MenuLogin"), self)
        self.login_action.triggered.connect(self.login)
        self.logout_action = QAction(tr("MenuLogout"), self)
        self.logout_action.triggered.connect(self.logout)
        for action in (self.settings_action, self.login_action, self.logout_action):
            self.addAction(action)

        central = QWidget()
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_sidebar())
        page = QVBoxLayout()
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        page.addLayout(self._build_page(), 1)
        page.addWidget(self._build_footer())
        outer.addLayout(page, 1)
        self.setCentralWidget(central)

        self._busy_widgets: list[QWidget] = [
            self.profile_combo,
            *self.profile_buttons,
            self.switch_game_button,
            self.categories_nav,
            self.enable_all_button,
            self.disable_all_button,
            self.update_manifests_button,
            self.list_view,
            self.start_button,
            self.add_button,
            self.sort_button,
            self.reload_button,
            self.settings_nav,
            self.settings_action,  # type: ignore[list-item]
        ]

    def _nav_button(self, text: str, icon_name: str, slot: Callable[[], object] | None = None) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("navButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        ThemedIcon(button, icon_name, "text_secondary", 18)
        if slot is not None:
            button.clicked.connect(slot)
        return button

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(250)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 18, 12, 12)
        layout.setSpacing(6)

        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 0, 0)
        brand.setSpacing(10)
        logo = QLabel(sidebar)
        logo_file = resource_path("images", "logo.ico")
        if logo_file.exists():
            logo.setPixmap(QIcon(str(logo_file)).pixmap(28, 28))
        brand.addWidget(logo)
        brand.addWidget(label("KCD Mod Manager", "sectionTitle", sidebar))
        brand.addStretch(1)
        layout.addLayout(brand)
        layout.addSpacing(10)

        # Full-bleed key art with a compact floating Switch chip (title is in the artwork).
        game_card = Card(sidebar)
        game_card.setObjectName("gameHero")
        game_card.setFixedHeight(152)
        game_card.setCursor(Qt.CursorShape.PointingHandCursor)
        self.game_card = game_card
        self.game_cover = QLabel(game_card)
        self.game_cover.setObjectName("gameHeroCover")
        self.game_cover.setScaledContents(False)
        self.game_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.game_cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        game_layout = QVBoxLayout(game_card)
        game_layout.setContentsMargins(10, 10, 10, 10)
        game_layout.setSpacing(0)
        self.switch_game_button = secondary_button(tr("SwitchGameText"), "games")
        self.switch_game_button.setObjectName("gameHeroButton")
        self.switch_game_button.setMinimumHeight(26)
        # Size to the label (DE "Spiel wechseln" etc.); a fixed max width clipped translations.
        themed_icon(self.switch_game_button, "games", "#FFFFFF", 13)
        self.switch_game_button.clicked.connect(self.switch_game)
        game_layout.addWidget(
            self.switch_game_button, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight
        )
        game_layout.addStretch(1)
        game_card.installEventFilter(self)
        layout.addWidget(game_card)

        layout.addSpacing(8)
        profile_caption = QHBoxLayout()
        profile_caption.setContentsMargins(0, 0, 0, 0)
        profile_caption.setSpacing(8)
        profile_caption.addWidget(self._caption(tr("SidebarProfile"), sidebar))
        self.profile_badge = Pill("", "neutral", sidebar)
        self.profile_badge.hide()
        self.profile_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.profile_badge.clicked.connect(self._choose_profile_color)
        profile_caption.addWidget(self.profile_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        profile_caption.addStretch(1)
        layout.addLayout(profile_caption)
        self.profile_combo = QComboBox(sidebar)
        self.profile_combo.setMinimumHeight(30)
        self.profile_combo.currentIndexChanged.connect(self._profile_selected)
        layout.addWidget(self.profile_combo)
        profile_row = QHBoxLayout()
        profile_row.setSpacing(2)
        self.profile_buttons: list[QAbstractButton] = []
        for key, icon_name, color, slot in (
            ("CreateProfileText", "add", "accent_text", self.create_profile),
            ("DuplicateProfileText", "copy", "text_secondary", self.duplicate_profile),
            ("SaveProfileText", "save", "success", self.save_profile),
            ("SyncProfileFromOrderText", "reload", "accent_text", self.sync_profile_from_order),
            ("ExportProfileText", "archive", "text_secondary", self.export_profile),
            ("ImportProfileText", "folder_add", "text_secondary", self.import_profile),
            ("SaveProfileTemplateText", "tag", "text_secondary", self.save_profile_template),
            ("ApplyProfileTemplateText", "checkmark", "accent_text", self.apply_profile_template),
            ("DeleteProfileText", "delete", "error", self.delete_profile),
        ):
            button = IconButton(icon_name, color, tr(key), sidebar)
            button.clicked.connect(slot)
            profile_row.addWidget(button)
            self.profile_buttons.append(button)
        profile_row.addStretch(1)
        layout.addLayout(profile_row)

        # Fixed hero/profile above; stretch below the nav so a short window never stacks
        # profile over the game card (no nested QScrollArea — its scrollbar looked broken).
        layout.addSpacing(6)
        layout.addWidget(hline(sidebar))
        layout.addSpacing(6)
        self.mods_nav = self._nav_button(tr("ModsPageTitle"), "apps_list")
        self.mods_nav.setCheckable(True)
        self.mods_nav.setChecked(True)
        self.mods_nav.clicked.connect(lambda: self.mods_nav.setChecked(True))
        layout.addWidget(self.mods_nav)
        self.categories_nav = self._nav_button(tr("ManageCategoriesText"), "tag", self.manage_categories)
        layout.addWidget(self.categories_nav)

        self.conflicts_button = self._nav_button(tr("ConflictsButtonText"), "warning", self.show_conflicts)
        conflicts_layout = QHBoxLayout(self.conflicts_button)
        conflicts_layout.setContentsMargins(0, 0, 10, 0)
        conflicts_layout.addStretch(1)
        self.conflict_badge = Pill("0", "warning", self.conflicts_button)
        self.conflict_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.conflict_badge.hide()
        conflicts_layout.addWidget(self.conflict_badge)
        layout.addWidget(self.conflicts_button)
        self.scan_row = QWidget(sidebar)
        scan_layout = QHBoxLayout(self.scan_row)
        scan_layout.setContentsMargins(13, 0, 4, 0)
        scan_layout.setSpacing(6)
        self.scan_progress = QProgressBar(self.scan_row)
        self.scan_progress.setFixedHeight(6)
        scan_layout.addWidget(self.scan_progress, 1)
        self.scan_cancel_button = IconButton("dismiss", "text_secondary", tr("CancelButton"), self.scan_row)
        self.scan_cancel_button.clicked.connect(self.cancel_scan)
        scan_layout.addWidget(self.scan_cancel_button)
        self.scan_row.hide()
        layout.addWidget(self.scan_row)

        self.updates_nav = self._nav_button(tr("MenuCheckUpdates"), "update", self.check_all_updates)
        updates_layout = QHBoxLayout(self.updates_nav)
        updates_layout.setContentsMargins(0, 0, 10, 0)
        updates_layout.addStretch(1)
        self.updates_badge = Pill("0", "success", self.updates_nav)
        self.updates_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.updates_badge.hide()
        updates_layout.addWidget(self.updates_badge)
        layout.addWidget(self.updates_nav)
        self.app_update_nav = self._nav_button(tr("MenuCheckAppUpdate"), "update", self.check_app_update)
        layout.addWidget(self.app_update_nav)
        self.folders_nav = self._nav_button(tr("NavFolders"), "folder")
        folders_menu = RoundedMenu("", self.folders_nav)
        folders_menu.addAction(tr("MenuOpenModsFolder"), self._open_mods_folder)
        folders_menu.addAction(tr("MenuOpenDataFolder"), lambda: self._open(self.ctx.paths.data_dir))
        folders_menu.addAction(tr("MenuOpenLogFolder"), lambda: self._open(self.ctx.paths.logs_dir))
        folders_menu.addAction(tr("MenuOpenSafetyFolder"), self._open_safety)
        self.folders_nav.clicked.connect(
            lambda: folders_menu.exec(self.folders_nav.mapToGlobal(self.folders_nav.rect().topRight()))
        )
        layout.addWidget(self.folders_nav)
        self.settings_nav = self._nav_button(tr("MenuSettings"), "settings", self.open_settings)
        layout.addWidget(self.settings_nav)
        layout.addStretch(1)

        theme_row = QHBoxLayout()
        theme_row.setContentsMargins(4, 0, 4, 0)
        theme_row.setSpacing(8)
        theme_row.addWidget(label(tr("SidebarTheme"), "hint", sidebar), 0, Qt.AlignmentFlag.AlignVCenter)
        theme_row.addStretch(1)
        self.theme_toggle = ToggleSwitch(sidebar)
        self.theme_toggle.setChecked(self.settings.is_dark_mode)
        self.theme_toggle.setToolTip(tr("SettingsDarkModeDesc"))
        self.theme_toggle.toggled.connect(self._theme_toggled)
        theme_row.addWidget(self.theme_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(theme_row)
        layout.addSpacing(6)

        account = QFrame(sidebar)
        account.setObjectName("card")
        account_layout = QVBoxLayout(account)
        account_layout.setContentsMargins(12, 10, 12, 10)
        account_layout.setSpacing(8)
        who = QHBoxLayout()
        who.setSpacing(8)
        self.account_icon = QLabel(account)
        self.account_icon.setFixedSize(20, 20)
        who.addWidget(self.account_icon)
        self.account_label = label("", "username", account)
        self.account_label.setWordWrap(True)
        who.addWidget(self.account_label, 1)
        self.premium_badge = Pill(tr("PremiumBadge"), "premium", account)
        who.addWidget(self.premium_badge)
        account_layout.addLayout(who)
        self.account_button = secondary_button(tr("MenuLogin"))
        self._account_button_icon = ThemedIcon(self.account_button, "person", "text", 14)
        self.account_button.clicked.connect(self._account_clicked)
        account_layout.addWidget(self.account_button)
        layout.addWidget(account)
        return sidebar

    @staticmethod
    def _caption(text: str, parent: QWidget) -> QLabel:
        caption = label(text, "fieldLabel", parent)
        caption.setContentsMargins(4, 0, 0, 0)
        return caption

    def _build_page(self) -> QVBoxLayout:
        page = QVBoxLayout()
        page.setContentsMargins(28, 22, 28, 12)
        page.setSpacing(12)

        header = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label(tr("ModsPageTitle"), "pageTitle"))
        self.page_subtitle = label("", "cardDescription")
        titles.addWidget(self.page_subtitle)
        header.addLayout(titles)
        header.addStretch(1)
        self.enabled_label = Pill("", "success")
        header.addWidget(self.enabled_label, 0, Qt.AlignmentFlag.AlignVCenter)
        page.addLayout(header)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.search_edit = SearchBox(tr("SearchPlaceholder"), tr("ToolTipClearSearch"))
        self.search_edit.setMaximumWidth(420)
        self.search_edit.textChanged.connect(self._search_changed)
        filters.addWidget(self.search_edit, 1)
        self.category_row = QWidget()
        category_layout = QHBoxLayout(self.category_row)
        category_layout.setContentsMargins(0, 0, 0, 0)
        category_layout.setSpacing(6)
        self.category_combo = QComboBox(self.category_row)
        self.category_combo.setMinimumSize(180, 34)
        self.category_combo.setToolTip(tr("FilterCategoryText"))
        self.category_combo.currentIndexChanged.connect(self._category_filter_changed)
        category_layout.addWidget(self.category_combo)
        filters.addWidget(self.category_row)
        self.quick_filter_combo = QComboBox()
        self.quick_filter_combo.setMinimumHeight(34)
        self.quick_filter_combo.setToolTip(tr("FilterQuickTooltip"))
        self.quick_filter_combo.addItem(tr("FilterQuickAll"), QuickFilter.ALL)
        self.quick_filter_combo.addItem(tr("FilterQuickConflicts"), QuickFilter.CONFLICTS)
        self.quick_filter_combo.addItem(tr("FilterQuickConflictLosers"), QuickFilter.CONFLICT_LOSERS)
        self.quick_filter_combo.addItem(tr("FilterQuickUpdates"), QuickFilter.UPDATES)
        self.quick_filter_combo.currentIndexChanged.connect(self._quick_filter_changed)
        filters.addWidget(self.quick_filter_combo)
        filters.addStretch(1)
        self.sort_button = secondary_button("", "sort")
        self.sort_button.setMinimumHeight(34)
        self.sort_button.clicked.connect(self.cycle_sort)
        filters.addWidget(self.sort_button)
        self.reload_button = secondary_button(tr("ButtonReloadMods"), "reload")
        self.reload_button.setMinimumHeight(34)
        self.reload_button.clicked.connect(self.reload)
        filters.addWidget(self.reload_button)
        self.open_mods_button = IconButton("folder", tooltip=tr("ButtonOpenModsFolder"))
        self.open_mods_button.clicked.connect(self.open_mods_folder)
        filters.addWidget(self.open_mods_button)
        self.open_order_button = IconButton("sort", tooltip=tr("ButtonOpenModOrder"))
        self.open_order_button.clicked.connect(self.open_mod_order_file)
        filters.addWidget(self.open_order_button)
        page.addLayout(filters)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.enable_all_button = secondary_button(tr("EnableAllModsText"), "checkmark")
        self.enable_all_button.clicked.connect(lambda: self.set_all_enabled(True))
        self.disable_all_button = secondary_button(tr("DisableAllModsText"), "dismiss")
        self.disable_all_button.clicked.connect(lambda: self.set_all_enabled(False))
        self.dirty_badge = Pill(tr("OrderPendingBadge"), "warning")
        self.dirty_badge.hide()
        self.apply_order_button = secondary_button(tr("ButtonApplyOrder"), "checkmark_filled")
        self.apply_order_button.setObjectName("primaryCompact")
        self.apply_order_button.setFixedHeight(28)
        themed_icon(self.apply_order_button, "checkmark_filled", "#FFFFFF", 14)
        self.apply_order_button.clicked.connect(self.apply_pending_order)
        self.apply_order_button.hide()
        self.revert_order_button = secondary_button(tr("ButtonRevertOrder"), "history")
        self.revert_order_button.setFixedHeight(28)
        self.revert_order_button.clicked.connect(self.revert_pending_order)
        self.revert_order_button.hide()
        self.import_order_button = secondary_button(tr("ButtonImportOrder"), "folder")
        self.import_order_button.clicked.connect(self.import_mod_order)
        self.update_manifests_button = secondary_button(tr("UpdateAllManifestsText"), "update")
        self.update_manifests_button.clicked.connect(self.update_all_manifests)
        self.compact_button = secondary_button(tr("ButtonCompactView"), "apps_list")
        self.compact_button.setObjectName("toggleButton")
        self.compact_button.setCheckable(True)
        self.compact_button.setToolTip(tr("SettingsCompactListDesc"))
        self.compact_button.toggled.connect(self._compact_toggled)
        actions.addWidget(self.enable_all_button)
        actions.addWidget(self.disable_all_button)
        actions.addWidget(self.dirty_badge)
        actions.addWidget(self.apply_order_button)
        actions.addWidget(self.revert_order_button)
        self.issues_button = secondary_button("", "warning_filled")
        self.issues_button.setFixedHeight(28)
        self.issues_button.setToolTip(tr("IssuesSubtitle"))
        self.issues_button.clicked.connect(self.show_issues)
        self.issues_button.hide()
        actions.addWidget(self.issues_button)
        actions.addStretch(1)
        actions.addWidget(self.import_order_button)
        actions.addWidget(self.compact_button)
        actions.addWidget(self.update_manifests_button)
        page.addLayout(actions)
        self._rebuild_shortcuts()

        self.bulk_bar = QFrame()
        self.bulk_bar.setObjectName("card")
        bulk_layout = QHBoxLayout(self.bulk_bar)
        bulk_layout.setContentsMargins(10, 6, 10, 6)
        bulk_layout.setSpacing(8)
        self.bulk_label = label("", "secondary")
        bulk_layout.addWidget(self.bulk_label, 1)
        self.bulk_enable = secondary_button(tr("ContextMenuEnableSelected", 0), "checkmark")
        self.bulk_enable.clicked.connect(lambda: self.set_selected_enabled(self.selected_mods(), True))
        self.bulk_disable = secondary_button(tr("ContextMenuDisableSelected", 0), "dismiss")
        self.bulk_disable.clicked.connect(lambda: self.set_selected_enabled(self.selected_mods(), False))
        self.bulk_details = secondary_button(tr("ModDetailsTitle"), "info")
        self.bulk_details.clicked.connect(self._show_details_for_selection)
        bulk_layout.addWidget(self.bulk_enable)
        bulk_layout.addWidget(self.bulk_disable)
        bulk_layout.addWidget(self.bulk_details)
        # Floated over the list (not in the page layout) so show/hide never resizes the
        # viewport — that resize was causing drag multi-select to jump/jerk when the
        # cursor returned to the selection anchor and the bar collapsed.
        self.bulk_bar.hide()

        self.list_host = QWidget()
        host_layout = QHBoxLayout(self.list_host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(8)
        list_column = QVBoxLayout()
        list_column.setContentsMargins(0, 0, 0, 0)
        self.model = ModListModel(self)
        self.model.move_requested.connect(self._drop_move)
        self.list_view = ModListView(self.list_host)
        self.list_view.setObjectName("modList")
        self.list_view.setModel(self.model)
        self.list_view.setMouseTracking(True)
        self.list_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_view.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list_view.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list_view.setDragEnabled(True)
        self.list_view.setAcceptDrops(True)
        self.list_view.setDropIndicatorShown(True)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_view.verticalScrollBar().setSingleStep(16)
        self.list_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_view.customContextMenuRequested.connect(self._context_menu_at)
        self.list_view.doubleClicked.connect(self._mod_double_clicked)
        self.list_view.selectionModel().selectionChanged.connect(self._selection_changed)
        self.list_view.installEventFilter(self)
        self.list_host.installEventFilter(self)
        self.bulk_bar.setParent(self.list_host)
        self.delegate = ModDelegate(
            self.list_view, palette_for(self.settings.is_dark_mode), self.settings.is_dark_mode
        )
        self.delegate.button_enabled = self._button_enabled
        self.delegate.toggled.connect(self.toggle_mod)
        self.delegate.action.connect(self._row_action)
        self.list_view.setItemDelegate(self.delegate)
        list_column.addWidget(self.list_view, 1)
        host_layout.addLayout(list_column, 1)
        self.details_panel = ModDetailsPanel(self.list_host)
        self.details_panel.set_handlers(
            close=self._hide_details_panel,
            edit_note=lambda: self.change_note(self.details_panel.mod) if self.details_panel.mod else None,
            open_folder=lambda: (
                self._open(self.details_panel.mod.path)
                if self.details_panel.mod and self.details_panel.mod.path
                else None
            ),
            visit=lambda: self.visit_website(self.details_panel.mod) if self.details_panel.mod else None,
            update=lambda: self.update_mod(self.details_panel.mod) if self.details_panel.mod else None,
        )
        self.details_panel.author_texts = self._author_texts
        self.details_panel.setVisible(self.settings.details_panel_visible)
        host_layout.addWidget(self.details_panel)
        self.loading_overlay = LoadingOverlay(self.list_host, tr("LoadingModsText"))
        self.game_overlay = GameRunningOverlay(self.list_host, tr("GameRunningOverlayText"))
        self.game_overlay.stop_requested.connect(self.stop_game)
        page.addWidget(self.list_host, 1)
        return page

    def _build_footer(self) -> QFrame:
        bar, footer = footer_bar(margin=28)
        self.status_label = label(tr("StatusReady"), "statusText")
        footer.addWidget(self.status_label)
        self.status_progress = QProgressBar()
        self.status_progress.setFixedSize(160, 6)
        self.status_progress.hide()
        footer.addWidget(self.status_progress, 0, Qt.AlignmentFlag.AlignVCenter)
        self.game_running_pill = Pill(tr("ButtonGameRunning"), "warning")
        self.game_running_pill.hide()
        footer.addWidget(self.game_running_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addStretch(1)

        self.dev_mode_toggle = ToggleSwitch()
        self.dev_mode_toggle.setChecked(self.settings.is_dev_mode)
        self.dev_mode_toggle.setToolTip(tr("SettingsDevModeDesc"))
        self.dev_mode_toggle.toggled.connect(self._dev_mode_toggled)
        footer.addWidget(label(tr("FooterDevMode"), "hint"), 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addWidget(self.dev_mode_toggle, 0, Qt.AlignmentFlag.AlignVCenter)

        self.store_launch_toggle = ToggleSwitch()
        self.store_launch_toggle.setToolTip(tr("SettingsLaunchViaStoreDesc"))
        self.store_launch_toggle.toggled.connect(self._store_launch_toggled)
        self._sync_store_launch_toggle()
        footer.addWidget(label(tr("FooterStoreLaunch"), "hint"), 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addWidget(self.store_launch_toggle, 0, Qt.AlignmentFlag.AlignVCenter)

        self.add_button = secondary_button(tr("ButtonAddMod"), "add")
        self.add_button.setMinimumSize(130, 40)
        self._add_menu = RoundedMenu("", self.add_button)
        self._add_menu.addAction(tr("ButtonAddMod") + "...", self.add_mod)
        self._add_menu.addAction(tr("AddModFolder") + "...", self.add_mod_folder)
        self.add_button.clicked.connect(self._show_add_menu)
        footer.addWidget(self.add_button)

        self.preset_button = QToolButton()
        self.preset_button.setText(tr("LaunchPresets"))
        self.preset_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.preset_button.setMinimumHeight(40)
        self.preset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._rebuild_preset_menu()
        footer.addWidget(self.preset_button)

        self.start_button = primary_button(tr("ButtonStartGame"), "play_filled")
        self.start_button.setMinimumWidth(180)
        self.start_button.clicked.connect(self._start_or_stop_game)
        footer.addWidget(self.start_button)
        return bar

    def _account_clicked(self) -> None:
        if self.ctx.nexus.is_logged_in:
            self.logout()
        else:
            self.login()

    def _show_add_menu(self) -> None:
        p = current_palette()
        archive, folder = self._add_menu.actions()
        archive.setIcon(icons.icon("archive", p.text_secondary))
        folder.setIcon(icons.icon("folder_add", p.text_secondary))
        self._add_menu.setMinimumWidth(self.add_button.width())
        height = self._add_menu.sizeHint().height()
        self._add_menu.exec(
            self.add_button.mapToGlobal(self.add_button.rect().topLeft()) - QPoint(0, height + 4)
        )

    def _show_loading(self, visible: bool) -> None:
        if visible:
            self.loading_overlay.show_overlay(tr("LoadingModsText"))
        else:
            self.loading_overlay.hide()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is getattr(self, "game_card", None):
            if event.type() == QEvent.Type.Resize:
                self.game_cover.setGeometry(self.game_card.rect())
                self._refresh_game_cover()
            elif event.type() == QEvent.Type.MouseButtonRelease and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton and not self.switch_game_button.underMouse():
                    self.switch_game()
                    return True
        if watched is getattr(self, "list_host", None) and event.type() == QEvent.Type.Resize:
            self._position_bulk_bar()
        if watched is getattr(self, "list_view", None) and event.type() == QEvent.Type.KeyPress:
            from PySide6.QtGui import QKeyEvent

            if isinstance(event, QKeyEvent) and self._handle_list_shortcut(event):
                return True
        return super().eventFilter(watched, event)

    def _handle_list_shortcut(self, event: object) -> bool:
        from PySide6.QtGui import QKeyEvent

        if not isinstance(event, QKeyEvent) or event.modifiers() not in (
            Qt.KeyboardModifier.NoModifier,
            Qt.KeyboardModifier.KeypadModifier,
        ):
            return False
        mod = self._selected_mod()
        if mod is None:
            return False
        key = event.key()
        if key == Qt.Key.Key_N:
            self.change_note(mod)
            return True
        if key == Qt.Key.Key_C:
            self.assign_category(mod)
            return True
        if key == Qt.Key.Key_F and mod.path is not None:
            self._open(mod.path)
            return True
        if key == Qt.Key.Key_I:
            self._show_details(mod)
            return True
        if key == Qt.Key.Key_Delete and not mod.is_workshop_mod:
            self.delete_mod(mod)
            return True
        return False

    def _refresh_game_cover(self) -> None:
        game = self.session.game
        if game is None:
            self.game_cover.clear()
            self.game_card.setToolTip("")
            return
        title = tr(game.display_key)
        self.game_card.setToolTip(title)
        self.game_card.setAccessibleName(title)
        image = QPixmap(str(resource_path("images", "kcd1.jpg" if game is GameType.KCD1 else "kcd2.jpg")))
        if image.isNull():
            return
        ratio = self.devicePixelRatioF()
        target = self.game_card.size()
        if target.width() < 8 or target.height() < 8:
            return
        self.game_cover.setGeometry(0, 0, target.width(), target.height())
        # Slight zoom so key art never shows letterboxed edges inside the rounded frame.
        size = target * ratio
        zoom = 1.06
        scaled = image.scaled(
            int(size.width() * zoom),
            int(size.height() * zoom),
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        crop = scaled.copy(
            max(0, (scaled.width() - size.width()) // 2),
            max(0, (scaled.height() - size.height()) // 2),
            int(size.width()),
            int(size.height()),
        )
        rounded = QPixmap(crop.size())
        rounded.fill(Qt.GlobalColor.transparent)
        painter = QPainter(rounded)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        radius = 10 * ratio
        path.addRoundedRect(0, 0, crop.width(), crop.height(), radius, radius)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, crop)
        # Corner scrim only under the floating Switch chip (top-right).
        scrim_h = max(1, int(size.height() * 0.38))
        scrim_w = max(1, int(size.width() * 0.62))
        gradient = QLinearGradient(size.width(), 0, size.width() - scrim_w, scrim_h)
        gradient.setColorAt(0.0, QColor(0, 0, 0, 160))
        gradient.setColorAt(0.55, QColor(0, 0, 0, 70))
        gradient.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(int(size.width() - scrim_w), 0, scrim_w, scrim_h, gradient)
        painter.end()
        rounded.setDevicePixelRatio(ratio)
        self.game_cover.setPixmap(rounded)
        self.game_cover.lower()
        self.switch_game_button.raise_()

    # ================================================================== theme & geometry
    def apply_theme(self) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            palette = apply_theme(
                app,
                self.settings.is_dark_mode,
                accent=self.settings.resolved_accent(),
                font_scale=self.settings.font_scale,
            )
            self.delegate.set_theme(palette, self.settings.is_dark_mode)
            refresh_theme(self)
            self.account_icon.setPixmap(icons.pixmap("person", palette.text_secondary, 16))
            self.list_view.viewport().update()
            if getattr(self, "theme_toggle", None) is not None:
                self.theme_toggle.blockSignals(True)
                self.theme_toggle.setChecked(self.settings.is_dark_mode)
                self.theme_toggle.blockSignals(False)

    def _restore_geometry(self) -> None:
        if self.settings.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(self.settings.window_geometry.encode("ascii")))
        elif self.settings.window_state == "Maximized":
            self.setWindowState(Qt.WindowState.WindowMaximized)

    def _save_geometry(self) -> None:
        self.settings.window_geometry = bytes(self.saveGeometry().toBase64().data()).decode("ascii")
        self.settings.window_state = "Maximized" if self.isMaximized() else "Normal"
        if not self.isMaximized():
            self.settings.window_width, self.settings.window_height = self.width(), self.height()
            self.settings.window_left, self.settings.window_top = self.x(), self.y()
        self._save_settings()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.session.order_dirty:
            choice = dialogs.ask_unsaved_order(self, tr("CloseUnsavedOrder"))
            if choice == "apply":
                if not self._guard(self.session.apply_pending_order, "ErrorSavingModOrder"):
                    event.ignore()
                    return
                self._refresh_order_buttons()
            elif choice == "discard":
                self.session.revert_pending_order()
            else:
                event.ignore()
                return
        if self._scan_cancel is not None:
            self._scan_cancel.set()
        tray = getattr(self, "tray", None)
        if tray is not None:
            tray.hide()
        self._save_geometry()
        self.tasks.wait(15000)
        super().closeEvent(event)

    # ================================================================== helpers
    def status(self, text: str) -> None:
        self.status_label.setText(text)
        log.info("Status: %s", text)

    def _save_settings(self) -> None:
        try:
            self.session.save_settings()
        except OSError as exc:
            dialogs.error(self, f"settings.json: {exc}")

    def _set_busy(self, busy: bool) -> None:
        for widget in self._busy_widgets:
            widget.setEnabled(not busy)
        if busy:
            QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        else:
            QApplication.restoreOverrideCursor()
            self.refresh_view()

    def _retry_prompt(self, source: Path, target: Path, exc: OSError) -> bool:
        return bool(
            self.invoker.call(
                lambda: dialogs.confirm(self, tr("FileMoveFailedRetryPrompt", source, target, exc))
            )
        )

    def _guard(self, fn: Callable[[], object], message_key: str | None = None) -> bool:
        """Run a quick session call on the GUI thread, reporting user-facing failures."""
        try:
            fn()
        except SessionError as exc:
            dialogs.error(self, tr(message_key, exc) if message_key else str(exc))
            return False
        except OSError as exc:
            log.exception("Operation failed")
            dialogs.error(self, tr(message_key, exc) if message_key else str(exc))
            return False
        return True

    def _open(self, path: Path) -> None:
        try:
            open_path(path)
        except OSError as exc:
            dialogs.error(self, str(exc))

    def _open_url(self, url: str) -> None:
        try:
            open_url(url)
        except (OSError, ValueError) as exc:
            dialogs.error(self, str(exc))

    def _open_mods_folder(self) -> None:
        if self.session.install is not None:
            self._open(self.session.mods_dir)

    def _workshop_allowed(self, mod: Mod) -> bool:
        return not mod.is_workshop_mod or self.settings.allow_workshop_mod_actions

    @property
    def reorder_allowed(self) -> bool:
        return (
            self.sort_mode is SortMode.LOAD_ORDER
            and not self.search.strip()
            and self.quick_filter is QuickFilter.ALL
        )

    def _conflict_ids(self) -> frozenset[str]:
        ids: set[str] = set()
        for group in self.session.conflicts:
            ids.update(group.mod_ids)
        return frozenset(ids)

    def _conflict_loser_ids(self) -> frozenset[str]:
        ids: set[str] = set()
        for group in self.session.conflicts:
            if len(group.mod_ids) > 1:
                ids.update(group.mod_ids[:-1])
        return frozenset(ids)

    def _conflict_filter_ids(self) -> frozenset[str] | None:
        if self.quick_filter is QuickFilter.CONFLICT_LOSERS:
            return self._conflict_loser_ids()
        if self.quick_filter is QuickFilter.CONFLICTS:
            if self.settings.conflict_filter_mode == "losers":
                return self._conflict_loser_ids()
            return self._conflict_ids()
        return None

    def _button_enabled(self, mod: Mod, name: str) -> bool:
        if name in ("up", "down"):
            return self.reorder_allowed
        if name == "delete":
            return not mod.is_workshop_mod
        if name == "update":
            return self._workshop_allowed(mod)
        return True

    def visible(self) -> list[Mod]:
        return visible_mods(
            self.session.mods,
            self.search,
            self.category_filter,
            self.sort_mode,
            self.session.categories,
            quick_filter=self.quick_filter,
            conflict_ids=self._conflict_filter_ids(),
        )

    # ================================================================== view refresh
    def refresh_view(self) -> None:
        self._updating = True
        try:
            selected = self._selected_mod()
            selected_ids = {m.id for m in self.selected_mods()}
            self.settings.sync_density_flags()
            self.delegate.apply_column_flags(
                density=self.settings.ui_density,
                version=self.settings.show_column_version,
                category=self.settings.show_column_category,
                workshop=self.settings.show_column_workshop,
                note=self.settings.show_column_note,
                folder_column=self.settings.show_column_folder,
                up_down=self.settings.row_show_up_down,
                delete=self.settings.row_show_delete,
                folder=self.settings.row_show_folder,
            )
            self.compact_button.setChecked(self.settings.ui_density == "compact")
            self._refresh_issues()
            self.details_panel.setVisible(self.settings.details_panel_visible)
            current = self._selected_mod()
            if self.settings.details_panel_visible:
                self.details_panel.set_mod(current)
            self._refresh_bulk_bar()
            self.model.reorder_allowed = self.reorder_allowed
            # Only allow row drag-reorder in load-order mode; otherwise Qt steals the
            # gesture from multi-select drag when sorted by title/folder.
            self.list_view.setDragEnabled(self.reorder_allowed)
            self.list_view.setAcceptDrops(self.reorder_allowed)
            self.model.set_mods(self.visible())
            if selected is not None:
                row = self.model.row_of(selected)
                if row >= 0:
                    self.list_view.setCurrentIndex(self.model.index(row))
            selection = self.list_view.selectionModel()
            for mod in self.model.mods:
                if mod.id in selected_ids:
                    selection.select(
                        self.model.index(self.model.row_of(mod)),
                        QItemSelectionModel.SelectionFlag.Select,
                    )
            enabled = sum(1 for m in self.session.mods if m.is_enabled)
            total = len(self.session.mods)
            self.enabled_label.setText(tr("ModsEnabled", f"{enabled}/{total}"))
            shown = self.model.rowCount()
            subtitle = tr("ModsPageSubtitle", enabled, total)
            if shown != total:
                subtitle += f"  \u00b7  {tr('ModsPageShown', shown)}"
            self.page_subtitle.setText(subtitle)
            searching = bool(self.search.strip()) or self.quick_filter is not QuickFilter.ALL
            self.sort_button.setText(
                tr("ButtonSortDisabled") if searching else tr(SORT_LABELS[self.sort_mode])
            )
            self.sort_button.setEnabled(
                not self.search.strip() and self.quick_filter is QuickFilter.ALL and not self.tasks.busy
            )
            self._refresh_categories_combo()
            self._refresh_profiles_combo()
            self._refresh_profile_badge()
            game = self.session.game
            if game is not self._cover_game:
                self._cover_game = game
                self._refresh_game_cover()
            elif game is not None:
                self._refresh_game_cover()
            self._refresh_account()
            count = len(self.session.conflicts)
            self.conflict_badge.setText(str(count))
            self.conflict_badge.setVisible(count > 0)
            self._refresh_conflict_button()
            updates = sum(1 for m in self.session.mods if m.has_update)
            self.updates_badge.setText(str(updates))
            self.updates_badge.setVisible(updates > 0)
            self.category_row.setVisible(bool(self.session.categories))
            self._refresh_order_buttons()
            self._refresh_conflict_marks()
            version = self.session.resolved_game_version()
            if is_usable_game_version(version):
                self.page_subtitle.setToolTip(tr("GameVersionTooltip", version))
            else:
                self.page_subtitle.setToolTip(tr("GameVersionUndetectedTooltip"))
        finally:
            self._updating = False

    def _refresh_issues(self) -> None:
        issues = self.session.mod_issues()
        texts: dict[str, list[str]] = {}
        for issue in issues:
            for mod_id in issue.mod_ids:
                texts.setdefault(mod_id, []).append(issue_text(issue))
        self.delegate.issues = texts
        self.issues_button.setText(tr("IssuesButton", len(issues)))
        self.issues_button.setVisible(bool(issues))

    def _author_texts(self, mod: Mod) -> tuple[str, str]:
        return "\n".join(self.delegate.issues.get(mod.id, ())), author_summary(mod, self.session.mods)

    def edit_author_file(self, mod: Mod) -> None:
        if self._mod_actions_blocked() or mod.is_workshop_mod or mod.path is None:
            return

        def save(data: dict[str, Any]) -> bool:
            return self._guard(lambda: self.session.save_author_data(mod, data), "ErrorSavingAuthorFile")

        info = read_author_info(mod.path) or AuthorInfo()
        raw = read_author_data(mod.path)
        if AuthorEditorDialog(self, mod, self.session.mods, raw, info, save).exec():
            self.status(tr("StatusAuthorFileSaved", mod.name))
            self.refresh_view()

    def show_issues(self) -> None:
        ModIssuesDialog(self, self.session.mod_issues, self._issue_action).exec()

    def _issue_action(self, action: str, issue: ModIssue | None) -> None:
        if action == "hide" and issue is not None:
            self.session.hide_issue(issue)
        elif action == "nexus" and issue is not None and self.session.game is not None:
            self._open_url(mod_page_url(self.session.game.nexus_domain, nexus_target(issue)))
        elif self._mod_actions_blocked():
            return
        elif action == "fix_order":
            self._guard(self.session.fix_author_order)
        elif action in ("enable", "disable") and issue is not None and issue.other is not None:
            other = issue.other
            self._guard(lambda: self.session.set_enabled(other, action == "enable"))
        self.refresh_view()

    def _show_install_hints(self, mod: Mod) -> None:
        """After an install: the author's note and requirements that are not met yet."""
        if self.settings.quiet_mode or mod.author_info is None:
            return
        needs = (IssueKind.MISSING, IssueKind.OUTDATED)
        lines = [issue_text(i) for i in self.session.mod_issues({mod.id}) if i.mod is mod and i.kind in needs]
        note = mod.author_info.note(current_language())
        if note:
            lines.insert(0, note)
        if lines:
            dialogs.info(self, "\n\n".join(lines), mod.name)

    def _refresh_profile_badge(self) -> None:
        name = self.session.selected_profile or ""
        self.profile_badge.setText(name)
        self.profile_badge.setVisible(bool(name))
        self.profile_badge.setToolTip(tr("ProfileActiveTooltip", name) if name else "")
        color = None
        if name and self.session.game is not None:
            profile = self.session.profile_store.load(self.session.game, name)
            if profile is not None:
                raw = profile.extra.get("BadgeColor")
                if isinstance(raw, str) and raw.startswith("#"):
                    color = raw
        self.profile_badge.set_custom_colors(color)

    def _refresh_order_buttons(self) -> None:
        dirty = self.session.order_dirty
        self.apply_order_button.setVisible(dirty)
        self.revert_order_button.setVisible(dirty)
        self.dirty_badge.setVisible(dirty)
        self._set_apply_pulse(dirty and not self._game_running)
        if dirty and not self._game_running:
            self.status(tr("StatusOrderDirty"))

    def _set_apply_pulse(self, active: bool) -> None:
        effect = self.apply_order_button.graphicsEffect()
        if not isinstance(effect, QGraphicsOpacityEffect):
            effect = QGraphicsOpacityEffect(self.apply_order_button)
            self.apply_order_button.setGraphicsEffect(effect)
        if self._apply_pulse is None:
            self._apply_pulse = QPropertyAnimation(effect, b"opacity", self)
            self._apply_pulse.setStartValue(1.0)
            self._apply_pulse.setKeyValueAt(0.5, 0.55)
            self._apply_pulse.setEndValue(1.0)
            self._apply_pulse.setDuration(1100)
            self._apply_pulse.setEasingCurve(QEasingCurve.Type.InOutSine)
            self._apply_pulse.setLoopCount(-1)
        if active:
            if self._apply_pulse.state() != QPropertyAnimation.State.Running:
                self._apply_pulse.start()
        else:
            self._apply_pulse.stop()
            effect.setOpacity(1.0)

    def _refresh_conflict_marks(self) -> None:
        winners: set[str] = set()
        participants: set[str] = set()
        for group in self.session.conflicts:
            if not group.mod_ids:
                continue
            participants.update(group.mod_ids)
            winners.add(group.mod_ids[-1])
        self.delegate.conflict_winners = winners
        self.delegate.conflict_participants = participants - winners

    def _refresh_categories_combo(self) -> None:
        combo = self.category_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("FilterCategoryAll"), None)
        combo.addItem(tr("FilterCategoryUncategorized"), UNCATEGORIZED)
        for category in self.session.categories:
            combo.addItem(category.name, category.id)
        index = combo.findData(self.category_filter) if self.category_filter is not None else 0
        if index < 0:
            self.category_filter = None
            index = 0
        combo.setCurrentIndex(index)
        combo.blockSignals(False)

    def _refresh_profiles_combo(self) -> None:
        combo = self.profile_combo
        combo.blockSignals(True)
        combo.clear()
        for profile in self.session.profiles:
            combo.addItem(profile.profile_name)
        if self.session.selected_profile:
            combo.setCurrentIndex(max(0, combo.findText(self.session.selected_profile)))
        else:
            combo.setCurrentIndex(-1)
        combo.blockSignals(False)
        self._refresh_profile_badge()

    def _refresh_account(self) -> None:
        nexus = self.ctx.nexus
        logged_in = nexus.is_logged_in
        self.login_action.setVisible(not logged_in)
        self.logout_action.setVisible(logged_in)
        self.account_button.setText(tr("MenuLogout") if logged_in else tr("MenuLogin"))
        self._account_button_icon.set("sign_out" if logged_in else "person")
        self.account_label.setText((nexus.username or "?") if logged_in else tr("InfoNotLoggedIn"))
        self.account_label.setToolTip(tr("InfoLoggedInAs", nexus.username or "?") if logged_in else "")
        self.premium_badge.setVisible(logged_in and nexus.is_premium)

    def _selected_mod(self) -> Mod | None:
        index = self.list_view.currentIndex()
        return self.model.mod_at(index.row()) if index.isValid() else None

    def selected_mods(self) -> list[Mod]:
        mods: list[Mod] = []
        for index in self.list_view.selectionModel().selectedIndexes():
            mod = self.model.mod_at(index.row())
            if mod is not None:
                mods.append(mod)
        return mods

    def set_selected_enabled(self, mods: list[Mod], enabled: bool) -> None:
        if self._mod_actions_blocked():
            return
        local = [m for m in mods if not m.is_workshop_mod]
        self._guard(lambda: self.session.set_enabled_many(local, enabled))
        self.refresh_view()

    def set_selected_category(self, mods: list[Mod], category_id: str | None) -> None:
        self._guard(lambda: self.session.set_category_many(mods, category_id))
        self.refresh_view()

    # ================================================================== startup & game
    def start(self) -> bool:
        """Detect games, ask which one to manage and load it. False means "exit the app"."""
        self.status(tr("LoadingModsText"))
        installs = self.session.detect_games()
        found = [g for g, i in installs.items() if i is not None]
        game = self._pick_startup_game(found)
        if game is None:
            dialogs.info(self, tr("NoGameSelectedMessage"))
            return False
        self.load_game(game)
        self._refresh_game_running()
        self._game_timer.start()
        record_launch(self.settings, date.today())
        self.session.save_settings()
        if self.ctx.imported_legacy:
            QTimer.singleShot(0, lambda: self.status(tr("LegacyImportDone")))
        if self.ctx.settings_recovered:
            QTimer.singleShot(0, lambda: dialogs.warn(self, tr("SettingsRecovered")))
        if not self.ctx.credentials.is_secure and self.ctx.nexus.is_logged_in:
            log.warning("Nexus API key is stored in a file because no keyring is available")
        QTimer.singleShot(0, self._run_startup_guides)
        if self.online:
            self._startup_online_checks()
        return True

    def _run_startup_guides(self) -> None:
        first_run = self.ctx.first_run
        if needs_setup_wizard(self.settings, first_run=first_run):
            SetupWizard(
                self,
                self.settings,
                first_run=first_run,
                on_preview=self._preview_settings,
            ).exec()
            self._preview_settings()
            self.session.save_settings()
        elif needs_whats_new(self.settings, __version__):
            WhatsNewDialog(self).exec()
            mark_whats_new_seen(self.settings, __version__)
            self.session.save_settings()
        else:
            mark_whats_new_seen(self.settings, __version__)
            self.session.save_settings()
        tip = tip_key_for_launch(self.settings)
        if tip:
            if dialogs.notice(self, tr(tip), tr("TipOfDayTitle")):
                self.settings.tip_of_day_enabled = False
            consume_tip(self.settings)
            self.session.save_settings()
        if self.settings.start_in_tray:
            self._setup_tray()
            self.hide()
            tray = getattr(self, "tray", None)
            if tray is not None:
                tray.show()
                tray.showMessage(
                    tr("TrayShowWindow"),
                    tr("StatusStartInTray"),
                    QSystemTrayIcon.MessageIcon.Information,
                    3000,
                )

    def _preview_settings(self) -> None:
        self.apply_theme()
        self.refresh_view()
        self._rebuild_shortcuts()
        self._rebuild_preset_menu()
        self._sync_store_launch_toggle()

    def _pick_startup_game(self, found: list[GameType]) -> GameType | None:
        if len(found) == 1:
            return found[0]
        if len(found) >= 2 and self.settings.remember_game_on_startup and self.settings.last_game:
            try:
                preferred = GameType(self.settings.last_game)
            except ValueError:
                preferred = None
            if preferred in found:
                return preferred
        return self.choose_game()

    def choose_game(self) -> GameType | None:
        installs = dict(self.session.installs)
        both = sum(1 for install in installs.values() if install is not None) >= 2
        dialog = GameSelectionDialog(
            self,
            installs,
            self.session.set_manual_install,
            settings=self.settings,
            show_remember=both,
        )
        dialog.exec()
        if dialog.selected is not None:
            self.settings.last_game = dialog.selected.value
            self.session.save_settings()
        return dialog.selected

    def switch_game(self) -> None:
        game = self.choose_game()
        if game is not None:
            self.load_game(game)

    def load_game(self, game: GameType) -> None:
        if not self._guard(lambda: self.session.select_game(game)):
            return
        self.settings.last_game = game.value
        self.session.save_settings()
        self.session.conflicts = []
        self.search_edit.blockSignals(True)
        self.search_edit.clear()
        self.search_edit.blockSignals(False)
        self.quick_filter_combo.blockSignals(True)
        self.quick_filter_combo.setCurrentIndex(0)
        self.quick_filter_combo.blockSignals(False)
        self.search, self.category_filter, self.quick_filter, self.sort_mode = (
            "",
            None,
            QuickFilter.ALL,
            SortMode.LOAD_ORDER,
        )
        self._sync_store_launch_toggle()
        self.refresh_view()
        self.status(tr("LoadingModsText"))
        self._show_loading(True)

        def work() -> tuple[Path | None, int, bool]:
            backup, size, order_moved = self.session.startup_maintenance()
            self.session.reload()
            self.session.load_profiles()
            name = self.session.initial_profile_name()
            if name:
                # Keep Mods/mod_order.txt as source of truth on startup; sync profile to it.
                # apply_profile(False) keeps missing_from_order dirty so Apply shows immediately.
                self.session.apply_profile(name, write_game_order=False)
            else:
                self.session.stage_unlisted_mods()
            return backup, size, order_moved

        def done(result: object) -> None:
            backup, size, order_moved = result  # type: ignore[misc]
            self._show_loading(False)
            self._watch_mods_folder()
            self.refresh_view()
            self._after_mods_loaded(backup=backup, mods_size=size, order_moved_aside=order_moved)
            if self.settings.auto_scan_conflicts:
                # Let the list paint first; cold pak scans can take seconds.
                QTimer.singleShot(CONFLICT_SCAN_DEFER_MS, self._deferred_conflict_scan)

        def failed(exc: BaseException) -> None:
            self._show_loading(False)
            self._task_failed(exc, "ErrorFailedToLoadMods")

        self.tasks.run(work, done, failed)

    def _after_mods_loaded(
        self, *, backup: Path | None = None, mods_size: int = 0, order_moved_aside: bool = False
    ) -> None:
        from kcd_mod_manager.infrastructure.fs import format_byte_size

        missing = self.session.stage_unlisted_mods()
        if order_moved_aside:
            self._notice("StatusModOrderMovedAside", kind="warning")
        if missing:
            self.status(tr("StatusModsMissingFromOrder", missing))
            self.refresh_view()
        elif order_moved_aside:
            self.status(tr("StatusModOrderMovedAside"))
        elif backup is not None:
            self.status(tr("StatusStartupBackup", format_byte_size(mods_size), backup.name))
        else:
            self.status(tr("StatusReady"))
        if (
            mods_size >= LARGE_BACKUP_BYTES
            and self.settings.backup_on_startup
            and self.settings.create_backup
            and not self.settings.backup_size_warning_dismissed
        ):
            dialogs.warn(self, tr("StartupBackupLargeWarning", format_byte_size(mods_size)))
            self.settings.backup_size_warning_dismissed = True
            self.session.save_settings()

    def _notify_unlisted_mods(self) -> None:
        missing = self.session.stage_unlisted_mods()
        if missing:
            self.status(tr("StatusModsMissingFromOrder", missing))
        self.refresh_view()

    def _deferred_conflict_scan(self) -> None:
        if self.session.install is None or self._scan_cancel is not None or self.tasks.busy:
            return
        if not self.settings.auto_scan_conflicts:
            return
        self.scan_conflicts()

    def _notice(self, key: str, kind: str = "info") -> None:
        """Show an informational pop-up unless the user ticked "Don't show again" for it before."""
        if self.settings.is_notice_hidden(key):
            return
        if dialogs.notice(self, tr(key), kind=kind):
            self.settings.hide_notice(key)
            self.session.save_settings()

    def _task_failed(self, exc: BaseException, key: str | None = None) -> None:
        log.error("Task failed: %s", exc, exc_info=exc)
        prefix = tr(key) if key else tr("DialogTitleError")
        self.status(prefix)
        dialogs.error(self, f"{prefix}\n\n{exc}")

    def reload(self) -> None:
        if self.session.order_dirty:
            self.status(tr("StatusExternalChangesWhileDirty"))
            return
        self.status(tr("LoadingModsText"))
        self._show_loading(True)

        def work() -> None:
            self.session.reload()

        def done(_: object) -> None:
            self._show_loading(False)
            self._watch_mods_folder()
            self._notify_unlisted_mods()
            if not self.session.order_dirty:
                self.status(tr("StatusReady"))

        def failed(exc: BaseException) -> None:
            self._show_loading(False)
            self._task_failed(exc, "ErrorFailedToLoadMods")

        self.tasks.run(work, done, failed)

    def apply_pending_order(self) -> None:
        if not self._confirm_create_order_file():
            return
        if self._guard(self.session.apply_pending_order, "ErrorSavingModOrder"):
            self.status(tr("StatusOrderApplied"))
        self.refresh_view()

    def revert_pending_order(self) -> None:
        self.session.revert_pending_order()
        missing = self.session.stage_unlisted_mods()
        self.refresh_view()
        if missing:
            self.status(tr("StatusModsMissingFromOrder", missing))
        else:
            self.status(tr("StatusOrderReverted"))

    def import_mod_order(self) -> None:
        if self._mod_actions_blocked():
            return
        start = str(self.session.mods_dir) if self.session.install else ""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("ButtonImportOrder"), start, "mod_order.txt (*.txt);;All files (*.*)"
        )
        if not path:
            return
        count: list[int] = []
        if self._guard(lambda: count.append(self.session.import_mod_order(Path(path))), "ErrorImportOrder"):
            self.status(tr("StatusOrderImported", count[0] if count else 0))
        self.refresh_view()

    def _watch_mods_folder(self) -> None:
        for path in list(self._folder_watcher.directories()) + list(self._folder_watcher.files()):
            self._folder_watcher.removePath(path)
        install = self.session.install
        if install is None:
            return
        mods = str(install.mods_path)
        if Path(mods).is_dir():
            self._folder_watcher.addPath(mods)
        order = install.mods_path / "mod_order.txt"
        if order.is_file():
            self._folder_watcher.addPath(str(order))

    def _mods_folder_changed(self, path: str) -> None:
        if self.session.disk_writes_suppressed or self.tasks.busy:
            return
        self._last_watched_change = path
        self._folder_reload_timer.start()

    def _reload_after_folder_change(self) -> None:
        if self.session.disk_writes_suppressed or self.tasks.busy:
            return
        if self.session.order_dirty:
            self.status(tr("StatusExternalChangesWhileDirty"))
            return
        changed = Path(self._last_watched_change).name.casefold()
        if changed in {"mod_order.txt", "mod_order_backup.txt"}:
            self.status(tr("StatusExternalOrderChanged"))
        else:
            self.status(tr("StatusExternalModsChanged"))
        self.reload()

    def open_mods_folder(self) -> None:
        install = self.session.install
        if install is None:
            return
        self._open(install.mods_path)

    def open_mod_order_file(self) -> None:
        install = self.session.install
        if install is None:
            return
        path = self.session.order_files.active_file(install.mods_path, self.settings.mod_order_enabled)
        if path.is_file():
            self._open(path)
        else:
            self._open(install.mods_path)

    def _dev_mode_toggled(self, checked: bool) -> None:
        if self.settings.is_dev_mode == checked:
            return
        self.settings.is_dev_mode = checked
        self.session.save_settings()

    def _sync_store_launch_toggle(self) -> None:
        game = self.session.game
        if game is not None:
            value = self.settings.launch_via_store_for(game)
        else:
            value = self.settings.launch_via_store
        self.store_launch_toggle.blockSignals(True)
        self.store_launch_toggle.setChecked(value)
        self.store_launch_toggle.blockSignals(False)

    def _store_launch_toggled(self, checked: bool) -> None:
        game = self.session.game
        if game is not None:
            if self.settings.launch_via_store_for(game) == checked:
                return
            self.settings.set_launch_via_store_for(game, checked)
        else:
            if self.settings.launch_via_store == checked:
                return
            self.settings.launch_via_store = checked
        self.session.save_settings()

    def _theme_toggled(self, checked: bool) -> None:
        if self.settings.is_dark_mode == checked:
            return
        self.settings.is_dark_mode = checked
        self.session.save_settings()
        self.apply_theme()

    def _quick_filter_changed(self, index: int) -> None:
        data = self.quick_filter_combo.itemData(index)
        if isinstance(data, QuickFilter):
            self.quick_filter = data
        elif isinstance(data, str):
            try:
                self.quick_filter = QuickFilter(data)
            except ValueError:
                self.quick_filter = QuickFilter.ALL
        else:
            self.quick_filter = QuickFilter.ALL
        self.refresh_view()

    def _mod_double_clicked(self, index: QModelIndex) -> None:
        mod = self.model.mod_at(index.row()) if index.isValid() else None
        if mod is None:
            return
        action = self.settings.double_click_action
        if action == "note":
            self.change_note(mod)
        elif action == "details":
            self._show_details(mod)
        elif mod.path is not None:
            self._open(mod.path)

    def apply_launch_preset(self, args: str, dev_mode: bool) -> None:
        self.settings.game_launch_args = args
        self.settings.is_dev_mode = dev_mode
        self.dev_mode_toggle.blockSignals(True)
        self.dev_mode_toggle.setChecked(dev_mode)
        self.dev_mode_toggle.blockSignals(False)
        self.session.save_settings()
        self.status(tr("StatusLaunchPresetApplied", args or tr("LaunchPresetVanilla")))

    # ================================================================== profiles
    def _revert_profile_combo(self) -> None:
        self._updating = True
        self._refresh_profiles_combo()
        self._updating = False

    def _confirm_create_order_file(self) -> bool:
        if self.session.game_order_file_exists():
            return True
        return dialogs.confirm(self, tr("MissingModOrderConfirm"), tr("MissingModOrderTitle"))

    def _profile_selected(self, index: int) -> None:
        if self._updating or index < 0:
            return
        name = self.profile_combo.itemText(index)
        if not name or name == self.session.selected_profile:
            return
        write_game = True
        profile = self.session.profile_store.load(self.session.game, name) if self.session.game else None
        if profile is not None:
            summary = prof.describe_switch(self.session.mods, profile)
            if summary:
                choice = dialogs.ask_profile_switch(self, tr("ProfileSwitchConfirm", name, summary))
                if choice is None:
                    self._revert_profile_combo()
                    return
                write_game = choice == "apply"
        if write_game and not self._confirm_create_order_file():
            self._revert_profile_combo()
            return
        self._guard(
            lambda: self.session.apply_profile(name, write_game_order=write_game),
            "ErrorLoadingProfile",
        )
        self.refresh_view()

    def create_profile(self) -> None:
        name = dialogs.ask_text(self, tr("CreateProfileText"), tr("EnterProfileName"))
        if not name:
            return
        if not self._confirm_create_order_file():
            return
        if self._guard(lambda: self.session.create_profile(name), "ErrorCreatingProfile"):
            self.refresh_view()

    def duplicate_profile(self) -> None:
        source = self.session.selected_profile
        if not source:
            return
        name = dialogs.ask_text(
            self, tr("DuplicateProfileTitle"), tr("EnterDuplicateProfileName"), f"{source} (2)"
        )
        if name and self._guard(
            lambda: self.session.duplicate_profile(source, name), "ErrorDuplicatingProfile"
        ):
            self.refresh_view()

    def delete_profile(self) -> None:
        name = self.session.selected_profile
        if not name or not dialogs.confirm(self, tr("DeleteProfileConfirm", name)):
            return
        result: list[str | None] = []
        if not self._guard(lambda: result.append(self.session.delete_profile(name)), "ErrorDeletingProfile"):
            return
        next_profile = result[0] if result else None
        if next_profile is None and not self.session.profiles:
            self.session.load_profiles()
            next_profile = self.session.initial_profile_name()
        if next_profile:
            self._guard(
                lambda: self.session.apply_profile(next_profile, write_game_order=False),
                "ErrorLoadingProfile",
            )
        self.refresh_view()

    def save_profile(self) -> None:
        if not self._confirm_create_order_file():
            return
        if self._guard(self.session.save_profile, "ErrorSavingProfile"):
            self.status(tr("InfoModOrderSaved", self.session.selected_profile or ""))

    def sync_profile_from_order(self) -> None:
        if not self.session.selected_profile:
            return
        if not dialogs.confirm(self, tr("SyncProfileFromOrderConfirm"), tr("SyncProfileFromOrderText")):
            return
        if self._guard(self.session.sync_profile_from_game_order, "ErrorSavingProfile"):
            self.status(tr("StatusProfileSyncedFromOrder", self.session.selected_profile or ""))
            self.refresh_view()

    def export_profile(self) -> None:
        name = self.session.selected_profile
        if not name:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("ExportProfileText"),
            f"{name}.zip",
            "Profile zip (*.zip);;All files (*.*)",
        )
        if not path:
            return
        result: list[Path] = []
        if self._guard(lambda: result.append(self.session.export_profile(Path(path))), "ErrorSavingProfile"):
            self.status(tr("StatusProfileExported", str(result[0]) if result else path))

    def import_profile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("ImportProfileText"), "", "Profile zip (*.zip);;All files (*.*)"
        )
        if not path:
            return
        suggested = Path(path).stem
        name = dialogs.ask_text(self, tr("ImportProfileText"), tr("EnterProfileName"), suggested)
        if not name:
            return
        imported: list[ModProfile] = []
        if self._guard(
            lambda: imported.append(self.session.import_profile(Path(path), name)),
            "ErrorCreatingProfile",
        ):
            profile = imported[0] if imported else None
            if profile is not None:
                self.status(tr("StatusProfileImported", profile.profile_name))
                self.refresh_view()

    # ================================================================== categories
    def manage_categories(self) -> None:
        usage: dict[str, int] = {}
        for mod in self.session.mods:
            if mod.category_id:
                usage[mod.category_id] = usage.get(mod.category_id, 0) + 1
        dialog = CategoryManagerDialog(self, self.session.categories, usage)
        if dialog.exec() != CategoryManagerDialog.DialogCode.Accepted:
            return
        self._guard(lambda: self.session.save_categories(dialog.result_categories, dialog.reassign))
        self.refresh_view()

    def assign_category(self, mod: Mod) -> None:
        dialog = AssignCategoryDialog(
            self, self.session.categories, mod.category_id, self.session.create_category
        )
        if dialog.exec() == AssignCategoryDialog.DialogCode.Accepted:
            self.set_category(mod, dialog.category_id())

    def set_category(self, mod: Mod, category_id: str | None) -> None:
        self._guard(lambda: self.session.set_category(mod, category_id))
        self.refresh_view()

    # ================================================================== list operations
    def _search_changed(self, text: str) -> None:
        self.search = text
        self.refresh_view()

    def _compact_toggled(self, checked: bool) -> None:
        density = "compact" if checked else "comfortable"
        if self._updating or density == self.settings.ui_density:
            return
        self.settings.set_density(density)
        self.session.save_settings()
        self.refresh_view()

    def _category_filter_changed(self, index: int) -> None:
        if self._updating:
            return
        data = self.category_combo.itemData(index)
        self.category_filter = None if data is None else str(data)
        self.refresh_view()

    def cycle_sort(self) -> None:
        if self.search.strip():
            self.status(tr("ErrorSortingDisabled"))
            return
        self.sort_mode = next_sort_mode(self.sort_mode, bool(self.session.categories))
        self.refresh_view()

    def toggle_mod(self, mod: Mod) -> None:
        if self._mod_actions_blocked():
            self.refresh_view()
            return
        self._guard(lambda: self.session.set_enabled(mod, not mod.is_enabled))
        self.refresh_view()

    def set_all_enabled(self, enabled: bool) -> None:
        if self._mod_actions_blocked():
            return
        self._guard(lambda: self.session.set_all_enabled(enabled))
        self.refresh_view()

    def move_mod(self, mod: Mod, target: int) -> None:
        if self._mod_actions_blocked():
            return
        if not self.reorder_allowed:
            dialogs.warn(self, tr("ErrorActionNotAllowed"))
            return
        visible = self.visible()
        self._guard(lambda: self.session.move(mod, visible, target))
        self.refresh_view()

    def _drop_move(self, mod_id: str, target: int) -> None:
        mod = next((m for m in self.model.mods if m.id == mod_id), None)
        if mod is not None:
            QTimer.singleShot(0, lambda: self.move_mod(mod, target))

    def delete_mod(self, mod: Mod) -> None:
        if self._mod_actions_blocked() or mod.is_workshop_mod:
            return
        if self.settings.ask_on_delete:
            ok, dont_ask = dialogs.confirm_delete(self, mod.name)
            if not ok:
                return
            if dont_ask:
                self.settings.ask_on_delete = False
                self._save_settings()
        if self._guard(lambda: self.session.delete_mod(mod), "FailedToDeleteMod"):
            self.status(tr("StatusModDeleted", mod.name))
        self.refresh_view()

    def _row_action(self, name: str, mod: Mod, pos: QPoint) -> None:
        if name == "up":
            self.move_mod(mod, self.visible().index(mod) - 1)
        elif name == "down":
            self.move_mod(mod, self.visible().index(mod) + 1)
        elif name == "delete":
            self.delete_mod(mod)
        elif name == "folder":
            if mod.path is not None:
                self._open(mod.path)
            else:
                dialogs.error(self, tr("ErrorModFolderNotExists"))
        elif name == "more":
            self._mod_menu(mod).exec(pos)
        elif name == "update":
            self.update_mod(mod)

    def _context_menu_at(self, pos: QPoint) -> None:
        index = self.list_view.indexAt(pos)
        mod = self.model.mod_at(index.row()) if index.isValid() else None
        if mod is not None:
            if index not in self.list_view.selectionModel().selectedIndexes():
                self.list_view.setCurrentIndex(index)
            self._mod_menu(mod).exec(self.list_view.viewport().mapToGlobal(pos))

    def _mod_menu(self, mod: Mod) -> RoundedMenu:
        selected = self.selected_mods()
        if len(selected) > 1 and mod in selected:
            menu = RoundedMenu("", self)
            enable = menu.addAction(tr("ContextMenuEnableSelected", len(selected)))
            enable.triggered.connect(lambda: self.set_selected_enabled(selected, True))
            disable = menu.addAction(tr("ContextMenuDisableSelected", len(selected)))
            disable.triggered.connect(lambda: self.set_selected_enabled(selected, False))
            menu.addSeparator()
            category_menu = menu.add_submenu(tr("ContextMenuSetCategory"))
            category_menu.setEnabled(bool(self.session.categories))
            for category in self.session.categories:
                action = category_menu.addAction(category.name)
                action.triggered.connect(
                    lambda _=False, cid=category.id: self.set_selected_category(selected, cid)
                )
            clear = menu.addAction(tr("ContextMenuClearCategory"))
            clear.triggered.connect(lambda: self.set_selected_category(selected, None))
            details = menu.addAction(tr("ModDetailsTitle"))
            details.triggered.connect(lambda: self._show_details(mod))
            return menu

        def remember(action_id: str) -> None:
            remember_action(self.settings, action_id)
            self._save_settings()

        handlers = {
            "rename": lambda: self.rename_mod(mod),
            "note": lambda: self.change_note(mod),
            "version": lambda: self.override_version(mod),
            "mod_number": lambda: self.change_mod_number(mod),
            "category_dialog": lambda: self.assign_category(mod),
            "clear_category": lambda: self.set_category(mod, None),
            "set_category": lambda cid: self.set_category(mod, cid),
            "set_highlight": lambda color: self._set_highlight(mod, color),
            "separator": lambda: self._toggle_separator(mod),
            "ignore_conflicts": lambda: self._toggle_ignore(mod),
            "disable_losers": lambda: self._disable_conflict_losers(mod),
            "update_now": lambda: self.update_mod(mod),
            "update_check": lambda: self._toggle_update_checks(mod),
            "check_update": lambda: self.check_mod_update(mod),
            "endorse": lambda: self.endorse(mod),
            "website": lambda: self.visit_website(mod),
            "move_top": lambda: self.move_mod(mod, 0),
            "move_bottom": lambda: self.move_mod(mod, len(self.visible()) - 1),
            "move_pos": lambda: self.move_to_position(mod),
            "manifest": lambda: self.update_manifests([mod]),
            "author_file": lambda: self.edit_author_file(mod),
            "folder": lambda: self._row_action("folder", mod, QPoint()),
            "copy_name": lambda: self._copy_text(mod.id),
            "copy_path": lambda: self._copy_text(str(mod.path) if mod.path else ""),
            "delete": lambda: self.delete_mod(mod),
            "toggle_pin": lambda aid, checked: self._toggle_menu_pin(aid, checked),
        }
        return build_mod_menu(
            self,
            mod,
            settings=self.settings,
            categories=list(self.session.categories),
            workshop_allowed=self._workshop_allowed(mod),
            local=not mod.is_workshop_mod,
            reorder_allowed=self.reorder_allowed,
            in_conflict=any(mod.id in g.mod_ids for g in self.session.conflicts),
            handlers=handlers,
            on_action=remember,
        )

    def _toggle_menu_pin(self, action_id: str, pinned: bool) -> None:
        toggle_pin(self.settings, action_id, pinned)
        self._save_settings()

    def _disable_conflict_losers(self, mod: Mod) -> None:
        self._conflict_action("disable_losers", mod.id)
        self.refresh_view()

    def _selection_changed(self, *_args: object) -> None:
        self._refresh_bulk_bar()
        if self.settings.details_panel_visible:
            self.details_panel.set_mod(self._selected_mod())

    def _position_bulk_bar(self) -> None:
        if not getattr(self, "bulk_bar", None) or not self.bulk_bar.isVisible():
            return
        geo = self.list_view.geometry()
        margin = 8
        height = max(36, self.bulk_bar.sizeHint().height())
        self.bulk_bar.setGeometry(
            geo.x() + margin,
            geo.y() + margin,
            max(120, geo.width() - 2 * margin),
            height,
        )
        self.bulk_bar.raise_()

    def _refresh_bulk_bar(self) -> None:
        selected = self.selected_mods()
        multi = len(selected) > 1
        # While drag-selecting, the range briefly collapses to the anchor under the
        # cursor; keep the bar up until mouse release so it doesn't flicker.
        mouse_selecting = bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        show = multi or (mouse_selecting and self.bulk_bar.isVisible())
        self.bulk_bar.setVisible(show)
        if not show:
            return
        count = max(len(selected), 1)
        self.bulk_label.setText(tr("BulkBarSelected", count))
        self.bulk_enable.setText(tr("ContextMenuEnableSelected", count))
        self.bulk_disable.setText(tr("ContextMenuDisableSelected", count))
        self._position_bulk_bar()

    def _show_details(self, mod: Mod) -> None:
        self.settings.details_panel_visible = True
        self.details_panel.setVisible(True)
        self.details_panel.set_mod(mod)
        self._save_settings()

    def _show_details_for_selection(self) -> None:
        mod = self._selected_mod()
        if mod is not None:
            self._show_details(mod)

    def _hide_details_panel(self) -> None:
        self.settings.details_panel_visible = False
        self.details_panel.setVisible(False)
        self._save_settings()

    def save_profile_template(self) -> None:
        name = dialogs.ask_text(self, tr("SaveProfileTemplateText"), tr("EnterProfileName"))
        if not name:
            return
        renumber(self.session.mods)
        template = {
            "name": name.strip(),
            "active_mods": [m.id for m in self.session.mods if m.is_enabled],
            "load_order": [m.id for m in self.session.mods],
        }
        templates = [t for t in self.settings.profile_templates if t.get("name") != template["name"]]
        templates.append(template)
        self.settings.profile_templates = templates
        self._save_settings()
        self.status(tr("StatusProfileTemplateSaved", template["name"]))

    def apply_profile_template(self) -> None:
        templates = list(self.settings.profile_templates)
        if not templates:
            dialogs.info(self, tr("ProfileTemplatesEmpty"))
            return
        names = [str(t.get("name", "")) for t in templates]
        choice = dialogs.ask_text(self, tr("ApplyProfileTemplateText"), tr("EnterProfileName"), names[0])
        if not choice:
            return
        template = next((t for t in templates if str(t.get("name", "")) == choice.strip()), None)
        if template is None:
            dialogs.warn(self, tr("ProfileTemplateMissing", choice))
            return
        active = {str(x) for x in template.get("active_mods", [])}
        order = [str(x) for x in template.get("load_order", [])]

        def apply() -> None:
            self.session.reorder(order)
            enable = [m for m in self.session.mods if m.id in active and not m.is_enabled]
            disable = [m for m in self.session.mods if m.id not in active and m.is_enabled]
            if enable:
                self.session.set_enabled_many(enable, True)
            if disable:
                self.session.set_enabled_many(disable, False)

        if self._guard(apply):
            self.refresh_view()
            self.status(tr("StatusProfileTemplateApplied", choice.strip()))

    def _copy_text(self, text: str) -> None:
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.status(tr("StatusCopiedClipboard"))

    # ================================================================== per-mod edits
    def rename_mod(self, mod: Mod) -> None:
        name = dialogs.ask_text(self, tr("TitleChangeModName"), tr("EnterModName"), mod.name)
        if not name or not name.strip() or name.strip() == mod.name:
            return
        rename_id = (
            self.settings.enable_file_renaming
            and not mod.is_workshop_mod
            and dialogs.confirm(self, tr("RenameModIdPrompt"))
            and dialogs.confirm(self, tr("RenameModIdConfirmPrompt"))
        )
        action = (
            (lambda: self.session.rename_id(mod, name))
            if rename_id
            else (lambda: self.session.rename_display(mod, name))
        )
        if self._guard(action):
            self.status(tr("ModNameUpdated", mod.name))
        self.refresh_view()

    def change_note(self, mod: Mod) -> None:
        note = dialogs.ask_multiline(self, tr("TitleChangeModNote"), tr("PromptEnterNote"), mod.note)
        if note is not None:
            self._guard(lambda: self.session.set_note(mod, note))
            self.refresh_view()

    def override_version(self, mod: Mod) -> None:
        version = dialogs.ask_text(self, tr("SetModVersionTitle"), tr("EnterModVersion"), mod.version)
        if version is not None:
            self._guard(lambda: self.session.set_custom_version(mod, version))
            self.refresh_view()

    def change_mod_number(self, mod: Mod) -> None:
        number = dialogs.ask_int(
            self,
            tr("TitleChangeModNumber"),
            tr("PromptChangeModNumber"),
            max(mod.mod_number, 1),
            1,
            2**31 - 1,
        )
        if number is not None:
            self._guard(lambda: self.session.set_mod_number(mod, number))

    def move_to_position(self, mod: Mod) -> None:
        visible = self.visible()
        position = dialogs.ask_int(
            self,
            tr("MoveToPositionTitle"),
            tr("MoveToPositionPrompt"),
            visible.index(mod) + 1,
            1,
            len(visible),
        )
        if position is not None:
            self.move_mod(mod, position - 1)

    def _set_highlight(self, mod: Mod, color: object) -> None:
        self._guard(lambda: self.session.set_highlight(mod, color))  # type: ignore[arg-type]
        self.refresh_view()

    def _toggle_separator(self, mod: Mod) -> None:
        self._guard(lambda: self.session.toggle_separator(mod))
        self.refresh_view()

    def _toggle_ignore(self, mod: Mod) -> None:
        self._guard(lambda: self.session.set_ignored_in_conflicts(mod, not mod.ignored_in_conflict_detector))

    def _toggle_update_checks(self, mod: Mod) -> None:
        self._guard(lambda: self.session.toggle_update_checks(mod))

    def update_all_manifests(self) -> None:
        if self._mod_actions_blocked():
            return
        if self.session.install is None:
            dialogs.error(self, tr("ErrorGameInstallationNotFound"))
            return
        version = self._ensure_game_version()
        if version is None:
            return
        if self._confirm(tr("UpdateAllManifestsMessage", version)):
            self.update_manifests(list(self.session.mods), version)

    def _ensure_game_version(self) -> str | None:
        """Return a usable game version, prompting + saving a manual override when needed."""
        version = self.session.resolved_game_version()
        if is_usable_game_version(version):
            return version
        game = self.session.game
        if game is None:
            dialogs.error(self, tr("CouldNotDetectGameVersion"))
            return None
        suggested = (self.settings.game_version_override(game) or "").strip()
        entered = dialogs.ask_text(self, tr("SetGameVersionTitle"), tr("EnterGameVersionPrompt"), suggested)
        if entered is None:
            return None
        text = entered.strip()
        if not is_usable_game_version(text):
            dialogs.error(self, tr("CouldNotDetectGameVersion"))
            return None
        self.settings.set_game_version_override(game, text)
        self.session.save_settings()
        self.refresh_view()
        return text

    def update_manifests(self, mods: list[Mod], version: str | None = None) -> None:
        result: list[int] = []
        if self._guard(lambda: result.append(self.session.update_manifest_game_version(mods, version))):
            self.status(tr("UpdatedManifestsCount", result[0]))
        self.refresh_view()

    # ================================================================== install
    def add_mod(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, tr("ButtonAddMod"), "", f"{tr('SelectArchivesFilter')} ({ARCHIVE_FILTER})"
        )
        self.install_paths([Path(f) for f in files])

    def add_mod_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("AddModFolder"))
        if folder:
            self.install_paths([Path(folder)])

    def install_paths(self, paths: list[Path]) -> None:
        if self.session.install is None or self._mod_actions_blocked():
            return
        before = len(self._install_queue)
        for path in paths:
            if path.is_dir():
                self._install_queue.append((path, -1, False))
            elif is_supported_archive(path):
                if path.suffix.lower() == ".rar" and not rar_support_available():
                    dialogs.error(self, tr("RarUnsupported"))
                    continue
                number = extract_mod_number(path.stem)
                if number == -1:
                    number = author_nexus_id(path) or -1
                if number == -1:
                    asked = dialogs.ask_int(
                        self, tr("TitleModNumber"), tr("PromptEnterModNumber"), 1, 1, 2**31 - 1
                    )
                    if asked is None:
                        continue
                    number = asked
                self._install_queue.append((path, number, False))
            else:
                dialogs.error(self, f"{tr('StatusModInstallFailed')}: {path.name}")
        added = len(self._install_queue) - before
        if added:
            self._install_total = (0 if before == 0 else self._install_total) + added
        if self._install_queue and not self.tasks.busy:
            self._install_next()

    def _install_next(self) -> None:
        if not self._install_queue:
            self._install_total = 0
            return
        remaining = len(self._install_queue)
        total = max(self._install_total, remaining)
        done_count = total - remaining + 1
        path, number, generate = self._install_queue.pop(0)
        self.status(
            tr(
                "StatusInstallingProgress",
                done_count,
                total,
                path.name,
            )
        )

        def work() -> InstallResult:
            if path.is_dir():
                return self.session.install_folder(path)
            return self.session.install_archive(path, number, generate)

        def done(result: InstallResult) -> None:
            if result.status is InstallStatus.INVALID_MANIFEST and not generate and not path.is_dir():
                if dialogs.confirm(self, tr("InvalidManifestPrompt"), tr("InvalidManifestTitle")):
                    self._install_queue.insert(0, (path, number, True))
            elif result.status is InstallStatus.INSTALLED and result.mod is not None:
                self.status(tr("StatusModAdded", result.mod.name, result.mod.version))
                self._show_install_hints(result.mod)
            else:
                self.status(tr("StatusModInstallFailed"))
                dialogs.error(
                    self,
                    f"{tr('StatusModInstallFailed')}: {path.name}\n\n{result.message or result.status.name}",
                )
            self.refresh_view()
            QTimer.singleShot(0, self._install_next)

        def failed(exc: BaseException) -> None:
            self._task_failed(exc, "StatusModInstallFailed")
            QTimer.singleShot(0, self._install_next)

        self.tasks.run(work, done, failed)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and self.session.install is not None:
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            QTimer.singleShot(0, lambda: self.install_paths(paths))

    # ================================================================== game launch
    def _refresh_game_running(self) -> None:
        install = self.session.install
        running = False
        if install is not None:
            try:
                running = is_game_running(install)
            except Exception as exc:  # process enumeration must never break the UI
                log.debug("Game process check failed: %s", exc)
        self._game_running = running
        self.start_button.setEnabled(install is not None and not self.tasks.busy)
        self.start_button.setText(tr("ButtonStopGame") if running else tr("ButtonStartGame"))
        self.start_button.setToolTip(tr("GameRunningTooltip") if running else "")
        for widget in (
            self.add_button,
            self.enable_all_button,
            self.disable_all_button,
            self.update_manifests_button,
            self.import_order_button,
            self.apply_order_button,
            self.revert_order_button,
        ):
            widget.setEnabled(not running)
        self.game_running_pill.setVisible(running)
        if running:
            self.game_overlay.show_overlay(tr("GameRunningOverlayText"), tr("ButtonStopGame"))
            self.list_view.setEnabled(False)
        else:
            self.game_overlay.hide()
            self.list_view.setEnabled(True)
        self._refresh_tray(running)

    def _mod_actions_blocked(self) -> bool:
        """True while the game runs: overlay is the signal — no toast/popup."""
        return self._game_running

    def _start_or_stop_game(self) -> None:
        if self._game_running:
            self.stop_game()
        else:
            self.start_game()

    def stop_game(self) -> None:
        install = self.session.install
        if install is None or not self._game_running:
            return
        if not dialogs.confirm(self, tr("StopGameConfirm"), tr("ButtonStopGame")):
            return
        try:
            stopped = stop_game(install)
        except Exception as exc:
            log.debug("Stopping the game failed: %s", exc)
            stopped = False
        self.status(tr("StatusGameStopped") if stopped else tr("StatusFailedToStopGame"))
        QTimer.singleShot(600, self._refresh_game_running)

    def start_game(self) -> None:
        install = self.session.install
        if install is None:
            if not self._recover_missing_install():
                dialogs.error(self, tr("ErrorGameInstallationNotFound"))
            return
        if path_volume_missing(install.root_path) or not install.executable_path.is_file():
            if not self._recover_missing_install():
                return
            install = self.session.install
            if install is None:
                return
        self._refresh_game_running()
        if self._game_running:
            self.status(tr("ButtonGameRunning"))
            dialogs.info(self, tr("GameAlreadyRunning"))
            return
        if self.session.order_dirty:
            if not self._guard(self.session.apply_pending_order, "ErrorSavingModOrder"):
                return
            self.refresh_view()
        elif not self._guard(self.session.save_mod_order):
            return
        self.status(tr("StatusStartingGame"))
        try:
            result = launch_game(
                install,
                self.settings.game_launch_args,
                self.settings.is_dev_mode,
                via_store=self.settings.launch_via_store_for(install.game),
            )
        except (LaunchError, OSError) as exc:
            self.status(tr("StatusFailedToStartGame"))
            if self._is_missing_volume_error(exc):
                self._recover_missing_install()
            else:
                dialogs.error(self, tr("FailedToStartGame", exc))
            return
        self.status(tr("StatusGameStarted"))
        QTimer.singleShot(600, self._refresh_game_running)
        if not result.arguments_applied and result.method.startswith("steam"):
            self._notice("SteamUrlNoArgs")
        elif not result.arguments_applied and result.method == "epic":
            self._notice("EpicLaunchArgsHint")

    @staticmethod
    def _is_missing_volume_error(exc: BaseException) -> bool:
        if isinstance(exc, FileNotFoundError):
            return True
        if isinstance(exc, OSError):
            winerror = getattr(exc, "winerror", None)
            if winerror in (3, 15, 21):  # path not found / no volume / not ready
                return True
            text = str(exc).casefold()
            return "device" in text or "volume" in text or "does not exist" in text
        return False

    def _recover_missing_install(self) -> bool:
        """Ask the user to browse or re-detect when a saved path's drive is gone."""
        game = self.session.game
        if game is None:
            return False
        saved = self.settings.game_path(game) or "?"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("MissingInstallTitle"))
        box.setText(tr("MissingInstallMessage", saved))
        browse = box.addButton(tr("MissingInstallBrowse"), QMessageBox.ButtonRole.AcceptRole)
        redetect = box.addButton(tr("MissingInstallRedetect"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(tr("MissingInstallKeep"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is browse:
            path, _ = QFileDialog.getOpenFileName(
                self, tr("SelectGameExecutable"), "", f"{EXECUTABLE_NAME} ({EXECUTABLE_NAME})"
            )
            if not path:
                return False
            try:
                self.session.set_manual_install(game, Path(path))
            except SessionError as exc:
                dialogs.error(self, str(exc))
                return False
            self.load_game(game)
            return True
        if clicked is redetect:
            self.settings.set_game_path(game, "")
            self.session.save_settings()
            self.session.detect_games()
            if self.session.installs.get(game) is not None:
                self.load_game(game)
                return True
            dialogs.error(self, tr("ErrorGameInstallationNotFound"))
            return False
        return False

    # ================================================================== conflicts
    def scan_conflicts(self, then_show: bool = False) -> None:
        if self._scan_cancel is not None or self.session.install is None:
            return
        cancel = threading.Event()
        self._scan_cancel = cancel
        self.scan_progress.setValue(0)
        self.scan_row.show()
        self._refresh_conflict_button()

        def work(progress: Callable[[object], None]) -> list[ConflictGroup]:
            return self.session.scan_conflicts(lambda value: progress(value), cancel)

        def finish() -> None:
            self._scan_cancel = None
            self.scan_row.hide()
            self._refresh_conflict_button()

        def done(conflicts: list[ConflictGroup]) -> None:
            finish()
            self.refresh_view()
            if conflicts:
                self.status(tr("ConflictsDetected", len(conflicts)))
            elif then_show:
                self.status(tr("ConflictCheckerEmpty"))
            if then_show and conflicts:
                self._show_conflict_dialog()

        def failed(exc: BaseException) -> None:
            finish()
            if isinstance(exc, ScanCancelled):
                self.status(tr("ConflictScanCanceled"))
            else:
                self._task_failed(exc)

        self.tasks.run(
            work, done, failed, lambda value: self.scan_progress.setValue(int(value)), serial=False
        )  # type: ignore[call-overload]

    def cancel_scan(self) -> None:
        if self._scan_cancel is not None:
            self._scan_cancel.set()

    def _refresh_conflict_button(self) -> None:
        count = len(self.session.conflicts)
        scanning = self._scan_cancel is not None
        self.conflicts_button.setEnabled(self.session.install is not None and not scanning)
        if scanning:
            self.conflicts_button.setToolTip(tr("ConflictScanInProgress"))
        elif count:
            self.conflicts_button.setToolTip(tr("ConflictsDetected", count))
        else:
            self.conflicts_button.setToolTip(tr("ConflictCheckerScanTooltip"))

    def show_conflicts(self) -> None:
        """Scan (or re-scan) then open the dialog — works even before auto-scan finishes."""
        self.scan_conflicts(then_show=True)

    def _conflict_action(self, action: str, mod_id: str) -> tuple[list[ConflictGroup], list[Mod]]:
        mod = next((m for m in self.session.mods if m.id == mod_id), None)
        if mod is None:
            return list(self.session.conflicts), list(self.session.mods)
        if action == "disable_losers":
            group = next((g for g in self.session.conflicts if mod_id in g.mod_ids), None)
            if group is not None:
                losers = [
                    m
                    for m in self.session.mods
                    if m.id in group.mod_ids[:-1] and m.is_enabled and not m.is_workshop_mod
                ]
                self._guard(lambda: self.session.set_enabled_many(losers, False))
        elif action == "disable":
            self._guard(lambda: self.session.set_enabled(mod, False))
        elif action == "win":
            self._guard(lambda: self.session.move(mod, list(self.session.mods), len(self.session.mods) - 1))
        elif action == "ignore":
            self._guard(lambda: self.session.set_ignored_in_conflicts(mod, True))
        elif action == "folder" and mod.path is not None:
            self._open(mod.path)
        self.refresh_view()
        if action == "folder":
            return list(self.session.conflicts), list(self.session.mods)
        try:
            conflicts = self.session.scan_conflicts()
        except Exception as exc:
            log.debug("Conflict rescan failed: %s", exc)
            return list(self.session.conflicts), list(self.session.mods)
        self.refresh_view()
        return conflicts, list(self.session.mods)

    def _show_conflict_dialog(self) -> None:
        names = {m.id: m.name for m in self.session.mods}
        workshop = {m.id for m in self.session.mods if m.is_workshop_mod}
        ConflictDialog(
            self,
            self.session.conflicts,
            names,
            workshop,
            actions=ConflictActions(self._conflict_action),
            mods=list(self.session.mods),
        ).exec()
        self.refresh_view()

    # ================================================================== Nexus
    def _startup_online_checks(self) -> None:
        if self.ctx.nexus.is_logged_in:
            self.tasks.run(
                self.ctx.nexus.refresh, lambda _: self._after_account_refresh(), lambda _e: None, serial=False
            )
        if self.settings.enable_update_notifications:
            self.tasks.run(check_for_app_update, self._app_update_found, lambda _e: None, serial=False)
        QTimer.singleShot(ENDORSE_PROMPT_DELAY_MS, self.maybe_ask_for_endorsement)

    def _after_account_refresh(self) -> None:
        self._refresh_account()
        if self.settings.enable_update_notifications and self.ctx.nexus.is_logged_in:
            self.check_all_updates(quiet=True)

    def check_app_update(self) -> None:
        if not self.online:
            dialogs.info(self, tr("UpdateCheckNoUpdate", __version__))
            return
        self.status(tr("UpdateCheckInProgress"))
        self.tasks.run(
            check_for_app_update,
            lambda update: (
                self._app_update_found(update)
                if update is not None
                else dialogs.info(self, tr("UpdateCheckNoUpdate", __version__))
            ),
            lambda _e: dialogs.info(self, tr("UpdateCheckNoUpdate", __version__)),
            serial=False,
        )

    def _app_update_found(self, update: AppUpdate | None) -> None:
        if update is None:
            return
        self._app_update_offered = True
        kind = detect_install_kind()
        if kind.supported:
            if dialogs.confirm(
                self, tr("SelfUpdateAvailable", update.latest_version), tr("UpdateAvailableTitle")
            ):
                self._start_self_update(update.latest_version, kind)
            return
        if dialogs.confirm(self, tr("AppUpdateAvailable", update.latest_version)):
            self._open_url(manager_page(self.session.game))

    def _start_self_update(self, version: str, kind: InstallKind) -> None:
        self.status_progress.setValue(0)
        self.status_progress.show()
        self.status(tr("SelfUpdateDownloading", version))

        def progress(value: object) -> None:
            self.status_progress.setValue(int(value))  # type: ignore[arg-type]

        def done(apply_update: object) -> None:
            self.status_progress.hide()
            self.status(tr("SelfUpdateInstalling"))
            try:
                apply_update()  # type: ignore[operator]
            except Exception as exc:
                dialogs.error(self, tr("SelfUpdateFailed", exc))
                return
            self.close()
            QApplication.quit()

        def failed(exc: BaseException) -> None:
            self.status_progress.hide()
            self.status(tr("UpdateInstallFailed"))
            dialogs.error(self, tr("SelfUpdateFailed", exc))

        self.tasks.run(
            lambda report: prepare_update(version, kind, lambda value: report(value)),
            done,
            failed,
            progress,
            serial=False,
        )

    def maybe_ask_for_endorsement(self) -> None:
        """Ask once, after regular use, whether the user wants to endorse the manager."""
        if self._app_update_offered or not should_ask_for_endorsement(self.settings, date.today()):
            return
        game = self.session.game or GameType.KCD2
        if not self.ctx.nexus.is_logged_in:
            self._ask_for_endorsement(game, already_endorsed=False)
            return
        self.tasks.run(
            lambda: self.ctx.nexus.client.has_endorsed(game.nexus_domain, MANAGER_MOD_NUMBERS[game]),
            lambda done: self._ask_for_endorsement(game, already_endorsed=bool(done)),
            lambda _exc: self._ask_for_endorsement(game, already_endorsed=False),
            serial=False,
        )

    def _ask_for_endorsement(self, game: GameType, already_endorsed: bool) -> None:
        if not already_endorsed and QApplication.activeModalWidget() is not None:
            return
        self.settings.endorse_prompt_done = True
        self.session.save_settings()
        if already_endorsed:
            return
        logged_in = self.ctx.nexus.is_logged_in
        message = tr("EndorsePromptLoggedIn" if logged_in else "EndorsePromptBrowser")
        if not self._confirm(message, tr("EndorsePromptTitle")):
            return
        page = manager_page(game)
        if not logged_in:
            self._open_url(page)
            return

        def failed(exc: BaseException) -> None:
            log.info("Endorsing the manager failed: %s", type(exc).__name__)
            dialogs.info(self, tr("EndorseFailedOpenPage"))
            self._open_url(page)

        self.tasks.run(
            lambda: self.ctx.nexus.client.endorse(game.nexus_domain, MANAGER_MOD_NUMBERS[game]),
            lambda _: dialogs.info(self, tr("EndorseThanks")),
            failed,
            serial=False,
        )

    def login(self) -> None:
        cancel = threading.Event()
        busy = BusyDialog(self, tr("MenuLogin"), tr("NexusLoginWaiting"))
        busy.cancelled.connect(cancel.set)

        def done(user: object) -> None:
            busy.accept()
            self._refresh_account()
            self.status(tr("InfoLoggedInAs", self.ctx.nexus.username))
            if not self.ctx.credentials.is_secure:
                self._notice("InsecureCredentialWarning", kind="warning")

        def failed(exc: BaseException) -> None:
            busy.accept()
            if not isinstance(exc, SsoCancelled):
                self._task_failed(exc)

        self.tasks.run(lambda: self.ctx.nexus.login(open_url, cancel), done, failed, serial=False)
        busy.exec()

    def logout(self) -> None:
        self.ctx.nexus.logout()
        self._refresh_account()
        self.status(tr("InfoNotLoggedIn"))

    def _require_nexus(self, mod: Mod) -> bool:
        if not self.ctx.nexus.is_logged_in:
            dialogs.error(self, tr("ErrorNexusApiKeyMissing"))
            return False
        if mod.mod_number <= 0:
            dialogs.error(self, tr("UpdateCheckNoModNumber"))
            return False
        return True

    def check_all_updates(self, quiet: bool = False) -> None:
        if not self.ctx.nexus.is_logged_in or self.session.game is None:
            if not quiet:
                dialogs.error(self, tr("ErrorNexusApiKeyMissing"))
            return
        self.status(tr("UpdateCheckInProgress"))

        def done(summary: UpdateCheckSummary) -> None:
            if summary.rate_limited:
                self.refresh_view()
                self.status(tr("UpdatesCheckRateLimited"))
                return
            count = len(summary.updates)
            if count:
                self._show_updates_filter()
            else:
                self.refresh_view()
            self.status(tr("ModUpdatesAvailable", count))
            if count and self.settings.enable_update_notifications:
                self._notify_updates(count)

        self.tasks.run(self.session.check_all_updates, done, lambda e: self._task_failed(e), serial=False)

    def _show_updates_filter(self) -> None:
        """Focus the mod list on mods that have an update ready."""
        self._show_from_tray()
        index = self.quick_filter_combo.findData(QuickFilter.UPDATES)
        if index < 0:
            self.quick_filter = QuickFilter.UPDATES
            self.refresh_view()
            return
        if self.quick_filter_combo.currentIndex() != index:
            self.quick_filter_combo.setCurrentIndex(index)
        else:
            self.quick_filter = QuickFilter.UPDATES
            self.refresh_view()

    def check_mod_update(self, mod: Mod) -> None:
        if not self._require_nexus(mod):
            return
        self.status(tr("UpdateCheckInProgress"))

        def done(latest: str | None) -> None:
            self.refresh_view()
            self.status(tr("StatusReady"))
            if latest:
                self.update_mod(mod)
            else:
                dialogs.info(self, tr("UpdateCheckNoUpdate", mod.version))

        def failed(exc: BaseException) -> None:
            self.status(tr("StatusReady"))
            if isinstance(exc, NexusRateLimited):
                dialogs.warn(self, tr("UpdatesCheckRateLimited"))
            else:
                dialogs.error(self, tr("UpdateCheckError", exc))

        self.tasks.run(lambda: self.session.check_mod_update(mod), done, failed, serial=False)

    def update_mod(self, mod: Mod) -> None:
        game = self.session.game
        if game is None or not self._require_nexus(mod):
            return
        if not self.ctx.nexus.is_premium or mod.is_workshop_mod:
            self._open_url(mod_files_page_url(game.nexus_domain, mod.mod_number))
            return
        if not self._confirm(
            tr("UpdateAvailableMessage", mod.latest_version or "?"), tr("ConfirmUpdateTitle")
        ):
            return
        self.status(tr("UpdateInstalling"))
        self.status_progress.setValue(0)
        self.status_progress.show()

        def progress(value: object) -> None:
            done_bytes, total = value  # type: ignore[misc]
            if total:
                self.status_progress.setValue(int(done_bytes * 100 / total))

        def work(report: Callable[[object], None]) -> None:
            self.session.install_update(mod, lambda d, t: report((d, t)))

        def done(_: object) -> None:
            self.status_progress.hide()
            self.status(tr("UpdateInstalledSuccess", mod.name))
            self.refresh_view()

        def failed(exc: BaseException) -> None:
            self.status_progress.hide()
            self.status(tr("UpdateInstallFailed"))
            if isinstance(exc, NexusPremiumRequired):
                self._open_url(mod_files_page_url(game.nexus_domain, mod.mod_number))
            elif isinstance(exc, NexusError):
                dialogs.error(self, f"{tr('UpdateDownloadLinkFailed')}\n\n{exc}")
            else:
                dialogs.error(self, f"{tr('UpdateInstallFailed')}\n\n{exc}")

        self.tasks.run(work, done, failed, progress)

    def _confirm(self, message: str, title: str | None = None, *, critical: bool = False) -> bool:
        """Confirm unless Quiet Mode skips non-critical prompts."""
        if self.settings.quiet_mode and not critical:
            return True
        return dialogs.confirm(self, message, title)

    def endorse(self, mod: Mod) -> None:
        game = self.session.game
        if game is None or not self._require_nexus(mod):
            return
        self.tasks.run(
            lambda: self.ctx.nexus.client.endorse(game.nexus_domain, mod.mod_number),
            lambda _: dialogs.info(self, tr("EndorseSuccess")),
            lambda exc: dialogs.error(self, str(exc)),
            serial=False,
        )

    def visit_website(self, mod: Mod) -> None:
        game = self.session.game
        if game is None:
            return
        if mod.mod_number <= 0:
            dialogs.error(self, tr("ErrorModNumberMissing"))
            return
        self._open_url(mod_page_url(game.nexus_domain, mod.mod_number))

    # ================================================================== settings
    def open_settings(self) -> None:
        hooks = SettingsHooks(
            save=self._save_settings,
            theme_changed=lambda _dark: self.apply_theme(),
            mod_order_changed=self._apply_mod_order_setting,
            set_executable=self._set_executable,
            ignored_mods=lambda: [m for m in self.session.mods if m.ignored_in_conflict_detector],
            unignore=lambda mod: self.session.set_ignored_in_conflicts(mod, False),
            create_backup=self.create_backup,
            language_changed=self._language_changed,
            view_changed=self.refresh_view,
            open_backups=self._open_backups,
            open_safety=self._open_safety,
            hotkeys_changed=self._rebuild_shortcuts,
            presets_changed=self._rebuild_preset_menu,
        )
        SettingsDialog(self, self.settings, self.session.installs, hooks).exec()
        self.dev_mode_toggle.blockSignals(True)
        self.dev_mode_toggle.setChecked(self.settings.is_dev_mode)
        self.dev_mode_toggle.blockSignals(False)
        if self.session.game is not None:
            self.settings.set_launch_via_store_for(self.session.game, self.settings.launch_via_store)
        self._sync_store_launch_toggle()
        self._rebuild_shortcuts()
        self._rebuild_preset_menu()
        self.refresh_view()

    def _rebuild_shortcuts(self) -> None:
        for shortcut in self._shortcuts:
            shortcut.setParent(None)
        self._shortcuts.clear()

        def bind(sequence: str, slot: Callable[[], None], fallback: str) -> None:
            key = QKeySequence(sequence) if sequence else QKeySequence(fallback)
            if key.isEmpty():
                key = QKeySequence(fallback)
            shortcut = QShortcut(key, self)
            shortcut.activated.connect(slot)
            self._shortcuts.append(shortcut)

        bind(self.settings.hotkey_apply, self.apply_pending_order, "Ctrl+S")
        bind(self.settings.hotkey_revert, self.revert_pending_order, "Ctrl+Z")
        bind(self.settings.hotkey_settings, self.open_settings, "Ctrl+,")
        self.settings_action.setShortcut(QKeySequence(self.settings.hotkey_settings or "Ctrl+,"))

    def _rebuild_preset_menu(self) -> None:
        if not hasattr(self, "preset_button"):
            return
        menu = RoundedMenu("", self.preset_button)
        for preset in self.settings.ensure_launch_presets():
            name = str(preset.get("name", ""))
            args = str(preset.get("args", ""))
            dev = bool(preset.get("dev_mode", False))
            menu.addAction(name, lambda a=args, d=dev: self.apply_launch_preset(a, d))
        self.preset_button.setMenu(menu)

    def _choose_profile_color(self) -> None:
        name = self.session.selected_profile
        if not name or self.session.game is None:
            return
        menu = RoundedMenu("", self)
        clear = menu.addAction(tr("ProfileColorClear"))
        clear.triggered.connect(lambda: self._set_profile_color(None))
        menu.addSeparator()
        for color in PROFILE_BADGE_COLORS:
            action = menu.addAction(color)
            action.triggered.connect(lambda _=False, c=color: self._set_profile_color(c))
        menu.exec(self.profile_badge.mapToGlobal(self.profile_badge.rect().bottomLeft()))

    def _set_profile_color(self, color: str | None) -> None:
        name = self.session.selected_profile
        if not name or self.session.game is None:
            return
        profile = self.session.profile_store.load(self.session.game, name)
        if profile is None:
            return
        if color:
            profile.extra["BadgeColor"] = color
        else:
            profile.extra.pop("BadgeColor", None)
        self.session.profile_store.save(self.session.game, profile)
        self._refresh_profile_badge()

    def _open_safety(self) -> None:
        path = self.ctx.paths.safety_dir
        path.mkdir(parents=True, exist_ok=True)
        self._open(path)

    def _open_backups(self) -> None:
        if self.session.install is None:
            return
        folder = self.session.mods_dir.parent / BACKUP_ROOT_NAME
        if folder.is_dir():
            self._open(folder)
        else:
            dialogs.info(self, tr("SettingsNoBackups"))

    def _set_executable(self, game: GameType, path: Path) -> GameInstall:
        install = self.session.set_manual_install(game, path)
        if game is self.session.game:
            QTimer.singleShot(0, lambda: self.load_game(game))
        return install

    def _apply_mod_order_setting(self, enabled: bool) -> bool:
        if self.session.install is None:
            return True
        try:
            self.ctx.order_files.apply_setting(enabled, self.session.mods_dir)
            self.session.save_mod_order()
        except OSError as exc:
            dialogs.error(self, str(exc))
            return False
        return True

    def create_backup(self) -> None:
        if self.session.install is None:
            return

        def done(path: Path | None) -> None:
            if path is not None:
                self.status(tr("BackupCreated", path))
                dialogs.info(self, tr("BackupCreated", path))

        self.tasks.run(self.session.create_backup, done, lambda e: self._task_failed(e))

    def _language_changed(self, _language: str) -> None:
        if dialogs.confirm(self, tr("DialogMessageLanguageChanged"), tr("DialogTitleLanguageChanged")):
            self.restart_requested = True
            QTimer.singleShot(0, self._close_for_restart)

    def _close_for_restart(self) -> None:
        for widget in QApplication.topLevelWidgets():
            if widget is not self and widget.isVisible() and widget.isModal():
                widget.close()
        self.close()

    # ================================================================== tray & notifications
    def _setup_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self.windowIcon() or QIcon(), self)
        tray.setToolTip(f"KCD Mod Manager {__version__}")
        menu = RoundedMenu("", self)
        menu.addAction(tr("TrayShowWindow"), self._show_from_tray)
        menu.addAction(tr("ButtonStopGame"), self.stop_game)
        menu.addSeparator()
        menu.addAction(tr("SettingsClose"), self.close)
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        tray.messageClicked.connect(self._tray_message_clicked)
        self.tray = tray

    def _tray_message_clicked(self) -> None:
        action = self._tray_message_action
        self._tray_message_action = None
        if action is not None:
            action()
        else:
            self._show_from_tray()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_from_tray()

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _refresh_tray(self, running: bool) -> None:
        tray = getattr(self, "tray", None)
        if tray is None:
            return
        if running:
            tray.setToolTip(tr("TrayGameRunning"))
            if not tray.isVisible():
                tray.show()
            self._tray_for_game = True
        elif self._tray_for_game:
            tray.hide()
            self._tray_for_game = False
            tray.setToolTip(f"KCD Mod Manager {__version__}")

    def _notify_updates(self, count: int) -> None:
        tray = getattr(self, "tray", None)
        if tray is None or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        was_visible = tray.isVisible()
        if not was_visible:
            tray.show()
        self._tray_message_action = self._show_updates_filter
        tray.showMessage(
            tr("NotificationModUpdatesTitle"),
            tr("ModUpdatesAvailable", count),
            QSystemTrayIcon.MessageIcon.Information,
            5000,
        )
        if not was_visible and not self._tray_for_game:
            QTimer.singleShot(6000, lambda: tray.hide() if not self._tray_for_game else None)
