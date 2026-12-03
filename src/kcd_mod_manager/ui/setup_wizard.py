"""First-run and post-update settings wizard."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QRadioButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from kcd_mod_manager import __version__
from kcd_mod_manager.application.settings import (
    DEFAULT_ACCENT,
    FONT_SCALES,
    SUPPORTED_LANGUAGES,
    UI_DENSITIES,
    AppSettings,
)
from kcd_mod_manager.application.setup_guide import (
    SETUP_PRESETS,
    SetupStep,
    apply_preset,
    mark_setup_complete,
    recommended_accent_swatches,
    steps_for,
)
from kcd_mod_manager.i18n import LANGUAGE_NAMES, tr
from kcd_mod_manager.ui.dialogs import _dialog_button
from kcd_mod_manager.ui.widgets import Card, label


class SetupWizard(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        settings: AppSettings,
        *,
        first_run: bool,
        on_preview: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.first_run = first_run
        self.on_preview = on_preview
        self.steps = steps_for(settings, first_run=first_run)
        self._index = 0
        self.setWindowTitle(tr("SetupWizardTitle") if first_run else tr("SetupNewSettingsTitle"))
        self.setMinimumSize(560, 480)
        self.resize(640, 540)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QVBoxLayout()
        body.setContentsMargins(28, 22, 28, 22)
        body.setSpacing(12)
        self.title = label(
            tr("SetupWizardTitle") if first_run else tr("SetupNewSettingsTitle"),
            "pageTitle",
            self,
            wrap=True,
        )
        body.addWidget(self.title)
        self.subtitle = label(
            tr("SetupWizardSubtitle") if first_run else tr("SetupNewSettingsSubtitle"),
            "secondary",
            self,
            wrap=True,
        )
        body.addWidget(self.subtitle)
        self.stack = QStackedWidget(self)
        self._page_ids: list[str] = []
        for step in self.steps:
            self._page_ids.append(step.page)
            self.stack.addWidget(self._build_page(step))
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)

        bar = QFrame(self)
        bar.setObjectName("footerBar")
        footer = QHBoxLayout(bar)
        footer.setContentsMargins(28, 12, 28, 12)
        footer.setSpacing(8)
        self.back = _dialog_button(tr("SetupBack"))
        self.back.clicked.connect(self._back)
        self.skip = _dialog_button(tr("SetupSkip"))
        self.skip.clicked.connect(self._finish)
        self.next = _dialog_button(tr("SetupNext"), primary=True)
        self.next.clicked.connect(self._next)
        footer.addWidget(self.back)
        footer.addStretch(1)
        footer.addWidget(self.skip)
        footer.addWidget(self.next)
        outer.addWidget(bar)
        self._sync_nav()

    def _build_page(self, step: SetupStep) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(label(tr(step.title_key), "sectionTitle", page, wrap=True))
        builder = {
            "welcome": self._welcome,
            "appearance": self._appearance,
            "accent": self._accent,
            "load_order": self._load_order,
            "launch": self._launch,
            "columns": self._columns,
            "behavior": self._behavior,
            "quiet": self._quiet,
            "tour": self._tour,
        }.get(step.page)
        if builder:
            builder(layout)
        layout.addStretch(1)
        return page

    def _welcome(self, layout: QVBoxLayout) -> None:
        layout.addWidget(label(tr("SetupWelcomeBody"), "secondary", wrap=True))
        self.preset_group = QButtonGroup(self)
        for preset in SETUP_PRESETS:
            card = Card()
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 10, 12, 10)
            radio = QRadioButton(tr(preset.title_key))
            if preset.recommended:
                radio.setText(f"{tr(preset.title_key)} — {tr('SetupRecommended')}")
                radio.setChecked(True)
            self.preset_group.addButton(radio)
            radio.setProperty("preset_id", preset.id)
            text = QVBoxLayout()
            text.addWidget(radio)
            text.addWidget(label(tr(preset.desc_key), "hint", wrap=True))
            row.addLayout(text, 1)
            layout.addWidget(card)
            radio.toggled.connect(lambda checked, pid=preset.id: checked and self._apply_preset(pid))

    def _apply_preset(self, preset_id: str) -> None:
        apply_preset(self.settings, preset_id)
        self._preview()

    def _appearance(self, layout: QVBoxLayout) -> None:
        self.language = QComboBox()
        for code in SUPPORTED_LANGUAGES:
            self.language.addItem(LANGUAGE_NAMES.get(code, code), code)
        self.language.setCurrentIndex(max(0, self.language.findData(self.settings.language)))
        self.language.currentIndexChanged.connect(self._language_changed)
        layout.addWidget(self._labeled(tr("SettingsLanguageTitle"), self.language))

        self.dark = QCheckBox(tr("SettingsDarkModeTitle"))
        self.dark.setChecked(self.settings.is_dark_mode)
        self.dark.toggled.connect(self._dark_changed)
        layout.addWidget(self.dark)

        self.density = QComboBox()
        for key in UI_DENSITIES:
            self.density.addItem(tr(f"Density{key.capitalize()}"), key)
        self.density.setCurrentIndex(max(0, self.density.findData(self.settings.ui_density)))
        self.density.currentIndexChanged.connect(self._density_changed)
        layout.addWidget(self._labeled(tr("SettingsDensityTitle"), self.density))

        self.font_scale = QComboBox()
        for scale in FONT_SCALES:
            self.font_scale.addItem(f"{int(scale * 100)}%", scale)
        self.font_scale.setCurrentIndex(max(0, self.font_scale.findData(self.settings.font_scale)))
        self.font_scale.currentIndexChanged.connect(self._font_changed)
        layout.addWidget(self._labeled(tr("SettingsFontScaleTitle"), self.font_scale))

    def _accent(self, layout: QVBoxLayout) -> None:
        layout.addWidget(label(tr("SetupAccentBody"), "secondary", wrap=True))
        row = QHBoxLayout()
        self.accent_group = QButtonGroup(self)
        default = QRadioButton(tr("SetupAccentDefault"))
        default.setChecked(not self.settings.accent_color)
        default.toggled.connect(lambda checked: checked and self._set_accent(""))
        self.accent_group.addButton(default)
        row.addWidget(default)
        current = (self.settings.accent_color or "").casefold()
        for color in recommended_accent_swatches():
            swatch = QRadioButton(color)
            swatch.setStyleSheet(
                f"QRadioButton {{ padding: 6px 10px; border-radius: 4px; background: {color}; color: #fff; }}"
            )
            if current == color.casefold():
                swatch.setChecked(True)
            swatch.toggled.connect(lambda checked, c=color: checked and self._set_accent(c))
            self.accent_group.addButton(swatch)
            row.addWidget(swatch)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(label(tr("SetupRecommended") + f": {DEFAULT_ACCENT}", "hint"))

    def _load_order(self, layout: QVBoxLayout) -> None:
        self.mod_order = QCheckBox(tr("SettingsModOrderTitle"))
        self.mod_order.setChecked(self.settings.mod_order_enabled)
        self.mod_order.toggled.connect(lambda v: setattr(self.settings, "mod_order_enabled", v))
        layout.addWidget(self.mod_order)
        layout.addWidget(label(tr("SettingsModOrderDesc"), "hint", wrap=True))
        self.backup_order = QCheckBox(f"{tr('SettingsBackupOrderOnApplyTitle')} — {tr('SetupRecommended')}")
        self.backup_order.setChecked(self.settings.backup_order_on_apply)
        self.backup_order.toggled.connect(lambda v: setattr(self.settings, "backup_order_on_apply", v))
        layout.addWidget(self.backup_order)

    def _launch(self, layout: QVBoxLayout) -> None:
        self.store_launch = QCheckBox(f"{tr('SettingsLaunchViaStoreTitle')} — {tr('SetupRecommended')}")
        self.store_launch.setChecked(self.settings.launch_via_store)
        self.store_launch.toggled.connect(lambda v: setattr(self.settings, "launch_via_store", v))
        layout.addWidget(self.store_launch)
        layout.addWidget(label(tr("SettingsLaunchViaStoreDesc"), "hint", wrap=True))
        self.dev_mode = QCheckBox(tr("SettingsDevModeTitle"))
        self.dev_mode.setChecked(self.settings.is_dev_mode)
        self.dev_mode.toggled.connect(lambda v: setattr(self.settings, "is_dev_mode", v))
        layout.addWidget(self.dev_mode)

    def _columns(self, layout: QVBoxLayout) -> None:
        self.col_version = QCheckBox(tr("SettingsColumnVersion"))
        self.col_version.setChecked(self.settings.show_column_version)
        self.col_folder = QCheckBox(tr("SettingsColumnFolder"))
        self.col_folder.setChecked(self.settings.show_column_folder)
        self.col_category = QCheckBox(tr("SettingsColumnCategory"))
        self.col_category.setChecked(self.settings.show_column_category)
        self.col_workshop = QCheckBox(tr("SettingsColumnWorkshop"))
        self.col_workshop.setChecked(self.settings.show_column_workshop)
        self.col_note = QCheckBox(tr("SettingsColumnNote"))
        self.col_note.setChecked(self.settings.show_column_note)
        for box, attr in (
            (self.col_version, "show_column_version"),
            (self.col_folder, "show_column_folder"),
            (self.col_category, "show_column_category"),
            (self.col_workshop, "show_column_workshop"),
            (self.col_note, "show_column_note"),
        ):
            box.toggled.connect(lambda v, a=attr: self._set_flag(a, v))
            layout.addWidget(box)

    def _behavior(self, layout: QVBoxLayout) -> None:
        self.auto_scan = QCheckBox(f"{tr('SettingsAutoScanTitle')} — {tr('SetupRecommended')}")
        self.auto_scan.setChecked(self.settings.auto_scan_conflicts)
        self.auto_scan.toggled.connect(lambda v: setattr(self.settings, "auto_scan_conflicts", v))
        layout.addWidget(self.auto_scan)
        self.start_tray = QCheckBox(tr("SettingsStartInTrayTitle"))
        self.start_tray.setChecked(self.settings.start_in_tray)
        self.start_tray.toggled.connect(lambda v: setattr(self.settings, "start_in_tray", v))
        layout.addWidget(self.start_tray)
        self.tips = QCheckBox(tr("SettingsTipOfDayTitle"))
        self.tips.setChecked(self.settings.tip_of_day_enabled)
        self.tips.toggled.connect(lambda v: setattr(self.settings, "tip_of_day_enabled", v))
        layout.addWidget(self.tips)

    def _quiet(self, layout: QVBoxLayout) -> None:
        layout.addWidget(label(tr("SetupQuietBody"), "secondary", wrap=True))
        quiet = QCheckBox(tr("SettingsQuietModeTitle"))
        quiet.setChecked(self.settings.quiet_mode)
        quiet.toggled.connect(lambda v: setattr(self.settings, "quiet_mode", v))
        layout.addWidget(quiet)

    def _tour(self, layout: QVBoxLayout) -> None:
        for key in ("SetupTourApply", "SetupTourProfiles", "SetupTourConflicts"):
            card = Card()
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 10, 12, 10)
            card_layout.addWidget(label(tr(key), "secondary", wrap=True))
            layout.addWidget(card)

    @staticmethod
    def _labeled(title: str, widget: QWidget) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(label(title, "fieldLabel"))
        layout.addWidget(widget)
        return wrap

    def _language_changed(self) -> None:
        code = str(self.language.currentData())
        self.settings.language = code

    def _dark_changed(self, checked: bool) -> None:
        self.settings.is_dark_mode = checked
        self._preview()

    def _density_changed(self) -> None:
        self.settings.set_density(str(self.density.currentData()))
        self._preview()

    def _font_changed(self) -> None:
        self.settings.font_scale = float(self.font_scale.currentData())
        self._preview()

    def _set_accent(self, color: str) -> None:
        self.settings.accent_color = color
        self._preview()

    def _set_flag(self, attr: str, value: bool) -> None:
        setattr(self.settings, attr, value)
        self._preview()

    def _preview(self) -> None:
        if self.on_preview:
            self.on_preview()

    def _sync_nav(self) -> None:
        last = self._index >= len(self.steps) - 1
        self.back.setEnabled(self._index > 0)
        self.next.setText(tr("SetupFinish") if last else tr("SetupNext"))
        if self.steps:
            self.stack.setCurrentIndex(self._index)

    def _back(self) -> None:
        if self._index > 0:
            self._index -= 1
            self._sync_nav()

    def _next(self) -> None:
        if self._index >= len(self.steps) - 1:
            self._finish()
            return
        self._index += 1
        self._sync_nav()

    def _finish(self) -> None:
        mark_setup_complete(self.settings, __version__)
        self.accept()
