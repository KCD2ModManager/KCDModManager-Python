from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from kcd_mod_manager.application.library import InstallStatus, author_nexus_id
from kcd_mod_manager.application.session import ManagerSession, SessionError
from kcd_mod_manager.domain.highlight import preset
from kcd_mod_manager.domain.models import GameType
from kcd_mod_manager.infrastructure.conflict_scanner import ScanCancelled
from kcd_mod_manager.infrastructure.repositories import ModVersionsRepository
from tests.conftest import make_mod, make_zip, manifest_xml, write_manifest


def order_lines(session: ManagerSession) -> list[str]:
    return (session.mods_dir / "mod_order.txt").read_text(encoding="utf-8").splitlines()


@pytest.fixture
def loaded(session: ManagerSession) -> ManagerSession:
    for mod_id in ("alpha", "beta", "gamma"):
        make_mod(session.mods_dir, mod_id)
    (session.mods_dir / "mod_order.txt").write_text("alpha\nbeta\n# gamma\n")
    session.reload()
    session.load_profiles()
    name = session.initial_profile_name()
    assert name is not None
    session.apply_profile(name)
    return session


def test_first_start_creates_default_profile_from_current_state(loaded: ManagerSession) -> None:
    assert [p.profile_name for p in loaded.profiles] == ["Default"]
    assert loaded.selected_profile == "Default"
    assert order_lines(loaded) == ["alpha", "beta", "# gamma"]
    assert loaded.settings.last_used_profile(GameType.KCD2) == "Default"


