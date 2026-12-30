"""Texts and dialog for problems found through the authors' ``kcdmm.json`` files."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from kcd_mod_manager.domain.author_info import ModRef
from kcd_mod_manager.domain.mod_checks import IssueKind, ModIndex, ModIssue
from kcd_mod_manager.domain.models import Mod
from kcd_mod_manager.i18n import current_language, tr
from kcd_mod_manager.ui.dialogs import _add_buttons, _dialog_button, _dialog_layout
from kcd_mod_manager.ui.widgets import Card, label, secondary_button

MAX_PANEL_NOTE = 300

IssueAction = Callable[[str, ModIssue | None], None]
"""``(action, issue)``; action is ``enable``, ``disable``, ``nexus``, ``hide`` or ``fix_order``."""


def _ref_label(ref: ModRef, other: Mod | None = None) -> str:
    return other.name if other is not None else ref.label


def issue_text(issue: ModIssue) -> str:
    mod, other = issue.mod.name, _ref_label(issue.ref, issue.other)
    match issue.kind:
        case IssueKind.MISSING if issue.ref.min_version:
            text = tr("IssueMissingVersion", mod, other, issue.ref.min_version)
        case IssueKind.MISSING:
            text = tr("IssueMissing", mod, other)
        case IssueKind.DISABLED:
            text = tr("IssueDisabled", mod, other)
        case IssueKind.OUTDATED:
            have = issue.other.version if issue.other is not None else "?"
            text = tr("IssueOutdated", mod, other, issue.ref.min_version, have)
        case IssueKind.INCOMPATIBLE:
            text = tr("IssueIncompatible", mod, other)
        case IssueKind.ORDER:
            text = tr("IssueOrder", mod, other)
        case IssueKind.CYCLE:
            text = tr("IssueCycle", mod, other)
    return f"{text} ({issue.ref.reason})" if issue.ref.reason else text


def nexus_target(issue: ModIssue) -> int:
    """Nexus id to open for an issue; the installed mod's own number wins over the author's."""
    if issue.kind not in (IssueKind.MISSING, IssueKind.OUTDATED):
        return 0
    if issue.other is not None and issue.other.mod_number > 0:
        return issue.other.mod_number
    return issue.ref.nexus_id


def author_summary(mod: Mod, mods: list[Mod]) -> str:
    """Author note, recommendations and file problems for the details panel."""
    info = mod.author_info
    if info is None:
        return ""
    lines: list[str] = []
    note = info.note(current_language())
    if note:
        short = note if len(note) <= MAX_PANEL_NOTE else note[: MAX_PANEL_NOTE - 1].rstrip() + "…"
        lines.append(tr("AuthorNote", short))
    index = ModIndex(mods)
    if info.requires:
        names = ", ".join(_ref_label(r, index.find(r)) for r in info.requires)
        lines.append(tr("AuthorRequires", names))
    missing = [r.label for r in info.recommends if index.find(r) is None]
    if missing:
        lines.append(tr("AuthorRecommends", ", ".join(missing)))
    if info.problems:
        lines.append(tr("AuthorFileProblems", "; ".join(info.problems)))
    return "\n\n".join(lines)


class ModIssuesDialog(QDialog):
    def __init__(
        self, parent: QWidget | None, issues: Callable[[], list[ModIssue]], on_action: IssueAction
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("IssuesTitle"))
        self.resize(760, 480)
        self.setMinimumSize(560, 320)
        self._issues = issues
        self._on_action = on_action
        layout, footer = _dialog_layout(
            self, tr("IssuesTitle"), subtitle=tr("IssuesSubtitle"), kind="warning"
        )
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.scroll_area, 1)
        self.fix_order = _dialog_button(tr("IssuesFixOrder"))
        self.fix_order.setToolTip(tr("IssuesFixOrderTooltip"))
        self.fix_order.clicked.connect(lambda: self._run("fix_order", None))
        close = _dialog_button(tr("SettingsClose"), primary=True)
        close.clicked.connect(self.reject)
        _add_buttons(footer, close, leading=self.fix_order)
        self.rebuild()

    def rebuild(self) -> None:
        issues = self._issues()
        holder = QWidget()
        rows = QVBoxLayout(holder)
        rows.setContentsMargins(0, 0, 8, 0)
        rows.setSpacing(8)
        if not issues:
            rows.addWidget(label(tr("IssuesNone"), "secondary", wrap=True))
        for issue in issues:
            rows.addWidget(self._row(issue))
        rows.addStretch(1)
        old = self.scroll_area.takeWidget()
        if old is not None:
            old.deleteLater()  # not immediately: the clicked button lives in there
        self.scroll_area.setWidget(holder)
        self.fix_order.setVisible(any(i.kind is IssueKind.ORDER for i in issues))

    def _row(self, issue: ModIssue) -> QFrame:
        card = Card()
        row = QHBoxLayout(card)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(8)
        text = label(issue_text(issue), "", wrap=True)
        text.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(text, 1)
        actions: list[tuple[str, str]] = []
        if issue.other is not None and issue.kind is IssueKind.DISABLED:
            actions.append(("enable", tr("IssueActionEnable")))
        if issue.other is not None and issue.kind is IssueKind.INCOMPATIBLE:
            actions.append(("disable", tr("IssueActionDisable", issue.other.name)))
        if nexus_target(issue):
            actions.append(("nexus", tr("IssueActionNexus")))
        actions.append(("hide", tr("IssueActionHide")))
        for action, caption in actions:
            button = secondary_button(caption)
            button.setProperty("issueAction", action)
            button.clicked.connect(lambda _=False, a=action: self._run(a, issue))
            row.addWidget(button)
        return card

    def _run(self, action: str, issue: ModIssue | None) -> None:
        self._on_action(action, issue)
        self.rebuild()
