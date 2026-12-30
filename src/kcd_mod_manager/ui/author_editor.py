"""Editor for a mod's ``kcdmm.json`` so authors do not have to write JSON by hand."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QPlainTextEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from kcd_mod_manager.domain.author_info import (
    MAX_NEXUS_ID,
    MAX_NOTE,
    AuthorInfo,
    ModRef,
    check_author_data,
    merge_author_data,
)
from kcd_mod_manager.domain.models import Mod
from kcd_mod_manager.i18n import LANGUAGE_NAMES, current_language, tr
from kcd_mod_manager.ui.dialogs import _add_buttons, _dialog_button, _dialog_layout
from kcd_mod_manager.ui.theme import current_palette
from kcd_mod_manager.ui.widgets import label, secondary_button

KINDS = ("requires", "recommends", "incompatible", "load_after", "load_before")
KIND_LABELS = {
    "requires": "AuthorKindRequires",
    "recommends": "AuthorKindRecommends",
    "incompatible": "AuthorKindIncompatible",
    "load_after": "AuthorKindLoadAfter",
    "load_before": "AuthorKindLoadBefore",
}
COL_KIND, COL_ID, COL_NAME, COL_VERSION, COL_NEXUS, COL_REASON = range(6)


def mod_ref_id(mod: Mod) -> str:
    """The id other authors should use for this mod."""
    if mod.manifest_mod_id.strip():
        return mod.manifest_mod_id.strip()
    return mod.path.name if mod.path is not None and not mod.is_workshop_mod else mod.id


class AuthorEditorDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        mod: Mod,
        mods: Sequence[Mod],
        raw: dict[str, Any],
        info: AuthorInfo,
        save: Callable[[dict[str, Any]], bool],
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("AuthorEditorTitle"))
        self.resize(920, 640)
        self.setMinimumSize(760, 540)
        self._raw = raw
        self._save = save
        self._notes = dict(info.notes)
        self._mods = {mod_ref_id(m).casefold(): m for m in mods if m is not mod}
        layout, footer = _dialog_layout(
            self, tr("AuthorEditorTitle"), subtitle=tr("AuthorEditorSubtitle", mod.name)
        )

        number_row = QHBoxLayout()
        number_row.addWidget(label(tr("AuthorEditorNexusId")))
        self.nexus_id = QSpinBox()
        self.nexus_id.setRange(0, MAX_NEXUS_ID)
        self.nexus_id.setSpecialValueText(tr("AuthorEditorNoNexusId"))
        self.nexus_id.setMinimumSize(160, 32)
        self.nexus_id.setValue(info.nexus_id or max(0, mod.mod_number))
        number_row.addWidget(self.nexus_id)
        number_row.addStretch(1)
        layout.addLayout(number_row)

        add_row = QHBoxLayout()
        self.kind = QComboBox()
        for key in KINDS:
            self.kind.addItem(tr(KIND_LABELS[key]), key)
        self.kind.setMinimumHeight(32)
        self.other = QComboBox()
        self.other.setEditable(True)
        self.other.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.other.setMinimumHeight(32)
        for ref_id, other in sorted(self._mods.items(), key=lambda item: item[1].name.casefold()):
            self.other.addItem(f"{other.name} ({mod_ref_id(other)})", ref_id)
        self.other.setCurrentIndex(-1)
        self.other.setEditText("")
        line = self.other.lineEdit()
        if line is not None:
            line.setPlaceholderText(tr("AuthorEditorModPlaceholder"))
            line.returnPressed.connect(self._add_clicked)
        self.add_button = secondary_button(tr("AuthorEditorAdd"), "add")
        self.add_button.setAutoDefault(False)
        self.add_button.clicked.connect(self._add_clicked)
        self.remove_button = secondary_button(tr("AuthorEditorRemove"), "delete")
        self.remove_button.setAutoDefault(False)
        self.remove_button.clicked.connect(self._remove_clicked)
        add_row.addWidget(self.kind)
        add_row.addWidget(self.other, 1)
        add_row.addWidget(self.add_button)
        add_row.addWidget(self.remove_button)
        layout.addLayout(add_row)

        self.table = QTableWidget(0, 6, self)
        self.table.setHorizontalHeaderLabels(
            [
                tr("AuthorColumnKind"),
                tr("AuthorColumnId"),
                tr("AuthorColumnName"),
                tr("AuthorColumnMinVersion"),
                tr("AuthorColumnNexusId"),
                tr("AuthorColumnReason"),
            ]
        )
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for column, width in ((COL_KIND, 150), (COL_ID, 170), (COL_NAME, 170), (COL_VERSION, 130)):
            self.table.setColumnWidth(column, width)
        for key in KINDS:
            for ref in getattr(info, key):
                self._add_ref(key, ref)
        layout.addWidget(self.table, 2)

        note_row = QHBoxLayout()
        note_row.addWidget(label(tr("AuthorEditorNotes", MAX_NOTE)), 1)
        self.language = QComboBox()
        for code in dict.fromkeys([*LANGUAGE_NAMES, *self._notes]):
            self.language.addItem(LANGUAGE_NAMES.get(code, code), code)
        self.language.setCurrentIndex(max(0, self.language.findData(current_language())))
        note_row.addWidget(self.language)
        layout.addLayout(note_row)
        self.note = QPlainTextEdit(self)
        self.note.setMinimumHeight(70)
        self.note.setTabChangesFocus(True)
        layout.addWidget(self.note, 1)
        self._note_language = str(self.language.currentData())
        self.note.setPlainText(self._notes.get(self._note_language, ""))
        self.language.currentIndexChanged.connect(self._language_changed)

        self.error = label("", "secondary", self, wrap=True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.error)
        self._show_error(tr("AuthorFileProblems", "; ".join(info.problems)) if info.problems else "")

        self.save_button = _dialog_button(tr("AuthorEditorSave"), primary=True)
        self.save_button.clicked.connect(self._save_clicked)
        cancel = _dialog_button(tr("CancelButton"))
        cancel.clicked.connect(self.reject)
        for button in (self.save_button, cancel):
            # Enter adds a rule or finishes a cell; it must not save and close the dialog.
            button.setAutoDefault(False)
            button.setDefault(False)
        _add_buttons(footer, self.save_button, cancel)

    # ------------------------------------------------------------------ table
    def _add_ref(self, kind: str, ref: ModRef) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        kind_item = QTableWidgetItem(tr(KIND_LABELS[kind]))
        kind_item.setData(Qt.ItemDataRole.UserRole, kind)
        kind_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.table.setItem(row, COL_KIND, kind_item)
        nexus = str(ref.nexus_id) if ref.nexus_id else ""
        texts = {
            COL_ID: ref.id,
            COL_NAME: ref.name,
            COL_VERSION: ref.min_version,
            COL_NEXUS: nexus,
            COL_REASON: ref.reason,
        }
        for column, text in texts.items():
            self.table.setItem(row, column, QTableWidgetItem(text))

    def _add_clicked(self) -> None:
        text = self.other.currentText().strip()
        if not text:
            return
        index = self.other.findText(text)
        key = str(self.other.itemData(index)) if index >= 0 else text.casefold()
        mod = self._mods.get(key)
        ref = (
            ModRef(text)
            if mod is None
            else ModRef(mod_ref_id(mod), mod.name, nexus_id=max(0, mod.mod_number))
        )
        self._add_ref(str(self.kind.currentData()), ref)
        self.other.setCurrentIndex(-1)
        self.other.setEditText("")

    def _remove_clicked(self) -> None:
        for row in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)

    # ------------------------------------------------------------------ notes and saving
    def _language_changed(self, _index: int) -> None:
        self._notes[self._note_language] = self.note.toPlainText()
        self._note_language = str(self.language.currentData())
        self.note.setPlainText(self._notes.get(self._note_language, ""))

    def _show_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))
        self.error.setStyleSheet(f"color: {current_palette().error};")

    def data(self) -> dict[str, Any]:
        """The file content as entered (not validated)."""
        refs: dict[str, list[dict[str, Any]]] = {key: [] for key in KINDS}

        def cell(row: int, column: int) -> str:
            item = self.table.item(row, column)
            return item.text().strip() if item is not None else ""

        for row in range(self.table.rowCount()):
            kind_item = self.table.item(row, COL_KIND)
            if kind_item is None:
                continue
            nexus = cell(row, COL_NEXUS)
            refs[str(kind_item.data(Qt.ItemDataRole.UserRole))].append(
                {
                    "id": cell(row, COL_ID),
                    "name": cell(row, COL_NAME),
                    "min_version": cell(row, COL_VERSION),
                    # Keep a typo as text: the validation then names the wrong field.
                    "nexus_id": int(nexus)
                    if nexus.isascii() and nexus.isdigit() and len(nexus) < 12
                    else nexus,
                    "reason": cell(row, COL_REASON),
                }
            )
        notes = {**self._notes, self._note_language: self.note.toPlainText()}
        return merge_author_data(self._raw, nexus_id=self.nexus_id.value(), refs=refs, notes=notes)

    def _save_clicked(self) -> None:
        data = self.data()
        problems = check_author_data(data)
        if problems:
            self._show_error(tr("AuthorEditorInvalid", "; ".join(problems)))
            return
        if self._save(data):
            self.accept()
