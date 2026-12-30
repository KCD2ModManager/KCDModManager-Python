"""Author hints in the main window."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton
from pytestqt.qtbot import QtBot

from kcd_mod_manager.application.library import read_author_data, read_author_info
from kcd_mod_manager.domain.author_info import AuthorInfo
from kcd_mod_manager.i18n import tr
from kcd_mod_manager.ui.author_editor import COL_VERSION, AuthorEditorDialog
from kcd_mod_manager.ui.main_window import MainWindow
from kcd_mod_manager.ui.mod_issues import ModIssuesDialog
from tests.conftest import make_zip, manifest_xml
from tests.ui.test_main_window import ctx, no_dialogs, wait_idle, window  # noqa: F401 (fixtures)

pytestmark = pytest.mark.ui


def write_hints(game_root: Path, mod_id: str, **data: object) -> None:
    path = game_root / "Mods" / mod_id / "kcdmm.json"
    path.write_text(json.dumps({"schema": 1, **data}), encoding="utf-8")


def click(dialog: ModIssuesDialog, action: str) -> None:
    buttons = dialog.scroll_area.findChildren(QPushButton)
    next(b for b in buttons if b.property("issueAction") == action).click()


def test_issues_are_shown_and_fixed(
    window: MainWindow,  # noqa: F811
    game_root: Path,
    qtbot: QtBot,
) -> None:
    assert not window.issues_button.isVisibleTo(window)
    write_hints(
        game_root,
        "alpha",
        load_after=["beta"],
        incompatible=[{"id": "gamma", "reason": "<b>same</b> items"}],
        requires=[{"id": "nope", "nexus_id": 9}],
        notes="New save needed",
    )
    window.reload()
    wait_idle(qtbot, window)
    assert window.issues_button.text() == tr("IssuesButton", 3)
    assert set(window.delegate.issues) == {"alpha", "gamma"}
    window._show_details(next(m for m in window.session.mods if m.id == "alpha"))
    assert "New save needed" in window.details_panel.author.text()
    assert "<b>same</b>" in window.details_panel.issues.text()
    window.list_view.viewport().grab()

    opened: list[str] = []
    window._open_url = opened.append  # type: ignore[method-assign]
    dialog = ModIssuesDialog(window, window.session.mod_issues, window._issue_action)
    qtbot.addWidget(dialog)
    click(dialog, "nexus")
    assert opened == ["https://www.nexusmods.com/kingdomcomedeliverance2/mods/9"]
    click(dialog, "hide")  # first row: the missing requirement
    click(dialog, "disable")
    assert not next(m for m in window.session.mods if m.id == "gamma").is_enabled
    dialog.fix_order.click()
    assert [m.id for m in window.session.mods] == ["beta", "alpha", "gamma"]
    assert window.session.order_dirty and window.session.mod_issues() == []
    assert not window.issues_button.isVisibleTo(window) and not dialog.fix_order.isVisibleTo(dialog)


def test_install_shows_note_and_missing_requirement(
    window: MainWindow,  # noqa: F811
    tmp_path: Path,
    qtbot: QtBot,
    no_dialogs: list[str],  # noqa: F811
) -> None:
    hints = json.dumps({"schema": 1, "requires": ["core_mod"], "notes": {"en": "Read me"}})
    archive = make_zip(
        tmp_path / "Delta-187-1-0-1700000000.zip",
        {"delta/mod.manifest": manifest_xml("Delta", "1.0", "delta"), "delta/kcdmm.json": hints},
    )
    window.install_paths([archive])
    wait_idle(qtbot, window)
    qtbot.waitUntil(lambda: bool(no_dialogs), timeout=5000)
    assert "Read me" in no_dialogs[-1] and tr("IssueMissing", "Delta", "core_mod") in no_dialogs[-1]


def test_author_editor_round_trip(window: MainWindow, game_root: Path, qtbot: QtBot) -> None:  # noqa: F811
    write_hints(game_root, "alpha", future="keep", requires=[{"id": "core", "min_version": "1.0"}])
    alpha = next(m for m in window.session.mods if m.id == "alpha")
    folder = game_root / "Mods" / "alpha"

    def save(data: dict[str, Any]) -> bool:
        window.session.save_author_data(alpha, data)
        return True

    dialog = AuthorEditorDialog(
        window,
        alpha,
        window.session.mods,
        read_author_data(folder),
        read_author_info(folder) or AuthorInfo(),
        save,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.kind.setCurrentIndex(dialog.kind.findData("load_after"))
    dialog.other.setCurrentIndex(dialog.other.findData("beta"))
    dialog.add_button.click()
    dialog.kind.setCurrentIndex(dialog.kind.findData("incompatible"))
    dialog.other.setEditText("typed_id")
    line = dialog.other.lineEdit()
    assert line is not None
    line.setFocus()
    qtbot.keyClick(line, Qt.Key.Key_Return)
    assert dialog.isVisible() and dialog.table.rowCount() == 3
    dialog.note.setPlainText("Hello")
    dialog.language.setCurrentIndex(dialog.language.findData("de"))
    dialog.note.setPlainText("Hallo")

    version = dialog.table.item(0, COL_VERSION)
    assert version is not None
    version.setText("abc")
    dialog.save_button.click()
    assert dialog.isVisible() and "min_version" in dialog.error.text()
    version.setText("1.5")
    dialog.save_button.click()
    assert not dialog.isVisible()
    assert json.loads((folder / "kcdmm.json").read_text(encoding="utf-8")) == {
        "schema": 1,
        "requires": [{"id": "core", "min_version": "1.5"}],
        "incompatible": ["typed_id"],
        "load_after": [{"id": "beta", "name": "Beta"}],
        "notes": {"en": "Hello", "de": "Hallo"},
        "future": "keep",
    }
    assert {i.kind for i in window.session.mod_issues()} == {"missing", "order"}
