"""
ui/notes_tree.py
Albero gerarchico stile Samsung Notes per la sidebar di FlowNotes:
- Cartelle e sottocartelle annidabili con indentazione 19px e linee guida verticali
- Icone cartella vettoriali colorate + badge numerico ricorsivo a destra
- Foglie distinte per tipo (📄 Nota, 🎙️ Sbobina con audio, ✅ Studiata)
- Azioni rapide su hover/tasto destro (+ Sottocartella, Colore, Rinomina, Elimina)
- Drag & Drop interno persistente su SQLite
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QMimeData, QModelIndex, QPoint, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)


FOLDER_PALETTE: List[tuple[str, str]] = [
    ("Indigo", "#6366F1"),
    ("Cielo", "#0EA5E9"),
    ("Smeraldo", "#10B981"),
    ("Ambra", "#F59E0B"),
    ("Rosa", "#EC4899"),
    ("Viola", "#8B5CF6"),
    ("Teal", "#14B8A6"),
    ("Corallo", "#F43F5E"),
    ("Lime", "#84CC16"),
    ("Ardesia", "#64748B"),
]

ROLE_NODE_DATA = Qt.ItemDataRole.UserRole
ROLE_COUNT = Qt.ItemDataRole.UserRole + 1
ROLE_FOLDER_COLOR = Qt.ItemDataRole.UserRole + 2
ROLE_IS_FOLDER = Qt.ItemDataRole.UserRole + 3
ROLE_LOCKED_FOLDER = Qt.ItemDataRole.UserRole + 4
ROLE_STATUS_ICON = Qt.ItemDataRole.UserRole + 5
ROLE_ACTIVITY_DOT = Qt.ItemDataRole.UserRole + 6


def make_vector_folder_icon(color_hex: str, size: int = 18) -> QIcon:
    """Disegna un'icona cartella vettoriale nitida con QPainterPath."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    base = QColor(color_hex or "#6366F1")
    tab_col = base.darker(118)

    # Linguetta superiore
    tab = QPainterPath()
    tab.moveTo(1.5, 4.5)
    tab.lineTo(6.8, 4.5)
    tab.lineTo(8.3, 6.3)
    tab.lineTo(1.5, 6.3)
    tab.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(tab_col))
    p.drawPath(tab)

    # Corpo cartella
    body = QPainterPath()
    body.addRoundedRect(QRectF(1.5, 5.5, size - 3.0, size - 7.8), 2.5, 2.5)
    p.setBrush(QBrush(base))
    p.drawPath(body)
    p.end()
    return QIcon(pm)


