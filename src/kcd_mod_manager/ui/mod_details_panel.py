"""Side panel showing details and quick actions for the selected mod."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from kcd_mod_manager.domain.models import Mod
from kcd_mod_manager.i18n import tr
from kcd_mod_manager.ui.widgets import label, secondary_button


class ModDetailsPanel(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.setMinimumWidth(220)
        self.setMaximumWidth(280)
        self._mod: Mod | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(label(tr("ModDetailsTitle"), "sectionTitle"), 1)
        self.close_button = QPushButton(tr("SettingsClose"))
        self.close_button.setFixedHeight(26)
        header.addWidget(self.close_button)
        layout.addLayout(header)
        self.name = label("", "cardTitle", wrap=True)
        self.meta = label("", "secondary", wrap=True)
        self.update_hint = label("", "secondary", wrap=True)
        self.note = label("", "hint", wrap=True)
        self.issues = label("", "secondary", wrap=True)
        self.issues.setTextFormat(Qt.TextFormat.PlainText)
        self.author = label("", "hint", wrap=True)
        self.author.setTextFormat(Qt.TextFormat.PlainText)
        self.author_texts: Callable[[Mod], tuple[str, str]] = lambda _mod: ("", "")
        """Returns ``(problems, author summary)`` for a mod."""
        self.path = label("", "hint", wrap=True)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.name)
        layout.addWidget(self.meta)
        layout.addWidget(self.update_hint)
        layout.addWidget(self.issues)
        layout.addWidget(self.note)
        layout.addWidget(self.author)
        layout.addWidget(self.path)
        layout.addSpacing(6)
        self.update_button = secondary_button(tr("ContextMenuUpdateNow"), "update")
        self.edit_note = secondary_button(tr("ContextMenuChangeNote"), "edit")
        self.open_folder = secondary_button(tr("ToolTipOpenFolder"), "folder")
        self.visit = secondary_button(tr("ContextMenuVisitWebsite"), "premium_filled")
        layout.addWidget(self.update_button)
        layout.addWidget(self.edit_note)
        layout.addWidget(self.open_folder)
        layout.addWidget(self.visit)
        layout.addStretch(1)
        self.set_mod(None)

    def set_handlers(
        self,
        *,
        close: Callable[[], None],
        edit_note: Callable[[], None],
        open_folder: Callable[[], None],
        visit: Callable[[], None],
        update: Callable[[], None] | None = None,
    ) -> None:
        self.close_button.clicked.connect(close)
        self.edit_note.clicked.connect(edit_note)
        self.open_folder.clicked.connect(open_folder)
        self.visit.clicked.connect(visit)
        if update is not None:
            self.update_button.clicked.connect(update)

    def set_mod(self, mod: Mod | None) -> None:
        self._mod = mod
        issues, author = self.author_texts(mod) if mod is not None else ("", "")
        self.issues.setText(issues)
        self.issues.setVisible(bool(issues))
        self.author.setText(author)
        self.author.setVisible(bool(author))
        if mod is None:
            self.name.setText(tr("ModDetailsEmpty"))
            self.meta.setText("")
            self.update_hint.setText("")
            self.update_hint.hide()
            self.note.setText("")
            self.path.setText("")
            self.update_button.hide()
            self.edit_note.setEnabled(False)
            self.open_folder.setEnabled(False)
            self.visit.setEnabled(False)
            return
        self.name.setText(mod.name)
        bits = [mod.version or "—"]
        if mod.category_name:
            bits.append(mod.category_name)
        if mod.is_workshop_mod:
            bits.append(tr("WorkshopBadgeText"))
        self.meta.setText(" · ".join(bits))
        if mod.has_update:
            latest = mod.latest_version or "?"
            self.update_hint.setText(tr("ModDetailsUpdateAvailable", latest))
            self.update_hint.show()
            self.update_button.show()
            self.update_button.setEnabled(True)
        else:
            self.update_hint.hide()
            self.update_button.hide()
        self.note.setText(mod.note or tr("ModDetailsNoNote"))
        self.path.setText(str(mod.path) if mod.path else "")
        self.edit_note.setEnabled(True)
        self.open_folder.setEnabled(mod.path is not None)
        self.visit.setEnabled(mod.mod_number > 0)

    @property
    def mod(self) -> Mod | None:
        return self._mod
