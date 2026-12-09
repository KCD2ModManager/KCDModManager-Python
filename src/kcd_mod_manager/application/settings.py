"""User settings. Defaults match the original manager's ``Settings.settings``."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

from kcd_mod_manager.domain.models import GameType

SUPPORTED_LANGUAGES = ("en", "de", "fr", "zh")

UI_DENSITIES = ("compact", "comfortable", "spacious")
FONT_SCALES = (0.9, 1.0, 1.1, 1.25)
DEFAULT_ACCENT = "#0078D4"
DEFAULT_HOTKEY_APPLY = "Ctrl+S"
DEFAULT_HOTKEY_REVERT = "Ctrl+Z"
DEFAULT_HOTKEY_SETTINGS = "Ctrl+,"


def default_launch_presets() -> list[dict[str, Any]]:
    return [
        {"name": "Vanilla", "args": "", "dev_mode": False},
        {"name": "Developer (-devmode)", "args": "-devmode", "dev_mode": True},
        {"name": "Developer + user.cfg", "args": "-devmode +exec user.cfg", "dev_mode": True},
    ]


def default_pinned_menu_actions() -> list[str]:
    return ["note", "category", "folder", "delete"]


DOUBLE_CLICK_ACTIONS = ("folder", "note", "details")
CONFLICT_FILTER_MODES = ("all", "losers")


@dataclass(slots=True)
class AppSettings:
    ask_on_delete: bool = True
    game_launch_args: str = ""
    is_dark_mode: bool = False
    is_dev_mode: bool = False
    launch_via_store: bool = True
    """Legacy/global default. Prefer :meth:`launch_via_store_for` — toggles sync the active game."""
    launch_via_store_kcd1: bool = True
    launch_via_store_kcd2: bool = True
    """Per-game store launch. Off = run KingdomCome.exe directly (dev/custom builds)."""
    backup_order_on_apply: bool = True
    """Copy ``mod_order.txt`` into the safety folder before Apply writes it."""
    window_width: int = 800
    window_height: int = 600
    window_left: int = 0
    window_top: int = 0
    window_state: str = "Normal"
    window_geometry: str = ""
    """Qt-encoded geometry (base64). Preferred over the individual values when present."""
    monitor_index: int = -1
    create_backup: bool = True
    enable_update_notifications: bool = True
    dont_ask_for_nexus_login: bool = False
    nexus_username: str = ""
    nexus_is_premium: bool = False
    nexus_user_email: str = ""
    nexus_user_id: int = 0
    backup_on_change: bool = False
    backup_max_count: int = 20
    backup_on_startup: bool = True
    mod_order_enabled: bool = True
    enable_file_renaming: bool = False
    allow_workshop_mod_actions: bool = False
    allow_workshop_actions_warning_shown: bool = False
    conflict_detector_only_enabled_mods: bool = True
    compact_mod_list: bool = False
    """Derived from ``ui_density`` for backward compatibility (True iff compact)."""
    ui_density: str = "comfortable"
    font_scale: float = 1.0
    accent_color: str = ""
    """Empty = theme default primary; otherwise a ``#rrggbb`` override."""
    show_column_version: bool = True
    show_column_category: bool = True
    show_column_workshop: bool = True
    show_column_folder: bool = True
    show_column_note: bool = False
    auto_scan_conflicts: bool = True
    start_in_tray: bool = False
    hotkey_apply: str = DEFAULT_HOTKEY_APPLY
    hotkey_revert: str = DEFAULT_HOTKEY_REVERT
    hotkey_settings: str = DEFAULT_HOTKEY_SETTINGS
    launch_presets: list[dict[str, Any]] = field(default_factory=default_launch_presets)
    tip_of_day_enabled: bool = True
    quiet_mode: bool = False
    """Skip non-critical confirmation dialogs (deletes, stop game, destructive order changes still ask)."""
    tips_shown_count: int = 0
    hidden_notices: list[str] = field(default_factory=list)
    """Keys of informational pop-ups the user chose not to see again."""
    settings_intro_version: int = 0
    last_seen_app_version: str = ""
    pinned_menu_actions: list[str] = field(default_factory=default_pinned_menu_actions)
    recent_menu_actions: list[str] = field(default_factory=list)
    double_click_action: str = "folder"
    """``folder``, ``note``, or ``details``."""
    row_show_up_down: bool = True
    row_show_delete: bool = True
    row_show_folder: bool = True
    conflict_filter_mode: str = "all"
    """``all`` conflict participants or ``losers`` only (not the winning last mod)."""
    profile_templates: list[dict[str, Any]] = field(default_factory=list)
    """Saved enable/order snapshots: ``{name, active_mods, load_order}``."""
    details_panel_visible: bool = False
    launch_count: int = 0
    first_launch_date: str = ""
    """ISO date of the first start, for the endorsement prompt."""
    endorse_prompt_done: bool = False
    language: str = "en"
    game_path_kcd1: str = ""
    game_path_kcd2: str = ""
    game_version_override_kcd1: str = ""
    game_version_override_kcd2: str = ""
    """Manual game version used when PE/version.txt auto-detect fails (e.g. some Epic/GOG builds)."""
    last_used_profile_kcd1: str = ""
    last_used_profile_kcd2: str = ""
    last_game: str = ""
    """``KCD1`` / ``KCD2`` from the last successful load; empty until chosen."""
    remember_game_on_startup: bool = False
    """When True and both games are installed, skip the picker and load ``last_game``."""
    backup_size_warning_dismissed: bool = False
    """User dismissed the large Mods-folder startup-backup warning."""
    imported_from_legacy: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def sync_density_flags(self) -> None:
        if self.ui_density not in UI_DENSITIES:
            self.ui_density = "comfortable"
        self.compact_mod_list = self.ui_density == "compact"

    def set_density(self, density: str) -> None:
        self.ui_density = density if density in UI_DENSITIES else "comfortable"
        self.sync_density_flags()

    def resolved_accent(self) -> str | None:
        color = (self.accent_color or "").strip()
        if len(color) == 7 and color.startswith("#"):
            return color
        return None

    def ensure_launch_presets(self) -> list[dict[str, Any]]:
        if not self.launch_presets:
            self.launch_presets = default_launch_presets()
        return self.launch_presets

    def game_path(self, game: GameType) -> str:
        return self.game_path_kcd1 if game is GameType.KCD1 else self.game_path_kcd2

    def set_game_path(self, game: GameType, value: str) -> None:
        if game is GameType.KCD1:
            self.game_path_kcd1 = value
        else:
            self.game_path_kcd2 = value

    def game_version_override(self, game: GameType) -> str:
        return self.game_version_override_kcd1 if game is GameType.KCD1 else self.game_version_override_kcd2

    def set_game_version_override(self, game: GameType, value: str) -> None:
        text = (value or "").strip()
        if game is GameType.KCD1:
            self.game_version_override_kcd1 = text
        else:
            self.game_version_override_kcd2 = text

    def last_used_profile(self, game: GameType) -> str:
        return self.last_used_profile_kcd1 if game is GameType.KCD1 else self.last_used_profile_kcd2

    def set_last_used_profile(self, game: GameType, value: str) -> None:
        if game is GameType.KCD1:
            self.last_used_profile_kcd1 = value
        else:
            self.last_used_profile_kcd2 = value

    def launch_via_store_for(self, game: GameType) -> bool:
        return self.launch_via_store_kcd1 if game is GameType.KCD1 else self.launch_via_store_kcd2

    def set_launch_via_store_for(self, game: GameType, value: bool) -> None:
        if game is GameType.KCD1:
            self.launch_via_store_kcd1 = value
        else:
            self.launch_via_store_kcd2 = value
        self.launch_via_store = value

    def is_notice_hidden(self, key: str) -> bool:
        return key in self.hidden_notices

    def hide_notice(self, key: str) -> None:
        if key not in self.hidden_notices:
            self.hidden_notices.append(key)

    def clear_nexus_account(self) -> None:
        self.nexus_username = ""
        self.nexus_user_email = ""
        self.nexus_user_id = 0
        self.nexus_is_premium = False


def setting_names() -> list[str]:
    return [f.name for f in fields(AppSettings) if f.name != "extra"]
