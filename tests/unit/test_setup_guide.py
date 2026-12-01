from __future__ import annotations

from kcd_mod_manager.application.settings import AppSettings
from kcd_mod_manager.application.setup_guide import (
    CURRENT_SETTINGS_INTRO,
    apply_preset,
    consume_tip,
    mark_setup_complete,
    needs_setup_wizard,
    needs_whats_new,
    steps_for,
    tip_key_for_launch,
)
from kcd_mod_manager.infrastructure.settings_store import settings_from_dict, settings_to_dict


def test_first_run_includes_tour_steps() -> None:
    settings = AppSettings()
    assert needs_setup_wizard(settings, first_run=True)
    pages = [s.page for s in steps_for(settings, first_run=True)]
    assert pages[0] == "welcome"
    assert "tour" in pages


def test_delta_skips_completed_intro() -> None:
    settings = AppSettings(settings_intro_version=CURRENT_SETTINGS_INTRO)
    assert not needs_setup_wizard(settings, first_run=False)
    assert steps_for(settings, first_run=False) == []


def test_delta_offers_new_intro_steps() -> None:
    settings = AppSettings(settings_intro_version=0)
    pages = [s.page for s in steps_for(settings, first_run=False)]
    assert "welcome" in pages
    assert "quiet" in pages
    assert "tour" not in pages


def test_delta_offers_quiet_for_returning_users() -> None:
    settings = AppSettings(settings_intro_version=1)
    pages = [s.page for s in steps_for(settings, first_run=False)]
    assert pages == ["quiet"]


def test_presets_and_density_migration() -> None:
    settings = AppSettings()
    apply_preset(settings, "power")
    assert settings.ui_density == "compact"
    assert settings.compact_mod_list is True
    assert settings.quiet_mode is True
    apply_preset(settings, "standard")
    assert settings.ui_density == "comfortable"

    migrated = settings_from_dict({"compact_mod_list": True, "language": "en"})
    assert migrated.ui_density == "compact"
    assert migrated.compact_mod_list is True
    roundtrip = settings_from_dict(settings_to_dict(migrated))
    assert roundtrip.font_scale == 1.0
    assert isinstance(roundtrip.launch_presets, list)


def test_tips_and_whats_new() -> None:
    settings = AppSettings(tip_of_day_enabled=True, tips_shown_count=0)
    assert tip_key_for_launch(settings) == "TipOfDay1"
    consume_tip(settings)
    assert settings.tips_shown_count == 1
    assert needs_whats_new(settings, "9.9.9") is False
    settings.last_seen_app_version = "1.0.0"
    assert needs_whats_new(settings, "9.9.9") is True
    mark_setup_complete(settings, "9.9.9")
    assert settings.settings_intro_version == CURRENT_SETTINGS_INTRO
    assert settings.last_seen_app_version == "9.9.9"