class SamsungNotesItemDelegate(QStyledItemDelegate):
    """Delegate per disegnare badge contatori a destra e pulsante azioni su hover."""

    def __init__(self, tree: "SamsungNotesTreeWidget"):
        super().__init__(tree)
        self._tree = tree

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.textElideMode = Qt.TextElideMode.ElideRight

        is_folder = bool(index.data(ROLE_IS_FOLDER))
        count_val = index.data(ROLE_COUNT)
        is_hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        is_locked = bool(index.data(ROLE_LOCKED_FOLDER))
        status_icon = index.data(ROLE_STATUS_ICON)
        dot_color = index.data(ROLE_ACTIVITY_DOT)

        # Copia esplicita del QRect (evita aliasing mutabile di Qt/SIP) ancorata al viewport reale
        raw_rect = QRect(opt.rect)
        vp_right = self._tree.viewport().rect().right() if self._tree is not None else raw_rect.right()
        eff_right = min(raw_rect.right(), vp_right)
        saved_rect = QRect(raw_rect.left(), raw_rect.top(), max(0, eff_right - raw_rect.left() + 1), raw_rect.height())

        # Colonna destra allineata verticalmente: badge sempre nella stessa posizione fissa a destra
        right_reserve = 0
        if count_val is not None:
            right_reserve = 34
        if is_folder and not is_locked:
            right_reserve = max(right_reserve + 24, 58)
        elif isinstance(status_icon, QIcon) and not status_icon.isNull():
            right_reserve += 22
        if dot_color:
            right_reserve = max(right_reserve + 14, 24)

        if right_reserve > 0:
            avail_w = max(40, saved_rect.width() - right_reserve)
            opt.rect = QRect(saved_rect.left(), saved_rect.top(), avail_w, saved_rect.height())
            # Disegna prima l'highlight su tutta la riga
            style = opt.widget.style() if opt.widget else None
            if style is not None:
                bg_opt = QStyleOptionViewItem(option)
                bg_opt.rect = QRect(saved_rect)
                bg_opt.text = ""
                bg_opt.icon = QIcon()
                style.drawControl(QStyle.ControlElement.CE_ItemViewItem, bg_opt, painter, opt.widget)
                opt.backgroundBrush = QBrush(Qt.BrushStyle.NoBrush)
                opt.state &= ~QStyle.StateFlag.State_Selected
                opt.state &= ~QStyle.StateFlag.State_MouseOver

        painter.save()
        if right_reserve > 0:
            painter.setClipRect(opt.rect)
        super().paint(painter, opt, index)
        painter.restore()

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self._tree._palette
        row_rect = saved_rect
        cur_right = row_rect.right() - 8

        # Numero note fisso a destra, allineato su un'unica colonna verticale
        if count_val is not None:
            txt = str(count_val)
            bf = QFont("Segoe UI", 8)
            bf.setWeight(QFont.Weight.DemiBold)
            painter.setFont(bf)
            w = max(24.0, float(painter.fontMetrics().horizontalAdvance(txt) + 4))
            count_rect = QRectF(cur_right - w, row_rect.top(), w, row_rect.height())
            is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
            num_col = QColor(pal.get("title", "#F8FAFC") if is_selected else pal.get("subtitle", "#94A3B8"))
            painter.setPen(QPen(num_col))
            painter.drawText(count_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, txt)
            cur_right -= int(w) + 6

        # Pallino discreto attività non letta (categorie collassate)
        if dot_color:
            dc = QColor(str(dot_color))
            if dc.isValid():
                halo = QColor(dc)
                halo.setAlpha(65)
                cx = float(cur_right - 5)
                cy = float(row_rect.top() + row_rect.height() / 2.0)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(halo))
                painter.drawEllipse(QPoint(int(cx), int(cy)), 5, 5)
                painter.setBrush(QBrush(dc))
                painter.drawEllipse(QPoint(int(cx), int(cy)), 3, 3)
                cur_right -= 14

        # Icona vettoriale di stato a destra (es. lock attivo su nota di gruppo)
        if isinstance(status_icon, QIcon) and not status_icon.isNull():
            icon_sz = 14
            icon_rect = QRect(
                int(cur_right - icon_sz),
                int(row_rect.top() + (row_rect.height() - icon_sz) / 2.0),
                icon_sz,
                icon_sz,
            )
            status_icon.paint(painter, icon_rect)
            cur_right -= icon_sz + 4

        # Pulsante rapido ⋯ su hover per cartelle modificabili, a sinistra del numero
        if is_folder and not is_locked and is_hovered:
            btn_rect = QRectF(cur_right - 20, row_rect.top() + (row_rect.height() - 18) / 2.0, 20.0, 18.0)
            self._tree._hovered_action_rect = (btn_rect, index)
            btn_bg = QColor(pal.get("border", "#3F3F46"))
            btn_bg.setAlpha(130)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(btn_bg))
            painter.drawRoundedRect(btn_rect, 4.0, 4.0)
            painter.setPen(QPen(QColor(pal.get("title", "#F8FAFC"))))
            painter.drawText(btn_rect, Qt.AlignmentFlag.AlignCenter, "⋯")

        painter.restore()