def test_startup_profile_bind_preserves_game_order(session: ManagerSession) -> None:
    """Startup must not let a stale profile overwrite Mods/mod_order.txt."""
    for mod_id in ("alpha", "beta", "gamma"):
        make_mod(session.mods_dir, mod_id)
    (session.mods_dir / "mod_order.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    session.reload()
    session.load_profiles()
    # Stale profile on disk: only alpha active (simulates the 5.5.x overwrite bug).
    stale = session.profile_store.load(GameType.KCD2, "Default")
    assert stale is not None
    stale.active_mods = ["alpha"]
    session.profile_store.save(GameType.KCD2, stale)

    session.apply_profile("Default", write_game_order=False)

    assert order_lines(session) == ["alpha", "beta", "gamma"]
    assert [m.is_enabled for m in session.mods] == [True, True, True]
    synced = session.profile_store.load(GameType.KCD2, "Default")
    assert synced is not None
    assert set(synced.active_mods) == {"alpha", "beta", "gamma"}


def test_startup_profile_bind_keeps_unlisted_dirty(session: ManagerSession) -> None:
    """Mods missing from mod_order.txt must still mark Apply after startup profile sync."""
    for mod_id in ("alpha", "beta"):
        make_mod(session.mods_dir, mod_id)
    make_mod(session.mods_dir, "delta")
    (session.mods_dir / "mod_order.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    session.reload()
    session.load_profiles()
    assert any(m.id == "delta" and m.missing_from_order for m in session.mods)

    session.apply_profile("Default", write_game_order=False)

    assert session.order_dirty
    delta = next(m for m in session.mods if m.id == "delta")
    assert delta.missing_from_order
    assert order_lines(session) == ["alpha", "beta"]


def test_toggle_and_reorder_persist_to_profile_and_game(loaded: ManagerSession) -> None:
    gamma = loaded.mods[2]
    loaded.set_enabled(gamma, True)
    loaded.move(gamma, list(loaded.mods), 0)
    assert loaded.order_dirty
    assert order_lines(loaded) == ["alpha", "beta", "# gamma"]
    loaded.apply_pending_order()
    assert not loaded.order_dirty
    assert order_lines(loaded) == ["gamma", "alpha", "beta"]
    profile = loaded.profile_store.load(GameType.KCD2, "Default")
    assert profile is not None and profile.load_order == ["gamma", "alpha", "beta"]
    assert set(profile.active_mods) == {"gamma", "alpha", "beta"}


def test_profiles_create_switch_duplicate_delete(loaded: ManagerSession) -> None:
    loaded.create_profile("Vanilla")
    assert loaded.selected_profile == "Vanilla"
    loaded.set_all_enabled(False)  # auto-saves into the active profile only
    with pytest.raises(SessionError):
        loaded.create_profile("Vanilla")

    loaded.apply_profile("Default")
    assert [m.is_enabled for m in loaded.mods] == [True, True, False]
    loaded.apply_profile("Vanilla")
    assert not any(m.is_enabled for m in loaded.mods)
    assert order_lines(loaded) == ["# alpha", "# beta", "# gamma"]

    copy = loaded.duplicate_profile("Default", "Default copy")
    assert copy.active_mods == ["alpha", "beta"]
    assert loaded.selected_profile == "Vanilla"  # duplicating must not switch or modify the live state

    assert loaded.delete_profile("Vanilla") == "Default"
    assert [p.profile_name for p in loaded.profiles] == ["Default", "Default copy"]


def test_mod_order_disabled_writes_backup_file(loaded: ManagerSession) -> None:
    loaded.settings.mod_order_enabled = False
    loaded.order_files.apply_setting(False, loaded.mods_dir)
    loaded.set_enabled(loaded.mods[0], False)
    loaded.apply_pending_order()
    assert not (loaded.mods_dir / "mod_order.txt").exists()
    assert (loaded.mods_dir / "mod_order_backup.txt").read_text().splitlines()[0] == "# alpha"


def test_install_archive_adds_disabled_mod_at_end(loaded: ManagerSession, tmp_path: Path) -> None:
    loaded.settings.enable_file_renaming = True
    archive = make_zip(
        tmp_path / "Delta-77-1-0-1.zip", {"mod.manifest": manifest_xml("Delta", "1.0", "delta"), "d.pak": b""}
    )
    result = loaded.install_archive(archive, 77)
    assert result.status is InstallStatus.INSTALLED
    assert loaded.mods[-1].id == "delta" and not loaded.mods[-1].is_enabled
    assert order_lines(loaded)[-1] == "# delta"
    profile = loaded.profile_store.load(GameType.KCD2, "Default")
    assert profile is not None and profile.load_order[-1] == "delta"


def test_delete_mod(loaded: ManagerSession) -> None:
    beta = loaded.mods[1]
    assert beta.path is not None
    path = beta.path
    loaded.delete_mod(beta)
    assert not path.exists()
    assert order_lines(loaded) == ["alpha", "# gamma"]


def test_user_data_merge_on_reload(loaded: ManagerSession) -> None:
    alpha = loaded.mods[0]
    loaded.rename_display(alpha, "Alpha Renamed")
    loaded.set_custom_version(alpha, "9.9")
    loaded.set_highlight(alpha, preset("green"))
    loaded.set_ignored_in_conflicts(alpha, True)
    loaded.set_note(alpha, "a note")

    loaded.reload()
    alpha = next(m for m in loaded.mods if m.id == "alpha")
    assert (alpha.name, alpha.version, alpha.note) == ("Alpha Renamed", "9.9", "a note")
    assert alpha.highlight == preset("green") and alpha.ignored_in_conflict_detector

    loaded.set_custom_version(alpha, "")
    assert alpha.version == "1.0"
    loaded.reload()
    assert next(m for m in loaded.mods if m.id == "alpha").version == "1.0"


def test_rename_id_updates_all_references(loaded: ManagerSession) -> None:
    loaded.settings.enable_file_renaming = True
    beta = loaded.mods[1]
    loaded.set_note(beta, "keep")
    loaded.set_mod_number(beta, 321)
    loaded.create_profile("Other")
    new_id = loaded.rename_id(beta, "Beta Two")
    assert new_id == "Beta Two"
    assert (loaded.mods_dir / "Beta_Two" / "mod.manifest").exists()
    assert not (loaded.mods_dir / "beta").exists()
    notes = json.loads((loaded.mods_dir / "mod_notes.json").read_text())
    assert notes == {"Beta Two": "keep"}
    assert ModVersionsRepository(loaded.mods_dir).load()["Beta Two"].mod_number == 321
    for name in ("Default", "Other"):
        profile = loaded.profile_store.load(GameType.KCD2, name)
        assert profile is not None and profile.load_order[1] == "Beta Two"


def test_rename_id_requires_renaming_setting(loaded: ManagerSession) -> None:
    loaded.settings.enable_file_renaming = False
    with pytest.raises(SessionError):
        loaded.rename_id(loaded.mods[0], "x")


def test_mod_number_and_update_toggle_persist(loaded: ManagerSession) -> None:
    alpha = loaded.mods[0]
    loaded.set_mod_number(alpha, 555)
    loaded.toggle_update_checks(alpha)
    info = ModVersionsRepository(loaded.mods_dir).load()["alpha"]
    assert info.mod_number == 555 and info.update_checks_enabled is False
    loaded.reload()
    alpha = loaded.mods[0]
    assert alpha.mod_number == 555 and not alpha.update_checks_enabled


def test_separator_saved_in_profile(loaded: ManagerSession) -> None:
    loaded.toggle_separator(loaded.mods[0])
    profile = loaded.profile_store.load(GameType.KCD2, "Default")
    assert profile is not None and profile.separators_after_mod_ids == ["alpha"]
    loaded.mods[0].has_separator_after = False
    loaded.apply_profile("Default")
    assert loaded.mods[0].has_separator_after


def test_categories_assign_and_delete(loaded: ManagerSession) -> None:
    weapons = loaded.create_category("Weapons")
    armor = loaded.create_category("Armor")
    loaded.set_category(loaded.mods[0], weapons.id)
    loaded.set_category(loaded.mods[1], weapons.id)
    assert loaded.mods[0].category_name == "Weapons"

    remaining = [c for c in loaded.categories if c.id != weapons.id]
    loaded.save_categories(remaining, {weapons.id: armor.id})
    assert loaded.mods[0].category_id == armor.id
    loaded.reload()
    assert loaded.mods[1].category_name == "Armor"


def test_conflict_scan(loaded: ManagerSession) -> None:
    make_mod(loaded.mods_dir, "one", paks={"a.pak": {"Libs/Shared.xml": b"1"}})
    make_mod(loaded.mods_dir, "two", paks={"sub/b.pak": {"libs\\shared.xml": b"2", "own.xml": b""}})
    loaded.reload()
    for mod in loaded.mods:
        mod.is_enabled = True
    progress: list[int] = []
    groups = loaded.scan_conflicts(progress.append)
    assert [(g.file_path, sorted(g.mod_ids)) for g in groups] == [("Libs/Shared.xml", ["one", "two"])]
    assert progress[-1] == 100

    next(m for m in loaded.mods if m.id == "two").ignored_in_conflict_detector = True
    assert loaded.scan_conflicts() == []

    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(ScanCancelled):
        loaded.scan_conflicts(cancelled=cancelled)


def test_update_manifest_game_version(loaded: ManagerSession) -> None:
    count = loaded.update_manifest_game_version(loaded.mods[:2])
    assert count == 2
    assert "<gameVersion>1.2.3</gameVersion>" in (loaded.mods_dir / "alpha" / "mod.manifest").read_text()


def test_startup_backup(loaded: ManagerSession) -> None:
    path, size, moved = loaded.startup_maintenance()
    assert path is not None and (path / "alpha" / "mod.manifest").exists()
    assert size >= 0 and moved is False
    loaded.settings.backup_on_startup = False
    path2, _size2, _moved2 = loaded.startup_maintenance()
    assert path2 is None


def test_manual_install_selection(session: ManagerSession, game_root: Path) -> None:
    exe = game_root / "Bin" / "Win64MasterMasterSteamPGO" / "KingdomCome.exe"
    install = session.set_manual_install(GameType.KCD2, exe)
    assert install.root_path == game_root
    assert session.settings.game_path_kcd2 == str(game_root)
    with pytest.raises(SessionError):
        session.set_manual_install(GameType.KCD2, game_root / "version.txt")


def test_sync_profile_from_game_order(loaded: ManagerSession) -> None:
    (loaded.mods_dir / "mod_order.txt").write_text("# alpha\nbeta\ngamma\n", encoding="utf-8")
    loaded.sync_profile_from_game_order()
    assert [m.is_enabled for m in loaded.mods] == [False, True, True]
    profile = loaded.profile_store.load(GameType.KCD2, "Default")
    assert profile is not None
    assert set(profile.active_mods) == {"beta", "gamma"}


def test_apply_backs_up_order_file(loaded: ManagerSession) -> None:
    loaded.settings.backup_order_on_apply = True
    loaded.set_enabled(loaded.mods[2], True)
    assert loaded.order_dirty
    loaded.apply_pending_order()
    assert list(loaded.order_files._safety_dir.glob("mod_order_*.txt"))


def test_export_import_profile_zip(loaded: ManagerSession, tmp_path: Path) -> None:
    archive = loaded.export_profile(tmp_path / "Default.zip")
    assert archive.is_file()
    imported = loaded.import_profile(archive, "FromZip")
    assert imported.profile_name == "FromZip"
    assert any(p.profile_name == "FromZip" for p in loaded.profiles)


def test_kcd2_order_file_with_folder_names_is_fixed_by_apply(session: ManagerSession) -> None:
    write_manifest(session.mods_dir / "Better_Sword", "Better Sword", "1.0", "better_sword_mod")
    write_manifest(session.mods_dir / "GuildSword", "Guild Sword", "1.0", "GuildSword")
    (session.mods_dir / "mod_order.txt").write_text("GuildSword\nBetter_Sword\n", encoding="utf-8")
    session.reload()
    session.load_profiles()
    session.apply_profile("Default", write_game_order=False)

    assert session.order_dirty
    assert order_lines(session) == ["GuildSword", "Better_Sword"]  # never rewritten silently
    session.apply_pending_order()
    assert order_lines(session) == ["guildsword", "better_sword_mod"]

    session.reload()
    assert session.stage_unlisted_mods() == 0


def test_kcd2_install_writes_modid(session: ManagerSession, tmp_path: Path) -> None:
    archive = make_zip(
        tmp_path / "x.zip", {"Sword_Folder/mod.manifest": manifest_xml("Sword", "1.0", "sword_id")}
    )
    session.reload()
    assert session.install_archive(archive, -1).status is InstallStatus.INSTALLED
    assert order_lines(session) == ["# sword_id"]


def author_file(session: ManagerSession, mod_id: str, **data: object) -> None:
    (session.mods_dir / mod_id / "kcdmm.json").write_text(json.dumps({"schema": 1, **data}), encoding="utf-8")


def test_author_order_is_only_staged(loaded: ManagerSession) -> None:
    author_file(loaded, "alpha", load_after=["beta"], nexus_id=77)
    loaded.reload()
    assert [i.kind for i in loaded.mod_issues()] == ["order"]
    assert next(m for m in loaded.mods if m.id == "alpha").mod_number == 77
    assert loaded.fix_author_order() and loaded.order_dirty
    assert order_lines(loaded) == ["alpha", "beta", "# gamma"]
    assert loaded.mod_issues() == [] and not loaded.fix_author_order()
    loaded.apply_pending_order()
    assert order_lines(loaded) == ["beta", "alpha", "# gamma"]


def test_hidden_issue_stays_hidden_and_broken_file_is_harmless(loaded: ManagerSession) -> None:
    author_file(loaded, "alpha", requires=["nope"])
    (loaded.mods_dir / "beta" / "kcdmm.json").write_bytes(b"\xff\xfe broken")
    loaded.reload()
    assert {m.id for m in loaded.mods} == {"alpha", "beta", "gamma"}
    beta = next(m for m in loaded.mods if m.id == "beta")
    assert beta.author_info is not None and beta.author_info.problems
    (issue,) = loaded.mod_issues()
    loaded.hide_issue(issue)
    loaded.reload()
    assert loaded.mod_issues() == []


def test_user_nexus_number_wins_over_the_author(loaded: ManagerSession) -> None:
    alpha = next(m for m in loaded.mods if m.id == "alpha")
    loaded.set_mod_number(alpha, 5)
    author_file(loaded, "alpha", nexus_id=77)
    loaded.reload()
    assert next(m for m in loaded.mods if m.id == "alpha").mod_number == 5


def test_save_author_data_is_used_at_once_and_preserves_broken_file(loaded: ManagerSession) -> None:
    alpha = next(m for m in loaded.mods if m.id == "alpha")
    path = loaded.mods_dir / "alpha" / "kcdmm.json"
    path.write_text("{ broken", encoding="utf-8")
    loaded.save_author_data(alpha, {"schema": 1, "requires": ["nöpe"]})
    assert "nöpe" in path.read_text(encoding="utf-8")
    assert [p.read_text(encoding="utf-8") for p in path.parent.glob("kcdmm.json.corrupt-*")] == ["{ broken"]
    assert [i.kind for i in loaded.mod_issues()] == ["missing"]
    assert not loaded.disk_writes_suppressed

    alpha.is_workshop_mod = True
    with pytest.raises(SessionError):
        loaded.save_author_data(alpha, {"schema": 1})


def test_nexus_id_is_read_from_a_zip(tmp_path: Path) -> None:
    hints = json.dumps({"schema": 1, "nexus_id": 42})
    archive = make_zip(tmp_path / "a.zip", {"m/deep/kcdmm.json": '{"nexus_id": 1}', "m/kcdmm.json": hints})
    assert author_nexus_id(archive) == 42
    assert author_nexus_id(make_zip(tmp_path / "b.zip", {"m/mod.manifest": "x"})) == 0
    assert author_nexus_id(make_zip(tmp_path / "c.zip", {"kcdmm.json": " " * 70_000})) == 0
    (tmp_path / "d.zip").write_bytes(b"not a zip")
    assert author_nexus_id(tmp_path / "d.zip") == 0
    assert author_nexus_id(tmp_path / "e.7z") == 0
