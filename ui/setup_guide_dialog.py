"""
ui/setup_guide_dialog.py
Centro Configurazione & Guide unificato per attivare tutte le funzioni di FlowLocal
(Gemini API, Google Drive/Calendario, Amici Supabase, Telefono/Tablet PWA, Ollama Offline).
Progettato nel pieno rispetto di AGENTS.md §7 (Qt6 QSS nativo, anti-compressione, zero QLineEdit in QScrollArea).
"""

from __future__ import annotations

from typing import Callable, Dict, Optional

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.app_config import APP_VERSION, PWA_PUBLIC_URL
from core.gemini_client import (
    get_stt_engine,
    is_ollama_available,
    should_use_cloud_stt,
)
from core.hardware_profiler import detect_hardware, get_active_profile
from core.social_sync import social_client
from database import db
from ui.icons import apply_win11_titlebar, get_icon
from ui.themes import _resolve_palette


def build_setup_guide_content(
    parent_widget: QWidget,
    *,
    theme_key: str = "obsidian",
    reading_mode: bool = False,
    on_open_settings: Optional[Callable[[int], None]] = None,
    on_open_social: Optional[Callable[[], None]] = None,
    on_open_gemini_guide: Optional[Callable[[], None]] = None,
    on_status_feedback: Optional[Callable[[str], None]] = None,
) -> tuple[QWidget, Callable[[], None]]:
    """
    Costruisce il contenuto scrollabile delle 5 guide di attivazione con stato live.
    Restituisce (container_widget, refresh_callback).
    """
    pal = _resolve_palette(theme_key, reading_mode=reading_mode)

    container = QWidget(parent_widget)
    root = QVBoxLayout(container)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(10)

    scroll = QScrollArea(container)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    inner = QWidget()
    inner.setObjectName("ScrollContent")
    vbox = QVBoxLayout(inner)
    vbox.setContentsMargins(0, 2, 8, 8)
    vbox.setSpacing(12)
    vbox.setAlignment(Qt.AlignmentFlag.AlignTop)

    def _copy_text(text: str, feedback: str):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        if on_status_feedback is not None:
            on_status_feedback(feedback)

    def _card_frame(accent: str) -> QFrame:
        f = QFrame(inner)
        f.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        f.setStyleSheet(
            f"QFrame {{ background-color: {pal['card_bg']}; border: 1px solid {pal['card_border']};"
            f" border-left: 3px solid {accent}; border-radius: 10px; }}"
        )
        return f

    def _badge_qss(color: str) -> str:
        return (
            f"color: {color}; background-color: {pal['pill_bg']}; border: 1px solid {color};"
            f" border-radius: 7px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
        )

    def _btn_qss(primary: bool = False) -> str:
        if primary:
            return (
                f"QPushButton {{ background-color: {pal['accent']}; color: #FFFFFF;"
                f" border: none; border-radius: 8px; padding: 6px 12px; font-size: 12px; font-weight: 700; }}"
                f"QPushButton:hover {{ background-color: #4F46E5; }}"
            )
        return (
            f"QPushButton {{ background-color: {pal['btn_bg']}; color: {pal['btn_text']};"
            f" border: 1px solid {pal['btn_border']}; border-radius: 8px; padding: 6px 12px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {pal['btn_hover_bg']}; }}"
        )

    def _make_card(title_txt: str, desc_txt: str, accent: str) -> tuple[QFrame, QVBoxLayout, QLabel]:
        card = _card_frame(accent)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        t_lbl = QLabel(title_txt, card)
        t_lbl.setWordWrap(True)
        t_lbl.setStyleSheet(f"color: {pal['title']}; font-size: 13.5px; font-weight: 700; border: none; background: transparent;")
        hdr.addWidget(t_lbl, 1)

        badge = QLabel("Verifica...", card)
        badge.setStyleSheet(_badge_qss(accent))
        hdr.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(hdr)

        d_lbl = QLabel(desc_txt, card)
        d_lbl.setWordWrap(True)
        d_lbl.setStyleSheet(f"color: {pal['subtitle']}; font-size: 12px; border: none; background: transparent;")
        lay.addWidget(d_lbl)
        return card, lay, badge

    # ------------------------------------------------------------------
    # 1. GOOGLE GEMINI API (GRATUITA)
    # ------------------------------------------------------------------
    c_gem, l_gem, b_gem = _make_card(
        "1. Google Gemini API Gratuita (PC leggeri, Whis, OCR e Telefono/Tablet)",
        "Serve per il raffinamento testi, Whis AI, OCR da foto/screenshot e anche per la trascrizione audio Cloud su PC poco potenti (0 MB RAM locale).\n"
        "Passaggi: 1) Apri Google AI Studio -> 2) Clicca 'Create API key' -> 3) Copia il codice 'AIza...' -> 4) Incollalo in Impostazioni -> Motore AI e premi Verifica.",
        "#38BDF8",
    )
    gem_status_detail = QLabel("", c_gem)
    gem_status_detail.setWordWrap(True)
    gem_status_detail.setStyleSheet(f"color: {pal['text']}; font-size: 12px; border: none; background: transparent;")
    l_gem.addWidget(gem_status_detail)

    gem_btns = QHBoxLayout()
    gem_btns.setSpacing(8)
    b_aistudio = QPushButton("Apri Google AI Studio", c_gem)
    b_aistudio.setMinimumHeight(32)
    b_aistudio.setCursor(Qt.CursorShape.PointingHandCursor)
    b_aistudio.setStyleSheet(_btn_qss(True))
    b_aistudio.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://aistudio.google.com/apikey")))
    gem_btns.addWidget(b_aistudio)

    if on_open_gemini_guide is not None:
        b_vguide = QPushButton("Guida Visiva 4 Step", c_gem)
        b_vguide.setMinimumHeight(32)
        b_vguide.setCursor(Qt.CursorShape.PointingHandCursor)
        b_vguide.setStyleSheet(_btn_qss(False))
        b_vguide.clicked.connect(on_open_gemini_guide)
        gem_btns.addWidget(b_vguide)

    if on_open_settings is not None:
        b_cfg_ai = QPushButton("Inserisci in Motore AI", c_gem)
        b_cfg_ai.setMinimumHeight(32)
        b_cfg_ai.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cfg_ai.setStyleSheet(_btn_qss(False))
        b_cfg_ai.clicked.connect(lambda: on_open_settings(1))
        gem_btns.addWidget(b_cfg_ai)
    gem_btns.addStretch(1)
    l_gem.addLayout(gem_btns)
    vbox.addWidget(c_gem)

    # ------------------------------------------------------------------
    # 2. GOOGLE DRIVE & CALENDARIO
    # ------------------------------------------------------------------
    c_drv, l_drv, b_drv = _make_card(
        "2. Google Drive & Calendario (Sync PC ↔ Telefono/Tablet + FlowGroups)",
        "Sincronizza automaticamente note, materie, calendario, esami e la chiave Gemini tra tutti i tuoi dispositivi tramite la cartella FlowLocal_Sync su Google Drive.\n"
        "Nota Beta: se un amico vede un avviso di accesso Google in fase test, la sua Gmail deve essere aggiunta ai 'Test Users' nella Google Cloud Console.",
        "#10B981",
    )
    drv_detail = QLabel("", c_drv)
    drv_detail.setWordWrap(True)
    drv_detail.setStyleSheet(f"color: {pal['text']}; font-size: 12px; border: none; background: transparent;")
    l_drv.addWidget(drv_detail)

    drv_btns = QHBoxLayout()
    drv_btns.setSpacing(8)
    if on_open_settings is not None:
        b_cfg_g = QPushButton("Apri Google & Gruppi", c_drv)
        b_cfg_g.setMinimumHeight(32)
        b_cfg_g.setCursor(Qt.CursorShape.PointingHandCursor)
        b_cfg_g.setStyleSheet(_btn_qss(True))
        b_cfg_g.clicked.connect(lambda: on_open_settings(3))
        drv_btns.addWidget(b_cfg_g)
    drv_btns.addStretch(1)
    l_drv.addLayout(drv_btns)
    vbox.addWidget(c_drv)

    # ------------------------------------------------------------------
    # 3. ACCOUNT AMICI & CONDIVISIONE NOTE (@USERNAME)
    # ------------------------------------------------------------------
    c_soc, l_soc, b_soc = _make_card(
        "3. Account Amici & Invio Note (.flownote)",
        "Permette di aggiungere amici per @username e inviare note complete di formule LaTeX, immagini e allegati sia da PC che da Telefono/Tablet.\n"
        "Passaggi: apri la sezione Amici -> se richiesta la prima volta, configura URL/Key Supabase (o sincronizzali da Drive) -> Registrati scegliendo un @username.",
        "#A855F7",
    )
    soc_detail = QLabel("", c_soc)
    soc_detail.setWordWrap(True)
    soc_detail.setStyleSheet(f"color: {pal['text']}; font-size: 12px; border: none; background: transparent;")
    l_soc.addWidget(soc_detail)

    soc_btns = QHBoxLayout()
    soc_btns.setSpacing(8)
    if on_open_social is not None:
        b_open_soc = QPushButton("Apri Sezione Amici", c_soc)
        b_open_soc.setMinimumHeight(32)
        b_open_soc.setCursor(Qt.CursorShape.PointingHandCursor)
        b_open_soc.setStyleSheet(_btn_qss(True))
        b_open_soc.clicked.connect(on_open_social)
        soc_btns.addWidget(b_open_soc)
    soc_btns.addStretch(1)
    l_soc.addLayout(soc_btns)
    vbox.addWidget(c_soc)

    # ------------------------------------------------------------------
    # 4. TELEFONO, TABLET, MAC & PC LEGGERISSIMI (PWA)
    # ------------------------------------------------------------------
    c_pwa, l_pwa, b_pwa = _make_card(
        "4. Telefoni, Tablet, Mac & Chromebook (Web App PWA)",
        "Su iPhone, iPad, Android, Mac o PC senza installazione usa la Web App ufficiale:\n"
        "• iPhone / iPad (Safari): apri il link -> tocca Condividi -> 'Aggiungi a schermata Home'.\n"
        "• Android / Tablet (Chrome): apri il link -> menu ⋮ -> 'Installa app' / 'Aggiungi a schermata Home'.\n"
        "• Poi accedi con Google Drive dalle Impostazioni per importare automaticamente note e chiave Gemini.",
        "#6366F1",
    )
    b_pwa.setText("Pronta")
    b_pwa.setStyleSheet(_badge_qss("#10B981"))

    url_pill = QLabel(PWA_PUBLIC_URL, c_pwa)
    url_pill.setWordWrap(True)
    url_pill.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    url_pill.setStyleSheet(
        f"color: {pal['title']}; background-color: {pal['pill_bg']}; border: 1px solid {pal['pill_border']};"
        f" border-radius: 8px; padding: 8px 10px; font-size: 12px; font-weight: 600;"
    )
    l_pwa.addWidget(url_pill)

    pwa_btns = QHBoxLayout()
    pwa_btns.setSpacing(8)
    b_copy_pwa = QPushButton("Copia Link PWA", c_pwa)
    b_copy_pwa.setMinimumHeight(32)
    b_copy_pwa.setCursor(Qt.CursorShape.PointingHandCursor)
    b_copy_pwa.setStyleSheet(_btn_qss(True))
    b_copy_pwa.clicked.connect(
        lambda: _copy_text(PWA_PUBLIC_URL, "Link PWA copiato! Invialo ai tuoi amici su telefono/tablet.")
    )
    pwa_btns.addWidget(b_copy_pwa)

    b_open_pwa = QPushButton("Apri nel Browser", c_pwa)
    b_open_pwa.setMinimumHeight(32)
    b_open_pwa.setCursor(Qt.CursorShape.PointingHandCursor)
    b_open_pwa.setStyleSheet(_btn_qss(False))
    b_open_pwa.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(PWA_PUBLIC_URL)))
    pwa_btns.addWidget(b_open_pwa)
    pwa_btns.addStretch(1)
    l_pwa.addLayout(pwa_btns)
    vbox.addWidget(c_pwa)

    # ------------------------------------------------------------------
    # 5. MODALITA' 100% OFFLINE (OLLAMA — SOLO PC POTENTI)
    # ------------------------------------------------------------------
    c_oll, l_oll, b_oll = _make_card(
        "5. Modalità 100% Offline Locale (Opzionale — solo per PC potenti)",
        "Se il PC ha una GPU NVIDIA (>= 6 GB VRAM) o almeno 16 GB RAM, puoi installare Ollama per usare Qwen 3.5 senza internet.\n"
        "Su portatili leggeri/vecchi invece NON serve installare Ollama: usa Gemini Cloud + profilo ECO / Cloud Gemini Audio.",
        "#F59E0B",
    )
    oll_detail = QLabel("", c_oll)
    oll_detail.setWordWrap(True)
    oll_detail.setStyleSheet(f"color: {pal['text']}; font-size: 12px; border: none; background: transparent;")
    l_oll.addWidget(oll_detail)

    oll_cmd = QLabel("ollama pull qwen3.5:4b", c_oll)
    oll_cmd.setWordWrap(True)
    oll_cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    oll_cmd.setStyleSheet(
        f"color: {pal['title']}; background-color: {pal['pill_bg']}; border: 1px solid {pal['pill_border']};"
        f" border-radius: 8px; padding: 7px 10px; font-size: 12px;"
    )
    l_oll.addWidget(oll_cmd)

    oll_btns = QHBoxLayout()
    oll_btns.setSpacing(8)
    b_copy_oll = QPushButton("Copia Comando", c_oll)
    b_copy_oll.setMinimumHeight(32)
    b_copy_oll.setCursor(Qt.CursorShape.PointingHandCursor)
    b_copy_oll.setStyleSheet(_btn_qss(False))
    b_copy_oll.clicked.connect(lambda: _copy_text("ollama pull qwen3.5:4b", "Comando Ollama copiato negli appunti."))
    oll_btns.addWidget(b_copy_oll)

    b_open_oll = QPushButton("Scarica Ollama", c_oll)
    b_open_oll.setMinimumHeight(32)
    b_open_oll.setCursor(Qt.CursorShape.PointingHandCursor)
    b_open_oll.setStyleSheet(_btn_qss(False))
    b_open_oll.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://ollama.com")))
    oll_btns.addWidget(b_open_oll)
    oll_btns.addStretch(1)
    l_oll.addLayout(oll_btns)
    vbox.addWidget(c_oll)

    scroll.setWidget(inner)
    root.addWidget(scroll, 1)

    def refresh_status():
        has_gem = bool((db.get_setting("gemini_api_key", "") or "").strip())
        hw = detect_hardware()
        prof = get_active_profile()
        stt_pref = get_stt_engine()
        cloud_stt = should_use_cloud_stt()

        b_gem.setText("Attiva" if has_gem else "Da configurare")
        b_gem.setStyleSheet(_badge_qss("#10B981" if has_gem else "#F59E0B"))
        stt_lbl = "Cloud Gemini Audio attivo" if cloud_stt else f"Whisper '{prof.whisper_model}' ({prof.whisper_device})"
        gem_status_detail.setText(
            f"Hardware rilevato: {prof.badge_text} · Trascrizione: {stt_lbl} (impostazione: {stt_pref})."
        )

        # Drive / Calendar
        cal_ok = False
        drv_ok = False
        try:
            from core.calendar_sync import calendar_manager
            from core.flow_groups import flow_groups
            cal_ok = calendar_manager.has_token_file() and not calendar_manager.is_auth_expired()
            drv_ok = flow_groups.has_token()
        except Exception:
            pass
        if drv_ok and cal_ok:
            b_drv.setText("Connesso")
            b_drv.setStyleSheet(_badge_qss("#10B981"))
            drv_detail.setText("Google Drive API (drive.file) e Google Calendar sono entrambi attivi.")
        elif drv_ok or cal_ok:
            b_drv.setText("Parziale")
            b_drv.setStyleSheet(_badge_qss("#38BDF8"))
            drv_detail.setText(f"Drive API: {'Attiva' if drv_ok else 'Non connessa'} · Calendar: {'Attivo' if cal_ok else 'Non connesso'}.")
        else:
            b_drv.setText("Opzionale")
            b_drv.setStyleSheet(_badge_qss("#94A3B8"))
            drv_detail.setText("Non ancora connesso: collega il tuo account Google per sincronizzare PC e Telefono/Tablet.")

        # Social / Amici
        if social_client.is_authenticated():
            me = social_client.current_user() or {}
            uname = me.get("username") or "utente"
            b_soc.setText(f"@{uname}")
            b_soc.setStyleSheet(_badge_qss("#10B981"))
            soc_detail.setText(f"Connesso come @{uname}: puoi aggiungere amici e scambiare pacchetti .flownote.")
        elif social_client.is_configured():
            b_soc.setText("Pronto al Login")
            b_soc.setStyleSheet(_badge_qss("#38BDF8"))
            soc_detail.setText("Server Supabase pronto: apri Amici per accedere o registrare il tuo @username.")
        else:
            b_soc.setText("Da configurare")
            b_soc.setStyleSheet(_badge_qss("#F59E0B"))
            soc_detail.setText("Project URL e Anon Key Supabase non ancora impostati.")

        # Ollama
        oll_ok = is_ollama_available(timeout=0.4)
        b_oll.setText("Online" if oll_ok else "Opzionale")
        b_oll.setStyleSheet(_badge_qss("#10B981" if oll_ok else "#94A3B8"))
        rec_oll = prof.llm_default_model or "qwen3.5:4b"
        oll_cmd.setText(f"ollama pull {rec_oll}")
        oll_detail.setText(
            f"Ollama locale rilevato ({rec_oll} consigliato per il tuo PC)."
            if oll_ok
            else f"Ollama non attivo ({'consigliato su questo PC con GPU' if hw.has_cuda else 'non necessario su questo PC: usa Gemini Cloud'})."
        )

    refresh_status()
    return container, refresh_status