class SamsungNotesTreeWidget(QTreeWidget):
    """QTreeWidget stile Samsung Notes con guide gerarchiche, drag & drop e azioni cartella."""

    noteMovedToFolder = pyqtSignal(int, int)       # note_id, target_folder_id
    folderMovedToParent = pyqtSignal(int, object)  # folder_id, new_parent_id (int | None)
    createSubfolderRequested = pyqtSignal(int)     # parent_folder_id
    renameFolderRequested = pyqtSignal(int)        # folder_id
    changeFolderColorRequested = pyqtSignal(int, str)  # folder_id, color_hex
    deleteFolderRequested = pyqtSignal(int)        # folder_id
    toggleNoteStudiedRequested = pyqtSignal(int)   # note_id
    toggleNoteFavoriteRequested = pyqtSignal(int)  # note_id
    trashNoteRequested = pyqtSignal(int)           # note_id
    restoreNoteRequested = pyqtSignal(int)         # note_id
    permanentDeleteNoteRequested = pyqtSignal(int) # note_id
    emptyTrashRequested = pyqtSignal()
    openInNewTabRequested = pyqtSignal(object)     # node_data tuple
    openInSplitRequested = pyqtSignal(object)      # node_data tuple
    nodeLeftClicked = pyqtSignal(object)           # node_data tuple
    nodeMiddleClicked = pyqtSignal(object)         # node_data tuple
    nodeDoubleClicked = pyqtSignal(object)         # node_data tuple
    toggleGroupNoteMaintenanceRequested = pyqtSignal(int, dict)  # group_id, note_item
    deleteGroupNoteRequested = pyqtSignal(int, dict)             # group_id, note_item
    addNoteToFavoritesRequested = pyqtSignal(int)                # note_id
    restoreNoteToFolderRequested = pyqtSignal(int, object)       # note_id, target_folder_id (int | None)
    groupNoteMovedToSubjectRequested = pyqtSignal(int, dict, str)  # group_id, note_item, target_subject
    createGroupChannelRequested = pyqtSignal(int, str)           # group_id, category_id
    togglePinGroupCategoryRequested = pyqtSignal(int, str)       # group_id, category_id
    renameGroupCategoryRequested = pyqtSignal(int, str)          # group_id, category_id
    deleteGroupCategoryRequested = pyqtSignal(int, str)          # group_id, category_id
    toggleGroupChannelPolicyRequested = pyqtSignal(int, dict)    # group_id, channel_dict
    deleteGroupChannelRequested = pyqtSignal(int, dict)          # group_id, channel_dict
    newGroupNoteInSubjectRequested = pyqtSignal(int, str)        # group_id, subject_name
    groupCategoryToggled = pyqtSignal(int, str, bool)            # group_id, category_id, is_expanded

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._palette: Dict[str, str] = {
            "border": "#2F2F37",
            "subtitle": "#94A3B8",
            "title": "#F8FAFC",
            "badge_bg": "#27272A",
            "badge_text": "#CBD5E1",
        }
        self._hovered_action_rect: Optional[tuple[QRectF, QModelIndex]] = None
        self._left_press_pos: Optional[QPoint] = None
        self._left_press_item: Optional[QTreeWidgetItem] = None

        self.setObjectName("NKTree")
        self.setHeaderHidden(True)
        self.setColumnCount(1)
        self.setIndentation(19)
        self.setAnimated(True)
        self.setMouseTracking(True)
        self.setRootIsDecorated(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.header().setStretchLastSection(True)
        self.header().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.setItemDelegate(SamsungNotesItemDelegate(self))

        # Stato auto-espansione su hover durante Drag & Drop (senza sporcare Smart Accordion)
        self._dnd_hover_item: Optional[QTreeWidgetItem] = None
        self._dnd_auto_expand_suppress: bool = False
        self._dnd_expand_timer = QTimer(self)
        self._dnd_expand_timer.setSingleShot(True)
        self._dnd_expand_timer.setInterval(550)
        self._dnd_expand_timer.timeout.connect(self._on_dnd_hover_expand_timeout)

        # Drag & Drop interno + verso TabBar/EditorPane
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

        # Menu contestuale tasto destro & hook Smart Accordion categorie gruppo
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self.itemExpanded.connect(self._on_item_expanded_sig)
        self.itemCollapsed.connect(self._on_item_collapsed_sig)

    def _on_item_expanded_sig(self, item: QTreeWidgetItem):
        self._emit_group_category_toggle(item, True)

    def _on_item_collapsed_sig(self, item: QTreeWidgetItem):
        self._emit_group_category_toggle(item, False)

    def _emit_group_category_toggle(self, item: QTreeWidgetItem, expanded: bool):
        if self.signalsBlocked() or getattr(self, "_dnd_auto_expand_suppress", False) or item is None:
            return
        data = item.data(0, ROLE_NODE_DATA)
        if data and data[0] == "group_category" and len(data) >= 3:
            cat_dict = data[2] if isinstance(data[2], dict) else {}
            cid = str(cat_dict.get("id") or "")
            if cid:
                self.groupCategoryToggled.emit(int(data[1]), cid, bool(expanded))

    def _on_dnd_hover_expand_timeout(self):
        item = self._dnd_hover_item
        if item is None or item.isExpanded():
            return
        self._dnd_auto_expand_suppress = True
        try:
            item.setExpanded(True)
        finally:
            self._dnd_auto_expand_suppress = False

    def _cancel_dnd_hover_expand(self):
        self._dnd_expand_timer.stop()
        self._dnd_hover_item = None

    def dragMoveEvent(self, event):
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        item = self.itemAt(pos)
        data = item.data(0, ROLE_NODE_DATA) if item is not None else None
        is_expandable = bool(
            item is not None
            and not item.isExpanded()
            and data
            and data[0] in ("group_category", "folder", "group_subject")
        )
        if is_expandable:
            if item is not self._dnd_hover_item:
                self._dnd_hover_item = item
                self._dnd_expand_timer.start()
        else:
            self._cancel_dnd_hover_expand()
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):
        self._cancel_dnd_hover_expand()
        super().dragLeaveEvent(event)

    def set_theme_palette(self, palette: Dict[str, str]):
        self._palette = dict(palette or {})
        self.viewport().update()

    def drawBranches(self, painter: QPainter, rect: QRect, index: QModelIndex):
        """Disegna linee guida verticali di gerarchia e freccetta pulita ▸ / ▾."""
        if not index.isValid():
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        guide_col = QColor(self._palette.get("border", "#3F3F46"))
        guide_col.setAlpha(95)
        painter.setPen(QPen(guide_col, 1.0))

        # Calcola profondità dell'item
        depth = 0
        p_idx = index.parent()
        while p_idx.isValid():
            depth += 1
            p_idx = p_idx.parent()

        ind = self.indentation()
        for d in range(depth):
            gx = rect.left() + d * ind + ind // 2
            painter.drawLine(gx, rect.top(), gx, rect.bottom())

        # Freccetta ▸ / ▾ per nodi con figli o cartelle
        item = self.itemFromIndex(index)
        is_folder = bool(index.data(ROLE_IS_FOLDER))
        has_children = item is not None and item.childCount() > 0
        if has_children or is_folder:
            arrow_x = rect.right() - ind + 3
            arrow_rect = QRectF(arrow_x, rect.top(), ind - 4, rect.height())
            arrow_col = QColor(self._palette.get("subtitle", "#94A3B8"))
            if not has_children:
                arrow_col.setAlpha(70)
            painter.setPen(QPen(arrow_col))
            af = QFont("Segoe UI", 8)
            painter.setFont(af)
            glyph = "▾" if self.isExpanded(index) else "▸"
            painter.drawText(arrow_rect, Qt.AlignmentFlag.AlignCenter, glyph)

        painter.restore()

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.MiddleButton:
            item = self.itemAt(event.pos())
            if item is not None:
                data = item.data(0, ROLE_NODE_DATA)
                if data and data[0] in ("note", "trashed_note", "group_note", "group_board", "group_channel"):
                    self.nodeMiddleClicked.emit(data)
                    event.accept()
                    return
        if event.button() == Qt.MouseButton.LeftButton:
            self._left_press_pos = event.pos()
            self._left_press_item = self.itemAt(event.pos())
            if self._hovered_action_rect is not None:
                btn_rect, idx = self._hovered_action_rect
                if btn_rect.contains(event.position()):
                    item = self.itemFromIndex(idx)
                    if item is not None:
                        self._left_press_pos = None
                        self._open_item_menu(item, self.viewport().mapToGlobal(event.pos()))
                        return
            item = self.itemAt(event.pos())
            if item is not None and bool(item.data(0, ROLE_IS_FOLDER)):
                idx = self.indexAt(event.pos())
                v_rect = self.visualRect(idx)
                # Se l'utente clicca sul nome/icona (dentro visualRect, non sulla freccetta dei rami),
                # alterna espansione/chiusura della cartella in aggiunta alla selezione
                super().mousePressEvent(event)
                if v_rect.contains(event.pos()):
                    item.setExpanded(not item.isExpanded())
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton and self._left_press_pos is not None:
            dist = (event.pos() - self._left_press_pos).manhattanLength()
            item = self.itemAt(event.pos())
            if dist < QApplication.startDragDistance() and item is not None and item is self._left_press_item:
                data = item.data(0, ROLE_NODE_DATA)
                if data and data[0] in ("note", "trashed_note", "group_note", "group_board", "group_channel", "todos", "graph"):
                    self.nodeLeftClicked.emit(data)
            self._left_press_pos = None
            self._left_press_item = None
        super().mouseReleaseEvent(event)

    def mimeTypes(self) -> List[str]:
        types = list(super().mimeTypes())
        if "application/x-flownotes-node" not in types:
            types.append("application/x-flownotes-node")
        return types

    def mimeData(self, items: List[QTreeWidgetItem]) -> QMimeData:
        md = super().mimeData(items)
        if items:
            data = items[0].data(0, ROLE_NODE_DATA)
            if data and data[0] in ("note", "trashed_note", "group_note", "group_board", "group_channel"):
                try:
                    md.setData("application/x-flownotes-node", json.dumps(list(data)).encode("utf-8"))
                except Exception:
                    pass
        return md

    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.pos())
            if item is not None:
                data = item.data(0, ROLE_NODE_DATA)
                if data and data[0] in ("note", "trashed_note", "group_note", "group_board", "group_channel"):
                    self.nodeDoubleClicked.emit(data)
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event):
        self._hovered_action_rect = None
        self.viewport().update()
        super().leaveEvent(event)

    def _on_context_menu(self, pos: QPoint):
        item = self.itemAt(pos)
        if item is not None:
            self._open_item_menu(item, self.viewport().mapToGlobal(pos))

    def _menu_stylesheet(self) -> str:
        pal = self._palette
        bg = pal.get("combo_popup_bg") or pal.get("dialog_bg") or pal.get("card_bg") or "#FFFFFF"
        text = pal.get("text") or "#1E293B"
        border = pal.get("card_border") or pal.get("divider") or pal.get("border") or "#CBD5E1"
        hover_bg = pal.get("nav_hover") or pal.get("badge_bg") or "#E2E8F0"
        hover_text = pal.get("title") or text
        return (
            f"QMenu {{ background-color: {bg}; color: {text}; border: 1px solid {border}; "
            f"border-radius: 8px; padding: 4px; }} "
            f"QMenu::item {{ padding: 6px 14px; border-radius: 5px; color: {text}; }} "
            f"QMenu::item:selected {{ background-color: {hover_bg}; color: {hover_text}; }} "
            f"QMenu::separator {{ height: 1px; background: {border}; margin: 4px 8px; }}"
        )

    def _open_item_menu(self, item: QTreeWidgetItem, global_pos: QPoint):
        data = item.data(0, ROLE_NODE_DATA)
        if not data:
            return
        from ui.icons import get_icon
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_stylesheet())
        if data[0] == "folder":
            folder_id = int(data[1])
            is_locked = bool(item.data(0, ROLE_LOCKED_FOLDER))

            act_sub = menu.addAction(get_icon("folder_plus", size=14), "Sottocartella")
            act_sub.triggered.connect(lambda: self.createSubfolderRequested.emit(folder_id))

            color_menu = menu.addMenu(get_icon("palette", size=14), "Colore Cartella")
            color_menu.setStyleSheet(self._menu_stylesheet())
            for c_name, c_hex in FOLDER_PALETTE:
                act_c = color_menu.addAction(make_vector_folder_icon(c_hex, 14), c_name)
                act_c.triggered.connect(
                    lambda _chk=False, fid=folder_id, col=c_hex: self.changeFolderColorRequested.emit(fid, col)
                )

            if not is_locked:
                menu.addSeparator()
                act_ren = menu.addAction(get_icon("edit", size=14), "Rinomina")
                act_ren.triggered.connect(lambda: self.renameFolderRequested.emit(folder_id))
                act_del = menu.addAction(get_icon("trash", role="danger", size=14), "Elimina")
                act_del.triggered.connect(lambda: self.deleteFolderRequested.emit(folder_id))
            menu.exec(global_pos)
        elif data[0] == "note":
            note_id = int(data[1])
            act_tab = menu.addAction(get_icon("plus", size=14), "Apri in nuova scheda")
            act_split = menu.addAction(get_icon("split_h", size=14), "Affianca a destra (Split View)")
            menu.addSeparator()
            act_fav = menu.addAction(get_icon("star", role="warning", size=14), "Aggiungi / Rimuovi dai Preferiti")
            act_st = menu.addAction(get_icon("check", role="success", size=14), "Segna / Rimuovi Studiata")
            menu.addSeparator()
            act_trash = menu.addAction(get_icon("trash", role="danger", size=14), "Sposta nel Cestino")
            chosen = menu.exec(global_pos)
            if chosen == act_tab:
                self.openInNewTabRequested.emit(data)
            elif chosen == act_split:
                self.openInSplitRequested.emit(data)
            elif chosen == act_fav:
                self.toggleNoteFavoriteRequested.emit(note_id)
            elif chosen == act_st:
                self.toggleNoteStudiedRequested.emit(note_id)
            elif chosen == act_trash:
                self.trashNoteRequested.emit(note_id)
        elif data[0] == "trash_root":
            act_empty = menu.addAction(get_icon("trash", role="danger", size=14), "Svuota Cestino")
            act_empty.setEnabled(item.childCount() > 0)
            chosen = menu.exec(global_pos)
            if chosen == act_empty:
                self.emptyTrashRequested.emit()
        elif data[0] == "trashed_note":
            note_id = int(data[1])
            act_inspect = menu.addAction(get_icon("file", size=14), "Ispeziona nota")
            menu.addSeparator()
            act_restore = menu.addAction(get_icon("refresh", role="success", size=14), "Ripristina nota")
            act_perm_del = menu.addAction(get_icon("trash", role="danger", size=14), "Elimina definitivamente")
            chosen = menu.exec(global_pos)
            if chosen == act_inspect:
                self.nodeLeftClicked.emit(data)
            elif chosen == act_restore:
                self.restoreNoteRequested.emit(note_id)
            elif chosen == act_perm_del:
                self.permanentDeleteNoteRequested.emit(note_id)
        elif data[0] == "group_board":
            act_tab = menu.addAction(get_icon("plus", size=14), "Apri in nuova scheda")
            act_split = menu.addAction(get_icon("split_h", size=14), "Affianca a destra (Split View)")
            chosen = menu.exec(global_pos)
            if chosen == act_tab:
                self.openInNewTabRequested.emit(data)
            elif chosen == act_split:
                self.openInSplitRequested.emit(data)
        elif data[0] == "group_category":
            gid = int(data[1])
            cat_dict = dict(data[2]) if len(data) > 2 and isinstance(data[2], dict) else {}
            cid = str(cat_dict.get("id") or "")
            is_gen = bool(cat_dict.get("is_general"))
            is_pinned = bool(cat_dict.get("is_pinned"))
            act_new_ch = menu.addAction(get_icon("plus", size=14), "Nuovo Canale qui...")
            act_pin = None
            if not is_gen:
                act_pin = menu.addAction(
                    get_icon("pin_fill" if is_pinned else "pin", role="accent", size=14),
                    "Sblocca categoria (togli Pin)" if is_pinned else "Fissa categoria (Pin sempre aperta)",
                )
            menu.addSeparator()
            act_ren = menu.addAction(get_icon("edit", size=14), "Rinomina categoria")
            act_del = menu.addAction(get_icon("trash", role="danger", size=14), "Elimina categoria")
            act_del.setEnabled(not is_gen)
            chosen = menu.exec(global_pos)
            if chosen == act_new_ch:
                self.createGroupChannelRequested.emit(gid, cid)
            elif act_pin is not None and chosen == act_pin:
                self.togglePinGroupCategoryRequested.emit(gid, cid)
            elif chosen == act_ren:
                self.renameGroupCategoryRequested.emit(gid, cid)
            elif chosen == act_del:
                self.deleteGroupCategoryRequested.emit(gid, cid)
        elif data[0] == "group_channel":
            gid = int(data[1])
            ch_dict = dict(data[2]) if len(data) > 2 and isinstance(data[2], dict) else {}
            is_admin_only = (ch_dict.get("write_policy") == "admin_only")
            act_tab = menu.addAction(get_icon("plus", size=14), "Apri in nuova scheda")
            act_split = menu.addAction(get_icon("split_h", size=14), "Affianca a destra (Split View)")
            menu.addSeparator()
            act_pol = menu.addAction(
                get_icon("lock_open" if is_admin_only else "lock", role="warning", size=14),
                'Permessi: Imposta "Tutti pubblicano"' if is_admin_only else 'Permessi: Imposta "Solo Admin pubblica"',
            )
            act_del = menu.addAction(get_icon("trash", role="danger", size=14), "Elimina canale")
            chosen = menu.exec(global_pos)
            if chosen == act_tab:
                self.openInNewTabRequested.emit(data)
            elif chosen == act_split:
                self.openInSplitRequested.emit(data)
            elif chosen == act_pol:
                self.toggleGroupChannelPolicyRequested.emit(gid, ch_dict)
            elif chosen == act_del:
                self.deleteGroupChannelRequested.emit(gid, ch_dict)
        elif data[0] == "group_subject":
            gid = int(data[1])
            subj_name = str(data[2])
            ch_dict = dict(data[3]) if len(data) > 3 and isinstance(data[3], dict) else None
            act_new_note = menu.addAction(get_icon("note_pencil", size=14), "Nuova nota in questo canale")
            act_del = None
            if ch_dict is not None:
                menu.addSeparator()
                act_del = menu.addAction(get_icon("trash", role="danger", size=14), "Elimina canale")
            chosen = menu.exec(global_pos)
            if chosen == act_new_note:
                self.newGroupNoteInSubjectRequested.emit(gid, subj_name)
            elif act_del is not None and chosen == act_del:
                self.deleteGroupChannelRequested.emit(gid, ch_dict)
        elif data[0] == "group_note":
            gid = int(data[1])
            item_dict = dict(data[2]) if len(data) > 2 and isinstance(data[2], dict) else {}
            is_maint = (item_dict.get("status") == "maintenance")
            act_tab = menu.addAction(get_icon("plus", size=14), "Apri in nuova scheda")
            act_split = menu.addAction(get_icon("split_h", size=14), "Affianca a destra (Split View)")
            menu.addSeparator()
            act_maint = menu.addAction(
                get_icon("warning" if not is_maint else "check", role="warning" if not is_maint else "success", size=14),
                "Rimuovi stato manutenzione" if is_maint else "Metti in manutenzione",
            )
            act_del = menu.addAction(get_icon("trash", role="danger", size=14), "Elimina dal gruppo")
            chosen = menu.exec(global_pos)
            if chosen == act_tab:
                self.openInNewTabRequested.emit(data)
            elif chosen == act_split:
                self.openInSplitRequested.emit(data)
            elif chosen == act_maint:
                self.toggleGroupNoteMaintenanceRequested.emit(gid, item_dict)
            elif chosen == act_del:
                self.deleteGroupNoteRequested.emit(gid, item_dict)

    @staticmethod
    def _resolve_semantic_target(target_item: Optional[QTreeWidgetItem]) -> Optional[tuple]:
        cur = target_item
        while cur is not None:
            t_data = cur.data(0, ROLE_NODE_DATA)
            if t_data and t_data[0] in ("folder", "favorites", "trash_root", "all", "group_subject"):
                return tuple(t_data)
            cur = cur.parent()
        return None

    def dropEvent(self, event):
        """Gestisce Drag & Drop di note, cestino, preferiti, materie gruppo e sottocartelle."""
        self._cancel_dnd_hover_expand()
        drag_data = None
        if event.mimeData() and event.mimeData().hasFormat("application/x-flownotes-node"):
            try:
                drag_data = tuple(json.loads(bytes(event.mimeData().data("application/x-flownotes-node")).decode("utf-8")))
            except Exception:
                drag_data = None
        dragged = self.currentItem()
        if not drag_data and dragged is not None:
            drag_data = dragged.data(0, ROLE_NODE_DATA)
        if not drag_data:
            event.ignore()
            return

        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        target_item = self.itemAt(pos)
        sem_target = self._resolve_semantic_target(target_item)

        if drag_data[0] == "note":
            note_id = int(drag_data[1])
            if sem_target is not None:
                if sem_target[0] == "favorites":
                    event.accept()
                    self.addNoteToFavoritesRequested.emit(note_id)
                    return
                if sem_target[0] == "trash_root":
                    event.accept()
                    self.trashNoteRequested.emit(note_id)
                    return
                if sem_target[0] == "folder":
                    event.accept()
                    self.noteMovedToFolder.emit(note_id, int(sem_target[1]))
                    return
            event.ignore()
            return

        if drag_data[0] == "trashed_note":
            note_id = int(drag_data[1])
            if sem_target is not None:
                if sem_target[0] == "folder":
                    event.accept()
                    self.restoreNoteToFolderRequested.emit(note_id, int(sem_target[1]))
                    return
                if sem_target[0] == "all":
                    event.accept()
                    self.restoreNoteToFolderRequested.emit(note_id, None)
                    return
                if sem_target[0] == "favorites":
                    event.accept()
                    self.restoreNoteToFolderRequested.emit(note_id, None)
                    self.addNoteToFavoritesRequested.emit(note_id)
                    return
            event.ignore()
            return

        if drag_data[0] == "group_note":
            gid = int(drag_data[1])
            item_dict = dict(drag_data[2]) if len(drag_data) > 2 and isinstance(drag_data[2], dict) else {}
            if sem_target is not None and sem_target[0] == "group_subject":
                target_gid = int(sem_target[1])
                target_subj = str(sem_target[2])
                if target_gid == gid and target_subj != (item_dict.get("subject") or ""):
                    event.accept()
                    self.groupNoteMovedToSubjectRequested.emit(gid, item_dict, target_subj)
                    return
            event.ignore()
            return

        if drag_data[0] == "folder" and dragged is not None:
            folder_id = int(drag_data[1])
            if bool(dragged.data(0, ROLE_LOCKED_FOLDER)):
                event.ignore()
                return
            target_data = target_item.data(0, ROLE_NODE_DATA) if target_item is not None else None
            new_parent_id: Optional[int] = None
            if target_data is not None:
                if target_data[0] == "folder":
                    new_parent_id = int(target_data[1])
                elif target_data[0] == "note" and target_item.parent() is not None:
                    p_data = target_item.parent().data(0, ROLE_NODE_DATA)
                    if p_data and p_data[0] == "folder":
                        new_parent_id = int(p_data[1])
                else:
                    event.ignore()
                    return
            if new_parent_id == folder_id:
                event.ignore()
                return
            event.accept()
            self.folderMovedToParent.emit(folder_id, new_parent_id)
            return

        event.ignore()
