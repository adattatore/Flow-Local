"""
ui/flownotes_workspace.py
Componenti modulari per FlowNotes Multi-Tab, Workspace Switcher (Notion-style) e Split-View (VS Code-style):
- WorkspaceSwitcherButton: selettore dropdown in cima alla sidebar (Quaderno Locale vs FlowGroups)
- JoinOrCreateGroupDialog: mini-dialogo compatto per creare o unirsi a un gruppo Drive/Locale
- Win11TabBar: barra delle schede stile Windows 11 File Explorer con tasto +, chiusura × e middle-click
- BreadcrumbBar: percorso contestuale + azioni dirette (Acquisisci Lock, Pubblica, Copia nel Quaderno)
- GroupBoardWidget: Bacheca & Stato Sbobine per i gruppi FlowGroups
- EditorPane: pannello editor autonomo (Left / Right) con gestione focus, tab stack e autosave
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRectF, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QDrag,
    QFont,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.flow_groups import (
    CHANNEL_KIND_POSTS,
    CHANNEL_KIND_RESOURCES,
    CHANNEL_KIND_SCHEDULE,
    DEFAULT_GROUP_COLOR,
    DEFAULT_GROUP_PRESET,
    GROUP_COLOR_PALETTE,
    GROUP_PRESETS,
    NOTE_STATUS_MAINTENANCE,
    NOTE_STATUS_PUBLISHED,
    flow_groups,
    normalize_hex_color,
    normalize_role,
)
from database.db_manager import db
from ui.audio_sync_bar import AudioSyncBar
from ui.group_channel_views import (
    GroupPostsChannelWidget,
    GroupResourcesChannelWidget,
    GroupScheduleChannelWidget,
)
from ui.live_record_bar import LiveRecordBar
from ui.orb_radial_menu import TopOrbAnchorWidget
from ui.sbobina_timeline import SbobinaTimelineWidget
from ui.icons import get_icon, resolve_icon_color
from ui.scientific_editor import DictationGhostLineEdit, ScientificNoteEditor
from ui.theme_widgets import SkeletonFeedPlaceholder
from ui.themes import _is_dark_theme


def _group_color(group_rec: Optional[Dict[str, Any]], default: str = DEFAULT_GROUP_COLOR) -> str:
    if isinstance(group_rec, dict) and group_rec.get("color"):
        return normalize_hex_color(group_rec.get("color"), default)
    return normalize_hex_color(default, DEFAULT_GROUP_COLOR)


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    col = QColor(normalize_hex_color(hex_color))
    if not col.isValid():
        col = QColor(DEFAULT_GROUP_COLOR)
    a = max(0, min(255, int(round(alpha * 255))))
    return f"rgba({col.red()}, {col.green()}, {col.blue()}, {a})"


def _group_initials(name: str) -> str:
    words = [w for w in (name or "").replace("-", " ").replace("_", " ").split() if w]
    if not words:
        return "G"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()


def _make_color_dot_icon(hex_color: str, size: int = 12, ring: bool = False) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    col = QColor(normalize_hex_color(hex_color))
    if ring:
        pen = QPen(col, 2.0)
        p.setPen(pen)
        p.setBrush(QColor(_hex_to_rgba(hex_color, 0.25)) if False else col.lighter(150))
        # Disegna anello pieno leggero con bordo netto del gruppo
        c_fill = QColor(col)
        c_fill.setAlpha(70)
        p.setBrush(c_fill)
        p.drawEllipse(2, 2, size - 4, size - 4)
    else:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pix)


@dataclass
class TabContext:
    """Stato completo di una singola scheda aperta in FlowNotes."""

    tab_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    workspace_type: str = "local"  # 'local' | 'group' | 'board' | 'channel'
    group_id: Optional[int] = None
    group_rec: Optional[Dict[str, Any]] = None
    note_id: Optional[int] = None
    subject: str = "Generale"
    topic: str = "Generale"
    note_type: str = "appunto"
    profile: str = "Alessandro"
    title: str = "Nuova nota"
    rel_path: str = ""
    group_note_item: Optional[Dict[str, Any]] = None
    channel_id: str = ""
    channel_kind: str = ""
    channel_meta: Optional[Dict[str, Any]] = None
    channel_data: Optional[Dict[str, Any]] = None
    category_name: str = ""
    content_markdown: str = ""
    is_dirty: bool = False
    is_locked_by_me: bool = False
    lock_info: Optional[Dict[str, Any]] = None
    is_studio_view: bool = False
    is_new_empty: bool = False
    is_favorite: bool = False
    is_trashed: bool = False
    note_status: str = "private"  # 'private' | 'published' | 'maintenance'
    maintenance_by: str = ""
    can_delete_in_group: bool = False
    can_set_maintenance: bool = True
    auto_title_done: bool = False
    created_by_name: str = ""
    created_by_email: str = ""
    created_by_avatar: str = ""
    last_edited_by_name: str = ""
    last_edited_by_email: str = ""
    last_edited_at_utc: str = ""

    def display_title(self, max_len: int = 24) -> str:
        base = (self.title or "Nuova nota").strip()
        if self.workspace_type == "channel":
            base = f"#{base.lstrip('#')}"
        if len(base) > max_len:
            base = base[: max_len - 1].rstrip() + "…"
        if self.is_trashed:
            return f"[CESTINO] {base}"
        dirty_mark = " *" if self.is_dirty else ""
        if self.workspace_type in ("group", "board", "channel") and self.group_rec:
            gname = (self.group_rec.get("group_name") or "GRP").strip()
            badge = gname[:8].upper() if len(gname) > 8 else gname.upper()
            return f"[{badge}] {base}{dirty_mark}"
        return f"{base}{dirty_mark}"

    def identity_key(self) -> tuple:
        if self.workspace_type == "local" and self.note_id is not None:
            return ("local", int(self.note_id))
        if self.workspace_type == "group" and self.group_id is not None and self.rel_path:
            return ("group", int(self.group_id), self.rel_path)
        if self.workspace_type == "channel" and self.group_id is not None and self.channel_id:
            return ("channel", int(self.group_id), self.channel_id)
        if self.workspace_type == "board" and self.group_id is not None:
            return ("board", int(self.group_id))
        return ("tab", self.tab_id)


class JoinOrCreateGroupDialog(QDialog):
    """Mini-dialogo compatto per creare o unirsi a un FlowGroup (Drive o Locale)."""

    def __init__(
        self,
        author_name: str = "Studente",
        default_subject: str = "Generale",
        palette: Optional[Dict[str, str]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.author_name = author_name or "Studente"
        self.default_subject = default_subject or "Generale"
        self._palette = palette or {}
        self.result_group: Optional[Dict[str, Any]] = None

        self.setWindowTitle("FlowGroups — Crea o Unisciti a un Gruppo")
        self.resize(540, 445)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        hdr = QLabel("Collaborazione FlowGroups")
        hdr.setObjectName("CardTitle")
        root.addWidget(hdr)

        sub = QLabel(
            "Collega una cartella condivisa su Google Drive o una cartella locale sincronizzata "
            "(es. Google Drive Desktop / OneDrive)."
        )
        sub.setObjectName("Muted")
        sub.setWordWrap(True)
        root.addWidget(sub)

        tabs = QTabWidget()
        tabs.setDocumentMode(True)

        # Tab 1: Unisciti con Link/ID Drive
        t_drive = QWidget()
        l_drive = QVBoxLayout(t_drive)
        l_drive.setContentsMargins(8, 12, 8, 8)
        l_drive.setSpacing(8)
        l_drive.addWidget(QLabel("Link cartella Google Drive o Folder ID:"))
        self.drive_url_input = QLineEdit()
        self.drive_url_input.setMinimumHeight(36)
        self.drive_url_input.setPlaceholderText("https://drive.google.com/drive/folders/... oppure ID")
        l_drive.addWidget(self.drive_url_input)
        self.drive_name_input = QLineEdit()
        self.drive_name_input.setMinimumHeight(36)
        self.drive_name_input.setPlaceholderText("Nome gruppo personalizzato (opzionale)")
        l_drive.addWidget(self.drive_name_input)
        l_drive.addStretch(1)
        btn_join_drive = QPushButton(" Unisciti al Gruppo Drive")
        btn_join_drive.setObjectName("PrimaryBtn")
        btn_join_drive.setMinimumHeight(36)
        btn_join_drive.setIcon(get_icon("cloud", size=15))
        btn_join_drive.clicked.connect(self._on_join_drive)
        l_drive.addWidget(btn_join_drive)
        tabs.addTab(t_drive, get_icon("cloud", size=14), "Link / ID Drive")

        # Tab 2: Cartella Locale
        t_local = QWidget()
        l_local = QVBoxLayout(t_local)
        l_local.setContentsMargins(8, 12, 8, 8)
        l_local.setSpacing(8)
        l_local.addWidget(QLabel("Seleziona una cartella condivisa sul PC:"))
        row_loc = QHBoxLayout()
        row_loc.setSpacing(6)
        self.local_path_input = QLineEdit()
        self.local_path_input.setMinimumHeight(36)
        self.local_path_input.setPlaceholderText("Percorso cartella gruppo...")
        row_loc.addWidget(self.local_path_input, 1)
        btn_browse = QPushButton("Sfoglia...")
        btn_browse.setMinimumHeight(36)
        btn_browse.clicked.connect(self._on_browse_local)
        row_loc.addWidget(btn_browse)
        l_local.addLayout(row_loc)
        l_local.addStretch(1)
        btn_join_local = QPushButton(" Collega Cartella Locale")
        btn_join_local.setObjectName("PrimaryBtn")
        btn_join_local.setMinimumHeight(36)
        btn_join_local.setIcon(get_icon("folder", size=15))
        btn_join_local.clicked.connect(self._on_join_local)
        l_local.addWidget(btn_join_local)
        tabs.addTab(t_local, get_icon("folder", size=14), "Cartella Locale")

        # Tab 3: Crea Nuovo Gruppo
        t_new = QWidget()
        l_new = QVBoxLayout(t_new)
        l_new.setContentsMargins(8, 12, 8, 8)
        l_new.setSpacing(8)
        l_new.addWidget(QLabel("Nome del nuovo gruppo:"))
        self.new_name_input = QLineEdit()
        self.new_name_input.setMinimumHeight(36)
        self.new_name_input.setPlaceholderText("Es. Corso Robotica 2026")
        l_new.addWidget(self.new_name_input)
        l_new.addWidget(QLabel("Impronta / Preset del Gruppo:"))
        self.new_preset_combo = QComboBox()
        self.new_preset_combo.setMinimumHeight(36)
        for p_key in ("student", "work", "free"):
            cfg = GROUP_PRESETS[p_key]
            self.new_preset_combo.addItem(cfg["label"], p_key)
        self.new_preset_combo.currentIndexChanged.connect(self._update_preset_preview)
        l_new.addWidget(self.new_preset_combo)

        self.new_preset_preview = QLabel("")
        self.new_preset_preview.setObjectName("Muted")
        self.new_preset_preview.setWordWrap(True)
        l_new.addWidget(self.new_preset_preview)
        self._update_preset_preview()

        l_new.addWidget(QLabel("Colore identificativo gruppo:"))
        self._selected_color = GROUP_COLOR_PALETTE[0]
        self._color_swatch_btns: List[tuple[str, QPushButton]] = []
        color_row = QHBoxLayout()
        color_row.setContentsMargins(0, 0, 0, 2)
        color_row.setSpacing(6)
        for c_hex in GROUP_COLOR_PALETTE:
            sw = QPushButton()
            sw.setFixedSize(22, 22)
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.setToolTip(c_hex)
            sw.clicked.connect(lambda _chk=False, col=c_hex: self._select_group_color(col))
            color_row.addWidget(sw)
            self._color_swatch_btns.append((c_hex, sw))
        color_row.addStretch(1)
        l_new.addLayout(color_row)
        self._refresh_color_swatches()
        l_new.addWidget(QLabel("Destinazione:"))
        self.new_mode_combo = QComboBox()
        self.new_mode_combo.setMinimumHeight(36)
        self.new_mode_combo.addItems(["Google Drive API (con link condivisibile)", "Cartella Locale / Drive Desktop"])
        l_new.addWidget(self.new_mode_combo)
        l_new.addStretch(1)
        btn_create = QPushButton(" Crea Nuovo Gruppo")
        btn_create.setObjectName("PrimaryBtn")
        btn_create.setMinimumHeight(36)
        btn_create.setIcon(get_icon("plus", size=15))
        btn_create.clicked.connect(self._on_create_group)
        l_new.addWidget(btn_create)
        tabs.addTab(t_new, get_icon("plus", size=14), "Crea Gruppo")

        root.addWidget(tabs, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("Annulla")
        btn_cancel.setMinimumHeight(32)
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)
        root.addLayout(foot)

    def _update_preset_preview(self):
        p_key = str(self.new_preset_combo.currentData() or DEFAULT_GROUP_PRESET)
        cfg = GROUP_PRESETS.get(p_key, GROUP_PRESETS[DEFAULT_GROUP_PRESET])
        ch_preview = ", ".join(f"#{name}" for name, _k, _p in cfg.get("general_channels", []))
        self.new_preset_preview.setText(f"{cfg['subtitle']} · Canali base: {ch_preview}")

    def _select_group_color(self, color_hex: str):
        self._selected_color = normalize_hex_color(color_hex)
        self._refresh_color_swatches()

    def _refresh_color_swatches(self):
        ring_col = self._palette.get("title") or "#FFFFFF"
        for c_hex, btn in getattr(self, "_color_swatch_btns", []):
            is_sel = (normalize_hex_color(c_hex) == normalize_hex_color(self._selected_color))
            border_css = f"2px solid {ring_col}" if is_sel else "1px solid rgba(255,255,255,0.25)"
            btn.setStyleSheet(
                f"QPushButton {{ background-color: {c_hex}; border: {border_css}; border-radius: 11px; "
                "min-width: 22px; max-width: 22px; min-height: 22px; max-height: 22px; padding: 0px; }"
            )

    def _on_browse_local(self):
        chosen = QFileDialog.getExistingDirectory(self, "Seleziona cartella FlowGroup")
        if chosen:
            self.local_path_input.setText(chosen)

    def _on_join_drive(self):
        url_or_id = self.drive_url_input.text().strip()
        if not url_or_id:
            QMessageBox.information(self, "FlowGroups", "Inserisci un link o ID cartella Google Drive.")
            return
        try:
            self.result_group = flow_groups.join_group(
                folder_id_or_url=url_or_id,
                group_name=self.drive_name_input.text().strip(),
                author=self.author_name,
            )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Errore Unione Drive", str(exc))

    def _on_join_local(self):
        lpath = self.local_path_input.text().strip()
        if not lpath:
            QMessageBox.information(self, "FlowGroups", "Seleziona una cartella locale.")
            return
        try:
            self.result_group = flow_groups.join_group(local_fallback_path=lpath, author=self.author_name)
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Errore Cartella Locale", str(exc))

    def _on_create_group(self):
        name = self.new_name_input.text().strip()
        if not name:
            QMessageBox.information(self, "FlowGroups", "Inserisci il nome del gruppo.")
            return
        use_local = (self.new_mode_combo.currentIndex() == 1)
        local_dir = ""
        if use_local:
            local_dir = QFileDialog.getExistingDirectory(self, "Seleziona cartella per il nuovo FlowGroup")
            if not local_dir:
                return
        try:
            preset_key = str(self.new_preset_combo.currentData() or DEFAULT_GROUP_PRESET)
            self.result_group = flow_groups.create_group(
                group_name=name,
                subjects=[self.default_subject, "Generale"],
                author=self.author_name,
                local_fallback_path=local_dir,
                share_link=True,
                color=self._selected_color,
                preset=preset_key,
            )
            if self.result_group.get("share_link"):
                from PyQt6.QtWidgets import QApplication
                cb = QApplication.clipboard()
                if cb is not None:
                    cb.setText(self.result_group["share_link"])
                QMessageBox.information(
                    self,
                    "Gruppo Creato",
                    f"Gruppo '{name}' creato.\nLink condivisibile copiato negli appunti:\n{self.result_group['share_link']}",
                )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Errore Creazione Gruppo", str(exc))


class WorkspaceSwitcherButton(QPushButton):
    """Header contestuale stile Notion/Discord in cima alla sidebar di FlowNotes (zero emoji, icone qtawesome)."""

    workspaceSelected = pyqtSignal(object)  # None (Locale) oppure group_id (int)
    joinOrCreateRequested = pyqtSignal()
    removeGroupRequested = pyqtSignal(int)
    openGroupBoardRequested = pyqtSignal(int)
    copyDriveLinkRequested = pyqtSignal(int)
    openGraphRequested = pyqtSignal()

    def __init__(self, theme_key: str = "obsidian", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._theme_key = theme_key
        self._palette: Dict[str, str] = {}
        self._active_group_id: Optional[int] = None
        self._groups: List[Dict[str, Any]] = []

        self.setObjectName("NKWorkspaceSwitcher")
        self.setMinimumHeight(32)
        self.setMaximumHeight(32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self._open_menu)
        self._refresh_button_label()

    def set_theme(self, theme_key: str, palette: Dict[str, str]):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        self._refresh_button_label()
        self._apply_style()

    def _apply_style(self):
        p = self._palette
        hover = p.get("nav_hover") or p.get("btn_hover_bg") or "rgba(148, 163, 184, 0.12)"
        fg = p.get("title") or p.get("text") or "#F8FAFC"
        self.setStyleSheet(
            f"QPushButton#NKWorkspaceSwitcher {{ "
            f"background-color: transparent; color: {fg}; border: 1px solid transparent; "
            f"border-radius: 7px; padding: 4px 8px; text-align: left; font-weight: 700; font-size: 13px; "
            f"min-height: 30px; max-height: 32px; }}"
            f"QPushButton#NKWorkspaceSwitcher:hover {{ background-color: {hover}; }}"
        )

    def set_state(self, groups: List[Dict[str, Any]], active_group_id: Optional[int]):
        self._groups = list(groups or [])
        self._active_group_id = active_group_id
        self._refresh_button_label()

    def _refresh_button_label(self):
        if self._active_group_id is None:
            self.setIcon(get_icon("notes", theme_key=self._theme_key, role="accent", size=15))
            self.setText("  Il mio Quaderno  ▾")
            self.setToolTip("Workspace attivo: Il mio Quaderno (Database SQLite locale)")
            return
        g = next((x for x in self._groups if int(x["id"]) == int(self._active_group_id)), None)
        if not g:
            self._active_group_id = None
            self._refresh_button_label()
            return
        is_local = bool((g.get("local_fallback_path") or "").strip())
        prefix = "[Locale]" if is_local else "[Drive]"
        gcol = _group_color(g)
        self.setIcon(_make_color_dot_icon(gcol, size=12))
        full_name = (g.get("group_name") or "Gruppo").strip()
        name = full_name
        if len(name) > 22:
            name = name[:21] + "…"
        self.setText(f"  {name}  ▾")
        self.setToolTip(f"Workspace Gruppo attivo: {prefix} {full_name}")

    def _menu_qss(self) -> str:
        p = self._palette
        bg = p.get("combo_popup_bg") or p.get("dialog_bg") or p.get("card_bg") or "#1E293B"
        fg = p.get("text") or "#F8FAFC"
        bd = p.get("card_border") or p.get("border") or "#334155"
        hv = p.get("nav_hover") or p.get("badge_bg") or "#334155"
        return (
            f"QMenu {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 8px; padding: 5px; min-width: 240px; }}"
            f"QMenu::item {{ padding: 7px 12px; border-radius: 6px; font-size: 12.5px; }}"
            f"QMenu::item:selected {{ background-color: {hv}; }}"
            f"QMenu::separator {{ height: 1px; background-color: {bd}; margin: 4px 8px; }}"
        )

    def _open_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(self._menu_qss())

        if self._active_group_id is None:
            act_graph = menu.addAction(
                get_icon("graph", theme_key=self._theme_key, role="accent", size=15),
                "Grafo Concettuale",
            )
            act_graph.triggered.connect(self.openGraphRequested.emit)
            menu.addSeparator()
            act_add = menu.addAction(
                get_icon("plus", theme_key=self._theme_key, role="accent", size=15),
                "Crea o Unisciti a un Gruppo...",
            )
            act_add.triggered.connect(self.joinOrCreateRequested.emit)
        else:
            cur_gid = int(self._active_group_id)
            cur_grp = next((x for x in self._groups if int(x["id"]) == cur_gid), None)
            drive_fid = str((cur_grp or {}).get("drive_folder_id") or "").strip()
            if drive_fid:
                act_copy = menu.addAction(
                    get_icon("link", theme_key=self._theme_key, role="accent", size=15),
                    "Copia link invito Drive",
                )
                act_copy.triggered.connect(lambda: self.copyDriveLinkRequested.emit(cur_gid))
            act_board = menu.addAction(
                get_icon("board", theme_key=self._theme_key, role="accent", size=15),
                "Bacheca & Impostazioni Gruppo",
            )
            act_board.triggered.connect(lambda: self.openGroupBoardRequested.emit(cur_gid))
            act_add = menu.addAction(
                get_icon("plus", theme_key=self._theme_key, role="subtitle", size=15),
                "Crea o Unisciti a un Gruppo...",
            )
            act_add.triggered.connect(self.joinOrCreateRequested.emit)
            menu.addSeparator()
            act_rem = menu.addAction(
                get_icon("trash", theme_key=self._theme_key, role="danger", size=14),
                "Scollega gruppo corrente...",
            )
            act_rem.triggered.connect(lambda: self.removeGroupRequested.emit(cur_gid))

        menu.exec(self.mapToGlobal(QPoint(0, self.height() + 4)))


def _companion_orb_color(hex_color: str) -> QColor:
    """Calcola una seconda tinta plasma armonizzata (+38° HSL/HSV) in stile Voice Orb."""
    base = QColor(normalize_hex_color(hex_color))
    if not base.isValid():
        base = QColor(DEFAULT_GROUP_COLOR)
    h, s, v, _a = base.getHsv()
    if h < 0:
        return QColor("#38BDF8")
    return QColor.fromHsv((h + 38) % 360, max(s, 175), max(170, min(245, v)))


class _RailIndicatorPill(QWidget):
    """Capsula verticale luminosa ancorata al bordo sinistro del rail."""

    def __init__(self, height: int = 46, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._color = QColor(DEFAULT_GROUP_COLOR)
        self._active = False
        self._hovered = False
        self.setFixedSize(5, max(20, int(height)))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet("background: transparent;")

    def set_state(self, color_hex: str, active: bool, hovered: bool = False):
        col = QColor(normalize_hex_color(color_hex))
        if not col.isValid():
            col = QColor(DEFAULT_GROUP_COLOR)
        self._color = col
        self._active = bool(active)
        self._hovered = bool(hovered)
        self.update()

    def set_hovered(self, hovered: bool):
        if self._hovered != bool(hovered):
            self._hovered = bool(hovered)
            self.update()

    def paintEvent(self, event):
        if not self._active and not self._hovered:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        h = float(self.height())
        cy = h / 2.0

        if self._active:
            cap_h = min(22.0, h - 6.0)
            cap_y = cy - cap_h / 2.0
            glow_r = cap_h * 0.65
            glow = QRadialGradient(1.5, cy, glow_r)
            c_glow = QColor(self._color)
            c_glow.setAlpha(82)
            c_tip = QColor(self._color)
            c_tip.setAlpha(0)
            glow.setColorAt(0.0, c_glow)
            glow.setColorAt(1.0, c_tip)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QRectF(-2.0, cy - glow_r, glow_r * 1.3, glow_r * 2.0))

            path = QPainterPath()
            r = 2.0
            rect = QRectF(0.0, cap_y, 3.2, cap_h)
            path.moveTo(rect.left(), rect.top())
            path.lineTo(rect.right() - r, rect.top())
            path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + r)
            path.lineTo(rect.right(), rect.bottom() - r)
            path.quadTo(rect.right(), rect.bottom(), rect.right() - r, rect.bottom())
            path.lineTo(rect.left(), rect.bottom())
            path.closeSubpath()

            core_col = QColor(self._color)
            core_col.setAlpha(245)
            p.setBrush(core_col)
            p.drawPath(path)
        else:
            cap_h = min(10.0, h - 8.0)
            cap_y = cy - cap_h / 2.0
            path = QPainterPath()
            r = 1.6
            rect = QRectF(0.0, cap_y, 2.8, cap_h)
            path.moveTo(rect.left(), rect.top())
            path.lineTo(rect.right() - r, rect.top())
            path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + r)
            path.lineTo(rect.right(), rect.bottom() - r)
            path.quadTo(rect.right(), rect.bottom(), rect.right() - r, rect.bottom())
            path.lineTo(rect.left(), rect.bottom())
            path.closeSubpath()
            c_hov = QColor(self._color)
            c_hov.setAlpha(155)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c_hov)
            p.drawPath(path)


class _RailOrbButton(QPushButton):
    """Pulsante mini-Orb vetro/plasma renderizzato con QPainter per il rail laterale."""

    payloadDropped = pyqtSignal(object, object)  # target_group_id (int | None), payload dict
    hoverChanged = pyqtSignal(bool)

    def __init__(
        self,
        text: str = "",
        target_group_id: Optional[int] = None,
        kind: str = "group",
        accept_drops: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(text, parent)
        self.target_group_id = target_group_id
        self._kind = kind  # "local" | "group" | "add" | "utility"
        self._primary = QColor(DEFAULT_GROUP_COLOR)
        self._secondary = _companion_orb_color(DEFAULT_GROUP_COLOR)
        self._active = False
        self._is_dark = True
        self._icon_name: Optional[str] = None
        self._icon_size: int = 16
        self._theme_key: str = "obsidian"
        self._palette: Dict[str, str] = {}
        self._hover_t: float = 0.0
        self._hover_target: float = 0.0
        self._drop_hover: bool = False
        self._badge_count: int = 0
        self._icon_cache: Dict[tuple, QPixmap] = {}

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._step_hover)

        self.setAcceptDrops(bool(accept_drops))
        self.setStyleSheet("background: transparent; border: none;")

    def set_badge_count(self, count: int):
        new_c = max(0, int(count or 0))
        if new_c != self._badge_count:
            self._badge_count = new_c
            self.update()

    def configure_orb(
        self,
        *,
        primary_hex: str,
        secondary_hex: Optional[str] = None,
        active: bool = False,
        is_dark: bool = True,
        icon_name: Optional[str] = None,
        icon_size: int = 16,
        theme_key: str = "obsidian",
        palette: Optional[Dict[str, str]] = None,
    ):
        self._primary = QColor(normalize_hex_color(primary_hex))
        if not self._primary.isValid():
            self._primary = QColor(DEFAULT_GROUP_COLOR)
        if secondary_hex:
            self._secondary = QColor(normalize_hex_color(secondary_hex))
            if not self._secondary.isValid():
                self._secondary = _companion_orb_color(self._primary.name())
        else:
            self._secondary = _companion_orb_color(self._primary.name())
        self._active = bool(active)
        self._is_dark = bool(is_dark)
        self._icon_name = icon_name
        self._icon_size = max(12, int(icon_size))
        self._theme_key = theme_key or "obsidian"
        self._palette = dict(palette or {})
        self._icon_cache.clear()
        self.update()

    def _step_hover(self):
        diff = self._hover_target - self._hover_t
        if abs(diff) < 0.02:
            self._hover_t = self._hover_target
            self._anim_timer.stop()
        else:
            self._hover_t += diff * 0.28
        self.update()

    def enterEvent(self, event):
        self._hover_target = 1.0
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.hoverChanged.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_target = 0.0
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.hoverChanged.emit(False)
        super().leaveEvent(event)

    def _get_cached_icon_pixmap(self, color_hex: str) -> QPixmap:
        key = (self._icon_name, color_hex, self._icon_size)
        pm = self._icon_cache.get(key)
        if pm is None or pm.isNull():
            ic = get_icon(self._icon_name or "notes", color=color_hex, theme_key=self._theme_key, size=self._icon_size)
            pm = ic.pixmap(QSize(self._icon_size, self._icon_size))
            self._icon_cache[key] = pm
        return pm

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w = float(self.width())
        h = float(self.height())
        if w <= 4.0 or h <= 4.0:
            return

        pad = 2.5
        inner = QRectF(pad, pad, w - 2.0 * pad, h - 2.0 * pad)
        cx = inner.center().x()
        cy = inner.center().y()
        ht = self._hover_t
        is_lit = self._active or self._drop_hover

        # Morph cerchio -> squircle moderno
        circle_r = inner.width() / 2.0
        squircle_r = inner.width() * 0.33
        if self._kind in ("local", "group"):
            morph = 1.0 if self._active else (0.55 * ht)
            rad = circle_r + (squircle_r - circle_r) * morph
        elif self._kind == "add":
            rad = circle_r + (inner.width() * 0.36 - circle_r) * ht
        else:
            rad = inner.width() * 0.34

        clip_path = QPainterPath()
        clip_path.addRoundedRect(inner, rad, rad)

        # 1. Alone luminoso esterno discreto
        glow_s = 1.0 if is_lit else (0.55 * ht)
        if glow_s > 0.02:
            halo_r = w * 0.52
            halo = QRadialGradient(cx, cy, halo_r)
            c_halo = QColor(self._primary)
            c_halo.setAlpha(int((92 if self._is_dark else 72) * glow_s))
            c_tip = QColor(self._primary)
            c_tip.setAlpha(0)
            halo.setColorAt(0.25, c_halo)
            halo.setColorAt(1.0, c_tip)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # 2. Corpo Orb-Glass & Fuochi Plasma interni (clipped)
        p.save()
        p.setClipPath(clip_path)
        p.setPen(Qt.PenStyle.NoPen)

        if self._kind == "local":
            if self._is_dark:
                base_g = QLinearGradient(inner.topLeft(), inner.bottomRight())
                base_g.setColorAt(0.0, QColor("#141B2D"))
                base_g.setColorAt(1.0, QColor("#0A0E18"))
                p.setBrush(base_g)
                p.drawRect(inner)

                p.save()
                p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
                b1_a = int(165 if is_lit else (58 + 90 * ht))
                b2_a = int(145 if is_lit else (46 + 80 * ht))
                c_cyan = QColor("#38BDF8")
                c_cyan.setAlpha(b1_a)
                c_cyan_tip = QColor("#38BDF8")
                c_cyan_tip.setAlpha(0)
                g1 = QRadialGradient(inner.left() + inner.width() * 0.30, inner.top() + inner.height() * 0.28, inner.width() * 0.72)
                g1.setColorAt(0.0, c_cyan)
                g1.setColorAt(1.0, c_cyan_tip)
                p.setBrush(g1)
                p.drawRect(inner)

                c_vio = QColor("#A855F7")
                c_vio.setAlpha(b2_a)
                c_vio_tip = QColor("#A855F7")
                c_vio_tip.setAlpha(0)
                g2 = QRadialGradient(inner.left() + inner.width() * 0.76, inner.top() + inner.height() * 0.78, inner.width() * 0.72)
                g2.setColorAt(0.0, c_vio)
                g2.setColorAt(1.0, c_vio_tip)
                p.setBrush(g2)
                p.drawRect(inner)
                p.restore()
            else:
                base_g = QLinearGradient(inner.topLeft(), inner.bottomRight())
                base_g.setColorAt(0.0, QColor("#FFFFFF"))
                c_tint = QColor("#E0F2FE" if is_lit else "#F1F5F9")
                base_g.setColorAt(1.0, c_tint)
                p.setBrush(base_g)
                p.drawRect(inner)

                b1_a = int(115 if is_lit else (42 + 65 * ht))
                b2_a = int(95 if is_lit else (35 + 55 * ht))
                c_cyan = QColor("#38BDF8")
                c_cyan.setAlpha(b1_a)
                c_cyan_tip = QColor("#38BDF8")
                c_cyan_tip.setAlpha(0)
                g1 = QRadialGradient(inner.left() + inner.width() * 0.28, inner.top() + inner.height() * 0.26, inner.width() * 0.72)
                g1.setColorAt(0.0, c_cyan)
                g1.setColorAt(1.0, c_cyan_tip)
                p.setBrush(g1)
                p.drawRect(inner)

                c_vio = QColor(self._secondary)
                c_vio.setAlpha(b2_a)
                c_vio_tip = QColor(self._secondary)
                c_vio_tip.setAlpha(0)
                g2 = QRadialGradient(inner.left() + inner.width() * 0.76, inner.top() + inner.height() * 0.78, inner.width() * 0.72)
                g2.setColorAt(0.0, c_vio)
                g2.setColorAt(1.0, c_vio_tip)
                p.setBrush(g2)
                p.drawRect(inner)

        elif self._kind == "group":
            if is_lit:
                base_col = self._primary.darker(155) if self._is_dark else QColor(self._primary)
                p.setBrush(base_col)
                p.drawRect(inner)

                if self._is_dark:
                    p.save()
                    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
                c1 = self._primary.lighter(118)
                c1.setAlpha(215)
                c1_tip = QColor(self._primary)
                c1_tip.setAlpha(0)
                g1 = QRadialGradient(inner.left() + inner.width() * 0.28, inner.top() + inner.height() * 0.25, inner.width() * 0.78)
                g1.setColorAt(0.0, c1)
                g1.setColorAt(1.0, c1_tip)
                p.setBrush(g1)
                p.drawRect(inner)

                c2 = QColor(self._secondary)
                c2.setAlpha(185)
                c2_tip = QColor(self._secondary)
                c2_tip.setAlpha(0)
                g2 = QRadialGradient(inner.left() + inner.width() * 0.76, inner.top() + inner.height() * 0.78, inner.width() * 0.75)
                g2.setColorAt(0.0, c2)
                g2.setColorAt(1.0, c2_tip)
                p.setBrush(g2)
                p.drawRect(inner)
                if self._is_dark:
                    p.restore()
            else:
                if self._is_dark:
                    p.setBrush(QColor(15, 20, 32, 232))
                    p.drawRect(inner)

                    p.save()
                    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
                    c1 = QColor(self._primary)
                    c1.setAlpha(int(68 + 115 * ht))
                    c1_tip = QColor(self._primary)
                    c1_tip.setAlpha(0)
                    g1 = QRadialGradient(cx, inner.bottom() - inner.height() * 0.16, inner.width() * 0.78)
                    g1.setColorAt(0.0, c1)
                    g1.setColorAt(1.0, c1_tip)
                    p.setBrush(g1)
                    p.drawRect(inner)

                    c2 = QColor(self._secondary)
                    c2.setAlpha(int(36 + 85 * ht))
                    c2_tip = QColor(self._secondary)
                    c2_tip.setAlpha(0)
                    g2 = QRadialGradient(inner.left() + inner.width() * 0.25, inner.top() + inner.height() * 0.25, inner.width() * 0.65)
                    g2.setColorAt(0.0, c2)
                    g2.setColorAt(1.0, c2_tip)
                    p.setBrush(g2)
                    p.drawRect(inner)
                    p.restore()
                else:
                    wash = QColor(self._primary)
                    wash.setAlpha(int(30 + 135 * ht))
                    base_g = QLinearGradient(inner.topLeft(), inner.bottomRight())
                    base_g.setColorAt(0.0, QColor(255, 255, 255, 240))
                    base_g.setColorAt(1.0, wash)
                    p.setBrush(base_g)
                    p.drawRect(inner)

                    c1 = QColor(self._primary)
                    c1.setAlpha(int(48 + 130 * ht))
                    c1_tip = QColor(self._primary)
                    c1_tip.setAlpha(0)
                    g1 = QRadialGradient(inner.left() + inner.width() * 0.28, inner.top() + inner.height() * 0.25, inner.width() * 0.75)
                    g1.setColorAt(0.0, c1)
                    g1.setColorAt(1.0, c1_tip)
                    p.setBrush(g1)
                    p.drawRect(inner)

                    c2 = QColor(self._secondary)
                    c2.setAlpha(int(35 + 100 * ht))
                    c2_tip = QColor(self._secondary)
                    c2_tip.setAlpha(0)
                    g2 = QRadialGradient(inner.left() + inner.width() * 0.76, inner.top() + inner.height() * 0.78, inner.width() * 0.72)
                    g2.setColorAt(0.0, c2)
                    g2.setColorAt(1.0, c2_tip)
                    p.setBrush(g2)
                    p.drawRect(inner)

        else:
            # "add" e "utility" (Flashcard)
            base_c = QColor(20, 26, 40, 195) if self._is_dark else QColor(255, 255, 255, 225)
            p.setBrush(base_c)
            p.drawRect(inner)
            bloom_s = 1.0 if self._active else ht
            if bloom_s > 0.02:
                c_bl = QColor(self._primary)
                c_bl.setAlpha(int((85 if self._active else 65) * bloom_s))
                c_tip = QColor(self._primary)
                c_tip.setAlpha(0)
                gb = QRadialGradient(cx, cy, inner.width() * 0.72)
                gb.setColorAt(0.0, c_bl)
                gb.setColorAt(1.0, c_tip)
                p.setBrush(gb)
                p.drawRect(inner)

        # Riflesso cristallino superiore (modern glass specular highlight)
        spec_rect = QRectF(inner.left() + 1.0, inner.top() + 0.5, inner.width() - 2.0, inner.height() * 0.46)
        spec_g = QLinearGradient(spec_rect.topLeft(), spec_rect.bottomLeft())
        spec_top = QColor(255, 255, 255, 58 if is_lit else (34 if self._is_dark else 75))
        spec_g.setColorAt(0.0, spec_top)
        spec_g.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(spec_g)
        p.drawRect(spec_rect)
        p.restore()

        # 3. Bordo luminoso / Rim
        if self._drop_hover:
            rim_col = QColor("#FFFFFF") if self._is_dark else QColor(self._primary)
            pen = QPen(rim_col, 2.0, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(clip_path)
        elif self._active:
            rim_g = QLinearGradient(inner.topLeft(), inner.bottomRight())
            c_tl = QColor(255, 255, 255, 195) if self._is_dark else self._primary.lighter(135)
            c_br = QColor(self._primary)
            c_br.setAlpha(175)
            rim_g.setColorAt(0.0, c_tl)
            rim_g.setColorAt(1.0, c_br)
            p.setPen(QPen(QBrush(rim_g), 1.25))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(clip_path)
        elif self._kind == "add":
            bd_col = QColor(self._palette.get("card_border") or self._palette.get("border") or ("#334155" if self._is_dark else "#CBD5E1"))
            c_hov = QColor(self._primary)
            rim_c = QColor(
                int(bd_col.red() + (c_hov.red() - bd_col.red()) * ht),
                int(bd_col.green() + (c_hov.green() - bd_col.green()) * ht),
                int(bd_col.blue() + (c_hov.blue() - bd_col.blue()) * ht),
                int(165 + 75 * ht),
            )
            p.setPen(QPen(rim_c, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(clip_path)
        elif self._kind == "utility":
            bd_col = QColor(self._palette.get("card_border") or self._palette.get("border") or ("#334155" if self._is_dark else "#CBD5E1"))
            c_hov = QColor(self._primary)
            rim_c = QColor(
                int(bd_col.red() + (c_hov.red() - bd_col.red()) * ht),
                int(bd_col.green() + (c_hov.green() - bd_col.green()) * ht),
                int(bd_col.blue() + (c_hov.blue() - bd_col.blue()) * ht),
                int(90 + 110 * ht),
            )
            p.setPen(QPen(rim_c, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(clip_path)
        else:
            rim_g = QLinearGradient(inner.topLeft(), inner.bottomRight())
            c_tl = QColor(self._primary)
            c_tl.setAlpha(int(115 + 95 * ht))
            c_br = QColor(self._secondary)
            c_br.setAlpha(int(50 + 95 * ht))
            rim_g.setColorAt(0.0, c_tl)
            rim_g.setColorAt(1.0, c_br)
            p.setPen(QPen(QBrush(rim_g), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(clip_path)

        # 4. Contenuto (Icona oppure Iniziali gruppo)
        if self._icon_name:
            if self._kind == "local":
                if self._is_dark:
                    ic_col = "#FFFFFF" if (is_lit or ht > 0.4) else "#CBD5E1"
                else:
                    ic_col = self._primary.darker(155).name() if is_lit else "#334155"
            elif self._kind == "add":
                ic_col = self._primary.name() if ht > 0.35 else (self._palette.get("subtitle") or ("#94A3B8" if self._is_dark else "#475569"))
            else:
                if self._active or ht > 0.45:
                    ic_col = "#FFFFFF" if self._is_dark and self._active else self._primary.name()
                else:
                    ic_col = self._palette.get("subtitle") or ("#94A3B8" if self._is_dark else "#475569")
            pm = self._get_cached_icon_pixmap(ic_col)
            if not pm.isNull():
                px = cx - pm.width() / 2.0
                py = cy - pm.height() / 2.0
                p.drawPixmap(QPointF(px, py), pm)
        else:
            txt = self.text()
            f = QFont("Segoe UI")
            f.setPointSizeF(11.5 if self._active else 9.5)
            f.setWeight(QFont.Weight.Bold if self._active else QFont.Weight.DemiBold)
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 104.0)
            p.setFont(f)

            if is_lit or self._is_dark:
                p.setPen(QColor(0, 0, 0, 90))
                p.drawText(inner.translated(0.0, 1.0), Qt.AlignmentFlag.AlignCenter, txt)
                txt_col = QColor("#FFFFFF") if (is_lit or ht > 0.45) else QColor(self._palette.get("title") or "#F1F5F9")
            else:
                if ht > 0.65:
                    txt_col = QColor("#FFFFFF")
                else:
                    txt_col = self._primary.darker(185)
            p.setPen(txt_col)
            p.drawText(inner, Qt.AlignmentFlag.AlignCenter, txt)

        # 5. Badge numerico opzionale (es. inbox note / richieste amicizia)
        if self._badge_count > 0:
            badge_txt = "9+" if self._badge_count > 9 else str(self._badge_count)
            bw = 15.0 if len(badge_txt) == 1 else 19.0
            bh = 14.0
            bx = self.width() - bw - 0.5
            by = 0.5
            p.setBrush(QColor("#EF4444"))
            p.setPen(QPen(QColor("#0B0F17" if self._is_dark else "#FFFFFF"), 1.2))
            p.drawRoundedRect(QRectF(bx, by, bw, bh), 7.0, 7.0)
            bf = QFont("Segoe UI", 7)
            bf.setBold(True)
            p.setFont(bf)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(QRectF(bx, by - 0.5, bw, bh), Qt.AlignmentFlag.AlignCenter, badge_txt)

    @staticmethod
    def _extract_payload(mime) -> Optional[Dict[str, Any]]:
        if mime is None:
            return None
        if mime.hasFormat("application/x-flownotes-node"):
            try:
                data = json.loads(bytes(mime.data("application/x-flownotes-node")).decode("utf-8"))
                if isinstance(data, list) and data and data[0] in ("note", "group_note"):
                    return {"kind": "node", "data": data}
            except Exception:
                pass
        if mime.hasFormat("application/x-flownotes-tab"):
            try:
                info = json.loads(bytes(mime.data("application/x-flownotes-tab")).decode("utf-8"))
                if isinstance(info, dict) and info.get("source_pane_id"):
                    return {"kind": "tab", "data": info}
            except Exception:
                pass
        return None

    def dragEnterEvent(self, event):
        if self.acceptDrops() and self._extract_payload(event.mimeData()) is not None:
            self._drop_hover = True
            self.update()
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self.acceptDrops() and self._extract_payload(event.mimeData()) is not None:
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):
        if self._drop_hover:
            self._drop_hover = False
            self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        if self._drop_hover:
            self._drop_hover = False
            self.update()
        payload = self._extract_payload(event.mimeData()) if self.acceptDrops() else None
        if payload is not None:
            self.payloadDropped.emit(self.target_group_id, payload)
            event.acceptProposedAction()
            return
        super().dropEvent(event)


_RailDropButton = _RailOrbButton


class GroupDiscordRail(QFrame):
    """Rail verticale globale stile Discord/Orb-Glass (Orb in cima, Workspace al centro, Utility in basso)."""

    workspaceSelected = pyqtSignal(object)  # None (Locale) oppure group_id (int)
    graphRequested = pyqtSignal()
    flashcardsRequested = pyqtSignal()
    socialRequested = pyqtSignal()
    joinOrCreateRequested = pyqtSignal()
    changeGroupColorRequested = pyqtSignal(int, str)
    openGroupBoardRequested = pyqtSignal(int)
    copyDriveLinkRequested = pyqtSignal(int)
    removeGroupRequested = pyqtSignal(int)
    nodeDroppedOnWorkspace = pyqtSignal(object, object)  # target_group_id (int | None), payload dict

    _ACTIVE_SIZE = 46
    _INACTIVE_SIZE = 36
    _UTILITY_SIZE = 34

    def __init__(self, theme_key: str = "obsidian", is_dark: bool = True, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._theme_key = theme_key
        self._is_dark = bool(is_dark)
        self._palette: Dict[str, str] = {}
        self._groups: List[Dict[str, Any]] = []
        self._active_group_id: Optional[int] = None
        self._graph_active: bool = False
        self._flashcards_active: bool = False
        self._social_active: bool = False
        self._last_render_sig: Optional[tuple] = None

        self.setObjectName("NKGroupDiscordRail")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(62)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 10)
        root.setSpacing(6)
        root.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        # In cima al Rail globale: Segnaposto per l'unico vero Voice Orb + Dock Mondi
        self.orb_anchor = TopOrbAnchorWidget(size=44, parent=self)
        root.addWidget(self.orb_anchor, 0, Qt.AlignmentFlag.AlignHCenter)

        self._orb_sep = QFrame(self)
        self._orb_sep.setFixedSize(26, 1)
        root.addWidget(self._orb_sep, 0, Qt.AlignmentFlag.AlignHCenter)

        # Bottone Quaderno Locale (centrato con capsula luminosa sul bordo sinistro)
        loc_row = QWidget(self)
        loc_row.setFixedWidth(60)
        loc_row.setStyleSheet("background: transparent;")
        loc_lay = QHBoxLayout(loc_row)
        loc_lay.setContentsMargins(0, 0, 2, 0)
        loc_lay.setSpacing(2)
        self.local_pill = _RailIndicatorPill(height=self._ACTIVE_SIZE, parent=loc_row)
        loc_lay.addWidget(self.local_pill)
        loc_lay.addStretch(1)
        self.local_btn = _RailOrbButton("", target_group_id=None, kind="local", accept_drops=True, parent=loc_row)
        self.local_btn.setObjectName("NKRailLocalBtn")
        self.local_btn.setFixedSize(self._ACTIVE_SIZE, self._ACTIVE_SIZE)
        self.local_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.local_btn.setToolTip("Il mio Quaderno (Locale)\nTrascina qui una nota di gruppo per copiarla nel Quaderno")
        self.local_btn.clicked.connect(lambda: self.workspaceSelected.emit(None))
        self.local_btn.payloadDropped.connect(self.nodeDroppedOnWorkspace.emit)
        self.local_btn.hoverChanged.connect(self.local_pill.set_hovered)
        loc_lay.addWidget(self.local_btn)
        loc_lay.addStretch(1)
        loc_right_spacer = QWidget(loc_row)
        loc_right_spacer.setFixedSize(5, 24)
        loc_right_spacer.setStyleSheet("background: transparent;")
        loc_lay.addWidget(loc_right_spacer)
        root.addWidget(loc_row, 0, Qt.AlignmentFlag.AlignHCenter)

        self._top_sep = QFrame(self)
        self._top_sep.setFixedSize(24, 1)
        root.addWidget(self._top_sep, 0, Qt.AlignmentFlag.AlignHCenter)

        self.groups_scroll = QScrollArea(self)
        self.groups_scroll.setWidgetResizable(True)
        self.groups_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.groups_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.groups_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.groups_scroll.setStyleSheet("background: transparent; border: none;")

        self.groups_inner = QWidget()
        self.groups_inner.setStyleSheet("background: transparent;")
        self.groups_vbox = QVBoxLayout(self.groups_inner)
        self.groups_vbox.setContentsMargins(0, 0, 0, 0)
        self.groups_vbox.setSpacing(8)
        self.groups_vbox.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.groups_scroll.setWidget(self.groups_inner)
        root.addWidget(self.groups_scroll, 1)

        # Bottone "+" posizionato subito sotto all'elenco gruppi
        self._add_row = QWidget(self.groups_inner)
        self._add_row.setFixedWidth(60)
        self._add_row.setStyleSheet("background: transparent;")
        add_lay = QHBoxLayout(self._add_row)
        add_lay.setContentsMargins(0, 0, 2, 0)
        add_lay.setSpacing(2)
        add_left_spacer = QWidget(self._add_row)
        add_left_spacer.setFixedSize(5, 24)
        add_left_spacer.setStyleSheet("background: transparent;")
        add_lay.addWidget(add_left_spacer)
        add_lay.addStretch(1)
        self.add_btn = _RailOrbButton("", target_group_id=None, kind="add", accept_drops=False, parent=self._add_row)
        self.add_btn.setObjectName("NKRailAddBtn")
        self.add_btn.setFixedSize(self._INACTIVE_SIZE, self._INACTIVE_SIZE)
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setToolTip("Crea o Unisciti a un Gruppo...")
        self.add_btn.clicked.connect(self.joinOrCreateRequested.emit)
        add_lay.addWidget(self.add_btn)
        add_lay.addStretch(1)
        add_right_spacer = QWidget(self._add_row)
        add_right_spacer.setFixedSize(5, 24)
        add_right_spacer.setStyleSheet("background: transparent;")
        add_lay.addWidget(add_right_spacer)

        # Utility compatte in fondo al rail: Account/Amici & Flashcard
        self._bottom_sep = QFrame(self)
        self._bottom_sep.setFixedSize(24, 1)
        root.addWidget(self._bottom_sep, 0, Qt.AlignmentFlag.AlignHCenter)

        soc_row = QWidget(self)
        soc_row.setFixedWidth(60)
        soc_row.setStyleSheet("background: transparent;")
        soc_lay = QHBoxLayout(soc_row)
        soc_lay.setContentsMargins(0, 0, 2, 0)
        soc_lay.setSpacing(2)
        self.social_pill = _RailIndicatorPill(height=self._UTILITY_SIZE, parent=soc_row)
        soc_lay.addWidget(self.social_pill)
        soc_lay.addStretch(1)
        self.social_btn = _RailOrbButton("", target_group_id=None, kind="utility", accept_drops=False, parent=soc_row)
        self.social_btn.setObjectName("NKRailSocialBtn")
        self.social_btn.setFixedSize(self._UTILITY_SIZE, self._UTILITY_SIZE)
        self.social_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.social_btn.setToolTip("Account, Amici & Inbox Note")
        self.social_btn.clicked.connect(self.socialRequested.emit)
        self.social_btn.hoverChanged.connect(self.social_pill.set_hovered)
        soc_lay.addWidget(self.social_btn)
        soc_lay.addStretch(1)
        soc_right_spacer = QWidget(soc_row)
        soc_right_spacer.setFixedSize(5, 20)
        soc_right_spacer.setStyleSheet("background: transparent;")
        soc_lay.addWidget(soc_right_spacer)
        root.addWidget(soc_row, 0, Qt.AlignmentFlag.AlignHCenter)

        fc_row = QWidget(self)
        fc_row.setFixedWidth(60)
        fc_row.setStyleSheet("background: transparent;")
        fc_lay = QHBoxLayout(fc_row)
        fc_lay.setContentsMargins(0, 0, 2, 0)
        fc_lay.setSpacing(2)
        self.fc_pill = _RailIndicatorPill(height=self._UTILITY_SIZE, parent=fc_row)
        fc_lay.addWidget(self.fc_pill)
        fc_lay.addStretch(1)
        self.flashcards_btn = _RailOrbButton("", target_group_id=None, kind="utility", accept_drops=False, parent=fc_row)
        self.flashcards_btn.setObjectName("NKRailFlashcardsBtn")
        self.flashcards_btn.setFixedSize(self._UTILITY_SIZE, self._UTILITY_SIZE)
        self.flashcards_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.flashcards_btn.setToolTip("Flashcard — Ripasso attivo")
        self.flashcards_btn.clicked.connect(self.flashcardsRequested.emit)
        self.flashcards_btn.hoverChanged.connect(self.fc_pill.set_hovered)
        fc_lay.addWidget(self.flashcards_btn)
        fc_lay.addStretch(1)
        fc_right_spacer = QWidget(fc_row)
        fc_right_spacer.setFixedSize(5, 20)
        fc_right_spacer.setStyleSheet("background: transparent;")
        fc_lay.addWidget(fc_right_spacer)
        root.addWidget(fc_row, 0, Qt.AlignmentFlag.AlignHCenter)

        # Griglia compatta 2x3 per utility globali (Pomodoro, Spotify, Lettura, Novità, GPU, Impostazioni)
        self.utility_grid_host = QWidget(self)
        self.utility_grid_host.setFixedWidth(58)
        self.utility_grid_host.setStyleSheet("background: transparent;")
        self.utility_grid = QGridLayout(self.utility_grid_host)
        self.utility_grid.setContentsMargins(2, 2, 2, 2)
        self.utility_grid.setHorizontalSpacing(4)
        self.utility_grid.setVerticalSpacing(4)
        root.addWidget(self.utility_grid_host, 0, Qt.AlignmentFlag.AlignHCenter)

        # Slot inferiore per Account Google circolare
        self.account_slot_host = QWidget(self)
        self.account_slot_host.setFixedWidth(58)
        self.account_slot_host.setStyleSheet("background: transparent;")
        self.account_slot = QHBoxLayout(self.account_slot_host)
        self.account_slot.setContentsMargins(0, 2, 0, 0)
        self.account_slot.setSpacing(0)
        self.account_slot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.account_slot_host, 0, Qt.AlignmentFlag.AlignHCenter)

        self._apply_rail_chrome()

    def add_utility_button(self, row: int, col: int, btn: QPushButton):
        """Inserisce un pulsante compatto 25x25 nella griglia utility inferiore del Rail."""
        btn.setFixedSize(25, 25)
        self.utility_grid.addWidget(btn, row, col, Qt.AlignmentFlag.AlignCenter)

    def set_account_button(self, btn: QPushButton):
        """Inserisce il badge avatar Account in fondo al Rail globale."""
        btn.setFixedSize(32, 32)
        self.account_slot.addWidget(btn, 0, Qt.AlignmentFlag.AlignCenter)

    def active_group_id(self) -> Optional[int]:
        return self._active_group_id

    def set_graph_active(self, active: bool):
        self._graph_active = bool(active)

    def set_flashcards_active(self, active: bool):
        self._flashcards_active = bool(active)
        self._apply_flashcards_btn_style()
        self._apply_social_btn_style()

    def set_social_active(self, active: bool):
        self._social_active = bool(active)
        self._apply_social_btn_style()

    def set_social_badge(self, count: int):
        if hasattr(self, "social_btn"):
            self.social_btn.set_badge_count(count)

    def _apply_social_btn_style(self):
        if not hasattr(self, "social_btn"):
            return
        p = self._palette
        accent = p.get("accent") or DEFAULT_GROUP_COLOR
        self.social_btn.configure_orb(
            primary_hex=accent,
            active=self._social_active,
            is_dark=self._is_dark,
            icon_name="users",
            icon_size=16,
            theme_key=self._theme_key,
            palette=p,
        )
        self.social_pill.set_state(accent, active=self._social_active, hovered=self.social_pill._hovered)

    def _apply_flashcards_btn_style(self):
        p = self._palette
        accent = p.get("accent") or DEFAULT_GROUP_COLOR
        self.flashcards_btn.configure_orb(
            primary_hex=accent,
            active=self._flashcards_active,
            is_dark=self._is_dark,
            icon_name="cards",
            icon_size=16,
            theme_key=self._theme_key,
            palette=p,
        )
        self.fc_pill.set_state(accent, active=self._flashcards_active, hovered=self.fc_pill._hovered)

    def set_theme(self, theme_key: str, palette: Dict[str, str], is_dark: Optional[bool] = None):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        if is_dark is not None:
            self._is_dark = bool(is_dark)
        self._last_render_sig = None
        self._apply_rail_chrome()
        self._rebuild_items()

    def set_state(self, groups: List[Dict[str, Any]], active_group_id: Optional[int]):
        self._groups = list(groups or [])
        self._active_group_id = int(active_group_id) if active_group_id is not None else None
        sig = (
            self._active_group_id,
            tuple(
                (int(g["id"]), str(g.get("group_name") or ""), _group_color(g), normalize_role(g.get("role")))
                for g in self._groups
            ),
        )
        if sig == self._last_render_sig:
            return
        self._last_render_sig = sig
        self._rebuild_items()

    def _apply_rail_chrome(self):
        p = self._palette
        bg = p.get("sidebar_bg") or p.get("nav_bg") or ("#0D1117" if self._is_dark else "#ECEFF5")
        bd = p.get("card_border") or p.get("border") or ("#2A3342" if self._is_dark else "#D8DEE9")
        accent = p.get("accent") or DEFAULT_GROUP_COLOR
        sep_col = "rgba(148, 163, 184, 0.22)" if self._is_dark else "rgba(15, 23, 42, 0.12)"

        self.setStyleSheet(
            f"QFrame#NKGroupDiscordRail {{ background-color: {bg}; border-right: 1px solid {bd}; }}"
        )
        if hasattr(self, "_orb_sep"):
            self._orb_sep.setStyleSheet(f"background-color: {sep_col}; border: none;")
        self._top_sep.setStyleSheet(f"background-color: {sep_col}; border: none;")
        self._bottom_sep.setStyleSheet(f"background-color: {sep_col}; border: none;")
        self.add_btn.configure_orb(
            primary_hex=accent,
            active=False,
            is_dark=self._is_dark,
            icon_name="plus",
            icon_size=15,
            theme_key=self._theme_key,
            palette=p,
        )
        self._apply_flashcards_btn_style()
        self._apply_social_btn_style()

    def _rebuild_items(self):
        p = self._palette
        accent = p.get("accent") or DEFAULT_GROUP_COLOR

        # Update Quaderno Locale Orb button (46x46 attivo, 36x36 inattivo)
        is_loc_active = (self._active_group_id is None)
        loc_sz = self._ACTIVE_SIZE if is_loc_active else self._INACTIVE_SIZE
        self.local_btn.setFixedSize(loc_sz, loc_sz)
        self.local_pill.setFixedSize(5, loc_sz)
        self.local_btn.configure_orb(
            primary_hex=accent,
            secondary_hex="#A855F7",
            active=is_loc_active,
            is_dark=self._is_dark,
            icon_name="notes",
            icon_size=19 if is_loc_active else 15,
            theme_key=self._theme_key,
            palette=p,
        )
        self.local_pill.set_state(accent, active=is_loc_active, hovered=False)

        # Stacca _add_row prima di svuotare le righe gruppi così non viene distrutto
        self.groups_vbox.removeWidget(self._add_row)
        while self.groups_vbox.count():
            it = self.groups_vbox.takeAt(0)
            w = it.widget() if it else None
            if w is not None and w is not self._add_row:
                w.deleteLater()

        for g in self._groups:
            gid = int(g["id"])
            gname = (g.get("group_name") or "Gruppo").strip()
            gcol = _group_color(g)
            role_norm = normalize_role(g.get("role"))
            role_lbl = "Amministratore" if role_norm == "admin" else "Utente"
            src_lbl = "Cartella Locale" if (g.get("local_fallback_path") or "").strip() else "Google Drive"
            is_active = (self._active_group_id is not None and int(self._active_group_id) == gid)
            btn_sz = self._ACTIVE_SIZE if is_active else self._INACTIVE_SIZE

            row = QWidget(self.groups_inner)
            row.setFixedWidth(60)
            row.setStyleSheet("background: transparent;")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 2, 0)
            rl.setSpacing(2)

            pill = _RailIndicatorPill(height=btn_sz, parent=row)
            pill.set_state(gcol, active=is_active, hovered=False)
            rl.addWidget(pill)
            rl.addStretch(1)

            btn = _RailOrbButton(_group_initials(gname), target_group_id=gid, kind="group", accept_drops=True, parent=row)
            btn.setObjectName("NKRailGroupBtn")
            btn.setProperty("group_id", gid)
            btn.setFixedSize(btn_sz, btn_sz)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(
                f"{gname}\nRuolo: {role_lbl}\nSorgente: {src_lbl}\n"
                "Trascina qui una nota per pubblicarla o spostarla in questo gruppo"
            )
            btn.configure_orb(
                primary_hex=gcol,
                active=is_active,
                is_dark=self._is_dark,
                icon_name=None,
                theme_key=self._theme_key,
                palette=p,
            )
            btn.clicked.connect(lambda _chk=False, target_id=gid: self.workspaceSelected.emit(target_id))
            btn.payloadDropped.connect(self.nodeDroppedOnWorkspace.emit)
            btn.hoverChanged.connect(pill.set_hovered)
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, target_g=dict(g), src_btn=btn: self._open_group_context_menu(target_g, src_btn.mapToGlobal(pos))
            )
            rl.addWidget(btn)
            rl.addStretch(1)

            right_spacer = QWidget(row)
            right_spacer.setFixedSize(5, btn_sz)
            right_spacer.setStyleSheet("background: transparent;")
            rl.addWidget(right_spacer)

            self.groups_vbox.addWidget(row)

        self.groups_vbox.addWidget(self._add_row)
        self._add_row.show()
        self.groups_vbox.addStretch(1)

    def _open_group_context_menu(self, group_rec: Dict[str, Any], global_pos: QPoint):
        gid = int(group_rec["id"])
        is_admin = (normalize_role(group_rec.get("role")) == "admin")
        p = self._palette
        bg = p.get("combo_popup_bg") or p.get("dialog_bg") or p.get("card_bg") or "#1E293B"
        fg = p.get("text") or "#F8FAFC"
        bd = p.get("card_border") or p.get("border") or "#334155"
        hv = p.get("nav_hover") or "#334155"

        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; border-radius: 8px; padding: 5px; }}"
            f"QMenu::item {{ padding: 6px 12px; border-radius: 5px; }}"
            f"QMenu::item:selected {{ background-color: {hv}; }}"
            f"QMenu::separator {{ height: 1px; background-color: {bd}; margin: 4px 8px; }}"
        )
        drive_fid = str(group_rec.get("drive_folder_id") or "").strip()
        if drive_fid:
            act_copy = menu.addAction(
                get_icon("link", theme_key=self._theme_key, role="accent", size=14),
                "Copia link invito Drive",
            )
            act_copy.triggered.connect(lambda: self.copyDriveLinkRequested.emit(gid))

        act_board = menu.addAction(
            get_icon("board", theme_key=self._theme_key, role="accent", size=14),
            "Apri Bacheca & Impostazioni",
        )
        act_board.triggered.connect(lambda: self.openGroupBoardRequested.emit(gid))

        if is_admin:
            col_menu = menu.addMenu("Cambia colore gruppo")
            col_menu.setStyleSheet(menu.styleSheet())
            for c_hex in GROUP_COLOR_PALETTE:
                act_c = col_menu.addAction(_make_color_dot_icon(c_hex, size=12), c_hex)
                act_c.triggered.connect(
                    lambda _chk=False, target_id=gid, col=c_hex: self.changeGroupColorRequested.emit(target_id, col)
                )

        menu.addSeparator()
        act_rem = menu.addAction(
            get_icon("trash", theme_key=self._theme_key, role="danger", size=14),
            "Scollega gruppo...",
        )
        act_rem.triggered.connect(lambda: self.removeGroupRequested.emit(gid))
        menu.exec(global_pos)


class Win11TabBar(QWidget):
    """Barra delle schede stile Windows 11 File Explorer con pulsante + e middle-click per chiudere."""

    tabSelected = pyqtSignal(int)
    tabCloseRequested = pyqtSignal(int)
    tabMoved = pyqtSignal(int, int)
    newTabRequested = pyqtSignal()
    splitTabRequested = pyqtSignal(int)
    duplicateTabRequested = pyqtSignal(int)
    closeOtherTabsRequested = pyqtSignal(int)
    closeAllTabsRequested = pyqtSignal()
    nodeDroppedFromTree = pyqtSignal(object)

    def __init__(self, theme_key: str = "obsidian", is_dark: bool = True, pane_id: str = "left", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._theme_key = theme_key
        self._is_dark = is_dark
        self._pane_id = pane_id
        self._palette: Dict[str, str] = {}
        self._drag_start_pos: Optional[QPoint] = None
        self._drag_tab_idx: int = -1
        self._recording_tab_id: Optional[str] = None
        self.setObjectName("NKWin11TabStrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAcceptDrops(True)
        self.setMinimumHeight(38)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 0)
        lay.setSpacing(4)

        self.tab_bar = QTabBar(self)
        self.tab_bar.setObjectName("NKWin11TabBar")
        self.tab_bar.setExpanding(False)
        self.tab_bar.setMovable(True)
        self.tab_bar.setUsesScrollButtons(True)
        self.tab_bar.setDrawBase(False)
        self.tab_bar.setElideMode(Qt.TextElideMode.ElideRight)
        self.tab_bar.setMinimumHeight(32)
        self.tab_bar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tab_bar.currentChanged.connect(self.tabSelected.emit)
        self.tab_bar.tabMoved.connect(self.tabMoved.emit)
        self.tab_bar.customContextMenuRequested.connect(self._on_context_menu)
        self.tab_bar.installEventFilter(self)
        lay.addWidget(self.tab_bar, 0, Qt.AlignmentFlag.AlignBottom)

        self.new_tab_btn = QPushButton(self)
        self.new_tab_btn.setObjectName("NKNewTabBtn")
        self.new_tab_btn.setFixedSize(28, 28)
        self.new_tab_btn.setIcon(get_icon("plus", theme_key=theme_key, role="subtitle", size=14))
        self.new_tab_btn.setToolTip("Nuova nota in una nuova scheda (Ctrl+N)")
        self.new_tab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.new_tab_btn.clicked.connect(self.newTabRequested.emit)
        lay.addWidget(self.new_tab_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)

    def set_theme(self, theme_key: str, palette: Dict[str, str], is_dark: Optional[bool] = None):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        if is_dark is not None:
            self._is_dark = bool(is_dark)
        self.new_tab_btn.setIcon(get_icon("plus", theme_key=theme_key, role="subtitle", size=14))
        p = self._palette
        strip_bg = (
            p.get("nk_sidebar_bg")
            or p.get("sidebar_bg")
            or ("#0D1119" if self._is_dark else "#F7F8FA")
        )
        sel_bg = p.get("editor_bg") or p.get("card_bg") or ("#0B0E14" if self._is_dark else "#FFFFFF")
        bd = p.get("divider") or p.get("card_border") or ("rgba(255,255,255,0.07)" if self._is_dark else "#E5E7EB")
        fg = p.get("subtitle") or ("#94A3B8" if self._is_dark else "#64748B")
        sel_fg = p.get("title") or ("#F8FAFC" if self._is_dark else "#0F172A")
        tab_hv = "rgba(255, 255, 255, 0.05)" if self._is_dark else "rgba(15, 23, 42, 0.05)"
        btn_hv = "rgba(255, 255, 255, 0.09)" if self._is_dark else "rgba(15, 23, 42, 0.07)"
        self.setStyleSheet(
            f"QWidget#NKWin11TabStrip {{ background-color: {strip_bg}; border: none; }}"
        )
        self.tab_bar.setStyleSheet(
            f"QTabBar#NKWin11TabBar {{ background: transparent; border: none; }}"
            f"QTabBar#NKWin11TabBar::tab {{ "
            f"background-color: transparent; color: {fg}; border: 1px solid transparent; "
            f"border-bottom: none; border-top-left-radius: 8px; border-top-right-radius: 8px; "
            f"padding: 5px 8px 6px 12px; min-height: 20px; margin-right: 2px; min-width: 110px; max-width: 220px; font-size: 12px; }}"
            f"QTabBar#NKWin11TabBar::tab:hover {{ background-color: {tab_hv}; color: {sel_fg}; }}"
            f"QTabBar#NKWin11TabBar::tab:selected {{ "
            f"background-color: {sel_bg}; color: {sel_fg}; border: 1px solid {bd}; "
            f"border-bottom: none; font-weight: 600; }}"
        )
        self.new_tab_btn.setStyleSheet(
            f"QPushButton#NKNewTabBtn {{ background: transparent; border: none; border-radius: 6px; "
            f"min-width: 28px; max-width: 28px; min-height: 28px; max-height: 28px; padding: 0px; margin: 0px; }}"
            f"QPushButton#NKNewTabBtn:hover {{ background-color: {btn_hv}; }}"
        )

    def set_recording_tab_id(self, tab_id: Optional[str]):
        self._recording_tab_id = tab_id or None

    def sync_tabs(self, tabs: List[TabContext], active_idx: int):
        self.tab_bar.blockSignals(True)
        while self.tab_bar.count() > 0:
            self.tab_bar.removeTab(0)

        for i, tab in enumerate(tabs):
            is_rec = bool(self._recording_tab_id and tab.tab_id == self._recording_tab_id)
            if is_rec:
                gcol = _group_color(tab.group_rec) if tab.workspace_type in ("group", "board", "channel") else None
                ic = _make_color_dot_icon("#EF4444", size=12, ring=True)
                tip = f"● REC in corso — {tab.title}"
            elif tab.workspace_type in ("group", "board", "channel"):
                gcol = _group_color(tab.group_rec)
                ic = _make_color_dot_icon(gcol, size=12, ring=(tab.workspace_type in ("board", "channel")))
                gname = (tab.group_rec or {}).get("group_name") or "Gruppo"
                tip = f"{tab.title} — Gruppo: {gname}"
            else:
                gcol = None
                ic = get_icon("file", theme_key=self._theme_key, role="subtitle", size=13)
                tip = f"{tab.title} ({'Cestino' if tab.is_trashed else 'Locale'})"

            idx = self.tab_bar.addTab(ic, tab.display_title())
            if gcol:
                self.tab_bar.setTabTextColor(idx, QColor(gcol))
            self.tab_bar.setTabToolTip(idx, tip)

            close_btn = QPushButton()
            close_btn.setObjectName("NKTabCloseBtn")
            close_btn.setFixedSize(18, 18)
            close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            close_btn.setIcon(get_icon("close", theme_key=self._theme_key, role="subtitle", size=10))
            close_btn.setToolTip("Chiudi scheda (Ctrl+W)")
            close_hv = "rgba(255, 255, 255, 0.11)" if self._is_dark else "rgba(15, 23, 42, 0.08)"
            close_pr = "rgba(255, 255, 255, 0.16)" if self._is_dark else "rgba(15, 23, 42, 0.14)"
            close_btn.setStyleSheet(
                "QPushButton#NKTabCloseBtn { background: transparent; border: none; border-radius: 4px; "
                "min-width: 18px; max-width: 18px; min-height: 18px; max-height: 18px; padding: 0px; margin: 0px; }"
                f"QPushButton#NKTabCloseBtn:hover {{ background-color: {close_hv}; }}"
                f"QPushButton#NKTabCloseBtn:pressed {{ background-color: {close_pr}; }}"
            )
            close_btn.clicked.connect(lambda _chk=False, btn=close_btn: self._on_close_btn_clicked(btn))

            close_wrap = QWidget(self.tab_bar)
            close_wrap.setStyleSheet("background: transparent; border: none;")
            close_wrap.setFixedSize(24, 18)
            cw_lay = QHBoxLayout(close_wrap)
            cw_lay.setContentsMargins(0, 0, 6, 0)
            cw_lay.setSpacing(0)
            cw_lay.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignCenter)
            self.tab_bar.setTabButton(idx, QTabBar.ButtonPosition.RightSide, close_wrap)

        if 0 <= active_idx < self.tab_bar.count():
            self.tab_bar.setCurrentIndex(active_idx)
        self.tab_bar.blockSignals(False)

    def _on_close_btn_clicked(self, btn: QPushButton):
        parent_w = btn.parentWidget()
        for idx in range(self.tab_bar.count()):
            tb = self.tab_bar.tabButton(idx, QTabBar.ButtonPosition.RightSide)
            if tb is btn or (parent_w is not None and tb is parent_w):
                self.tabCloseRequested.emit(idx)
                return

    def update_tab_title(self, idx: int, tab: TabContext):
        if 0 <= idx < self.tab_bar.count():
            self.tab_bar.setTabText(idx, tab.display_title())

    def eventFilter(self, watched, event):
        if watched is self.tab_bar:
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.MiddleButton:
                    idx = self.tab_bar.tabAt(event.pos())
                    if idx >= 0:
                        self.tabCloseRequested.emit(idx)
                        return True
                elif event.button() == Qt.MouseButton.LeftButton:
                    self._drag_start_pos = event.pos()
                    self._drag_tab_idx = self.tab_bar.tabAt(event.pos())
            elif etype == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if (
                    (event.buttons() & Qt.MouseButton.LeftButton)
                    and self._drag_start_pos is not None
                    and self._drag_tab_idx >= 0
                ):
                    pos = event.pos()
                    # Se l'utente trascina fuori dalla barra delle schede (stile Chrome), avvia il drag tra pannelli
                    if pos.y() < -14 or pos.y() > self.tab_bar.height() + 14:
                        idx = self._drag_tab_idx
                        self._drag_start_pos = None
                        self._drag_tab_idx = -1
                        if 0 <= idx < self.tab_bar.count():
                            drag = QDrag(self)
                            mime = QMimeData()
                            payload = json.dumps({"source_pane_id": self._pane_id, "tab_idx": idx}).encode("utf-8")
                            mime.setData("application/x-flownotes-tab", payload)
                            drag.setMimeData(mime)
                            t_rect = self.tab_bar.tabRect(idx)
                            if t_rect.isValid():
                                pix = self.tab_bar.grab(t_rect)
                                drag.setPixmap(pix)
                                drag.setHotSpot(QPoint(min(t_rect.width() // 2, 60), t_rect.height() // 2))
                            drag.exec(Qt.DropAction.MoveAction)
                            return True
            elif etype == QEvent.Type.MouseButtonRelease:
                self._drag_start_pos = None
                self._drag_tab_idx = -1
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-node"):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-node"):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-node"):
            try:
                raw = bytes(event.mimeData().data("application/x-flownotes-node")).decode("utf-8")
                data = json.loads(raw)
                if data:
                    self.nodeDroppedFromTree.emit(tuple(data))
                    event.acceptProposedAction()
                    return
            except Exception:
                pass
        super().dropEvent(event)

    def _on_context_menu(self, pos: QPoint):
        idx = self.tab_bar.tabAt(pos)
        if idx < 0:
            return
        menu = QMenu(self)
        p = self._palette
        bg = p.get("combo_popup_bg") or p.get("card_bg") or "#1E293B"
        fg = p.get("text") or "#F8FAFC"
        bd = p.get("card_border") or "#334155"
        hv = p.get("nav_hover") or "#334155"
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; border-radius: 8px; padding: 4px; }}"
            f"QMenu::item {{ padding: 6px 12px; border-radius: 5px; }}"
            f"QMenu::item:selected {{ background-color: {hv}; }}"
        )
        act_split = menu.addAction(get_icon("split_h", theme_key=self._theme_key, size=14), "Sposta nel pannello affiancato (Ctrl+\\)")
        act_split.triggered.connect(lambda: self.splitTabRequested.emit(idx))
        act_dup = menu.addAction(get_icon("copy", theme_key=self._theme_key, size=14), "Duplica scheda")
        act_dup.triggered.connect(lambda: self.duplicateTabRequested.emit(idx))
        menu.addSeparator()
        act_close = menu.addAction(get_icon("close", theme_key=self._theme_key, size=14), "Chiudi scheda (Ctrl+W)")
        act_close.triggered.connect(lambda: self.tabCloseRequested.emit(idx))
        act_others = menu.addAction("Chiudi altre schede")
        act_others.triggered.connect(lambda: self.closeOtherTabsRequested.emit(idx))
        act_all = menu.addAction("Chiudi tutte")
        act_all.triggered.connect(self.closeAllTabsRequested.emit)
        menu.exec(self.tab_bar.mapToGlobal(pos))


class BreadcrumbBar(QWidget):
    """Barra unificata: Breadcrumb cliccabile a sinistra + Switch stato & azioni Editor a destra."""

    acquireLockRequested = pyqtSignal()
    publishGroupRequested = pyqtSignal()
    copyToLocalRequested = pyqtSignal()
    publishLocalToGroupRequested = pyqtSignal()
    publishLocalToSpecificGroupRequested = pyqtSignal(int)
    noteStatusChangeRequested = pyqtSignal(str)  # 'published' | 'maintenance' | 'make_private'
    deleteNoteFromSwitchRequested = pyqtSignal()
    rootClicked = pyqtSignal()
    subjectClicked = pyqtSignal(str)

    def __init__(self, theme_key: str = "obsidian", is_dark: bool = True, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._theme_key = theme_key
        self._is_dark = is_dark
        self._palette: Dict[str, str] = {}
        self._current_subject: str = "Generale"
        self._groups: List[Dict[str, Any]] = []
        self._current_tab: Optional[TabContext] = None
        self._full_path_text: str = ""
        self.setObjectName("NKBreadcrumbBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumWidth(0)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 4, 12, 4)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.root_btn = QPushButton("Il mio Quaderno")
        self.root_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.root_btn.clicked.connect(self.rootClicked.emit)
        lay.addWidget(self.root_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.sep_1 = QLabel("›")
        lay.addWidget(self.sep_1, 0, Qt.AlignmentFlag.AlignVCenter)

        self.subj_btn = QPushButton("Generale")
        self.subj_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.subj_btn.clicked.connect(lambda: self.subjectClicked.emit(self._current_subject))
        lay.addWidget(self.subj_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.sep_2 = QLabel("›")
        lay.addWidget(self.sep_2, 0, Qt.AlignmentFlag.AlignVCenter)

        self.path_lbl = QLabel("")
        self.path_lbl.setObjectName("NKBreadcrumbPath")
        self.path_lbl.setMinimumWidth(0)
        self.path_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self.path_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

        # Stato Lock + Switch Stato Nota
        self.lock_pill = QLabel("")
        self.lock_pill.setObjectName("NKLockPill")
        self.lock_pill.setFixedHeight(32)
        self.lock_pill.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.lock_pill.setVisible(False)
        lay.addWidget(self.lock_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self.status_switch_btn = QPushButton(" Privata ▾")
        self.status_switch_btn.setObjectName("NKNoteStatusSwitch")
        self.status_switch_btn.setFixedHeight(32)
        self.status_switch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.status_switch_btn.setToolTip("Stato della nota: Privata, Pubblicata, In manutenzione o Elimina")
        self.status_switch_btn.clicked.connect(self._open_status_switch_menu)
        self.status_switch_btn.setVisible(False)
        lay.addWidget(self.status_switch_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_acquire_lock = QPushButton(" Acquisisci Lock")
        self.btn_acquire_lock.setObjectName("NKToolbarPill")
        self.btn_acquire_lock.setFixedHeight(32)
        self.btn_acquire_lock.setIcon(get_icon("lock_open", theme_key=theme_key, role="text", size=13))
        self.btn_acquire_lock.clicked.connect(self.acquireLockRequested.emit)
        self.btn_acquire_lock.setVisible(False)
        lay.addWidget(self.btn_acquire_lock, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_publish_group = QPushButton(" Salva nel Gruppo")
        self.btn_publish_group.setObjectName("NKActionBtn")
        self.btn_publish_group.setFixedHeight(32)
        self.btn_publish_group.setIcon(get_icon("upload", theme_key=theme_key, role="accent", size=13))
        self.btn_publish_group.clicked.connect(self.publishGroupRequested.emit)
        self.btn_publish_group.setVisible(False)
        lay.addWidget(self.btn_publish_group, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_copy_local = QPushButton(" Copia nel Quaderno")
        self.btn_copy_local.setObjectName("NKToolbarPill")
        self.btn_copy_local.setFixedHeight(28)
        self.btn_copy_local.setIcon(get_icon("copy", theme_key=theme_key, role="text", size=13))
        self.btn_copy_local.clicked.connect(self.copyToLocalRequested.emit)
        self.btn_copy_local.setVisible(False)

        self.btn_publish_local = QPushButton(" Pubblica in un Gruppo...")
        self.btn_publish_local.setObjectName("NKToolbarPill")
        self.btn_publish_local.setFixedHeight(28)
        self.btn_publish_local.setIcon(get_icon("cloud", theme_key=theme_key, role="text", size=13))
        self.btn_publish_local.clicked.connect(self.publishLocalToGroupRequested.emit)
        self.btn_publish_local.setVisible(False)

        # Slot per la strip di azioni condivisa dell'editor (Vista Studio, RSVP, Whis icon, ..., Time Machine, Split, Focus)
        self.toolbar_slot = QHBoxLayout()
        self.toolbar_slot.setContentsMargins(0, 0, 0, 0)
        self.toolbar_slot.setSpacing(4)
        lay.addLayout(self.toolbar_slot)

    def set_groups(self, groups: List[Dict[str, Any]]):
        self._groups = list(groups or [])

    def set_theme(self, theme_key: str, palette: Dict[str, str], is_dark: Optional[bool] = None):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        if is_dark is not None:
            self._is_dark = bool(is_dark)
        surface_bg = self._palette.get("editor_bg") or self._palette.get("card_bg") or ("#0B0E14" if self._is_dark else "#FFFFFF")
        soft_bd = self._palette.get("divider") or self._palette.get("card_border") or ("rgba(255,255,255,0.06)" if self._is_dark else "#ECEEF2")
        self.setStyleSheet(
            f"QWidget#NKBreadcrumbBar {{ background-color: {surface_bg}; border-bottom: 1px solid {soft_bd}; }}"
        )
        sub_col = self._palette.get("subtitle") or "#94A3B8"
        title_col = self._palette.get("title") or "#F8FAFC"
        btn_qss = (
            f"QPushButton {{ background: transparent; border: none; color: {sub_col}; "
            "font-size: 11.5px; padding: 2px 4px; border-radius: 4px; }"
            f"QPushButton:hover {{ color: {title_col}; background-color: rgba(148,163,184,0.12); }}"
        )
        self._default_root_btn_qss = btn_qss
        self.root_btn.setStyleSheet(btn_qss)
        self.subj_btn.setStyleSheet(btn_qss)
        self.sep_1.setStyleSheet(f"color: {sub_col}; font-size: 11.5px; background: transparent;")
        self.sep_2.setStyleSheet(f"color: {sub_col}; font-size: 11.5px; background: transparent;")
        self.path_lbl.setStyleSheet(f"color: {title_col}; font-size: 11.5px; font-weight: 600; background: transparent;")
        self.btn_acquire_lock.setIcon(get_icon("lock_open", theme_key=theme_key, role="text", size=13))
        self.btn_publish_group.setIcon(get_icon("upload", theme_key=theme_key, role="accent", size=13))
        self.btn_copy_local.setIcon(get_icon("copy", theme_key=theme_key, role="text", size=13))
        self.btn_publish_local.setIcon(get_icon("cloud", theme_key=theme_key, role="text", size=13))
        if self._current_tab is not None:
            self.update_from_tab(self._current_tab)

    def _style_status_switch(self, hex_color: str, label_text: str):
        rad = self._palette.get("btn_radius") or "8px"
        self.status_switch_btn.setIcon(_make_color_dot_icon(hex_color, size=10))
        self.status_switch_btn.setText(f" {label_text} ▾")
        self.status_switch_btn.setStyleSheet(
            f"QPushButton#NKNoteStatusSwitch {{ background-color: {_hex_to_rgba(hex_color, 0.14)}; "
            f"border: 1px solid {_hex_to_rgba(hex_color, 0.42)}; color: {hex_color}; "
            f"min-height: 32px; max-height: 32px; border-radius: {rad}; "
            "font-size: 12px; font-weight: 600; padding: 0px 12px; margin: 0px; }"
            f"QPushButton#NKNoteStatusSwitch:hover {{ background-color: {_hex_to_rgba(hex_color, 0.24)}; }}"
        )

    def _open_status_switch_menu(self):
        tab = self._current_tab
        if tab is None or tab.workspace_type in ("board", "channel") or tab.is_trashed:
            return
        p = self._palette
        bg = p.get("combo_popup_bg") or p.get("dialog_bg") or p.get("card_bg") or "#1E293B"
        fg = p.get("text") or "#F8FAFC"
        bd = p.get("card_border") or p.get("border") or "#334155"
        hv = p.get("nav_hover") or "#334155"

        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; border-radius: 8px; padding: 5px; }}"
            "QMenu::item { padding: 7px 12px; border-radius: 5px; font-size: 12px; }"
            f"QMenu::item:selected {{ background-color: {hv}; }}"
            f"QMenu::separator {{ height: 1px; background-color: {bd}; margin: 4px 8px; }}"
        )

        if tab.workspace_type == "local":
            act_priv = menu.addAction(_make_color_dot_icon("#94A3B8", size=10), "Privata (Quaderno locale)")
            act_priv.setCheckable(True)
            act_priv.setChecked(True)
            act_priv.setEnabled(False)

            if self._groups:
                pub_menu = menu.addMenu(get_icon("cloud", theme_key=self._theme_key, role="accent", size=14), "Pubblica in un Gruppo")
                pub_menu.setStyleSheet(menu.styleSheet())
                for g in self._groups:
                    gid = int(g["id"])
                    gcol = _group_color(g)
                    act_g = pub_menu.addAction(_make_color_dot_icon(gcol, size=10), str(g.get("group_name") or "Gruppo"))
                    act_g.triggered.connect(
                        lambda _chk=False, target_id=gid: self.publishLocalToSpecificGroupRequested.emit(target_id)
                    )
            else:
                act_pub = menu.addAction(
                    get_icon("cloud", theme_key=self._theme_key, role="accent", size=14),
                    "Pubblica in un Gruppo...",
                )
                act_pub.triggered.connect(self.publishLocalToGroupRequested.emit)

            menu.addSeparator()
            act_del = menu.addAction(
                get_icon("trash", theme_key=self._theme_key, role="danger", size=14),
                "Sposta nel Cestino",
            )
            act_del.triggered.connect(self.deleteNoteFromSwitchRequested.emit)
        elif tab.workspace_type == "group":
            is_maint = (tab.note_status == NOTE_STATUS_MAINTENANCE)
            can_maint = bool(tab.can_set_maintenance)
            can_del = bool(tab.can_delete_in_group)

            act_pub = menu.addAction(_make_color_dot_icon("#10B981", size=10), "Pubblicata nel gruppo")
            act_pub.setCheckable(True)
            act_pub.setChecked(not is_maint)
            if is_maint:
                act_pub.setEnabled(can_maint)
                if not can_maint:
                    act_pub.setToolTip("Solo gli Amministratori o utenti autorizzati possono modificare lo stato manutenzione")
                act_pub.triggered.connect(lambda: self.noteStatusChangeRequested.emit(NOTE_STATUS_PUBLISHED))
            else:
                act_pub.setEnabled(False)

            act_maint = menu.addAction(_make_color_dot_icon("#F59E0B", size=10), "In manutenzione (sola lettura)")
            act_maint.setCheckable(True)
            act_maint.setChecked(is_maint)
            if not is_maint:
                act_maint.setEnabled(can_maint)
                if not can_maint:
                    act_maint.setToolTip("Solo gli Amministratori o utenti autorizzati possono impostare la manutenzione")
                act_maint.triggered.connect(lambda: self.noteStatusChangeRequested.emit(NOTE_STATUS_MAINTENANCE))
            else:
                act_maint.setEnabled(False)

            menu.addSeparator()
            act_copy = menu.addAction(
                get_icon("copy", theme_key=self._theme_key, role="text", size=14),
                "Copia come Privata nel Quaderno",
            )
            act_copy.triggered.connect(self.copyToLocalRequested.emit)

            act_make_priv = menu.addAction(
                get_icon("lock", theme_key=self._theme_key, role="text", size=14),
                "Rendi Privata (sposta nel Quaderno)",
            )
            act_make_priv.setEnabled(can_del)
            if not can_del:
                act_make_priv.setToolTip("Richiede il permesso di eliminare la nota dal gruppo")
            act_make_priv.triggered.connect(lambda: self.noteStatusChangeRequested.emit("make_private"))

            menu.addSeparator()
            act_del = menu.addAction(
                get_icon("trash", theme_key=self._theme_key, role="danger", size=14),
                "Elimina dal gruppo",
            )
            act_del.setEnabled(can_del)
            if not can_del:
                act_del.setToolTip("Non hai il permesso di eliminare questa nota (permessi Amministratore)")
            act_del.triggered.connect(self.deleteNoteFromSwitchRequested.emit)

        menu.exec(self.status_switch_btn.mapToGlobal(QPoint(0, self.status_switch_btn.height() + 4)))

    def _set_path_text(self, text: str):
        self._full_path_text = text or ""
        self.path_lbl.setToolTip(self._full_path_text)
        self._update_responsive_breadcrumb()

    def _update_responsive_breadcrumb(self):
        tab = self._current_tab
        compact = (self.width() > 0 and self.width() < 470)
        if tab is not None and tab.workspace_type in ("local", "group"):
            self.root_btn.setVisible(not compact)
            self.sep_1.setVisible(not compact)
        full = self._full_path_text
        if not full:
            self.path_lbl.setText("")
            return
        avail = self.path_lbl.width()
        if avail > 20:
            fm = QFontMetrics(self.path_lbl.font())
            self.path_lbl.setText(fm.elidedText(full, Qt.TextElideMode.ElideRight, max(24, avail - 4)))
        else:
            self.path_lbl.setText(full if len(full) <= 28 else full[:27] + "…")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_responsive_breadcrumb()

    def update_from_tab(self, tab: Optional[TabContext]):
        self._current_tab = tab
        default_root_qss = getattr(self, "_default_root_btn_qss", "")
        if tab is None:
            if default_root_qss:
                self.root_btn.setStyleSheet(default_root_qss)
            self.root_btn.setVisible(True)
            self.root_btn.setText("Il mio Quaderno")
            self.sep_1.setVisible(False)
            self.subj_btn.setVisible(False)
            self.sep_2.setVisible(False)
            self._set_path_text("")
            self.lock_pill.setVisible(False)
            self.status_switch_btn.setVisible(False)
            self.btn_acquire_lock.setVisible(False)
            self.btn_publish_group.setVisible(False)
            self.btn_copy_local.setVisible(False)
            self.btn_publish_local.setVisible(False)
            return

        if tab.workspace_type == "board":
            gname = (tab.group_rec or {}).get("group_name") or "Gruppo"
            gcol = _group_color(tab.group_rec)
            self.root_btn.setStyleSheet(
                f"QPushButton {{ background-color: {_hex_to_rgba(gcol, 0.16)}; "
                f"border: 1px solid {_hex_to_rgba(gcol, 0.45)}; color: {gcol}; "
                "font-size: 11.5px; font-weight: 700; padding: 2px 8px; border-radius: 6px; }"
                f"QPushButton:hover {{ background-color: {_hex_to_rgba(gcol, 0.25)}; }}"
            )
            self.root_btn.setVisible(True)
            self.root_btn.setText(gname)
            self.sep_1.setVisible(True)
            self.subj_btn.setVisible(False)
            self.sep_2.setVisible(False)
            self._set_path_text("Bacheca & Stato Sbobine")
            self.lock_pill.setVisible(False)
            self.status_switch_btn.setVisible(False)
            self.btn_acquire_lock.setVisible(False)
            self.btn_publish_group.setVisible(False)
            self.btn_copy_local.setVisible(False)
            self.btn_publish_local.setVisible(False)
            return

        if tab.workspace_type == "channel":
            gname = (tab.group_rec or {}).get("group_name") or "Gruppo"
            gcol = _group_color(tab.group_rec)
            self.root_btn.setStyleSheet(
                f"QPushButton {{ background-color: {_hex_to_rgba(gcol, 0.16)}; "
                f"border: 1px solid {_hex_to_rgba(gcol, 0.45)}; color: {gcol}; "
                "font-size: 11.5px; font-weight: 700; padding: 2px 8px; border-radius: 6px; }"
                f"QPushButton:hover {{ background-color: {_hex_to_rgba(gcol, 0.25)}; }}"
            )
            self.root_btn.setVisible(True)
            self.root_btn.setText(gname)
            self.sep_1.setVisible(True)
            cat_lbl = (tab.category_name or "").strip()
            self.subj_btn.setText(cat_lbl)
            self.subj_btn.setVisible(bool(cat_lbl))
            self.sep_2.setVisible(bool(cat_lbl))
            ch_title = (tab.title or "canale").lstrip("#")
            self._set_path_text(f"#{ch_title}")
            self.lock_pill.setVisible(False)
            self.status_switch_btn.setVisible(False)
            self.btn_acquire_lock.setVisible(False)
            self.btn_publish_group.setVisible(False)
            self.btn_copy_local.setVisible(False)
            self.btn_publish_local.setVisible(False)
            return

        if tab.workspace_type == "group":
            gname = (tab.group_rec or {}).get("group_name") or "Gruppo"
            gcol = _group_color(tab.group_rec)
            self.root_btn.setStyleSheet(
                f"QPushButton {{ background-color: {_hex_to_rgba(gcol, 0.16)}; "
                f"border: 1px solid {_hex_to_rgba(gcol, 0.45)}; color: {gcol}; "
                "font-size: 11.5px; font-weight: 700; padding: 2px 8px; border-radius: 6px; }"
                f"QPushButton:hover {{ background-color: {_hex_to_rgba(gcol, 0.25)}; }}"
            )
            subj = tab.subject or "Generale"
            title = tab.title or "Nota"
            self._current_subject = subj
            self.root_btn.setText(gname)
            self.sep_1.setVisible(True)
            self.subj_btn.setText(subj)
            self.subj_btn.setVisible(True)
            self.sep_2.setVisible(True)
            self._set_path_text(title)

            self.btn_publish_local.setVisible(False)
            self.btn_copy_local.setVisible(False)
            self.lock_pill.setVisible(True)
            self.status_switch_btn.setVisible(True)

            is_maint = (tab.note_status == NOTE_STATUS_MAINTENANCE)
            if is_maint:
                self._style_status_switch("#F59E0B", "In manutenzione")
            else:
                self._style_status_switch("#10B981", "Pubblicata")

            locked_other = bool((tab.group_note_item or {}).get("locked_by_other"))
            lock_auth = (tab.group_note_item or {}).get("lock_author") or (tab.lock_info or {}).get("author") or ""
            if is_maint:
                col = resolve_icon_color(self._theme_key, "warning")
                self.lock_pill.setText("In manutenzione")
                self.lock_pill.setStyleSheet(
                    f"color: {col}; font-size: 11px; font-weight: 600; background: transparent; padding: 2px 6px;"
                )
                self.btn_acquire_lock.setVisible(True)
                self.btn_acquire_lock.setEnabled(False)
                self.btn_acquire_lock.setToolTip("Nota in manutenzione: rimuovi lo stato manutenzione per modificare")
                self.btn_publish_group.setVisible(False)
            elif tab.is_locked_by_me:
                col = resolve_icon_color(self._theme_key, "success")
                self.lock_pill.setText("Modifica attiva (Lock tuo)")
                self.lock_pill.setStyleSheet(
                    f"color: {col}; font-size: 11px; font-weight: 600; background: transparent; padding: 2px 6px;"
                )
                self.btn_acquire_lock.setVisible(False)
                self.btn_publish_group.setVisible(True)
                self.btn_publish_group.setEnabled(True)
            elif locked_other:
                col = resolve_icon_color(self._theme_key, "warning")
                self.lock_pill.setText(f"Bloccato da {lock_auth}")
                self.lock_pill.setStyleSheet(
                    f"color: {col}; font-size: 11px; font-weight: 600; background: transparent; padding: 2px 6px;"
                )
                self.btn_acquire_lock.setVisible(True)
                self.btn_acquire_lock.setEnabled(False)
                self.btn_acquire_lock.setToolTip(f"In modifica da {lock_auth}")
                self.btn_publish_group.setVisible(False)
            else:
                col = resolve_icon_color(self._theme_key, "muted")
                self.lock_pill.setText("Sola lettura")
                self.lock_pill.setStyleSheet(
                    f"color: {col}; font-size: 11px; background: transparent; padding: 2px 6px;"
                )
                self.btn_acquire_lock.setVisible(True)
                self.btn_acquire_lock.setEnabled(True)
                self.btn_acquire_lock.setToolTip("Acquisisci il lock distribuito (.lock) per modificare questa nota")
                self.btn_publish_group.setVisible(False)
            return

        # Local note
        if default_root_qss:
            self.root_btn.setStyleSheet(default_root_qss)
        subj = tab.subject or "Generale"
        title = tab.title or "Nuova nota"
        self._current_subject = subj
        self.root_btn.setText("Cestino" if tab.is_trashed else "Il mio Quaderno")
        self.sep_1.setVisible(True)
        self.subj_btn.setText(subj)
        self.subj_btn.setVisible(True)
        self.sep_2.setVisible(True)
        self._set_path_text(title)
        self.lock_pill.setVisible(False)
        self.btn_acquire_lock.setVisible(False)
        self.btn_publish_group.setVisible(False)
        self.btn_copy_local.setVisible(False)
        self.btn_publish_local.setVisible(False)
        if tab.is_trashed:
            self.status_switch_btn.setVisible(False)
        else:
            self.status_switch_btn.setVisible(True)
            self._style_status_switch("#94A3B8", "Privata")


class GroupBoardWidget(QWidget):
    """Bacheca & Stato Sbobine del gruppo: riepilogo lezioni, colore, membri, permessi e file .lock attivi."""

    openGroupNoteRequested = pyqtSignal(dict)
    refreshRequested = pyqtSignal()
    changeGroupColorRequested = pyqtSignal(int, str)
    changeMemberRoleRequested = pyqtSignal(int, str, str)
    updateGroupPermissionsRequested = pyqtSignal(int, dict)
    deleteGroupNoteRequested = pyqtSignal(int, dict)

    def __init__(self, theme_key: str = "obsidian", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._theme_key = theme_key
        self._palette: Dict[str, str] = {}
        self._current_group_id: Optional[int] = None
        self._current_permissions: Dict[str, bool] = {}
        self._perm_checks: Dict[str, QCheckBox] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 6, 0, 0)
        root.setSpacing(10)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        self.color_dot_lbl = QLabel()
        self.color_dot_lbl.setFixedSize(14, 14)
        hdr_row.addWidget(self.color_dot_lbl)

        self.title_lbl = QLabel("Bacheca & Stato Sbobine")
        self.title_lbl.setObjectName("CardTitle")
        hdr_row.addWidget(self.title_lbl, 1)

        self.role_badge_lbl = QLabel("")
        self.role_badge_lbl.setVisible(False)
        hdr_row.addWidget(self.role_badge_lbl)

        self.refresh_btn = QPushButton(" Aggiorna")
        self.refresh_btn.setObjectName("NKToolbarPill")
        self.refresh_btn.setFixedHeight(28)
        self.refresh_btn.setIcon(get_icon("refresh", theme_key=theme_key, role="text", size=14))
        self.refresh_btn.clicked.connect(self.refreshRequested.emit)
        hdr_row.addWidget(self.refresh_btn)
        root.addLayout(hdr_row)

        self.meta_lbl = QLabel("")
        self.meta_lbl.setObjectName("Muted")
        self.meta_lbl.setWordWrap(True)
        root.addWidget(self.meta_lbl)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_inner = QWidget()
        self.scroll_vbox = QVBoxLayout(self.scroll_inner)
        self.scroll_vbox.setContentsMargins(0, 0, 4, 8)
        self.scroll_vbox.setSpacing(8)
        self.scroll.setWidget(self.scroll_inner)
        root.addWidget(self.scroll, 1)

    def set_theme(self, theme_key: str, palette: Dict[str, str]):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        self.refresh_btn.setIcon(get_icon("refresh", theme_key=theme_key, role="text", size=14))

    def _on_perm_toggled(self):
        if self._current_group_id is None:
            return
        updated = {k: bool(cb.isChecked()) for k, cb in self._perm_checks.items()}
        self._current_permissions = dict(updated)
        self.updateGroupPermissionsRequested.emit(int(self._current_group_id), updated)

    def populate(self, board_data: Dict[str, Any]):
        self._perm_checks.clear()
        while self.scroll_vbox.count():
            it = self.scroll_vbox.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        gid = board_data.get("group_id")
        self._current_group_id = int(gid) if gid is not None else None
        gname = board_data.get("group_name") or "Gruppo"
        gcol = normalize_hex_color(board_data.get("color"), DEFAULT_GROUP_COLOR)
        is_admin = bool(board_data.get("is_admin"))
        cur_role = normalize_role(board_data.get("current_user_role") or ("admin" if is_admin else "user"))
        mode_lbl = "Cartella Locale" if board_data.get("mode") == "local" else "Google Drive"
        src = board_data.get("source") or ""
        notes = board_data.get("notes") or []
        locks = board_data.get("active_locks") or []
        members = board_data.get("members") or []
        members_detailed = board_data.get("members_detailed") or []
        perms = dict(board_data.get("permissions") or {})
        self._current_permissions = perms

        self.color_dot_lbl.setStyleSheet(
            f"background-color: {gcol}; border-radius: 7px; border: 1px solid rgba(255,255,255,0.28);"
        )
        self.title_lbl.setText(f"{gname} — Bacheca & Stato Sbobine")
        self.role_badge_lbl.setText("Amministratore" if is_admin else "Utente")
        self.role_badge_lbl.setStyleSheet(
            f"background-color: {_hex_to_rgba(gcol, 0.18)}; color: {gcol}; "
            f"border: 1px solid {_hex_to_rgba(gcol, 0.45)}; border-radius: 10px; "
            "padding: 2px 8px; font-size: 11px; font-weight: 700;"
        )
        self.role_badge_lbl.setVisible(True)

        members_txt = ", ".join(members) if members else "Membri collaborativi"
        self.meta_lbl.setText(
            f"Sorgente: {mode_lbl} ({src})  ·  Note: {len(notes)}  ·  Lock attivi: {len(locks)}  ·  Autori: {members_txt}"
        )

        p = self._palette
        card_bg = p.get("card_bg") or "rgba(148,163,184,0.08)"
        card_bd = p.get("card_border") or p.get("border") or "#334155"
        title_col = p.get("title") or "#F8FAFC"
        sub_col = p.get("subtitle") or "#94A3B8"

        # Sezione Colore Gruppo
        color_card = QFrame()
        color_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        color_card.setStyleSheet(
            f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
        )
        col_lay = QHBoxLayout(color_card)
        col_lay.setContentsMargins(10, 8, 10, 8)
        col_lay.setSpacing(6)
        col_lbl = QLabel("Colore gruppo:")
        col_lbl.setStyleSheet(f"color: {title_col}; font-size: 12px; font-weight: 600; background: transparent; border: none;")
        col_lay.addWidget(col_lbl)
        for c_hex in GROUP_COLOR_PALETTE:
            sw = QPushButton()
            sw.setFixedSize(20, 20)
            is_sel = (normalize_hex_color(c_hex) == gcol)
            bd_css = f"2px solid {title_col}" if is_sel else "1px solid rgba(255,255,255,0.25)"
            sw.setStyleSheet(
                f"QPushButton {{ background-color: {c_hex}; border: {bd_css}; border-radius: 10px; "
                "min-width: 20px; max-width: 20px; min-height: 20px; max-height: 20px; padding: 0px; }"
            )
            sw.setEnabled(bool(is_admin and self._current_group_id is not None))
            if is_admin and self._current_group_id is not None:
                sw.setCursor(Qt.CursorShape.PointingHandCursor)
                sw.setToolTip(f"Imposta colore gruppo {c_hex}")
                target_gid = int(self._current_group_id)
                sw.clicked.connect(lambda _chk=False, g_id=target_gid, col=c_hex: self.changeGroupColorRequested.emit(g_id, col))
            else:
                sw.setToolTip("Solo un Amministratore può cambiare il colore del gruppo")
            col_lay.addWidget(sw)
        col_lay.addStretch(1)
        if not is_admin:
            ro_col = QLabel("Solo Admin")
            ro_col.setStyleSheet(f"color: {sub_col}; font-size: 11px; background: transparent; border: none;")
            col_lay.addWidget(ro_col)
        self.scroll_vbox.addWidget(color_card)

        # Sezione Membri & Gerarchia
        sec_members = QLabel("Membri & Gerarchia")
        sec_members.setObjectName("NavSectionHeader")
        self.scroll_vbox.addWidget(sec_members)

        if not members_detailed:
            mcard = QFrame()
            mcard.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            mcard.setStyleSheet(
                f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
            )
            ml = QHBoxLayout(mcard)
            ml.setContentsMargins(10, 7, 10, 7)
            ml.setSpacing(8)
            av = QLabel("TU")
            av.setFixedSize(26, 26)
            av.setAlignment(Qt.AlignmentFlag.AlignCenter)
            av.setStyleSheet(
                f"background-color: {gcol}; color: #FFFFFF; border-radius: 13px; "
                "font-size: 10px; font-weight: 700; border: none;"
            )
            ml.addWidget(av)
            mlbl = QLabel("Tu · Sessione corrente (Locale)")
            mlbl.setWordWrap(True)
            mlbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            mlbl.setStyleSheet("background: transparent; border: none;")
            ml.addWidget(mlbl, 1)
            r_pill = QLabel("Amministratore" if is_admin else "Utente")
            r_col = gcol if is_admin else sub_col
            r_pill.setStyleSheet(
                f"background-color: {_hex_to_rgba(r_col, 0.16)}; color: {r_col}; "
                f"border: 1px solid {_hex_to_rgba(r_col, 0.4)}; border-radius: 10px; "
                "padding: 2px 8px; font-size: 11px; font-weight: 600;"
            )
            ml.addWidget(r_pill)
            self.scroll_vbox.addWidget(mcard)
        else:
            for m in members_detailed:
                if not isinstance(m, dict):
                    continue
                m_name = (m.get("name") or m.get("email") or "Membro").strip()
                m_email = (m.get("email") or "").strip()
                m_role = normalize_role(m.get("role"))
                m_is_admin = (m_role == "admin")

                mcard = QFrame()
                mcard.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                mcard.setStyleSheet(
                    f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
                )
                ml = QHBoxLayout(mcard)
                ml.setContentsMargins(10, 7, 10, 7)
                ml.setSpacing(8)

                av = QLabel(_group_initials(m_name))
                av.setFixedSize(26, 26)
                av.setAlignment(Qt.AlignmentFlag.AlignCenter)
                av.setStyleSheet(
                    f"background-color: {gcol}; color: #FFFFFF; border-radius: 13px; "
                    "font-size: 10px; font-weight: 700; border: none;"
                )
                ml.addWidget(av)

                text_info = m_name if not m_email or m_email.lower() == m_name.lower() else f"{m_name} ({m_email})"
                mlbl = QLabel(text_info)
                mlbl.setWordWrap(True)
                mlbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                mlbl.setStyleSheet("background: transparent; border: none;")
                ml.addWidget(mlbl, 1)

                r_pill = QLabel("Amministratore" if m_is_admin else "Utente")
                r_col = gcol if m_is_admin else sub_col
                r_pill.setStyleSheet(
                    f"background-color: {_hex_to_rgba(r_col, 0.16)}; color: {r_col}; "
                    f"border: 1px solid {_hex_to_rgba(r_col, 0.4)}; border-radius: 10px; "
                    "padding: 2px 8px; font-size: 11px; font-weight: 600;"
                )
                ml.addWidget(r_pill)

                if is_admin and self._current_group_id is not None:
                    next_role = "user" if m_is_admin else "admin"
                    btn_txt = "Rendi Utente" if m_is_admin else "Promuovi Admin"
                    role_btn = QPushButton(btn_txt)
                    role_btn.setObjectName("NKToolbarPill")
                    role_btn.setFixedHeight(26)
                    role_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    target_id = m_email or m_name
                    target_gid = int(self._current_group_id)
                    role_btn.clicked.connect(
                        lambda _chk=False, g_id=target_gid, mid=target_id, nr=next_role: self.changeMemberRoleRequested.emit(g_id, mid, nr)
                    )
                    ml.addWidget(role_btn)

                self.scroll_vbox.addWidget(mcard)

        # Sezione Permessi Gruppo
        sec_perms = QLabel("Permessi Gruppo")
        sec_perms.setObjectName("NavSectionHeader")
        self.scroll_vbox.addWidget(sec_perms)

        perm_card = QFrame()
        perm_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        perm_card.setStyleSheet(
            f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
        )
        pl = QVBoxLayout(perm_card)
        pl.setContentsMargins(10, 8, 10, 8)
        pl.setSpacing(6)
        perm_labels = [
            ("users_can_delete_own", "Gli Utenti possono eliminare le proprie note"),
            ("users_can_delete_any", "Gli Utenti possono eliminare qualsiasi nota del gruppo"),
            ("users_can_set_maintenance", "Gli Utenti possono mettere una nota in manutenzione"),
            ("users_can_manage_bots", "Gli Utenti possono configurare i bot AI del gruppo"),
        ]
        for pkey, plabel in perm_labels:
            cb = QCheckBox(plabel)
            cb.setChecked(bool(perms.get(pkey, False)))
            cb.setEnabled(bool(is_admin and self._current_group_id is not None))
            cb.setStyleSheet("background: transparent;")
            if is_admin and self._current_group_id is not None:
                cb.toggled.connect(lambda _chk=False: self._on_perm_toggled())
            self._perm_checks[pkey] = cb
            pl.addWidget(cb)
        if not is_admin:
            note_ro = QLabel("Solo gli Amministratori possono modificare i permessi del gruppo.")
            note_ro.setObjectName("Muted")
            note_ro.setWordWrap(True)
            note_ro.setStyleSheet(f"color: {sub_col}; font-size: 11px; background: transparent; border: none;")
            pl.addWidget(note_ro)
        self.scroll_vbox.addWidget(perm_card)

        if locks:
            sec_lock = QLabel("File attualmente in modifica (.lock attivi)")
            sec_lock.setObjectName("NavSectionHeader")
            self.scroll_vbox.addWidget(sec_lock)
            for lk in locks:
                card = QFrame()
                card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                card.setStyleSheet(
                    f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
                )
                cl = QHBoxLayout(card)
                cl.setContentsMargins(10, 8, 10, 8)
                cl.setSpacing(8)
                ic = QLabel()
                ic.setPixmap(get_icon("lock", theme_key=self._theme_key, role="warning", size=16).pixmap(QSize(16, 16)))
                cl.addWidget(ic)
                info = QLabel(f"[{lk.get('subject')}] {lk.get('title')} — Bloccato da {lk.get('lock_author') or 'Studente'}")
                info.setWordWrap(True)
                info.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                cl.addWidget(info, 1)
                self.scroll_vbox.addWidget(card)

        sec_notes = QLabel("Lezioni & Sbobine del Gruppo")
        sec_notes.setObjectName("NavSectionHeader")
        self.scroll_vbox.addWidget(sec_notes)

        if not notes:
            if board_data.get("is_loading"):
                sk = SkeletonFeedPlaceholder(
                    count=3,
                    variant="row",
                    message="Sincronizzazione bacheca e note del gruppo...",
                    is_dark=_is_dark_theme(self._theme_key),
                    accent_hex=gcol,
                )
                sk.set_theme(_is_dark_theme(self._theme_key), gcol, sub_col)
                self.scroll_vbox.addWidget(sk)
            else:
                empty = QLabel(
                    "Nessuna nota ancora pubblicata in questo gruppo. Seleziona una nota locale e clicca 'Pubblica in un Gruppo...'."
                )
                empty.setObjectName("Muted")
                empty.setWordWrap(True)
                self.scroll_vbox.addWidget(empty)
        else:
            for item in notes:
                card = QFrame()
                card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                card.setStyleSheet(
                    f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_bd}; border-radius: 8px; }}"
                )
                cl = QHBoxLayout(card)
                cl.setContentsMargins(10, 8, 10, 8)
                cl.setSpacing(8)

                is_locked = bool(item.get("lock_info"))
                ic_name = "lock" if is_locked else "file"
                ic_role = "warning" if item.get("locked_by_other") else ("success" if item.get("locked_by_me") else "subtitle")
                ic_lbl = QLabel()
                ic_lbl.setPixmap(get_icon(ic_name, theme_key=self._theme_key, role=ic_role, size=16).pixmap(QSize(16, 16)))
                cl.addWidget(ic_lbl)

                status_txt = ""
                if item.get("locked_by_other"):
                    status_txt = f" · Bloccato da {item.get('lock_author')}"
                elif item.get("locked_by_me"):
                    status_txt = " · In modifica (tu)"

                pub_name = (item.get("created_by_name") or item.get("last_edited_by_name") or "").strip()
                edit_name = (item.get("last_edited_by_name") or "").strip()
                raw_ts = (item.get("last_edited_at_utc") or item.get("modified_at") or "").strip()
                mod_txt = raw_ts[:16].replace("T", " ") if raw_ts else ""
                date_short = ""
                if len(raw_ts) >= 10:
                    try:
                        from datetime import datetime as _dt
                        _d = _dt.strptime(raw_ts[:10], "%Y-%m-%d")
                        _months = ["Gen", "Feb", "Mar", "Apr", "Mag", "Giu", "Lug", "Ago", "Set", "Ott", "Nov", "Dic"]
                        date_short = f"{_d.day} {_months[_d.month - 1]}"
                    except Exception:
                        date_short = raw_ts[:10]

                if pub_name:
                    initials = "".join(w[0].upper() for w in pub_name.split()[:2]) or "U"
                    av_badge = QLabel(initials)
                    av_badge.setFixedSize(26, 26)
                    av_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    av_badge.setStyleSheet(
                        f"background-color: {gcol}; color: #FFFFFF; border-radius: 13px; "
                        "font-size: 10px; font-weight: 700; border: none;"
                    )
                    cl.addWidget(av_badge)

                author_line = f"Pubblicata da {pub_name}" if pub_name else ""
                if date_short and author_line:
                    author_line += f" • {date_short}"
                elif mod_txt and not author_line:
                    author_line = mod_txt
                if edit_name and pub_name and edit_name != pub_name:
                    author_line += f" · Modificata da {edit_name}"

                lbl = QLabel(f"[{item.get('subject')}] {item.get('title')}{status_txt}\n{author_line}")
                lbl.setWordWrap(True)
                lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                cl.addWidget(lbl, 1)

                if item.get("status") == NOTE_STATUS_MAINTENANCE:
                    maint_pill = QLabel("In manutenzione")
                    maint_pill.setStyleSheet(
                        "background-color: rgba(245, 158, 11, 0.16); color: #F59E0B; "
                        "border: 1px solid rgba(245, 158, 11, 0.42); border-radius: 10px; "
                        "padding: 2px 8px; font-size: 11px; font-weight: 600;"
                    )
                    cl.addWidget(maint_pill)

                open_btn = QPushButton("Apri")
                open_btn.setObjectName("NKToolbarPill")
                open_btn.setFixedHeight(26)
                open_btn.clicked.connect(lambda _chk=False, it=item: self.openGroupNoteRequested.emit(it))
                cl.addWidget(open_btn)

                if (item.get("can_delete") or is_admin) and self._current_group_id is not None:
                    del_btn = QPushButton()
                    del_btn.setObjectName("NKToolbarIconBtn")
                    del_btn.setFixedSize(26, 26)
                    del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    del_btn.setIcon(get_icon("trash", theme_key=self._theme_key, role="danger", size=13))
                    del_btn.setToolTip("Elimina nota dal gruppo")
                    target_gid = int(self._current_group_id)
                    del_btn.clicked.connect(
                        lambda _chk=False, g_id=target_gid, it=dict(item): self.deleteGroupNoteRequested.emit(g_id, it)
                    )
                    cl.addWidget(del_btn)
                self.scroll_vbox.addWidget(card)

        self.scroll_vbox.addStretch(1)


class _AutoTitleWorker(QThread):
    """Worker asincrono non bloccante per generare il titolo della nota dal contenuto."""

    titleReady = pyqtSignal(str, str)  # (tab_id, generated_title)

    def __init__(self, tab_id: str, content_md: str, folder_name: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._tab_id = tab_id
        self._content_md = content_md
        self._folder_name = folder_name

    def run(self):
        try:
            from core.ai_pipeline import LLMRefiner
            title = LLMRefiner.generate_note_title(self._content_md, folder_name=self._folder_name)
            if title:
                self.titleReady.emit(self._tab_id, title)
        except Exception:
            pass


class EditorPane(QWidget):
    """Pannello Editor autonomo (Left / Right) con TabBar Win11, Breadcrumb, Editor e Bacheca."""

    activated = pyqtSignal(object)          # self
    activeTabChanged = pyqtSignal(object)   # TabContext | None
    lastTabClosed = pyqtSignal(object)      # self
    localNoteSaved = pyqtSignal(int, str, bool)  # note_id, title, was_new
    studioViewChanged = pyqtSignal(bool)
    rsvpRequested = pyqtSignal(int, bool)
    summarizeRequested = pyqtSignal()
    flashcardsRequested = pyqtSignal()
    sendSelectionToSplitRequested = pyqtSignal(str)
    askWhisSelectionRequested = pyqtSignal(str)
    acquireLockRequested = pyqtSignal(object)
    publishGroupRequested = pyqtSignal(object)
    copyToLocalRequested = pyqtSignal(object)
    publishLocalToGroupRequested = pyqtSignal(object)
    openGroupNoteFromBoardRequested = pyqtSignal(object, dict)
    refreshBoardRequested = pyqtSignal(object)
    splitTabRequested = pyqtSignal(object, int)
    tabDroppedFromPane = pyqtSignal(str, int, object, object)  # source_pane_id, tab_idx, target_pane, drop_pos
    nodeDroppedFromTree = pyqtSignal(object, object)  # node_data, target_pane
    wikilinkOpenRequested = pyqtSignal(str)  # titolo nota da [[wikilink]]
    noteIdOpenRequested = pyqtSignal(int)    # apertura nota da pannello Backlinks
    restoreTrashedNoteRequested = pyqtSignal(int)
    permanentDeleteTrashedNoteRequested = pyqtSignal(int)
    changeGroupColorRequested = pyqtSignal(object, int, str)
    changeMemberRoleRequested = pyqtSignal(object, int, str, str)
    updateGroupPermissionsRequested = pyqtSignal(object, int, dict)
    noteStatusChangeRequested = pyqtSignal(object, str)
    publishLocalToSpecificGroupRequested = pyqtSignal(object, int)
    deleteNoteFromSwitchRequested = pyqtSignal(object)
    deleteGroupNoteFromBoardRequested = pyqtSignal(object, int, dict)
    channelRefreshRequested = pyqtSignal(object)                          # pane
    channelCreatePostRequested = pyqtSignal(object, str, str, str)        # pane, title, body, tag
    channelEditPostRequested = pyqtSignal(object, str, str, str, str)     # pane, post_id, title, body, tag
    channelAddCommentRequested = pyqtSignal(object, str, str)             # pane, post_id, body
    channelTogglePinPostRequested = pyqtSignal(object, str)               # pane, post_id
    channelDeletePostRequested = pyqtSignal(object, str)                  # pane, post_id
    channelAddScheduleRequested = pyqtSignal(object, dict)                # pane, payload
    channelDeleteScheduleRequested = pyqtSignal(object, str)              # pane, item_id
    channelImportScheduleToFlowTimeRequested = pyqtSignal(object, list)   # pane, items_list
    channelAddResourceRequested = pyqtSignal(object, dict)                # pane, payload
    channelDeleteResourceRequested = pyqtSignal(object, str)              # pane, item_id
    channelAskWhisRequested = pyqtSignal(object, dict)                    # pane, resource_dict

    def __init__(
        self,
        pane_id: str,
        theme_key: str = "obsidian",
        is_dark: bool = True,
        reading_mode: bool = False,
        palette: Optional[Dict[str, str]] = None,
        autosave_thread_cls: Any = None,
        audio_sync_loader: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.pane_id = pane_id
        self._theme_key = theme_key
        self._is_dark = is_dark
        self._reading_mode = reading_mode
        self._palette = dict(palette or {})
        self._autosave_thread_cls = autosave_thread_cls
        self._audio_sync_loader = audio_sync_loader

        self.tabs: List[TabContext] = []
        self.current_tab_index: int = -1
        self._loading_note: bool = False
        self._dirty_for_snapshot: bool = False
        self._last_snapshot_ts: float = 0.0
        self._is_active_pane: bool = (pane_id == "left")
        self._split_mode: bool = False
        self._full_width_mode: bool = True
        self._autosave_thread = None
        self._recording_tab_id: Optional[str] = None
        self._recording_note_id: Optional[int] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Indicatore superiore discreto (visibile solo in Split-View o per note di FlowGroup)
        self.active_indicator = QFrame()
        self.active_indicator.setFixedHeight(2)
        root.addWidget(self.active_indicator)

        self.setAcceptDrops(True)

        # Barra delle schede stile Windows 11 Explorer
        self.tab_bar_widget = Win11TabBar(theme_key=theme_key, is_dark=is_dark, pane_id=pane_id, parent=self)
        self.tab_bar_widget.tabSelected.connect(self.switch_to_tab)
        self.tab_bar_widget.tabCloseRequested.connect(self.close_tab)
        self.tab_bar_widget.tabMoved.connect(self._on_tab_moved)
        self.tab_bar_widget.newTabRequested.connect(self._on_new_tab_button_clicked)
        self.tab_bar_widget.splitTabRequested.connect(lambda idx: self.splitTabRequested.emit(self, idx))
        self.tab_bar_widget.duplicateTabRequested.connect(self.duplicate_tab)
        self.tab_bar_widget.closeOtherTabsRequested.connect(self.close_other_tabs)
        self.tab_bar_widget.closeAllTabsRequested.connect(self.close_all_tabs)
        self.tab_bar_widget.nodeDroppedFromTree.connect(lambda data: self.nodeDroppedFromTree.emit(data, self))
        root.addWidget(self.tab_bar_widget)

        # Breadcrumb & Azioni Contestuali
        self.breadcrumb = BreadcrumbBar(theme_key=theme_key, is_dark=is_dark, parent=self)
        self.breadcrumb.acquireLockRequested.connect(lambda: self.acquireLockRequested.emit(self))
        self.breadcrumb.publishGroupRequested.connect(lambda: self.publishGroupRequested.emit(self))
        self.breadcrumb.copyToLocalRequested.connect(lambda: self.copyToLocalRequested.emit(self))
        self.breadcrumb.publishLocalToGroupRequested.connect(lambda: self.publishLocalToGroupRequested.emit(self))
        self.breadcrumb.publishLocalToSpecificGroupRequested.connect(
            lambda gid: self.publishLocalToSpecificGroupRequested.emit(self, gid)
        )
        self.breadcrumb.noteStatusChangeRequested.connect(
            lambda st: self.noteStatusChangeRequested.emit(self, st)
        )
        self.breadcrumb.deleteNoteFromSwitchRequested.connect(
            lambda: self.deleteNoteFromSwitchRequested.emit(self)
        )
        root.addWidget(self.breadcrumb)

        # Stack: Editor (0) vs Bacheca Gruppo (1)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # Pagina 0: Editor (margini laterali gestiti dinamicamente per centrare la colonna di lettura)
        self.editor_page = QWidget()
        self.editor_page.setObjectName("NKEditorSurface")
        self.editor_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        ed_lay = QVBoxLayout(self.editor_page)
        ed_lay.setContentsMargins(0, 0, 0, 0)
        ed_lay.setSpacing(4)

        self._header_container = QWidget(self.editor_page)
        self._header_container.setStyleSheet("background: transparent; border: none;")
        self._header_vbox = QVBoxLayout(self._header_container)
        self._header_vbox.setContentsMargins(24, 4, 24, 0)
        self._header_vbox.setSpacing(3)
        ed_lay.addWidget(self._header_container)

        self.trash_banner = QFrame()
        self.trash_banner.setObjectName("NKTrashBanner")
        self.trash_banner.setStyleSheet(
            "QFrame#NKTrashBanner { background-color: rgba(239, 68, 68, 0.12); "
            "border: 1px solid rgba(239, 68, 68, 0.35); border-radius: 8px; }"
        )
        tb_lay = QHBoxLayout(self.trash_banner)
        tb_lay.setContentsMargins(10, 6, 10, 6)
        tb_lay.setSpacing(8)
        self._trash_banner_lbl = QLabel("Questa nota è nel Cestino (sola lettura)")
        self._trash_banner_lbl.setWordWrap(True)
        self._trash_banner_lbl.setStyleSheet(
            "background: transparent; border: none; color: #FCA5A5; font-size: 12px; font-weight: 600;"
            if is_dark else
            "background: transparent; border: none; color: #B91C1C; font-size: 12px; font-weight: 600;"
        )
        tb_lay.addWidget(self._trash_banner_lbl, 1)
        self._trash_restore_btn = QPushButton("Ripristina")
        self._trash_restore_btn.setObjectName("NKToolbarPill")
        self._trash_restore_btn.setFixedHeight(26)
        self._trash_restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._trash_restore_btn.clicked.connect(self._on_trash_restore_clicked)
        tb_lay.addWidget(self._trash_restore_btn)
        self._trash_perm_del_btn = QPushButton("Elimina definitivamente")
        self._trash_perm_del_btn.setObjectName("NKToolbarPill")
        self._trash_perm_del_btn.setFixedHeight(26)
        self._trash_perm_del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._trash_perm_del_btn.clicked.connect(self._on_trash_perm_delete_clicked)
        tb_lay.addWidget(self._trash_perm_del_btn)
        self.trash_banner.hide()
        self._header_vbox.addWidget(self.trash_banner)

        self.maintenance_banner = QFrame()
        self.maintenance_banner.setObjectName("NKMaintenanceBanner")
        self.maintenance_banner.setStyleSheet(
            "QFrame#NKMaintenanceBanner { background-color: rgba(245, 158, 11, 0.14); "
            "border: 1px solid rgba(245, 158, 11, 0.42); border-radius: 8px; }"
        )
        mb_lay = QHBoxLayout(self.maintenance_banner)
        mb_lay.setContentsMargins(10, 6, 10, 6)
        mb_lay.setSpacing(8)
        self._maint_banner_lbl = QLabel("Questa nota è in stato di manutenzione (sola lettura)")
        self._maint_banner_lbl.setWordWrap(True)
        self._maint_banner_lbl.setStyleSheet(
            "background: transparent; border: none; color: #FCD34D; font-size: 12px; font-weight: 600;"
            if is_dark else
            "background: transparent; border: none; color: #B45309; font-size: 12px; font-weight: 600;"
        )
        mb_lay.addWidget(self._maint_banner_lbl, 1)
        self._maint_restore_btn = QPushButton("Ripristina a Pubblicata")
        self._maint_restore_btn.setObjectName("NKToolbarPill")
        self._maint_restore_btn.setFixedHeight(26)
        self._maint_restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._maint_restore_btn.clicked.connect(
            lambda: self.noteStatusChangeRequested.emit(self, NOTE_STATUS_PUBLISHED)
        )
        mb_lay.addWidget(self._maint_restore_btn)
        self.maintenance_banner.hide()
        self._header_vbox.addWidget(self.maintenance_banner)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(6)

        self.editor_rec_dot = QLabel("●")
        self.editor_rec_dot.setObjectName("NKEditorRecDot")
        self.editor_rec_dot.setFixedSize(14, 14)
        self.editor_rec_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.editor_rec_dot.setStyleSheet(
            "color: #EF4444; font-size: 12px; font-weight: 700; background: transparent; border: none;"
        )
        self.editor_rec_dot.setToolTip("Registrazione live in corso su questa nota")
        self.editor_rec_dot.hide()
        title_row.addWidget(self.editor_rec_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.editor_title = DictationGhostLineEdit(dark_mode=is_dark)
        self.editor_title.setObjectName("NKEditorTitle")
        self.editor_title.setPlaceholderText("Titolo della nota...")
        self.editor_title.setMinimumHeight(34)
        title_row.addWidget(self.editor_title, 1)

        self.autosave_badge = QLabel("✓ Salvato")
        self.autosave_badge.setObjectName("NKAutoSaveBadge")
        self.autosave_badge.setStyleSheet(
            "background: transparent; border: none; color: #64748B; font-size: 11px; font-weight: 400;"
        )
        title_row.addWidget(self.autosave_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_auto_title = QPushButton("")
        self.btn_auto_title.setObjectName("NKToolbarIconBtn")
        self.btn_auto_title.setFixedSize(26, 26)
        self.btn_auto_title.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auto_title.setIcon(get_icon("magic", theme_key=theme_key, role="accent", size=14))
        self.btn_auto_title.setToolTip("Genera titolo automatico in base al contenuto della nota")
        self.btn_auto_title.clicked.connect(lambda: self.trigger_auto_title(manual=True))
        title_row.addWidget(self.btn_auto_title, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_note_meta = QPushButton("")
        self.btn_note_meta.setObjectName("NKToolbarIconBtn")
        self.btn_note_meta.setCheckable(True)
        self.btn_note_meta.setChecked(False)
        self.btn_note_meta.setFixedSize(26, 26)
        self.btn_note_meta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_note_meta.setIcon(get_icon("sliders", theme_key=theme_key, role="subtitle", size=13))
        self.btn_note_meta.setToolTip("Mostra o nascondi dettagli nota (Cartella, Argomento, Tipo, Profilo)")
        title_row.addWidget(self.btn_note_meta, 0, Qt.AlignmentFlag.AlignVCenter)
        self._header_vbox.addLayout(title_row)

        self.editor_author_lbl = QLabel("")
        self.editor_author_lbl.setObjectName("NKEditorAuthorMeta")
        self.editor_author_lbl.setStyleSheet(
            "background: transparent; border: none; color: #94A3B8; font-size: 11.5px; padding: 0 2px;"
        )
        self.editor_author_lbl.setWordWrap(True)
        self.editor_author_lbl.setVisible(False)
        self._header_vbox.addWidget(self.editor_author_lbl)

        self._meta_bar = QWidget(self._header_container)
        self._meta_bar.setStyleSheet("background: transparent; border: none;")
        meta_grid = QHBoxLayout(self._meta_bar)
        meta_grid.setContentsMargins(0, 0, 0, 2)
        meta_grid.setSpacing(4)

        self.editor_subject = QLineEdit()
        self.editor_subject.setObjectName("NKEditorPill")
        self.editor_subject.setPlaceholderText("Nessuna cartella")
        self.editor_subject.setFixedHeight(24)
        self.editor_subject.setMinimumWidth(48)
        self.editor_subject.setMaximumWidth(150)
        self.editor_subject.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        meta_grid.addWidget(self.editor_subject)

        self._meta_sep1 = QLabel("›")
        self._meta_sep1.setStyleSheet("color: #64748B; font-size: 12px; background: transparent;")
        meta_grid.addWidget(self._meta_sep1)

        self.editor_topic = QLineEdit()
        self.editor_topic.setObjectName("NKEditorPill")
        self.editor_topic.setPlaceholderText("Argomento")
        self.editor_topic.setFixedHeight(24)
        self.editor_topic.setMinimumWidth(48)
        self.editor_topic.setMaximumWidth(150)
        self.editor_topic.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        meta_grid.addWidget(self.editor_topic)

        sep2 = QLabel("·")
        sep2.setStyleSheet("color: #64748B; font-size: 13px; font-weight: bold; background: transparent;")
        meta_grid.addWidget(sep2)

        self.editor_type = QComboBox()
        self.editor_type.setObjectName("NKEditorPillCombo")
        self.editor_type.addItems(["appunto", "sbobina", "slide"])
        self.editor_type.setFixedHeight(24)
        self.editor_type.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        meta_grid.addWidget(self.editor_type)

        sep3 = QLabel("·")
        sep3.setStyleSheet("color: #64748B; font-size: 13px; font-weight: bold; background: transparent;")
        meta_grid.addWidget(sep3)

        self.editor_profile = QComboBox()
        self.editor_profile.setObjectName("NKEditorPillCombo")
        self.editor_profile.addItems(["Alessandro", "Giada"])
        self.editor_profile.setFixedHeight(24)
        self.editor_profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        meta_grid.addWidget(self.editor_profile)

        meta_grid.addStretch(1)
        self._meta_bar.hide()
        self.btn_note_meta.toggled.connect(self._meta_bar.setVisible)
        self._header_vbox.addWidget(self._meta_bar)

        divider = QFrame()
        divider.setObjectName("NKEditorDivider")
        divider.setFixedHeight(1)
        self._header_vbox.addWidget(divider)

        self._live_bar_wrap = QWidget(self.editor_page)
        self._live_bar_wrap.setStyleSheet("background: transparent; border: none;")
        self._live_bar_wrap_lay = QHBoxLayout(self._live_bar_wrap)
        self._live_bar_wrap_lay.setContentsMargins(24, 4, 24, 2)
        self._live_bar_wrap_lay.setSpacing(0)
        self.live_record_bar = LiveRecordBar(self._live_bar_wrap)
        self.live_record_bar.hide()
        self._live_bar_wrap_lay.addWidget(self.live_record_bar)
        self._live_bar_wrap.hide()
        ed_lay.addWidget(self._live_bar_wrap)

        self._editor_body_row = QWidget(self.editor_page)
        body_row_lay = QHBoxLayout(self._editor_body_row)
        body_row_lay.setContentsMargins(0, 0, 0, 0)
        body_row_lay.setSpacing(0)

        self.editor_body = ScientificNoteEditor(dark_mode=is_dark, reading_mode=reading_mode)
        self.editor_body.setObjectName("NKEditorBody")
        self.editor_body.setMinimumHeight(220)
        accent = self._palette.get("accent") or self._palette.get("nav_checked_border") or "#6366F1"
        self.editor_body.set_sync_accent_color(accent)

        self._timeline_user_enabled: bool = True
        self.sbobina_timeline = SbobinaTimelineWidget(self.editor_body, self._editor_body_row)
        self.sbobina_timeline.hide()

        body_row_lay.addWidget(self.sbobina_timeline)
        body_row_lay.addWidget(self.editor_body, 1)
        ed_lay.addWidget(self._editor_body_row, 1)

        self._audio_bar_wrap = QWidget(self.editor_page)
        self._audio_bar_wrap.setStyleSheet("background: transparent; border: none;")
        self._audio_bar_wrap_lay = QHBoxLayout(self._audio_bar_wrap)
        self._audio_bar_wrap_lay.setContentsMargins(16, 6, 16, 10)
        self._audio_bar_wrap_lay.setSpacing(0)
        self.audio_bar = AudioSyncBar(self._audio_bar_wrap)
        self.audio_bar.renameSpeakersRequested.connect(self.editor_body.open_rename_speakers_dialog)
        self.live_record_bar.renameSpeakersRequested.connect(self.editor_body.open_rename_speakers_dialog)
        self.audio_bar.hide()
        self.audio_bar.installEventFilter(self)
        self._audio_bar_wrap_lay.addWidget(self.audio_bar)
        self._audio_bar_wrap.hide()
        ed_lay.addWidget(self._audio_bar_wrap)

        # Pannello Backlinks compatto (Note collegate / citazioni [[Wikilink]])
        self.backlinks_bar = QFrame()
        self.backlinks_bar.setObjectName("NKBacklinksBar")
        self.backlinks_bar.setStyleSheet(
            "QFrame#NKBacklinksBar { background-color: rgba(148, 163, 184, 0.06); "
            "border-top: 1px solid rgba(148, 163, 184, 0.16); border-radius: 6px; }"
        )
        bl_lay = QHBoxLayout(self.backlinks_bar)
        bl_lay.setContentsMargins(10, 5, 10, 5)
        bl_lay.setSpacing(6)
        self._backlinks_lbl = QLabel("🔗 Note collegate:")
        self._backlinks_lbl.setStyleSheet("color: #94A3B8; font-size: 11px; font-weight: 600; background: transparent;")
        bl_lay.addWidget(self._backlinks_lbl)
        self._backlinks_pills_lay = QHBoxLayout()
        self._backlinks_pills_lay.setContentsMargins(0, 0, 0, 0)
        self._backlinks_pills_lay.setSpacing(5)
        bl_lay.addLayout(self._backlinks_pills_lay, 1)
        self.backlinks_bar.hide()
        ed_lay.addWidget(self.backlinks_bar)

        self.audio_bar.positionChangedMs.connect(self.editor_body.highlight_audio_position)
        self.audio_bar.positionChangedMs.connect(self.sbobina_timeline.set_playback_position_ms)
        self.audio_bar.durationChangedMs.connect(self.sbobina_timeline.set_duration_ms)
        self.audio_bar.timelineToggled.connect(self._on_sbobina_timeline_toggled)
        self.audio_bar.playbackStateChanged.connect(
            lambda playing: None if playing else self.editor_body.clear_audio_highlight()
        )
        self.editor_body.seekRequested.connect(lambda ms: self.audio_bar.seek_ms(ms, auto_play=True))
        self.editor_body.togglePlayRequested.connect(self.audio_bar.toggle_play_pause)
        self.sbobina_timeline.seekRequested.connect(self._on_sbobina_timeline_seek)
        self.editor_body.studioViewChanged.connect(lambda _s: self._sync_sbobina_timeline_visibility())
        self.editor_body.markdownModified.connect(self._sync_sbobina_timeline_visibility)
        self.editor_body.audioSyncDataChanged.connect(self._sync_sbobina_timeline_visibility)

        self.stack.addWidget(self.editor_page)

        # Pagina 1: Bacheca Gruppo
        self.board_widget = GroupBoardWidget(theme_key=theme_key, parent=self)
        self.board_widget.openGroupNoteRequested.connect(
            lambda item: self.openGroupNoteFromBoardRequested.emit(self, item)
        )
        self.board_widget.refreshRequested.connect(lambda: self.refreshBoardRequested.emit(self))
        self.board_widget.changeGroupColorRequested.connect(
            lambda gid, col: self.changeGroupColorRequested.emit(self, gid, col)
        )
        self.board_widget.changeMemberRoleRequested.connect(
            lambda gid, mid, role: self.changeMemberRoleRequested.emit(self, gid, mid, role)
        )
        self.board_widget.updateGroupPermissionsRequested.connect(
            lambda gid, perms: self.updateGroupPermissionsRequested.emit(self, gid, perms)
        )
        self.board_widget.deleteGroupNoteRequested.connect(
            lambda gid, item: self.deleteGroupNoteFromBoardRequested.emit(self, gid, item)
        )
        self.stack.addWidget(self.board_widget)

        # Pagine 2, 3, 4: Viste Canali Tipizzati (Bacheca Post, Orari & Scadenze, Fonti & Link)
        self.posts_channel_widget = GroupPostsChannelWidget(
            theme_key=theme_key, is_dark=is_dark, palette=self._palette, parent=self
        )
        self.posts_channel_widget.refreshRequested.connect(lambda: self.channelRefreshRequested.emit(self))
        self.posts_channel_widget.createPostRequested.connect(
            lambda title, body, tag: self.channelCreatePostRequested.emit(self, title, body, tag)
        )
        self.posts_channel_widget.editPostRequested.connect(
            lambda pid, title, body, tag: self.channelEditPostRequested.emit(self, pid, title, body, tag)
        )
        self.posts_channel_widget.addCommentRequested.connect(
            lambda pid, body: self.channelAddCommentRequested.emit(self, pid, body)
        )
        self.posts_channel_widget.togglePinPostRequested.connect(
            lambda pid: self.channelTogglePinPostRequested.emit(self, pid)
        )
        self.posts_channel_widget.deletePostRequested.connect(
            lambda pid: self.channelDeletePostRequested.emit(self, pid)
        )
        self.stack.addWidget(self.posts_channel_widget)

        self.schedule_channel_widget = GroupScheduleChannelWidget(
            theme_key=theme_key, is_dark=is_dark, palette=self._palette, parent=self
        )
        self.schedule_channel_widget.refreshRequested.connect(lambda: self.channelRefreshRequested.emit(self))
        self.schedule_channel_widget.addScheduleItemRequested.connect(
            lambda payload: self.channelAddScheduleRequested.emit(self, payload)
        )
        self.schedule_channel_widget.deleteScheduleItemRequested.connect(
            lambda iid: self.channelDeleteScheduleRequested.emit(self, iid)
        )
        self.schedule_channel_widget.importItemToFlowTimeRequested.connect(
            lambda item: self.channelImportScheduleToFlowTimeRequested.emit(self, [item])
        )
        self.schedule_channel_widget.importAllToFlowTimeRequested.connect(
            lambda items: self.channelImportScheduleToFlowTimeRequested.emit(self, items)
        )
        self.stack.addWidget(self.schedule_channel_widget)

        self.resources_channel_widget = GroupResourcesChannelWidget(
            theme_key=theme_key, is_dark=is_dark, palette=self._palette, parent=self
        )
        self.resources_channel_widget.refreshRequested.connect(lambda: self.channelRefreshRequested.emit(self))
        self.resources_channel_widget.addResourceRequested.connect(
            lambda payload: self.channelAddResourceRequested.emit(self, payload)
        )
        self.resources_channel_widget.deleteResourceRequested.connect(
            lambda iid: self.channelDeleteResourceRequested.emit(self, iid)
        )
        self.resources_channel_widget.askWhisAboutResourceRequested.connect(
            lambda item: self.channelAskWhisRequested.emit(self, item)
        )
        self.stack.addWidget(self.resources_channel_widget)

        # Autosave timer + Auto-Title timer (generazione automatica titolo contestuale)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(800)
        self._autosave_timer.timeout.connect(self._perform_autosave)

        self._auto_title_timer = QTimer(self)
        self._auto_title_timer.setSingleShot(True)
        self._auto_title_timer.setInterval(2400)
        self._auto_title_timer.timeout.connect(lambda: self.trigger_auto_title(manual=False))
        self._auto_title_workers: List[_AutoTitleWorker] = []

        self.editor_title.textChanged.connect(self._on_editor_modified)
        self.editor_subject.textChanged.connect(self._on_editor_modified)
        self.editor_topic.textChanged.connect(self._on_editor_modified)
        self.editor_type.currentIndexChanged.connect(self._on_editor_modified)
        self.editor_profile.currentIndexChanged.connect(self._on_editor_modified)
        self.editor_body.markdownModified.connect(self._on_editor_modified)
        self.editor_body.summarizeRequested.connect(self.summarizeRequested.emit)
        self.editor_body.flashcardsRequested.connect(self.flashcardsRequested.emit)
        self.editor_body.studioViewChanged.connect(self.studioViewChanged.emit)
        self.editor_body.rsvpRequested.connect(self.rsvpRequested.emit)
        self.editor_body.sendSelectionToSplitRequested.connect(self.sendSelectionToSplitRequested.emit)
        self.editor_body.askWhisSelectionRequested.connect(self.askWhisSelectionRequested.emit)
        self.editor_body.wikilinkClicked.connect(self.wikilinkOpenRequested.emit)

        for w in (self, self.editor_title, self.editor_body, self.editor_subject, self.editor_topic, self.tab_bar_widget):
            w.installEventFilter(self)

        self.set_theme(theme_key, is_dark, reading_mode, self._palette)
        self.set_active_pane(self._is_active_pane)
        self._sync_reading_column_margins()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.MouseButtonPress):
            self.activated.emit(self)
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-node"):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-node"):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-node"):
            try:
                raw = bytes(event.mimeData().data("application/x-flownotes-node")).decode("utf-8")
                data = json.loads(raw)
                if data:
                    self.nodeDroppedFromTree.emit(tuple(data))
                    event.acceptProposedAction()
                    return
            except Exception:
                pass
        super().dropEvent(event)

    def set_full_width_mode(self, full_width: bool):
        self._full_width_mode = bool(full_width)
        self._sync_reading_column_margins()

    def set_centered_prose_mode(self, centered: bool):
        self.set_full_width_mode(not bool(centered))

    def _sync_reading_column_margins(self):
        target_w = 760 if self._reading_mode else 840
        avail_w = self.width()
        base_pad = 14 if (avail_w > 0 and avail_w < 520) else 24
        if not self._full_width_mode and avail_w > target_w + 64:
            pad_x = max(base_pad, (avail_w - target_w) // 2)
        else:
            pad_x = base_pad
        if hasattr(self, "_header_vbox"):
            self._header_vbox.setContentsMargins(pad_x, 4, pad_x, 0)
        if hasattr(self, "_live_bar_wrap_lay"):
            self._live_bar_wrap_lay.setContentsMargins(pad_x, 4, pad_x, 2)
        if hasattr(self, "_audio_bar_wrap_lay"):
            side_x = max(12, min(24, pad_x))
            self._audio_bar_wrap_lay.setContentsMargins(side_x, 6, side_x, 10)
        if hasattr(self, "editor_body"):
            tl_vis = hasattr(self, "sbobina_timeline") and self.sbobina_timeline.isVisible()
            if tl_vis:
                ed_left = 12 if self._full_width_mode else max(12, pad_x - 74)
            else:
                ed_left = pad_x
            self.editor_body.setViewportMargins(ed_left, 2, pad_x, 14)

    def _on_sbobina_timeline_toggled(self, enabled: bool):
        self._timeline_user_enabled = bool(enabled)
        self._sync_sbobina_timeline_visibility()

    def _sync_sbobina_timeline_visibility(self):
        if not hasattr(self, "sbobina_timeline"):
            return
        self.sbobina_timeline.rebuild_entries()
        has_data = self.sbobina_timeline.has_timeline_data()
        audio_active = hasattr(self, "audio_bar") and self.audio_bar.is_active()
        show_tl = (
            not self.editor_body.is_studio_view
            and self._timeline_user_enabled
            and (audio_active or has_data)
        )
        if self.sbobina_timeline.isVisible() != show_tl:
            self.sbobina_timeline.setVisible(show_tl)
            self._sync_reading_column_margins()

    def _on_sbobina_timeline_seek(self, ms: int):
        if hasattr(self, "audio_bar") and self.audio_bar.is_active():
            self.audio_bar.seek_ms(ms, auto_play=True)
        elif hasattr(self, "sbobina_timeline"):
            self.sbobina_timeline.set_playback_position_ms(ms)
        if hasattr(self, "sbobina_timeline"):
            entries = self.sbobina_timeline.entries()
            if entries:
                best = min(entries, key=lambda e: abs(int(e["start_ms"]) - int(ms)))
                blk = self.editor_body.document().findBlockByNumber(int(best["block_number"]))
                if blk.isValid():
                    cur = self.editor_body.textCursor()
                    cur.setPosition(blk.position())
                    self.editor_body.setTextCursor(cur)
                    self.editor_body.ensureCursorVisible()

    def append_live_segment_to_tab(
        self,
        tab_id: str,
        start_ms: int,
        text: str,
        *,
        continued: bool = False,
        new_paragraph: bool = True,
        speaker: str = "",
    ) -> bool:
        """Accoda un segmento live sulla scheda target (con fusione frasi continue e cambi voce)."""
        clean_t = (text or "").strip()
        if not clean_t:
            return False
        clean_spk = (speaker or "").strip()
        spk_prefix = f"**{clean_spk}:** " if clean_spk else ""

        def _append_to_md(cur_md: str) -> str:
            if (not new_paragraph) and cur_md.strip():
                from ui.scientific_editor import _stitch_live_continuation

                lines = cur_md.rstrip().split("\n")
                strip_dot, adj_next = _stitch_live_continuation(
                    lines[-1], clean_t, forced_continuation=bool(continued)
                )
                if strip_dot:
                    lines[-1] = lines[-1].rstrip()[:-1]
                lines[-1] = f"{lines[-1].rstrip()} {adj_next}".strip()
                return "\n".join(lines)
            tot = max(0, int(start_ms) // 1000)
            hh, mm, ss = tot // 3600, (tot % 3600) // 60, tot % 60
            ts = f"{hh}:{mm:02d}:{ss:02d}" if hh > 0 else f"{mm:02d}:{ss:02d}"
            return f"{cur_md}\n[{ts}] {spk_prefix}{clean_t}".lstrip("\n")

        active = self.active_tab()
        if active is not None and active.tab_id == tab_id:
            if self.editor_body.is_studio_view:
                active.content_markdown = _append_to_md(active.content_markdown or "")
                active.is_dirty = True
                return True
            self.editor_body.append_live_transcript_segment(
                start_ms,
                clean_t,
                continued=continued,
                new_paragraph=new_paragraph,
                speaker=clean_spk,
            )
            self._sync_sbobina_timeline_visibility()
            return True
        for t in self.tabs:
            if t.tab_id == tab_id:
                t.content_markdown = _append_to_md(t.content_markdown or "")
                t.is_dirty = True
                return True
        return False

    def eventFilter(self, watched, event):
        if watched is getattr(self, "audio_bar", None):
            et = event.type()
            if et in (QEvent.Type.Show, QEvent.Type.ShowToParent):
                self._audio_bar_wrap.setVisible(True)
            elif et in (QEvent.Type.Hide, QEvent.Type.HideToParent):
                self._audio_bar_wrap.setVisible(False)
        return super().eventFilter(watched, event)

    def set_recording_target(self, tab_id: Optional[str], note_id: Optional[int] = None):
        """Associa la sessione di registrazione live a una scheda/nota specifica."""
        self._recording_tab_id = tab_id or None
        self._recording_note_id = int(note_id) if note_id is not None else None
        self.tab_bar_widget.set_recording_tab_id(self._recording_tab_id)
        self.tab_bar_widget.sync_tabs(self.tabs, self.current_tab_index)
        self._sync_live_recording_indicators()

    def _sync_live_recording_indicators(self):
        active = self.active_tab()
        is_rec_tab = bool(
            self._recording_tab_id
            and active is not None
            and active.tab_id == self._recording_tab_id
        )
        if hasattr(self, "_live_bar_wrap"):
            self._live_bar_wrap.setVisible(is_rec_tab)
        if hasattr(self, "live_record_bar"):
            self.live_record_bar.setVisible(is_rec_tab)
        if hasattr(self, "editor_rec_dot"):
            self.editor_rec_dot.setVisible(is_rec_tab)
        if hasattr(self, "editor_body"):
            self.editor_body.set_live_session_active(is_rec_tab)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_reading_column_margins()

    def set_active_pane(self, active: bool, split_mode: Optional[bool] = None):
        self._is_active_pane = bool(active)
        if split_mode is not None:
            self._split_mode = bool(split_mode)
        tab = self.active_tab()
        is_group = bool(tab and tab.workspace_type in ("group", "board", "channel"))
        if is_group:
            gcol = _group_color(tab.group_rec)
            self.active_indicator.setFixedHeight(2)
            bar_col = gcol if active else _hex_to_rgba(gcol, 0.35)
            self.active_indicator.setStyleSheet(f"background-color: {bar_col}; border: none;")
        elif self._split_mode and active:
            self.active_indicator.setFixedHeight(2)
            accent = self._palette.get("accent") or self._palette.get("nav_checked_border") or "#38BDF8"
            self.active_indicator.setStyleSheet(f"background-color: {accent}; border: none;")
        else:
            self.active_indicator.setFixedHeight(0)
            self.active_indicator.setStyleSheet("background-color: transparent; border: none;")

    def refresh_group_metadata(self, group_id: int, color: Optional[str] = None, role: Optional[str] = None):
        """Aggiorna colore/ruolo nelle schede aperte di un gruppo e rinfresca indicatori/tab/breadcrumb."""
        changed = False
        target_id = int(group_id)
        for tab in self.tabs:
            if tab.group_id is not None and int(tab.group_id) == target_id:
                rec = dict(tab.group_rec or {"id": target_id})
                if color is not None:
                    rec["color"] = normalize_hex_color(color)
                if role is not None:
                    rec["role"] = normalize_role(role)
                tab.group_rec = rec
                changed = True
        if changed:
            self.tab_bar_widget.sync_tabs(self.tabs, self.current_tab_index)
            self.breadcrumb.update_from_tab(self.active_tab())
            self.set_active_pane(self._is_active_pane)
        self._sync_reading_column_margins()

    def _sync_topic_chip_visibility(self):
        subj = self.editor_subject.text().strip().lower()
        top = self.editor_topic.text().strip().lower()
        show_topic = bool(top and top != subj)
        self._meta_sep1.setVisible(show_topic)
        self.editor_topic.setVisible(show_topic)

    def set_theme(self, theme_key: str, is_dark: bool, reading_mode: bool, palette: Dict[str, str]):
        self._theme_key = theme_key
        self._is_dark = is_dark
        self._reading_mode = reading_mode
        self._palette = dict(palette or {})
        surface_bg = self._palette.get("editor_bg") or self._palette.get("card_bg") or ("#161B24" if is_dark else "#FFFFFF")
        if hasattr(self, "editor_page"):
            self.editor_page.setStyleSheet(f"QWidget#NKEditorSurface {{ background-color: {surface_bg}; }}")
        self.tab_bar_widget.set_theme(theme_key, self._palette, is_dark=is_dark)
        self.breadcrumb.set_theme(theme_key, self._palette, is_dark=is_dark)
        self.board_widget.set_theme(theme_key, self._palette)
        if hasattr(self, "posts_channel_widget"):
            self.posts_channel_widget.set_theme(theme_key, self._palette, is_dark=is_dark)
        if hasattr(self, "schedule_channel_widget"):
            self.schedule_channel_widget.set_theme(theme_key, self._palette, is_dark=is_dark)
        if hasattr(self, "resources_channel_widget"):
            self.resources_channel_widget.set_theme(theme_key, self._palette, is_dark=is_dark)
        if hasattr(self.editor_body, "set_theme_modes"):
            self.editor_body.set_theme_modes(is_dark, reading_mode)
        accent = self._palette.get("accent") or self._palette.get("nav_checked_border") or "#6366F1"
        if hasattr(self.editor_body, "set_sync_accent_color"):
            self.editor_body.set_sync_accent_color(accent)
        if hasattr(self, "sbobina_timeline"):
            self.sbobina_timeline.set_theme(is_dark, reading_mode, accent)
        if hasattr(self, "live_record_bar"):
            self.live_record_bar.set_theme(is_dark, reading_mode, self._palette)
        if hasattr(self.editor_title, "set_dark_mode"):
            self.editor_title.set_dark_mode(is_dark)
        if hasattr(self, "btn_auto_title"):
            self.btn_auto_title.setIcon(get_icon("magic", theme_key=theme_key, role="accent", size=14))
        if hasattr(self, "btn_note_meta"):
            self.btn_note_meta.setIcon(get_icon("sliders", theme_key=theme_key, role="subtitle", size=13))
        if hasattr(self, "_trash_banner_lbl"):
            col_tr = "#FCA5A5" if is_dark else "#B91C1C"
            self._trash_banner_lbl.setStyleSheet(
                f"background: transparent; border: none; color: {col_tr}; font-size: 12px; font-weight: 600;"
            )
        if hasattr(self, "_maint_banner_lbl"):
            col_mt = "#FCD34D" if is_dark else "#B45309"
            self._maint_banner_lbl.setStyleSheet(
                f"background: transparent; border: none; color: {col_mt}; font-size: 12px; font-weight: 600;"
            )
        self.set_active_pane(self._is_active_pane)
        self._sync_reading_column_margins()

    def active_tab(self) -> Optional[TabContext]:
        if 0 <= self.current_tab_index < len(self.tabs):
            return self.tabs[self.current_tab_index]
        return None

    def _capture_current_tab_state(self):
        tab = self.active_tab()
        if tab is None or tab.workspace_type in ("board", "channel"):
            return
        tab.title = self.editor_title.text().strip() or tab.title or "Nuova nota"
        tab.subject = self.editor_subject.text().strip() or "Generale"
        tab.topic = self.editor_topic.text().strip() or "Generale"
        tab.note_type = self.editor_type.currentText().strip() or "appunto"
        tab.profile = self.editor_profile.currentText().strip() or "Alessandro"
        tab.content_markdown = self.editor_body.get_markdown_text()
        tab.is_studio_view = bool(self.editor_body.is_studio_view)

    def _on_trash_restore_clicked(self):
        tab = self.active_tab()
        if tab and tab.note_id is not None:
            self.restoreTrashedNoteRequested.emit(int(tab.note_id))

    def _on_trash_perm_delete_clicked(self):
        tab = self.active_tab()
        if tab and tab.note_id is not None:
            self.permanentDeleteTrashedNoteRequested.emit(int(tab.note_id))

    def close_tabs_for_note_id(self, note_id: int):
        """Chiude tutte le schede locali associate a note_id senza autosave o conferme."""
        target_id = int(note_id)
        matching = [
            i for i, t in enumerate(self.tabs)
            if t.workspace_type == "local" and t.note_id is not None and int(t.note_id) == target_id
        ]
        if not matching:
            return
        self._autosave_timer.stop()
        for idx in reversed(matching):
            self.tabs.pop(idx)
            if self.current_tab_index == idx:
                self.current_tab_index = -1
            elif self.current_tab_index > idx:
                self.current_tab_index -= 1
        if not self.tabs:
            self.current_tab_index = -1
            self.tab_bar_widget.sync_tabs([], -1)
            self.breadcrumb.update_from_tab(None)
            self.lastTabClosed.emit(self)
            self.activeTabChanged.emit(None)
            return
        if self.current_tab_index < 0 or self.current_tab_index >= len(self.tabs):
            self.current_tab_index = max(0, min(matching[0], len(self.tabs) - 1))
        self.tab_bar_widget.sync_tabs(self.tabs, self.current_tab_index)
        self._render_tab(self.tabs[self.current_tab_index])
        self.activeTabChanged.emit(self.tabs[self.current_tab_index])

    def close_tabs_for_group_note(self, group_id: int, rel_path: str):
        """Chiude tutte le schede di gruppo associate a (group_id, rel_path) senza conferme."""
        target_gid = int(group_id)
        target_rel = (rel_path or "").strip()
        matching = [
            i for i, t in enumerate(self.tabs)
            if t.workspace_type == "group"
            and t.group_id is not None
            and int(t.group_id) == target_gid
            and (t.rel_path or "").strip() == target_rel
        ]
        if not matching:
            return
        self._autosave_timer.stop()
        for idx in reversed(matching):
            self.tabs.pop(idx)
            if self.current_tab_index == idx:
                self.current_tab_index = -1
            elif self.current_tab_index > idx:
                self.current_tab_index -= 1
        if not self.tabs:
            self.current_tab_index = -1
            self.tab_bar_widget.sync_tabs([], -1)
            self.breadcrumb.update_from_tab(None)
            self.lastTabClosed.emit(self)
            self.activeTabChanged.emit(None)
            return
        if self.current_tab_index < 0 or self.current_tab_index >= len(self.tabs):
            self.current_tab_index = max(0, min(matching[0], len(self.tabs) - 1))
        self.tab_bar_widget.sync_tabs(self.tabs, self.current_tab_index)
        self._render_tab(self.tabs[self.current_tab_index])
        self.activeTabChanged.emit(self.tabs[self.current_tab_index])

    def open_tab(self, ctx: TabContext, in_new_tab: bool = False):
        # 1. Se la stessa nota/bacheca è già aperta in una scheda, passa a quella
        key = ctx.identity_key()
        for i, existing in enumerate(self.tabs):
            if existing.identity_key() == key:
                # Aggiorna eventuali metadati/contenuti se è una nota di gruppo ricaricata
                if ctx.workspace_type == "group" and not existing.is_dirty:
                    existing.content_markdown = ctx.content_markdown
                    existing.group_note_item = ctx.group_note_item
                    existing.lock_info = ctx.lock_info
                    existing.is_locked_by_me = ctx.is_locked_by_me
                elif ctx.workspace_type == "local":
                    existing.is_trashed = ctx.is_trashed
                    existing.is_favorite = ctx.is_favorite
                self.switch_to_tab(i)
                self.tab_bar_widget.update_tab_title(i, existing)
                return

        cur = self.active_tab()
        is_rec_cur = bool(cur is not None and self._recording_tab_id and cur.tab_id == self._recording_tab_id)
        if not in_new_tab and cur is not None and not is_rec_cur and (not cur.is_dirty or cur.is_new_empty):
            # Sostituisci la scheda corrente se non modificata
            self.tabs[self.current_tab_index] = ctx
            self.tab_bar_widget.sync_tabs(self.tabs, self.current_tab_index)
            self._render_tab(ctx)
        else:
            self.tabs.append(ctx)
            new_idx = len(self.tabs) - 1
            self.current_tab_index = new_idx
            self.tab_bar_widget.sync_tabs(self.tabs, new_idx)
            self._render_tab(ctx)

        self.activeTabChanged.emit(self.active_tab())

    def _on_new_tab_button_clicked(self):
        cur = self.active_tab()
        profile = cur.profile if (cur is not None and cur.profile) else "Alessandro"
        self.open_new_empty_tab(subject="", topic="", profile=profile)

    def open_new_empty_tab(self, subject: str = "", topic: str = "", profile: str = "Alessandro"):
        ctx = TabContext(
            workspace_type="local",
            note_id=None,
            subject=subject or "",
            topic=topic or "",
            profile=profile or "Alessandro",
            title="Nuova nota",
            content_markdown="",
            is_new_empty=True,
        )
        self.open_tab(ctx, in_new_tab=True)
        self.editor_title.setText("")
        self.editor_title.setFocus()

    def switch_to_tab(self, idx: int):
        if idx < 0 or idx >= len(self.tabs):
            return
        if self.current_tab_index != idx:
            self._capture_current_tab_state()
            self.current_tab_index = idx
        tab = self.tabs[idx]
        self._render_tab(tab)
        self.tab_bar_widget.tab_bar.blockSignals(True)
        self.tab_bar_widget.tab_bar.setCurrentIndex(idx)
        self.tab_bar_widget.tab_bar.blockSignals(False)
        self.activeTabChanged.emit(tab)

    def cycle_tab(self, step: int = 1):
        if len(self.tabs) <= 1:
            return
        nxt = (self.current_tab_index + step) % len(self.tabs)
        self.switch_to_tab(nxt)

    def _on_tab_moved(self, from_idx: int, to_idx: int):
        if not (0 <= from_idx < len(self.tabs) and 0 <= to_idx < len(self.tabs)) or from_idx == to_idx:
            return
        tab = self.tabs.pop(from_idx)
        self.tabs.insert(to_idx, tab)
        self.current_tab_index = self.tab_bar_widget.tab_bar.currentIndex()

    def take_tab(self, idx: int) -> Optional[TabContext]:
        """Rimuove e restituisce una scheda senza chiedere conferma (usata per spostamento drag & drop)."""
        if idx < 0 or idx >= len(self.tabs):
            return None
        if idx == self.current_tab_index:
            self._capture_current_tab_state()
        tab = self.tabs.pop(idx)
        if not self.tabs:
            self.current_tab_index = -1
            self.tab_bar_widget.sync_tabs(self.tabs, -1)
            self.lastTabClosed.emit(self)
        else:
            if self.current_tab_index >= len(self.tabs):
                self.current_tab_index = len(self.tabs) - 1
            elif self.current_tab_index > idx:
                self.current_tab_index -= 1
            self.tab_bar_widget.sync_tabs(self.tabs, self.current_tab_index)
            self._render_tab(self.tabs[self.current_tab_index])
            self.activeTabChanged.emit(self.tabs[self.current_tab_index])
        return tab

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-tab") or event.mimeData().hasFormat("application/x-flownotes-node"):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-tab") or event.mimeData().hasFormat("application/x-flownotes-node"):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.mimeData().hasFormat("application/x-flownotes-tab"):
            try:
                raw = bytes(event.mimeData().data("application/x-flownotes-tab")).decode("utf-8")
                info = json.loads(raw)
                src_pane_id = str(info.get("source_pane_id") or "")
                tab_idx = int(info.get("tab_idx", -1))
                if src_pane_id and tab_idx >= 0:
                    self.tabDroppedFromPane.emit(src_pane_id, tab_idx, self, event.position().toPoint())
                    event.acceptProposedAction()
                    return
            except Exception:
                pass
        if event.mimeData().hasFormat("application/x-flownotes-node"):
            try:
                raw = bytes(event.mimeData().data("application/x-flownotes-node")).decode("utf-8")
                data = json.loads(raw)
                if data:
                    self.nodeDroppedFromTree.emit(tuple(data), self)
                    event.acceptProposedAction()
                    return
            except Exception:
                pass
        super().dropEvent(event)

    def close_tab(self, idx: int):
        if idx < 0 or idx >= len(self.tabs):
            return
        if idx == self.current_tab_index:
            self._capture_current_tab_state()
        tab = self.tabs[idx]

        if self._recording_tab_id and tab.tab_id == self._recording_tab_id:
            QMessageBox.information(
                self,
                "Registrazione in corso",
                "Ferma prima la registrazione live (Stop & Salva) prima di chiudere questa scheda.",
            )
            return

        if tab.is_dirty and tab.workspace_type == "group":
            ans = QMessageBox.question(
                self,
                "Modifiche non pubblicate",
                f"La nota di gruppo '{tab.title}' ha modifiche non pubblicate. Chiudere comunque?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
        elif tab.is_dirty and tab.workspace_type == "local":
            self._perform_autosave()

        self.tabs.pop(idx)
        if not self.tabs:
            self.current_tab_index = -1
            self.tab_bar_widget.sync_tabs([], -1)
            self.breadcrumb.update_from_tab(None)
            self.lastTabClosed.emit(self)
            self.activeTabChanged.emit(None)
            return

        new_idx = min(idx, len(self.tabs) - 1)
        self.current_tab_index = new_idx
        self.tab_bar_widget.sync_tabs(self.tabs, new_idx)
        self._render_tab(self.tabs[new_idx])
        self.activeTabChanged.emit(self.tabs[new_idx])

    def close_other_tabs(self, keep_idx: int):
        if keep_idx < 0 or keep_idx >= len(self.tabs):
            return
        keep_tab = self.tabs[keep_idx]
        self.tabs = [keep_tab]
        self.current_tab_index = 0
        self.tab_bar_widget.sync_tabs(self.tabs, 0)
        self._render_tab(keep_tab)
        self.activeTabChanged.emit(keep_tab)

    def close_all_tabs(self):
        for i in range(len(self.tabs) - 1, -1, -1):
            self.close_tab(i)

    def duplicate_tab(self, idx: int):
        if idx < 0 or idx >= len(self.tabs):
            return
        if idx == self.current_tab_index:
            self._capture_current_tab_state()
        src = self.tabs[idx]
        dup = TabContext(
            workspace_type=src.workspace_type,
            group_id=src.group_id,
            group_rec=src.group_rec,
            note_id=src.note_id,
            subject=src.subject,
            topic=src.topic,
            note_type=src.note_type,
            profile=src.profile,
            title=f"{src.title} (Copia)" if src.workspace_type == "local" else src.title,
            rel_path=src.rel_path,
            group_note_item=src.group_note_item,
            channel_id=src.channel_id,
            channel_kind=src.channel_kind,
            channel_meta=src.channel_meta,
            channel_data=src.channel_data,
            category_name=src.category_name,
            content_markdown=src.content_markdown,
            is_dirty=False,
            is_locked_by_me=src.is_locked_by_me,
            lock_info=src.lock_info,
            is_studio_view=src.is_studio_view,
        )
        self.tabs.append(dup)
        new_idx = len(self.tabs) - 1
        self.current_tab_index = new_idx
        self.tab_bar_widget.sync_tabs(self.tabs, new_idx)
        self._render_tab(dup)
        self.activeTabChanged.emit(dup)

    def _render_tab(self, tab: TabContext):
        self.breadcrumb.update_from_tab(tab)
        self.set_active_pane(self._is_active_pane)
        self._sync_reading_column_margins()
        self._sync_live_recording_indicators()
        if tab.workspace_type == "board":
            self.stack.setCurrentIndex(1)
            return

        if tab.workspace_type == "channel":
            kind = (tab.channel_kind or CHANNEL_KIND_POSTS).lower()
            widget_map = {
                CHANNEL_KIND_POSTS: (2, self.posts_channel_widget),
                CHANNEL_KIND_SCHEDULE: (3, self.schedule_channel_widget),
                CHANNEL_KIND_RESOURCES: (4, self.resources_channel_widget),
            }
            stack_idx, target_w = widget_map.get(kind, (2, self.posts_channel_widget))
            self.stack.setCurrentIndex(stack_idx)
            cdata = tab.channel_data if isinstance(tab.channel_data, dict) else {}
            if not cdata or cdata.get("loading"):
                target_w.set_loading(tab.channel_meta, tab.group_rec)
            else:
                target_w.populate(
                    tab.group_rec or {},
                    tab.channel_meta or {},
                    list(cdata.get("items") or []),
                    is_admin=bool(cdata.get("is_admin")),
                    can_write=bool(cdata.get("can_write", True)),
                    current_author=str(cdata.get("author") or ""),
                    permissions=cdata.get("permissions"),
                )
            return

        self.stack.setCurrentIndex(0)
        self._loading_note = True
        try:
            self._autosave_timer.stop()
            if tab.is_new_empty and tab.title == "Nuova nota":
                self.editor_title.setText("")
            else:
                self.editor_title.setText(tab.title or "")
            self.editor_subject.setText(tab.subject or "")
            self.editor_topic.setText(tab.topic or "")
            self._sync_topic_chip_visibility()
            idx_t = self.editor_type.findText((tab.note_type or "appunto").lower(), Qt.MatchFlag.MatchFixedString)
            if idx_t >= 0:
                self.editor_type.setCurrentIndex(idx_t)
            self.editor_profile.setCurrentText(tab.profile or "Alessandro")

            if self.editor_body.is_studio_view != tab.is_studio_view:
                self.editor_body.set_studio_view(tab.is_studio_view)

            self.editor_body.set_markdown_text(tab.content_markdown or "")

            # Provenienza autore sotto il titolo
            src_meta = tab.group_note_item if isinstance(tab.group_note_item, dict) else {}
            cb_name = (src_meta.get("created_by_name") or tab.created_by_name or "").strip()
            le_name = (src_meta.get("last_edited_by_name") or tab.last_edited_by_name or "").strip()
            if cb_name or le_name:
                parts = []
                if cb_name:
                    parts.append(f"Creata da {cb_name}")
                if le_name:
                    parts.append(f"Ultima modifica di {le_name}")
                self.editor_author_lbl.setText("  •  ".join(parts))
                self.editor_author_lbl.setVisible(True)
            else:
                self.editor_author_lbl.setVisible(False)

            # Read-only enforcement per note di gruppo senza lock, in manutenzione o note nel Cestino
            is_maint = (tab.workspace_type == "group" and tab.note_status == NOTE_STATUS_MAINTENANCE)
            self.trash_banner.setVisible(bool(tab.is_trashed))
            self.maintenance_banner.setVisible(is_maint and not tab.is_trashed)
            if is_maint:
                by_txt = f" — impostata da {tab.maintenance_by}" if tab.maintenance_by else ""
                self._maint_banner_lbl.setText(f"Questa nota è in stato di manutenzione (sola lettura){by_txt}")
                self._maint_restore_btn.setVisible(bool(tab.can_set_maintenance))
                self._maint_restore_btn.setEnabled(bool(tab.can_set_maintenance))
            is_ro = (tab.workspace_type == "group" and (not tab.is_locked_by_me or is_maint)) or bool(tab.is_trashed)
            self.editor_body.setReadOnly(is_ro)
            self.editor_title.setReadOnly(is_ro)
            self.editor_subject.setReadOnly(tab.workspace_type == "group" or bool(tab.is_trashed))
            self.editor_topic.setReadOnly(tab.workspace_type == "group" or bool(tab.is_trashed))
            self.editor_type.setEnabled(not tab.is_trashed and not is_maint)
            self.editor_profile.setEnabled(not tab.is_trashed and not is_maint)
            self.btn_auto_title.setEnabled(not tab.is_trashed and not is_maint)

            if tab.workspace_type == "local" and tab.note_id and self._audio_sync_loader:
                sync_data = self._audio_sync_loader(tab.note_id)
                if sync_data and sync_data.get("audio_path"):
                    self.editor_body.set_audio_sync_data(sync_data.get("segments") or [])
                    self.audio_bar.load_audio(sync_data["audio_path"])
                else:
                    self.editor_body.set_audio_sync_data(None)
                    self.audio_bar.unload()
            else:
                self.editor_body.set_audio_sync_data(None)
                self.audio_bar.unload()

            if hasattr(self, "sbobina_timeline"):
                self.sbobina_timeline.rebuild_entries()
                self._sync_sbobina_timeline_visibility()

            if tab.workspace_type == "group":
                if is_maint:
                    badge_txt = "In manutenzione (Sola lettura)"
                elif tab.is_locked_by_me:
                    badge_txt = "Modifica con Lock attivo"
                else:
                    badge_txt = "Sola lettura (Acquisisci Lock per modificare)"
                self.set_autosave_badge(True, badge_txt)
                self.refresh_backlinks(None, "")
            elif tab.is_trashed:
                self.set_autosave_badge(True, "Nel Cestino (Sola lettura)")
                self.refresh_backlinks(tab.note_id, tab.title)
            else:
                self.set_autosave_badge(not tab.is_dirty)
                self.refresh_backlinks(tab.note_id, tab.title)
        finally:
            self._loading_note = False

    def refresh_backlinks(self, note_id: Optional[int], title: str = ""):
        """Aggiorna la barra compatta dei Backlinks / Note collegate sotto l'editor."""
        if not hasattr(self, "backlinks_bar"):
            return
        while self._backlinks_pills_lay.count():
            it = self._backlinks_pills_lay.takeAt(0)
            if it and it.widget():
                it.widget().deleteLater()
        if not note_id:
            self.backlinks_bar.hide()
            return
        try:
            links = db.get_note_backlinks(int(note_id), title or "")
        except Exception:
            links = []
        if not links:
            self.backlinks_bar.hide()
            return
        self._backlinks_lbl.setText(f"🔗 Collegate ({len(links)}):")
        for lk in links[:6]:
            lid = int(lk["id"])
            ltitle = (lk.get("title") or "Nota").strip()
            short_t = (ltitle[:24] + "…") if len(ltitle) > 25 else ltitle
            btn = QPushButton(short_t)
            btn.setObjectName("FilterPill")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(22)
            btn.setToolTip(f"{ltitle} — {lk.get('reason') or 'Nota collegata'}")
            btn.clicked.connect(lambda _c=False, target_id=lid: self.noteIdOpenRequested.emit(target_id))
            self._backlinks_pills_lay.addWidget(btn)
        self._backlinks_pills_lay.addStretch(1)
        self.backlinks_bar.show()

    def set_autosave_badge(self, saved: bool, custom_text: Optional[str] = None):
        if saved:
            self.autosave_badge.setText(custom_text or "✓ Salvato")
        else:
            self.autosave_badge.setText(custom_text or "Modifica in corso...")

    def _on_editor_modified(self, *_args):
        if self._loading_note or self.editor_body.is_studio_view:
            return
        tab = self.active_tab()
        if tab is None or tab.workspace_type in ("board", "channel") or tab.is_trashed:
            return
        tab.is_dirty = True
        tab.is_new_empty = False
        tab.title = self.editor_title.text().strip() or tab.title or "Appunto senza titolo"
        tab.content_markdown = self.editor_body.get_markdown_text()
        self.tab_bar_widget.update_tab_title(self.current_tab_index, tab)
        self.breadcrumb.update_from_tab(tab)

        if tab.workspace_type == "local":
            self._dirty_for_snapshot = True
            self.set_autosave_badge(False)
            self._autosave_timer.start(800)

            # Pianifica generazione automatica del titolo se assente/default e contenuto sufficiente
            auto_enabled = (db.get_setting("auto_generate_note_title", "1") or "1").strip() == "1"
            cur_title = self.editor_title.text().strip()
            is_default_title = (not cur_title) or (cur_title.lower() in ("nuova nota", "appunto senza titolo", "senza titolo"))
            if auto_enabled and is_default_title and not tab.auto_title_done and len(tab.content_markdown.strip()) >= 45:
                self._auto_title_timer.start(2400)
        else:
            self.set_autosave_badge(False, "Modifiche locali (premi Pubblica per salvare nel Gruppo)")

    def trigger_auto_title(self, manual: bool = False):
        """Avvia la generazione asincrona del titolo in base al contenuto della nota."""
        tab = self.active_tab()
        if tab is None or tab.workspace_type != "local":
            return
        if self.editor_title.isReadOnly():
            return
        content = self.editor_body.get_markdown_text().strip()
        if len(content) < (12 if manual else 45):
            if manual:
                self.set_autosave_badge(True, "Scrivi prima qualche riga per generare il titolo")
            return
        cur_title = self.editor_title.text().strip()
        is_default_title = (not cur_title) or (cur_title.lower() in ("nuova nota", "appunto senza titolo", "senza titolo"))
        if not manual and not is_default_title:
            return

        folder_name = self.editor_subject.text().strip() or tab.subject or ""
        if manual:
            self.set_autosave_badge(False, "✦ Generazione titolo in corso...")

        worker = _AutoTitleWorker(tab.tab_id, content, folder_name=folder_name, parent=self)
        self._auto_title_workers.append(worker)
        worker.titleReady.connect(
            lambda tid, new_title, is_man=manual: self._on_auto_title_ready(tid, new_title, is_man)
        )
        worker.finished.connect(lambda w=worker: self._cleanup_title_worker(w))
        worker.start()

    def _cleanup_title_worker(self, worker: _AutoTitleWorker):
        if worker in self._auto_title_workers:
            self._auto_title_workers.remove(worker)
        worker.deleteLater()

    def _on_auto_title_ready(self, tab_id: str, generated_title: str, manual: bool):
        clean_t = (generated_title or "").strip()
        if not clean_t:
            return
        target_tab = next((t for t in self.tabs if t.tab_id == tab_id), None)
        if target_tab is None or target_tab.workspace_type != "local":
            return
        is_active = (self.active_tab() is target_tab)
        cur_title = self.editor_title.text().strip() if is_active else (target_tab.title or "").strip()
        is_default_title = (not cur_title) or (cur_title.lower() in ("nuova nota", "appunto senza titolo", "senza titolo"))
        if not manual and not is_default_title:
            return

        target_tab.title = clean_t
        target_tab.auto_title_done = True
        if is_active:
            had_body_focus = self.editor_body.hasFocus()
            self._loading_note = True
            try:
                self.editor_title.setText(clean_t)
            finally:
                self._loading_note = False
            if had_body_focus:
                self.editor_body.setFocus()
            self.tab_bar_widget.update_tab_title(self.current_tab_index, target_tab)
            self.breadcrumb.update_from_tab(target_tab)
            self.set_autosave_badge(False, "✦ Titolo generato")
            self._autosave_timer.start(350)
        elif target_tab.note_id:
            try:
                db.update_study_note(
                    target_tab.note_id,
                    clean_t,
                    target_tab.content_markdown,
                    target_tab.profile,
                    target_tab.subject,
                    target_tab.topic,
                    target_tab.note_type,
                )
            except Exception:
                pass
            idx = self.tabs.index(target_tab)
            self.tab_bar_widget.update_tab_title(idx, target_tab)

    def _perform_autosave(self):
        if self._loading_note:
            return
        tab = self.active_tab()
        if tab is None or tab.workspace_type != "local" or tab.is_trashed:
            return
        raw_title = self.editor_title.text().strip()
        content = self.editor_body.get_markdown_text().strip()
        if tab.note_id is None and not raw_title and not content:
            tab.is_dirty = False
            self.set_autosave_badge(True)
            return

        title = raw_title or "Appunto senza titolo"
        prof = self.editor_profile.currentText().strip() or "Alessandro"
        subj = self.editor_subject.text().strip()
        top = self.editor_topic.text().strip()
        ntype = self.editor_type.currentText().strip() or "appunto"

        if self._autosave_thread_cls is None:
            return
        # Non distruggere mai un thread di salvataggio ancora in esecuzione: ripianifica brevemente
        if self._autosave_thread is not None and self._autosave_thread.isRunning():
            self._autosave_timer.start(250)
            return
        was_new = (tab.note_id is None)
        worker = self._autosave_thread_cls(tab.note_id, title, content, prof, subj, top, ntype)
        self._autosave_thread = worker
        worker.saved.connect(
            lambda sid, t, c, s, tp, nt: self._on_autosave_finished(tab, was_new, sid, t, c)
        )
        worker.error.connect(self._on_autosave_error)
        worker.start()

    def _on_autosave_error(self, err_msg: str):
        import logging
        logging.getLogger("FlowLocal.AutoSave").error("Errore salvataggio nota: %s", err_msg)
        self.set_autosave_badge(False, "Errore salvataggio")

    def _on_autosave_finished(self, tab: TabContext, was_new: bool, saved_id: int, title: str, content: str):
        import time
        tab.note_id = saved_id
        tab.title = title
        tab.is_dirty = False
        tab.is_new_empty = False
        if self.active_tab() is tab:
            self.set_autosave_badge(True)
            self.tab_bar_widget.update_tab_title(self.current_tab_index, tab)
            self.breadcrumb.update_from_tab(tab)
        now_ts = time.time()
        if self._dirty_for_snapshot and (now_ts - self._last_snapshot_ts >= 600.0):
            try:
                db.add_note_snapshot(saved_id, title, content, "Salvataggio automatico")
                self._dirty_for_snapshot = False
                self._last_snapshot_ts = now_ts
            except Exception:
                pass
        self.localNoteSaved.emit(saved_id, title, was_new)