class SetupGuideDialog(QDialog):
    """Finestra dedicata per la configurazione guidata di tutti i servizi di FlowLocal."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        theme_key: str = "obsidian",
        reading_mode: bool = False,
        on_open_settings: Optional[Callable[[int], None]] = None,
        on_open_social: Optional[Callable[[], None]] = None,
        on_open_gemini_guide: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self._theme_key = theme_key
        self._reading_mode = reading_mode
        self._pal = _resolve_palette(theme_key, reading_mode=reading_mode)

        self.setWindowTitle(f"Centro Configurazione & Guide — FlowLocal v{APP_VERSION}")
        self.setMinimumSize(700, 560)
        self.resize(780, 650)
        self.setModal(True)
        self.setStyleSheet(
            f"QDialog {{ background-color: {self._pal['dialog_bg']}; color: {self._pal['text']}; }}"
            f"QScrollArea {{ background: transparent; border: none; }}"
        )
        self.setWindowIcon(get_icon("info", theme_key=theme_key))
        apply_win11_titlebar(self, theme_key, reading_mode=reading_mode)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(2)
        title_lbl = QLabel("Attiva Tutte le Funzioni di FlowLocal", self)
        title_lbl.setStyleSheet(f"color: {self._pal['title']}; font-size: 18px; font-weight: 700;")
        sub_lbl = QLabel(
            "Segui questi passaggi per usare FlowLocal su PC potenti, portatili leggeri, tablet e smartphone e condividere note con gli amici.",
            self,
        )
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet(f"color: {self._pal['subtitle']}; font-size: 12px;")
        hdr_col.addWidget(title_lbl)
        hdr_col.addWidget(sub_lbl)
        hdr.addLayout(hdr_col, 1)

        refresh_btn = QPushButton("Aggiorna Stato", self)
        refresh_btn.setMinimumHeight(32)
        refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_btn.setStyleSheet(
            f"QPushButton {{ background-color: {self._pal['btn_bg']}; color: {self._pal['btn_text']};"
            f" border: 1px solid {self._pal['btn_border']}; border-radius: 8px; padding: 0 12px; font-size: 12px; }}"
            f"QPushButton:hover {{ background-color: {self._pal['btn_hover_bg']}; }}"
        )
        hdr.addWidget(refresh_btn)
        root.addLayout(hdr)

        self._feedback_lbl = QLabel("", self)
        self._feedback_lbl.setWordWrap(True)
        self._feedback_lbl.setStyleSheet(f"color: #10B981; font-size: 12px; font-weight: 600;")
        self._feedback_lbl.setVisible(False)
        root.addWidget(self._feedback_lbl)

        def _handle_settings(tab_idx: int):
            self.accept()
            if on_open_settings is not None:
                on_open_settings(tab_idx)

        def _handle_social():
            self.accept()
            if on_open_social is not None:
                on_open_social()

        def _handle_feedback(msg: str):
            self._feedback_lbl.setText(msg)
            self._feedback_lbl.setVisible(bool(msg))

        content, self._refresh_fn = build_setup_guide_content(
            self,
            theme_key=theme_key,
            reading_mode=reading_mode,
            on_open_settings=_handle_settings if on_open_settings else None,
            on_open_social=_handle_social if on_open_social else None,
            on_open_gemini_guide=on_open_gemini_guide,
            on_status_feedback=_handle_feedback,
        )
        refresh_btn.clicked.connect(self._refresh_fn)
        root.addWidget(content, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close_btn = QPushButton("Chiudi", self)
        close_btn.setMinimumHeight(34)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            f"QPushButton {{ background-color: {self._pal['btn_bg']}; color: {self._pal['btn_text']};"
            f" border: 1px solid {self._pal['btn_border']}; border-radius: 8px; padding: 0 16px; font-size: 12px; }}"
            f"QPushButton:hover {{ background-color: {self._pal['btn_hover_bg']}; }}"
        )
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)
