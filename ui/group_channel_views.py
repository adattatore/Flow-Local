"""
ui/group_channel_views.py
Viste e dialoghi dedicati per i canali tipizzati dei FlowGroups v4:
- CreateGroupCategoryDialog / CreateGroupChannelDialog
- GroupPostsChannelWidget (Bacheca Post asincrona con pin, tag, LaTeX/Markdown, commenti)
- GroupScheduleChannelWidget (Orari ricorrenti & scadenze con export diretto in FlowTime)
- GroupResourcesChannelWidget (Fonti, link, PDF con apertura rapida e "Chiedi a Whis")

Rispetta tutte le regole QSS/UI Qt6 di AGENTS.md (§7):
- Zero proprieta CSS web non supportate (box-shadow, backdrop-filter, transition, gap, display: flex/grid).
- Tutti i QLineEdit (minHeight >= 36) e QTextEdit (minHeight >= 110) restano fuori dalle QScrollArea.
- Card con QSizePolicy(Expanding, Minimum) e QLabel variabili con setWordWrap(True).
"""

from __future__ import annotations

import html
import os
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QDate, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.flow_groups import (
    CHANNEL_KIND_NOTES,
    CHANNEL_KIND_POSTS,
    CHANNEL_KIND_RESOURCES,
    CHANNEL_KIND_SCHEDULE,
    DEFAULT_GROUP_COLOR,
    DEFAULT_GROUP_PERMISSIONS,
    WRITE_POLICY_ADMIN_ONLY,
    WRITE_POLICY_EVERYONE,
    normalize_hex_color,
)
from ui.icons import get_icon
from ui.theme_widgets import ShimmerSkeletonWidget, SkeletonFeedPlaceholder

_WEEKDAY_NAMES = [
    "Lunedì",
    "Martedì",
    "Mercoledì",
    "Giovedì",
    "Venerdì",
    "Sabato",
    "Domenica",
]


def _rgba(hex_color: str, alpha: float) -> str:
    c = (hex_color or DEFAULT_GROUP_COLOR).strip().lstrip("#")
    if len(c) != 6:
        return f"rgba(99, 102, 241, {alpha:.2f})"
    try:
        r = int(c[0:2], 16)
        g = int(c[2:4], 16)
        b = int(c[4:6], 16)
        return f"rgba({r}, {g}, {b}, {alpha:.2f})"
    except Exception:
        return f"rgba(99, 102, 241, {alpha:.2f})"


def _short_utc_label(ts_str: str) -> str:
    s = (ts_str or "").strip()
    if not s:
        return ""
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return s[:16]


def _render_rich_body_html(text: str, accent_hex: str, is_dark: bool) -> str:
    """Converte testo Markdown leggero + formule LaTeX $...$ in HTML Qt sicuro."""
    escaped = html.escape(text or "")
    latex_bg = _rgba(accent_hex, 0.16 if is_dark else 0.10)
    latex_fg = "#E0E7FF" if is_dark else "#312E81"
    code_bg = "rgba(148, 163, 184, 0.18)"

    def _repl_latex(m):
        inner = m.group(1)
        return (
            f'<span style="background-color: {latex_bg}; color: {latex_fg}; '
            f'font-family: Consolas, monospace; padding: 1px 4px;">{inner}</span>'
        )

    escaped = re.sub(r"\$\$(.+?)\$\$", _repl_latex, escaped, flags=re.DOTALL)
    escaped = re.sub(r"\$([^$\n]+?)\$", _repl_latex, escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"\*(?!\*)(.+?)\*(?!\*)", r"<i>\1</i>", escaped)
    escaped = re.sub(
        r"`([^`\n]+?)`",
        lambda m: f'<code style="background-color: {code_bg}; font-family: Consolas, monospace;">{m.group(1)}</code>',
        escaped,
    )
    return escaped.replace("\n", "<br>")


