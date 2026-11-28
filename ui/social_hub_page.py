"""
ui/social_hub_page.py
Pagina Account, Amici & Inbox Note di FlowLocal Hub (integrazione Supabase + pacchetti .flownote).
Progettata rispettando tutte le regole Qt6 QSS & layout anti-compressione di AGENTS.md §7.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.note_bundle import BUNDLE_EXT, import_note_bundle
from core.paths import get_resource_path
from core.social_sync import social_client


class _SocialActionWorker(QThread):
    completed = pyqtSignal(object, str)

    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self._fn = fn

    def run(self):
        try:
            res = self._fn()
            self.completed.emit(res, "")
        except Exception as exc:
            self.completed.emit(None, str(exc))


class SocialHubPage(QWidget):
    """Schermata Account Supabase, Amicizie e Inbox Note ricevute."""

    noteImported = pyqtSignal(int)      # new local note_id
    badgeCountChanged = pyqtSignal(int) # unread notes + pending friend requests

    def __init__(
        self,
        theme_key: str = "obsidian",
        palette: Optional[Dict[str, str]] = None,
        is_dark: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setObjectName("SocialHubPage")
        self._theme_key = theme_key
        self._palette: Dict[str, str] = dict(palette or {})
        self._is_dark = bool(is_dark)
        self._workers: List[_SocialActionWorker] = []
        self._auth_mode: str = "login"  # "login" | "register" | "supabase_cfg"
        self._active_tab: str = "inbox"  # "inbox" | "friends" | "sent"
        self._inbox_items: List[Dict[str, Any]] = []
        self._sent_items: List[Dict[str, Any]] = []
        self._friendships_data: Dict[str, List[Dict[str, Any]]] = {"friends": [], "incoming": [], "outgoing": []}
        self._search_results: List[Dict[str, Any]] = []

        self._build_ui()
        self.set_theme(self._theme_key, self._palette, is_dark=self._is_dark)
        self.refresh_state()

    def _run_async(self, fn: Callable[[], Any], on_done: Callable[[Any, str], None]):
        w = _SocialActionWorker(fn)

        def _cleanup(res, err):
            try:
                on_done(res, err)
            finally:
                if w in self._workers:
                    self._workers.remove(w)

        w.completed.connect(_cleanup)
        self._workers.append(w)
        w.start()

    # -----------------------------------------------------------------
    # COSTRUZIONE UI (FORMS FUORI DA QScrollArea, ANTI-COMPRESSIONE)
    # -----------------------------------------------------------------
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        # Header pagina fisso
        hdr = QHBoxLayout()
        hdr.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.page_title = QLabel("Account, Amici & Condivisione Note", self)
        self.page_title.setObjectName("SocialPageTitle")
        title_box.addWidget(self.page_title)

        self.page_sub = QLabel(
            "Connettiti con i tuoi colleghi tramite @username e ricevi note formattate pronte nel Quaderno.",
            self,
        )
        self.page_sub.setObjectName("SocialPageSub")
        self.page_sub.setWordWrap(True)
        title_box.addWidget(self.page_sub)
        hdr.addLayout(title_box, 1)

        self.btn_import_local_top = QPushButton("Importa .flownote", self)
        self.btn_import_local_top.setObjectName("SocialSecBtn")
        self.btn_import_local_top.setMinimumHeight(34)
        self.btn_import_local_top.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_local_top.clicked.connect(self._import_local_bundle_dialog)
        hdr.addWidget(self.btn_import_local_top)
        root.addLayout(hdr)

        self.main_stack = QStackedWidget(self)
        root.addWidget(self.main_stack, 1)

        # ==== PAGINA 0: SETUP & LOGIN ====
        self.auth_view = QWidget(self.main_stack)
        av_lay = QVBoxLayout(self.auth_view)
        av_lay.setContentsMargins(0, 6, 0, 0)
        av_lay.setSpacing(12)

        # Switcher fisso fuori scroll
        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        self.btn_mode_login = QPushButton("Accedi", self.auth_view)
        self.btn_mode_register = QPushButton("Registrati", self.auth_view)
        self.btn_mode_cfg = QPushButton("Configura Supabase", self.auth_view)
        for b, mode in (
            (self.btn_mode_login, "login"),
            (self.btn_mode_register, "register"),
            (self.btn_mode_cfg, "supabase_cfg"),
        ):
            b.setObjectName("SocialPillBtn")
            b.setCheckable(True)
            b.setMinimumHeight(32)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, m=mode: self._set_auth_mode(m))
            mode_row.addWidget(b)
        mode_row.addStretch(1)
        av_lay.addLayout(mode_row)

        self.auth_form_card = QFrame(self.auth_view)
        self.auth_form_card.setObjectName("SocialCard")
        self.auth_form_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        fc_lay = QVBoxLayout(self.auth_form_card)
        fc_lay.setContentsMargins(18, 16, 18, 16)
        fc_lay.setSpacing(10)

        # Sub-form credenziali account (tutti i QLineEdit fuori QScrollArea e >= 36px)
        self.auth_creds_box = QWidget(self.auth_form_card)
        ac_lay = QVBoxLayout(self.auth_creds_box)
        ac_lay.setContentsMargins(0, 0, 0, 0)
        ac_lay.setSpacing(8)

        self.auth_email_edit = QLineEdit(self.auth_creds_box)
        self.auth_email_edit.setObjectName("SocialInput")
        self.auth_email_edit.setMinimumHeight(36)
        self.auth_email_edit.setPlaceholderText("Email (es. nome@universita.it)")
        ac_lay.addWidget(self.auth_email_edit)

        self.auth_pass_edit = QLineEdit(self.auth_creds_box)
        self.auth_pass_edit.setObjectName("SocialInput")
        self.auth_pass_edit.setMinimumHeight(36)
        self.auth_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.auth_pass_edit.setPlaceholderText("Password (almeno 6 caratteri)")
        ac_lay.addWidget(self.auth_pass_edit)

        self.auth_reg_extras = QWidget(self.auth_creds_box)
        re_lay = QVBoxLayout(self.auth_reg_extras)
        re_lay.setContentsMargins(0, 0, 0, 0)
        re_lay.setSpacing(8)

        self.auth_username_edit = QLineEdit(self.auth_reg_extras)
        self.auth_username_edit.setObjectName("SocialInput")
        self.auth_username_edit.setMinimumHeight(36)
        self.auth_username_edit.setPlaceholderText("Username univoco (es. alessandro_pavia)")
        re_lay.addWidget(self.auth_username_edit)

        self.auth_display_edit = QLineEdit(self.auth_reg_extras)
        self.auth_display_edit.setObjectName("SocialInput")
        self.auth_display_edit.setMinimumHeight(36)
        self.auth_display_edit.setPlaceholderText("Nome visualizzato (es. Alessandro Pavia)")
        re_lay.addWidget(self.auth_display_edit)
        ac_lay.addWidget(self.auth_reg_extras)

        self.btn_auth_submit = QPushButton("Accedi a FlowLocal", self.auth_creds_box)
        self.btn_auth_submit.setObjectName("SocialPrimaryBtn")
        self.btn_auth_submit.setMinimumHeight(36)
        self.btn_auth_submit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auth_submit.clicked.connect(self._submit_auth)
        ac_lay.addWidget(self.btn_auth_submit)
        fc_lay.addWidget(self.auth_creds_box)

        # Sub-form configurazione Supabase
        self.supa_cfg_box = QWidget(self.auth_form_card)
        sc_lay = QVBoxLayout(self.supa_cfg_box)
        sc_lay.setContentsMargins(0, 0, 0, 0)
        sc_lay.setSpacing(8)

        cfg_hint = QLabel(
            "Collega il progetto gratuito Supabase condiviso per gli amici: incolla Project URL e Anon Public Key (se hai collegato Google Drive su un altro dispositivo, si sincronizzano in automatico). Esegui una sola volta lo schema SQL nel Supabase SQL Editor.",
            self.supa_cfg_box,
        )
        cfg_hint.setObjectName("SocialMutedLbl")
        cfg_hint.setWordWrap(True)
        sc_lay.addWidget(cfg_hint)

        self.supa_url_edit = QLineEdit(self.supa_cfg_box)
        self.supa_url_edit.setObjectName("SocialInput")
        self.supa_url_edit.setMinimumHeight(36)
        self.supa_url_edit.setPlaceholderText("https://xyzcompany.supabase.co")
        sc_lay.addWidget(self.supa_url_edit)

        self.supa_key_edit = QLineEdit(self.supa_cfg_box)
        self.supa_key_edit.setObjectName("SocialInput")
        self.supa_key_edit.setMinimumHeight(36)
        self.supa_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.supa_key_edit.setPlaceholderText("Supabase Anon / Publishable Key")
        sc_lay.addWidget(self.supa_key_edit)

        cfg_btn_row = QHBoxLayout()
        cfg_btn_row.setSpacing(8)
        self.btn_save_cfg = QPushButton("Salva & Testa Connessione", self.supa_cfg_box)
        self.btn_save_cfg.setObjectName("SocialPrimaryBtn")
        self.btn_save_cfg.setMinimumHeight(34)
        self.btn_save_cfg.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save_cfg.clicked.connect(self._save_and_test_supabase)
        cfg_btn_row.addWidget(self.btn_save_cfg)

        self.btn_copy_sql = QPushButton("Copia Schema SQL", self.supa_cfg_box)
        self.btn_copy_sql.setObjectName("SocialSecBtn")
        self.btn_copy_sql.setMinimumHeight(34)
        self.btn_copy_sql.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_sql.clicked.connect(self._copy_sql_schema)
        cfg_btn_row.addWidget(self.btn_copy_sql)

        self.btn_back_auth = QPushButton("Torna al Login", self.supa_cfg_box)
        self.btn_back_auth.setObjectName("SocialSecBtn")
        self.btn_back_auth.setMinimumHeight(34)
        self.btn_back_auth.clicked.connect(lambda: self._set_auth_mode("login"))
        cfg_btn_row.addWidget(self.btn_back_auth)
        cfg_btn_row.addStretch(1)
        sc_lay.addLayout(cfg_btn_row)
        fc_lay.addWidget(self.supa_cfg_box)

        self.auth_status_lbl = QLabel("", self.auth_form_card)
        self.auth_status_lbl.setObjectName("SocialMutedLbl")
        self.auth_status_lbl.setWordWrap(True)
        fc_lay.addWidget(self.auth_status_lbl)

        av_lay.addWidget(self.auth_form_card)
        av_lay.addStretch(1)
        self.main_stack.addWidget(self.auth_view)

        # ==== PAGINA 1: DASHBOARD AUTENTICATA (INBOX, AMICI, INVIATE) ====
        self.dash_view = QWidget(self.main_stack)
        dv_lay = QVBoxLayout(self.dash_view)
        dv_lay.setContentsMargins(0, 4, 0, 0)
        dv_lay.setSpacing(10)

        # Barra profilo utente autenticato
        self.profile_bar = QFrame(self.dash_view)
        self.profile_bar.setObjectName("SocialCard")
        pb_lay = QHBoxLayout(self.profile_bar)
        pb_lay.setContentsMargins(14, 10, 14, 10)
        pb_lay.setSpacing(10)

        self.profile_avatar = QLabel("A", self.profile_bar)
        self.profile_avatar.setFixedSize(36, 36)
        self.profile_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pb_lay.addWidget(self.profile_avatar)

        prof_info = QVBoxLayout()
        prof_info.setSpacing(1)
        self.profile_name_lbl = QLabel("@utente", self.profile_bar)
        self.profile_name_lbl.setObjectName("SocialCardTitle")
        prof_info.addWidget(self.profile_name_lbl)
        self.profile_email_lbl = QLabel("", self.profile_bar)
        self.profile_email_lbl.setObjectName("SocialMutedLbl")
        prof_info.addWidget(self.profile_email_lbl)
        pb_lay.addLayout(prof_info, 1)

        self.btn_refresh_social = QPushButton("Aggiorna", self.profile_bar)
        self.btn_refresh_social.setObjectName("SocialSecBtn")
        self.btn_refresh_social.setMinimumHeight(32)
        self.btn_refresh_social.clicked.connect(self.sync_remote_data)
        pb_lay.addWidget(self.btn_refresh_social)

        self.btn_cfg_from_dash = QPushButton("Configura Cloud", self.profile_bar)
        self.btn_cfg_from_dash.setObjectName("SocialSecBtn")
        self.btn_cfg_from_dash.setMinimumHeight(32)
        self.btn_cfg_from_dash.clicked.connect(self._open_cfg_from_dash)
        pb_lay.addWidget(self.btn_cfg_from_dash)

        self.btn_logout = QPushButton("Esci", self.profile_bar)
        self.btn_logout.setObjectName("SocialSecBtn")
        self.btn_logout.setMinimumHeight(32)
        self.btn_logout.clicked.connect(self._sign_out_clicked)
        pb_lay.addWidget(self.btn_logout)
        dv_lay.addWidget(self.profile_bar)

        # Tab switcher fisso sopra l'area scorrevole
        tab_row = QHBoxLayout()
        tab_row.setSpacing(8)
        self.btn_tab_inbox = QPushButton("Inbox Note", self.dash_view)
        self.btn_tab_friends = QPushButton("Amici & Richieste", self.dash_view)
        self.btn_tab_sent = QPushButton("Inviate", self.dash_view)
        for b, tkey in (
            (self.btn_tab_inbox, "inbox"),
            (self.btn_tab_friends, "friends"),
            (self.btn_tab_sent, "sent"),
        ):
            b.setObjectName("SocialPillBtn")
            b.setCheckable(True)
            b.setMinimumHeight(32)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=tkey: self._set_active_tab(k))
            tab_row.addWidget(b)
        tab_row.addStretch(1)

        self.dash_status_lbl = QLabel("", self.dash_view)
        self.dash_status_lbl.setObjectName("SocialMutedLbl")
        tab_row.addWidget(self.dash_status_lbl)
        dv_lay.addLayout(tab_row)

        # Barra di ricerca amici FISSA FUORI DALLA QScrollArea (AGENTS.md §7)
        self.friend_search_bar = QFrame(self.dash_view)
        self.friend_search_bar.setObjectName("SocialCard")
        fs_lay = QHBoxLayout(self.friend_search_bar)
        fs_lay.setContentsMargins(10, 8, 10, 8)
        fs_lay.setSpacing(8)
        self.friend_search_input = QLineEdit(self.friend_search_bar)
        self.friend_search_input.setObjectName("SocialInput")
        self.friend_search_input.setMinimumHeight(36)
        self.friend_search_input.setPlaceholderText("Cerca utente per @username o nome...")
        self.friend_search_input.returnPressed.connect(self._search_users_clicked)
        fs_lay.addWidget(self.friend_search_input, 1)

        self.btn_friend_search = QPushButton("Cerca utente", self.friend_search_bar)
        self.btn_friend_search.setObjectName("SocialPrimaryBtn")
        self.btn_friend_search.setMinimumHeight(36)
        self.btn_friend_search.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_friend_search.clicked.connect(self._search_users_clicked)
        fs_lay.addWidget(self.btn_friend_search)
        self.friend_search_bar.hide()
        dv_lay.addWidget(self.friend_search_bar)

        # Area scorrevole lista note / amici / inviate
        self.list_scroll = QScrollArea(self.dash_view)
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_container = QWidget()
        self.list_vbox = QVBoxLayout(self.list_container)
        self.list_vbox.setContentsMargins(2, 4, 2, 12)
        self.list_vbox.setSpacing(10)
        self.list_vbox.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.list_scroll.setWidget(self.list_container)
        dv_lay.addWidget(self.list_scroll, 1)

        self.main_stack.addWidget(self.dash_view)

    # -----------------------------------------------------------------
    # TEMA QSS (SOLO PROPRIETA' QT6 VALIDE)
    # -----------------------------------------------------------------
    def set_theme(self, theme_key: str, palette: Optional[Dict[str, str]] = None, is_dark: bool = True):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        self._is_dark = bool(is_dark)
        p = self._palette

        bg = p.get("bg") or ("#0B0F17" if self._is_dark else "#F8FAFC")
        card_bg = p.get("card_bg") or ("#131B2B" if self._is_dark else "#FFFFFF")
        bd = p.get("card_border") or p.get("border") or ("#243146" if self._is_dark else "#CBD5E1")
        fg = p.get("text") or ("#F1F5F9" if self._is_dark else "#0F172A")
        muted = p.get("subtitle") or p.get("muted") or ("#94A3B8" if self._is_dark else "#475569")
        accent = p.get("accent") or "#38BDF8"
        btn_bg = p.get("btn_bg") or ("#1E293B" if self._is_dark else "#E2E8F0")
        hv = p.get("btn_hover_bg") or ("#283548" if self._is_dark else "#CBD5E1")
        # Calcola testo contrastante per accent (bianco su indigo/viola scuro, scuro su ciano chiaro)
        on_accent = "#0F172A"
        if isinstance(accent, str) and accent.startswith("#") and len(accent) == 7:
            try:
                r, g, b = int(accent[1:3], 16), int(accent[3:5], 16), int(accent[5:7], 16)
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                if lum < 155:
                    on_accent = "#FFFFFF"
            except Exception:
                pass

        self.setStyleSheet(
            f"QWidget#SocialHubPage {{ background-color: {bg}; color: {fg}; }}"
            f"QLabel#SocialPageTitle {{ color: {fg}; font-size: 20px; font-weight: 700; }}"
            f"QLabel#SocialPageSub, QLabel#SocialMutedLbl {{ color: {muted}; font-size: 12px; }}"
            f"QFrame#SocialCard {{ background-color: {card_bg}; border: 1px solid {bd}; border-radius: 10px; }}"
            f"QLabel#SocialCardTitle {{ color: {fg}; font-size: 13.5px; font-weight: 700; }}"
            f"QLabel#SocialCardBody {{ color: {fg}; font-size: 12.5px; }}"
            f"QLineEdit#SocialInput {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 8px; padding: 6px 10px; font-size: 12.5px; }}"
            f"QLineEdit#SocialInput:focus {{ border: 1px solid {accent}; }}"
            f"QScrollArea {{ background: transparent; border: none; }}"
            f"QPushButton#SocialPrimaryBtn {{ background-color: {accent}; color: {on_accent}; border: none; "
            f"border-radius: 8px; padding: 5px 14px; font-size: 12px; font-weight: 700; }}"
            f"QPushButton#SocialSecBtn, QPushButton#SocialPillBtn {{ background-color: {btn_bg}; color: {fg}; "
            f"border: 1px solid {bd}; border-radius: 8px; padding: 5px 12px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton#SocialSecBtn:hover, QPushButton#SocialPillBtn:hover {{ background-color: {hv}; }}"
            f"QPushButton#SocialPillBtn:checked {{ background-color: {accent}; color: {on_accent}; border: 1px solid {accent}; font-weight: 700; }}"
        )

        me = social_client.current_user()
        acol = (me or {}).get("avatar_color") or accent
        self.profile_avatar.setStyleSheet(
            f"background-color: {acol}; color: #0F172A; border-radius: 18px; font-size: 14px; font-weight: 700;"
        )

    # -----------------------------------------------------------------
    # STATO, AUTH & CONFIGURAZIONE SUPABASE
    # -----------------------------------------------------------------
    def refresh_state(self):
        cfg = social_client.get_config()
        self.supa_url_edit.setText(cfg.get("url", ""))
        self.supa_key_edit.setText(cfg.get("anon_key", ""))

        if social_client.is_authenticated():
            me = social_client.current_user() or {}
            disp = me.get("display_name") or me.get("username") or "Utente"
            uname = me.get("username") or "utente"
            self.profile_name_lbl.setText(f"{disp}  (@{uname})")
            self.profile_email_lbl.setText(me.get("email") or "Connesso via Supabase")
            self.profile_avatar.setText(disp[:1].upper())
            acol = me.get("avatar_color") or self._palette.get("accent") or "#38BDF8"
            self.profile_avatar.setStyleSheet(
                f"background-color: {acol}; color: #0F172A; border-radius: 18px; font-size: 14px; font-weight: 700;"
            )
            self.main_stack.setCurrentWidget(self.dash_view)
            self._set_active_tab(self._active_tab)
        else:
            self.main_stack.setCurrentWidget(self.auth_view)
            if not social_client.is_configured():
                self._set_auth_mode("supabase_cfg")
                self.auth_status_lbl.setText(
                    "Backend Amici non ancora collegato: incolla Project URL e Anon Key di Supabase qui sopra, oppure collega Google Drive per importarli automaticamente."
                )
            else:
                self._set_auth_mode("login")
                if social_client.using_default_config():
                    self.auth_status_lbl.setText("Server Amici preconfigurato: accedi o crea il tuo @username.")

    def _set_auth_mode(self, mode: str):
        self._auth_mode = mode
        self.btn_mode_login.setChecked(mode == "login")
        self.btn_mode_register.setChecked(mode == "register")
        self.btn_mode_cfg.setChecked(mode == "supabase_cfg")

        is_cfg = (mode == "supabase_cfg")
        self.auth_creds_box.setVisible(not is_cfg)
        self.supa_cfg_box.setVisible(is_cfg)
        self.auth_reg_extras.setVisible(mode == "register")
        self.btn_auth_submit.setText("Crea Account FlowLocal" if mode == "register" else "Accedi a FlowLocal")
        self.auth_status_lbl.setText("")

    def _open_cfg_from_dash(self):
        self.main_stack.setCurrentWidget(self.auth_view)
        self._set_auth_mode("supabase_cfg")

    def _save_and_test_supabase(self):
        url = self.supa_url_edit.text().strip()
        key = self.supa_key_edit.text().strip()
        social_client.save_config(url, key)
        try:
            from core.cloud_sync import cloud_sync
            cloud_sync.push_account_config_to_drive(async_bg=True)
        except Exception:
            pass
        self.auth_status_lbl.setText("Verifica connessione Supabase in corso...")
        self.btn_save_cfg.setEnabled(False)

        def _do():
            return social_client.test_connection()

        def _done(res, err):
            self.btn_save_cfg.setEnabled(True)
            if err:
                self.auth_status_lbl.setText(err)
                return
            ok, msg = res
            self.auth_status_lbl.setText(msg)
            if ok and social_client.is_authenticated():
                self.refresh_state()

        self._run_async(_do, _done)

    def _copy_sql_schema(self):
        sql_path = get_resource_path(os.path.join("docs", "supabase_social_schema.sql"))
        if not sql_path.exists():
            self.auth_status_lbl.setText(f"File schema non trovato: {sql_path}")
            return
        txt = sql_path.read_text(encoding="utf-8")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(txt)
        self.auth_status_lbl.setText(
            f"Schema SQL copiato negli appunti! Incollalo nell'SQL Editor di Supabase ({sql_path})."
        )

    def _submit_auth(self):
        email = self.auth_email_edit.text().strip()
        pw = self.auth_pass_edit.text()
        uname = self.auth_username_edit.text().strip()
        dname = self.auth_display_edit.text().strip()
        is_reg = (self._auth_mode == "register")

        self.btn_auth_submit.setEnabled(False)
        self.auth_status_lbl.setText("Registrazione in corso..." if is_reg else "Accesso in corso...")

        def _do():
            if is_reg:
                return social_client.sign_up(email, pw, uname, dname)
            return {"email_confirmation_required": False, "user": social_client.sign_in(email, pw)}

        def _done(res, err):
            self.btn_auth_submit.setEnabled(True)
            if err:
                self.auth_status_lbl.setText(err)
                return
            if isinstance(res, dict) and res.get("email_confirmation_required"):
                self.auth_status_lbl.setText(
                    f"Account creato per @{res.get('username')}! Conferma l'email inviata a {res.get('email')} poi accedi."
                )
                self._set_auth_mode("login")
                return
            self.auth_pass_edit.clear()
            self.refresh_state()
            self.sync_remote_data()

        self._run_async(_do, _done)

    def _sign_out_clicked(self):
        social_client.sign_out()
        self._inbox_items.clear()
        self._sent_items.clear()
        self._friendships_data = {"friends": [], "incoming": [], "outgoing": []}
        self._search_results.clear()
        self.badgeCountChanged.emit(0)
        self.refresh_state()

    # -----------------------------------------------------------------
    # INBOX, AMICI & RICERCA
    # -----------------------------------------------------------------
    def _set_active_tab(self, tab_key: str):
        self._active_tab = tab_key
        self.btn_tab_inbox.setChecked(tab_key == "inbox")
        self.btn_tab_friends.setChecked(tab_key == "friends")
        self.btn_tab_sent.setChecked(tab_key == "sent")
        self.friend_search_bar.setVisible(tab_key == "friends")
        self._render_active_list()

    def sync_remote_data(self):
        if not social_client.is_authenticated():
            return
        self.dash_status_lbl.setText("Sincronizzazione...")

        def _do():
            inbox = social_client.list_inbox_notes()
            friends = social_client.list_friendships()
            sent = social_client.list_sent_notes()
            return {"inbox": inbox, "friends": friends, "sent": sent}

        def _done(res, err):
            if err:
                self.dash_status_lbl.setText(err)
                return
            self._inbox_items = list(res.get("inbox") or [])
            self._friendships_data = dict(res.get("friends") or {"friends": [], "incoming": [], "outgoing": []})
            self._sent_items = list(res.get("sent") or [])
            unread = sum(1 for n in self._inbox_items if not n.get("is_read"))
            reqs = len(self._friendships_data.get("incoming") or [])
            self.btn_tab_inbox.setText(f"Inbox Note ({len(self._inbox_items)})")
            self.btn_tab_friends.setText(f"Amici ({len(self._friendships_data.get('friends') or [])})")
            self.btn_tab_sent.setText(f"Inviate ({len(self._sent_items)})")
            self.dash_status_lbl.setText("")
            self.badgeCountChanged.emit(unread + reqs)
            self._render_active_list()

        self._run_async(_do, _done)

    def _clear_list_items(self):
        while self.list_vbox.count():
            it = self.list_vbox.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.deleteLater()

    def _make_empty_card(self, title: str, subtitle: str) -> QFrame:
        card = QFrame(self.list_container)
        card.setObjectName("SocialCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(4)
        t = QLabel(title, card)
        t.setObjectName("SocialCardTitle")
        t.setWordWrap(True)
        lay.addWidget(t)
        s = QLabel(subtitle, card)
        s.setObjectName("SocialMutedLbl")
        s.setWordWrap(True)
        lay.addWidget(s)
        return card

    def _render_active_list(self):
        self._clear_list_items()
        if self._active_tab == "inbox":
            if not self._inbox_items:
                self.list_vbox.addWidget(
                    self._make_empty_card(
                        "Nessuna nota nella tua Inbox",
                        "Quando un amico ti invia una nota formattata da FlowLocal, apparirà qui pronta da aprire nel Quaderno.",
                    )
                )
                return
            for item in self._inbox_items:
                self.list_vbox.addWidget(self._build_shared_note_card(item, is_inbox=True))
            return

        if self._active_tab == "sent":
            if not self._sent_items:
                self.list_vbox.addWidget(
                    self._make_empty_card(
                        "Nessuna nota inviata",
                        "Apri una nota in FlowNotes e clicca su Gruppo -> Invia Amico per condividerla istantaneamente.",
                    )
                )
                return
            for item in self._sent_items:
                self.list_vbox.addWidget(self._build_shared_note_card(item, is_inbox=False))
            return

        # Tab Amici & Richieste
        if self._search_results:
            lbl_sr = QLabel("Risultati ricerca utenti:", self.list_container)
            lbl_sr.setObjectName("SocialCardTitle")
            self.list_vbox.addWidget(lbl_sr)
            for u in self._search_results:
                self.list_vbox.addWidget(self._build_search_user_card(u))

        incoming = self._friendships_data.get("incoming") or []
        if incoming:
            lbl_in = QLabel(f"Richieste ricevute ({len(incoming)}):", self.list_container)
            lbl_in.setObjectName("SocialCardTitle")
            self.list_vbox.addWidget(lbl_in)
            for req in incoming:
                self.list_vbox.addWidget(self._build_incoming_request_card(req))

        friends = self._friendships_data.get("friends") or []
        lbl_fr = QLabel(f"I tuoi amici ({len(friends)}):", self.list_container)
        lbl_fr.setObjectName("SocialCardTitle")
        self.list_vbox.addWidget(lbl_fr)
        if not friends:
            self.list_vbox.addWidget(
                self._make_empty_card(
                    "Nessun amico connesso",
                    "Usa la barra di ricerca qui sopra per trovare un amico tramite il suo @username e inviare una richiesta.",
                )
            )
        else:
            for fr in friends:
                self.list_vbox.addWidget(self._build_friend_card(fr))

        outgoing = self._friendships_data.get("outgoing") or []
        if outgoing:
            lbl_out = QLabel(f"Richieste inviate in attesa ({len(outgoing)}):", self.list_container)
            lbl_out.setObjectName("SocialMutedLbl")
            self.list_vbox.addWidget(lbl_out)
            for req in outgoing:
                self.list_vbox.addWidget(self._build_outgoing_request_card(req))

    def _build_shared_note_card(self, item: Dict[str, Any], is_inbox: bool) -> QFrame:
        card = QFrame(self.list_container)
        card.setObjectName("SocialCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        peer_disp = item.get("peer_display_name") or item.get("peer_username") or "Utente"
        peer_user = item.get("peer_username") or "utente"
        direction_lbl = f"Da {peer_disp} (@{peer_user})" if is_inbox else f"A {peer_disp} (@{peer_user})"
        badge_unread = " · NUOVA" if (is_inbox and not item.get("is_read")) else ""
        if is_inbox and item.get("imported_locally"):
            badge_unread = " · Già salvata nel Quaderno"

        meta = QLabel(
            f"{direction_lbl} · {item.get('subject') or 'Generale'}{badge_unread}",
            card,
        )
        meta.setObjectName("SocialMutedLbl")
        meta.setWordWrap(True)
        lay.addWidget(meta)

        t = QLabel(str(item.get("note_title") or "Nota condivisa"), card)
        t.setObjectName("SocialCardTitle")
        t.setWordWrap(True)
        lay.addWidget(t)

        msg = str(item.get("message") or "").strip()
        if msg:
            m_lbl = QLabel(f"“{msg}”", card)
            m_lbl.setObjectName("SocialCardBody")
            m_lbl.setWordWrap(True)
            lay.addWidget(m_lbl)

        prev = str(item.get("preview_text") or "").strip()
        if prev:
            p_lbl = QLabel(prev, card)
            p_lbl.setObjectName("SocialMutedLbl")
            p_lbl.setWordWrap(True)
            lay.addWidget(p_lbl)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        n_m = int(item.get("media_count") or 0)
        n_a = int(item.get("attachment_count") or 0)
        info_lbl = QLabel(f"{n_m} immagini · {n_a} allegati", card)
        info_lbl.setObjectName("SocialMutedLbl")
        act_row.addWidget(info_lbl, 1)

        if is_inbox:
            btn_imp = QPushButton("Salva nel Quaderno", card)
            btn_imp.setObjectName("SocialPrimaryBtn")
            btn_imp.setMinimumHeight(30)
            btn_imp.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_imp.clicked.connect(lambda _c=False, rec=dict(item): self._import_shared_note_clicked(rec))
            act_row.addWidget(btn_imp)

        btn_del = QPushButton("Elimina", card)
        btn_del.setObjectName("SocialSecBtn")
        btn_del.setMinimumHeight(30)
        btn_del.clicked.connect(lambda _c=False, sid=str(item["id"]): self._delete_shared_note_clicked(sid))
        act_row.addWidget(btn_del)
        lay.addLayout(act_row)
        return card

    def _build_search_user_card(self, u: Dict[str, Any]) -> QFrame:
        card = QFrame(self.list_container)
        card.setObjectName("SocialCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)

        lbl = QLabel(f"{u.get('display_name') or u.get('username')}  (@{u.get('username')})", card)
        lbl.setObjectName("SocialCardTitle")
        lbl.setWordWrap(True)
        lay.addWidget(lbl, 1)

        uid = str(u["id"])
        already = any(str(f.get("other_user_id")) == uid for f in (self._friendships_data.get("friends") or []))
        pending = any(
            str(f.get("other_user_id")) == uid
            for f in (self._friendships_data.get("outgoing") or []) + (self._friendships_data.get("incoming") or [])
        )
        btn = QPushButton("Già amico" if already else ("In attesa" if pending else "Aggiungi amico"), card)
        btn.setObjectName("SocialPrimaryBtn" if (not already and not pending) else "SocialSecBtn")
        btn.setEnabled(not already and not pending)
        btn.setMinimumHeight(30)
        btn.clicked.connect(lambda _c=False, tid=uid: self._send_friend_request_clicked(tid))
        lay.addWidget(btn)
        return card

    def _build_incoming_request_card(self, req: Dict[str, Any]) -> QFrame:
        card = QFrame(self.list_container)
        card.setObjectName("SocialCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        lbl = QLabel(f"{req.get('display_name')} (@{req.get('username')}) vuole aggiungerti", card)
        lbl.setObjectName("SocialCardTitle")
        lbl.setWordWrap(True)
        lay.addWidget(lbl, 1)
        fid = str(req["friendship_id"])
        btn_acc = QPushButton("Accetta", card)
        btn_acc.setObjectName("SocialPrimaryBtn")
        btn_acc.setMinimumHeight(30)
        btn_acc.clicked.connect(lambda _c=False, f=fid: self._respond_friend_clicked(f, True))
        lay.addWidget(btn_acc)
        btn_dec = QPushButton("Rifiuta", card)
        btn_dec.setObjectName("SocialSecBtn")
        btn_dec.setMinimumHeight(30)
        btn_dec.clicked.connect(lambda _c=False, f=fid: self._respond_friend_clicked(f, False))
        lay.addWidget(btn_dec)
        return card

    def _build_friend_card(self, fr: Dict[str, Any]) -> QFrame:
        card = QFrame(self.list_container)
        card.setObjectName("SocialCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        lbl = QLabel(f"{fr.get('display_name')}  (@{fr.get('username')})", card)
        lbl.setObjectName("SocialCardTitle")
        lbl.setWordWrap(True)
        lay.addWidget(lbl, 1)
        fid = str(fr["friendship_id"])
        btn_rem = QPushButton("Rimuovi", card)
        btn_rem.setObjectName("SocialSecBtn")
        btn_rem.setMinimumHeight(30)
        btn_rem.clicked.connect(lambda _c=False, f=fid: self._remove_friend_clicked(f))
        lay.addWidget(btn_rem)
        return card

    def _build_outgoing_request_card(self, req: Dict[str, Any]) -> QFrame:
        card = QFrame(self.list_container)
        card.setObjectName("SocialCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(8)
        lbl = QLabel(f"In attesa di conferma: {req.get('display_name')} (@{req.get('username')})", card)
        lbl.setObjectName("SocialMutedLbl")
        lbl.setWordWrap(True)
        lay.addWidget(lbl, 1)
        fid = str(req["friendship_id"])
        btn_cancel = QPushButton("Annulla", card)
        btn_cancel.setObjectName("SocialSecBtn")
        btn_cancel.setMinimumHeight(28)
        btn_cancel.clicked.connect(lambda _c=False, f=fid: self._remove_friend_clicked(f))
        lay.addWidget(btn_cancel)
        return card

    # -----------------------------------------------------------------
    # HANDLERS AZIONI UTENTE
    # -----------------------------------------------------------------
    def _search_users_clicked(self):
        q = self.friend_search_input.text().strip()
        if len(q) < 2:
            self.dash_status_lbl.setText("Scrivi almeno 2 caratteri per cercare.")
            return
        self.dash_status_lbl.setText("Ricerca utenti...")
        self._run_async(
            lambda: social_client.search_users(q),
            lambda res, err: self._on_search_done(res, err),
        )

    def _on_search_done(self, res, err):
        if err:
            self.dash_status_lbl.setText(err)
            return
        self._search_results = list(res or [])
        self.dash_status_lbl.setText(f"{len(self._search_results)} utenti trovati")
        self._render_active_list()

    def _send_friend_request_clicked(self, target_user_id: str):
        self.dash_status_lbl.setText("Invio richiesta...")
        self._run_async(
            lambda: social_client.send_friend_request(target_user_id),
            lambda _r, err: self._after_mutation(err),
        )

    def _respond_friend_clicked(self, friendship_id: str, accept: bool):
        self.dash_status_lbl.setText("Aggiornamento...")
        self._run_async(
            lambda: social_client.respond_friend_request(friendship_id, accept),
            lambda _r, err: self._after_mutation(err),
        )

    def _remove_friend_clicked(self, friendship_id: str):
        self._run_async(
            lambda: social_client.remove_friend(friendship_id),
            lambda _r, err: self._after_mutation(err),
        )

    def _import_shared_note_clicked(self, rec: Dict[str, Any]):
        self.dash_status_lbl.setText("Download e importazione nota nel Quaderno...")

        def _do():
            return social_client.download_and_import_shared_note(rec)

        def _done(res, err):
            if err:
                self.dash_status_lbl.setText(err)
                QMessageBox.warning(self, "Importazione Nota", err)
                return
            note_id = int(res.get("note_id") or 0)
            self.dash_status_lbl.setText(f"Nota '{res.get('title')}' salvata nel Quaderno!")
            if note_id > 0:
                self.noteImported.emit(note_id)
            self.sync_remote_data()

        self._run_async(_do, _done)

    def _delete_shared_note_clicked(self, shared_id: str):
        self._run_async(
            lambda: social_client.delete_shared_note(shared_id),
            lambda _r, err: self._after_mutation(err),
        )

    def _after_mutation(self, err: str):
        if err:
            self.dash_status_lbl.setText(err)
            return
        self.sync_remote_data()

    def _import_local_bundle_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Importa pacchetto FlowNote (.flownote)",
            "",
            f"Pacchetti FlowNote (*{BUNDLE_EXT});;Tutti i file (*.*)",
        )
        if not path:
            return
        try:
            res = import_note_bundle(path)
            note_id = int(res.get("note_id") or 0)
            if note_id > 0:
                self.noteImported.emit(note_id)
                QMessageBox.information(
                    self,
                    "Nota importata",
                    f"La nota '{res.get('title')}' è stata importata nel tuo Quaderno ({res.get('media_count')} immagini).",
                )
        except Exception as exc:
            QMessageBox.warning(self, "Errore importazione .flownote", str(exc))
