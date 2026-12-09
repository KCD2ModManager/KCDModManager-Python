"""Settings window. Like the original, every change is applied and saved immediately."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from kcd_mod_manager import __version__
from kcd_mod_manager.application.settings import (
    CONFLICT_FILTER_MODES,
    DOUBLE_CLICK_ACTIONS,
    FONT_SCALES,
    SUPPORTED_LANGUAGES,
    UI_DENSITIES,
    AppSettings,
    default_launch_presets,
)
from kcd_mod_manager.application.setup_guide import recommended_accent_swatches
from kcd_mod_manager.domain.models import GameInstall, GameType, Mod
from kcd_mod_manager.i18n import LANGUAGE_NAMES, tr
from kcd_mod_manager.ui import dialogs, icons
from kcd_mod_manager.ui.theme import current_palette
from kcd_mod_manager.ui.widgets import Card, ToggleSwitch, footer_bar, label, secondary_button

MOD_ID_ROLE = Qt.ItemDataRole.UserRole


@dataclass(slots=True)
class SettingsHooks:
    save: Callable[[], None]
    theme_changed: Callable[[bool], None]
    mod_order_changed: Callable[[bool], bool]
    """Apply the order-file setting now; returns False (and reports) if it failed."""
    set_executable: Callable[[GameType, Path], GameInstall]
    ignored_mods: Callable[[], list[Mod]]
    unignore: Callable[[Mod], None]
    create_backup: Callable[[], None]
    language_changed: Callable[[str], None]
    view_changed: Callable[[], None]
    open_backups: Callable[[], None] | None = None
    open_safety: Callable[[], None] | None = None
    hotkeys_changed: Callable[[], None] | None = None
    presets_changed: Callable[[], None] | None = None


class SettingRow(Card):
    """A card with an optional glyph, a title, a one-line description and a control on the right."""

    def __init__(
        self,
        title: str,
        description: str = "",
        control: QWidget | None = None,
        icon_name: str | None = None,
    ) -> None:
        super().__init__()
        self.setMinimumHeight(64)
        self._icon_name = icon_name
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(14)
        # Children get ``self`` as parent up front: setVisible() on a parentless widget opens a window.
        self.icon = QLabel(self)
        self.icon.setFixedSize(20, 20)
        self.icon.setVisible(icon_name is not None)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title = label(title, "cardTitle", self, wrap=True)
        text.addWidget(self.title)
        self.description = label(description, "cardDescription", self, wrap=True)
        self.description.setVisible(bool(description))
        text.addWidget(self.description)
        layout.addLayout(text, 1)
        if control is not None:
            # Never squeeze controls below their text width (DE labels were clipping out of buttons).
            control.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        if self._icon_name:
            self.icon.setPixmap(icons.pixmap(self._icon_name, current_palette().text_secondary, 20))


class SettingsDialog(QDialog):
    PAGES = (
        ("general", "settings", "SettingsPageGeneral"),
        ("appearance", "dark_theme", "SettingsPageAppearance"),
        ("mods", "apps_list", "SettingsPageMods"),
        ("conflicts", "warning", "SettingsPageConflicts"),
        ("game", "games", "SettingsPageGame"),
        ("language", "language", "SettingsPageLanguage"),
        ("backups", "history", "SettingsPageBackups"),
    )

    def __init__(
        self,
        parent: QWidget | None,
        settings: AppSettings,
        installs: dict[GameType, GameInstall | None],
        hooks: SettingsHooks,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("MenuSettings"))
        # Default size fits typical pages; min stays wide so DE labels don't wrap into a
        # horizontal scrollbar (horizontal scrolling is disabled on page scroll areas).
        self.resize(1040, 720)
        self.setMinimumSize(1000, 640)
        self.settings = settings
        self.hooks = hooks
        self._installs = installs
        self.toggles: dict[str, ToggleSwitch] = {}
        self.path_labels: dict[GameType, QLabel] = {}

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(220)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(12, 20, 12, 12)
        side_layout.setSpacing(12)
        heading = label(tr("MenuSettings"), "sectionTitle")
        heading.setContentsMargins(8, 0, 0, 0)
        side_layout.addWidget(heading)
        self.nav = QListWidget()
        self.nav.setObjectName("settingsNav")
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_layout.addWidget(self.nav, 1)
        outer.addWidget(sidebar)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, 1)
        bar, footer = footer_bar()
        footer.addStretch(1)
        close = QPushButton(tr("SettingsClose"))
        close.setObjectName("dialogPrimary")
        close.setMinimumSize(100, 32)
        close.setDefault(True)
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        right.addWidget(bar)
        outer.addLayout(right, 1)

        builders = {
            "general": self._general_page,
            "appearance": self._appearance_page,
            "mods": self._mods_page,
            "conflicts": self._conflicts_page,
            "game": self._game_page,
            "language": self._language_page,
            "backups": self._backups_page,
        }
        for key, icon_name, title_key in self.PAGES:
            item = QListWidgetItem(tr(title_key))
            item.setData(Qt.ItemDataRole.UserRole, icon_name)
            item.setSizeHint(QSize(0, 38))
            self.nav.addItem(item)
            self.pages.addWidget(self._page(tr(title_key), builders[key]))
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        self.refresh_theme()

    # ------------------------------------------------------------------ structure
    def refresh_theme(self) -> None:
        color = current_palette().text_secondary
        for row in range(self.nav.count()):
            item = self.nav.item(row)
            item.setIcon(icons.icon(str(item.data(Qt.ItemDataRole.UserRole)), color))

    def page_titles(self) -> list[str]:
        return [self.nav.item(i).text() for i in range(self.nav.count())]

    def show_page(self, key: str) -> None:
        self.nav.setCurrentRow([p[0] for p in self.PAGES].index(key))

    def _page(self, title: str, build: Callable[[QVBoxLayout], None]) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("scrollBody")
        body.setMinimumWidth(0)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(28, 22, 28, 22)
        layout.setSpacing(6)
        layout.addWidget(label(title, "pageTitle"))
        layout.addSpacing(10)
        build(layout)
        layout.addStretch(1)
        scroll.setWidget(body)
        return scroll

    @staticmethod
    def _section(layout: QVBoxLayout, title: str) -> None:
        layout.addSpacing(10)
        caption = label(title, "fieldLabel")
        caption.setContentsMargins(2, 0, 0, 2)
        layout.addWidget(caption)

    def _toggle_row(
        self, layout: QVBoxLayout, name: str, title: str, description: str, icon_name: str | None = None
    ) -> SettingRow:
        switch = ToggleSwitch()
        switch.setChecked(bool(getattr(self.settings, name)))
        switch.setAccessibleName(title)
        switch.toggled.connect(lambda checked, n=name: self._toggled(n, checked))
        self.toggles[name] = switch
        row = SettingRow(title, description, switch, icon_name)
        layout.addWidget(row)
        return row

    # ------------------------------------------------------------------ pages
    def _general_page(self, layout: QVBoxLayout) -> None:
        self._section(layout, tr("SettingsSectionBehavior"))
        self._toggle_row(
            layout, "ask_on_delete", tr("SettingsAskDeleteTitle"), tr("SettingsAskDeleteDesc"), "delete"
        )
        self._toggle_row(
            layout,
            "quiet_mode",
            tr("SettingsQuietModeTitle"),
            tr("SettingsQuietModeDesc"),
            "dismiss",
        )
        self._toggle_row(
            layout,
            "enable_update_notifications",
            tr("SettingsUpdatesTitle"),
            tr("SettingsUpdatesDesc"),
            "update",
        )
        self._toggle_row(
            layout, "is_dev_mode", tr("SettingsDevModeTitle"), tr("SettingsDevModeDesc"), "wrench"
        )
        self._toggle_row(
            layout,
            "auto_scan_conflicts",
            tr("SettingsAutoScanTitle"),
            tr("SettingsAutoScanDesc"),
            "warning",
        )
        self._toggle_row(
            layout,
            "start_in_tray",
            tr("SettingsStartInTrayTitle"),
            tr("SettingsStartInTrayDesc"),
            "apps_list",
        )
        self._toggle_row(
            layout,
            "tip_of_day_enabled",
            tr("SettingsTipOfDayTitle"),
            tr("SettingsTipOfDayDesc"),
            "info",
        )
        self.reset_notices = QPushButton(tr("SettingsResetNoticesButton"))
        self.reset_notices.setMinimumHeight(32)
        self.reset_notices.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.reset_notices.setEnabled(bool(self.settings.hidden_notices))
        self.reset_notices.clicked.connect(self._reset_notices)
        layout.addWidget(
            SettingRow(
                tr("SettingsResetNoticesTitle"), tr("SettingsResetNoticesDesc"), self.reset_notices, "history"
            )
        )
        self._section(layout, tr("SettingsSectionHotkeys"))
        self.hotkey_apply = QLineEdit(self.settings.hotkey_apply)
        self.hotkey_apply.editingFinished.connect(self._hotkeys_changed)
        layout.addWidget(SettingRow(tr("SettingsHotkeyApply"), "", self.hotkey_apply, "checkmark"))
        self.hotkey_revert = QLineEdit(self.settings.hotkey_revert)
        self.hotkey_revert.editingFinished.connect(self._hotkeys_changed)
        layout.addWidget(SettingRow(tr("SettingsHotkeyRevert"), "", self.hotkey_revert, "history"))
        self.hotkey_settings = QLineEdit(self.settings.hotkey_settings)
        self.hotkey_settings.editingFinished.connect(self._hotkeys_changed)
        layout.addWidget(SettingRow(tr("SettingsHotkeySettings"), "", self.hotkey_settings, "settings"))
        self._section(layout, tr("SettingsSectionAbout"))
        layout.addWidget(
            SettingRow(tr("SettingsVersionTitle"), f"KCD Mod Manager {__version__}", None, "info")
        )

    def _reset_notices(self) -> None:
        self.settings.hidden_notices.clear()
        self.reset_notices.setEnabled(False)
        self.hooks.save()

    def _appearance_page(self, layout: QVBoxLayout) -> None:
        self._toggle_row(
            layout, "is_dark_mode", tr("SettingsDarkModeTitle"), tr("SettingsDarkModeDesc"), "dark_theme"
        )
        self.density = QComboBox()
        self.density.setMinimumSize(150, 28)
        for key in UI_DENSITIES:
            self.density.addItem(tr(f"Density{key.capitalize()}"), key)
        self.density.setCurrentIndex(max(0, self.density.findData(self.settings.ui_density)))
        self.density.currentIndexChanged.connect(self._density_changed)
        layout.addWidget(
            SettingRow(tr("SettingsDensityTitle"), tr("SettingsDensityDesc"), self.density, "apps_list")
        )
        self.font_scale = QComboBox()
        self.font_scale.setMinimumSize(120, 28)
        for scale in FONT_SCALES:
            self.font_scale.addItem(f"{int(scale * 100)}%", scale)
        self.font_scale.setCurrentIndex(max(0, self.font_scale.findData(self.settings.font_scale)))
        self.font_scale.currentIndexChanged.connect(self._font_scale_changed)
        layout.addWidget(
            SettingRow(tr("SettingsFontScaleTitle"), tr("SettingsFontScaleDesc"), self.font_scale, "edit")
        )
        self.accent = QComboBox()
        self.accent.addItem(tr("SetupAccentDefault"), "")
        for color in recommended_accent_swatches():
            self.accent.addItem(color, color)
        current = self.settings.accent_color or ""
        idx = self.accent.findData(current)
        self.accent.setCurrentIndex(max(0, idx))
        self.accent.currentIndexChanged.connect(self._accent_changed)
        layout.addWidget(
            SettingRow(tr("SettingsAccentTitle"), tr("SettingsAccentDesc"), self.accent, "star_filled")
        )
        self._section(layout, tr("SettingsSectionColumns"))
        self._toggle_row(
            layout,
            "show_column_version",
            tr("SettingsColumnVersion"),
            tr("SettingsColumnVersionDesc"),
            "info",
        )
        self._toggle_row(
            layout,
            "show_column_folder",
            tr("SettingsColumnFolder"),
            tr("SettingsColumnFolderDesc"),
            "folder",
        )
        self._toggle_row(
            layout,
            "show_column_category",
            tr("SettingsColumnCategory"),
            tr("SettingsColumnCategoryDesc"),
            "tag",
        )
        self._toggle_row(
            layout,
            "show_column_workshop",
            tr("SettingsColumnWorkshop"),
            tr("SettingsColumnWorkshopDesc"),
            "games",
        )
        self._toggle_row(
            layout, "show_column_note", tr("SettingsColumnNote"), tr("SettingsColumnNoteDesc"), "edit"
        )
        self._section(layout, tr("SettingsSectionRowActions"))
        self.double_click = QComboBox()
        for key in DOUBLE_CLICK_ACTIONS:
            self.double_click.addItem(tr(f"DoubleClick{key.capitalize()}"), key)
        self.double_click.setCurrentIndex(
            max(0, self.double_click.findData(self.settings.double_click_action))
        )
        self.double_click.currentIndexChanged.connect(self._double_click_changed)
        layout.addWidget(
            SettingRow(
                tr("SettingsDoubleClickTitle"),
                tr("SettingsDoubleClickDesc"),
                self.double_click,
                "apps_list",
            )
        )
        self._toggle_row(
            layout, "row_show_up_down", tr("SettingsRowUpDown"), tr("SettingsRowUpDownDesc"), "up"
        )
        self._toggle_row(
            layout, "row_show_folder", tr("SettingsRowFolder"), tr("SettingsRowFolderDesc"), "folder"
        )
        self._toggle_row(
            layout, "row_show_delete", tr("SettingsRowDelete"), tr("SettingsRowDeleteDesc"), "delete"
        )
        self.conflict_mode = QComboBox()
        for key in CONFLICT_FILTER_MODES:
            self.conflict_mode.addItem(tr(f"ConflictFilter{key.capitalize()}"), key)
        self.conflict_mode.setCurrentIndex(
            max(0, self.conflict_mode.findData(self.settings.conflict_filter_mode))
        )
        self.conflict_mode.currentIndexChanged.connect(self._conflict_mode_changed)
        layout.addWidget(
            SettingRow(
                tr("SettingsConflictFilterTitle"),
                tr("SettingsConflictFilterDesc"),
                self.conflict_mode,
                "warning",
            )
        )

    def _mods_page(self, layout: QVBoxLayout) -> None:
        self._toggle_row(
            layout, "mod_order_enabled", tr("SettingsModOrderTitle"), tr("SettingsModOrderDesc"), "sort"
        )
        self._toggle_row(
            layout,
            "enable_file_renaming",
            tr("EnableFileRenaming"),
            tr("EnableFileRenamingTooltip"),
            "rename",
        )
        self._toggle_row(
            layout,
            "allow_workshop_mod_actions",
            tr("AllowWorkshopActionsText"),
            tr("AllowWorkshopActionsTooltip"),
            "shield",
        )

    def _conflicts_page(self, layout: QVBoxLayout) -> None:
        self._toggle_row(
            layout,
            "conflict_detector_only_enabled_mods",
            tr("ConflictDetectorOnlyEnabledModsText"),
            tr("ConflictDetectorOnlyEnabledModsTooltip"),
            "checkmark",
        )
        self._section(layout, tr("IgnoredConflictsListTitleText"))
        card = Card()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 12, 16, 12)
        card_layout.setSpacing(8)
        card_layout.addWidget(label(tr("SettingsIgnoredDesc"), "cardDescription", wrap=True))
        self.ignored_list = QListWidget()
        self.ignored_list.setMinimumHeight(120)
        card_layout.addWidget(self.ignored_list)
        self.ignored_empty = label(tr("SettingsIgnoredEmpty"), "hint")
        card_layout.addWidget(self.ignored_empty)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.unignore_button = secondary_button(tr("RemoveIgnoredConflictText"), "dismiss")
        self.unignore_button.clicked.connect(self._unignore)
        buttons.addWidget(self.unignore_button)
        card_layout.addLayout(buttons)
        layout.addWidget(card)
        self.ignored_list.currentRowChanged.connect(lambda row: self.unignore_button.setEnabled(row >= 0))
        self._fill_ignored()

    def _game_page(self, layout: QVBoxLayout) -> None:
        self.launch_args = QLineEdit(self.settings.game_launch_args)
        self.launch_args.setPlaceholderText("-devmode +exec user.cfg")
        self.launch_args.setMinimumWidth(260)
        self.launch_args.editingFinished.connect(self._launch_args_changed)
        layout.addWidget(
            SettingRow(tr("SettingsLaunchArgsTitle"), tr("SettingsLaunchArgsDesc"), self.launch_args, "play")
        )
        self._toggle_row(
            layout,
            "launch_via_store",
            tr("SettingsLaunchViaStoreTitle"),
            tr("SettingsLaunchViaStoreDesc"),
            "play",
        )
        self._toggle_row(
            layout,
            "backup_order_on_apply",
            tr("SettingsBackupOrderOnApplyTitle"),
            tr("SettingsBackupOrderOnApplyDesc"),
            "save",
        )
        self._section(layout, tr("SettingsSectionLaunchPresets"))
        self.presets_list = QListWidget()
        self.presets_list.setMinimumHeight(110)
        layout.addWidget(self.presets_list)
        preset_buttons = QHBoxLayout()
        add_preset = secondary_button(tr("SettingsPresetAdd"), "add")
        add_preset.clicked.connect(self._add_preset)
        remove_preset = secondary_button(tr("SettingsPresetRemove"), "delete")
        remove_preset.clicked.connect(self._remove_preset)
        reset_presets = secondary_button(tr("SettingsPresetReset"), "reload")
        reset_presets.clicked.connect(self._reset_presets)
        preset_buttons.addWidget(add_preset)
        preset_buttons.addWidget(remove_preset)
        preset_buttons.addWidget(reset_presets)
        preset_buttons.addStretch(1)
        layout.addLayout(preset_buttons)
        self._fill_presets()
        self._toggle_row(
            layout,
            "remember_game_on_startup",
            tr("RememberGameOnStartup"),
            tr("RememberGameOnStartupDesc"),
            "games",
        )
        self._section(layout, tr("SettingsSectionInstallations"))
        for game in GameType:
            # Path and button must not share one horizontal strip — long paths were
            # squeezing "Select Executable" / "EXE auswählen" until the label clipped.
            card = Card()
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(16, 10, 16, 10)
            card_layout.setSpacing(8)
            top = QHBoxLayout()
            top.setSpacing(14)
            icon = QLabel(card)
            icon.setFixedSize(20, 20)
            icon.setPixmap(icons.pixmap("games", current_palette().text_secondary, 20))
            top.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
            top.addWidget(label(tr(game.display_key), "cardTitle", card), 1)
            button = secondary_button(tr("SelectFolderButton"), "folder")
            button.setToolTip(tr("SelectFolderTooltip"))
            button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _=False, g=game: self._browse(g))
            top.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
            card_layout.addLayout(top)
            path_label = label(self._path_text(game), "cardDescription", card, wrap=True)
            path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            card_layout.addWidget(path_label)
            self.path_labels[game] = path_label
            layout.addWidget(card)
        self._section(layout, tr("SettingsSectionGameVersion"))
        self.version_overrides: dict[GameType, QLineEdit] = {}
        for game in GameType:
            editor = QLineEdit(self.settings.game_version_override(game))
            editor.setPlaceholderText(tr("SettingsGameVersionOverridePlaceholder"))
            editor.setMinimumWidth(160)
            editor.editingFinished.connect(lambda g=game: self._version_override_changed(g))
            detected = ""
            install = self._installs.get(game)
            if install is not None and install.game_version:
                detected = tr("SettingsGameVersionDetected", install.game_version)
            layout.addWidget(
                SettingRow(
                    tr(game.display_key),
                    detected or tr("SettingsGameVersionOverrideDesc"),
                    editor,
                    "info",
                )
            )
            self.version_overrides[game] = editor

    def _language_page(self, layout: QVBoxLayout) -> None:
        self.language = QComboBox()
        self.language.setMinimumSize(150, 28)
        for code in SUPPORTED_LANGUAGES:
            self.language.addItem(LANGUAGE_NAMES.get(code, code), code)
        self.language.setCurrentIndex(max(0, self.language.findData(self.settings.language)))
        self.language.currentIndexChanged.connect(self._language_changed)
        layout.addWidget(
            SettingRow(tr("SettingsLanguageTitle"), tr("SettingsLanguageDesc"), self.language, "language")
        )

    def _backups_page(self, layout: QVBoxLayout) -> None:
        self._toggle_row(layout, "create_backup", tr("SettingsBackupTitle"), tr("SettingsBackupDesc"), "save")
        self._toggle_row(
            layout,
            "backup_on_startup",
            tr("SettingsBackupStartupTitle"),
            tr("SettingsBackupStartupDesc"),
            "history",
        )
        self.max_backups = QSpinBox()
        self.max_backups.setRange(1, 999)
        self.max_backups.setValue(max(1, self.settings.backup_max_count))
        self.max_backups.setMinimumWidth(90)
        self.max_backups.valueChanged.connect(self._max_backups_changed)
        layout.addWidget(
            SettingRow(tr("SettingsMaxBackupsTitle"), tr("SettingsMaxBackupsDesc"), self.max_backups, "copy")
        )
        backup_now = QPushButton(tr("CreateBackupNow"))
        backup_now.setObjectName("dialogPrimary")
        backup_now.setMinimumHeight(32)
        backup_now.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        backup_now.clicked.connect(self.hooks.create_backup)
        layout.addWidget(
            SettingRow(tr("CreateBackupNow"), tr("SettingsBackupNowDesc"), backup_now, "archive")
        )
        if self.hooks.open_backups is not None:
            open_button = secondary_button(tr("SettingsOpenFolder"), "folder")
            open_button.clicked.connect(self.hooks.open_backups)
            layout.addWidget(
                SettingRow(
                    tr("SettingsBackupFolderTitle"), tr("SettingsBackupFolderDesc"), open_button, "folder"
                )
            )
        if self.hooks.open_safety is not None:
            safety_button = secondary_button(tr("SettingsOpenFolder"), "folder")
            safety_button.clicked.connect(self.hooks.open_safety)
            layout.addWidget(
                SettingRow(
                    tr("SettingsSafetyFolderTitle"),
                    tr("SettingsSafetyFolderDesc"),
                    safety_button,
                    "shield",
                )
            )

    # ------------------------------------------------------------------ behaviour
    def _set_checked_silently(self, name: str, value: bool) -> None:
        switch = self.toggles[name]
        switch.blockSignals(True)
        switch.setChecked(value)
        switch.blockSignals(False)
        switch.update()

    def _toggled(self, name: str, checked: bool) -> None:
        if name == "mod_order_enabled":
            previous = self.settings.mod_order_enabled
            self.settings.mod_order_enabled = checked
            if not self.hooks.mod_order_changed(checked):
                self.settings.mod_order_enabled = previous
                self._set_checked_silently(name, previous)
                return
        elif name == "allow_workshop_mod_actions" and checked:
            if not self.settings.allow_workshop_actions_warning_shown:
                dialogs.warn(self, tr("WorkshopActionsWarning"))
                self.settings.allow_workshop_actions_warning_shown = True
            self.settings.allow_workshop_mod_actions = True
        else:
            setattr(self.settings, name, checked)
        self.hooks.save()
        if name == "is_dark_mode":
            self.hooks.theme_changed(checked)
            self.refresh_theme()
        elif name in (
            "allow_workshop_mod_actions",
            "enable_file_renaming",
            "compact_mod_list",
            "show_column_version",
            "show_column_folder",
            "show_column_category",
            "show_column_workshop",
            "show_column_note",
            "row_show_up_down",
            "row_show_folder",
            "row_show_delete",
        ):
            self.hooks.view_changed()

    def _double_click_changed(self) -> None:
        self.settings.double_click_action = str(self.double_click.currentData() or "folder")
        self.hooks.save()

    def _conflict_mode_changed(self) -> None:
        self.settings.conflict_filter_mode = str(self.conflict_mode.currentData() or "all")
        self.hooks.save()
        self.hooks.view_changed()

    def _density_changed(self) -> None:
        self.settings.set_density(str(self.density.currentData()))
        self.hooks.save()
        self.hooks.theme_changed(self.settings.is_dark_mode)
        self.hooks.view_changed()

    def _font_scale_changed(self) -> None:
        self.settings.font_scale = float(self.font_scale.currentData())
        self.hooks.save()
        self.hooks.theme_changed(self.settings.is_dark_mode)

    def _accent_changed(self) -> None:
        self.settings.accent_color = str(self.accent.currentData() or "")
        self.hooks.save()
        self.hooks.theme_changed(self.settings.is_dark_mode)
        self.refresh_theme()

    def _hotkeys_changed(self) -> None:
        self.settings.hotkey_apply = self.hotkey_apply.text().strip() or self.settings.hotkey_apply
        self.settings.hotkey_revert = self.hotkey_revert.text().strip() or self.settings.hotkey_revert
        self.settings.hotkey_settings = self.hotkey_settings.text().strip() or self.settings.hotkey_settings
        self.hooks.save()
        if self.hooks.hotkeys_changed:
            self.hooks.hotkeys_changed()

    def _fill_presets(self) -> None:
        self.presets_list.clear()
        for preset in self.settings.ensure_launch_presets():
            name = str(preset.get("name", ""))
            args = str(preset.get("args", ""))
            item = QListWidgetItem(f"{name}  ·  {args or tr('LaunchPresetVanilla')}")
            self.presets_list.addItem(item)

    def _add_preset(self) -> None:
        name = dialogs.ask_text(self, tr("SettingsPresetAdd"), tr("SettingsPresetNamePrompt"))
        if not name:
            return
        args = dialogs.ask_text(self, tr("SettingsPresetAdd"), tr("SettingsPresetArgsPrompt"), "") or ""
        self.settings.ensure_launch_presets().append(
            {"name": name, "args": args, "dev_mode": "-devmode" in args}
        )
        self.hooks.save()
        self._fill_presets()
        if self.hooks.presets_changed:
            self.hooks.presets_changed()

    def _remove_preset(self) -> None:
        row = self.presets_list.currentRow()
        presets = self.settings.ensure_launch_presets()
        if row < 0 or row >= len(presets):
            return
        presets.pop(row)
        if not presets:
            self.settings.launch_presets = default_launch_presets()
        self.hooks.save()
        self._fill_presets()
        if self.hooks.presets_changed:
            self.hooks.presets_changed()

    def _reset_presets(self) -> None:
        self.settings.launch_presets = default_launch_presets()
        self.hooks.save()
        self._fill_presets()
        if self.hooks.presets_changed:
            self.hooks.presets_changed()

    def _launch_args_changed(self) -> None:
        value = self.launch_args.text().strip()
        if value != self.settings.game_launch_args:
            self.settings.game_launch_args = value
            self.hooks.save()

    def _version_override_changed(self, game: GameType) -> None:
        editor = self.version_overrides[game]
        value = editor.text().strip()
        if value != self.settings.game_version_override(game):
            self.settings.set_game_version_override(game, value)
            self.hooks.save()
            self.hooks.view_changed()

    def _max_backups_changed(self, value: int) -> None:
        self.settings.backup_max_count = value
        self.hooks.save()

    def _language_changed(self) -> None:
        code = str(self.language.currentData())
        if code != self.settings.language:
            self.settings.language = code
            self.hooks.save()
            self.hooks.language_changed(code)

    def _path_text(self, game: GameType) -> str:
        install = self._installs.get(game)
        if install is not None:
            return str(install.executable_path)
        return self.settings.game_path(game) or tr("GameFolderNotFound")

    def _browse(self, game: GameType) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("TitleSelectGameExecutable"), "", "KingdomCome.exe (KingdomCome.exe);;*.exe (*.exe)"
        )
        if not path:
            return
        try:
            self._installs[game] = self.hooks.set_executable(game, Path(path))
        except Exception as exc:
            dialogs.error(self, str(exc), tr("DialogTitleInvalidPath"))
            return
        self.path_labels[game].setText(self._path_text(game))
        dialogs.info(self, tr("GameFolderSaved", path))

    def _fill_ignored(self) -> None:
        self.ignored_list.clear()
        for mod in self.hooks.ignored_mods():
            item = QListWidgetItem(mod.name)
            item.setData(MOD_ID_ROLE, mod.id)
            self.ignored_list.addItem(item)
        empty = self.ignored_list.count() == 0
        self.ignored_list.setVisible(not empty)
        self.ignored_empty.setVisible(empty)
        self.unignore_button.setEnabled(False)
        self.unignore_button.setVisible(not empty)

    def _unignore(self) -> None:
        item = self.ignored_list.currentItem()
        if item is None:
            return
        mod_id = item.data(MOD_ID_ROLE)
        mod = next((m for m in self.hooks.ignored_mods() if m.id == mod_id), None)
        if mod is not None:
            self.hooks.unignore(mod)
        self._fill_ignored()