# ==============================================================================
# DIALOGHI CREAZIONE CATEGORIA / CANALE
# ==============================================================================
class CreateGroupCategoryDialog(QDialog):
    """Dialogo per creare una nuova categoria / materia / area con canali iniziali."""

    def __init__(
        self,
        category_label: str = "Materia / Corso",
        palette: Optional[Dict[str, str]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._palette = dict(palette or {})
        self.setWindowTitle(f"Nuova {category_label}")
        self.resize(420, 290)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel(f"Nuova {category_label}")
        title.setObjectName("CardTitle")
        root.addWidget(title)

        root.addWidget(QLabel(f"Nome {category_label.lower()}:"))
        self.name_input = QLineEdit()
        self.name_input.setMinimumHeight(36)
        self.name_input.setPlaceholderText("Es. Analisi 2, Backend API, Logistica...")
        root.addWidget(self.name_input)

        root.addWidget(QLabel("Canali da creare automaticamente:"))
        self.chk_notes = QCheckBox("Appunti / Documenti (.md condivisi)")
        self.chk_notes.setChecked(True)
        self.chk_posts = QCheckBox("Bacheca Post & Domande (feed asincrono)")
        self.chk_posts.setChecked(True)
        self.chk_resources = QCheckBox("Fonti & Materiali (link, PDF, dispense)")
        self.chk_schedule = QCheckBox("Orari & Scadenze (collegabile a FlowTime)")
        for chk in (self.chk_notes, self.chk_posts, self.chk_resources, self.chk_schedule):
            root.addWidget(chk)

        root.addStretch(1)
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("Annulla")
        btn_cancel.setMinimumHeight(34)
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)

        btn_ok = QPushButton("Crea")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.setMinimumHeight(34)
        btn_ok.clicked.connect(self._on_accept)
        foot.addWidget(btn_ok)
        root.addLayout(foot)
        self.name_input.setFocus()

    def _on_accept(self):
        if not self.name_input.text().strip():
            QMessageBox.information(self, "FlowGroups", "Inserisci un nome valido.")
            return
        self.accept()

    def result_payload(self) -> Dict[str, Any]:
        kinds: List[str] = []
        if self.chk_notes.isChecked():
            kinds.append(CHANNEL_KIND_NOTES)
        if self.chk_posts.isChecked():
            kinds.append(CHANNEL_KIND_POSTS)
        if self.chk_schedule.isChecked():
            kinds.append(CHANNEL_KIND_SCHEDULE)
        if self.chk_resources.isChecked():
            kinds.append(CHANNEL_KIND_RESOURCES)
        return {
            "name": self.name_input.text().strip(),
            "starter_kinds": kinds,
        }


class CreateGroupChannelDialog(QDialog):
    """Dialogo per aggiungere un canale tipizzato dentro una categoria del gruppo."""

    def __init__(
        self,
        categories: List[Dict[str, Any]],
        default_category_id: str = "",
        is_admin: bool = True,
        palette: Optional[Dict[str, str]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._palette = dict(palette or {})
        self.setWindowTitle("Nuovo Canale FlowGroup")
        self.resize(440, 340)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel("Crea un nuovo Canale")
        title.setObjectName("CardTitle")
        root.addWidget(title)

        root.addWidget(QLabel("Categoria / Sezione:"))
        self.category_combo = QComboBox()
        self.category_combo.setMinimumHeight(36)
        sel_idx = 0
        for idx, c in enumerate(categories or []):
            cid = str(c.get("id") or "")
            cname = str(c.get("name") or cid)
            self.category_combo.addItem(cname, cid)
            if cid == default_category_id:
                sel_idx = idx
        if self.category_combo.count() > 0:
            self.category_combo.setCurrentIndex(sel_idx)
        root.addWidget(self.category_combo)

        root.addWidget(QLabel("Nome del canale:"))
        self.name_input = QLineEdit()
        self.name_input.setMinimumHeight(36)
        self.name_input.setPlaceholderText("Es. avvisi, esoneri, esercitazioni, slide...")
        root.addWidget(self.name_input)

        root.addWidget(QLabel("Tipo di canale:"))
        self.kind_combo = QComboBox()
        self.kind_combo.setMinimumHeight(36)
        self.kind_combo.addItem("Bacheca Post (annunci, domande, post LaTeX)", CHANNEL_KIND_POSTS)
        self.kind_combo.addItem("Appunti (.md collaborativi con Lock & Storico)", CHANNEL_KIND_NOTES)
        self.kind_combo.addItem("Orari & Scadenze (collegabile a FlowTime)", CHANNEL_KIND_SCHEDULE)
        self.kind_combo.addItem("Fonti & Link (materiali, PDF, riferimenti)", CHANNEL_KIND_RESOURCES)
        root.addWidget(self.kind_combo)

        root.addWidget(QLabel("Permessi di pubblicazione:"))
        self.policy_combo = QComboBox()
        self.policy_combo.setMinimumHeight(36)
        self.policy_combo.addItem("Tutti i membri possono pubblicare", WRITE_POLICY_EVERYONE)
        if is_admin:
            self.policy_combo.addItem("Solo Amministratori pubblicano (Sola lettura)", WRITE_POLICY_ADMIN_ONLY)
        root.addWidget(self.policy_combo)

        root.addStretch(1)
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("Annulla")
        btn_cancel.setMinimumHeight(34)
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_cancel)

        btn_ok = QPushButton("Crea Canale")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.setMinimumHeight(34)
        btn_ok.clicked.connect(self._on_accept)
        foot.addWidget(btn_ok)
        root.addLayout(foot)
        self.name_input.setFocus()

    def _on_accept(self):
        if not self.name_input.text().strip():
            QMessageBox.information(self, "FlowGroups", "Inserisci un nome per il canale.")
            return
        self.accept()

    def result_payload(self) -> Dict[str, Any]:
        return {
            "category_id": str(self.category_combo.currentData() or "general"),
            "name": self.name_input.text().strip(),
            "kind": str(self.kind_combo.currentData() or CHANNEL_KIND_POSTS),
            "write_policy": str(self.policy_combo.currentData() or WRITE_POLICY_EVERYONE),
        }


# ==============================================================================
# CLASSE BASE CONDIVISA PER LE VISTE CANALE
# ==============================================================================
class _BaseChannelWidget(QWidget):
    """Struttura comune header + QScrollArea anti-compressione + gestione tema Qt6."""

    refreshRequested = pyqtSignal()

    def __init__(
        self,
        icon_name: str,
        default_subtitle: str,
        theme_key: str = "obsidian",
        is_dark: bool = True,
        palette: Optional[Dict[str, str]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._icon_name = icon_name
        self._default_subtitle = default_subtitle
        self._theme_key = theme_key
        self._is_dark = is_dark
        self._palette = dict(palette or {})
        self._group_rec: Dict[str, Any] = {}
        self._channel_meta: Dict[str, Any] = {}
        self._is_admin = False
        self._can_write = True
        self._current_author = ""
        self._permissions: Dict[str, bool] = dict(DEFAULT_GROUP_PERMISSIONS)

        self.setObjectName("FGChannelSurface")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(20, 14, 20, 14)
        self._root.setSpacing(10)

        # Header fisso fuori da QScrollArea
        self._header_card = QFrame()
        self._header_card.setObjectName("FGChannelHeader")
        hdr_lay = QHBoxLayout(self._header_card)
        hdr_lay.setContentsMargins(14, 10, 14, 10)
        hdr_lay.setSpacing(10)

        self._icon_lbl = QLabel()
        self._icon_lbl.setFixedSize(22, 22)
        hdr_lay.addWidget(self._icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self._title_lbl = QLabel("#canale")
        self._title_lbl.setObjectName("CardTitle")
        self._title_lbl.setWordWrap(True)
        title_col.addWidget(self._title_lbl)

        self._subtitle_lbl = QLabel(default_subtitle)
        self._subtitle_lbl.setWordWrap(True)
        title_col.addWidget(self._subtitle_lbl)
        hdr_lay.addLayout(title_col, 1)

        self._policy_pill = QLabel("Solo Admin")
        self._policy_pill.setVisible(False)
        hdr_lay.addWidget(self._policy_pill, 0, Qt.AlignmentFlag.AlignVCenter)

        self._header_actions = QHBoxLayout()
        self._header_actions.setContentsMargins(0, 0, 0, 0)
        self._header_actions.setSpacing(6)
        hdr_lay.addLayout(self._header_actions)

        self._btn_refresh = QPushButton()
        self._btn_refresh.setObjectName("NKToolbarPill")
        self._btn_refresh.setFixedSize(34, 34)
        self._btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_refresh.setToolTip("Aggiorna contenuto del canale")
        self._btn_refresh.clicked.connect(self.refreshRequested.emit)
        self._header_actions.addWidget(self._btn_refresh)

        self._root.addWidget(self._header_card)

        # Area fissa per search / form sopra QScrollArea
        self._top_controls_box = QVBoxLayout()
        self._top_controls_box.setContentsMargins(0, 0, 0, 0)
        self._top_controls_box.setSpacing(8)
        self._root.addLayout(self._top_controls_box)

        # Area scorrevole lista card
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll_container = QWidget()
        self._scroll_vbox = QVBoxLayout(self._scroll_container)
        self._scroll_vbox.setContentsMargins(2, 4, 4, 8)
        self._scroll_vbox.setSpacing(10)
        self._scroll_vbox.addStretch(1)
        self._scroll.setWidget(self._scroll_container)
        self._root.addWidget(self._scroll, 1)

        # Area fissa opzionale sotto QScrollArea
        self._bottom_box = QVBoxLayout()
        self._bottom_box.setContentsMargins(0, 0, 0, 0)
        self._bottom_box.setSpacing(6)
        self._root.addLayout(self._bottom_box)

    def _accent_hex(self) -> str:
        gcol = (self._group_rec or {}).get("color")
        if gcol:
            return normalize_hex_color(gcol)
        return self._palette.get("accent") or DEFAULT_GROUP_COLOR

    def _clear_cards(self):
        while self._scroll_vbox.count():
            it = self._scroll_vbox.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

    def _finish_cards_stretch(self):
        self._scroll_vbox.addStretch(1)

    def _add_empty_notice(self, message: str):
        lbl = QLabel(message)
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_col = self._palette.get("subtitle") or "#94A3B8"
        lbl.setStyleSheet(f"color: {sub_col}; font-size: 13px; padding: 28px 16px; background: transparent;")
        self._scroll_vbox.addWidget(lbl)

    def _can_delete_entry(self, entry: Dict[str, Any]) -> bool:
        if self._is_admin:
            return True
        if self._permissions.get("users_can_delete_any"):
            return True
        if not self._permissions.get("users_can_delete_own", True):
            return False
        cur = (self._current_author or "").strip().lower()
        aut = (entry.get("author_name") or "").strip().lower()
        return bool(cur and aut and cur == aut)

    def _apply_header_meta(self, group_rec: Optional[Dict[str, Any]], channel_meta: Optional[Dict[str, Any]]):
        self._group_rec = dict(group_rec or {})
        self._channel_meta = dict(channel_meta or {})
        ch_name = (self._channel_meta.get("name") or "canale").strip()
        self._title_lbl.setText(f"#{ch_name}")
        is_ro_pol = (self._channel_meta.get("write_policy") == WRITE_POLICY_ADMIN_ONLY)
        self._policy_pill.setVisible(is_ro_pol)
        gname = (self._group_rec.get("group_name") or "Gruppo").strip()
        self._subtitle_lbl.setText(f"{gname} · {self._default_subtitle}")

    def set_theme(self, theme_key: str, palette: Dict[str, str], is_dark: bool = True):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        self._is_dark = bool(is_dark)

        surface_bg = self._palette.get("editor_bg") or self._palette.get("card_bg") or ("#111622" if is_dark else "#F8FAFC")
        card_bg = self._palette.get("card_bg") or ("#181F2E" if is_dark else "#FFFFFF")
        border = self._palette.get("card_border") or self._palette.get("divider") or ("#2A3346" if is_dark else "#CBD5E1")
        sub_col = self._palette.get("subtitle") or ("#94A3B8" if is_dark else "#64748B")
        title_col = self._palette.get("title") or ("#F8FAFC" if is_dark else "#0F172A")
        accent = self._accent_hex()

        self.setStyleSheet(f"QWidget#FGChannelSurface {{ background-color: {surface_bg}; }}")
        self._scroll_container.setStyleSheet(f"background-color: {surface_bg}; border: none;")
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._header_card.setStyleSheet(
            f"QFrame#FGChannelHeader {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )
        self._title_lbl.setStyleSheet(f"color: {title_col}; font-size: 16px; font-weight: 700; background: transparent;")
        self._subtitle_lbl.setStyleSheet(f"color: {sub_col}; font-size: 12px; background: transparent;")
        self._policy_pill.setStyleSheet(
            f"background-color: {_rgba('#F59E0B', 0.16)}; color: #F59E0B; "
            f"border: 1px solid {_rgba('#F59E0B', 0.42)}; border-radius: 6px; "
            "font-size: 11px; font-weight: 700; padding: 3px 8px;"
        )
        self._icon_lbl.setPixmap(get_icon(self._icon_name, color=accent, theme_key=theme_key, size=20).pixmap(20, 20))
        self._btn_refresh.setIcon(get_icon("refresh", theme_key=theme_key, role="text", size=15))
        self._restyle_subwidgets()

    def _restyle_subwidgets(self):
        pass


# ==============================================================================
# 1. CANALE BACHECA POST (posts)
# ==============================================================================
class GroupPostsChannelWidget(_BaseChannelWidget):
    """Feed asincrono di post con tag, pin, modifica, Markdown + LaTeX e commenti inline."""

    createPostRequested = pyqtSignal(str, str, str)     # title, body, tag
    editPostRequested = pyqtSignal(str, str, str, str)  # post_id, title, body, tag
    addCommentRequested = pyqtSignal(str, str)          # post_id, body
    togglePinPostRequested = pyqtSignal(str)            # post_id
    deletePostRequested = pyqtSignal(str)               # post_id

    _TAGS = ["Discussione", "Avviso", "Domanda", "Appunti", "Risorsa", "Aggiornamento"]

    def __init__(self, theme_key: str = "obsidian", is_dark: bool = True, palette: Optional[Dict[str, str]] = None, parent: Optional[QWidget] = None):
        super().__init__(
            icon_name="hash",
            default_subtitle="Bacheca asincrona · Post, annunci e domande (detta con Shift Destro, supporta LaTeX $...$)",
            theme_key=theme_key,
            is_dark=is_dark,
            palette=palette,
            parent=parent,
        )
        self._posts: List[Dict[str, Any]] = []
        self._expanded_comments_for: set[str] = set()
        self._reply_target_post_id: str = ""
        self._editing_post_id: str = ""

        self._btn_toggle_composer = QPushButton(" Nuovo Post")
        self._btn_toggle_composer.setObjectName("PrimaryBtn")
        self._btn_toggle_composer.setFixedHeight(34)
        self._btn_toggle_composer.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_toggle_composer.clicked.connect(self._toggle_composer)
        self._header_actions.insertWidget(0, self._btn_toggle_composer)

        # Search fissa fuori da QScrollArea
        self.search_input = QLineEdit()
        self.search_input.setMinimumHeight(36)
        self.search_input.setPlaceholderText("Cerca nei post per titolo, testo, autore o tag...")
        self.search_input.textChanged.connect(self._render_posts)
        self._top_controls_box.addWidget(self.search_input)

        # Composer fisso sopra QScrollArea
        self._composer_frame = QFrame()
        self._composer_frame.setObjectName("FGComposerCard")
        comp_lay = QVBoxLayout(self._composer_frame)
        comp_lay.setContentsMargins(14, 12, 14, 12)
        comp_lay.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.post_title_input = QLineEdit()
        self.post_title_input.setMinimumHeight(36)
        self.post_title_input.setPlaceholderText("Titolo del post o dell'avviso...")
        row1.addWidget(self.post_title_input, 1)

        self.post_tag_combo = QComboBox()
        self.post_tag_combo.setMinimumHeight(36)
        self.post_tag_combo.addItems(self._TAGS)
        row1.addWidget(self.post_tag_combo)
        comp_lay.addLayout(row1)

        self.post_body_input = QTextEdit()
        self.post_body_input.setMinimumHeight(110)
        self.post_body_input.setPlaceholderText(
            "Scrivi o detta con Shift Destro... Supporta **grassetto**, `codice` e formule LaTeX $E=mc^2$."
        )
        comp_lay.addWidget(self.post_body_input)

        comp_foot = QHBoxLayout()
        comp_foot.addStretch(1)
        self._btn_cancel_post = QPushButton("Annulla")
        self._btn_cancel_post.setMinimumHeight(34)
        self._btn_cancel_post.clicked.connect(self._cancel_composer)
        comp_foot.addWidget(self._btn_cancel_post)

        self._btn_submit_post = QPushButton("Pubblica Post")
        self._btn_submit_post.setObjectName("PrimaryBtn")
        self._btn_submit_post.setMinimumHeight(34)
        self._btn_submit_post.clicked.connect(self._submit_post)
        comp_foot.addWidget(self._btn_submit_post)
        comp_lay.addLayout(comp_foot)

        self._composer_frame.setVisible(False)
        self._top_controls_box.addWidget(self._composer_frame)

        # Barra risposta fissa fuori da QScrollArea (sotto QScrollArea)
        self._reply_frame = QFrame()
        self._reply_frame.setObjectName("FGReplyBar")
        rep_lay = QHBoxLayout(self._reply_frame)
        rep_lay.setContentsMargins(12, 8, 12, 8)
        rep_lay.setSpacing(8)
        self._reply_lbl = QLabel("Risposta:")
        self._reply_lbl.setWordWrap(True)
        rep_lay.addWidget(self._reply_lbl)

        self.reply_input = QLineEdit()
        self.reply_input.setMinimumHeight(36)
        self.reply_input.setPlaceholderText("Scrivi un commento (anche con Shift Destro)...")
        self.reply_input.returnPressed.connect(self._submit_reply)
        rep_lay.addWidget(self.reply_input, 1)

        self._btn_send_reply = QPushButton("Invia")
        self._btn_send_reply.setObjectName("PrimaryBtn")
        self._btn_send_reply.setMinimumHeight(36)
        self._btn_send_reply.clicked.connect(self._submit_reply)
        rep_lay.addWidget(self._btn_send_reply)

        self._btn_close_reply = QPushButton("✕")
        self._btn_close_reply.setFixedSize(32, 32)
        self._btn_close_reply.clicked.connect(self._close_reply_bar)
        rep_lay.addWidget(self._btn_close_reply)

        self._reply_frame.setVisible(False)
        self._bottom_box.addWidget(self._reply_frame)

        self.set_theme(theme_key, self._palette, is_dark)

    def _restyle_subwidgets(self):
        card_bg = self._palette.get("card_bg") or ("#181F2E" if self._is_dark else "#FFFFFF")
        border = self._palette.get("card_border") or ("#2A3346" if self._is_dark else "#CBD5E1")
        inp_bg = self._palette.get("input_bg") or ("#0F172A" if self._is_dark else "#F8FAFC")
        fg = self._palette.get("text") or ("#E2E8F0" if self._is_dark else "#1E293B")
        sub = self._palette.get("subtitle") or "#94A3B8"
        self._composer_frame.setStyleSheet(
            f"QFrame#FGComposerCard {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )
        self._reply_frame.setStyleSheet(
            f"QFrame#FGReplyBar {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )
        self._reply_lbl.setStyleSheet(f"color: {sub}; font-size: 12px; font-weight: 600; background: transparent;")
        edit_css = f"background-color: {inp_bg}; color: {fg}; border: 1px solid {border}; border-radius: 8px; padding: 6px 10px;"
        self.search_input.setStyleSheet(edit_css)
        self.post_title_input.setStyleSheet(edit_css)
        self.post_body_input.setStyleSheet(edit_css)
        self.reply_input.setStyleSheet(edit_css)
        self._btn_toggle_composer.setIcon(get_icon("plus", theme_key=self._theme_key, role="on_accent", size=14))
        self._render_posts()

    def _can_edit_post(self, post: Dict[str, Any]) -> bool:
        if self._is_admin:
            return True
        cur = (self._current_author or "").strip().lower()
        aut = (post.get("author_name") or "").strip().lower()
        return bool(cur and aut and cur == aut)

    def _toggle_composer(self):
        if not self._can_write and not self._editing_post_id:
            QMessageBox.information(self, "Canale in sola lettura", "Solo gli Amministratori possono pubblicare in questo canale.")
            return
        if self._editing_post_id:
            self._editing_post_id = ""
            self.post_title_input.clear()
            self.post_body_input.clear()
            self.post_tag_combo.setCurrentIndex(0)
            self._btn_submit_post.setText("Pubblica Post")
            self._composer_frame.setVisible(True)
            self.post_title_input.setFocus()
            return
        vis = not self._composer_frame.isVisible()
        self._btn_submit_post.setText("Pubblica Post")
        self._composer_frame.setVisible(vis)
        if vis:
            self.post_title_input.setFocus()

    def _start_edit_post(self, post: Dict[str, Any]):
        pid = str(post.get("id") or "")
        if not pid or not self._can_edit_post(post):
            return
        self._editing_post_id = pid
        self.post_title_input.setText(str(post.get("title") or ""))
        self.post_body_input.setPlainText(str(post.get("body") or ""))
        tag_val = str(post.get("tag") or "Discussione")
        t_idx = self.post_tag_combo.findText(tag_val)
        self.post_tag_combo.setCurrentIndex(t_idx if t_idx >= 0 else 0)
        self._btn_submit_post.setText("Salva Modifiche")
        self._composer_frame.setVisible(True)
        self.post_title_input.setFocus()

    def _cancel_composer(self):
        self._editing_post_id = ""
        self.post_title_input.clear()
        self.post_body_input.clear()
        self.post_tag_combo.setCurrentIndex(0)
        self._btn_submit_post.setText("Pubblica Post")
        self._composer_frame.setVisible(False)

    def _submit_post(self):
        title = self.post_title_input.text().strip()
        body = self.post_body_input.toPlainText().strip()
        tag = self.post_tag_combo.currentText().strip() or "Discussione"
        if not title and not body:
            QMessageBox.information(self, "Nuovo Post", "Inserisci almeno un titolo o un contenuto.")
            return
        edit_pid = self._editing_post_id
        self._editing_post_id = ""
        self.post_title_input.clear()
        self.post_body_input.clear()
        self.post_tag_combo.setCurrentIndex(0)
        self._btn_submit_post.setText("Pubblica Post")
        self._composer_frame.setVisible(False)
        if edit_pid:
            self.editPostRequested.emit(edit_pid, title, body, tag)
        else:
            self.createPostRequested.emit(title, body, tag)

    def _open_reply_bar(self, post: Dict[str, Any]):
        pid = str(post.get("id") or "")
        if not pid:
            return
        self._reply_target_post_id = pid
        self._expanded_comments_for.add(pid)
        ptitle = (post.get("title") or "Post")[:36]
        self._reply_lbl.setText(f"Commenta «{ptitle}»:")
        self._reply_frame.setVisible(True)
        self.reply_input.setFocus()
        self._render_posts()

    def _close_reply_bar(self):
        self._reply_target_post_id = ""
        self._reply_frame.setVisible(False)

    def _submit_reply(self):
        pid = self._reply_target_post_id
        body = self.reply_input.text().strip()
        if not pid or not body:
            return
        self.reply_input.clear()
        self._reply_frame.setVisible(False)
        self._reply_target_post_id = ""
        self.addCommentRequested.emit(pid, body)

    def mark_post_comments_expanded(self, post_id: str):
        if post_id:
            self._expanded_comments_for.add(str(post_id))

    def set_loading(self, channel_meta: Optional[Dict[str, Any]], group_rec: Optional[Dict[str, Any]]):
        self._apply_header_meta(group_rec, channel_meta)
        self._posts = []
        self._clear_cards()
        sk = SkeletonFeedPlaceholder(
            count=3,
            variant="card",
            message="Sincronizzazione bacheca del canale in corso...",
            is_dark=self._is_dark,
            accent_hex=self._accent_hex(),
            parent=self._scroll_container,
        )
        sk.set_theme(self._is_dark, self._accent_hex(), self._palette.get("subtitle"))
        self._scroll_vbox.addWidget(sk)
        self._finish_cards_stretch()

    def populate(
        self,
        group_rec: Dict[str, Any],
        channel_meta: Dict[str, Any],
        posts: List[Dict[str, Any]],
        is_admin: bool,
        can_write: bool,
        current_author: str = "",
        permissions: Optional[Dict[str, bool]] = None,
    ):
        self._is_admin = bool(is_admin)
        self._can_write = bool(can_write)
        self._current_author = current_author
        self._permissions = dict(permissions or DEFAULT_GROUP_PERMISSIONS)
        self._apply_header_meta(group_rec, channel_meta)
        self._btn_toggle_composer.setVisible(self._can_write)
        self._posts = list(posts or [])
        self._render_posts()

    def _render_posts(self):
        self._clear_cards()
        sq = self.search_input.text().strip().lower()
        filtered = []
        for p in self._posts:
            hay = f"{p.get('title','')} {p.get('body','')} {p.get('author_name','')} {p.get('tag','')}".lower()
            if not sq or sq in hay:
                filtered.append(p)

        if not filtered:
            msg = "Nessun post trovato." if sq else "Nessun post ancora pubblicato in questo canale.\nClicca 'Nuovo Post' per iniziare."
            self._add_empty_notice(msg)
            self._finish_cards_stretch()
            return

        card_bg = self._palette.get("card_bg") or ("#181F2E" if self._is_dark else "#FFFFFF")
        border = self._palette.get("card_border") or ("#2A3346" if self._is_dark else "#CBD5E1")
        title_col = self._palette.get("title") or ("#F8FAFC" if self._is_dark else "#0F172A")
        fg = self._palette.get("text") or ("#E2E8F0" if self._is_dark else "#1E293B")
        sub = self._palette.get("subtitle") or "#94A3B8"
        accent = self._accent_hex()

        for post in filtered:
            pid = str(post.get("id") or "")
            is_pinned = bool(post.get("is_pinned"))
            is_pending = bool(post.get("_pending"))
            card = QFrame()
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            if is_pending:
                card.setStyleSheet(
                    f"QFrame {{ background-color: {card_bg}; border: 1px dashed {_rgba(accent, 0.72)}; border-radius: 10px; }}"
                )
            else:
                card_border = _rgba(accent, 0.65) if is_pinned else border
                card.setStyleSheet(
                    f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_border}; border-radius: 10px; }}"
                )
            clay = QVBoxLayout(card)
            clay.setContentsMargins(14, 12, 14, 12)
            clay.setSpacing(6)

            meta_row = QHBoxLayout()
            meta_row.setSpacing(6)
            if is_pending:
                pend_lbl = QLabel("Salvataggio...")
                pend_lbl.setStyleSheet(
                    f"background-color: {_rgba(accent, 0.20)}; color: {accent}; border: 1px solid {_rgba(accent, 0.45)}; "
                    "border-radius: 5px; font-size: 10.5px; font-weight: 700; padding: 2px 7px;"
                )
                meta_row.addWidget(pend_lbl)
            elif is_pinned:
                pin_lbl = QLabel("FISSATO")
                pin_lbl.setStyleSheet(
                    f"background-color: {_rgba(accent, 0.22)}; color: {accent}; border: 1px solid {_rgba(accent, 0.45)}; "
                    "border-radius: 5px; font-size: 10.5px; font-weight: 700; padding: 2px 6px;"
                )
                meta_row.addWidget(pin_lbl)

            tag_txt = (post.get("tag") or "Discussione").strip()
            tag_lbl = QLabel(tag_txt)
            tag_lbl.setStyleSheet(
                f"background-color: {_rgba('#64748B', 0.18)}; color: {title_col}; border: none; "
                "border-radius: 5px; font-size: 11px; font-weight: 600; padding: 2px 8px;"
            )
            meta_row.addWidget(tag_lbl)

            ts_txt = "Invio in corso" if is_pending else _short_utc_label(post.get("created_at_utc") or "")
            edited_mark = " · modificato" if (not is_pending and post.get("edited_at_utc")) else ""
            auth_txt = f"{post.get('author_name') or 'Membro'} · {ts_txt}".strip(" ·") + edited_mark
            auth_lbl = QLabel(auth_txt)
            auth_lbl.setWordWrap(True)
            auth_lbl.setStyleSheet(f"color: {sub}; font-size: 11.5px; border: none; background: transparent;")
            meta_row.addWidget(auth_lbl, 1)
            clay.addLayout(meta_row)

            t_lbl = QLabel(post.get("title") or "Post")
            t_lbl.setWordWrap(True)
            t_lbl.setStyleSheet(f"color: {title_col}; font-size: 14.5px; font-weight: 700; border: none; background: transparent;")
            clay.addWidget(t_lbl)

            body_raw = post.get("body") or ""
            if body_raw:
                b_lbl = QLabel(_render_rich_body_html(body_raw, accent, self._is_dark))
                b_lbl.setTextFormat(Qt.TextFormat.RichText)
                b_lbl.setWordWrap(True)
                b_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                b_lbl.setStyleSheet(f"color: {fg}; font-size: 13px; border: none; background: transparent; padding-top: 2px;")
                clay.addWidget(b_lbl)

            cmts = post.get("comments") or []
            if pid in self._expanded_comments_for and cmts:
                cmt_box = QFrame()
                cmt_box.setStyleSheet(
                    f"QFrame {{ background-color: {_rgba('#64748B', 0.08)}; border-left: 2px solid {accent}; "
                    "border-top: none; border-right: none; border-bottom: none; border-radius: 4px; }}"
                )
                cbox_lay = QVBoxLayout(cmt_box)
                cbox_lay.setContentsMargins(10, 6, 10, 6)
                cbox_lay.setSpacing(5)
                for cmt in cmts:
                    cmt_ts = "invio..." if cmt.get("_pending") else _short_utc_label(cmt.get("created_at_utc") or "")
                    c_lbl = QLabel(
                        f"<b>{html.escape(cmt.get('author_name') or 'Membro')}</b> "
                        f"<span style='color:{sub}; font-size:11px;'>({cmt_ts})</span>: "
                        + _render_rich_body_html(cmt.get("body") or "", accent, self._is_dark)
                    )
                    c_lbl.setTextFormat(Qt.TextFormat.RichText)
                    c_lbl.setWordWrap(True)
                    c_lbl.setStyleSheet(f"color: {fg}; font-size: 12px; border: none; background: transparent;")
                    cbox_lay.addWidget(c_lbl)
                clay.addWidget(cmt_box)

            if is_pending:
                clay.addWidget(ShimmerSkeletonWidget(variant="bar", is_dark=self._is_dark, accent_hex=accent, parent=card))
            else:
                foot = QHBoxLayout()
                foot.setSpacing(6)
                btn_cmt = QPushButton(f" Commenta ({len(cmts)})")
                btn_cmt.setObjectName("NKToolbarPill")
                btn_cmt.setFixedHeight(28)
                btn_cmt.setIcon(get_icon("chat_text", theme_key=self._theme_key, role="text", size=13))
                btn_cmt.clicked.connect(lambda _c=False, p_obj=post: self._open_reply_bar(p_obj))
                foot.addWidget(btn_cmt)

                if cmts:
                    is_exp = pid in self._expanded_comments_for
                    btn_tog = QPushButton("Nascondi commenti" if is_exp else "Mostra commenti")
                    btn_tog.setObjectName("NKToolbarPill")
                    btn_tog.setFixedHeight(28)
                    btn_tog.clicked.connect(lambda _c=False, target_pid=pid: self._toggle_comments_view(target_pid))
                    foot.addWidget(btn_tog)

                foot.addStretch(1)

                if self._can_edit_post(post):
                    btn_edit = QPushButton("Modifica")
                    btn_edit.setObjectName("NKToolbarPill")
                    btn_edit.setFixedHeight(28)
                    btn_edit.setIcon(get_icon("edit", theme_key=self._theme_key, role="text", size=13))
                    btn_edit.clicked.connect(lambda _c=False, p_obj=post: self._start_edit_post(p_obj))
                    foot.addWidget(btn_edit)

                if self._is_admin:
                    btn_pin = QPushButton("Sblocca" if is_pinned else "Fissa")
                    btn_pin.setObjectName("NKToolbarPill")
                    btn_pin.setFixedHeight(28)
                    btn_pin.setIcon(get_icon("pin_fill" if is_pinned else "pin", theme_key=self._theme_key, role="accent", size=13))
                    btn_pin.clicked.connect(lambda _c=False, target_pid=pid: self.togglePinPostRequested.emit(target_pid))
                    foot.addWidget(btn_pin)

                if self._can_delete_entry(post):
                    btn_del = QPushButton("Elimina")
                    btn_del.setObjectName("NKToolbarPill")
                    btn_del.setFixedHeight(28)
                    btn_del.setIcon(get_icon("trash", theme_key=self._theme_key, role="danger", size=13))
                    btn_del.clicked.connect(lambda _c=False, target_pid=pid: self.deletePostRequested.emit(target_pid))
                    foot.addWidget(btn_del)

                clay.addLayout(foot)
            self._scroll_vbox.addWidget(card)

        self._finish_cards_stretch()

    def _toggle_comments_view(self, post_id: str):
        if post_id in self._expanded_comments_for:
            self._expanded_comments_for.discard(post_id)
        else:
            self._expanded_comments_for.add(post_id)
        self._render_posts()


# ==============================================================================
# 2. CANALE ORARI & SCADENZE (schedule) -> IMPORT IN FLOWTIME
# ==============================================================================
class GroupScheduleChannelWidget(_BaseChannelWidget):
    """Orario settimanale condiviso, scadenze/esami/riunioni ed export in FlowTime."""

    addScheduleItemRequested = pyqtSignal(dict)
    deleteScheduleItemRequested = pyqtSignal(str)
    importItemToFlowTimeRequested = pyqtSignal(dict)
    importAllToFlowTimeRequested = pyqtSignal(list)

    def __init__(self, theme_key: str = "obsidian", is_dark: bool = True, palette: Optional[Dict[str, str]] = None, parent: Optional[QWidget] = None):
        super().__init__(
            icon_name="calendar",
            default_subtitle="Orari ricorrenti, esami e scadenze condivise · Importa in un click su FlowTime",
            theme_key=theme_key,
            is_dark=is_dark,
            palette=palette,
            parent=parent,
        )
        self._items: List[Dict[str, Any]] = []

        self._btn_import_all = QPushButton(" Importa tutto in FlowTime")
        self._btn_import_all.setObjectName("NKToolbarPill")
        self._btn_import_all.setFixedHeight(34)
        self._btn_import_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_import_all.clicked.connect(self._on_import_all)
        self._header_actions.insertWidget(0, self._btn_import_all)

        self._btn_toggle_form = QPushButton(" Aggiungi")
        self._btn_toggle_form.setObjectName("PrimaryBtn")
        self._btn_toggle_form.setFixedHeight(34)
        self._btn_toggle_form.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_toggle_form.clicked.connect(self._toggle_form)
        self._header_actions.insertWidget(0, self._btn_toggle_form)

        # Quick-Add fisso sopra QScrollArea
        self._form_frame = QFrame()
        self._form_frame.setObjectName("FGScheduleForm")
        flay = QVBoxLayout(self._form_frame)
        flay.setContentsMargins(14, 12, 14, 12)
        flay.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.entry_type_combo = QComboBox()
        self.entry_type_combo.setMinimumHeight(36)
        self.entry_type_combo.addItem("Orario Ricorrente (settimanale)", "recurring")
        self.entry_type_combo.addItem("Scadenza / Esame / Appuntamento", "deadline")
        self.entry_type_combo.currentIndexChanged.connect(self._sync_date_or_weekday_fields)
        row1.addWidget(self.entry_type_combo)

        self.sched_title_input = QLineEdit()
        self.sched_title_input.setMinimumHeight(36)
        self.sched_title_input.setPlaceholderText("Es. Lezione Analisi 2, Riunione Sprint, Appello Estivo...")
        row1.addWidget(self.sched_title_input, 1)
        flay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.weekday_combo = QComboBox()
        self.weekday_combo.setMinimumHeight(36)
        for idx, dname in enumerate(_WEEKDAY_NAMES):
            self.weekday_combo.addItem(dname, idx)
        row2.addWidget(self.weekday_combo)

        self.date_edit = QDateEdit()
        self.date_edit.setMinimumHeight(36)
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_edit.setDate(QDate.currentDate())
        self.date_edit.setVisible(False)
        row2.addWidget(self.date_edit)

        self.start_time_input = QLineEdit("09:00")
        self.start_time_input.setMinimumHeight(36)
        self.start_time_input.setMaximumWidth(96)
        self.start_time_input.setPlaceholderText("HH:MM")
        row2.addWidget(self.start_time_input)

        self.duration_spin = QSpinBox()
        self.duration_spin.setMinimumHeight(36)
        self.duration_spin.setRange(15, 480)
        self.duration_spin.setSingleStep(15)
        self.duration_spin.setValue(90)
        self.duration_spin.setSuffix(" min")
        row2.addWidget(self.duration_spin)

        self.location_input = QLineEdit()
        self.location_input.setMinimumHeight(36)
        self.location_input.setPlaceholderText("Aula / Link Meet / Luogo...")
        row2.addWidget(self.location_input, 1)
        flay.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.notes_input = QLineEdit()
        self.notes_input.setMinimumHeight(36)
        self.notes_input.setPlaceholderText("Note opzionali (es. Docente, argomenti, modalità)...")
        row3.addWidget(self.notes_input, 1)

        btn_cancel = QPushButton("Annulla")
        btn_cancel.setMinimumHeight(36)
        btn_cancel.clicked.connect(lambda: self._form_frame.setVisible(False))
        row3.addWidget(btn_cancel)

        self._btn_save_sched = QPushButton("Salva Voce")
        self._btn_save_sched.setObjectName("PrimaryBtn")
        self._btn_save_sched.setMinimumHeight(36)
        self._btn_save_sched.clicked.connect(self._submit_item)
        row3.addWidget(self._btn_save_sched)
        flay.addLayout(row3)

        self._form_frame.setVisible(False)
        self._top_controls_box.addWidget(self._form_frame)
        self.set_theme(theme_key, self._palette, is_dark)

    def _restyle_subwidgets(self):
        card_bg = self._palette.get("card_bg") or ("#181F2E" if self._is_dark else "#FFFFFF")
        border = self._palette.get("card_border") or ("#2A3346" if self._is_dark else "#CBD5E1")
        inp_bg = self._palette.get("input_bg") or ("#0F172A" if self._is_dark else "#F8FAFC")
        fg = self._palette.get("text") or ("#E2E8F0" if self._is_dark else "#1E293B")
        self._form_frame.setStyleSheet(
            f"QFrame#FGScheduleForm {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )
        edit_css = f"background-color: {inp_bg}; color: {fg}; border: 1px solid {border}; border-radius: 8px; padding: 6px 10px;"
        for w in (self.sched_title_input, self.start_time_input, self.location_input, self.notes_input):
            w.setStyleSheet(edit_css)
        self._btn_toggle_form.setIcon(get_icon("plus", theme_key=self._theme_key, role="on_accent", size=14))
        self._btn_import_all.setIcon(get_icon("calendar", theme_key=self._theme_key, role="accent", size=14))
        self._render_items()

    def _sync_date_or_weekday_fields(self):
        is_deadline = (self.entry_type_combo.currentData() == "deadline")
        self.weekday_combo.setVisible(not is_deadline)
        self.date_edit.setVisible(is_deadline)

    def _toggle_form(self):
        if not self._can_write:
            QMessageBox.information(self, "Canale in sola lettura", "Solo gli Amministratori possono aggiungere voci in questo canale.")
            return
        vis = not self._form_frame.isVisible()
        self._form_frame.setVisible(vis)
        if vis:
            self.sched_title_input.setFocus()

    def _submit_item(self):
        title = self.sched_title_input.text().strip()
        if not title:
            QMessageBox.information(self, "Orari & Scadenze", "Inserisci un titolo.")
            return
        etype = str(self.entry_type_combo.currentData() or "recurring")
        payload = {
            "title": title,
            "entry_type": etype,
            "weekday": int(self.weekday_combo.currentData() or 0),
            "date_str": self.date_edit.date().toString("yyyy-MM-dd") if etype == "deadline" else "",
            "start_time": self.start_time_input.text().strip() or "09:00",
            "duration_minutes": int(self.duration_spin.value()),
            "location": self.location_input.text().strip(),
            "notes": self.notes_input.text().strip(),
        }
        self.sched_title_input.clear()
        self.location_input.clear()
        self.notes_input.clear()
        self._form_frame.setVisible(False)
        self.addScheduleItemRequested.emit(payload)

    def _on_import_all(self):
        if not self._items:
            QMessageBox.information(self, "FlowTime", "Non ci sono orari o scadenze da importare in questo canale.")
            return
        self.importAllToFlowTimeRequested.emit(list(self._items))

    def set_loading(self, channel_meta: Optional[Dict[str, Any]], group_rec: Optional[Dict[str, Any]]):
        self._apply_header_meta(group_rec, channel_meta)
        self._items = []
        self._clear_cards()
        sk = SkeletonFeedPlaceholder(
            count=4,
            variant="row",
            message="Sincronizzazione orari e scadenze...",
            is_dark=self._is_dark,
            accent_hex=self._accent_hex(),
            parent=self._scroll_container,
        )
        sk.set_theme(self._is_dark, self._accent_hex(), self._palette.get("subtitle"))
        self._scroll_vbox.addWidget(sk)
        self._finish_cards_stretch()

    def populate(
        self,
        group_rec: Dict[str, Any],
        channel_meta: Dict[str, Any],
        items: List[Dict[str, Any]],
        is_admin: bool,
        can_write: bool,
        current_author: str = "",
        permissions: Optional[Dict[str, bool]] = None,
    ):
        self._is_admin = bool(is_admin)
        self._can_write = bool(can_write)
        self._current_author = current_author
        self._permissions = dict(permissions or DEFAULT_GROUP_PERMISSIONS)
        self._apply_header_meta(group_rec, channel_meta)
        self._btn_toggle_form.setVisible(self._can_write)
        self._items = list(items or [])
        self._btn_import_all.setEnabled(bool(self._items))
        self._render_items()

    def _render_items(self):
        self._clear_cards()
        if not self._items:
            self._add_empty_notice("Nessun orario o scadenza inserita.\nUsa '+ Aggiungi' per condividere lezioni, riunioni o appelli.")
            self._finish_cards_stretch()
            return

        recurring = [x for x in self._items if x.get("entry_type") == "recurring"]
        deadlines = [x for x in self._items if x.get("entry_type") != "recurring"]
        if recurring:
            self._render_section("ORARIO SETTIMANALE & RICORRENZE", recurring, is_recurring=True)
        if deadlines:
            self._render_section("SCADENZE, ESAMI & APPUNTAMENTI", deadlines, is_recurring=False)
        self._finish_cards_stretch()

    def _render_section(self, heading: str, rows: List[Dict[str, Any]], is_recurring: bool):
        card_bg = self._palette.get("card_bg") or ("#181F2E" if self._is_dark else "#FFFFFF")
        border = self._palette.get("card_border") or ("#2A3346" if self._is_dark else "#CBD5E1")
        title_col = self._palette.get("title") or ("#F8FAFC" if self._is_dark else "#0F172A")
        sub = self._palette.get("subtitle") or "#94A3B8"
        accent = self._accent_hex()

        sec_lbl = QLabel(heading)
        sec_lbl.setWordWrap(True)
        sec_lbl.setStyleSheet(f"color: {sub}; font-size: 11px; font-weight: 700; padding-top: 6px; background: transparent;")
        self._scroll_vbox.addWidget(sec_lbl)

        today = date.today()
        for item in rows:
            iid = str(item.get("id") or "")
            is_pending = bool(item.get("_pending"))
            card = QFrame()
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            card.setStyleSheet(
                f"QFrame {{ background-color: {card_bg}; border: 1px dashed {_rgba(accent, 0.72)}; border-radius: 10px; }}"
                if is_pending
                else f"QFrame {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
            )
            lay = QHBoxLayout(card)
            lay.setContentsMargins(14, 10, 14, 10)
            lay.setSpacing(10)

            if is_recurring:
                w_idx = max(0, min(6, int(item.get("weekday", 0))))
                pill_txt = f"{_WEEKDAY_NAMES[w_idx][:3].upper()} · {item.get('start_time') or '09:00'}"
                pill_col = accent
            else:
                d_str = (item.get("date_str") or "").strip()
                cd_txt = d_str
                pill_col = "#F59E0B"
                try:
                    d_obj = date.fromisoformat(d_str)
                    delta = (d_obj - today).days
                    if delta == 0:
                        cd_txt = f"{d_str} · Oggi"
                        pill_col = "#EF4444"
                    elif delta > 0:
                        cd_txt = f"{d_str} · tra {delta}g"
                    else:
                        cd_txt = f"{d_str} · passata"
                        pill_col = "#64748B"
                except Exception:
                    pass
                pill_txt = f"{cd_txt} · {item.get('start_time') or ''}".strip(" ·")

            pill = QLabel(pill_txt)
            pill.setStyleSheet(
                f"background-color: {_rgba(pill_col, 0.16)}; color: {pill_col}; "
                f"border: 1px solid {_rgba(pill_col, 0.40)}; border-radius: 6px; "
                "font-size: 11.5px; font-weight: 700; padding: 4px 8px;"
            )
            lay.addWidget(pill, 0, Qt.AlignmentFlag.AlignTop)

            info_col = QVBoxLayout()
            info_col.setContentsMargins(0, 0, 0, 0)
            info_col.setSpacing(3)
            t_lbl = QLabel(item.get("title") or "Impegno")
            t_lbl.setWordWrap(True)
            t_lbl.setStyleSheet(f"color: {title_col}; font-size: 13.5px; font-weight: 700; border: none; background: transparent;")
            info_col.addWidget(t_lbl)

            sub_parts = [f"{int(item.get('duration_minutes') or 60)} min"]
            if item.get("location"):
                sub_parts.append(str(item["location"]))
            if item.get("notes"):
                sub_parts.append(str(item["notes"]))
            sub_lbl = QLabel(" · ".join(sub_parts))
            sub_lbl.setWordWrap(True)
            sub_lbl.setStyleSheet(f"color: {sub}; font-size: 12px; border: none; background: transparent;")
            info_col.addWidget(sub_lbl)
            if is_pending:
                info_col.addWidget(ShimmerSkeletonWidget(variant="bar", is_dark=self._is_dark, accent_hex=accent, parent=card))
            lay.addLayout(info_col, 1)

            if is_pending:
                pend_pill = QLabel("Salvataggio...")
                pend_pill.setStyleSheet(
                    f"background-color: {_rgba(accent, 0.18)}; color: {accent}; border: 1px solid {_rgba(accent, 0.42)}; "
                    "border-radius: 6px; font-size: 11px; font-weight: 700; padding: 4px 8px;"
                )
                lay.addWidget(pend_pill, 0, Qt.AlignmentFlag.AlignVCenter)
            else:
                btn_imp = QPushButton(" Importa in FlowTime")
                btn_imp.setObjectName("NKToolbarPill")
                btn_imp.setFixedHeight(30)
                btn_imp.setIcon(get_icon("calendar", theme_key=self._theme_key, role="accent", size=13))
                btn_imp.clicked.connect(lambda _c=False, obj=item: self.importItemToFlowTimeRequested.emit(obj))
                lay.addWidget(btn_imp, 0, Qt.AlignmentFlag.AlignVCenter)

                if self._can_delete_entry(item):
                    btn_del = QPushButton()
                    btn_del.setObjectName("NKToolbarPill")
                    btn_del.setFixedSize(30, 30)
                    btn_del.setIcon(get_icon("trash", theme_key=self._theme_key, role="danger", size=13))
                    btn_del.setToolTip("Elimina voce")
                    btn_del.clicked.connect(lambda _c=False, target_id=iid: self.deleteScheduleItemRequested.emit(target_id))
                    lay.addWidget(btn_del, 0, Qt.AlignmentFlag.AlignVCenter)

            self._scroll_vbox.addWidget(card)


# ==============================================================================
# 3. CANALE FONTI & MATERIALI (resources)
# ==============================================================================
class GroupResourcesChannelWidget(_BaseChannelWidget):
    """Raccolta curata di link, PDF, dispense e repository con azione 'Chiedi a Whis'."""

    addResourceRequested = pyqtSignal(dict)
    deleteResourceRequested = pyqtSignal(str)
    askWhisAboutResourceRequested = pyqtSignal(dict)

    _CATEGORIES = ["Slide / PDF", "Link Web", "Libro / Dispensa", "Video", "Repository / Codice", "Altro"]

    def __init__(self, theme_key: str = "obsidian", is_dark: bool = True, palette: Optional[Dict[str, str]] = None, parent: Optional[QWidget] = None):
        super().__init__(
            icon_name="bookmark",
            default_subtitle="Fonti verificate, slide, link utili e dispense · Apri o chiedi a Whis",
            theme_key=theme_key,
            is_dark=is_dark,
            palette=palette,
            parent=parent,
        )
        self._items: List[Dict[str, Any]] = []

        self._btn_toggle_form = QPushButton(" Aggiungi Fonte")
        self._btn_toggle_form.setObjectName("PrimaryBtn")
        self._btn_toggle_form.setFixedHeight(34)
        self._btn_toggle_form.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_toggle_form.clicked.connect(self._toggle_form)
        self._header_actions.insertWidget(0, self._btn_toggle_form)

        self.search_input = QLineEdit()
        self.search_input.setMinimumHeight(36)
        self.search_input.setPlaceholderText("Cerca nelle fonti per titolo, URL o categoria...")
        self.search_input.textChanged.connect(self._render_resources)
        self._top_controls_box.addWidget(self.search_input)

        # Form rapido fisso fuori da QScrollArea
        self._form_frame = QFrame()
        self._form_frame.setObjectName("FGResourceForm")
        flay = QVBoxLayout(self._form_frame)
        flay.setContentsMargins(14, 12, 14, 12)
        flay.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.res_title_input = QLineEdit()
        self.res_title_input.setMinimumHeight(36)
        self.res_title_input.setPlaceholderText("Titolo risorsa (es. Dispense Capitolo 3, Docs API)...")
        row1.addWidget(self.res_title_input, 1)

        self.res_cat_combo = QComboBox()
        self.res_cat_combo.setMinimumHeight(36)
        self.res_cat_combo.addItems(self._CATEGORIES)
        row1.addWidget(self.res_cat_combo)
        flay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.res_url_input = QLineEdit()
        self.res_url_input.setMinimumHeight(36)
        self.res_url_input.setPlaceholderText("https://... oppure percorso file condiviso")
        row2.addWidget(self.res_url_input, 1)

        self.res_desc_input = QLineEdit()
        self.res_desc_input.setMinimumHeight(36)
        self.res_desc_input.setPlaceholderText("Breve descrizione (opzionale)...")
        row2.addWidget(self.res_desc_input, 1)
        flay.addLayout(row2)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_cancel = QPushButton("Annulla")
        btn_cancel.setMinimumHeight(34)
        btn_cancel.clicked.connect(lambda: self._form_frame.setVisible(False))
        foot.addWidget(btn_cancel)

        self._btn_save_res = QPushButton("Salva Fonte")
        self._btn_save_res.setObjectName("PrimaryBtn")
        self._btn_save_res.setMinimumHeight(34)
        self._btn_save_res.clicked.connect(self._submit_resource)
        foot.addWidget(self._btn_save_res)
        flay.addLayout(foot)

        self._form_frame.setVisible(False)
        self._top_controls_box.addWidget(self._form_frame)
        self.set_theme(theme_key, self._palette, is_dark)

    def _restyle_subwidgets(self):
        card_bg = self._palette.get("card_bg") or ("#181F2E" if self._is_dark else "#FFFFFF")
        border = self._palette.get("card_border") or ("#2A3346" if self._is_dark else "#CBD5E1")
        inp_bg = self._palette.get("input_bg") or ("#0F172A" if self._is_dark else "#F8FAFC")
        fg = self._palette.get("text") or ("#E2E8F0" if self._is_dark else "#1E293B")
        self._form_frame.setStyleSheet(
            f"QFrame#FGResourceForm {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )
        edit_css = f"background-color: {inp_bg}; color: {fg}; border: 1px solid {border}; border-radius: 8px; padding: 6px 10px;"
        for w in (self.search_input, self.res_title_input, self.res_url_input, self.res_desc_input):
            w.setStyleSheet(edit_css)
        self._btn_toggle_form.setIcon(get_icon("plus", theme_key=self._theme_key, role="on_accent", size=14))
        self._render_resources()

    def _toggle_form(self):
        if not self._can_write:
            QMessageBox.information(self, "Canale in sola lettura", "Solo gli Amministratori possono aggiungere fonti in questo canale.")
            return
        vis = not self._form_frame.isVisible()
        self._form_frame.setVisible(vis)
        if vis:
            self.res_title_input.setFocus()

    def _submit_resource(self):
        title = self.res_title_input.text().strip()
        url = self.res_url_input.text().strip()
        if not title and not url:
            QMessageBox.information(self, "Fonti & Materiali", "Inserisci almeno un titolo o un link.")
            return
        payload = {
            "title": title or url,
            "url": url,
            "category": self.res_cat_combo.currentText().strip() or "Link Web",
            "description": self.res_desc_input.text().strip(),
        }
        self.res_title_input.clear()
        self.res_url_input.clear()
        self.res_desc_input.clear()
        self._form_frame.setVisible(False)
        self.addResourceRequested.emit(payload)

    def set_loading(self, channel_meta: Optional[Dict[str, Any]], group_rec: Optional[Dict[str, Any]]):
        self._apply_header_meta(group_rec, channel_meta)
        self._items = []
        self._clear_cards()
        sk = SkeletonFeedPlaceholder(
            count=3,
            variant="card",
            message="Sincronizzazione fonti e materiali...",
            is_dark=self._is_dark,
            accent_hex=self._accent_hex(),
            parent=self._scroll_container,
        )
        sk.set_theme(self._is_dark, self._accent_hex(), self._palette.get("subtitle"))
        self._scroll_vbox.addWidget(sk)
        self._finish_cards_stretch()

    def populate(
        self,
        group_rec: Dict[str, Any],
        channel_meta: Dict[str, Any],
        items: List[Dict[str, Any]],
        is_admin: bool,
        can_write: bool,
        current_author: str = "",
        permissions: Optional[Dict[str, bool]] = None,
    ):
        self._is_admin = bool(is_admin)
        self._can_write = bool(can_write)
        self._current_author = current_author
        self._permissions = dict(permissions or DEFAULT_GROUP_PERMISSIONS)
        self._apply_header_meta(group_rec, channel_meta)
        self._btn_toggle_form.setVisible(self._can_write)
        self._items = list(items or [])
        self._render_resources()

    def _render_resources(self):
        self._clear_cards()
        sq = self.search_input.text().strip().lower()
        filtered = []
        for item in self._items:
            hay = f"{item.get('title','')} {item.get('url','')} {item.get('category','')} {item.get('description','')}".lower()
            if not sq or sq in hay:
                filtered.append(item)

        if not filtered:
            msg = "Nessuna fonte trovata." if sq else "Nessuna fonte condivisa in questo canale.\nUsa '+ Aggiungi Fonte' per salvare link, PDF o dispense."
            self._add_empty_notice(msg)
            self._finish_cards_stretch()
            return

        card_bg = self._palette.get("card_bg") or ("#181F2E" if self._is_dark else "#FFFFFF")
        border = self._palette.get("card_border") or ("#2A3346" if self._is_dark else "#CBD5E1")
        title_col = self._palette.get("title") or ("#F8FAFC" if self._is_dark else "#0F172A")
        fg = self._palette.get("text") or ("#E2E8F0" if self._is_dark else "#1E293B")
        sub = self._palette.get("subtitle") or "#94A3B8"
        accent = self._accent_hex()

        for item in filtered:
            rid = str(item.get("id") or "")
            url_str = (item.get("url") or "").strip()
            is_pending = bool(item.get("_pending"))
            card = QFrame()
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            card.setStyleSheet(
                f"QFrame {{ background-color: {card_bg}; border: 1px dashed {_rgba(accent, 0.72)}; border-radius: 10px; }}"
                if is_pending
                else f"QFrame {{ background-color: {card_bg}; border: 1px solid {border}; border-radius: 10px; }}"
            )
            clay = QVBoxLayout(card)
            clay.setContentsMargins(14, 10, 14, 10)
            clay.setSpacing(5)

            top = QHBoxLayout()
            top.setSpacing(8)
            if is_pending:
                pend_pill = QLabel("Salvataggio...")
                pend_pill.setStyleSheet(
                    f"background-color: {_rgba(accent, 0.20)}; color: {accent}; border: 1px solid {_rgba(accent, 0.45)}; "
                    "border-radius: 5px; font-size: 10.5px; font-weight: 700; padding: 2px 7px;"
                )
                top.addWidget(pend_pill)
            cat_pill = QLabel(item.get("category") or "Link Web")
            cat_pill.setStyleSheet(
                f"background-color: {_rgba(accent, 0.16)}; color: {accent}; border: 1px solid {_rgba(accent, 0.36)}; "
                "border-radius: 5px; font-size: 11px; font-weight: 700; padding: 2px 7px;"
            )
            top.addWidget(cat_pill)

            res_ts = "Invio in corso" if is_pending else _short_utc_label(item.get("created_at_utc") or "")
            auth_lbl = QLabel(f"{item.get('author_name') or 'Membro'} · {res_ts}".strip(" ·"))
            auth_lbl.setWordWrap(True)
            auth_lbl.setStyleSheet(f"color: {sub}; font-size: 11.5px; border: none; background: transparent;")
            top.addWidget(auth_lbl, 1)
            clay.addLayout(top)

            t_lbl = QLabel(item.get("title") or url_str or "Fonte")
            t_lbl.setWordWrap(True)
            t_lbl.setStyleSheet(f"color: {title_col}; font-size: 14px; font-weight: 700; border: none; background: transparent;")
            clay.addWidget(t_lbl)

            if item.get("description"):
                d_lbl = QLabel(item["description"])
                d_lbl.setWordWrap(True)
                d_lbl.setStyleSheet(f"color: {fg}; font-size: 12.5px; border: none; background: transparent;")
                clay.addWidget(d_lbl)

            if url_str:
                u_lbl = QLabel(url_str)
                u_lbl.setWordWrap(True)
                u_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                u_lbl.setStyleSheet(f"color: {accent}; font-size: 12px; border: none; background: transparent;")
                clay.addWidget(u_lbl)

            if is_pending:
                clay.addWidget(ShimmerSkeletonWidget(variant="bar", is_dark=self._is_dark, accent_hex=accent, parent=card))
            else:
                foot = QHBoxLayout()
                foot.setSpacing(6)
                if url_str:
                    btn_open = QPushButton(" Apri")
                    btn_open.setObjectName("NKToolbarPill")
                    btn_open.setFixedHeight(28)
                    btn_open.setIcon(get_icon("external_link", theme_key=self._theme_key, role="accent", size=13))
                    btn_open.clicked.connect(lambda _c=False, target_u=url_str: self._open_url_or_path(target_u))
                    foot.addWidget(btn_open)

                    btn_copy = QPushButton(" Copia")
                    btn_copy.setObjectName("NKToolbarPill")
                    btn_copy.setFixedHeight(28)
                    btn_copy.setIcon(get_icon("copy", theme_key=self._theme_key, role="text", size=13))
                    btn_copy.clicked.connect(lambda _c=False, target_u=url_str: self._copy_to_clipboard(target_u))
                    foot.addWidget(btn_copy)

                btn_whis = QPushButton(" Chiedi a Whis")
                btn_whis.setObjectName("NKToolbarPill")
                btn_whis.setFixedHeight(28)
                btn_whis.setIcon(get_icon("sparkles", theme_key=self._theme_key, role="accent", size=13))
                btn_whis.clicked.connect(lambda _c=False, obj=item: self.askWhisAboutResourceRequested.emit(obj))
                foot.addWidget(btn_whis)

                foot.addStretch(1)
                if self._can_delete_entry(item):
                    btn_del = QPushButton()
                    btn_del.setObjectName("NKToolbarPill")
                    btn_del.setFixedSize(28, 28)
                    btn_del.setIcon(get_icon("trash", theme_key=self._theme_key, role="danger", size=13))
                    btn_del.setToolTip("Elimina fonte")
                    btn_del.clicked.connect(lambda _c=False, target_id=rid: self.deleteResourceRequested.emit(target_id))
                    foot.addWidget(btn_del)

                clay.addLayout(foot)
            self._scroll_vbox.addWidget(card)

        self._finish_cards_stretch()

    @staticmethod
    def _open_url_or_path(target: str):
        clean = (target or "").strip()
        if not clean:
            return
        if os.path.exists(clean):
            QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(clean)))
            return
        if "://" not in clean and not clean.startswith("mailto:"):
            clean = f"https://{clean}"
        QDesktopServices.openUrl(QUrl(clean))

    @staticmethod
    def _copy_to_clipboard(text: str):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text or "")
