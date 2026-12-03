"""Short post-update changelog dialog."""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QWidget

from kcd_mod_manager import __version__
from kcd_mod_manager.application.setup_guide import WHATS_NEW_KEYS
from kcd_mod_manager.i18n import tr
from kcd_mod_manager.ui.dialogs import _add_buttons, _dialog_button, _dialog_layout
from kcd_mod_manager.ui.widgets import label


class WhatsNewDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("WhatsNewTitle"))
        self.setMinimumSize(520, 360)
        body, footer = _dialog_layout(
            self,
            tr("WhatsNewTitle"),
            subtitle=tr("WhatsNewSubtitle", __version__),
            kind="info",
        )
        for key in WHATS_NEW_KEYS:
            bullet = label(f"• {tr(key)}", "secondary", self, wrap=True)
            body.addWidget(bullet)
        body.addSpacing(8)
        ok = _dialog_button(tr("OKButton"), primary=True)
        ok.clicked.connect(self.accept)
        _add_buttons(footer, ok)
