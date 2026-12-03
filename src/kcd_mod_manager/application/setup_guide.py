"""First-run / post-update settings introduction registry."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from kcd_mod_manager.application.settings import DEFAULT_ACCENT, UI_DENSITIES, AppSettings

CURRENT_SETTINGS_INTRO = 2

TIP_KEYS = ("TipOfDay1", "TipOfDay2", "TipOfDay3")

WHATS_NEW_KEYS = (
    "WhatsNewBulletWizard",
    "WhatsNewBulletAppearance",
    "WhatsNewBulletProfiles",
    "WhatsNewBulletOrderSafety",
    "WhatsNewBulletUpdates",
    "WhatsNewBulletQuiet",
)


@dataclass(frozen=True, slots=True)
class SetupPreset:
    id: str
    title_key: str
    desc_key: str
    recommended: bool
    apply: Callable[[AppSettings], None]


@dataclass(frozen=True, slots=True)
class SetupStep:
    id: str
    introduced_in: int
    title_key: str
    """Wizard page id used by the UI."""
    page: str


def _apply_safe(settings: AppSettings) -> None:
    settings.set_density("comfortable")
    settings.font_scale = 1.0
    settings.accent_color = ""
    settings.mod_order_enabled = True
    settings.backup_order_on_apply = True
    settings.launch_via_store = True
    settings.backup_on_startup = True
    settings.create_backup = True
    settings.auto_scan_conflicts = True
    settings.show_column_version = True
    settings.show_column_folder = True
    settings.show_column_category = True
    settings.show_column_workshop = True
    settings.show_column_note = False
    settings.enable_file_renaming = False


def _apply_standard(settings: AppSettings) -> None:
    _apply_safe(settings)
    settings.is_dark_mode = False


def _apply_power(settings: AppSettings) -> None:
    settings.set_density("compact")
    settings.font_scale = 0.9
    settings.mod_order_enabled = True
    settings.backup_order_on_apply = True
    settings.launch_via_store = False
    settings.is_dev_mode = True
    settings.auto_scan_conflicts = True
    settings.show_column_version = True
    settings.show_column_folder = True
    settings.show_column_category = True
    settings.show_column_workshop = True
    settings.show_column_note = True
    settings.enable_file_renaming = False
    settings.start_in_tray = False
    settings.quiet_mode = True
    settings.tip_of_day_enabled = False


SETUP_PRESETS: tuple[SetupPreset, ...] = (
    SetupPreset("safe", "SetupPresetSafe", "SetupPresetSafeDesc", False, _apply_safe),
    SetupPreset("standard", "SetupPresetStandard", "SetupPresetStandardDesc", True, _apply_standard),
    SetupPreset("power", "SetupPresetPower", "SetupPresetPowerDesc", False, _apply_power),
)

SETUP_STEPS: tuple[SetupStep, ...] = (
    SetupStep("welcome", 1, "SetupWelcomeTitle", "welcome"),
    SetupStep("appearance", 1, "SetupAppearanceTitle", "appearance"),
    SetupStep("accent", 1, "SetupAccentTitle", "accent"),
    SetupStep("load_order", 1, "SetupLoadOrderTitle", "load_order"),
    SetupStep("launch", 1, "SetupLaunchTitle", "launch"),
    SetupStep("columns", 1, "SetupColumnsTitle", "columns"),
    SetupStep("behavior", 1, "SetupBehaviorTitle", "behavior"),
    SetupStep("quiet", 2, "SetupQuietTitle", "quiet"),
    SetupStep("tour", 1, "SetupTourTitle", "tour"),
)


def steps_for(settings: AppSettings, *, first_run: bool) -> list[SetupStep]:
    if first_run:
        return list(SETUP_STEPS)
    return [s for s in SETUP_STEPS if s.introduced_in > settings.settings_intro_version and s.page != "tour"]


def needs_setup_wizard(settings: AppSettings, *, first_run: bool) -> bool:
    return bool(steps_for(settings, first_run=first_run))


def needs_whats_new(settings: AppSettings, app_version: str) -> bool:
    if not settings.last_seen_app_version:
        return False
    return settings.last_seen_app_version != app_version


def mark_setup_complete(settings: AppSettings, app_version: str) -> None:
    settings.settings_intro_version = CURRENT_SETTINGS_INTRO
    settings.last_seen_app_version = app_version
    settings.sync_density_flags()


def mark_whats_new_seen(settings: AppSettings, app_version: str) -> None:
    settings.last_seen_app_version = app_version


def tip_key_for_launch(settings: AppSettings) -> str | None:
    if not settings.tip_of_day_enabled or settings.tips_shown_count >= len(TIP_KEYS):
        return None
    return TIP_KEYS[settings.tips_shown_count]


def consume_tip(settings: AppSettings) -> None:
    settings.tips_shown_count = min(settings.tips_shown_count + 1, len(TIP_KEYS))


def apply_preset(settings: AppSettings, preset_id: str) -> None:
    for preset in SETUP_PRESETS:
        if preset.id == preset_id:
            preset.apply(settings)
            settings.sync_density_flags()
            return
    _apply_standard(settings)
    settings.sync_density_flags()


def recommended_accent_swatches() -> Sequence[str]:
    return (DEFAULT_ACCENT, "#0E639C", "#107C10", "#D83B01", "#8764B8", "#C239B3")


def sanitize_density(value: Any) -> str:
    text = str(value or "comfortable")
    return text if text in UI_DENSITIES else "comfortable"
