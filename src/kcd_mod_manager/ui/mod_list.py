"""Mod list: item model (with internal drag & drop) and the painted row delegate."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html import escape

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QHelpEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QWidget,
)

from kcd_mod_manager.domain.models import Mod
from kcd_mod_manager.i18n import tr
from kcd_mod_manager.ui import icons
from kcd_mod_manager.ui.theme import Palette

MOD_ROLE = Qt.ItemDataRole.UserRole + 1
MIME_TYPE = "application/x-kcdmm-mod-id"

ModelIndex = QModelIndex | QPersistentModelIndex


class ModListModel(QAbstractListModel):
    move_requested = Signal(str, int)
    """(mod id, target row among the visible mods)"""

    def __init__(self, parent: object = None) -> None:
        super().__init__(parent)  # type: ignore[arg-type]
        self._mods: list[Mod] = []
        self.reorder_allowed = True

    @property
    def mods(self) -> list[Mod]:
        return self._mods

    def set_mods(self, mods: Sequence[Mod]) -> None:
        self.beginResetModel()
        self._mods = list(mods)
        self.endResetModel()

    def refresh_rows(self) -> None:
        if self._mods:
            self.dataChanged.emit(self.index(0), self.index(len(self._mods) - 1))

    def mod_at(self, row: int) -> Mod | None:
        return self._mods[row] if 0 <= row < len(self._mods) else None

    def row_of(self, mod: Mod) -> int:
        try:
            return self._mods.index(mod)
        except ValueError:
            return -1

    def rowCount(self, parent: ModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._mods)

    def data(self, index: ModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        mod = self.mod_at(index.row()) if index.isValid() else None
        if mod is None:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return mod.name
        if role == MOD_ROLE:
            return mod
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return f"{mod.name} {mod.version}"
        return None

    def flags(self, index: ModelIndex) -> Qt.ItemFlag:
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not index.isValid():
            return base | Qt.ItemFlag.ItemIsDropEnabled if self.reorder_allowed else base
        if self.reorder_allowed:
            base |= Qt.ItemFlag.ItemIsDragEnabled
        return base

    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        return [MIME_TYPE]

    def mimeData(self, indexes: Sequence[QModelIndex]) -> QMimeData:
        data = QMimeData()
        mod = self.mod_at(indexes[0].row()) if indexes else None
        if mod is not None:
            data.setData(MIME_TYPE, mod.id.encode("utf-8"))
        return data

    def canDropMimeData(
        self, data: QMimeData, action: Qt.DropAction, row: int, column: int, parent: ModelIndex
    ) -> bool:
        return self.reorder_allowed and data.hasFormat(MIME_TYPE)

    def dropMimeData(
        self, data: QMimeData, action: Qt.DropAction, row: int, column: int, parent: ModelIndex
    ) -> bool:
        if not self.canDropMimeData(data, action, row, column, parent):
            return False
        mod_id = bytes(data.data(MIME_TYPE).data()).decode("utf-8")
        source = next((i for i, m in enumerate(self._mods) if m.id == mod_id), -1)
        if source < 0:
            return False
        if row < 0:
            row = parent.row() if parent.isValid() else len(self._mods)
        target = row - 1 if row > source else row
        if target != source:
            self.move_requested.emit(mod_id, target)
        # The move is applied by the window (persisted, then the model is reset); returning False
        # keeps Qt from removing the source row itself.
        return False


# --------------------------------------------------------------------------- view
class ModListView(QListView):
    """List view whose drag auto-scroll gets faster the closer the cursor is to (or past) an edge.

    Qt's built-in auto-scroll starts at one pixel per tick in per-pixel scroll mode and only
    reacts inside a 16 px margin, which makes reordering long lists impractical.
    """

    EDGE = 60
    MAX_STEP = 30
    MIN_STEP = 3
    INTERVAL_MS = 16

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoScroll(False)
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(self.INTERVAL_MS)
        self._scroll_timer.timeout.connect(self._auto_scroll)

    def edge_step(self, y: int) -> int:
        """Pixels to scroll per tick for a cursor at viewport position ``y`` (negative = up)."""
        height = self.viewport().height()
        edge = max(1, min(self.EDGE, height // 4))
        if y < edge:
            depth = edge - y
        elif y > height - edge:
            depth = height - edge - y
        else:
            return 0
        speed = max(self.MIN_STEP, round(self.MAX_STEP * min(abs(depth), edge) / edge))
        return -speed if depth > 0 else speed

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        self._scroll_timer.start()
        try:
            super().startDrag(supported_actions)
        finally:
            self._scroll_timer.stop()

    def _auto_scroll(self) -> None:
        step = self.edge_step(self.viewport().mapFromGlobal(QCursor.pos()).y())
        if step:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + step)


# --------------------------------------------------------------------------- delegate
@dataclass(frozen=True, slots=True)
class RowMetrics:
    height: int
    margin_y: int
    button: int
    name_px: int
    text_pad_y: int


STANDARD_ROW = RowMetrics(height=60, margin_y=3, button=28, name_px=14, text_pad_y=5)
COMPACT_ROW = RowMetrics(height=32, margin_y=1, button=24, name_px=13, text_pad_y=0)
SPACIOUS_ROW = RowMetrics(height=72, margin_y=4, button=30, name_px=15, text_pad_y=8)
DENSITY_METRICS = {
    "compact": COMPACT_ROW,
    "comfortable": STANDARD_ROW,
    "spacious": SPACIOUS_ROW,
}
ROW_MARGIN_X = 0
PAD_X = 14
SELECTION_BAR = 3
BUTTON_GAP = 2
ICON_SIZE = 16
VERSION_WIDTH = 96
FOLDER_WIDTH = 140
CATEGORY_WIDTH = 130
DISABLED_OPACITY = 0.6

BUTTON_COLORS = {
    "update": "accent_text",
    "up": "success",
    "down": "accent_text",
    "delete": "error",
    "folder": "text_secondary",
    "more": "text_secondary",
}
BUTTON_ICONS = {
    "update": "update",
    "up": "up",
    "down": "down",
    "delete": "delete",
    "folder": "folder",
    "more": "more",
}


@dataclass(slots=True)
class RowLayout:
    card: QRect
    checkbox: QRect
    warning: QRect
    text: QRect
    version: QRect
    folder: QRect
    category: QRect
    """Empty in the standard layout, where the category is the subtitle under the name."""
    buttons: dict[str, QRect] = field(default_factory=dict)


ButtonPredicate = Callable[[Mod, str], bool]


def _font(base: QFont, pixels: int, *, bold: bool = False, italic: bool = False) -> QFont:
    font = QFont(base)
    font.setPixelSize(pixels)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    font.setItalic(italic)
    return font


class ModDelegate(QStyledItemDelegate):
    toggled = Signal(object)
    action = Signal(str, object, QPoint)
    """(action name, mod, global position for menus)"""

    BUTTONS = ("update", "up", "down", "delete", "folder", "more")

    def __init__(self, view: QListView, palette: Palette, dark: bool) -> None:
        super().__init__(view)
        self._view = view
        self.palette = palette
        self.dark = dark
        self.button_enabled: ButtonPredicate = lambda _mod, _name: True
        self._pressed: tuple[int, str] | None = None
        self.density = "comfortable"
        self.show_version = True
        self.show_category = True
        self.show_workshop = True
        self.show_folder_column = True
        self.show_note = False
        self.show_up_down = True
        self.show_delete = True
        self.show_folder = True
        self.conflict_winners: set[str] = set()
        self.conflict_participants: set[str] = set()
        self.issues: dict[str, list[str]] = {}
        """Mod id -> problem texts from the authors' hints."""

    @property
    def compact(self) -> bool:
        return self.density == "compact"

    @compact.setter
    def compact(self, value: bool) -> None:
        if value:
            self.density = "compact"
        elif self.density == "compact":
            self.density = "comfortable"

    def set_theme(self, palette: Palette, dark: bool) -> None:
        self.palette, self.dark = palette, dark

    def apply_column_flags(
        self,
        *,
        density: str,
        version: bool = True,
        category: bool = True,
        workshop: bool = True,
        note: bool = False,
        folder_column: bool = True,
        up_down: bool = True,
        delete: bool = True,
        folder: bool = True,
    ) -> None:
        self.density = density if density in DENSITY_METRICS else "comfortable"
        self.show_version = version
        self.show_category = category
        self.show_workshop = workshop
        self.show_note = note
        self.show_folder_column = folder_column
        self.show_up_down = up_down
        self.show_delete = delete
        self.show_folder = folder

    @property
    def metrics(self) -> RowMetrics:
        return DENSITY_METRICS.get(self.density, STANDARD_ROW)

    # ------------------------------------------------------------------ geometry
    def sizeHint(self, option: QStyleOptionViewItem, index: ModelIndex) -> QSize:
        return QSize(400, self.metrics.height)

    def _has_warning(self, mod: Mod) -> bool:
        return not mod.is_compatible or mod.id in self.issues

    def layout(self, rect: QRect, mod: Mod) -> RowLayout:
        m = self.metrics
        card = rect.adjusted(ROW_MARGIN_X, m.margin_y, -ROW_MARGIN_X, -m.margin_y)
        cy = card.center().y()
        checkbox = QRect(card.left() + PAD_X, cy - 9, 18, 18)
        warning = QRect(checkbox.right() + 7, cy - 9, 18 if self._has_warning(mod) else 0, 18)
        buttons: dict[str, QRect] = {}
        x = card.right() - PAD_X + 3
        for name in reversed(self.BUTTONS):
            if name == "update" and not mod.has_update:
                continue
            if name in ("up", "down") and not self.show_up_down:
                continue
            if name == "delete" and not self.show_delete:
                continue
            if name == "folder" and not self.show_folder:
                continue
            x -= m.button
            buttons[name] = QRect(x, cy - m.button // 2, m.button, m.button)
            x -= BUTTON_GAP
        category = QRect()
        if self.compact and self.show_category:
            category = QRect(x - CATEGORY_WIDTH - 6, card.top(), CATEGORY_WIDTH, card.height())
            x = category.left()
        version = QRect()
        if self.show_version:
            version = QRect(x - VERSION_WIDTH - 6, card.top(), VERSION_WIDTH, card.height())
            x = version.left()
        folder = QRect()
        if self.show_folder_column:
            folder = QRect(x - FOLDER_WIDTH - 6, card.top(), FOLDER_WIDTH, card.height())
            x = folder.left()
        text_left = (warning.right() if warning.width() else checkbox.right()) + 9
        text = QRect(
            text_left,
            card.top() + m.text_pad_y,
            max(10, x - text_left - 10),
            card.height() - 2 * m.text_pad_y,
        )
        return RowLayout(card, checkbox, warning, text, version, folder, category, buttons)

    # ------------------------------------------------------------------ painting
    def _background(self, mod: Mod, state: QStyle.StateFlag) -> QColor:
        p = self.palette
        if state & QStyle.StateFlag.State_Selected:
            return QColor(p.menu_highlight)
        if state & QStyle.StateFlag.State_MouseOver:
            return QColor(p.row_hover)
        if mod.highlight is not None:
            return QColor(mod.highlight.for_theme(self.dark))
        return QColor(p.panel)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: ModelIndex) -> None:
        mod = index.data(MOD_ROLE)
        if not isinstance(mod, Mod):
            return
        p = self.palette
        rect: QRect = option.rect  # type: ignore[attr-defined]
        state = option.state  # type: ignore[attr-defined]
        base_font = QFont(option.font)  # type: ignore[attr-defined]
        lay = self.layout(rect, mod)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        selected = bool(state & QStyle.StateFlag.State_Selected)
        card = QRectF(lay.card).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(p.accent_text if selected else p.separator), 1))
        painter.setBrush(self._background(mod, state))
        painter.drawRoundedRect(card, 4, 4)
        if selected:
            bar = QPainterPath()
            bar.addRoundedRect(card, 4, 4)
            painter.save()
            painter.setClipPath(bar)
            painter.fillRect(
                QRectF(card.left(), card.top(), SELECTION_BAR, card.height()), QColor(p.accent_text)
            )
            painter.restore()
        elif mod.id in self.conflict_winners:
            bar = QPainterPath()
            bar.addRoundedRect(card, 4, 4)
            painter.save()
            painter.setClipPath(bar)
            painter.fillRect(
                QRectF(card.right() - SELECTION_BAR, card.top(), SELECTION_BAR, card.height()),
                QColor(p.success),
            )
            painter.restore()
        elif mod.id in self.conflict_participants:
            bar = QPainterPath()
            bar.addRoundedRect(card, 4, 4)
            painter.save()
            painter.setClipPath(bar)
            painter.fillRect(
                QRectF(card.right() - SELECTION_BAR, card.top(), SELECTION_BAR, card.height()),
                QColor(p.warning),
            )
            painter.restore()

        content_opacity = 1.0 if mod.is_enabled else DISABLED_OPACITY
        painter.setOpacity(content_opacity)
        self._paint_checkbox(painter, lay.checkbox, mod.is_enabled)
        if self._has_warning(mod):
            icons.paint(painter, "warning_filled", lay.warning, p.warning, ICON_SIZE)
        self._paint_text(painter, lay, mod, base_font)

        meta_font = _font(base_font, 12)
        if lay.folder.width():
            folder_name = mod.path.name if mod.path is not None else mod.id
            painter.setFont(meta_font)
            painter.setPen(QColor(p.text_secondary))
            painter.drawText(
                lay.folder,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                QFontMetrics(meta_font).elidedText(
                    folder_name, Qt.TextElideMode.ElideMiddle, lay.folder.width()
                ),
            )
        version_font = _font(base_font, 12, italic=True)
        painter.setFont(version_font)
        if mod.has_update and mod.latest_version:
            version_text = f"{mod.version or '?'} → {mod.latest_version}"
            painter.setPen(QColor(p.primary))
        else:
            version_text = mod.version or ""
            painter.setPen(QColor(p.text_secondary))
        painter.drawText(
            lay.version,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            QFontMetrics(version_font).elidedText(
                version_text, Qt.TextElideMode.ElideLeft, lay.version.width()
            ),
        )
        if lay.category.width() and mod.category_name:
            category_font = _font(base_font, 12)
            painter.setFont(category_font)
            painter.drawText(
                lay.category,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                QFontMetrics(category_font).elidedText(
                    mod.category_name, Qt.TextElideMode.ElideRight, lay.category.width()
                ),
            )
        painter.setOpacity(1.0)
        self._paint_buttons(painter, lay, mod, index.row(), selected)

        if mod.has_separator_after:
            painter.setPen(QPen(QColor(p.accent_text), 2))
            y = rect.bottom()
            painter.drawLine(rect.left() + 12, y, rect.right() - 12, y)
        painter.restore()

    def _paint_text(self, painter: QPainter, lay: RowLayout, mod: Mod, base_font: QFont) -> None:
        p = self.palette
        name_font = _font(base_font, self.metrics.name_px)
        small = _font(base_font, 12)
        badge_font = _font(base_font, 10)
        fm = QFontMetrics(name_font)
        subtitle_parts: list[str] = []
        # Compact rows are single-line (32px); folder/category live in column/tooltip there.
        # When a dedicated folder column is on, skip folder in the subtitle to avoid duplication.
        if not self.compact:
            if not self.show_folder_column:
                folder = mod.path.name if mod.path is not None else mod.id
                if folder and folder.casefold() != (mod.name or "").casefold():
                    subtitle_parts.append(folder)
            if self.show_category and mod.category_name:
                subtitle_parts.append(mod.category_name)
        if self.show_note and mod.note:
            subtitle_parts.append(mod.note)
        has_subtitle = bool(subtitle_parts)
        name_height = fm.height()
        block = name_height + (QFontMetrics(small).height() + 1 if has_subtitle else 0)
        top = lay.text.top() + (lay.text.height() - block) // 2
        name_rect = QRect(lay.text.left(), top, lay.text.width(), name_height)

        badges: list[tuple[str, str]] = []
        if mod.missing_from_order:
            badges.append((tr("OrderPendingBadgeText"), "warning"))
        if self.show_workshop and mod.is_workshop_mod:
            badges.append((tr("WorkshopBadgeText"), "secondary"))
        badge_fm = QFontMetrics(badge_font)
        badge_gap = 6
        badges_width = sum(badge_fm.horizontalAdvance(text) + 12 + badge_gap for text, _ in badges)
        elided = fm.elidedText(
            mod.name, Qt.TextElideMode.ElideRight, max(10, name_rect.width() - badges_width - 4)
        )
        painter.setFont(name_font)
        painter.setPen(QColor(p.text if mod.is_enabled else p.text_disabled))
        painter.drawText(name_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)

        badge_x = name_rect.left() + fm.horizontalAdvance(elided) + 8
        for badge_text, kind in badges:
            badge_width = badge_fm.horizontalAdvance(badge_text) + 12
            badge_height = badge_fm.height() + 4
            badge = QRectF(
                badge_x,
                name_rect.center().y() - badge_height / 2 + 1,
                badge_width,
                badge_height,
            )
            border = QColor(p.warning if kind == "warning" else p.separator)
            fill = QColor(p.warning if kind == "warning" else p.panel)
            if kind == "warning":
                fill.setAlpha(40)
            painter.setPen(QPen(border, 1))
            painter.setBrush(fill)
            painter.drawRoundedRect(badge.adjusted(0.5, 0.5, -0.5, -0.5), badge_height / 2, badge_height / 2)
            painter.setPen(QColor(p.warning if kind == "warning" else p.text_secondary))
            painter.setFont(badge_font)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, badge_text)
            badge_x += badge_width + badge_gap

        if has_subtitle:
            sub_rect = QRect(lay.text.left(), name_rect.bottom() + 1, lay.text.width(), lay.text.height())
            painter.setFont(small)
            painter.setPen(QColor(p.text_secondary))
            painter.drawText(
                sub_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                QFontMetrics(small).elidedText(
                    " · ".join(subtitle_parts), Qt.TextElideMode.ElideRight, sub_rect.width()
                ),
            )

    def _paint_buttons(self, painter: QPainter, lay: RowLayout, mod: Mod, row: int, selected: bool) -> None:
        p = self.palette
        cursor = self._view.viewport().mapFromGlobal(QCursor.pos())
        for name, button in lay.buttons.items():
            enabled = self.button_enabled(mod, name)
            if enabled and button.contains(cursor):
                fill = QColor(p.row_hover if selected else p.selected)
                if self._pressed == (row, name):
                    fill = fill.darker(112)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawRoundedRect(QRectF(button), 4, 4)
            color = str(getattr(p, BUTTON_COLORS[name]))
            icons.paint(painter, BUTTON_ICONS[name], button, color, ICON_SIZE, 1.0 if enabled else 0.35)

    def _paint_checkbox(self, painter: QPainter, rect: QRect, checked: bool) -> None:
        p = self.palette
        box = QRectF(rect).adjusted(0.75, 0.75, -0.75, -0.75)
        painter.setPen(QPen(QColor(p.primary if checked else p.input_border), 1.5))
        painter.setBrush(QColor(p.primary if checked else p.input_bg))
        painter.drawRoundedRect(box, 3, 3)
        if checked:
            painter.setPen(QPen(QColor("#FFFFFF"), 2, c=Qt.PenCapStyle.RoundCap, j=Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ox, oy = rect.left() + 1, rect.top() + 2
            path = QPainterPath(QPointF(ox + 3, oy + 7))
            path.lineTo(QPointF(ox + 7, oy + 11))
            path.lineTo(QPointF(ox + 13, oy + 3))
            painter.drawPath(path)

    # ------------------------------------------------------------------ interaction
    def editorEvent(
        self, event: QEvent, model: object, option: QStyleOptionViewItem, index: ModelIndex
    ) -> bool:
        mod = index.data(MOD_ROLE)
        if not isinstance(mod, Mod):
            return False
        if event.type() == QEvent.Type.MouseMove:
            self._view.viewport().update()
            return False
        if not isinstance(event, QMouseEvent) or event.button() != Qt.MouseButton.LeftButton:
            return False
        pos = event.position().toPoint()
        lay = self.layout(option.rect, mod)  # type: ignore[attr-defined]
        if event.type() == QEvent.Type.MouseButtonPress:
            for name, button in lay.buttons.items():
                if button.contains(pos) and self.button_enabled(mod, name):
                    self._pressed = (index.row(), name)
                    self._view.viewport().update(option.rect)  # type: ignore[attr-defined]
                    return True
            return False
        if event.type() not in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick):
            return False
        self._pressed = None
        self._view.viewport().update(option.rect)  # type: ignore[attr-defined]
        if lay.checkbox.adjusted(-4, -4, 4, 4).contains(pos):
            if event.type() == QEvent.Type.MouseButtonRelease:
                self.toggled.emit(mod)
            return True
        for name, button in lay.buttons.items():
            if button.contains(pos):
                if event.type() == QEvent.Type.MouseButtonRelease and self.button_enabled(mod, name):
                    global_pos = self._view.viewport().mapToGlobal(button.bottomLeft())
                    self.action.emit(name, mod, global_pos)
                return True
        return False

    def helpEvent(
        self, event: QHelpEvent, view: QAbstractItemView, option: QStyleOptionViewItem, index: ModelIndex
    ) -> bool:
        mod = index.data(MOD_ROLE)
        if not isinstance(mod, Mod) or event.type() != QEvent.Type.ToolTip:
            return super().helpEvent(event, view, option, index)
        lay = self.layout(option.rect, mod)  # type: ignore[attr-defined]
        pos = event.pos()
        tips = {
            "update": tr("ToolTipUpdateAvailable")
            + (f" ({mod.latest_version})" if mod.latest_version else ""),
            "up": tr("ToolTipMoveUp"),
            "down": tr("ToolTipMoveDown"),
            "delete": tr("ToolTipDeleteMod"),
            "folder": tr("ToolTipOpenFolder"),
            "more": tr("ToolTipMoreOptions"),
        }
        text = ""
        for name, button in lay.buttons.items():
            if button.contains(pos):
                text = tips[name]
        if not text and self._has_warning(mod) and lay.warning.contains(pos):
            lines = list(self.issues.get(mod.id, ()))
            if not mod.is_compatible:
                lines.append(f"gameVersion: {mod.game_version or '?'}")
            # Issue texts contain author-supplied words: never let Qt guess they are HTML.
            text = "<br>".join(escape(line) for line in lines)
            text = f"<qt>{text}</qt>"
        if not text and lay.folder.width() and lay.folder.contains(pos):
            text = mod.path.name if mod.path is not None else mod.id
        if not text and lay.text.contains(pos):
            parts = [mod.name]
            folder = mod.path.name if mod.path is not None else mod.id
            if folder and folder.casefold() != (mod.name or "").casefold():
                parts.append(folder)
            if mod.missing_from_order:
                parts.append(tr("OrderPendingBadgeTooltip"))
            if mod.is_workshop_mod:
                parts.append(tr("WorkshopBadgeTooltip"))
            if mod.note:
                parts.append(mod.note)
            text = "\n".join(parts)
        if text:
            QToolTip.showText(event.globalPos(), text, view)
            return True
        QToolTip.hideText()
        return True
