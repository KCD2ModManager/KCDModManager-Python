"""Grouped mod context menu with pins, recent actions and optional search."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtGui import QAction, QShowEvent
from PySide6.QtWidgets import QLineEdit, QWidget, QWidgetAction

from kcd_mod_manager.application.settings import AppSettings
from kcd_mod_manager.domain.highlight import PRESETS
from kcd_mod_manager.domain.models import Mod, ModCategory
from kcd_mod_manager.i18n import tr
from kcd_mod_manager.ui.icons import swatch
from kcd_mod_manager.ui.theme import current_palette
from kcd_mod_manager.ui.widgets import RoundedMenu

Handler = Callable[..., None]


@dataclass(frozen=True, slots=True)
class MenuAction:
    id: str
    label_key: str
    slot: Callable[[], None]
    enabled: bool = True
    checkable: bool = False
    checked: bool = False


DEFAULT_PINS = ("note", "category", "folder", "delete")
MAX_RECENT = 5
MAX_PINS = 6


class SearchableMenu(RoundedMenu):
    """Rounded menu with a filter field that hides non-matching leaf actions."""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self._filter = QLineEdit()
        self._filter.setPlaceholderText(tr("ContextMenuSearchPlaceholder"))
        self._filter.setClearButtonEnabled(True)
        self._filter.textChanged.connect(self._apply_filter)
        holder = QWidgetAction(self)
        holder.setDefaultWidget(self._filter)
        self.addAction(holder)
        self.addSeparator()
        self._tracked: list[QAction] = []

    def track(self, action: QAction) -> QAction:
        self._tracked.append(action)
        return action

    def showEvent(self, event: QShowEvent) -> None:
        self._filter.clear()
        self._filter.setFocus()
        super().showEvent(event)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for action in self._tracked:
            if action.isSeparator() or action.menu() is not None:
                action.setVisible(not needle)
                continue
            action.setVisible(not needle or needle in action.text().casefold())


def remember_action(settings: AppSettings, action_id: str) -> None:
    recent = [a for a in settings.recent_menu_actions if a != action_id]
    recent.insert(0, action_id)
    settings.recent_menu_actions = recent[:MAX_RECENT]


def toggle_pin(settings: AppSettings, action_id: str, pinned: bool) -> None:
    pins = list(settings.pinned_menu_actions) or list(DEFAULT_PINS)
    if pinned and action_id not in pins:
        pins.append(action_id)
    elif not pinned and action_id in pins:
        pins = [p for p in pins if p != action_id]
    settings.pinned_menu_actions = pins[:MAX_PINS]


def _add(
    menu: RoundedMenu,
    item: MenuAction,
    *,
    track: SearchableMenu,
    on_triggered: Callable[[str], None],
) -> QAction:
    action = menu.addAction(tr(item.label_key))
    action.setEnabled(item.enabled)
    action.setCheckable(item.checkable)
    if item.checkable:
        action.setChecked(item.checked)

    def run(_checked: bool = False) -> None:
        on_triggered(item.id)
        item.slot()

    action.triggered.connect(run)
    track.track(action)
    return action


def build_mod_menu(
    parent: QWidget,
    mod: Mod,
    *,
    settings: AppSettings,
    categories: list[ModCategory],
    workshop_allowed: bool,
    local: bool,
    reorder_allowed: bool,
    in_conflict: bool,
    handlers: dict[str, Handler],
    on_action: Callable[[str], None],
) -> SearchableMenu:
    menu = SearchableMenu("", parent)
    catalog = _catalog(
        mod,
        workshop_allowed=workshop_allowed,
        local=local,
        reorder_allowed=reorder_allowed,
        in_conflict=in_conflict,
        handlers=handlers,
    )
    by_id = {item.id: item for item in catalog}

    pins = [a for a in (settings.pinned_menu_actions or list(DEFAULT_PINS)) if a in by_id][:MAX_PINS]
    if pins:
        for action_id in pins:
            _add(menu, by_id[action_id], track=menu, on_triggered=on_action)
        menu.addSeparator()

    recent = [a for a in settings.recent_menu_actions if a in by_id and a not in pins][:MAX_RECENT]
    if recent:
        header = menu.addAction(tr("ContextMenuRecent"))
        header.setEnabled(False)
        for action_id in recent:
            _add(menu, by_id[action_id], track=menu, on_triggered=on_action)
        menu.addSeparator()

    groups: list[tuple[str, list[str]]] = [
        ("ContextMenuGroupEdit", ["rename", "note", "version", "mod_number"]),
        ("ContextMenuGroupOrganize", ["category", "clear_category", "highlight", "separator"]),
        ("ContextMenuGroupConflicts", ["ignore_conflicts", "disable_losers"]),
        (
            "ContextMenuGroupNexus",
            ["update_now", "update_check", "check_update", "endorse", "website"],
        ),
        ("ContextMenuGroupOrder", ["move_top", "move_bottom", "move_pos"]),
        ("ContextMenuGroupFile", ["manifest", "author_file", "folder", "copy_name", "copy_path", "delete"]),
    ]
    for title_key, ids in groups:
        items = [by_id[i] for i in ids if i in by_id]
        if not items:
            continue
        sub = menu.add_submenu(tr(title_key))
        for item in items:
            if item.id == "category":
                _fill_category_submenu(sub, menu, mod, categories, handlers, on_action)
                continue
            if item.id == "highlight":
                _fill_highlight_submenu(sub, menu, mod, settings, handlers, on_action)
                continue
            _add(sub, item, track=menu, on_triggered=on_action)

    pin_menu = menu.add_submenu(tr("ContextMenuConfigurePins"))
    for item in catalog:
        action = pin_menu.addAction(tr(item.label_key))
        action.setCheckable(True)
        action.setChecked(item.id in pins)

        def _pin(checked: bool = False, aid: str = item.id) -> None:
            handlers["toggle_pin"](aid, checked)

        action.triggered.connect(_pin)
    return menu


def _fill_category_submenu(
    parent_menu: RoundedMenu,
    track: SearchableMenu,
    mod: Mod,
    categories: list[ModCategory],
    handlers: dict[str, Handler],
    on_action: Callable[[str], None],
) -> None:
    cat_menu = parent_menu.add_submenu(tr("ContextMenuSetCategory"))
    cat_menu.setEnabled(bool(categories))
    for category in categories:
        action = cat_menu.addAction(category.name)
        action.setCheckable(True)
        action.setChecked(category.id == mod.category_id)

        def _set(_checked: bool = False, cid: str = category.id) -> None:
            on_action("category")
            handlers["set_category"](cid)

        action.triggered.connect(_set)
        track.track(action)


def _fill_highlight_submenu(
    parent_menu: RoundedMenu,
    track: SearchableMenu,
    mod: Mod,
    settings: AppSettings,
    handlers: dict[str, Handler],
    on_action: Callable[[str], None],
) -> None:
    highlight_menu = parent_menu.add_submenu(tr("ContextMenuSetHighlightColor"))
    dark = settings.is_dark_mode
    for preset_name, color in PRESETS.items():
        action = highlight_menu.addAction(
            swatch(color.for_theme(dark), current_palette().separator),
            tr(f"Highlight{preset_name.capitalize()}"),
        )

        def _set(_checked: bool = False, c: Any = color) -> None:
            on_action("highlight")
            handlers["set_highlight"](c)

        action.triggered.connect(_set)
        track.track(action)
    remove = highlight_menu.addAction(tr("ContextMenuRemoveHighlight"))
    remove.setEnabled(mod.highlight is not None)

    def _clear(_checked: bool = False) -> None:
        on_action("highlight")
        handlers["set_highlight"](None)

    remove.triggered.connect(_clear)
    track.track(remove)


def _catalog(
    mod: Mod,
    *,
    workshop_allowed: bool,
    local: bool,
    reorder_allowed: bool,
    in_conflict: bool,
    handlers: dict[str, Handler],
) -> list[MenuAction]:
    items = [
        MenuAction("rename", "ContextMenuChangeModName", handlers["rename"]),
        MenuAction("note", "ContextMenuChangeNote", handlers["note"]),
        MenuAction("version", "ContextMenuOverrideVersion", handlers["version"], enabled=workshop_allowed),
        MenuAction(
            "mod_number", "ContextMenuChangeModNumber", handlers["mod_number"], enabled=workshop_allowed
        ),
        MenuAction("category", "ContextMenuSetCategory", handlers["category_dialog"]),
        MenuAction(
            "clear_category",
            "ContextMenuClearCategory",
            handlers["clear_category"],
            enabled=mod.has_category,
        ),
        MenuAction("highlight", "ContextMenuSetHighlightColor", lambda: None),
        MenuAction("separator", "ContextMenuToggleSeparator", handlers["separator"], enabled=local),
        MenuAction(
            "ignore_conflicts",
            "ContextMenuIgnoreConflicts",
            handlers["ignore_conflicts"],
            checkable=True,
            checked=mod.ignored_in_conflict_detector,
        ),
    ]
    if in_conflict:
        items.append(
            MenuAction("disable_losers", "ContextMenuDisableConflictLosers", handlers["disable_losers"])
        )
    if mod.has_update:
        items.append(
            MenuAction(
                "update_now",
                "ContextMenuUpdateNow",
                handlers["update_now"],
                enabled=workshop_allowed,
            )
        )
    items.extend(
        [
            MenuAction(
                "update_check",
                "ContextMenuToggleUpdateCheck",
                handlers["update_check"],
                enabled=workshop_allowed,
                checkable=True,
                checked=mod.update_checks_enabled,
            ),
            MenuAction(
                "check_update",
                "ContextMenuCheckForUpdate",
                handlers["check_update"],
                enabled=workshop_allowed,
            ),
            MenuAction("endorse", "ContextMenuEndorseMod", handlers["endorse"], enabled=workshop_allowed),
            MenuAction("website", "ContextMenuVisitWebsite", handlers["website"], enabled=workshop_allowed),
            MenuAction("move_top", "ContextMenuMoveToTop", handlers["move_top"], enabled=reorder_allowed),
            MenuAction(
                "move_bottom", "ContextMenuMoveToBottom", handlers["move_bottom"], enabled=reorder_allowed
            ),
            MenuAction(
                "move_pos", "ContextMenuMoveToPosition", handlers["move_pos"], enabled=reorder_allowed
            ),
            MenuAction("manifest", "UpdateManifestText", handlers["manifest"], enabled=local),
            MenuAction(
                "author_file",
                "ContextMenuEditAuthorFile",
                handlers["author_file"],
                enabled=local and mod.path is not None,
            ),
            MenuAction("folder", "ToolTipOpenFolder", handlers["folder"], enabled=mod.path is not None),
            MenuAction("copy_name", "ContextMenuCopyFolderName", handlers["copy_name"]),
            MenuAction(
                "copy_path", "ContextMenuCopyPath", handlers["copy_path"], enabled=mod.path is not None
            ),
            MenuAction("delete", "ToolTipDeleteMod", handlers["delete"], enabled=local),
        ]
    )
    return items
