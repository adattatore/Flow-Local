"""
FlowLocalHub (PyQt6)
Centro di controllo desktop minimal-dark (960x640).

Layout:
- Sidebar fissa a sinistra (210 px): titolo, stato motore, navigazione, promemoria scorciatoia.
- QStackedWidget a 4 pagine:
  1. Cronologia     — ricerca fissa + lista scorrevole delle trascrizioni
  2. Note           — ricerca fissa + esportazione Markdown + lista note
  3. Dizionario     — form fisso (alias -> parola corretta) + lista regole
  4. Stili & Prompt — selettore modalità + editor System Prompt

Regole UI (AGENTS.md §7): solo QSS valido Qt6, form/ricerche fuori dalla QScrollArea
con altezza minima esplicita, liste scorrevoli anti-compressione.
"""

from datetime import datetime, date as dt_date, timedelta
from typing import Callable, Dict, List, Optional, Any, Tuple
import ctypes
from ctypes import wintypes
import json
import os
import re
import sys
import tempfile
import threading
import time
import pyperclip
try:
    import psutil
except ImportError:
    psutil = None

# Compatibilità PyAV >= 13/14 con Faster-Whisper
try:
    import av
    if hasattr(av, "open"):
        _orig_av_open = av.open
        def _safe_av_open(*args, **kwargs):
            kwargs.pop("metadata_errors", None)
            return _orig_av_open(*args, **kwargs)
        av.open = _safe_av_open
    if hasattr(av, "container") and hasattr(av.container, "core") and hasattr(av.container.core, "open"):
        av.container.core.open = _safe_av_open
except Exception:
    pass

import math
import random

from PyQt6.QtCore import (
    Qt, QTimer, QThread, pyqtSignal, QPoint, QPointF, QRect, QRectF, QLineF,
    QSettings, QByteArray, QSize, QDate, QLocale,
    QPropertyAnimation, QParallelAnimationGroup, QEasingCurve,
)
from PyQt6.QtGui import (
    QPainter, QPen, QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QPainterPath, QRadialGradient,
    QLinearGradient, QCursor, QPolygonF, QIcon, QPixmap, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
)
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QCalendarWidget, QCheckBox, QDateEdit, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget, QGraphicsView, QGraphicsScene, QGraphicsItem,
    QComboBox, QFontComboBox, QSlider, QSpinBox, QTreeWidget, QTreeWidgetItem, QSplitter
)

from database import db
from core.exporter import export_to_md, export_to_docx, export_to_pdf, export_to_tex
from core.audio_sync import archive_audio_for_note, save_note_audio_sync, load_note_audio_sync, resolve_audio_path
from ui.scientific_editor import DictationGhostLineEdit, ScientificNoteEditor, strip_markdown_syntax
from ui.rsvp_reader import RsvpReaderModal, tokenize_rsvp_markdown
from ui.audio_sync_bar import AudioSyncBar
from ui.notes_tree import (
    SamsungNotesTreeWidget,
    ROLE_NODE_DATA,
    ROLE_COUNT,
    ROLE_FOLDER_COLOR,
    ROLE_IS_FOLDER,
    ROLE_LOCKED_FOLDER,
    ROLE_STATUS_ICON,
    ROLE_ACTIVITY_DOT,
    make_vector_folder_icon,
)
from ui.command_palette import GlobalCommandPalette
from ui.toast_manager import ToastManager, DiagnosticsDialog
from ui.whats_new import WhatsNewDialog, has_unread_whats_new, should_auto_show_whats_new
from ui.onboarding_wizard import OnboardingWizardDialog, should_show_onboarding
from core.logging_config import APP_VERSION
from core.cloud_sync import cloud_sync
from core.note_bundle import export_note_bundle_to_file
from core.social_sync import social_client
from core.whis_agent import WhisAgent, WhisStreamWorker
from ui.side_document_pane import SideDocumentPane
from ui.social_hub_page import SocialHubPage
from ui.send_note_dialog import SendNoteDialog
from core.audio_feedback import (
    audio_feedback, MODE_VOICE, MODE_SOFT_CHIME, MODE_MUTE,
    VOICE_PRESETS, DEFAULT_VOICE_KEY, TEST_PHRASE
)
from core.audio_ducker import audio_ducker


import logging
logger = logging.getLogger("FlowLocalHub")

from ui.themes import (
    GPU_AVAILABLE,
    _DARK_THEME_KEYS,
    _is_dark_theme,
    _THEME_PALETTES,
    FONT_PRESETS,
    _resolve_font_family,
    _resolve_palette,
    get_hub_qss,
    HUB_QSS,
    MODE_TABS,
    _format_timestamp,
)
from ui.theme_widgets import (
    MorphologicalSlidingPill,
    ThemedPushButton,
    _make_button,
    _make_divider,
    _make_empty_state,
    _make_label,
    ScrollList,
    _make_card,
    ThemeRevealOverlay,
    AuroraDivider,
    SlidingStackedWidget,
    AnimatedSegmentedBox,
    ShimmerStatusBanner,
)
from ui.orb_radial_menu import (
    InAppVoiceOrbWidget,
    OrbRadialMenuOverlay,
    RADIAL_WORLD_ITEMS,
    TopOrbAnchorWidget,
    WORLD_BY_KEY,
)
from ui.icons import get_icon, get_pixmap, apply_win11_titlebar, resolve_icon_color
from ui.flownotes_ribbon import FlowNotesRibbonWidget
from ui.floating_whis_chat import FloatingWhisChat
from ui.settings_dialog import HubSettingsDialog, GeminiKeyGuideDialog, GEMINI_AISTUDIO_URL
from ui.setup_guide_dialog import SetupGuideDialog
from ui.update_dialog import UpdateAvailableDialog, UpdateCheckWorker
from core.gemini_client import (
    add_runtime_engine_listener,
    get_active_runtime_engine,
    is_ollama_available,
)
from core.flow_groups import (
    CHANNEL_KIND_NOTES,
    CHANNEL_KIND_POSTS,
    CHANNEL_KIND_RESOURCES,
    CHANNEL_KIND_SCHEDULE,
    DEFAULT_GROUP_PERMISSIONS,
    GROUP_PRESETS,
    NOTE_STATUS_MAINTENANCE,
    NOTE_STATUS_PUBLISHED,
    WRITE_POLICY_ADMIN_ONLY,
    WRITE_POLICY_EVERYONE,
    flow_groups,
    group_sidebar_state,
    normalize_hex_color,
    normalize_role,
)
from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from ui.group_channel_views import (
    CreateGroupCategoryDialog,
    CreateGroupChannelDialog,
)
from ui.flownotes_workspace import (
    EditorPane,
    GroupDiscordRail,
    JoinOrCreateGroupDialog,
    TabContext,
    WorkspaceSwitcherButton,
    _make_color_dot_icon,
)
from ui.flowtime_widgets import (
    FLOWTIME_COLOR_PALETTE,
    LinkEventNoteDialog,
    TimelineQuickAddDialog,
    FlowTimeCalendarWidget,
    FlowTimeTodoSidebar,
    FlowTimeDayTimeline,
    FlowTimeWeekView,
    PomodoroPopover,
    PomodoroRingWidget,
    ExamAddDialog,
)
from ui.study_widgets import (
    AudioTranscribeThread,
    ExtractFlashcardsThread,
    _AutoSaveNoteThread,
    _SummarizeNoteThread,
    DocumentImportThread,
    CloudQueueProcessThread,
    NewSubjectTopicDialog,
    ConnectNoteDialog,
    AutoLinkThread,
    KnowledgeGraphWidget,
    QuickRuleDialog,
    SpotifyMiniBar,
    TimeMachineDialog,
)


class _GroupBoardLoadWorker(QThread):
    """Worker asincrono non bloccante per caricare bacheca e note di un FlowGroup."""

    loaded = pyqtSignal(int, int, dict, object, bool)  # req_id, group_id, board_data, open_board_pane, in_new_tab
    failed = pyqtSignal(int, int, str, object)         # req_id, group_id, err_msg, open_board_pane

    def __init__(
        self,
        request_id: int,
        group_rec: Dict[str, Any],
        author_name: str,
        open_board_pane: Optional[EditorPane] = None,
        in_new_tab: bool = False,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._req_id = int(request_id)
        self._group_rec = dict(group_rec or {})
        self._group_id = int(self._group_rec.get("id") or 0)
        self._author_name = author_name or "Studente"
        self._open_board_pane = open_board_pane
        self._in_new_tab = bool(in_new_tab)

    def run(self):
        try:
            from core.flow_groups import FlowGroupsManager, flow_groups as _fg_singleton
            mgr = FlowGroupsManager(
                credentials_path=_fg_singleton.credentials_path,
                token_path=_fg_singleton.token_path,
            )
            board_data = mgr.get_group_board_data(
                self._group_rec,
                current_author=self._author_name,
            )
            self.loaded.emit(
                self._req_id,
                self._group_id,
                board_data,
                self._open_board_pane,
                self._in_new_tab,
            )
        except Exception as exc:
            self.failed.emit(
                self._req_id,
                self._group_id,
                str(exc),
                self._open_board_pane,
            )


class _GroupMutationWorker(QThread):
    """Worker asincrono per eseguire mutazioni FlowGroups (colore, ruoli, permessi, stato, delete, publish) senza bloccare la UI."""

    succeeded = pyqtSignal(str, int, object)  # action_name, group_id, result
    failed = pyqtSignal(str, int, str)        # action_name, group_id, err_msg

    def __init__(
        self,
        action_name: str,
        group_id: int,
        fn: Callable[[Any], Any],
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._action_name = action_name
        self._group_id = int(group_id)
        self._fn = fn

    def run(self):
        try:
            from core.flow_groups import FlowGroupsManager, flow_groups as _fg_singleton
            mgr = FlowGroupsManager(
                credentials_path=_fg_singleton.credentials_path,
                token_path=_fg_singleton.token_path,
            )
            res = self._fn(mgr)
            self.succeeded.emit(self._action_name, self._group_id, res)
        except Exception as exc:
            self.failed.emit(self._action_name, self._group_id, str(exc))


class _GroupChannelLoadWorker(QThread):
    """Worker asincrono per caricare dati di un canale FlowGroup (posts, schedule, resources)."""

    loaded = pyqtSignal(int, int, str, str, dict)  # req_id, group_id, channel_id, kind, payload
    failed = pyqtSignal(int, int, str, str)        # req_id, group_id, channel_id, err_msg

    def __init__(
        self,
        request_id: int,
        group_rec: Dict[str, Any],
        channel_meta: Dict[str, Any],
        author_name: str,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._req_id = int(request_id)
        self._group_rec = dict(group_rec or {})
        self._group_id = int(self._group_rec.get("id") or 0)
        self._channel_meta = dict(channel_meta or {})
        self._channel_id = str(self._channel_meta.get("id") or "")
        self._channel_kind = str(self._channel_meta.get("kind") or CHANNEL_KIND_POSTS)
        self._author_name = author_name or "Studente"

    def run(self):
        try:
            from core.flow_groups import FlowGroupsManager, flow_groups as _fg_singleton
            mgr = FlowGroupsManager(
                credentials_path=_fg_singleton.credentials_path,
                token_path=_fg_singleton.token_path,
            )
            manifest = mgr.read_group_manifest(self._group_rec)
            ch_meta = mgr._find_channel_in_manifest(manifest, self._channel_id) or self._channel_meta
            kind = str(ch_meta.get("kind") or self._channel_kind)
            if kind == CHANNEL_KIND_SCHEDULE:
                items = mgr.list_channel_schedule(self._group_rec, self._channel_id)
            elif kind == CHANNEL_KIND_RESOURCES:
                items = mgr.list_channel_resources(self._group_rec, self._channel_id)
            else:
                items = mgr.list_channel_posts(self._group_rec, self._channel_id)
            is_adm = mgr.is_admin(self._group_rec, manifest=manifest, author=self._author_name)
            can_wr = mgr.can_write_channel(self._group_rec, ch_meta, manifest=manifest, author=self._author_name)
            ident = mgr._current_author_identity(self._author_name)
            payload = {
                "items": items,
                "is_admin": is_adm,
                "can_write": can_wr,
                "author": ident["name"],
                "permissions": dict(manifest.get("permissions") or DEFAULT_GROUP_PERMISSIONS),
                "loading": False,
            }
            self.loaded.emit(self._req_id, self._group_id, self._channel_id, kind, payload)
        except Exception as exc:
            self.failed.emit(self._req_id, self._group_id, self._channel_id, str(exc))


class FlowLocalHub(QMainWindow):
    note_added = pyqtSignal()
    flowtime_sync_done = pyqtSignal(bool, str)
    _aiRuntimeSignal = pyqtSignal(str)
    _ollamaProbeSignal = pyqtSignal(bool)
    _cloudSyncDoneSignal = pyqtSignal(dict)
    _avatarLoadedSignal = pyqtSignal(bytes)
    _calendarAuthDoneSignal = pyqtSignal(bool, str)
    _socialPollDoneSignal = pyqtSignal(dict)

    def __init__(self, on_device_changed: Optional[Callable] = None, engine=None):
        super().__init__()
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings, True)
        self._ollama_detected: Optional[bool] = None
        self._account_avatar_pixmap: Optional[QPixmap] = None
        self._account_avatar_url_loaded: str = ""
        self._cloud_sync_running: bool = False
        self._startup_checks_done: bool = False
        self._toast_manager = ToastManager(self)
        self._theme_reveal_overlay: Optional[ThemeRevealOverlay] = None
        self._aiRuntimeSignal.connect(self._on_ai_runtime_changed, Qt.ConnectionType.QueuedConnection)
        self._ollamaProbeSignal.connect(self._on_ollama_probe_finished, Qt.ConnectionType.QueuedConnection)
        self._cloudSyncDoneSignal.connect(self._on_cloud_sync_done, Qt.ConnectionType.QueuedConnection)
        self._socialPollDoneSignal.connect(self._on_social_poll_done, Qt.ConnectionType.QueuedConnection)
        self._avatarLoadedSignal.connect(self._on_avatar_loaded, Qt.ConnectionType.QueuedConnection)
        self._calendarAuthDoneSignal.connect(self._on_calendar_auth_finished, Qt.ConnectionType.QueuedConnection)
        add_runtime_engine_listener(lambda lbl: self._aiRuntimeSignal.emit(lbl))
        # API pubblica mantenuta per compatibilità con main.py / pipeline audio
        self.on_device_changed = on_device_changed
        self.engine = engine
        self.live_volume = 0.0
        self._transcribe_thread = None
        self._import_thread = None
        self._autolink_thread = None
        self._live_rec_session = None
        self._live_rec_pane = None
        self._live_rec_tab_id = None
        self._live_rec_note_id = None
        self._note_cards: Dict[int, QFrame] = {}
        self._ft_editing_event_id: Optional[int] = None

        # Blocco 4: Pomodoro Focus Timer & Time Machine state
        self._pomo_mode: str = "focus"  # "focus" | "break"
        self._pomo_focus_mins: int = 25
        self._pomo_break_mins: int = 5
        self._pomo_total_secs: int = 25 * 60
        self._pomo_remaining_secs: int = 25 * 60
        self._pomo_running: bool = False
        self._pomo_timer = QTimer(self)
        self._pomo_timer.setInterval(1000)
        self._pomo_timer.timeout.connect(self._on_pomo_tick)

        self._nk_last_snapshot_ts: float = 0.0
        self._nk_dirty_for_snapshot: bool = False
        self._nk_group_board_cache: Dict[int, Dict[str, Any]] = {}
        self._nk_group_load_req_id: int = 0
        self._nk_group_load_workers: List[_GroupBoardLoadWorker] = []
        self._nk_group_mutation_workers: List[_GroupMutationWorker] = []
        self._nk_loading_group_ids: set = set()
        self._nk_pending_default_ch_pane: Dict[int, EditorPane] = {}
        self._nk_channel_data_cache: Dict[Tuple[int, str], Dict[str, Any]] = {}
        self._nk_channel_load_req_id: int = 0
        self._nk_channel_load_workers: List[_GroupChannelLoadWorker] = []
        self._nk_active_workspace_group_id: Optional[int] = None

        self.setWindowTitle("FlowLocal Hub")
        self.resize(1120, 680)
        self.setMinimumSize(920, 580)
        settings = QSettings("FlowLocal", "Hub")
        saved_theme = str(settings.value("theme", "obsidian") or "obsidian")
        self._current_theme = saved_theme if saved_theme in _THEME_PALETTES else "obsidian"
        raw_rm = settings.value("reading_mode", False)
        self._reading_mode = str(raw_rm).lower() in ("true", "1", "yes") if not isinstance(raw_rm, bool) else raw_rm
        saved_fp = str(settings.value("font_preset", "auto") or "auto")
        self._font_preset = saved_fp if saved_fp in FONT_PRESETS else "auto"
        self._custom_font_family = str(settings.value("custom_font_family", "") or "")
        try:
            self._font_scale = max(90, min(120, int(settings.value("font_scale", 100) or 100)))
        except Exception:
            self._font_scale = 100
        ThemedPushButton.current_theme = self._current_theme
        ThemedPushButton.reading_mode = self._reading_mode
        self.setStyleSheet(
            get_hub_qss(
                self._current_theme,
                self._reading_mode,
                font_preset=self._font_preset,
                custom_font=self._custom_font_family,
                font_scale=self._font_scale,
            )
        )

        self.note_added.connect(self._refresh_notekeeper)
        self.flowtime_sync_done.connect(self._on_ft_sync_finished)
        try:
            from core.calendar_sync import calendar_manager
            calendar_manager.add_sync_listener(lambda ok, msg: self.flowtime_sync_done.emit(ok, msg))
        except Exception:
            pass

        self._current_mode_name = MODE_TABS[0][1]
        self._last_transcription_marker = None
        self._last_whis_marker = None

        # Assistente Whis condiviso e monitoraggio
        self.whis_agent = WhisAgent()
        self.whis_hud = None
        self._active_whis_worker = None
        self.wake_listener = None
        self.is_handsfree_enabled = True
        self.on_handsfree_changed: Optional[Callable[[bool], None]] = None
        self.whis_agent.status_changed.connect(self._on_whis_status_changed)
        self.whis_agent.interaction_saved.connect(self._on_whis_interaction_saved)

        # Inizializzazione Gestore Coda Cloud Controllata (Anti-Lag Gaming)
        self.cloud_sync = cloud_sync
        self._cloud_queue_thread = None

        self._nk_current_filter_folder_id: Optional[int] = None
        self._build_ui()
        self._sync_editor_typography()
        self._refresh_current_page()

        # Scorciatoia globale Command Palette (Ctrl+K) e toggle rapido Whis (Ctrl+Shift+W)
        self._cmd_palette_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._cmd_palette_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._cmd_palette_shortcut.activated.connect(self._open_command_palette)

        self._floating_whis_shortcut = QShortcut(QKeySequence("Ctrl+Shift+W"), self)
        self._floating_whis_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._floating_whis_shortcut.activated.connect(self._toggle_floating_whis)

        for seq, target_p in (("Ctrl+1", 1), ("Ctrl+2", 7), ("Ctrl+3", 0)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            sc.activated.connect(lambda p=target_p: self._on_nav_clicked(p))

        # Sync iniziale e periodico Google Calendar & Cloud Account in background (se connesso)
        QTimer.singleShot(1500, self._startup_google_calendar_sync)
        QTimer.singleShot(2200, self._startup_cloud_sync)
        self.gcal_sync_timer = QTimer(self)
        self.gcal_sync_timer.timeout.connect(self._periodic_google_calendar_sync)
        self.gcal_sync_timer.start(120000)

        # Aggiornamento leggero della Cronologia: ricostruisce solo se arrivano nuovi dettati
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_new_transcriptions)
        self.poll_timer.start(2500)

        # Timer leggero Coda Cloud (ogni 10s, sola lettura disco, 0 CPU / 0 GPU)
        self.cloud_poll_timer = QTimer(self)
        self.cloud_poll_timer.timeout.connect(self._poll_cloud_queue)
        self.cloud_poll_timer.start(10000)
        self._poll_cloud_queue()

        # Polling leggero Inbox Note & Richieste Amicizia Supabase (solo se autenticato)
        self._last_social_unread_id: Optional[str] = None
        self.social_poll_timer = QTimer(self)
        self.social_poll_timer.timeout.connect(self._poll_social_notifications)
        self.social_poll_timer.start(45000)
        QTimer.singleShot(2800, self._poll_social_notifications)

        # Probe asincrono non bloccante per banner onboarding su PC senza Ollama né chiave Gemini
        threading.Thread(
            target=self._probe_ollama_worker,
            daemon=True,
            name="FlowLocal-OllamaProbe",
        ).start()

    # -----------------------------------------------------------------
    # API pubblica
    # -----------------------------------------------------------------
    def update_live_volume(self, rms_normalized: float):
        """Chiamato dal thread audio: memorizza solo il valore (nessuna operazione UI cross-thread)."""
        self.live_volume = float(rms_normalized)

    def closeEvent(self, event):
        if getattr(self, "_live_rec_session", None) is not None and self._live_rec_session.is_running():
            try:
                self._stop_live_recording()
            except Exception:
                pass
        self._save_nk_snapshot_if_dirty("Chiusura finestra")
        if hasattr(self, "save_workspace_session_state"):
            try:
                self.save_workspace_session_state()
            except Exception:
                pass
        event.ignore()
        self.hide()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_windows_titlebar_theme(self._current_theme)
        self._refresh_current_page()
        self._refresh_system_status_pill()
        if hasattr(self, "_toast_manager"):
            self._toast_manager.reposition()
        if hasattr(self, "orb_radial_menu"):
            QTimer.singleShot(0, self.orb_radial_menu.sync_geometry)
        if hasattr(self, "top_orb"):
            QTimer.singleShot(0, self.top_orb.sync_geometry)
        if hasattr(self, "floating_whis"):
            QTimer.singleShot(0, self.floating_whis.sync_parent_bounds)
        if not self._startup_checks_done:
            self._startup_checks_done = True
            QTimer.singleShot(700, self._run_startup_health_checks)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.sync_geometry()
        if hasattr(self, "top_orb"):
            self.top_orb.sync_geometry()
        if hasattr(self, "floating_whis"):
            self.floating_whis.sync_parent_bounds()
        if hasattr(self, "_toast_manager"):
            self._toast_manager.reposition()

    def get_active_in_app_orb(self) -> Optional[InAppVoiceOrbWidget]:
        """Restituisce l'unico vero Voice Orb in-app se FlowLocal è visibile e in primo piano."""
        orb_w = getattr(self, "top_orb", None)
        if orb_w is None or not self.isVisible() or self.isMinimized():
            return None
        try:
            if QApplication.activeWindow() is self or self.isActiveWindow():
                return orb_w
            if sys.platform == "win32":
                fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
                if fg_hwnd and fg_hwnd == int(self.winId()):
                    return orb_w
        except Exception:
            pass
        return None

    def _on_top_orb_clicked(self):
        if hasattr(self, "top_orb") and self.top_orb.is_dictating():
            eng = getattr(self, "engine", None)
            if eng is not None and hasattr(eng, "toggle_recording_click"):
                eng.toggle_recording_click()
                return
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.toggle_immediate()

    def show_toast(
        self,
        message: str,
        title: str = "",
        level: str = "info",
        duration_ms: int = 5200,
        action_label: str = "",
        on_action: Optional[Callable[[], None]] = None,
    ):
        """Mostra una notifica toast non bloccante in basso a destra nell'Hub."""
        if hasattr(self, "_toast_manager") and self._toast_manager is not None:
            self._toast_manager.show_toast(
                message=message,
                title=title,
                level=level,
                duration_ms=duration_ms,
                action_label=action_label,
                on_action=on_action,
            )

    def _active_is_dark(self) -> bool:
        return _is_dark_theme(getattr(self, "_current_theme", "obsidian"))

    def _active_palette(self) -> dict:
        return _resolve_palette(
            getattr(self, "_current_theme", "obsidian"),
            getattr(self, "_reading_mode", False),
            font_preset=getattr(self, "_font_preset", "auto"),
            custom_font=getattr(self, "_custom_font_family", ""),
        )

    def _apply_windows_titlebar_theme(self, theme_key: str, reading_mode: Optional[bool] = None):
        """Sincronizza la barra del titolo nativa di Windows 10/11 con il tema attivo."""
        if sys.platform != "win32":
            return
        if reading_mode is None:
            reading_mode = getattr(self, "_reading_mode", False)
        try:
            import ctypes
            hwnd = int(self.winId())
            if not hwnd:
                return
            dwmapi = ctypes.windll.dwmapi
            is_dark = 1 if _is_dark_theme(theme_key) else 0
            dark_val = ctypes.c_int(is_dark)
            dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
            if reading_mode:
                cap_hex = 0x000D1115 if is_dark else 0x00D0E5EF  # #15110D / #EFE5D0 (BGR)
                text_hex = 0x00E0EBF5 if is_dark else 0x00141F2A
            else:
                caption_colors = {
                    "obsidian": 0x000B0705,             # #05070B (BGR)
                    "light": 0x00FFFFFF,                # #FFFFFF (BGR)
                    "orb": 0x00FFFDF0,                  # #F0FDFF (BGR)
                    "dark_orb": 0x0050320E,             # #0E3250 (BGR)
                    "ghibli_spring": 0x00E8F3ED,        # #EDF3E8 (BGR)
                    "pixel_chill": 0x00444037,          # #374044 (BGR)
                    "katana": 0x001A1A1F,               # #1F1A1A (BGR)
                    "tactical_hud": 0x001D1813,         # #13181D (BGR)
                    "industrial_mecha": 0x001E1C1A,     # #1A1C1E (BGR)
                    "amber_crt": 0x0009121A,            # #1A1209 (BGR)
                    "starfield_alabaster": 0x00DDE4E6,  # #E6E4DD (BGR)
                    "cyber_synthwave": 0x00240E16,      # #160E24 (BGR)
                }
                cap_hex = caption_colors.get(theme_key, 0x000B0705)
                text_hex = 0x00FCFAF8 if is_dark else 0x002A170F
            cap_val = ctypes.c_int(cap_hex)
            dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap_val), ctypes.sizeof(cap_val))
            text_val = ctypes.c_int(text_hex)
            dwmapi.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_val), ctypes.sizeof(text_val))
        except Exception:
            pass

    # -----------------------------------------------------------------
    # Struttura principale (Rail Globale sinistro + 4 MONDI: FlowType | FlowNotes | FlowTime | Whis)
    # -----------------------------------------------------------------
    def _build_ui(self):
        root = QWidget()
        root.setObjectName("HubRoot")
        root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(root)

        root_hbox = QHBoxLayout(root)
        root_hbox.setContentsMargins(0, 0, 0, 0)
        root_hbox.setSpacing(0)

        self.nav_buttons_by_page: Dict[int, QPushButton] = {}

        # Rail Globale persistente a sinistra: Orb in cima, Quaderno & Gruppi al centro, Utility in basso
        self.nk_group_rail = GroupDiscordRail(
            theme_key=self._current_theme,
            is_dark=self._active_is_dark(),
            parent=root,
        )
        self.nk_group_rail.set_theme(self._current_theme, self._active_palette(), is_dark=self._active_is_dark())
        self.nk_group_rail.workspaceSelected.connect(self._on_nk_workspace_selected)
        self.nk_group_rail.graphRequested.connect(lambda: self._on_nav_clicked(3))
        self.nk_group_rail.flashcardsRequested.connect(lambda: self._on_nav_clicked(2))
        self.nk_group_rail.socialRequested.connect(lambda: self._on_nav_clicked(9))
        self.nk_group_rail.joinOrCreateRequested.connect(self._on_nk_join_or_create_group)
        self.nk_group_rail.changeGroupColorRequested.connect(self._on_nk_change_group_color)
        self.nk_group_rail.openGroupBoardRequested.connect(
            lambda gid: self._open_group_board_in_pane(self._active_nk_pane(), gid, in_new_tab=True)
        )
        self.nk_group_rail.copyDriveLinkRequested.connect(self._on_nk_copy_group_drive_link)
        self.nk_group_rail.removeGroupRequested.connect(self._on_nk_remove_group)
        self.nk_group_rail.nodeDroppedOnWorkspace.connect(self._on_nk_node_dropped_on_rail)
        self.top_orb_anchor = self.nk_group_rail.orb_anchor
        self._populate_global_rail_utilities()
        root_hbox.addWidget(self.nk_group_rail, 0)

        right_shell = QWidget(root)
        right_shell.setStyleSheet("background: transparent;")
        main_layout = QVBoxLayout(right_shell)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        main_layout.addWidget(self._build_flowtype_subbar())

        # Ordine spaziale direzionale: FlowNotes (home) -> FlowTime (Calendario) -> FlowType (Trascrizione) -> Whis
        self.pages = SlidingStackedWidget(
            duration_ms=280,
            spatial_ranks={
                1: 0,   # FlowNotes: Quaderno
                2: 1,   # FlowNotes: Flashcard
                3: 2,   # FlowNotes: Grafo
                7: 10,  # FlowTime: Calendario
                9: 15,  # Social: Account, Amici & Inbox
                0: 20,  # FlowType: Trascrizione
                5: 21,  # FlowType: Dizionario & Snippet
                6: 22,  # FlowType: Stili & Prompt
                4: 30,  # Whis
            },
        )
        self.pages.setObjectName("Pages")
        self.pages.addWidget(self._build_flowtype_page())             # Index 0: 🎙️ FlowType
        self.pages.addWidget(self._build_flowstudy_notekeeper_page()) # Index 1: 📓 FlowNotes - Quaderno
        self.pages.addWidget(self._build_flowstudy_flashcards_page()) # Index 2: 📓 FlowNotes - Flashcard
        self.pages.addWidget(self._build_flowstudy_graph_page())      # Index 3: 📓 FlowNotes - Grafo
        self.pages.addWidget(self._build_whis_page())                 # Index 4: ✨ Whis
        self.pages.addWidget(self._build_dictionary_page())           # Index 5: 📖 Dizionario & Snippet
        self.pages.addWidget(self._build_styles_page())               # Index 6: ⚙️ Stili & Prompt
        self.pages.addWidget(self._build_flowtime_page())             # Index 7: 🗓️ FlowTime
        self.pages.addWidget(QWidget())                               # Index 8: Slot legacy (reindirizzato a FlowTime Scadenze)
        self.social_page = SocialHubPage(
            theme_key=self._current_theme,
            palette=self._active_palette(),
            is_dark=self._active_is_dark(),
            parent=self,
        )
        self.social_page.noteImported.connect(self._on_social_note_imported)
        self.social_page.badgeCountChanged.connect(self._update_social_badge)
        self.pages.addWidget(self.social_page)                        # Index 9: 👥 Account, Amici & Inbox
        self.nav_buttons_by_page[9] = self.nk_group_rail.social_btn
        self.pages.currentChanged.connect(self._sync_top_nav_state)
        main_layout.addWidget(self.pages, 1)
        root_hbox.addWidget(right_shell, 1)

        # Ventaglio radiale compatto + UNICO vero Voice Orb in primo piano all'apice
        self.orb_radial_menu = OrbRadialMenuOverlay(
            self,
            anchor_widget=self.top_orb_anchor,
            theme_key=self._current_theme,
            is_dark=self._active_is_dark(),
        )
        self.top_orb = InAppVoiceOrbWidget(
            self,
            anchor_widget=self.top_orb_anchor,
            is_dark=self._active_is_dark(),
        )
        self.in_app_orb_overlay = self.top_orb
        self.orb_radial_menu.set_top_orb_widget(self.top_orb)
        self.top_orb.set_radial_menu(self.orb_radial_menu)
        self.top_orb.raise_()

        self.top_orb_anchor.hoverEntered.connect(lambda: self.top_orb.set_hovered(True))
        self.top_orb_anchor.hoverEntered.connect(self.orb_radial_menu.schedule_open)
        self.top_orb_anchor.hoverLeft.connect(lambda: self.top_orb.set_hovered(False))
        self.top_orb_anchor.hoverLeft.connect(self.orb_radial_menu.schedule_close)
        self.top_orb_anchor.clicked.connect(self._on_top_orb_clicked)
        self.orb_radial_menu.worldSelected.connect(self._on_nav_clicked)
        self.orb_radial_menu.openProgressChanged.connect(self.top_orb.set_menu_open_factor)

        self.floating_whis = FloatingWhisChat(
            agent=self.whis_agent,
            theme_key=self._current_theme,
            palette=self._active_palette(),
            is_dark=self._active_is_dark(),
            parent=self,
        )
        self.floating_whis.hide()
        self.floating_whis.insertIntoNoteRequested.connect(self._on_floating_whis_insert_into_note)
        self.floating_whis.replaceSelectionRequested.connect(self._on_floating_whis_replace_selection)
        self.floating_whis.calendarDataChanged.connect(self._refresh_flowtime_page)
        self.floating_whis.noteDataChanged.connect(self._refresh_notekeeper)

        self._refresh_pomo_subjects()
        self._update_pomo_ui()
        self._refresh_weekly_study_summary()

        self._active_world_key = "notes"
        self._on_nav_clicked(1)

    def _rail_utility_qss(self, active: bool = False, accent_col: str = "") -> str:
        pal = self._active_palette()
        hover_bg = pal.get("nav_hover") or "rgba(148, 163, 184, 0.16)"
        checked_bg = pal.get("pill_hover_bg") or "rgba(56, 189, 248, 0.16)"
        bd = accent_col or pal.get("accent") or "#38BDF8"
        if active:
            return (
                f"QPushButton {{ background-color: {checked_bg}; border: 1px solid {bd}; "
                f"border-radius: 7px; padding: 0px; min-height: 25px; max-height: 25px; color: {bd}; font-weight: 700; }}"
                f"QPushButton:hover {{ background-color: {hover_bg}; }}"
            )
        return (
            f"QPushButton {{ background-color: transparent; border: 1px solid transparent; "
            f"border-radius: 7px; padding: 0px; min-height: 25px; max-height: 25px; }}"
            f"QPushButton:hover {{ background-color: {hover_bg}; }}"
            f"QPushButton:checked {{ background-color: {checked_bg}; border: 1px solid {bd}; }}"
        )

    def _populate_global_rail_utilities(self):
        """Popola i controlli utility globali in fondo al Rail sinistro (recuperando spazio verticale)."""
        rail = self.nk_group_rail

        # 1. Pomodoro ambient (click apre popover verso destra)
        self.pomo_top_pill = ThemedPushButton("")
        self.pomo_top_pill.setObjectName("RailUtilityBtn")
        self.pomo_top_pill.setIcon(get_icon("clock", theme_key=self._current_theme, role="subtitle", size=14))
        self.pomo_top_pill.setIconSize(QSize(14, 14))
        self.pomo_top_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pomo_top_pill.setToolTip("Timer Pomodoro — Avvia una sessione Focus senza lasciare la pagina")
        self.pomo_top_pill.setStyleSheet(self._rail_utility_qss())
        self.pomo_top_pill.clicked.connect(self._toggle_pomo_popover)
        rail.add_utility_button(0, 0, self.pomo_top_pill)

        self.pomo_popover = PomodoroPopover(parent=self)
        self.pomo_popover.set_theme(self._active_palette(), self._active_is_dark(), self._reading_mode)
        self.pomo_popover.presetRequested.connect(self._set_pomo_preset)
        self.pomo_popover.toggleRunRequested.connect(self._toggle_pomo_running)
        self.pomo_popover.resetRequested.connect(self._reset_pomo)
        self.pomo_popover.toggleModeRequested.connect(self._toggle_pomo_mode)

        self.pomo_ring = self.pomo_popover.ring
        self.pomo_subject_combo = self.pomo_popover.subject_combo
        self.pomo_start_btn = self.pomo_popover.start_btn
        self.pomo_mode_switch_btn = self.pomo_popover.mode_switch_btn
        self.pomo_custom_focus_spin = self.pomo_popover.custom_focus_spin
        self.pomo_custom_break_spin = self.pomo_popover.custom_break_spin

        # 2. Mini-player Spotify (popover leggero accanto al Rail)
        self.spotify_rail_btn = ThemedPushButton("")
        self.spotify_rail_btn.setObjectName("RailUtilityBtn")
        self.spotify_rail_btn.setIcon(get_icon("music", theme_key=self._current_theme, role="subtitle", size=14))
        self.spotify_rail_btn.setIconSize(QSize(14, 14))
        self.spotify_rail_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.spotify_rail_btn.setToolTip("Controlli Spotify")
        self.spotify_rail_btn.setStyleSheet(self._rail_utility_qss())
        self.spotify_rail_btn.clicked.connect(self._toggle_spotify_popover)
        rail.add_utility_button(0, 1, self.spotify_rail_btn)

        self.spotify_popover = QFrame(self)
        self.spotify_popover.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.spotify_popover.setObjectName("SpotifyPopover")
        sp_lay = QHBoxLayout(self.spotify_popover)
        sp_lay.setContentsMargins(10, 8, 10, 8)
        sp_lay.setSpacing(6)
        self.spotify_bar = SpotifyMiniBar(self.spotify_popover)
        self.spotify_bar.set_theme_mode(self._active_is_dark())
        sp_lay.addWidget(self.spotify_bar)
        self.spotify_popover.hide()

        # 3. Modalità Lettura (checkable)
        self.reading_mode_btn = ThemedPushButton("")
        self.reading_mode_btn.setObjectName("RailUtilityBtn")
        self.reading_mode_btn.setCheckable(True)
        self.reading_mode_btn.setChecked(self._reading_mode)
        self.reading_mode_btn.setIcon(get_icon("book", theme_key=self._current_theme, role="subtitle", size=14))
        self.reading_mode_btn.setIconSize(QSize(14, 14))
        self.reading_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reading_mode_btn.setToolTip("Modalità Lettura: toni caldi per la vista")
        self.reading_mode_btn.setStyleSheet(self._rail_utility_qss(active=self._reading_mode))
        self.reading_mode_btn.toggled.connect(self._toggle_reading_mode)
        rail.add_utility_button(1, 0, self.reading_mode_btn)

        # 4. Novità & Suggerimenti
        self.whats_new_btn = ThemedPushButton("")
        self.whats_new_btn.setObjectName("RailUtilityBtn")
        self.whats_new_btn.setIcon(get_icon("lightbulb", theme_key=self._current_theme, role="subtitle", size=14))
        self.whats_new_btn.setIconSize(QSize(14, 14))
        self.whats_new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.whats_new_btn.setToolTip("Novità, bug fix e suggerimenti nascosti")
        self.whats_new_btn.setStyleSheet(self._rail_utility_qss())
        self.whats_new_btn.clicked.connect(self._open_whats_new_dialog)
        rail.add_utility_button(1, 1, self.whats_new_btn)
        self._refresh_whats_new_badge()

        # 5. Stato AI / GPU (compatto 25x25, click apre diagnostica)
        self.system_status_pill = QPushButton("●")
        self.system_status_pill.setObjectName("RailUtilityBtn")
        self.system_status_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.system_status_pill.setToolTip("Stato motori AI e sincronizzazione — Clicca per aprire la diagnostica")
        self.system_status_pill.clicked.connect(self._open_diagnostics_dialog)
        rail.add_utility_button(2, 0, self.system_status_pill)
        self._refresh_system_status_pill()

        # 6. Impostazioni
        self.settings_btn = ThemedPushButton("")
        self.settings_btn.setObjectName("RailUtilityBtn")
        self.settings_btn.setIcon(get_icon("settings", theme_key=self._current_theme, role="subtitle", size=14))
        self.settings_btn.setIconSize(QSize(14, 14))
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_btn.setToolTip("Impostazioni FlowLocal")
        self.settings_btn.setStyleSheet(self._rail_utility_qss())
        self.settings_btn.clicked.connect(self._on_open_settings_clicked)
        rail.add_utility_button(2, 1, self.settings_btn)

        # 7. Avatar Account Google sul fondo del Rail
        self.account_badge_btn = QPushButton("")
        self.account_badge_btn.setObjectName("RailAccountBtn")
        self.account_badge_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.account_badge_btn.setIconSize(QSize(26, 26))
        self.account_badge_btn.setToolTip("Account Google & Stato Sincronizzazione")
        self.account_badge_btn.clicked.connect(self._on_account_badge_clicked)
        rail.set_account_button(self.account_badge_btn)
        self._refresh_account_badge()

    def _toggle_spotify_popover(self):
        if not hasattr(self, "spotify_popover") or not hasattr(self, "spotify_rail_btn"):
            return
        if self.spotify_popover.isVisible():
            self.spotify_popover.hide()
            return
        pal = self._active_palette()
        bg = pal.get("dialog_bg") or pal.get("card_bg") or "#111827"
        bd = pal.get("card_border") or pal.get("border") or "#334155"
        self.spotify_popover.setStyleSheet(
            f"QFrame#SpotifyPopover {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 10px; }}"
        )
        self.spotify_popover.adjustSize()
        pos = self.spotify_rail_btn.mapToGlobal(QPoint(self.spotify_rail_btn.width() + 12, 0))
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 8, min(pos.x(), geo.right() - self.spotify_popover.width() - 8))
            y = max(geo.top() + 8, min(pos.y(), geo.bottom() - self.spotify_popover.height() - 8))
            pos = QPoint(x, y)
        self.spotify_popover.move(pos)
        self.spotify_popover.show()
        self.spotify_popover.raise_()

    def _make_circular_account_icon(self, avatar_px: Optional[QPixmap], initials: str, synced: bool) -> QIcon:
        from PyQt6.QtGui import QPainterPath
        size = 22
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if avatar_px and not avatar_px.isNull():
            path = QPainterPath()
            path.addEllipse(0, 0, size - 2, size - 2)
            p.setClipPath(path)
            scaled = avatar_px.scaled(size - 2, size - 2, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(0, 0, scaled)
            p.setClipping(False)
        else:
            p.setBrush(QColor("#6366F1" if synced else "#64748B"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(0, 0, size - 2, size - 2)
            p.setPen(QColor("#FFFFFF"))
            f = p.font()
            f.setPixelSize(10)
            f.setBold(True)
            p.setFont(f)
            p.drawText(0, 0, size - 2, size - 2, Qt.AlignmentFlag.AlignCenter, initials[:2].upper() or "G")

        # Indicatore verde/grigio di sync in basso a destra
        dot_col = QColor("#10B981") if synced else QColor("#94A3B8")
        p.setBrush(dot_col)
        p.setPen(QPen(QColor("#0F172A"), 1.5))
        p.drawEllipse(size - 9, size - 9, 8, 8)
        p.end()
        return QIcon(pm)

    def _refresh_account_badge(self):
        if not hasattr(self, "account_badge_btn"):
            return
        acc = db.get_google_account()
        connected = flow_groups.has_token()
        name = acc.get("display_name") or acc.get("email") or ("Google Sync" if connected else "Accedi Google")
        short_name = name.split()[0] if " " in name else name
        if len(short_name) > 14:
            short_name = short_name[:13] + "…"
        initials = "".join(w[0] for w in name.split()[:2]) or "G"
        avatar_url = acc.get("avatar_url") or ""
        if connected and avatar_url and avatar_url != self._account_avatar_url_loaded:
            self._account_avatar_url_loaded = avatar_url
            def _dl(url=avatar_url):
                try:
                    import urllib.request
                    with urllib.request.urlopen(url, timeout=6) as resp:
                        self._avatarLoadedSignal.emit(resp.read())
                except Exception:
                    pass
            threading.Thread(target=_dl, daemon=True).start()
        elif not connected:
            self._account_avatar_pixmap = None
            self._account_avatar_url_loaded = ""

        self.account_badge_btn.setText("")
        self.account_badge_btn.setIcon(self._make_circular_account_icon(self._account_avatar_pixmap, initials, connected))
        self.account_badge_btn.setIconSize(QSize(26, 26))
        self.account_badge_btn.setStyleSheet(
            "QPushButton { background-color: transparent; border: none; border-radius: 16px; padding: 0px; }"
            "QPushButton:hover { background-color: rgba(148, 163, 184, 0.16); }"
        )
        tip = f"{acc.get('display_name') or 'Account Google'}\n{acc.get('email') or ''}".strip() if connected else "Clicca per accedere con Google e sincronizzare"
        self.account_badge_btn.setToolTip(tip)

    def _on_avatar_loaded(self, raw_bytes: bytes):
        pm = QPixmap()
        if pm.loadFromData(raw_bytes):
            self._account_avatar_pixmap = pm
            self._refresh_account_badge()

    def _on_account_badge_clicked(self):
        menu = QMenu(self)
        acc = db.get_google_account()
        connected = flow_groups.has_token()
        gemini_ok = bool((db.get_setting("gemini_api_key", "") or "").strip())

        if connected:
            hdr = menu.addAction(f"{acc.get('display_name') or 'Account Google'} ({acc.get('email') or 'connesso'})")
        else:
            hdr = menu.addAction("Account Google non connesso")
        hdr.setEnabled(False)

        gem_act = menu.addAction(f"Chiave Gemini: {'Attiva (Sync)' if gemini_ok else 'Mancante'}")
        gem_act.setEnabled(False)
        menu.addSeparator()

        sync_act = menu.addAction(get_icon("refresh", theme_key=self._current_theme, size=14), "Sincronizza ora")
        sync_act.triggered.connect(lambda: self._run_cloud_sync(interactive=not connected))

        if connected:
            disc_act = menu.addAction(get_icon("close", theme_key=self._current_theme, role="danger", size=14), "Disconnetti")
            def _disconnect():
                flow_groups.disconnect_drive()
                self._refresh_account_badge()
                self._refresh_notekeeper()
            disc_act.triggered.connect(_disconnect)
        else:
            login_act = menu.addAction(get_icon("cloud", theme_key=self._current_theme, size=14), "Accedi con Google")
            login_act.triggered.connect(lambda: self._run_cloud_sync(interactive=True))

        menu.exec(self.account_badge_btn.mapToGlobal(QPoint(self.account_badge_btn.width() + 8, -32)))

    def _startup_cloud_sync(self):
        if flow_groups.has_token():
            self._run_cloud_sync(interactive=False)

    def _run_cloud_sync(self, interactive: bool = False):
        if self._cloud_sync_running:
            return
        self._cloud_sync_running = True
        if interactive:
            try:
                flow_groups.get_drive_service(interactive=True)
                self._refresh_account_badge()
            except Exception as exc:
                self._cloud_sync_running = False
                QMessageBox.warning(self, "Accesso Google", str(exc))
                return

        def _worker():
            try:
                res = cloud_sync.sync_with_drive(interactive=False)
                self._cloudSyncDoneSignal.emit(res)
            except Exception as e:
                self._cloudSyncDoneSignal.emit({"error": str(e)})

        threading.Thread(target=_worker, daemon=True).start()

    def _on_cloud_sync_done(self, res: dict):
        self._cloud_sync_running = False
        self._refresh_account_badge()
        if res.get("gemini_key_imported") and hasattr(self, "_refresh_ai_onboarding_and_badge"):
            self._refresh_ai_onboarding_and_badge()
        if res.get("theme_imported"):
            self._current_theme = db.get_setting("theme", "obsidian")
            self._reading_mode = db.get_setting("reading_mode", "0") == "1"
            QSettings("FlowLocal", "Hub").setValue("theme", self._current_theme)
            QSettings("FlowLocal", "Hub").setValue("reading_mode", self._reading_mode)
            self._apply_theme_change()
        if res.get("notes_imported", 0) > 0:
            self._refresh_notekeeper()
        if res.get("events_imported", 0) > 0 or res.get("exams_imported", 0) > 0:
            self._refresh_current_page()

    def _build_flowtype_subbar(self) -> QFrame:
        subbar = AnimatedSegmentedBox(
            box_object_name="SubNavBar",
            pill_object_name="SubSlidingPill",
            duration_ms=260,
        )
        subbar.setFixedHeight(38)
        self.flowtype_subbar = subbar

        layout = QHBoxLayout(subbar)
        layout.setContentsMargins(24, 4, 24, 4)
        layout.setSpacing(6)

        self.flowtype_sub_group = QButtonGroup(self)
        self.flowtype_sub_group.setExclusive(True)
        for idx, (lbl, page_idx) in enumerate([
            ("Dettatura · Statistiche", 0),
            ("Dizionario · Snippet", 5),
            ("Stili · Impostazioni", 6),
        ]):
            btn = ThemedPushButton(lbl)
            btn.setObjectName("SubNavBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=page_idx: self._on_nav_clicked(p))
            self.flowtype_sub_group.addButton(btn, idx)
            self.nav_buttons_by_page[page_idx] = btn
            layout.addWidget(btn)
            subbar.register_button(btn)

        layout.addStretch(1)
        return subbar

    def _sync_top_nav_state(self, page_idx: int):
        if hasattr(self, "flowtype_subbar"):
            self.flowtype_subbar.setVisible(page_idx in (0, 5, 6))

        if page_idx in (1, 2, 3):
            world_key = "notes"
        elif page_idx == 7:
            world_key = "calendar"
        elif page_idx in (0, 5, 6):
            world_key = "transcription"
        else:
            world_key = getattr(self, "_active_world_key", "notes")
        self._active_world_key = world_key

        if hasattr(self, "top_orb"):
            self.top_orb.set_active_world(world_key)
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.set_active_world(world_key)
        if hasattr(self, "floating_whis") and self.floating_whis.isVisible():
            self.floating_whis.set_context(self._collect_whis_ui_context())

        if page_idx in self.nav_buttons_by_page:
            self.nav_buttons_by_page[page_idx].setChecked(True)

        if hasattr(self, "fn_sidebar_view_btns") and page_idx in self.fn_sidebar_view_btns:
            self.fn_sidebar_view_btns[page_idx].setChecked(True)
        if hasattr(self, "fn_fc_view_btns") and page_idx in self.fn_fc_view_btns:
            self.fn_fc_view_btns[page_idx].setChecked(True)
        if hasattr(self, "fn_graph_view_btns") and page_idx in self.fn_graph_view_btns:
            self.fn_graph_view_btns[page_idx].setChecked(True)
        if hasattr(self, "fn_focus_view_btns") and page_idx in self.fn_focus_view_btns:
            self.fn_focus_view_btns[page_idx].setChecked(True)
        if hasattr(self, "nk_group_rail"):
            self.nk_group_rail.set_graph_active(page_idx == 3)
            self.nk_group_rail.set_flashcards_active(page_idx == 2)
            self.nk_group_rail.set_social_active(page_idx == 9)

    def _set_theme(self, theme_key: str):
        if theme_key not in _THEME_PALETTES or theme_key == self._current_theme:
            return
        self._current_theme = theme_key
        QSettings("FlowLocal", "Hub").setValue("theme", theme_key)
        db.set_setting("theme", theme_key)
        self._apply_theme_change()
        cloud_sync.push_account_config_to_drive(async_bg=True)

    def _toggle_reading_mode(self, checked: bool):
        if bool(checked) == self._reading_mode:
            return
        self._reading_mode = bool(checked)
        QSettings("FlowLocal", "Hub").setValue("reading_mode", self._reading_mode)
        db.set_setting("reading_mode", "1" if self._reading_mode else "0")
        self._apply_theme_change()
        cloud_sync.push_account_config_to_drive(async_bg=True)

    def _set_font_preset(self, preset_key: str):
        if preset_key not in FONT_PRESETS or preset_key == self._font_preset:
            return
        self._font_preset = preset_key
        QSettings("FlowLocal", "Hub").setValue("font_preset", preset_key)
        self._apply_typography_change()

    def _set_custom_font_family(self, family: str):
        clean_fam = (family or "").strip()
        if not clean_fam:
            return
        if self._font_preset == "custom" and self._custom_font_family == clean_fam:
            return
        self._font_preset = "custom"
        self._custom_font_family = clean_fam
        settings = QSettings("FlowLocal", "Hub")
        settings.setValue("font_preset", "custom")
        settings.setValue("custom_font_family", clean_fam)
        self._apply_typography_change()

    def _set_font_scale(self, scale_pct: int):
        clamped = max(90, min(120, int(scale_pct or 100)))
        if clamped == self._font_scale:
            return
        self._font_scale = clamped
        QSettings("FlowLocal", "Hub").setValue("font_scale", clamped)
        self._apply_typography_change()

    def _sync_editor_typography(self):
        resolved_font = _resolve_font_family(
            self._current_theme,
            self._font_preset,
            self._custom_font_family,
        )
        for pane_attr in ("nk_pane_left", "nk_pane_right"):
            pane = getattr(self, pane_attr, None)
            if pane is not None and hasattr(pane.editor_body, "set_typography"):
                pane.editor_body.set_typography(resolved_font, self._font_scale)

    def _step_nk_font_scale(self, delta: int):
        cur = int(getattr(self, "_font_scale", 100) or 100)
        self._set_font_scale(max(90, min(120, cur + int(delta))))

    def _apply_typography_change(self):
        p_sync = self._active_palette()
        is_dark = self._active_is_dark()
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.close_immediate()
        if hasattr(self, "pages") and hasattr(self.pages, "_abort_active_animation"):
            self.pages._abort_active_animation()
        self.setUpdatesEnabled(False)
        self.setStyleSheet(
            get_hub_qss(
                self._current_theme,
                self._reading_mode,
                font_preset=self._font_preset,
                custom_font=self._custom_font_family,
                font_scale=self._font_scale,
            )
        )
        self._sync_editor_typography()
        if hasattr(self, "top_orb"):
            self.top_orb.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "nk_doc_pane"):
            self.nk_doc_pane.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "social_page"):
            self.social_page.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "floating_whis"):
            self.floating_whis.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        for sb_attr in ("nk_group_shimmer_banner", "nk_ai_shimmer_banner", "fc_shimmer_banner"):
            sb = getattr(self, sb_attr, None)
            if sb is not None:
                sb.set_theme(p_sync, is_dark=is_dark)
        if hasattr(self, "flowtype_subbar") and hasattr(self.flowtype_subbar, "sync_pill_geometry"):
            QTimer.singleShot(0, self.flowtype_subbar.sync_pill_geometry)
        self.setUpdatesEnabled(True)
        if hasattr(self, "top_orb"):
            self.top_orb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.top_orb.sync_geometry()
            QTimer.singleShot(0, self.top_orb.sync_geometry)
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            self.orb_radial_menu.setEnabled(True)
            self.orb_radial_menu.setMouseTracking(True)
            self.orb_radial_menu.sync_geometry()
            QTimer.singleShot(0, self.orb_radial_menu.sync_geometry)

    def _apply_theme_change(self):
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.close_immediate()
        if hasattr(self, "pages") and hasattr(self.pages, "_abort_active_animation"):
            self.pages._abort_active_animation()
        prev_overlay = getattr(self, "_theme_reveal_overlay", None)
        if prev_overlay is not None:
            try:
                prev_overlay.close_immediate()
            except Exception:
                pass
            self._theme_reveal_overlay = None

        old_pixmap = self.grab() if self.isVisible() else None
        ThemedPushButton.current_theme = self._current_theme
        ThemedPushButton.reading_mode = self._reading_mode
        is_dark = self._active_is_dark()
        if hasattr(self, "nk_col3_layout"):
            self.nk_col3_layout.setContentsMargins(0, 4, 0, 0)
        p_sync = self._active_palette()
        for pane_attr in ("nk_pane_left", "nk_pane_right"):
            pane = getattr(self, pane_attr, None)
            if pane is not None:
                pane.set_theme(self._current_theme, is_dark, self._reading_mode, p_sync)
        if hasattr(self, "nk_workspace_switcher"):
            self.nk_workspace_switcher.set_theme(self._current_theme, p_sync)
        if hasattr(self, "nk_group_rail"):
            self.nk_group_rail.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "nk_split_btn"):
            self.nk_split_btn.setIcon(get_icon("split_h", theme_key=self._current_theme, role="subtitle", size=15))
        if hasattr(self, "nk_send_to_split_btn"):
            self.nk_send_to_split_btn.setIcon(get_icon("arrow_right", theme_key=self._current_theme, role="subtitle", size=14))

        overlay = ThemeRevealOverlay(self, old_pixmap) if old_pixmap is not None else None
        if overlay is not None:
            self._theme_reveal_overlay = overlay
            overlay.destroyed.connect(lambda _o=None: setattr(self, "_theme_reveal_overlay", None))
        self.setUpdatesEnabled(False)
        self.setStyleSheet(
            get_hub_qss(
                self._current_theme,
                self._reading_mode,
                font_preset=self._font_preset,
                custom_font=self._custom_font_family,
                font_scale=self._font_scale,
            )
        )
        self._sync_editor_typography()
        self._apply_windows_titlebar_theme(self._current_theme, self._reading_mode)
        self._refresh_hub_icons()
        if hasattr(self, "nk_tree") and hasattr(self.nk_tree, "set_theme_palette"):
            self.nk_tree.set_theme_palette(self._active_palette())
        if hasattr(self, "spotify_bar"):
            self.spotify_bar.set_theme_mode(is_dark)
        if hasattr(self, "flowtype_style_title"):
            p = self._active_palette()
            st_col = p["title"] if is_dark or self._reading_mode else p["card_body"]
            self.flowtype_style_title.setStyleSheet(
                f"font-size: 12.5px; font-weight: 600; color: {st_col}; background: transparent;"
            )
        if hasattr(self, "whis_list"):
            self._refresh_whis_page()
        if hasattr(self, "nk_tree"):
            self._refresh_notekeeper()
        if hasattr(self, "ft_calendar"):
            self._refresh_flowtime_page()
        if hasattr(self, "pomo_popover"):
            self.pomo_popover.set_theme(self._active_palette(), self._active_is_dark(), self._reading_mode)
        elif hasattr(self, "pomo_ring"):
            p = self._active_palette()
            self.pomo_ring.set_theme_colors(
                p.get("accent") or p.get("nav_checked_border") or "#6366F1",
                p.get("border") or "#334155",
                p.get("title") if self._active_is_dark() or self._reading_mode else p.get("card_body"),
                p.get("muted") or "#94A3B8",
            )
        if hasattr(self, "top_orb"):
            self.top_orb.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "nk_doc_pane"):
            self.nk_doc_pane.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "social_page"):
            self.social_page.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        if hasattr(self, "floating_whis"):
            self.floating_whis.set_theme(self._current_theme, p_sync, is_dark=is_dark)
        for sb_attr in ("nk_group_shimmer_banner", "nk_ai_shimmer_banner", "fc_shimmer_banner"):
            sb = getattr(self, sb_attr, None)
            if sb is not None:
                sb.set_theme(p_sync, is_dark=is_dark)
        if hasattr(self, "flowtype_subbar") and hasattr(self.flowtype_subbar, "sync_pill_geometry"):
            QTimer.singleShot(0, self.flowtype_subbar.sync_pill_geometry)
        self.setUpdatesEnabled(True)
        if hasattr(self, "top_orb"):
            self.top_orb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.top_orb.sync_geometry()
            QTimer.singleShot(0, self.top_orb.sync_geometry)
        if hasattr(self, "orb_radial_menu"):
            self.orb_radial_menu.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            self.orb_radial_menu.setEnabled(True)
            self.orb_radial_menu.setMouseTracking(True)
            self.orb_radial_menu.sync_geometry()
            QTimer.singleShot(0, self.orb_radial_menu.sync_geometry)
        self.update()
        if overlay is not None:
            overlay.raise_()

    def _refresh_hub_icons(self):
        """Aggiorna le icone vettoriali della UI in base al tema QSS attivo."""
        tkey = getattr(self, "_current_theme", "obsidian")
        pairs = [
            ("pomo_top_pill", "clock", "accent", 14),
            ("spotify_rail_btn", "music", "subtitle", 14),
            ("reading_mode_btn", "book", "accent" if self._reading_mode else "subtitle", 14),
            ("whats_new_btn", "lightbulb", "subtitle", 14),
            ("settings_btn", "settings", "subtitle", 14),
            ("nk_new_note_btn", "plus", "accent", 15),
            ("nk_filter_menu_btn", "sliders", "subtitle", 14),
            ("import_slide_btn", "download", "text", 14),
            ("sbobina_btn", "mic", "text", 14),
            ("nk_more_btn", "more", "subtitle", 15),
            ("nk_history_btn", "clock", "subtitle", 15),
            ("nk_focus_mode_btn", "expand", "subtitle", 15),
            ("nk_studio_btn", "book", "text", 14),
            ("nk_rsvp_btn", "lightning", "text", 14),
            ("nk_ask_whis_btn", "sparkles", "accent", 14),
            ("ft_whis_btn", "sparkles", "accent", 14),
            ("ft_today_btn", "calendar", "text", 14),
            ("ft_save_btn", "save", "on_accent", 14),
            ("ft_delete_btn", "trash", "danger", 14),
            ("ft_link_note_btn", "link", "text", 14),
            ("whis_send_btn", "sparkles", "on_accent", 14),
        ]
        for attr, icon_name, role, size in pairs:
            w = getattr(self, attr, None)
            if w is not None:
                w.setIcon(get_icon(icon_name, theme_key=tkey, role=role, size=size))
                w.setIconSize(QSize(size, size))
        for rail_attr, is_act in (
            ("spotify_rail_btn", False),
            ("reading_mode_btn", bool(self._reading_mode)),
            ("settings_btn", False),
        ):
            rw = getattr(self, rail_attr, None)
            if rw is not None:
                rw.setStyleSheet(self._rail_utility_qss(active=is_act))
        self._refresh_system_status_pill()
        self._refresh_whats_new_badge()
        self._update_pomo_ui()

    def _on_nav_clicked(self, page_idx: int):
        open_deadlines_tab = False
        if page_idx == 8:
            page_idx = 7
            open_deadlines_tab = True
        self.pages.setCurrentIndex(page_idx)
        self._sync_top_nav_state(page_idx)
        self._refresh_current_page()
        if open_deadlines_tab and hasattr(self, "ft_todo_sidebar"):
            self.ft_todo_sidebar.show_tab("deadlines")

    def _refresh_current_page(self):
        idx = self.pages.currentIndex() if hasattr(self, "pages") else 0
        if idx == 0:
            self._refresh_history()
        elif idx == 1:
            self._refresh_notekeeper()
        elif idx == 2:
            self._refresh_flashcards_page()
        elif idx == 3:
            if hasattr(self, "graph_widget"):
                self.graph_widget.load_data()
        elif idx == 4:
            self._refresh_whis_page()
        elif idx == 5:
            self._refresh_dictionary()
        elif idx == 6:
            self._load_mode_prompt(self._current_mode_name)
        elif idx == 7:
            self._refresh_flowtime_page()
            self._periodic_google_calendar_sync()
        elif idx == 9 and hasattr(self, "social_page"):
            self.social_page.refresh_state()
            if social_client.is_authenticated():
                self.social_page.sync_remote_data()

    @staticmethod
    def _make_page(title: str, subtitle: str) -> (QWidget, QVBoxLayout):
        page = QWidget()
        page.setObjectName("Page")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(14)

        header = QVBoxLayout()
        header.setSpacing(2)
        header.addWidget(_make_label(title, "PageTitle"))
        header.addWidget(_make_label(subtitle, "PageSubtitle", wrap=True))
        layout.addLayout(header)
        return page, layout

    # -----------------------------------------------------------------
    # 1. PILASTRO: FLOWTYPE (SCRITTURA VOCALE & DETTATURA LIVE)
    # -----------------------------------------------------------------
    def _build_flowtype_page(self) -> QWidget:
        page, layout = self._make_page("FlowType", "Dettatura vocale in tempo reale e stili contestuali.")

        # --- 4 MINI-CARD STATISTICHE FLOWTYPE (IN ALTO) ---
        stats_box = QFrame()
        stats_box.setObjectName("FlowTypeStatsBox")
        stats_box.setStyleSheet("QFrame#FlowTypeStatsBox { background-color: transparent; border: none; }")
        st_layout = QHBoxLayout(stats_box)
        st_layout.setContentsMargins(0, 0, 0, 4)
        st_layout.setSpacing(10)

        def _make_stat_card(icon_title: str, default_val: str, subtitle: str, color_val: str = "#38BDF8"):
            card = QFrame()
            card.setObjectName("Card")
            c_layout = QVBoxLayout(card)
            c_layout.setContentsMargins(14, 12, 14, 12)
            c_layout.setSpacing(3)

            lbl_title = QLabel(icon_title)
            lbl_title.setStyleSheet("color: #94A3B8; font-size: 11px; font-weight: 600; background: transparent;")
            c_layout.addWidget(lbl_title)

            lbl_val = QLabel(default_val)
            lbl_val.setStyleSheet(f"color: {color_val}; font-size: 20px; font-weight: 700; background: transparent;")
            c_layout.addWidget(lbl_val)

            lbl_sub = QLabel(subtitle)
            lbl_sub.setStyleSheet("color: #64748B; font-size: 10px; background: transparent;")
            c_layout.addWidget(lbl_sub)
            return card, lbl_val

        card_words, self.stat_words_label = _make_stat_card("Parole", "0", "dettate con FlowLocal", "#38BDF8")
        card_wpm, self.stat_wpm_label = _make_stat_card("Velocità", "150 WPM", "parole al minuto", "#10B981")
        card_time, self.stat_time_label = _make_stat_card("Risparmio", "0 min", "rispetto a digitazione", "#A855F7")
        card_streak, self.stat_streak_label = _make_stat_card("Streak", "0 Giorni", "continuità", "#7DD3FC")

        st_layout.addWidget(card_words)
        st_layout.addWidget(card_wpm)
        st_layout.addWidget(card_time)
        st_layout.addWidget(card_streak)
        layout.addWidget(stats_box)

        # --- BANNER DISCRETO ONBOARDING AI (solo se Ollama assente e nessuna chiave Gemini) ---
        self.ai_onboarding_card = QFrame()
        self.ai_onboarding_card.setObjectName("Card")
        self.ai_onboarding_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        onb_layout = QVBoxLayout(self.ai_onboarding_card)
        onb_layout.setContentsMargins(14, 12, 14, 12)
        onb_layout.setSpacing(8)

        onb_title = _make_label("Attiva l'AI avanzata senza appesantire il PC", "CardTitle", wrap=True)
        onb_text = _make_label(
            "Collega una chiave gratuita Google AI Studio in 30 secondi per sbloccare LaTeX, Whis e OCR da screenshot.",
            "CardBody",
            wrap=True,
        )
        onb_layout.addWidget(onb_title)
        onb_layout.addWidget(onb_text)

        onb_actions = QHBoxLayout()
        onb_actions.setSpacing(8)
        onb_get_btn = _make_button("Ottieni chiave gratuita", "primary")
        onb_get_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(GEMINI_AISTUDIO_URL)))
        onb_actions.addWidget(onb_get_btn)

        onb_guide_btn = _make_button("Guida Completa Servizi", "ghost")
        onb_guide_btn.clicked.connect(self._on_open_setup_guide)
        onb_actions.addWidget(onb_guide_btn)

        onb_insert_btn = _make_button("Inserisci chiave", "ghost")
        onb_insert_btn.clicked.connect(lambda: self._on_open_settings_clicked(initial_tab=1))
        onb_actions.addWidget(onb_insert_btn)

        onb_actions.addStretch(1)
        onb_dismiss_btn = _make_button("Solo voce", "ghost")
        onb_dismiss_btn.setToolTip("Continua solo con trascrizione vocale senza AI")
        onb_dismiss_btn.clicked.connect(self._on_dismiss_ai_onboarding)
        onb_actions.addWidget(onb_dismiss_btn)
        onb_layout.addLayout(onb_actions)

        self.ai_onboarding_card.setVisible(False)
        layout.addWidget(self.ai_onboarding_card)

        # --- SELETTORE RAPIDO STILE DI DETTATURA ---
        style_box = QFrame()
        style_box.setObjectName("Card")
        s_layout = QVBoxLayout(style_box)
        s_layout.setContentsMargins(14, 12, 14, 12)
        s_layout.setSpacing(10)

        s_header = QHBoxLayout()
        s_title = QLabel("Stile di Dettatura")
        p_active = self._active_palette()
        st_col = p_active["title"] if self._active_is_dark() or getattr(self, "_reading_mode", False) else p_active["card_body"]
        s_title.setStyleSheet(f"font-size: 12.5px; font-weight: 600; color: {st_col}; background: transparent;")
        self.flowtype_style_title = s_title
        s_header.addWidget(s_title)

        self.flowtype_active_style_label = QLabel("Naturale")
        self.flowtype_active_style_label.setObjectName("Badge")
        s_header.addWidget(self.flowtype_active_style_label)
        s_header.addStretch(1)

        self.ai_engine_pill = ThemedPushButton(get_active_runtime_engine())
        self.ai_engine_pill.setObjectName("FilterPill")
        self.ai_engine_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ai_engine_pill.setToolTip("Motore AI attivo — Clicca per aprire Motore AI & Hardware")
        self.ai_engine_pill.setStyleSheet("padding: 2px 10px; font-size: 11px; min-height: 24px;")
        self.ai_engine_pill.clicked.connect(lambda: self._on_open_settings_clicked(initial_tab=1))
        s_header.addWidget(self.ai_engine_pill)

        s_layout.addLayout(s_header)

        pills_layout = QHBoxLayout()
        pills_layout.setSpacing(8)

        self.flowtype_style_group = QButtonGroup(self)
        self.flowtype_style_group.setExclusive(True)

        styles_data = [
            ("Naturale", "natural", "Riformulazione sintattica conservativa e rimozione esitazioni."),
            ("Formale", "formal", "Registro alto per documenti ufficiali, email e relazioni."),
            ("Code / Tech", "code", "Preserva l'italiano e i termini tecnici informatici dettati."),
            ("Studio / LaTeX", "study_latex", "Espressioni matematiche e formule convertite in $...$ LaTeX."),
            ("Chat", "chat", "Discorso informale, punteggiatura snella e ritmo naturale.")
        ]

        self._flowtype_style_buttons = {}
        for s_idx, (s_label, s_code, s_desc) in enumerate(styles_data):
            btn = QPushButton(s_label)
            btn.setObjectName("FilterPill")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(s_desc)
            btn.clicked.connect(lambda _c=False, code=s_code, lbl=s_label: self._on_flowtype_style_selected(code, lbl))
            self.flowtype_style_group.addButton(btn, s_idx)
            self._flowtype_style_buttons[s_code] = btn
            pills_layout.addWidget(btn)
            if s_idx == 0:
                btn.setChecked(True)

        pills_layout.addStretch(1)
        s_layout.addLayout(pills_layout)
        layout.addWidget(style_box)

        # --- STATO HOTKEY SHIFT DESTRO ---
        hotkey_box = QFrame()
        hotkey_box.setObjectName("Card")
        h_layout = QHBoxLayout(hotkey_box)
        h_layout.setContentsMargins(14, 10, 14, 10)
        h_layout.setSpacing(12)

        key_badge = QLabel("Shift Destro")
        key_badge.setObjectName("ShortcutKey")
        h_layout.addWidget(key_badge)

        h_info = QLabel("<b>Push-to-Talk principale:</b> tieni premuto Shift Destro (sotto Invio) per dettare live, rilascia per incollare con zero focus steal.<br>"
                        "<b>Push-to-Lock (Hands-Free):</b> premi <b>Ctrl Destro</b> (o <b>Alt Gr</b>) mentre tieni Shift Destro, oppure doppio tocco. <b>Shift Sinistro:</b> resta 100% libero.")
        h_info.setWordWrap(True)
        h_info.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        h_layout.addWidget(h_info, 1)

        layout.addWidget(hotkey_box)

        # --- TOOLBAR RICERCA E SVUOTA CRONOLOGIA ---
        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self.history_search = QLineEdit()
        self.history_search.setPlaceholderText("Cerca nelle trascrizioni...")
        self.history_search.setMinimumHeight(36)
        self.history_search.textChanged.connect(self._refresh_history)
        toolbar.addWidget(self.history_search, 1)

        clear_btn = _make_button("Svuota cronologia", "danger")
        clear_btn.setIcon(get_icon("trash", theme_key=self._current_theme, role="danger", size=14))
        clear_btn.clicked.connect(self._clear_history)
        toolbar.addWidget(clear_btn)
        layout.addLayout(toolbar)

        # --- LISTA TRASCRIZIONI RECENTI ---
        self.history_list = ScrollList("Nessuna trascrizione ancora. Tieni premuto Shift Destro per iniziare a dettare.")
        layout.addWidget(self.history_list, 1)
        return page

    def _build_history_page(self) -> QWidget:
        """Retrocompatibilità: rimanda a _build_flowtype_page."""
        return self._build_flowtype_page()

    def _on_flowtype_style_selected(self, style_code: str, style_label: str):
        self.flowtype_active_style_label.setText(style_label)
        if self.engine:
            self.engine.current_mode = style_code

    def _refresh_history(self):
        # Aggiornamento statistiche FlowType
        try:
            stats = db.get_statistics()
            total_words = stats.get("total_words", 0)
            saved_min = stats.get("saved_minutes", 0)
            if hasattr(self, "stat_words_label"):
                self.stat_words_label.setText(f"{total_words:,}".replace(",", "."))
            if hasattr(self, "stat_time_label"):
                if saved_min >= 60:
                    self.stat_time_label.setText(f"{saved_min // 60}h {saved_min % 60}m")
                else:
                    self.stat_time_label.setText(f"{saved_min} min")
            if hasattr(self, "stat_wpm_label"):
                wpm = stats.get("speaking_wpm", 150)
                self.stat_wpm_label.setText(f"{wpm} WPM")
            if hasattr(self, "stat_streak_label"):
                streak_days = stats.get("streak_days", 0)
                streak_txt = f"{streak_days} Giorno" if streak_days == 1 else f"{streak_days} Giorni"
                self.stat_streak_label.setText(streak_txt)
        except Exception:
            pass

        query = self.history_search.text().strip().lower() if hasattr(self, "history_search") else ""
        items = db.get_recent_transcriptions(limit=200 if query else 20)
        self._last_transcription_marker = items[0]["id"] if items else None

        if query:
            items = [
                t for t in items
                if query in (t.get("final_text") or "").lower()
                or query in (t.get("target_app") or "").lower()
                or query in (t.get("style_used") or "").lower()
            ]

        self.history_list.clear()
        if not items:
            self.history_list.show_empty("Nessun risultato." if query else None)
            return

        for t in items:
            self.history_list.add_card(self._make_history_card(t))

    def _make_history_card(self, t: Dict) -> QFrame:
        card, layout = _make_card()
        card.setMinimumHeight(96)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(_make_label(_format_timestamp(t.get("created_at")), "CardMeta"))
        if t.get("style_used"):
            meta_row.addWidget(_make_label(t["style_used"], "Badge"))
        if t.get("target_app"):
            meta_row.addWidget(_make_label(t["target_app"], "BadgeMuted"))
        meta_row.addStretch(1)

        text = t.get("final_text") or ""
        body_lbl = _make_label(text, "CardBody", wrap=True)
        body_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        fix_btn = _make_button("✏️ Correggi")
        fix_btn.setToolTip("Micro-correzione 1-clic nel Dizionario (puoi anche evidenziare una parola prima di cliccare)")
        fix_btn.clicked.connect(
            lambda _c=False, s=text, lbl=body_lbl: self._open_quick_rule_dialog(s, lbl.selectedText())
        )
        meta_row.addWidget(fix_btn)

        copy_btn = _make_button("📋 Copia")
        copy_btn.clicked.connect(lambda _c=False, s=text: self._copy_to_clipboard(s))
        meta_row.addWidget(copy_btn)
        layout.addLayout(meta_row)

        layout.addWidget(body_lbl)
        return card

    def _open_quick_rule_dialog(self, text: str, selected_fragment: str = ""):
        dlg = QuickRuleDialog(text, parent=self, selected_fragment=selected_fragment)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_dictionary()

    def _clear_history(self):
        reply = QMessageBox.question(
            self, "Svuota cronologia",
            "Eliminare definitivamente tutte le trascrizioni salvate?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            db.clear_all_transcriptions()
            self._refresh_history()

    def _poll_new_transcriptions(self):
        if not self.isVisible():
            return
        curr_page = self.pages.currentIndex() if hasattr(self, "pages") else 0
        if curr_page == 0:
            latest = db.get_recent_transcriptions(limit=1)
            marker = latest[0]["id"] if latest else None
            if marker != self._last_transcription_marker:
                self._refresh_history()
        elif curr_page == 1:
            latest_whis = db.get_whis_history(limit=1)
            whis_marker = latest_whis[0]["id"] if latest_whis else None
            if whis_marker != getattr(self, "_last_whis_marker", None):
                self._refresh_whis_page()

    # -----------------------------------------------------------------
    # 1b. WHIS
    # -----------------------------------------------------------------
    def set_whis_agent(self, agent: WhisAgent):
        """Assegna l'agente Whis condiviso e collega i listener di stato ed eventi."""
        if hasattr(self, "whis_agent") and self.whis_agent:
            try:
                self.whis_agent.status_changed.disconnect(self._on_whis_status_changed)
                self.whis_agent.interaction_saved.disconnect(self._on_whis_interaction_saved)
            except Exception:
                pass
        self.whis_agent = agent
        if hasattr(self, "floating_whis"):
            self.floating_whis.set_agent(agent)
        if self.whis_agent:
            try:
                self.whis_agent.status_changed.connect(self._on_whis_status_changed)
                self.whis_agent.interaction_saved.connect(self._on_whis_interaction_saved)
                self.whis_agent.note_created.connect(lambda _id, _title: self._refresh_notekeeper())
            except Exception:
                pass
            if hasattr(self, "whis_model_combo"):
                try:
                    saved_mode = db.get_setting("whis_model_mode", None)
                    if saved_mode:
                        self.whis_agent.set_model_mode(saved_mode)
                except Exception:
                    pass
                idx = self.whis_model_combo.findData(self.whis_agent.get_model_mode())
                if idx >= 0:
                    self.whis_model_combo.setCurrentIndex(idx)

    def _build_whis_page(self) -> QWidget:
        page, layout = self._make_page("Whis", "Assistente locale e cronologia interazioni.")

        # 1. Header & Live Status Panel (Obsidian Glass)
        status_frame = QFrame()
        status_frame.setObjectName("Card")
        sf_layout = QVBoxLayout(status_frame)
        sf_layout.setContentsMargins(14, 12, 14, 12)
        sf_layout.setSpacing(10)

        # Riga 1: Status live + Switch Mani Libere + Mostra HUD
        row1 = QHBoxLayout()
        row1.setSpacing(10)

        self.whis_status_label = QLabel("● Pronto — Mani Libere Attive (\"Whis...\")")
        self.whis_status_label.setStyleSheet("color: #34D399; font-size: 12px; font-weight: 600; background: transparent;")
        row1.addWidget(self.whis_status_label, 1)

        # Switch Mani Libere (Attivo ON di default)
        self.handsfree_switch = QPushButton("Mani Libere: ON")
        self.handsfree_switch.setObjectName("FilterPill")
        self.handsfree_switch.setCheckable(True)
        self.handsfree_switch.setChecked(self.is_handsfree_enabled)
        self.handsfree_switch.setCursor(Qt.CursorShape.PointingHandCursor)
        self.handsfree_switch.toggled.connect(self._on_handsfree_toggled)
        row1.addWidget(self.handsfree_switch)

        # Pulsante Mostra ultimo HUD
        show_hud_btn = _make_button("Mostra HUD")
        show_hud_btn.clicked.connect(self._show_last_whis_hud)
        row1.addWidget(show_hud_btn)

        sf_layout.addLayout(row1)

        # Riga 2: Selettori compatti (Modello, Audio, Voce, Prova) + Google Calendar
        row2 = QHBoxLayout()
        row2.setSpacing(10)

        lbl_mod = QLabel("Modello:")
        lbl_mod.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 600; background: transparent;")
        row2.addWidget(lbl_mod)

        self.whis_model_combo = QComboBox()
        self.whis_model_combo.setMinimumHeight(30)
        self.whis_model_combo.addItem("Auto (4B/9B)", "auto")
        self.whis_model_combo.addItem("qwen3.5:4b (Consigliato - Veloce + Vision)", "qwen3.5:4b")
        self.whis_model_combo.addItem("qwen3.5:9b (Alta Precisione + Vision)", "qwen3.5:9b")
        self.whis_model_combo.addItem("qwen3.5:2b (Leggero + Vision)", "qwen3.5:2b")
        if hasattr(self, "whis_agent") and self.whis_agent:
            cur_idx = self.whis_model_combo.findData(self.whis_agent.get_model_mode())
            if cur_idx >= 0:
                self.whis_model_combo.setCurrentIndex(cur_idx)
        self.whis_model_combo.currentIndexChanged.connect(self._on_whis_model_changed)
        row2.addWidget(self.whis_model_combo)

        lbl_audio = QLabel("Audio:")
        lbl_audio.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 600; background: transparent;")
        row2.addWidget(lbl_audio)

        self.whis_audio_combo = QComboBox()
        self.whis_audio_combo.setMinimumHeight(30)
        self.whis_audio_combo.addItem("Muto (Default)", MODE_MUTE)
        self.whis_audio_combo.addItem("Suono Morbido", MODE_SOFT_CHIME)
        self.whis_audio_combo.addItem("Voce (TTS)", MODE_VOICE)

        cur_audio_mode = audio_feedback.get_mode()
        cur_audio_idx = self.whis_audio_combo.findData(cur_audio_mode)
        if cur_audio_idx >= 0:
            self.whis_audio_combo.setCurrentIndex(cur_audio_idx)

        self.whis_audio_combo.currentIndexChanged.connect(self._on_whis_audio_mode_changed)
        audio_feedback.add_mode_listener(self._sync_whis_audio_combo)
        row2.addWidget(self.whis_audio_combo)

        lbl_voice = QLabel("Voce:")
        lbl_voice.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 600; background: transparent;")
        row2.addWidget(lbl_voice)

        self.whis_voice_combo = QComboBox()
        self.whis_voice_combo.setMinimumHeight(30)
        for k, v in VOICE_PRESETS.items():
            self.whis_voice_combo.addItem(v["label"], k)

        cur_voice = audio_feedback.get_voice_profile()
        cur_v_idx = self.whis_voice_combo.findData(cur_voice)
        if cur_v_idx >= 0:
            self.whis_voice_combo.setCurrentIndex(cur_v_idx)

        self.whis_voice_combo.currentIndexChanged.connect(self._on_whis_voice_changed)
        audio_feedback.add_voice_listener(self._sync_whis_voice_combo)
        row2.addWidget(self.whis_voice_combo)

        self.whis_voice_test_btn = _make_button("Prova")
        self.whis_voice_test_btn.setToolTip("Ascolta un'anteprima vocale con il profilo selezionato")
        self.whis_voice_test_btn.clicked.connect(self._on_whis_voice_test_clicked)
        row2.addWidget(self.whis_voice_test_btn)

        row2.addStretch(1)

        self.whis_cal_btn = _make_button("Google Calendar")
        self.whis_cal_btn.clicked.connect(self._on_connect_calendar_clicked)
        row2.addWidget(self.whis_cal_btn)

        self.whis_cal_status = QLabel()
        self.whis_cal_status.setStyleSheet("font-size: 11px; font-weight: 500; background: transparent;")
        row2.addWidget(self.whis_cal_status)
        self._update_calendar_status_ui()
        sf_layout.addLayout(row2)

        self._update_handsfree_ui(self.is_handsfree_enabled)

        layout.addWidget(status_frame)

        # 2. Barra di Ricerca Cronologia
        search_row = QHBoxLayout()
        search_row.setSpacing(10)

        self.whis_search = QLineEdit()
        self.whis_search.setPlaceholderText("🔍 Cerca nelle conversazioni con Whis…")
        self.whis_search.setMinimumHeight(36)
        self.whis_search.textChanged.connect(self._refresh_whis_page)
        search_row.addWidget(self.whis_search, 1)

        clear_btn = _make_button("🗑️ Svuota cronologia", "danger")
        clear_btn.clicked.connect(self._clear_whis_history)
        search_row.addWidget(clear_btn)

        layout.addLayout(search_row)

        # 3. Feed Cronologia Conversazioni
        self.whis_list = ScrollList("Nessuna conversazione con Whis ancora. Usa Shift Destro dicendo 'Whis...' oppure scrivi qui sotto.")
        layout.addWidget(self.whis_list, 1)

        # 4. Input Testuale Rapido in Basso
        input_bar = QHBoxLayout()
        input_bar.setSpacing(10)

        self.whis_input = DictationGhostLineEdit(dark_mode=self._active_is_dark())
        self.whis_input.setPlaceholderText("Chiedi qualcosa a Whis o incolla del codice…")
        self.whis_input.setMinimumHeight(40)
        self.whis_input.returnPressed.connect(self._send_whis_text_query)
        input_bar.addWidget(self.whis_input, 1)

        self.whis_send_btn = _make_button("Invia ✨", "primary")
        self.whis_send_btn.setMinimumHeight(40)
        self.whis_send_btn.clicked.connect(self._send_whis_text_query)
        input_bar.addWidget(self.whis_send_btn)

        layout.addLayout(input_bar)

        return page

    def _on_whis_model_changed(self):
        mode = self.whis_model_combo.currentData()
        if hasattr(self, "whis_agent") and self.whis_agent:
            self.whis_agent.set_model_mode(mode)
        try:
            if mode:
                db.set_setting("whis_model_mode", str(mode))
        except Exception:
            pass

    def _on_whis_audio_mode_changed(self):
        if not hasattr(self, "whis_audio_combo") or not self.whis_audio_combo:
            return
        mode = self.whis_audio_combo.currentData()
        if mode and mode != audio_feedback.get_mode():
            audio_feedback.set_mode(mode)

    def _sync_whis_audio_combo(self, mode: str):
        if not hasattr(self, "whis_audio_combo") or not self.whis_audio_combo:
            return
        idx = self.whis_audio_combo.findData(mode)
        if idx >= 0 and self.whis_audio_combo.currentIndex() != idx:
            self.whis_audio_combo.blockSignals(True)
            self.whis_audio_combo.setCurrentIndex(idx)
            self.whis_audio_combo.blockSignals(False)

    def _on_whis_voice_changed(self):
        if not hasattr(self, "whis_voice_combo") or not self.whis_voice_combo:
            return
        key = self.whis_voice_combo.currentData()
        if key and key != audio_feedback.get_voice_profile():
            audio_feedback.set_voice_profile(key)

    def _sync_whis_voice_combo(self, key: str):
        if not hasattr(self, "whis_voice_combo") or not self.whis_voice_combo:
            return
        idx = self.whis_voice_combo.findData(key)
        if idx >= 0 and self.whis_voice_combo.currentIndex() != idx:
            self.whis_voice_combo.blockSignals(True)
            self.whis_voice_combo.setCurrentIndex(idx)
            self.whis_voice_combo.blockSignals(False)

    def _on_whis_voice_test_clicked(self):
        """Fa pronunciare a Whis la frase di test con la voce selezionata."""
        key = self.whis_voice_combo.currentData() if hasattr(self, "whis_voice_combo") else None
        audio_feedback.preview_voice(key)

    def _update_calendar_status_ui(self):
        """Aggiorna lo stato visivo di FlowTime / Google Calendar nell'Hub (zero chiamate di rete)."""
        if not hasattr(self, "whis_cal_status") or not self.whis_cal_status:
            return
        from core.calendar_sync import calendar_manager
        if calendar_manager.has_token_file():
            self.whis_cal_status.setText("🟢 FlowTime + Google Calendar sincronizzati")
            self.whis_cal_status.setStyleSheet("color: #10B981; font-size: 11px; font-weight: 500;")
            if hasattr(self, "whis_cal_btn") and self.whis_cal_btn:
                self.whis_cal_btn.setText("📅 Google Calendar: Connesso")
        elif calendar_manager.has_credentials_file():
            self.whis_cal_status.setText("🟡 FlowTime locale attivo · credentials.json pronto")
            self.whis_cal_status.setStyleSheet("color: #F59E0B; font-size: 11px; font-weight: 500;")
            if hasattr(self, "whis_cal_btn") and self.whis_cal_btn:
                self.whis_cal_btn.setText("📅 Connetti Google Calendar")
        else:
            self.whis_cal_status.setText("🟢 FlowTime Locale Attivo (Google Sync opzionale)")
            self.whis_cal_status.setStyleSheet("color: #38BDF8; font-size: 11px; font-weight: 500;")
            if hasattr(self, "whis_cal_btn") and self.whis_cal_btn:
                self.whis_cal_btn.setText("📅 Connetti Google Calendar")

    def _on_connect_calendar_clicked(self):
        """Gestore clic pulsante autorizzazione Google Calendar."""
        from core.calendar_sync import calendar_manager
        if not calendar_manager.has_credentials_file() and not calendar_manager.has_token_file():
            QMessageBox.information(
                self,
                "Google Calendar — Configurazione Richiesta",
                "Per connettere Google Calendar a Whis:\n\n"
                "1. Vai su Google Cloud Console e crea o scarica le credenziali OAuth (tipo 'Applicazione Desktop').\n"
                "2. Salva il file come 'credentials.json' nella cartella principale del progetto:\n"
                f"{os.getcwd()}\n\n"
                "3. Clicca nuovamente su 'Connetti Google Calendar' per completare l'accesso nel browser."
            )
            return

        self.whis_cal_status.setText("⏳ Connessione in corso nel browser...")
        self.whis_cal_status.setStyleSheet("color: #38BDF8; font-size: 11px;")
        QApplication.processEvents()

        def _auth_thread():
            ok, msg = calendar_manager.authenticate(interactive=True)
            self._calendarAuthDoneSignal.emit(bool(ok), str(msg or ""))

        threading.Thread(target=_auth_thread, daemon=True, name="GoogleCalendarAuthThread").start()

    def _on_calendar_auth_finished(self, ok: bool, msg: str):
        self._update_calendar_status_ui()
        self._refresh_system_status_pill()
        if hasattr(self, "ft_calendar"):
            self._refresh_flowtime_page()
        if hasattr(self, "pomo_popover"):
            self.pomo_popover.set_theme(self._active_palette(), self._active_is_dark(), self._reading_mode)
        elif hasattr(self, "pomo_ring"):
            p = self._active_palette()
            self.pomo_ring.set_theme_colors(
                p.get("accent") or p.get("nav_checked_border") or "#6366F1",
                p.get("border") or "#334155",
                p.get("title") if self._active_is_dark() or self._reading_mode else p.get("card_body"),
                p.get("muted") or "#94A3B8",
            )
        if ok:
            self.show_toast(
                "Google Calendar connesso e sincronizzato con FlowTime.",
                title="Google Calendar",
                level="success",
            )
        else:
            self.show_toast(
                f"Impossibile completare l'autenticazione: {msg}",
                title="Google Calendar",
                level="warning",
                duration_ms=8000,
            )

    def set_wake_listener(self, listener):
        """Collega il listener hands-free e sincronizza lo stato dello switch UI."""
        if hasattr(self, "wake_listener") and self.wake_listener and hasattr(self.wake_listener, "status_message"):
            try:
                self.wake_listener.status_message.disconnect(self._on_wake_status_message)
            except Exception:
                pass
        self.wake_listener = listener
        if hasattr(listener, "status_message"):
            try:
                listener.status_message.connect(self._on_wake_status_message)
            except Exception:
                pass
        if hasattr(self, "handsfree_switch"):
            is_active = self.is_handsfree_enabled
            self.handsfree_switch.blockSignals(True)
            self.handsfree_switch.setChecked(is_active)
            self.handsfree_switch.blockSignals(False)
            self._update_handsfree_ui(is_active)

    def _on_wake_status_message(self, msg: str):
        if hasattr(self, "whis_status_label") and self.is_handsfree_enabled:
            self.whis_status_label.setText(msg)
            if "rilevato parlato" in msg.lower():
                self.whis_status_label.setStyleSheet("color: #F59E0B; font-size: 12px; font-weight: 600;")
            else:
                self.whis_status_label.setStyleSheet("color: #10B981; font-size: 12px; font-weight: 600;")

    def _on_handsfree_toggled(self, checked: bool):
        """Gestisce il click sullo switch Attivazione Mani Libere."""
        self.is_handsfree_enabled = bool(checked)
        db.set_setting("whis_handsfree_enabled", "1" if checked else "0")
        if self.wake_listener:
            if checked:
                if not self.wake_listener.isRunning():
                    self.wake_listener.set_paused(False)
                    self.wake_listener.start()
                else:
                    self.wake_listener.set_paused(False)
            else:
                self.wake_listener.set_paused(True)

        eng = getattr(self, "engine", None)
        if eng is not None and hasattr(eng, "set_always_on_mic"):
            always_prebuf = (db.get_setting("always_on_prebuffer", "0") or "0").strip().lower() in ("1", "true", "on", "yes")
            eng.set_always_on_mic(bool(checked or always_prebuf))

        self._update_handsfree_ui(checked)
        if callable(getattr(self, "on_handsfree_changed", None)):
            try:
                self.on_handsfree_changed(checked)
            except Exception:
                pass

    def _update_handsfree_ui(self, active: bool):
        """Aggiorna lo stato visivo dello switch e dei badge informativi."""
        if not hasattr(self, "handsfree_switch"):
            return

        if active:
            self.handsfree_switch.setText("Mani Libere: ON")
            self.handsfree_switch.setStyleSheet("")
            if hasattr(self, "whis_status_label"):
                self.whis_status_label.setText("● Pronto — Mani Libere Attive (\"Whis...\")")
                self.whis_status_label.setStyleSheet("color: #34D399; font-size: 12px; font-weight: 600; background: transparent;")
        else:
            self.handsfree_switch.setText("Mani Libere: OFF")
            self.handsfree_switch.setStyleSheet("")
            if hasattr(self, "whis_status_label"):
                self.whis_status_label.setText("● Pronto (Shift Destro)")
                self.whis_status_label.setStyleSheet("color: #94A3B8; font-size: 12px; font-weight: 600; background: transparent;")

    def _show_last_whis_hud(self):
        if hasattr(self, "whis_hud") and self.whis_hud:
            self.whis_hud.show_latest()

    def _on_whis_status_changed(self, status: str, query: str = ""):
        if not hasattr(self, "whis_status_label"):
            return
        if status in ("In attesa", "Risposta completata", "Pronto"):
            if getattr(self, "is_handsfree_enabled", False):
                self.whis_status_label.setText("🟢 Pronto — Mani Libere Attive (Pronuncia \"Whis...\")")
            else:
                self.whis_status_label.setText("🟢 Pronto (In ascolto su Shift Destro + \"Whis...\")")
            self.whis_status_label.setStyleSheet("color: #10B981; font-size: 12px; font-weight: 600;")
        else:
            clean_q = f': "{query[:40]}..."' if query else ""
            self.whis_status_label.setText(f"🟣 {status}{clean_q}")
            self.whis_status_label.setStyleSheet("color: #C084FC; font-size: 12px; font-weight: 600;")

    def _on_whis_interaction_saved(self, item: Dict):
        self._refresh_whis_page()

    def _refresh_whis_page(self):
        query = self.whis_search.text().strip().lower() if hasattr(self, "whis_search") else ""
        items = db.get_whis_history(search_query=query, limit=100)
        self._last_whis_marker = items[0]["id"] if items else None

        self.whis_list.clear()
        if not items:
            self.whis_list.show_empty("Nessun risultato trovato." if query else None)
            return

        for item in items:
            self.whis_list.add_card(self._make_whis_card(item))

    def _make_whis_card(self, item: Dict) -> QFrame:
        card, layout = _make_card()

        # Row 1: Header con timestamp, modello, badge clipboard e azioni
        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(_make_label(_format_timestamp(item.get("created_at")), "CardMeta"))

        model_str = item.get("model_used") or "3b"
        if "7b" in model_str.lower():
            badge_model = _make_label("🧠 7B Deep", "Badge")
            badge_model.setStyleSheet("background-color: rgba(168, 85, 247, 0.18); color: #C084FC; border: 1px solid rgba(168, 85, 247, 0.4); border-radius: 4px; padding: 1px 6px; font-size: 10px; font-weight: 600;")
            meta_row.addWidget(badge_model)
        else:
            badge_model = _make_label("⚡ 3B Fast", "Badge")
            badge_model.setStyleSheet("background-color: rgba(56, 189, 248, 0.15); color: #38BDF8; border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 4px; padding: 1px 6px; font-size: 10px; font-weight: 600;")
            meta_row.addWidget(badge_model)

        if item.get("clipboard_context"):
            clip_badge = _make_label("📎 Appunti allegati", "BadgeMuted")
            clip_badge.setStyleSheet("background-color: #1E222D; border: 1px solid #2E364A; color: #C084FC; border-radius: 4px; padding: 1px 6px; font-size: 10px;")
            clip_badge.setToolTip(str(item["clipboard_context"])[:300])
            meta_row.addWidget(clip_badge)

        meta_row.addStretch(1)

        whis_resp = item.get("whis_response") or ""
        user_q = item.get("user_query") or ""

        # Pulsante Copia
        copy_btn = _make_button("📋 Copia")
        def on_copy(_c=False, btn=copy_btn, text=whis_resp):
            self._copy_to_clipboard(text)
            btn.setText("✓ Copiato!")
            QTimer.singleShot(2000, lambda: btn.setText("📋 Copia"))
        copy_btn.clicked.connect(on_copy)
        meta_row.addWidget(copy_btn)

        # Pulsante Salva nelle Note
        save_note_btn = _make_button("📝 Salva nelle Note")
        def on_save_note(_c=False, btn=save_note_btn, q=user_q, ans=whis_resp):
            title = f"Whis: {q[:38]}" if q else "Risposta Whis"
            content = f"**Domanda:**\n{q}\n\n**Risposta di Whis:**\n{ans}"
            db.add_study_note(title=title, content_markdown=content, note_type="Note", tags="Whis, Studio")
            btn.setText("✓ Salvata!")
            btn.setEnabled(False)
            self.note_added.emit()
            QTimer.singleShot(2500, lambda: (btn.setText("📝 Salva nelle Note"), btn.setEnabled(True)))
        save_note_btn.clicked.connect(on_save_note)
        meta_row.addWidget(save_note_btn)

        # Pulsante Elimina singola card
        del_btn = _make_button("🗑️", "danger")
        del_btn.setToolTip("Elimina questa conversazione")
        del_btn.clicked.connect(lambda _c=False, item_id=item["id"]: self._delete_whis_interaction(item_id))
        meta_row.addWidget(del_btn)

        layout.addLayout(meta_row)

        p_act = self._active_palette()
        q_bg = p_act["badge_bg"]
        q_color = p_act["badge_text"]
        resp_color = p_act["card_body"]
        q_radius = p_act["input_radius"]

        # Row 2: Domanda Utente
        q_box = QFrame()
        q_box.setStyleSheet(f"background-color: {q_bg}; border: none; border-radius: {q_radius}; padding: 6px 10px;")
        q_layout = QVBoxLayout(q_box)
        q_layout.setContentsMargins(6, 4, 6, 4)
        q_lbl = _make_label(f"💬 {user_q}", "CardTitle", wrap=True)
        q_lbl.setStyleSheet(f"color: {q_color}; font-weight: 600; font-size: 13px; background: transparent;")
        q_layout.addWidget(q_lbl)
        layout.addWidget(q_box)

        # Row 3: Risposta Whis
        resp_lbl = _make_label(whis_resp, "CardBody", wrap=True)
        resp_lbl.setStyleSheet(f"color: {resp_color}; font-size: 13px; padding-top: 4px; background: transparent;")
        layout.addWidget(resp_lbl)

        return card

    def _delete_whis_interaction(self, item_id: int):
        db.delete_whis_interaction(item_id)
        self._refresh_whis_page()

    def _clear_whis_history(self):
        reply = QMessageBox.question(
            self, "Svuota cronologia Whis",
            "Eliminare definitivamente tutte le conversazioni salvate con Whis?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            db.clear_whis_history()
            self._refresh_whis_page()

    def _send_whis_text_query(self):
        query = self.whis_input.text().strip()
        if not query:
            return
        audio_feedback.stop()
        self.whis_input.clear()
        self.whis_send_btn.setEnabled(False)

        if not hasattr(self, "whis_agent") or not self.whis_agent:
            self.whis_agent = WhisAgent()

        self._on_whis_status_changed(f"Elaborazione con {self.whis_agent.select_model(query)}...", query)

        self._active_whis_worker = WhisStreamWorker(self.whis_agent, query)
        def on_finished(full_text, model):
            self.whis_send_btn.setEnabled(True)
            self._on_whis_status_changed("Pronto")
            self._refresh_whis_page()
            audio_feedback.speak_response(full_text)
        def on_error(err):
            self.whis_send_btn.setEnabled(True)
            self._on_whis_status_changed("Errore")
            QMessageBox.warning(self, "Whis", f"Errore durante la richiesta a Whis:\n{err}")

        self._active_whis_worker.finished_response.connect(on_finished)
        self._active_whis_worker.error_occurred.connect(on_error)
        self._active_whis_worker.start()

    # -----------------------------------------------------------------
    # 2. PILASTRO: FLOWSTUDY (NOTEKEEPER A 3 COLONNE & SBOBINE)
    # -----------------------------------------------------------------
    def _build_flownotes_view_bar(self, store_attr: str, include_graph: bool = True) -> QWidget:
        """Barra compatta per le viste di FlowNotes (Quaderno, Flashcard, Focus e opzionalmente Grafo)."""
        bar = AnimatedSegmentedBox(
            box_object_name="FlowNotesViewBar",
            pill_object_name="SubSlidingPill",
            duration_ms=260,
        )
        bar.setStyleSheet("QFrame#FlowNotesViewBar { background: transparent; border: none; }")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        btn_map: Dict[int, QPushButton] = {}
        grp = QButtonGroup(bar)
        grp.setExclusive(True)
        items = [
            ("Quaderno", 1),
            ("Flashcard", 2),
        ]
        if include_graph:
            items.append(("Grafo", 3))
        items.append(("Focus", 8))
        for idx, (lbl, pid) in enumerate(items):
            b = ThemedPushButton(lbl)
            b.setObjectName("SubNavBtn")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet("padding: 5px 7px; font-size: 11.5px;")
            b.clicked.connect(lambda _c=False, p=pid: self._on_nav_clicked(p))
            grp.addButton(b, idx)
            btn_map[pid] = b
            layout.addWidget(b)
            bar.register_button(b)
        setattr(self, store_attr, btn_map)
        return bar

    def _build_back_to_notebook_bar(self, subtitle_hint: str = "") -> QWidget:
        """Barra compatta con pulsante per tornare al Quaderno da Flashcard o Grafo."""
        bar = QWidget()
        bar.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        back_btn = _make_button("← Torna al Quaderno", "ghost")
        back_btn.setIcon(get_icon("notes", theme_key=self._current_theme, role="accent", size=14))
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setMinimumHeight(30)
        back_btn.clicked.connect(lambda: self._on_nav_clicked(1))
        lay.addWidget(back_btn)

        if subtitle_hint:
            hint_lbl = _make_label(subtitle_hint, "Muted")
            lay.addWidget(hint_lbl)
        lay.addStretch(1)
        return bar

    def _build_flowstudy_notekeeper_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Page")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        main_vbox = QVBoxLayout(page)
        main_vbox.setContentsMargins(0, 0, 0, 0)
        main_vbox.setSpacing(0)

        # Barra di avanzamento compatta sbobina file
        self.sbobina_progress_box = QFrame()
        self.sbobina_progress_box.setStyleSheet(
            "QFrame { background-color: #131722; border: 1px solid #1E293B; border-radius: 8px; }"
        )
        p_layout = QHBoxLayout(self.sbobina_progress_box)
        p_layout.setContentsMargins(10, 6, 10, 6)
        p_layout.setSpacing(10)

        self.sbobina_status_label = QLabel("Pronto")
        self.sbobina_status_label.setStyleSheet("color: #94A3B8; font-size: 12px; font-weight: 500;")
        p_layout.addWidget(self.sbobina_status_label, 1)

        self.sbobina_progress_bar = QProgressBar()
        self.sbobina_progress_bar.setRange(0, 100)
        self.sbobina_progress_bar.setValue(0)
        self.sbobina_progress_bar.setFixedHeight(14)
        self.sbobina_progress_bar.setTextVisible(True)
        self.sbobina_progress_bar.setStyleSheet(
            "QProgressBar { background-color: #1E293B; border-radius: 7px; text-align: center; color: #FFFFFF; font-size: 10px; font-weight: bold; min-width: 120px; }"
            "QProgressBar::chunk { background-color: #0284C7; border-radius: 7px; }"
        )
        p_layout.addWidget(self.sbobina_progress_bar, 2)

        self.sbobina_cancel_btn = _make_button("Annulla", "danger")
        self.sbobina_cancel_btn.setIcon(get_icon("close", theme_key=self._current_theme, role="danger", size=13))
        self.sbobina_cancel_btn.setMinimumHeight(28)
        self.sbobina_cancel_btn.clicked.connect(self._on_cancel_sbobina_clicked)
        p_layout.addWidget(self.sbobina_cancel_btn)

        self.sbobina_progress_box.hide()
        main_vbox.addWidget(self.sbobina_progress_box)

        # ---------------- LAYOUT FLOWNOTES CON SIDEBAR + EDITOR (Rail è globale a sinistra) ----------------
        nk_container = QFrame()
        nk_container.setObjectName("NotekeeperContainer")
        nk_container_layout = QHBoxLayout(nk_container)
        nk_container_layout.setContentsMargins(0, 0, 0, 0)
        nk_container_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(2)
        self.nk_splitter = splitter

        # ===== COLONNA 1: SIDEBAR UNICA FLOWNOTES (260px, COLLASSABILE) =====
        col1 = QWidget()
        col1.setObjectName("NKCol1")
        col1.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        col1.setMinimumWidth(248)
        col1.setMaximumWidth(360)
        self.nk_col1 = col1
        col1_layout = QVBoxLayout(col1)
        col1_layout.setContentsMargins(10, 10, 10, 10)
        col1_layout.setSpacing(8)

        # Header contestuale workspace/gruppo in cima alla Sidebar + pulsante collasso
        col1_top_row = QHBoxLayout()
        col1_top_row.setContentsMargins(0, 0, 0, 0)
        col1_top_row.setSpacing(4)

        self._nk_active_workspace_group_id: Optional[int] = None
        self.nk_workspace_switcher = WorkspaceSwitcherButton(theme_key=self._current_theme, parent=col1)
        self.nk_workspace_switcher.set_theme(self._current_theme, self._active_palette())
        self.nk_workspace_switcher.workspaceSelected.connect(self._on_nk_workspace_selected)
        self.nk_workspace_switcher.joinOrCreateRequested.connect(self._on_nk_join_or_create_group)
        self.nk_workspace_switcher.removeGroupRequested.connect(self._on_nk_remove_group)
        self.nk_workspace_switcher.openGroupBoardRequested.connect(
            lambda gid: self._open_group_board_in_pane(self._active_nk_pane(), gid, in_new_tab=True)
        )
        self.nk_workspace_switcher.copyDriveLinkRequested.connect(self._on_nk_copy_group_drive_link)
        self.nk_workspace_switcher.openGraphRequested.connect(lambda: self._on_nav_clicked(3))
        col1_top_row.addWidget(self.nk_workspace_switcher, 1)

        self.nk_hide_col1_btn = _make_button("«")
        self.nk_hide_col1_btn.setObjectName("NKCollapseBtn")
        self.nk_hide_col1_btn.setToolTip("Nascondi Sidebar FlowNotes")
        self.nk_hide_col1_btn.clicked.connect(lambda: self._hide_nk_col(0))
        col1_top_row.addWidget(self.nk_hide_col1_btn)
        col1_layout.addLayout(col1_top_row)

        # Riga unica: Ricerca (>=36px, fuori da QScrollArea) + Nuova Nota compatta + Filtro profilo/card
        search_action_row = QHBoxLayout()
        search_action_row.setContentsMargins(0, 0, 0, 0)
        search_action_row.setSpacing(5)

        self.nk_search_input = QLineEdit()
        self.nk_search_input.setPlaceholderText("Cerca note...")
        self.nk_search_input.setMinimumHeight(36)
        self.nk_search_input.textChanged.connect(self._on_nk_search_changed)
        search_action_row.addWidget(self.nk_search_input, 1)

        self.nk_new_note_btn = QPushButton("")
        self.nk_new_note_btn.setObjectName("NKNewNoteCompactBtn")
        self.nk_new_note_btn.setFixedSize(36, 36)
        self.nk_new_note_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.nk_new_note_btn.setIcon(get_icon("plus", theme_key=self._current_theme, role="accent", size=15))
        self.nk_new_note_btn.setIconSize(QSize(15, 15))
        self.nk_new_note_btn.setToolTip("Nuova nota (Ctrl+N)")
        self.nk_new_note_btn.clicked.connect(self._on_nk_new_note_clicked)
        search_action_row.addWidget(self.nk_new_note_btn)

        self.nk_filter_menu_btn = _make_button("", "ghost")
        self.nk_filter_menu_btn.setObjectName("NKToolbarIconBtn")
        self.nk_filter_menu_btn.setFixedSize(32, 36)
        self.nk_filter_menu_btn.setIcon(get_icon("sliders", theme_key=self._current_theme, role="subtitle", size=14))
        self.nk_filter_menu_btn.setIconSize(QSize(14, 14))
        self.nk_filter_menu_btn.setToolTip("Filtra profilo e Vista Card")
        self.nk_filter_menu_btn.clicked.connect(self._open_nk_sidebar_filter_menu)
        search_action_row.addWidget(self.nk_filter_menu_btn)
        col1_layout.addLayout(search_action_row)

        # Backing controls nascosti per compatibilità con filtro profilo e toggle Vista Card
        self.nk_profile_combo = QComboBox(col1)
        self.nk_profile_combo.addItems(["Tutti i profili", "Alessandro", "Giada"])
        self.nk_profile_combo.currentIndexChanged.connect(self._on_nk_profile_changed)
        self.nk_profile_combo.hide()

        self.nk_card_view_btn = _make_button("☷")
        self.nk_card_view_btn.setObjectName("NKCollapseBtn")
        self.nk_card_view_btn.setCheckable(True)
        self.nk_card_view_btn.clicked.connect(self._toggle_nk_card_view)
        self.nk_card_view_btn.hide()

        # Albero Cartelle & Sottocartelle Stile Samsung Notes (FlowNotes)
        self._nk_tree_expanded_state: Dict[str, bool] = self._load_nk_tree_expanded_state()
        self.nk_tree = SamsungNotesTreeWidget()
        self.nk_tree.setObjectName("NKTree")
        self.nk_tree.set_theme_palette(self._active_palette())
        self.nk_tree.currentItemChanged.connect(self._on_nk_tree_item_changed)
        self.nk_tree.itemExpanded.connect(lambda it: self._on_nk_tree_item_expanded_changed(it, True))
        self.nk_tree.itemCollapsed.connect(lambda it: self._on_nk_tree_item_expanded_changed(it, False))
        self.nk_tree.noteMovedToFolder.connect(self._on_nk_note_moved)
        self.nk_tree.folderMovedToParent.connect(self._on_nk_folder_moved)
        self.nk_tree.createSubfolderRequested.connect(self._on_nk_create_subfolder)
        self.nk_tree.renameFolderRequested.connect(self._on_nk_rename_folder)
        self.nk_tree.changeFolderColorRequested.connect(self._on_nk_change_folder_color)
        self.nk_tree.deleteFolderRequested.connect(self._on_nk_delete_folder)
        self.nk_tree.toggleNoteStudiedRequested.connect(self._on_nk_toggle_studied)
        self.nk_tree.toggleNoteFavoriteRequested.connect(self._on_nk_toggle_favorite)
        self.nk_tree.trashNoteRequested.connect(self._on_nk_trash_note)
        self.nk_tree.restoreNoteRequested.connect(self._on_nk_restore_note)
        self.nk_tree.permanentDeleteNoteRequested.connect(self._on_nk_permanent_delete_note)
        self.nk_tree.emptyTrashRequested.connect(self._on_nk_empty_trash)
        self.nk_tree.toggleGroupNoteMaintenanceRequested.connect(self._on_nk_toggle_group_note_maintenance)
        self.nk_tree.deleteGroupNoteRequested.connect(self._on_nk_delete_group_note)
        self.nk_tree.addNoteToFavoritesRequested.connect(self._on_nk_add_note_to_favorites)
        self.nk_tree.restoreNoteToFolderRequested.connect(self._on_nk_restore_note_to_folder)
        self.nk_tree.groupNoteMovedToSubjectRequested.connect(self._on_nk_move_group_note_subject)
        self.nk_tree.createGroupChannelRequested.connect(self._on_nk_create_group_channel_dialog)
        self.nk_tree.togglePinGroupCategoryRequested.connect(self._on_nk_toggle_pin_group_category)
        self.nk_tree.renameGroupCategoryRequested.connect(self._on_nk_rename_group_category)
        self.nk_tree.deleteGroupCategoryRequested.connect(self._on_nk_delete_group_category)
        self.nk_tree.toggleGroupChannelPolicyRequested.connect(self._on_nk_toggle_group_channel_policy)
        self.nk_tree.deleteGroupChannelRequested.connect(self._on_nk_delete_group_channel)
        self.nk_tree.newGroupNoteInSubjectRequested.connect(self._on_nk_new_group_note_in_subject)
        self.nk_tree.groupCategoryToggled.connect(self._on_nk_group_category_toggled)
        self.nk_tree.nodeLeftClicked.connect(lambda data: self._open_nk_tree_node(data, in_new_tab=False))
        self.nk_tree.nodeMiddleClicked.connect(lambda data: self._open_nk_tree_node(data, in_new_tab=True))
        self.nk_tree.nodeDoubleClicked.connect(lambda data: self._open_nk_tree_node(data, in_new_tab=True))
        self.nk_tree.openInNewTabRequested.connect(lambda data: self._open_nk_tree_node(data, in_new_tab=True))
        self.nk_tree.openInSplitRequested.connect(lambda data: self._open_nk_tree_node(data, in_split=True))
        self.nk_group_shimmer_banner = ShimmerStatusBanner(
            theme_key=self._current_theme,
            palette=self._active_palette(),
            is_dark=self._active_is_dark(),
            parent=col1,
        )
        col1_layout.addWidget(self.nk_group_shimmer_banner, 0)
        col1_layout.addWidget(self.nk_tree, 1)

        # Footer minimale della Sidebar (Importa e Sbobina vivono in Ribbon -> Whis)
        self.nk_new_sub_btn = _make_button("+ Cartella", "ghost")
        self.nk_new_sub_btn.setObjectName("NKCol1Btn")
        self.nk_new_sub_btn.setFixedHeight(30)
        self.nk_new_sub_btn.setToolTip("Crea una nuova cartella in FlowNotes")
        self.nk_new_sub_btn.clicked.connect(self._on_nk_new_subject_clicked)
        col1_layout.addWidget(self.nk_new_sub_btn)

        splitter.addWidget(col1)

        # ===== COLONNA 2 OPZIONALE: VISTA CARD (NASCOSTA DI DEFAULT PER DARE 80% ALL'EDITOR) =====
        col2 = QWidget()
        col2.setObjectName("NKCol2")
        col2.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        col2.setMinimumWidth(240)
        self.nk_col2 = col2
        col2_layout = QVBoxLayout(col2)
        col2_layout.setContentsMargins(8, 10, 8, 10)
        col2_layout.setSpacing(6)

        self.nk_show_col1_in_col2_btn = _make_button("📁 Sidebar ▸")
        self.nk_show_col1_in_col2_btn.setObjectName("NKRestorePill")
        self.nk_show_col1_in_col2_btn.setVisible(False)
        self.nk_show_col1_in_col2_btn.clicked.connect(lambda: self._show_nk_col(0))
        col2_layout.addWidget(self.nk_show_col1_in_col2_btn, 0, Qt.AlignmentFlag.AlignLeft)

        col2_hdr = QHBoxLayout()
        col2_hdr.addWidget(_make_label("VISTA CARD", "NavSectionHeader"))
        col2_hdr.addStretch(1)
        self.nk_hide_col2_btn = _make_button("«")
        self.nk_hide_col2_btn.setObjectName("NKCollapseBtn")
        self.nk_hide_col2_btn.setToolTip("Chiudi Vista Card")
        self.nk_hide_col2_btn.clicked.connect(lambda: self._toggle_nk_card_view(False))
        col2_hdr.addWidget(self.nk_hide_col2_btn)
        col2_layout.addLayout(col2_hdr)

        self.nk_notes_list = ScrollList("Nessuna nota per l'argomento selezionato.")
        self.nk_notes_list.vbox.setContentsMargins(2, 6, 6, 6)
        self.nk_notes_list.vbox.setSpacing(6)
        col2_layout.addWidget(self.nk_notes_list, 1)

        col2.setVisible(False)
        splitter.addWidget(col2)

        # ===== AREA PRINCIPALE DESTRA: WORD FLUENT RIBBON + FOGLIO EDITOR CENTRATO =====
        col3 = QWidget()
        col3.setObjectName("NKCol3")
        col3.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        col3.setMinimumWidth(420)
        self.nk_col3 = col3
        col3_layout = QVBoxLayout(col3)
        self.nk_col3_layout = col3_layout
        col3_layout.setContentsMargins(0, 4, 0, 0)
        col3_layout.setSpacing(0)

        # Word Fluent Ribbon confinato sopra l'Editor (collassato di default)
        self._nk_ribbon_collapsed_before_focus: Optional[bool] = None
        self.nk_ribbon = FlowNotesRibbonWidget(
            theme_key=self._current_theme,
            palette=self._active_palette(),
            is_dark=self._active_is_dark(),
            parent=col3,
        )
        self._wire_nk_ribbon_signals()
        col3_layout.addWidget(self.nk_ribbon, 0)

        # Pillole di ripristino sidebar (visibili solo quando la sidebar è nascosta)
        restore_bar = QHBoxLayout()
        restore_bar.setContentsMargins(12, 2, 12, 2)
        restore_bar.setSpacing(6)

        self.nk_show_col1_btn = _make_button(" Sidebar ▸")
        self.nk_show_col1_btn.setObjectName("NKRestorePill")
        self.nk_show_col1_btn.setIcon(get_icon("folder", theme_key=self._current_theme, role="subtitle", size=13))
        self.nk_show_col1_btn.setVisible(False)
        self.nk_show_col1_btn.clicked.connect(lambda: self._show_nk_col(0))
        restore_bar.addWidget(self.nk_show_col1_btn)

        self.nk_show_col2_btn = _make_button(" Card ▸")
        self.nk_show_col2_btn.setObjectName("NKRestorePill")
        self.nk_show_col2_btn.setVisible(False)
        self.nk_show_col2_btn.clicked.connect(lambda: self._toggle_nk_card_view(True))
        restore_bar.addWidget(self.nk_show_col2_btn)
        restore_bar.addStretch(1)
        col3_layout.addLayout(restore_bar)

        # Strip unificata di azioni rapide (dockata nella riga Breadcrumb sotto la Tab Bar)
        self.nk_actions_strip = QWidget(col3)
        self.nk_actions_strip.setFixedHeight(32)
        strip_lay = QHBoxLayout(self.nk_actions_strip)
        strip_lay.setContentsMargins(0, 0, 0, 0)
        strip_lay.setSpacing(4)
        strip_lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.nk_studio_btn = _make_button(" Vista Studio")
        self.nk_studio_btn.setObjectName("NKToolbarPill")
        self.nk_studio_btn.setFixedHeight(28)
        self.nk_studio_btn.setIcon(get_icon("book", theme_key=self._current_theme, role="text", size=13))
        self.nk_studio_btn.setCheckable(True)
        self.nk_studio_btn.setToolTip("Alterna Modifica e Vista Studio (Ctrl+E)")
        self.nk_studio_btn.clicked.connect(self._on_nk_studio_btn_clicked)
        strip_lay.addWidget(self.nk_studio_btn)

        self.nk_studio_shortcut = QShortcut(QKeySequence("Ctrl+E"), col3)
        self.nk_studio_shortcut.activated.connect(self._on_nk_studio_shortcut)

        self.nk_rsvp_btn = _make_button(" RSVP")
        self.nk_rsvp_btn.setObjectName("NKToolbarPill")
        self.nk_rsvp_btn.setFixedHeight(28)
        self.nk_rsvp_btn.setIcon(get_icon("lightning", theme_key=self._current_theme, role="text", size=13))
        self.nk_rsvp_btn.setToolTip("Lettura veloce RSVP (Alt+R)")
        self.nk_rsvp_btn.clicked.connect(self._on_nk_rsvp_btn_clicked)
        strip_lay.addWidget(self.nk_rsvp_btn)

        self.nk_favorite_btn = _make_button("", "ghost")
        self.nk_favorite_btn.setObjectName("NKToolbarIconBtn")
        self.nk_favorite_btn.setFixedSize(28, 28)
        self.nk_favorite_btn.setCheckable(True)
        self.nk_favorite_btn.setIcon(get_icon("star", theme_key=self._current_theme, role="subtitle", size=14))
        self.nk_favorite_btn.setToolTip("Aggiungi o rimuovi questa nota dai Preferiti")
        self.nk_favorite_btn.clicked.connect(self._on_nk_toggle_favorite_active)
        strip_lay.addWidget(self.nk_favorite_btn)

        self.nk_ask_whis_btn = _make_button("", "ghost")
        self.nk_ask_whis_btn.setObjectName("NKToolbarIconBtn")
        self.nk_ask_whis_btn.setFixedSize(28, 28)
        self.nk_ask_whis_btn.setIcon(get_icon("sparkles", theme_key=self._current_theme, role="accent", size=14))
        self.nk_ask_whis_btn.setToolTip("Analizza questa nota con Whis")
        self.nk_ask_whis_btn.clicked.connect(self._on_nk_ask_whis_clicked)
        strip_lay.addWidget(self.nk_ask_whis_btn)

        toolbar_divider = QFrame()
        toolbar_divider.setFixedSize(1, 16)
        toolbar_divider.setStyleSheet("background-color: rgba(148, 163, 184, 0.28); border: none;")
        strip_lay.addWidget(toolbar_divider, 0, Qt.AlignmentFlag.AlignVCenter)

        self.nk_more_btn = _make_button("", "ghost")
        self.nk_more_btn.setObjectName("NKToolbarIconBtn")
        self.nk_more_btn.setFixedSize(28, 28)
        self.nk_more_btn.setIcon(get_icon("more", theme_key=self._current_theme, role="subtitle", size=14))
        self.nk_more_btn.setToolTip("Altre azioni (Marcatore audio, Esporta, Duplica, Elimina)")
        self.nk_more_btn.clicked.connect(self._show_nk_more_menu)
        strip_lay.addWidget(self.nk_more_btn)

        self.nk_history_btn = _make_button("", "ghost")
        self.nk_history_btn.setObjectName("NKToolbarIconBtn")
        self.nk_history_btn.setFixedSize(28, 28)
        self.nk_history_btn.setIcon(get_icon("clock", theme_key=self._current_theme, role="subtitle", size=14))
        self.nk_history_btn.setToolTip("Cronologia versioni (Time Machine)")
        self.nk_history_btn.clicked.connect(self._on_nk_history_clicked)
        strip_lay.addWidget(self.nk_history_btn)

        self.nk_split_btn = _make_button("", "ghost")
        self.nk_split_btn.setObjectName("NKToolbarIconBtn")
        self.nk_split_btn.setFixedSize(28, 28)
        self.nk_split_btn.setCheckable(True)
        self.nk_split_btn.setIcon(get_icon("split_h", theme_key=self._current_theme, role="subtitle", size=14))
        self.nk_split_btn.setToolTip("Affianca a destra (Split View — Ctrl+\\)")
        self.nk_split_btn.clicked.connect(lambda: self._on_nk_toggle_split_view())
        strip_lay.addWidget(self.nk_split_btn)

        self.nk_send_to_split_btn = _make_button("", "ghost")
        self.nk_send_to_split_btn.setObjectName("NKToolbarIconBtn")
        self.nk_send_to_split_btn.setFixedSize(28, 28)
        self.nk_send_to_split_btn.setIcon(get_icon("arrow_right", theme_key=self._current_theme, role="subtitle", size=14))
        self.nk_send_to_split_btn.setToolTip("Invia selezione al pannello affiancato")
        self.nk_send_to_split_btn.clicked.connect(self._on_nk_send_selection_to_other_pane)
        self.nk_send_to_split_btn.setVisible(False)
        strip_lay.addWidget(self.nk_send_to_split_btn)

        self.nk_focus_mode_btn = _make_button("", "ghost")
        self.nk_focus_mode_btn.setObjectName("NKToolbarIconBtn")
        self.nk_focus_mode_btn.setFixedSize(28, 28)
        self.nk_focus_mode_btn.setIcon(get_icon("expand", theme_key=self._current_theme, role="subtitle", size=14))
        self.nk_focus_mode_btn.setToolTip("Schermo intero / Focus")
        self.nk_focus_mode_btn.clicked.connect(self._toggle_nk_focus_mode)
        strip_lay.addWidget(self.nk_focus_mode_btn)

        # Dual-Pane Split-View (EditorPane Left & Right in QSplitter Orizzontale)
        is_dark = self._active_is_dark()
        is_reading = getattr(self, "_reading_mode", False)
        p_init = self._active_palette()

        self.nk_panes_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.nk_panes_splitter.setChildrenCollapsible(False)
        self.nk_panes_splitter.setHandleWidth(6)

        self.nk_pane_left = EditorPane(
            pane_id="left",
            theme_key=self._current_theme,
            is_dark=is_dark,
            reading_mode=is_reading,
            palette=p_init,
            autosave_thread_cls=_AutoSaveNoteThread,
            audio_sync_loader=load_note_audio_sync,
            parent=col3,
        )
        self.nk_pane_right = EditorPane(
            pane_id="right",
            theme_key=self._current_theme,
            is_dark=is_dark,
            reading_mode=is_reading,
            palette=p_init,
            autosave_thread_cls=_AutoSaveNoteThread,
            audio_sync_loader=load_note_audio_sync,
            parent=col3,
        )
        self.nk_pane_right.hide()

        self._nk_active_pane = self.nk_pane_left
        self.nk_actions_strip.setVisible(False)
        self.nk_pane_left.breadcrumb.toolbar_slot.addWidget(self.nk_actions_strip)
        for pane in (self.nk_pane_left, self.nk_pane_right):
            pane.editor_body.cursorPositionChanged.connect(self._on_nk_editor_cursor_changed)
            pane.editor_body.selectionChanged.connect(self._on_nk_editor_cursor_changed)
            pane.editor_body.speakerRenamed.connect(self._on_nk_speaker_renamed)
            pane.activated.connect(self._on_nk_pane_activated)
            pane.activeTabChanged.connect(self._on_nk_active_tab_changed)
            pane.lastTabClosed.connect(self._on_nk_pane_last_tab_closed)
            pane.localNoteSaved.connect(self._on_nk_pane_local_saved)
            pane.studioViewChanged.connect(self._on_nk_studio_view_changed)
            pane.rsvpRequested.connect(self._on_nk_rsvp_requested)
            pane.summarizeRequested.connect(self._on_nk_summarize_clicked)
            pane.flashcardsRequested.connect(self._on_nk_extract_flashcards_clicked)
            pane.sendSelectionToSplitRequested.connect(self._on_nk_send_text_to_other_pane)
            pane.askWhisSelectionRequested.connect(
                lambda sel_txt, p=pane: self._on_nk_selection_ask_whis(p, sel_txt)
            )
            pane.acquireLockRequested.connect(self._on_nk_acquire_group_lock)
            pane.publishGroupRequested.connect(self._on_nk_publish_group_note)
            pane.copyToLocalRequested.connect(self._on_nk_copy_group_to_local)
            pane.publishLocalToGroupRequested.connect(self._on_nk_publish_local_to_group)
            pane.openGroupNoteFromBoardRequested.connect(self._on_nk_open_group_note_from_board)
            pane.refreshBoardRequested.connect(self._on_nk_refresh_group_board)
            pane.splitTabRequested.connect(self._on_nk_split_specific_tab)
            pane.tabDroppedFromPane.connect(self._on_nk_tab_dropped_from_pane)
            pane.nodeDroppedFromTree.connect(self._on_nk_node_dropped_from_tree)
            pane.wikilinkOpenRequested.connect(self._open_note_by_wikilink_title)
            pane.noteIdOpenRequested.connect(self._load_note_into_nk_editor)
            pane.restoreTrashedNoteRequested.connect(self._on_nk_restore_note)
            pane.permanentDeleteTrashedNoteRequested.connect(self._on_nk_permanent_delete_note)
            pane.changeGroupColorRequested.connect(self._on_nk_change_group_color_from_board)
            pane.changeMemberRoleRequested.connect(self._on_nk_change_member_role)
            pane.updateGroupPermissionsRequested.connect(self._on_nk_update_group_permissions)
            pane.noteStatusChangeRequested.connect(self._on_nk_note_status_change)
            pane.publishLocalToSpecificGroupRequested.connect(self._on_nk_publish_local_to_specific_group)
            pane.deleteNoteFromSwitchRequested.connect(self._on_nk_delete_note_from_switch)
            pane.deleteGroupNoteFromBoardRequested.connect(
                lambda _p, gid, item: self._on_nk_delete_group_note(gid, item)
            )
            pane.channelRefreshRequested.connect(self._on_nk_channel_refresh)
            pane.channelCreatePostRequested.connect(self._on_nk_channel_create_post)
            pane.channelEditPostRequested.connect(self._on_nk_channel_edit_post)
            pane.channelAddCommentRequested.connect(self._on_nk_channel_add_comment)
            pane.channelTogglePinPostRequested.connect(self._on_nk_channel_toggle_pin_post)
            pane.channelDeletePostRequested.connect(self._on_nk_channel_delete_post)
            pane.channelAddScheduleRequested.connect(self._on_nk_channel_add_schedule)
            pane.channelDeleteScheduleRequested.connect(self._on_nk_channel_delete_schedule)
            pane.channelImportScheduleToFlowTimeRequested.connect(self._on_nk_channel_import_flowtime)
            pane.channelAddResourceRequested.connect(self._on_nk_channel_add_resource)
            pane.channelDeleteResourceRequested.connect(self._on_nk_channel_delete_resource)
            pane.channelAskWhisRequested.connect(self._on_nk_channel_ask_whis)
            pane.breadcrumb.rootClicked.connect(self._on_nk_breadcrumb_root_clicked)
            pane.breadcrumb.subjectClicked.connect(self._on_nk_breadcrumb_subject_clicked)

        self.nk_ai_shimmer_banner = ShimmerStatusBanner(
            theme_key=self._current_theme,
            palette=self._active_palette(),
            is_dark=self._active_is_dark(),
            parent=col3,
        )
        col3_layout.addWidget(self.nk_ai_shimmer_banner, 0)

        self.nk_doc_pane = SideDocumentPane(
            theme_key=self._current_theme,
            palette=p_init,
            is_dark=is_dark,
            parent=col3,
        )
        self.nk_doc_pane.hide()
        self.nk_doc_pane.insertImageRequested.connect(self._on_doc_insert_image)
        self.nk_doc_pane.insertTextRequested.connect(self._on_doc_insert_text)
        self.nk_doc_pane.askWhisRequested.connect(self._on_doc_ask_whis)
        self.nk_doc_pane.closed.connect(self._on_doc_pane_closed)

        self.nk_panes_splitter.addWidget(self.nk_pane_left)
        self.nk_panes_splitter.addWidget(self.nk_pane_right)
        self.nk_panes_splitter.addWidget(self.nk_doc_pane)
        col3_layout.addWidget(self.nk_panes_splitter, 1)

        # Scorciatoie da tastiera FlowNotes (attive quando la pagina è visibile)
        self.nk_shortcut_new_tab = QShortcut(QKeySequence("Ctrl+N"), page)
        self.nk_shortcut_new_tab.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.nk_shortcut_new_tab.activated.connect(self._on_nk_shortcut_new_tab)

        self.nk_shortcut_close_tab = QShortcut(QKeySequence("Ctrl+W"), page)
        self.nk_shortcut_close_tab.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.nk_shortcut_close_tab.activated.connect(self._on_nk_shortcut_close_tab)

        self.nk_shortcut_next_tab = QShortcut(QKeySequence("Ctrl+Tab"), page)
        self.nk_shortcut_next_tab.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.nk_shortcut_next_tab.activated.connect(lambda: self._active_nk_pane().cycle_tab(1))

        self.nk_shortcut_prev_tab = QShortcut(QKeySequence("Ctrl+Shift+Tab"), page)
        self.nk_shortcut_prev_tab.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.nk_shortcut_prev_tab.activated.connect(lambda: self._active_nk_pane().cycle_tab(-1))

        self.nk_shortcut_split = QShortcut(QKeySequence("Ctrl+\\"), page)
        self.nk_shortcut_split.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.nk_shortcut_split.activated.connect(self._on_nk_toggle_split_view)

        splitter.addWidget(col3)

        # Impedisci il collasso dell'Editor (col 2), consenti il collasso controllato di col 0 e 1
        splitter.setCollapsible(0, True)
        splitter.setCollapsible(1, True)
        splitter.setCollapsible(2, False)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 0)
        splitter.setStretchFactor(2, 1)
        for h_idx in (1, 2):
            handle = splitter.handle(h_idx)
            if handle is not None:
                handle.setCursor(Qt.CursorShape.SplitHCursor)
        splitter.splitterMoved.connect(self._on_nk_splitter_moved)

        # Layout a 2 colonne di default: Rail Gruppi a sinistra + Sidebar Unica persistita + Editor Centrato
        self._nk_sidebar_width = self._load_nk_sidebar_width()
        splitter.setSizes([self._nk_sidebar_width, 0, max(500, 1200 - self._nk_sidebar_width)])
        nk_container_layout.addWidget(splitter, 1)

        main_vbox.addWidget(nk_container, 1)

        # Ripristina preferenza colonna di lettura centrata (default allineato a sinistra)
        raw_centered = QSettings("FlowLocal", "Hub").value("editor_centered_prose", False)
        centered = str(raw_centered).lower() in ("true", "1", "yes") if not isinstance(raw_centered, bool) else raw_centered
        self._apply_nk_prose_width(not centered, persist=False)

        self._nk_selected_note_id = None
        self._nk_current_filter_subject = None
        self._nk_current_filter_topic = None
        self._nk_filter_favorites_only = False
        self._nk_initial_note_loaded = False
        self._restoring_nk_session = False

        return page

    def _build_notes_page(self) -> QWidget:
        """Retrocompatibilità: rimanda a _build_flowstudy_notekeeper_page."""
        return self._build_flowstudy_notekeeper_page()

    # -----------------------------------------------------------------
    # FlowNotes Multi-Workspace, Multi-Tab & Split-View Helpers
    # -----------------------------------------------------------------
    def _wire_nk_ribbon_signals(self):
        r = self.nk_ribbon
        # Tab Edita
        r.fontSizeRequested.connect(lambda sz: self._apply_nk_inline_action(lambda ed, s=sz: ed.apply_font_size_selection(s)))
        r.fontSizeDeltaRequested.connect(lambda d: self._apply_nk_inline_action(lambda ed, step=d: ed.step_font_size_selection(step)))
        r.fontScaleDeltaRequested.connect(self._step_nk_font_scale)
        r.clearFormatRequested.connect(lambda: self._apply_nk_inline_action(lambda ed: ed.clear_inline_formatting_selection()))
        r.boldRequested.connect(lambda: self._apply_nk_inline_action(lambda ed: ed.toggle_bold_selection()))
        r.italicRequested.connect(lambda: self._apply_nk_inline_action(lambda ed: ed.toggle_italic_selection()))
        r.underlineRequested.connect(lambda: self._apply_nk_inline_action(lambda ed: ed.toggle_underline_selection()))
        r.strikeRequested.connect(lambda: self._apply_nk_inline_action(lambda ed: ed.toggle_strikethrough_selection()))
        r.subscriptRequested.connect(lambda: self._apply_nk_inline_action(lambda ed: ed.toggle_subscript_selection()))
        r.superscriptRequested.connect(lambda: self._apply_nk_inline_action(lambda ed: ed.toggle_superscript_selection()))
        r.highlightRequested.connect(lambda hx: self.nk_editor_body.apply_highlight_selection(hx or None))
        r.textColorRequested.connect(lambda hx: self.nk_editor_body.apply_text_color_selection(hx or None))
        r.bulletListRequested.connect(lambda: self.nk_editor_body.toggle_bullet_list())
        r.numberedListRequested.connect(lambda: self.nk_editor_body.toggle_numbered_list())
        r.todoListRequested.connect(lambda: self.nk_editor_body.toggle_todo_list())
        r.statusBlockRequested.connect(lambda: self.nk_editor_body.toggle_status_block())
        r.indentDeltaRequested.connect(lambda d: self.nk_editor_body.indent_current_block(d))
        r.quoteRequested.connect(lambda: self.nk_editor_body.toggle_quote_block())
        r.calloutRequested.connect(lambda: self.nk_editor_body.toggle_callout_block())
        r.linkNoteRequested.connect(lambda: self.nk_editor_body.open_link_note_picker())
        r.headingLevelRequested.connect(lambda lvl: self.nk_editor_body.set_block_heading(lvl))

        # Tab Inserisci
        r.insertTableRequested.connect(lambda: self.nk_editor_body.insert_table_interactive())
        r.insertMatrixRequested.connect(lambda: self.nk_editor_body.insert_matrix_interactive())
        r.insertFormulaRequested.connect(lambda: self.nk_editor_body.insert_formula_block())
        r.insertImageRequested.connect(lambda: self.nk_editor_body.insert_image_interactive())
        r.insertFileRequested.connect(lambda: self.nk_editor_body.insert_file_block())
        r.insertOcrRequested.connect(lambda: self.nk_editor_body.trigger_vision_ocr())
        r.insertCodeRequested.connect(lambda: self.nk_editor_body.insert_code_block())
        r.insertBibtexRequested.connect(lambda: self.nk_editor_body.insert_bibtex_block())

        # Tab Gruppo
        r.acquireLockRequested.connect(lambda: self._on_nk_acquire_group_lock(self._active_nk_pane()))
        r.publishGroupRequested.connect(lambda: self._on_nk_publish_group_note(self._active_nk_pane()))
        r.publishLocalToSpecificGroupRequested.connect(
            lambda gid: self._on_nk_publish_local_to_specific_group(self._active_nk_pane(), gid)
        )
        r.joinOrCreateGroupRequested.connect(self._on_nk_join_or_create_group)
        r.copyToLocalRequested.connect(lambda: self._on_nk_copy_group_to_local(self._active_nk_pane()))
        r.duplicateNoteRequested.connect(self._on_nk_duplicate_clicked)
        r.noteStatusChangeRequested.connect(
            lambda st: self._on_nk_note_status_change(self._active_nk_pane(), st)
        )
        r.historyRequested.connect(self._on_nk_history_clicked)
        r.exportFormatRequested.connect(self._export_notes_by_format)
        r.deleteNoteRequested.connect(lambda: self._on_nk_delete_note_from_switch(self._active_nk_pane()))
        r.sendToFriendRequested.connect(self._on_nk_send_to_friend)
        r.favoriteToggled.connect(self._on_nk_toggle_favorite_active)

        # Tab Audio
        r.timestampMarkerRequested.connect(self._on_nk_insert_timestamp_marker)
        r.liveRecordRequested.connect(self._on_live_record_clicked)
        r.sbobinaRequested.connect(self._on_sbobina_clicked)
        r.renameSpeakersRequested.connect(lambda: self._active_nk_pane().editor_body.open_rename_speakers_dialog())
        r.exportAudioRequested.connect(lambda: self._active_nk_pane().audio_bar._on_download_audio_clicked())

        # Tab Visualizza
        r.studioViewToggled.connect(self._on_nk_studio_btn_clicked)
        r.rsvpRequested.connect(self._on_nk_rsvp_btn_clicked)
        r.splitViewRequested.connect(self._on_nk_toggle_split_view)
        r.sendToSplitRequested.connect(self._on_nk_send_selection_to_other_pane)
        r.sideDocumentRequested.connect(self._on_nk_toggle_side_document)
        r.focusModeRequested.connect(self._toggle_nk_focus_mode)
        r.proseWidthToggled.connect(self._on_nk_toggle_full_width)

        # Tab Whis
        r.askWhisRequested.connect(self._on_nk_ask_whis_clicked)
        r.summarizeRequested.connect(self._on_nk_summarize_clicked)
        r.aiCorrectSelectionRequested.connect(self._on_nk_ribbon_ai_correct)
        r.flashcardsRequested.connect(self._on_nk_extract_flashcards_clicked)
        r.importSlideRequested.connect(self._on_import_slide_clicked)

    def _apply_nk_inline_action(self, fn):
        ed = self.nk_editor_body
        fn(ed)
        ed.setFocus()
        self._on_nk_editor_cursor_changed()

    def _on_nk_editor_cursor_changed(self):
        if not hasattr(self, "nk_ribbon"):
            return
        pane = self._active_nk_pane()
        ed = pane.editor_body
        self.nk_ribbon.update_heading_indicator(ed.current_block_kind())
        if hasattr(ed, "current_inline_format_state"):
            self.nk_ribbon.update_inline_format_indicators(ed.current_inline_format_state())

    def _on_nk_ribbon_ai_correct(self):
        ed = self.nk_editor_body
        if not ed.trigger_selection_ai_correct():
            ed._show_discrete_toast("Seleziona prima una frase nell'editor da correggere con l'AI.")

    def _active_nk_pane(self) -> EditorPane:
        pane = getattr(self, "_nk_active_pane", None)
        if pane is not None:
            return pane
        return self.nk_pane_left

    def _other_nk_pane(self, pane: Optional[EditorPane] = None) -> EditorPane:
        cur = pane or self._active_nk_pane()
        return self.nk_pane_right if cur is self.nk_pane_left else self.nk_pane_left

    @property
    def nk_editor_title(self):
        return self._active_nk_pane().editor_title

    @property
    def nk_editor_subject(self):
        return self._active_nk_pane().editor_subject

    @property
    def nk_editor_topic(self):
        return self._active_nk_pane().editor_topic

    @property
    def nk_editor_type(self):
        return self._active_nk_pane().editor_type

    @property
    def nk_editor_profile(self):
        return self._active_nk_pane().editor_profile

    @property
    def nk_editor_body(self):
        return self._active_nk_pane().editor_body

    @property
    def nk_audio_bar(self):
        return self._active_nk_pane().audio_bar

    @property
    def nk_autosave_badge(self):
        return self._active_nk_pane().autosave_badge

    def _nk_author_name(self) -> str:
        acc_name = db.get_google_account().get("display_name")
        if acc_name:
            return acc_name
        if hasattr(self, "nk_profile_combo"):
            p = self.nk_profile_combo.currentText().strip()
            if p and p != "Tutti i profili":
                return p
        return "Alessandro"

    def _apply_nk_prose_width(self, full_width: bool, persist: bool = True):
        fw = bool(full_width)
        if persist:
            QSettings("FlowLocal", "Hub").setValue("editor_centered_prose", not fw)
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_full_width_checked(fw)
        for pane_attr in ("nk_pane_left", "nk_pane_right"):
            pane = getattr(self, pane_attr, None)
            if pane is not None and hasattr(pane, "set_full_width_mode"):
                pane.set_full_width_mode(fw)

    def _on_nk_toggle_full_width(self, checked: bool):
        self._apply_nk_prose_width(checked, persist=True)

    def _open_nk_sidebar_filter_menu(self):
        p = self._active_palette()
        bg = p.get("combo_popup_bg") or p.get("dialog_bg") or "#101521"
        fg = p.get("text") or "#E2E8F0"
        bd = p.get("card_border") or "rgba(255,255,255,0.08)"
        hv = p.get("nav_hover") or "rgba(255,255,255,0.07)"
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; border-radius: 8px; padding: 5px; }}"
            f"QMenu::item {{ padding: 6px 12px; border-radius: 5px; font-size: 12px; }}"
            f"QMenu::item:selected {{ background-color: {hv}; }}"
            f"QMenu::separator {{ height: 1px; background-color: {bd}; margin: 4px 8px; }}"
        )
        cur_prof = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Tutti i profili"
        for prof in ("Tutti i profili", "Alessandro", "Giada"):
            act = menu.addAction(f"Profilo: {prof}" if prof != "Tutti i profili" else "Tutti i profili")
            act.setCheckable(True)
            act.setChecked(cur_prof == prof)
            act.triggered.connect(lambda _c=False, pr=prof: self.nk_profile_combo.setCurrentText(pr))
        menu.addSeparator()
        is_card_vis = bool(hasattr(self, "nk_col2") and self.nk_col2.isVisible())
        act_card = menu.addAction("Mostra Vista Card")
        act_card.setCheckable(True)
        act_card.setChecked(is_card_vis)
        act_card.triggered.connect(lambda chk: self._toggle_nk_card_view(bool(chk)))
        btn = getattr(self, "nk_filter_menu_btn", self.nk_search_input)
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    def _on_nk_pane_activated(self, pane: EditorPane):
        if getattr(self, "_nk_active_pane", None) is pane:
            return
        self._nk_active_pane = pane
        split_on = bool(hasattr(self, "nk_pane_right") and not self.nk_pane_right.isHidden())
        self.nk_pane_left.set_active_pane(pane is self.nk_pane_left, split_mode=split_on)
        self.nk_pane_right.set_active_pane(pane is self.nk_pane_right, split_mode=split_on)
        if hasattr(self, "nk_actions_strip") and hasattr(pane, "breadcrumb"):
            if self.nk_actions_strip.parentWidget() is not pane.breadcrumb:
                pane.breadcrumb.toolbar_slot.addWidget(self.nk_actions_strip)
            self.nk_actions_strip.setVisible(False)
        self._sync_toolbar_from_active_pane()
        self._sync_workspace_highlight_from_tab(pane.active_tab())
        if hasattr(self, "floating_whis") and self.floating_whis.isVisible():
            self.floating_whis.set_context(self._collect_whis_ui_context())

    def _on_nk_breadcrumb_root_clicked(self):
        active_gid = getattr(self, "_nk_active_workspace_group_id", None)
        if active_gid is not None:
            groups = {int(g["id"]): g for g in db.get_flow_groups()}
            g = groups.get(int(active_gid))
            if g is not None:
                self._open_group_board_in_pane(self._active_nk_pane(), int(active_gid))
                return
        self._nk_current_filter_folder_id = None
        self._nk_current_filter_subject = None
        self._nk_current_filter_topic = None
        self._refresh_nk_notes_list()

    def _on_nk_breadcrumb_subject_clicked(self, subject: str):
        subj = (subject or "").strip()
        if not subj:
            return
        if hasattr(self, "nk_search_input"):
            self.nk_search_input.setText("")
        if hasattr(self, "nk_tree"):
            for i in range(self.nk_tree.topLevelItemCount()):
                item = self.nk_tree.topLevelItem(i)
                if item and subj.lower() in item.text(0).lower():
                    item.setExpanded(True)
                    self.nk_tree.setCurrentItem(item)
                    self.nk_tree.scrollToItem(item)
                    self._on_nk_tree_item_changed(item, None)
                    break

    def _sync_workspace_highlight_from_tab(self, tab: Optional[TabContext]):
        """Sincronizza automaticamente gruppo attivo su rail, switcher e sidebar al cambio scheda/pannello."""
        if tab is None or getattr(self, "_restoring_nk_session", False):
            return
        if tab.workspace_type in ("group", "board", "channel") and tab.group_id is not None:
            target_gid: Optional[int] = int(tab.group_id)
        else:
            target_gid = None

        cur_gid = getattr(self, "_nk_active_workspace_group_id", None)
        cur_gid_norm = int(cur_gid) if cur_gid is not None else None
        if cur_gid_norm != target_gid:
            self._nk_active_workspace_group_id = target_gid
            self._refresh_notekeeper(auto_fetch=True)
        elif hasattr(self, "nk_group_rail") and self.nk_group_rail.active_group_id() != target_gid:
            groups = db.get_flow_groups()
            self.nk_group_rail.set_state(groups, target_gid)
            if hasattr(self, "nk_workspace_switcher"):
                self.nk_workspace_switcher.set_state(groups, target_gid)

    def _on_nk_active_tab_changed(self, tab: Optional[TabContext]):
        if tab is not None and tab.workspace_type == "local":
            self._nk_selected_note_id = tab.note_id
            if tab.note_id is not None and not getattr(self, "_restoring_nk_session", False):
                try:
                    db.set_setting("last_viewed_note_id", str(int(tab.note_id)))
                except Exception:
                    pass
        if not getattr(self, "_restoring_nk_session", False):
            self.save_workspace_session_state()
        self._sync_toolbar_from_active_pane()
        self._sync_workspace_highlight_from_tab(tab)
        if hasattr(self, "floating_whis") and self.floating_whis.isVisible():
            self.floating_whis.set_context(self._collect_whis_ui_context())

    def save_workspace_session_state(self):
        """Salva le schede locali aperte (left/right pane) e lo stato Split View per ripristino all'avvio."""
        if not hasattr(self, "nk_pane_left"):
            return
        try:
            left_ids = [
                int(t.note_id)
                for t in self.nk_pane_left.tabs
                if t.workspace_type == "local" and t.note_id is not None
            ][:15]
            l_act_tab = self.nk_pane_left.active_tab()
            l_act_nid = (
                int(l_act_tab.note_id)
                if (l_act_tab is not None and l_act_tab.workspace_type == "local" and l_act_tab.note_id is not None)
                else None
            )
            left_active = left_ids.index(l_act_nid) if (l_act_nid in left_ids) else (len(left_ids) - 1 if left_ids else 0)

            right_ids = [
                int(t.note_id)
                for t in self.nk_pane_right.tabs
                if t.workspace_type == "local" and t.note_id is not None
            ][:15] if hasattr(self, "nk_pane_right") else []
            r_act_tab = self.nk_pane_right.active_tab() if hasattr(self, "nk_pane_right") else None
            r_act_nid = (
                int(r_act_tab.note_id)
                if (r_act_tab is not None and r_act_tab.workspace_type == "local" and r_act_tab.note_id is not None)
                else None
            )
            right_active = right_ids.index(r_act_nid) if (r_act_nid in right_ids) else (len(right_ids) - 1 if right_ids else -1)

            payload = {
                "left_ids": left_ids,
                "left_active": left_active,
                "right_ids": right_ids,
                "right_active": right_active,
                "split_open": bool(hasattr(self, "nk_pane_right") and not self.nk_pane_right.isHidden() and right_ids),
            }
            db.set_setting("flownotes_open_session", json.dumps(payload))
        except Exception:
            pass

    def _sync_toolbar_from_active_pane(self):
        pane = self._active_nk_pane()
        tab = pane.active_tab()
        if hasattr(self, "nk_favorite_btn"):
            is_local_saved = bool(tab and tab.workspace_type == "local" and tab.note_id is not None)
            is_fav = bool(tab and tab.is_favorite) if is_local_saved else False
            self.nk_favorite_btn.setEnabled(is_local_saved)
            self.nk_favorite_btn.blockSignals(True)
            self.nk_favorite_btn.setChecked(is_fav)
            self.nk_favorite_btn.setIcon(
                get_icon(
                    "star_fill" if is_fav else "star",
                    theme_key=self._current_theme,
                    role="warning" if is_fav else "subtitle",
                    size=14,
                )
            )
            self.nk_favorite_btn.setToolTip(
                "Rimuovi dai Preferiti" if is_fav else "Aggiungi questa nota ai Preferiti"
            )
            self.nk_favorite_btn.blockSignals(False)
        if hasattr(self, "nk_studio_btn"):
            is_channel_or_board = bool(tab and tab.workspace_type in ("board", "channel"))
            is_st = False if is_channel_or_board else (bool(tab and tab.is_studio_view) or bool(pane.editor_body.is_studio_view))
            self.nk_studio_btn.setEnabled(not is_channel_or_board)
            self.nk_studio_btn.blockSignals(True)
            self.nk_studio_btn.setChecked(is_st)
            self.nk_studio_btn.setText(" Modifica" if is_st else " Vista Studio")
            self.nk_studio_btn.blockSignals(False)
        if hasattr(self, "nk_split_btn") and hasattr(self, "nk_pane_right"):
            is_split = not self.nk_pane_right.isHidden()
            self.nk_split_btn.blockSignals(True)
            self.nk_split_btn.setChecked(is_split)
            self.nk_split_btn.blockSignals(False)
            if hasattr(self, "nk_send_to_split_btn"):
                self.nk_send_to_split_btn.setVisible(is_split)
        if hasattr(self, "nk_ribbon"):
            is_local_saved = bool(tab and tab.workspace_type == "local" and tab.note_id is not None)
            is_fav = bool(tab and tab.is_favorite) if is_local_saved else False
            is_st = bool(tab and tab.is_studio_view) or bool(pane.editor_body.is_studio_view)
            is_split = bool(hasattr(self, "nk_pane_right") and not self.nk_pane_right.isHidden())
            is_focus = self._is_nk_col_collapsed(0) if hasattr(self, "nk_splitter") else False
            block_kind = pane.editor_body.current_block_kind() if hasattr(pane.editor_body, "current_block_kind") else ""
            self.nk_ribbon.update_from_context(
                tab,
                is_studio=is_st,
                is_split=is_split,
                is_focus=is_focus,
                is_favorite=is_fav,
                block_kind=block_kind,
            )
            if hasattr(pane.editor_body, "current_inline_format_state"):
                self.nk_ribbon.update_inline_format_indicators(pane.editor_body.current_inline_format_state())

    def _on_nk_pane_last_tab_closed(self, pane: EditorPane):
        if pane is self.nk_pane_right:
            self.nk_pane_right.hide()
            self._nk_active_pane = None
            self._on_nk_pane_activated(self.nk_pane_left)
            self._sync_toolbar_from_active_pane()
        else:
            pane.open_new_empty_tab(
                subject=self._nk_current_filter_subject or "Generale",
                topic=self._nk_current_filter_topic or "Generale",
                profile=self._nk_author_name(),
            )

    def _on_nk_pane_local_saved(self, saved_id: int, title: str, was_new: bool):
        self._nk_selected_note_id = saved_id
        try:
            db.set_setting("last_viewed_note_id", str(int(saved_id)))
        except Exception:
            pass
        self.save_workspace_session_state()
        self._sync_toolbar_from_active_pane()
        if self._nk_active_workspace_group_id is None:
            if was_new:
                self._refresh_notekeeper()
            else:
                # Aggiorna il titolo nel tree e nelle card senza ricostruire l'intera UI
                clean_t = strip_markdown_syntax((title or "Senza titolo").strip()) or "Senza titolo"
                if hasattr(self, "nk_tree"):
                    from PyQt6.QtWidgets import QTreeWidgetItemIterator
                    it = QTreeWidgetItemIterator(self.nk_tree)
                    while it.value():
                        item = it.value()
                        ndata = item.data(0, ROLE_NODE_DATA)
                        if ndata and ndata[0] == "note" and int(ndata[1]) == int(saved_id):
                            old_lbl = item.text(0)
                            prefix = ""
                            for tok in ("★ ", "🎙️ ", "✅ ", "📄 "):
                                if old_lbl.startswith(tok):
                                    prefix += tok
                                    old_lbl = old_lbl[len(tok):]
                            if not prefix:
                                prefix = "📄 "
                            item.setText(0, f"{prefix}{clean_t[:32]}")
                            item.setToolTip(0, clean_t)
                        it += 1
                if hasattr(self, "nk_notes_list"):
                    for i in range(self.nk_notes_list.vbox.count()):
                        w = self.nk_notes_list.vbox.itemAt(i).widget()
                        if w is not None and w.objectName() == "NKNoteCard" and w.property("note_id") == saved_id:
                            for lbl in w.findChildren(QLabel):
                                if lbl.objectName() == "NKNoteTitle":
                                    lbl.setText(clean_t)
                                    break
                            break

    def _on_nk_workspace_selected(self, group_id: Optional[int]):
        if hasattr(self, "pages") and self.pages.currentIndex() != 1:
            self._on_nav_clicked(1)
        self._nk_active_workspace_group_id = int(group_id) if group_id is not None else None
        if self._nk_active_workspace_group_id is None:
            self._refresh_notekeeper()
            return
        gid = self._nk_active_workspace_group_id
        pane = self._active_nk_pane()
        cached = self._nk_group_board_cache.get(gid)
        if cached is not None:
            self._refresh_notekeeper(auto_fetch=True)
            default_ch = self._pick_default_group_channel(cached)
            if default_ch is not None:
                self._open_group_channel_in_pane(pane, gid, default_ch, in_new_tab=False)
            else:
                self._open_group_board_in_pane(pane, gid)
            return

        # Cache fredda: mostra subito lo skeleton del canale principale (#bacheca) invece della pagina impostazioni
        self._refresh_notekeeper(auto_fetch=False)
        fresh_g = self._get_flow_group_by_id(gid)
        if fresh_g is not None:
            loading_ctx = TabContext(
                workspace_type="channel",
                group_id=gid,
                group_rec=fresh_g,
                title="bacheca",
                channel_id="__loading_default__",
                channel_kind=CHANNEL_KIND_POSTS,
                channel_meta={"id": "__loading_default__", "name": "bacheca", "kind": CHANNEL_KIND_POSTS},
                channel_data={"loading": True},
                category_name="GENERALE",
            )
            pane.open_tab(loading_ctx, in_new_tab=False)
            self._request_group_board_async(
                fresh_g,
                open_board_pane=None,
                open_default_channel_pane=pane,
                in_new_tab=False,
                force=True,
            )

    def _on_nk_copy_group_drive_link(self, group_id: int):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        fid = str(g.get("drive_folder_id") or "").strip()
        if not fid:
            if hasattr(self, "show_toast"):
                self.show_toast("Questo gruppo è locale e non ha un link Google Drive.", level="info")
            return
        share_url = f"https://drive.google.com/drive/folders/{fid}"
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(share_url)
        if hasattr(self, "show_toast"):
            self.show_toast("Link invito Drive copiato negli appunti!", title=g.get("group_name") or "FlowGroups", level="success")

    def _on_nk_join_or_create_group(self):
        dlg = JoinOrCreateGroupDialog(
            author_name=self._nk_author_name(),
            default_subject=self._nk_current_filter_subject or "Generale",
            palette=self._active_palette(),
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_group:
            gid = int(dlg.result_group["id"])
            self._nk_group_board_cache.pop(gid, None)
            self._nk_active_workspace_group_id = gid
            self._refresh_notekeeper(auto_fetch=True)
            fresh_g = self._get_flow_group_by_id(gid)
            if fresh_g is not None:
                try:
                    board_data = flow_groups.get_group_board_data(fresh_g, current_author=self._nk_author_name())
                    self._nk_group_board_cache[gid] = board_data
                    self._refresh_group_tree(fresh_g, self._active_palette(), "", board_data=board_data, auto_fetch=False)
                    default_ch = self._pick_default_group_channel(board_data)
                    if default_ch is not None:
                        self._open_group_channel_in_pane(self._active_nk_pane(), gid, default_ch, in_new_tab=False)
                        return
                except Exception:
                    pass
            self._open_group_board_in_pane(self._active_nk_pane(), gid)

    def _on_nk_remove_group(self, group_id: int):
        ans = QMessageBox.question(
            self,
            "Scollega Gruppo",
            "Scollegare questo gruppo da FlowNotes? (I file su Drive / cartella locale non verranno eliminati.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        db.delete_flow_group(int(group_id))
        self._nk_group_board_cache.pop(int(group_id), None)
        for key in [k for k in list(self._nk_channel_data_cache.keys()) if k[0] == int(group_id)]:
            self._nk_channel_data_cache.pop(key, None)
        if self._nk_active_workspace_group_id == int(group_id):
            self._nk_active_workspace_group_id = None
        self._refresh_notekeeper()

    @staticmethod
    def _build_placeholder_board_data(group_rec: Dict[str, Any]) -> Dict[str, Any]:
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        role_raw = str(group_rec.get("role") or "user").strip().lower()
        cur_role = "admin" if role_raw in ("admin", "owner", "amministratore") else "user"
        return {
            "group_id": int(group_rec["id"]),
            "group_name": group_rec.get("group_name") or "Gruppo",
            "preset": "student",
            "color": group_rec.get("color") or "#6366F1",
            "mode": "local" if lpath else "drive",
            "source": lpath or (group_rec.get("drive_folder_id") or ""),
            "members": [],
            "members_detailed": [],
            "permissions": {},
            "current_user_role": cur_role,
            "is_admin": (cur_role == "admin"),
            "subjects": ["Generale"],
            "categories": [],
            "channels": [],
            "notes": [],
            "active_locks": [],
            "updated_at_utc": "",
            "is_loading": True,
        }

    def _request_group_board_async(
        self,
        group_rec: Dict[str, Any],
        open_board_pane: Optional[EditorPane] = None,
        open_default_channel_pane: Optional[EditorPane] = None,
        in_new_tab: bool = False,
        force: bool = False,
    ):
        gid = int(group_rec.get("id") or 0)
        if not gid:
            return
        if not force and gid in self._nk_loading_group_ids and open_board_pane is None and open_default_channel_pane is None:
            return
        self._nk_group_load_req_id += 1
        req_id = self._nk_group_load_req_id
        self._nk_loading_group_ids.add(gid)
        if open_default_channel_pane is not None:
            self._nk_pending_default_ch_pane[req_id] = open_default_channel_pane

        worker = _GroupBoardLoadWorker(
            req_id,
            group_rec,
            self._nk_author_name(),
            open_board_pane=open_board_pane,
            in_new_tab=in_new_tab,
            parent=self,
        )
        self._nk_group_load_workers.append(worker)
        worker.loaded.connect(self._on_group_board_async_loaded)
        worker.failed.connect(self._on_group_board_async_failed)
        worker.finished.connect(lambda w=worker, g_id=gid: self._cleanup_group_board_worker(w, g_id))
        if self._nk_active_workspace_group_id == gid and hasattr(self, "nk_group_shimmer_banner"):
            self.nk_group_shimmer_banner.start("Sincronizzazione canali del gruppo...")
        worker.start()

    def _cleanup_group_board_worker(self, worker: _GroupBoardLoadWorker, group_id: int):
        if worker in self._nk_group_load_workers:
            self._nk_group_load_workers.remove(worker)
        still_loading = any(
            getattr(w, "_group_id", None) == int(group_id) and w.isRunning()
            for w in self._nk_group_load_workers
        )
        if not still_loading:
            self._nk_loading_group_ids.discard(int(group_id))
        worker.deleteLater()

    def _on_group_board_async_loaded(
        self,
        req_id: int,
        group_id: int,
        board_data: dict,
        open_board_pane: Optional[EditorPane],
        in_new_tab: bool,
    ):
        gid = int(group_id)
        self._nk_loading_group_ids.discard(gid)
        if self._nk_active_workspace_group_id == gid and hasattr(self, "nk_group_shimmer_banner"):
            self.nk_group_shimmer_banner.stop()
        self._nk_group_board_cache[gid] = dict(board_data or {})

        fresh_g = self._get_flow_group_by_id(gid)
        all_g = db.get_flow_groups()
        if hasattr(self, "nk_group_rail"):
            self.nk_group_rail.set_state(all_g, self._nk_active_workspace_group_id)
        if hasattr(self, "nk_workspace_switcher"):
            self.nk_workspace_switcher.set_state(all_g, self._nk_active_workspace_group_id)
        self._sync_breadcrumb_groups(all_g)

        sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
        if self._nk_active_workspace_group_id == gid and fresh_g is not None:
            self._refresh_group_tree(fresh_g, self._active_palette(), sq, board_data=board_data, auto_fetch=False)

        new_col = board_data.get("color")
        new_role = board_data.get("current_user_role")
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            pane.refresh_group_metadata(gid, color=new_col, role=new_role)
            tab = pane.active_tab()
            if tab and tab.workspace_type == "board" and tab.group_id and int(tab.group_id) == gid:
                pane.board_widget.populate(board_data)

        default_ch_pane = self._nk_pending_default_ch_pane.pop(req_id, None)
        if default_ch_pane is not None and req_id == self._nk_group_load_req_id and fresh_g is not None:
            # Sostituisci il segnaposto di caricamento con il canale principale reale (#bacheca)
            for idx in range(len(default_ch_pane.tabs) - 1, -1, -1):
                t = default_ch_pane.tabs[idx]
                if t.workspace_type == "channel" and t.group_id == gid and t.channel_id == "__loading_default__":
                    default_ch_pane.tabs.pop(idx)
            if default_ch_pane.current_tab_index >= len(default_ch_pane.tabs):
                default_ch_pane.current_tab_index = len(default_ch_pane.tabs) - 1
            default_ch_pane.tab_bar_widget.sync_tabs(default_ch_pane.tabs, default_ch_pane.current_tab_index)
            default_ch = self._pick_default_group_channel(board_data)
            if default_ch is not None:
                self._open_group_channel_in_pane(default_ch_pane, gid, default_ch, in_new_tab=False)
            else:
                self._open_group_board_in_pane(default_ch_pane, gid, in_new_tab=False)

        if open_board_pane is not None and req_id == self._nk_group_load_req_id and fresh_g is not None:
            cur_tab = open_board_pane.active_tab()
            already_showing = bool(
                cur_tab and cur_tab.workspace_type == "board" and cur_tab.group_id and int(cur_tab.group_id) == gid
            )
            if not already_showing:
                open_board_pane.board_widget.populate(board_data)
                ctx = TabContext(
                    workspace_type="board",
                    group_id=gid,
                    group_rec=fresh_g,
                    title=f"Bacheca · {fresh_g.get('group_name')}",
                )
                open_board_pane.open_tab(ctx, in_new_tab=in_new_tab)

    def _on_group_board_async_failed(
        self,
        req_id: int,
        group_id: int,
        err_msg: str,
        open_board_pane: Optional[EditorPane],
    ):
        self._nk_pending_default_ch_pane.pop(req_id, None)
        gid = int(group_id)
        self._nk_loading_group_ids.discard(gid)
        if self._nk_active_workspace_group_id == gid and hasattr(self, "nk_group_shimmer_banner"):
            self.nk_group_shimmer_banner.stop()
        if self._nk_active_workspace_group_id == gid and gid not in self._nk_group_board_cache:
            if hasattr(self, "nk_tree"):
                self.nk_tree.blockSignals(True)
                self.nk_tree.clear()
                err_item = QTreeWidgetItem([f"Errore lettura gruppo: {err_msg}"])
                err_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.nk_tree.addTopLevelItem(err_item)
                self.nk_tree.blockSignals(False)
        if open_board_pane is not None and req_id == self._nk_group_load_req_id:
            if hasattr(self, "show_toast"):
                self.show_toast(f"Impossibile aggiornare la bacheca del gruppo: {err_msg}", level="warning")

    def _open_group_board_in_pane(self, pane: EditorPane, group_id: int, in_new_tab: bool = False):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        gid = int(group_id)
        cached = self._nk_group_board_cache.get(gid)
        board_data = cached if cached is not None else self._build_placeholder_board_data(g)
        pane.board_widget.populate(board_data)
        ctx = TabContext(
            workspace_type="board",
            group_id=gid,
            group_rec=g,
            title=f"Bacheca · {g.get('group_name')}",
        )
        pane.open_tab(ctx, in_new_tab=in_new_tab)
        self._request_group_board_async(g, open_board_pane=pane, in_new_tab=in_new_tab, force=True)

    @staticmethod
    def _pick_default_group_channel(board_data: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(board_data, dict):
            return None
        channels = [c for c in (board_data.get("channels") or []) if isinstance(c, dict) and c.get("kind") != CHANNEL_KIND_NOTES]
        if not channels:
            return None
        for ch in channels:
            if ch.get("kind") == CHANNEL_KIND_POSTS and (ch.get("name") or "").lower() in ("bacheca", "bacheca-team", "annunci", "aggiornamenti"):
                return dict(ch)
        for ch in channels:
            if ch.get("kind") == CHANNEL_KIND_POSTS:
                return dict(ch)
        return dict(channels[0])

    def _open_group_channel_in_pane(
        self,
        pane: EditorPane,
        group_id: int,
        channel_meta: Dict[str, Any],
        in_new_tab: bool = False,
    ):
        g = self._get_flow_group_by_id(int(group_id))
        if not g or not isinstance(channel_meta, dict):
            return
        gid = int(group_id)
        cid = str(channel_meta.get("id") or "")
        kind = str(channel_meta.get("kind") or CHANNEL_KIND_POSTS)
        cat_name = str(channel_meta.get("category_name") or "")
        if not cat_name:
            cached_board = self._nk_group_board_cache.get(gid) or {}
            cats = {c.get("id"): c.get("name") for c in (cached_board.get("categories") or []) if isinstance(c, dict)}
            cat_name = str(cats.get(channel_meta.get("category_id"), "") or "")

        cat_id = str(channel_meta.get("category_id") or "")
        if cat_id:
            group_sidebar_state.mark_seen(gid, cat_id, channel_id=cid)

        cached_ch = self._nk_channel_data_cache.get((gid, cid))
        ctx = TabContext(
            workspace_type="channel",
            group_id=gid,
            group_rec=g,
            title=str(channel_meta.get("name") or "canale"),
            channel_id=cid,
            channel_kind=kind,
            channel_meta=dict(channel_meta),
            channel_data=dict(cached_ch) if cached_ch is not None else {"loading": True},
            category_name=cat_name,
        )
        pane.open_tab(ctx, in_new_tab=in_new_tab)
        self._request_group_channel_async(g, channel_meta, force=(cached_ch is None))

    def _request_group_channel_async(
        self,
        group_rec: Dict[str, Any],
        channel_meta: Dict[str, Any],
        force: bool = True,
    ):
        gid = int(group_rec.get("id") or 0)
        cid = str((channel_meta or {}).get("id") or "")
        if not gid or not cid:
            return
        if not force and (gid, cid) in self._nk_channel_data_cache:
            return
        self._nk_channel_load_req_id += 1
        req_id = self._nk_channel_load_req_id
        worker = _GroupChannelLoadWorker(
            req_id,
            group_rec,
            channel_meta,
            self._nk_author_name(),
            parent=self,
        )
        self._nk_channel_load_workers.append(worker)
        worker.loaded.connect(self._on_group_channel_async_loaded)
        worker.failed.connect(self._on_group_channel_async_failed)
        worker.finished.connect(lambda w=worker: self._cleanup_group_channel_worker(w))
        worker.start()

    def _cleanup_group_channel_worker(self, worker: _GroupChannelLoadWorker):
        if worker in self._nk_channel_load_workers:
            self._nk_channel_load_workers.remove(worker)
        worker.deleteLater()

    def _on_group_channel_async_loaded(
        self,
        _req_id: int,
        group_id: int,
        channel_id: str,
        _channel_kind: str,
        payload: dict,
    ):
        gid = int(group_id)
        data = dict(payload or {})
        self._nk_channel_data_cache[(gid, channel_id)] = data
        self._refresh_open_channel_tabs(gid, channel_id, data)

    def _on_group_channel_async_failed(self, _req_id: int, _group_id: int, _channel_id: str, err_msg: str):
        if hasattr(self, "show_toast"):
            self.show_toast(f"Errore caricamento canale: {err_msg}", level="warning")

    def _refresh_open_channel_tabs(self, group_id: int, channel_id: str, payload: Dict[str, Any]):
        gid = int(group_id)
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            for idx, t in enumerate(pane.tabs):
                if t.workspace_type == "channel" and t.group_id == gid and t.channel_id == channel_id:
                    t.channel_data = dict(payload)
                    if idx == pane.current_tab_index:
                        pane._render_tab(t)

    def _active_channel_context(self, pane: EditorPane) -> Tuple[Optional[TabContext], Optional[Dict[str, Any]]]:
        tab = pane.active_tab()
        if tab is None or tab.workspace_type != "channel" or not tab.group_id or not tab.channel_id:
            return (None, None)
        g = self._get_flow_group_by_id(int(tab.group_id)) or tab.group_rec
        return (tab, g)

    def _on_nk_channel_refresh(self, pane: EditorPane):
        tab, g = self._active_channel_context(pane)
        if tab and g:
            self._request_group_channel_async(g, tab.channel_meta or {"id": tab.channel_id, "kind": tab.channel_kind}, force=True)

    def _reload_channel_after_mutation(self, group_id: int, channel_meta: Dict[str, Any]):
        g = self._get_flow_group_by_id(int(group_id))
        if g is not None:
            self._request_group_channel_async(g, channel_meta, force=True)

    def _ensure_channel_cache_dict(self, gid: int, cid: str, tab: TabContext) -> Dict[str, Any]:
        key = (int(gid), cid)
        cache = self._nk_channel_data_cache.get(key)
        if not isinstance(cache, dict):
            base = tab.channel_data if isinstance(tab.channel_data, dict) else {}
            cache = {
                "items": list(base.get("items") or []),
                "is_admin": bool(base.get("is_admin")),
                "can_write": bool(base.get("can_write", True)),
                "author": str(base.get("author") or self._nk_author_name()),
                "permissions": dict(base.get("permissions") or DEFAULT_GROUP_PERMISSIONS),
                "loading": False,
            }
            self._nk_channel_data_cache[key] = cache
        return cache

    def _on_nk_channel_create_post(self, pane: EditorPane, title: str, body: str, tag: str):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        author = self._nk_author_name()
        temp_id = f"__pending_{int(time.time() * 1000)}_{len(pane.tabs)}"
        cache = self._ensure_channel_cache_dict(gid, cid, tab)
        pending_post = {
            "id": temp_id,
            "_pending": True,
            "channel_id": cid,
            "title": (title or "").strip() or "Post senza titolo",
            "body": (body or "").strip(),
            "tag": (tag or "Discussione").strip() or "Discussione",
            "author_name": author,
            "author_email": "",
            "created_at_utc": "",
            "is_pinned": False,
            "comments": [],
        }
        items = list(cache.get("items") or [])
        pinned_cnt = sum(1 for it in items if it.get("is_pinned"))
        items.insert(pinned_cnt, pending_post)
        cache["items"] = items
        cache["loading"] = False
        self._refresh_open_channel_tabs(gid, cid, cache)

        def _on_ok(res):
            cur_list = list(cache.get("items") or [])
            replaced = False
            for idx, it in enumerate(cur_list):
                if str(it.get("id") or "") == temp_id and isinstance(res, dict):
                    cur_list[idx] = res
                    replaced = True
                    break
            if not replaced and isinstance(res, dict):
                cur_list.insert(0, res)
            cache["items"] = cur_list
            self._refresh_open_channel_tabs(gid, cid, cache)
            if hasattr(self, "show_toast"):
                self.show_toast("Post pubblicato nel canale", level="success")

        def _on_err(err):
            cache["items"] = [it for it in (cache.get("items") or []) if str(it.get("id") or "") != temp_id]
            self._refresh_open_channel_tabs(gid, cid, cache)
            self._re_sync_group_after_error(gid, err, "Bacheca Canale")

        self._run_group_mutation(
            "create_post",
            gid,
            lambda mgr: mgr.create_channel_post(g, cid, title=title, body=body, tag=tag, author=author),
            on_success=_on_ok,
            on_error=_on_err,
        )

    def _on_nk_channel_edit_post(self, pane: EditorPane, post_id: str, title: str, body: str, tag: str):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        author = self._nk_author_name()
        cache = self._ensure_channel_cache_dict(gid, cid, tab)
        items = list(cache.get("items") or [])
        prev_snapshot: Optional[Dict[str, Any]] = None
        for idx, it in enumerate(items):
            if str(it.get("id") or "") == str(post_id):
                prev_snapshot = dict(it)
                patched = dict(it)
                patched["title"] = (title or "").strip() or "Post senza titolo"
                patched["body"] = (body or "").strip()
                patched["tag"] = (tag or patched.get("tag") or "Discussione").strip() or "Discussione"
                patched["edited_at_utc"] = "now"
                patched["_pending"] = True
                items[idx] = patched
                break
        cache["items"] = items
        cache["loading"] = False
        self._refresh_open_channel_tabs(gid, cid, cache)

        def _on_ok(res):
            cur_list = list(cache.get("items") or [])
            if isinstance(res, dict):
                for idx, it in enumerate(cur_list):
                    if str(it.get("id") or "") == str(post_id):
                        merged = dict(res)
                        if not merged.get("comments") and it.get("comments"):
                            merged["comments"] = list(it.get("comments") or [])
                        cur_list[idx] = merged
                        break
            cache["items"] = cur_list
            self._refresh_open_channel_tabs(gid, cid, cache)
            if hasattr(self, "show_toast"):
                self.show_toast("Post aggiornato", level="success")

        def _on_err(err):
            if prev_snapshot is not None:
                cur_list = list(cache.get("items") or [])
                for idx, it in enumerate(cur_list):
                    if str(it.get("id") or "") == str(post_id):
                        cur_list[idx] = prev_snapshot
                        break
                cache["items"] = cur_list
                self._refresh_open_channel_tabs(gid, cid, cache)
            self._re_sync_group_after_error(gid, err, "Modifica Post")

        self._run_group_mutation(
            "edit_post",
            gid,
            lambda mgr: mgr.edit_channel_post(g, cid, post_id=post_id, title=title, body=body, tag=tag, author=author),
            on_success=_on_ok,
            on_error=_on_err,
        )

    def _on_nk_channel_add_comment(self, pane: EditorPane, post_id: str, body: str):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        author = self._nk_author_name()
        temp_cid = f"__pending_cmt_{int(time.time() * 1000)}"
        cache = self._ensure_channel_cache_dict(gid, cid, tab)
        pending_cmt = {
            "id": temp_cid,
            "post_id": post_id,
            "channel_id": cid,
            "_pending": True,
            "body": (body or "").strip(),
            "author_name": author,
            "created_at_utc": "",
        }
        for p in cache.get("items") or []:
            if str(p.get("id") or "") == post_id:
                p.setdefault("comments", []).append(pending_cmt)
                break
        if hasattr(pane, "posts_channel_widget"):
            pane.posts_channel_widget.mark_post_comments_expanded(post_id)
        self._refresh_open_channel_tabs(gid, cid, cache)

        def _on_ok(res):
            for p in cache.get("items") or []:
                if str(p.get("id") or "") == post_id:
                    cmts = list(p.get("comments") or [])
                    for idx, cm in enumerate(cmts):
                        if str(cm.get("id") or "") == temp_cid and isinstance(res, dict):
                            cmts[idx] = res
                            break
                    p["comments"] = cmts
                    break
            self._refresh_open_channel_tabs(gid, cid, cache)

        def _on_err(err):
            for p in cache.get("items") or []:
                if str(p.get("id") or "") == post_id:
                    p["comments"] = [cm for cm in (p.get("comments") or []) if str(cm.get("id") or "") != temp_cid]
                    break
            self._refresh_open_channel_tabs(gid, cid, cache)
            self._re_sync_group_after_error(gid, err, "Commento")

        self._run_group_mutation(
            "add_comment",
            gid,
            lambda mgr: mgr.add_post_comment(g, cid, post_id=post_id, body=body, author=author),
            on_success=_on_ok,
            on_error=_on_err,
        )

    def _on_nk_channel_toggle_pin_post(self, pane: EditorPane, post_id: str):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        ch_meta = dict(tab.channel_meta or {"id": cid, "kind": CHANNEL_KIND_POSTS})
        author = self._nk_author_name()
        self._run_group_mutation(
            "pin_post",
            gid,
            lambda mgr: mgr.toggle_pin_post(g, cid, post_id=post_id, author=author),
            on_success=lambda _res: self._reload_channel_after_mutation(gid, ch_meta),
            on_error=lambda err: self._re_sync_group_after_error(gid, err, "Pin Post"),
        )

    def _on_nk_channel_delete_post(self, pane: EditorPane, post_id: str):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        ans = QMessageBox.question(
            self,
            "Elimina Post",
            "Eliminare questo post e tutti i suoi commenti dal canale?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        ch_meta = dict(tab.channel_meta or {"id": cid, "kind": CHANNEL_KIND_POSTS})
        author = self._nk_author_name()
        self._run_group_mutation(
            "delete_post",
            gid,
            lambda mgr: mgr.delete_channel_post(g, cid, post_id=post_id, author=author),
            on_success=lambda _res: self._reload_channel_after_mutation(gid, ch_meta),
            on_error=lambda err: self._re_sync_group_after_error(gid, err, "Elimina Post"),
        )

    def _on_nk_channel_add_schedule(self, pane: EditorPane, payload: dict):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        author = self._nk_author_name()
        temp_id = f"__pending_sched_{int(time.time() * 1000)}"
        cache = self._ensure_channel_cache_dict(gid, cid, tab)
        pending_sched = {
            "id": temp_id,
            "channel_id": cid,
            "_pending": True,
            "title": (payload.get("title") or "Impegno").strip(),
            "entry_type": payload.get("entry_type", "recurring"),
            "weekday": int(payload.get("weekday", 0)),
            "date_str": payload.get("date_str", ""),
            "start_time": payload.get("start_time", "09:00"),
            "duration_minutes": int(payload.get("duration_minutes", 60)),
            "location": payload.get("location", ""),
            "notes": payload.get("notes", ""),
            "author_name": author,
        }
        items = list(cache.get("items") or [])
        items.insert(0, pending_sched)
        cache["items"] = items
        cache["loading"] = False
        self._refresh_open_channel_tabs(gid, cid, cache)

        def _on_ok(res):
            cur_list = list(cache.get("items") or [])
            replaced = False
            for idx, it in enumerate(cur_list):
                if str(it.get("id") or "") == temp_id and isinstance(res, dict):
                    cur_list[idx] = res
                    replaced = True
                    break
            if not replaced and isinstance(res, dict):
                cur_list.append(res)
            cur_list.sort(
                key=lambda x: (
                    0 if x.get("entry_type") == "recurring" else 1,
                    int(x.get("weekday", 0)) if x.get("entry_type") == "recurring" else 99,
                    str(x.get("date_str") or "9999-99-99"),
                    str(x.get("start_time") or "09:00"),
                )
            )
            cache["items"] = cur_list
            self._refresh_open_channel_tabs(gid, cid, cache)
            if hasattr(self, "show_toast"):
                self.show_toast("Voce aggiunta a Orari & Scadenze", level="success")

        def _on_err(err):
            cache["items"] = [it for it in (cache.get("items") or []) if str(it.get("id") or "") != temp_id]
            self._refresh_open_channel_tabs(gid, cid, cache)
            self._re_sync_group_after_error(gid, err, "Orari")

        self._run_group_mutation(
            "add_schedule",
            gid,
            lambda mgr: mgr.add_schedule_item(
                g,
                cid,
                title=payload.get("title", ""),
                entry_type=payload.get("entry_type", "recurring"),
                weekday=int(payload.get("weekday", 0)),
                date_str=payload.get("date_str", ""),
                start_time=payload.get("start_time", "09:00"),
                duration_minutes=int(payload.get("duration_minutes", 60)),
                location=payload.get("location", ""),
                notes=payload.get("notes", ""),
                author=author,
            ),
            on_success=_on_ok,
            on_error=_on_err,
        )

    def _on_nk_channel_delete_schedule(self, pane: EditorPane, item_id: str):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        ch_meta = dict(tab.channel_meta or {"id": cid, "kind": CHANNEL_KIND_SCHEDULE})
        author = self._nk_author_name()
        self._run_group_mutation(
            "delete_schedule",
            gid,
            lambda mgr: mgr.delete_schedule_item(g, cid, item_id=item_id, author=author),
            on_success=lambda _res: self._reload_channel_after_mutation(gid, ch_meta),
            on_error=lambda err: self._re_sync_group_after_error(gid, err, "Orari"),
        )

    def _on_nk_channel_import_flowtime(self, pane: EditorPane, items: list):
        tab, g = self._active_channel_context(pane)
        if not items or not tab:
            return
        from core.calendar_sync import calendar_manager
        gid = int(tab.group_id or 0)
        gname = (g or {}).get("group_name") or "Gruppo"
        gcol = normalize_hex_color((g or {}).get("color"))
        cached_b = self._nk_group_board_cache.get(gid) or {}
        preset = cached_b.get("preset") or "student"
        cat_name = "Studio" if preset == "student" else ("Lavoro" if preset == "work" else "Personale")
        today = dt_date.today()
        imported_count = 0

        for it in items:
            if not isinstance(it, dict):
                continue
            title = (it.get("title") or "Impegno Gruppo").strip()
            etype = (it.get("entry_type") or "recurring").strip().lower()
            start_t = (it.get("start_time") or "09:00").strip()
            dur = max(15, int(it.get("duration_minutes") or 60))
            loc = (it.get("location") or "").strip()
            notes = (it.get("notes") or "").strip()
            desc = f"[FlowGroup: {gname}] {notes}".strip()

            try:
                if etype == "recurring":
                    wd = max(0, min(6, int(it.get("weekday", 0))))
                    delta = (wd - today.weekday()) % 7
                    next_d = today + timedelta(days=delta)
                    calendar_manager.create_event(
                        summary=title,
                        date_str=next_d.isoformat(),
                        start_time_str=start_t,
                        duration_minutes=dur,
                        description=desc,
                        location=loc,
                        category=cat_name,
                        subject=gname,
                        color=gcol,
                        push_to_google=False,
                        item_type="event",
                        recurrence="weekly",
                    )
                    imported_count += 1
                else:
                    d_str = (it.get("date_str") or today.isoformat()).strip()
                    calendar_manager.create_event(
                        summary=title,
                        date_str=d_str,
                        start_time_str=start_t,
                        duration_minutes=dur,
                        description=desc,
                        location=loc,
                        category=cat_name,
                        subject=gname,
                        color=gcol,
                        push_to_google=False,
                        item_type="event",
                        recurrence="none",
                    )
                    db.add_exam_countdown(
                        subject_id=None,
                        exam_title=f"{title} ({gname})",
                        exam_date=d_str,
                        cfu=0,
                    )
                    imported_count += 1
            except Exception as exc:
                logger.warning(f"Errore importazione FlowTime da gruppo: {exc}")

        if hasattr(self, "_refresh_flowtime_page"):
            self._refresh_flowtime_page()
        if hasattr(self, "_refresh_exam_countdowns"):
            self._refresh_exam_countdowns()
        if hasattr(self, "show_toast"):
            if imported_count:
                self.show_toast(f"Importati {imported_count} impegni in FlowTime", level="success")
            else:
                self.show_toast("Nessun impegno valido da importare", level="warning")

    def _on_nk_channel_add_resource(self, pane: EditorPane, payload: dict):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        author = self._nk_author_name()
        temp_id = f"__pending_res_{int(time.time() * 1000)}"
        cache = self._ensure_channel_cache_dict(gid, cid, tab)
        pending_res = {
            "id": temp_id,
            "channel_id": cid,
            "_pending": True,
            "title": (payload.get("title") or payload.get("url") or "Fonte").strip(),
            "url": (payload.get("url") or "").strip(),
            "category": payload.get("category", "Link Web"),
            "description": payload.get("description", ""),
            "author_name": author,
            "created_at_utc": "",
        }
        items = list(cache.get("items") or [])
        items.insert(0, pending_res)
        cache["items"] = items
        cache["loading"] = False
        self._refresh_open_channel_tabs(gid, cid, cache)

        def _on_ok(res):
            cur_list = list(cache.get("items") or [])
            replaced = False
            for idx, it in enumerate(cur_list):
                if str(it.get("id") or "") == temp_id and isinstance(res, dict):
                    cur_list[idx] = res
                    replaced = True
                    break
            if not replaced and isinstance(res, dict):
                cur_list.insert(0, res)
            cache["items"] = cur_list
            self._refresh_open_channel_tabs(gid, cid, cache)
            if hasattr(self, "show_toast"):
                self.show_toast("Fonte aggiunta al canale", level="success")

        def _on_err(err):
            cache["items"] = [it for it in (cache.get("items") or []) if str(it.get("id") or "") != temp_id]
            self._refresh_open_channel_tabs(gid, cid, cache)
            self._re_sync_group_after_error(gid, err, "Fonti")

        self._run_group_mutation(
            "add_resource",
            gid,
            lambda mgr: mgr.add_resource_item(
                g,
                cid,
                title=payload.get("title", ""),
                url=payload.get("url", ""),
                category=payload.get("category", "Link Web"),
                description=payload.get("description", ""),
                author=author,
            ),
            on_success=_on_ok,
            on_error=_on_err,
        )

    def _on_nk_channel_delete_resource(self, pane: EditorPane, item_id: str):
        tab, g = self._active_channel_context(pane)
        if not tab or not g:
            return
        gid = int(tab.group_id)
        cid = tab.channel_id
        ch_meta = dict(tab.channel_meta or {"id": cid, "kind": CHANNEL_KIND_RESOURCES})
        author = self._nk_author_name()
        self._run_group_mutation(
            "delete_resource",
            gid,
            lambda mgr: mgr.delete_resource_item(g, cid, item_id=item_id, author=author),
            on_success=lambda _res: self._reload_channel_after_mutation(gid, ch_meta),
            on_error=lambda err: self._re_sync_group_after_error(gid, err, "Fonti"),
        )

    def _on_nk_channel_ask_whis(self, pane: EditorPane, resource_dict: dict):
        tab, g = self._active_channel_context(pane)
        gname = (g or {}).get("group_name") or "Gruppo"
        title = (resource_dict.get("title") or "").strip()
        url = (resource_dict.get("url") or "").strip()
        desc = (resource_dict.get("description") or "").strip()
        prompt = f"Analizza o spiegami questa fonte del gruppo '{gname}': {title}"
        if url:
            prompt += f" ({url})"
        if desc:
            prompt += f" — {desc}"
        self._open_floating_whis(prefill=prompt)

    def _on_nk_group_category_toggled(self, group_id: int, category_id: str, is_expanded: bool):
        sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
        if sq:
            return
        gid = int(group_id)
        cached = self._nk_group_board_cache.get(gid) or {}
        categories = list(cached.get("categories") or [])
        cat_meta = next((c for c in categories if str(c.get("id")) == category_id), None)
        is_gen = bool((cat_meta or {}).get("is_general"))
        if is_expanded:
            evicted = set(group_sidebar_state.on_category_expanded(gid, category_id, categories))
            self.nk_tree.blockSignals(True)
            try:
                for i in range(self.nk_tree.topLevelItemCount()):
                    top_it = self.nk_tree.topLevelItem(i)
                    if top_it is None:
                        continue
                    tdata = top_it.data(0, ROLE_NODE_DATA)
                    if not tdata or tdata[0] != "group_category" or len(tdata) < 3:
                        continue
                    t_cid = str((tdata[2] or {}).get("id") or "")
                    if t_cid == category_id:
                        top_it.setData(0, ROLE_ACTIVITY_DOT, None)
                    elif t_cid in evicted:
                        top_it.setExpanded(False)
            finally:
                self.nk_tree.blockSignals(False)
        else:
            group_sidebar_state.on_category_collapsed(gid, category_id, is_general=is_gen)

    def _on_nk_create_group_category_dialog(self, group_id: int):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        cached = self._nk_group_board_cache.get(int(group_id)) or {}
        preset_key = cached.get("preset") or "student"
        cat_lbl = GROUP_PRESETS.get(preset_key, GROUP_PRESETS["student"]).get("category_label") or "Categoria"
        dlg = CreateGroupCategoryDialog(category_label=cat_lbl, palette=self._active_palette(), parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        payload = dlg.result_payload()
        author = self._nk_author_name()
        gid = int(group_id)
        if self._nk_active_workspace_group_id == gid and hasattr(self, "nk_group_shimmer_banner"):
            self.nk_group_shimmer_banner.start(f"Creazione categoria «{payload['name']}»...")
        self._run_group_mutation(
            "create_category",
            gid,
            lambda mgr: mgr.create_category(g, payload["name"], starter_kinds=payload["starter_kinds"], author=author),
            on_success=lambda res: (
                self.nk_group_shimmer_banner.stop() if hasattr(self, "nk_group_shimmer_banner") else None,
                group_sidebar_state.on_category_expanded(
                    gid,
                    str((res or {}).get("category", {}).get("id") or ""),
                    list((self._nk_group_board_cache.get(gid) or {}).get("categories") or []),
                ),
                self._refresh_open_group_tabs_and_boards(gid),
            ),
            on_error=lambda err: (
                self.nk_group_shimmer_banner.stop() if hasattr(self, "nk_group_shimmer_banner") else None,
                self._re_sync_group_after_error(gid, err, "Nuova Categoria"),
            ),
        )

    def _on_nk_create_group_channel_dialog(self, group_id: int, default_category_id: str = ""):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        gid = int(group_id)
        cached = self._nk_group_board_cache.get(gid) or {}
        categories = list(cached.get("categories") or [])
        if not categories:
            try:
                mf = flow_groups.read_group_manifest(g)
                categories = list(mf.get("categories") or [])
            except Exception:
                categories = [{"id": "general", "name": "GENERALE", "is_general": True, "order": 0}]
        is_adm = bool(cached.get("is_admin")) if cached else (normalize_role(g.get("role")) == "admin")
        dlg = CreateGroupChannelDialog(
            categories=categories,
            default_category_id=default_category_id,
            is_admin=is_adm,
            palette=self._active_palette(),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        payload = dlg.result_payload()
        author = self._nk_author_name()
        if self._nk_active_workspace_group_id == gid and hasattr(self, "nk_group_shimmer_banner"):
            self.nk_group_shimmer_banner.start(f"Creazione canale «#{payload['name']}»...")
        self._run_group_mutation(
            "create_channel",
            gid,
            lambda mgr: mgr.create_channel(
                g,
                category_id=payload["category_id"],
                name=payload["name"],
                kind=payload["kind"],
                write_policy=payload["write_policy"],
                author=author,
            ),
            on_success=lambda _res: (
                self.nk_group_shimmer_banner.stop() if hasattr(self, "nk_group_shimmer_banner") else None,
                self._refresh_open_group_tabs_and_boards(gid),
            ),
            on_error=lambda err: (
                self.nk_group_shimmer_banner.stop() if hasattr(self, "nk_group_shimmer_banner") else None,
                self._re_sync_group_after_error(gid, err, "Nuovo Canale"),
            ),
        )

    def _on_nk_toggle_pin_group_category(self, group_id: int, category_id: str):
        group_sidebar_state.toggle_pin_category(int(group_id), category_id)
        self._refresh_notekeeper(auto_fetch=False)

    def _on_nk_rename_group_category(self, group_id: int, category_id: str):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        new_name, ok = QInputDialog.getText(self, "Rinomina Categoria", "Nuovo nome categoria:")
        if not ok or not new_name.strip():
            return
        author = self._nk_author_name()
        self._run_group_mutation(
            "rename_category",
            int(group_id),
            lambda mgr: mgr.rename_category(g, category_id, new_name.strip(), author=author),
            on_success=lambda _res: self._refresh_open_group_tabs_and_boards(int(group_id)),
            on_error=lambda err: self._re_sync_group_after_error(int(group_id), err, "Rinomina Categoria"),
        )

    def _on_nk_delete_group_category(self, group_id: int, category_id: str):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        ans = QMessageBox.question(
            self,
            "Elimina Categoria",
            "Rimuovere questa categoria e i suoi canali dalla struttura del gruppo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        author = self._nk_author_name()
        self._run_group_mutation(
            "delete_category",
            int(group_id),
            lambda mgr: mgr.delete_category(g, category_id, author=author),
            on_success=lambda _res: self._refresh_open_group_tabs_and_boards(int(group_id)),
            on_error=lambda err: self._re_sync_group_after_error(int(group_id), err, "Elimina Categoria"),
        )

    def _on_nk_toggle_group_channel_policy(self, group_id: int, ch_dict: dict):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        cid = str((ch_dict or {}).get("id") or "")
        if not cid:
            return
        new_pol = WRITE_POLICY_EVERYONE if ch_dict.get("write_policy") == WRITE_POLICY_ADMIN_ONLY else WRITE_POLICY_ADMIN_ONLY
        author = self._nk_author_name()
        self._run_group_mutation(
            "channel_policy",
            int(group_id),
            lambda mgr: mgr.update_channel_policy(g, cid, new_pol, author=author),
            on_success=lambda res: (
                self._refresh_open_group_tabs_and_boards(int(group_id)),
                self._reload_channel_after_mutation(int(group_id), res or dict(ch_dict)),
            ),
            on_error=lambda err: self._re_sync_group_after_error(int(group_id), err, "Permessi Canale"),
        )

    def _on_nk_delete_group_channel(self, group_id: int, ch_dict: dict):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        cid = str((ch_dict or {}).get("id") or "")
        cname = str((ch_dict or {}).get("name") or cid)
        ans = QMessageBox.question(
            self,
            "Elimina Canale",
            f"Rimuovere il canale '#{cname}' dalla struttura del gruppo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        author = self._nk_author_name()
        self._run_group_mutation(
            "delete_channel",
            int(group_id),
            lambda mgr: mgr.delete_channel(g, cid, author=author),
            on_success=lambda _res: self._refresh_open_group_tabs_and_boards(int(group_id)),
            on_error=lambda err: self._re_sync_group_after_error(int(group_id), err, "Elimina Canale"),
        )

    def _on_nk_new_group_note_in_subject(self, group_id: int, subject_name: str):
        g = self._get_flow_group_by_id(int(group_id))
        if not g:
            return
        gid = int(group_id)
        title, ok = QInputDialog.getText(self, "Nuova Nota di Gruppo", f"Titolo nota in '{subject_name}':")
        if not ok or not title.strip():
            return
        clean_title = title.strip()
        author = self._nk_author_name()
        if self._nk_active_workspace_group_id == gid and hasattr(self, "nk_group_shimmer_banner"):
            self.nk_group_shimmer_banner.start(f"Creazione nota «{clean_title}»...")
        cached = self._nk_group_board_cache.get(gid)
        if isinstance(cached, dict) and self._nk_active_workspace_group_id == gid:
            notes = list(cached.get("notes") or [])
            notes.append({
                "subject": subject_name,
                "filename": f"{clean_title}.md",
                "rel_path": f"{subject_name}/{clean_title}.md",
                "title": f"{clean_title} (creazione...)",
                "status": NOTE_STATUS_PUBLISHED,
                "_pending": True,
            })
            cached["notes"] = notes
            sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
            self._refresh_group_tree(g, self._active_palette(), sq, board_data=cached, auto_fetch=False)

        self._run_group_mutation(
            "new_group_note",
            gid,
            lambda mgr: mgr.publish_note(g, subject=subject_name, title=clean_title, markdown_content=f"# {clean_title}\n\n", author=author),
            on_success=lambda _res: (
                self.nk_group_shimmer_banner.stop() if hasattr(self, "nk_group_shimmer_banner") else None,
                self._refresh_open_group_tabs_and_boards(gid),
            ),
            on_error=lambda err: (
                self.nk_group_shimmer_banner.stop() if hasattr(self, "nk_group_shimmer_banner") else None,
                self._re_sync_group_after_error(gid, err, "Nuova Nota Gruppo"),
            ),
        )

    def _on_nk_refresh_group_board(self, pane: EditorPane):
        tab = pane.active_tab()
        if tab and tab.group_id:
            gid = int(tab.group_id)
            g = self._get_flow_group_by_id(gid) or (tab.group_rec or {})
            self._nk_group_board_cache.pop(gid, None)
            self._request_group_board_async(g, open_board_pane=pane, in_new_tab=False, force=True)

    def _get_flow_group_by_id(self, group_id: int) -> Optional[Dict[str, Any]]:
        for g in db.get_flow_groups():
            if int(g["id"]) == int(group_id):
                return g
        return None

    def _sync_breadcrumb_groups(self, groups: Optional[List[Dict[str, Any]]] = None):
        g_list = groups if groups is not None else db.get_flow_groups()
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is not None and hasattr(pane, "breadcrumb"):
                pane.breadcrumb.set_groups(g_list)

    def _run_group_mutation(
        self,
        action_name: str,
        group_id: int,
        fn: Callable[[Any], Any],
        on_success: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ):
        worker = _GroupMutationWorker(action_name, group_id, fn, parent=self)
        self._nk_group_mutation_workers.append(worker)
        if on_success is not None:
            worker.succeeded.connect(lambda _act, _gid, res, cb=on_success: cb(res))
        if on_error is not None:
            worker.failed.connect(lambda _act, _gid, err, cb=on_error: cb(err))
        worker.finished.connect(lambda w=worker: self._cleanup_group_mutation_worker(w))
        worker.start()

    def _cleanup_group_mutation_worker(self, worker: _GroupMutationWorker):
        if worker in self._nk_group_mutation_workers:
            self._nk_group_mutation_workers.remove(worker)
        worker.deleteLater()

    def _sync_all_group_chrome_fast(self, group_id: int, color: Optional[str] = None, role: Optional[str] = None):
        gid = int(group_id)
        cached = self._nk_group_board_cache.get(gid)
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            pane.refresh_group_metadata(gid, color=color, role=role)
            tab = pane.active_tab()
            if tab and tab.workspace_type == "board" and tab.group_id and int(tab.group_id) == gid and cached is not None:
                pane.board_widget.populate(cached)
        groups = db.get_flow_groups()
        if hasattr(self, "nk_workspace_switcher"):
            self.nk_workspace_switcher.set_state(groups, self._nk_active_workspace_group_id)
        if hasattr(self, "nk_group_rail"):
            self.nk_group_rail.set_state(groups, self._nk_active_workspace_group_id)
        self._sync_breadcrumb_groups(groups)

    def _re_sync_group_after_error(self, group_id: int, err_msg: str, title: str = "FlowGroups"):
        gid = int(group_id)
        self._nk_group_board_cache.pop(gid, None)
        if hasattr(self, "show_toast"):
            self.show_toast(f"{title}: {err_msg}", level="warning")
        else:
            QMessageBox.warning(self, title, err_msg)
        fresh_g = self._get_flow_group_by_id(gid)
        if fresh_g is not None:
            open_pane = None
            for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
                if pane is None:
                    continue
                t = pane.active_tab()
                if t and t.workspace_type == "board" and t.group_id and int(t.group_id) == gid:
                    open_pane = pane
                    break
            self._request_group_board_async(fresh_g, open_board_pane=open_pane, in_new_tab=False, force=True)

    def _refresh_open_group_tabs_and_boards(self, group_id: int, color: Optional[str] = None, role: Optional[str] = None):
        gid = int(group_id)
        self._nk_group_board_cache.pop(gid, None)
        fresh_g = self._get_flow_group_by_id(gid)
        open_board_pane: Optional[EditorPane] = None
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            pane.refresh_group_metadata(gid, color=color, role=role)
            tab = pane.active_tab()
            if tab and tab.workspace_type == "board" and tab.group_id and int(tab.group_id) == gid:
                open_board_pane = pane
        groups = db.get_flow_groups()
        if hasattr(self, "nk_workspace_switcher"):
            self.nk_workspace_switcher.set_state(groups, self._nk_active_workspace_group_id)
        if hasattr(self, "nk_group_rail"):
            self.nk_group_rail.set_state(groups, self._nk_active_workspace_group_id)
        self._sync_breadcrumb_groups(groups)
        if fresh_g is not None and (open_board_pane is not None or self._nk_active_workspace_group_id == gid):
            self._request_group_board_async(fresh_g, open_board_pane=open_board_pane, in_new_tab=False, force=True)

    def _on_nk_change_group_color(self, group_id: int, color_hex: str):
        gid = int(group_id)
        g = self._get_flow_group_by_id(gid)
        if not g:
            return
        cached = self._nk_group_board_cache.get(gid)
        is_adm = bool(cached.get("is_admin")) if cached is not None else (normalize_role(g.get("role")) == "admin")
        if not is_adm:
            QMessageBox.warning(self, "FlowGroups", "Solo un Amministratore può cambiare il colore del gruppo.")
            return
        clean_col = normalize_hex_color(color_hex)
        author = self._nk_author_name()

        # Aggiornamento ottimistico immediato (0 ms su UI e SQLite)
        db.update_flow_group_color(gid, clean_col)
        if cached is not None:
            cached["color"] = clean_col
        self._sync_all_group_chrome_fast(gid, color=clean_col)

        self._run_group_mutation(
            "change_color",
            gid,
            lambda mgr, grp=dict(g), col=clean_col, auth=author: mgr.update_group_color(grp, col, author=auth),
            on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Colore"),
        )

    def _on_nk_change_group_color_from_board(self, _pane: EditorPane, group_id: int, color_hex: str):
        self._on_nk_change_group_color(int(group_id), color_hex)

    def _on_nk_change_member_role(self, _pane: EditorPane, group_id: int, member_id: str, new_role: str):
        gid = int(group_id)
        g = self._get_flow_group_by_id(gid)
        if not g:
            return
        cached = self._nk_group_board_cache.get(gid)
        is_adm = bool(cached.get("is_admin")) if cached is not None else (normalize_role(g.get("role")) == "admin")
        if not is_adm:
            QMessageBox.warning(self, "FlowGroups — Ruoli", "Solo un Amministratore può modificare i ruoli dei membri.")
            return

        target_role = normalize_role(new_role)
        target_key = (member_id or "").strip().lower()
        author = self._nk_author_name()
        resolved_self_role: Optional[str] = None

        if cached is not None and isinstance(cached.get("members_detailed"), list):
            members = cached["members_detailed"]
            found_m = None
            for m in members:
                if isinstance(m, dict) and target_key in ((m.get("email") or "").strip().lower(), (m.get("name") or "").strip().lower()):
                    found_m = m
                    break
            if found_m is not None:
                if normalize_role(found_m.get("role")) == "admin" and target_role != "admin":
                    admin_count = sum(1 for m in members if isinstance(m, dict) and normalize_role(m.get("role")) == "admin")
                    if admin_count <= 1:
                        QMessageBox.warning(self, "FlowGroups — Ruoli", "Il gruppo deve avere almeno un Amministratore.")
                        return
                found_m["role"] = target_role
                ident = flow_groups._current_author_identity(author)
                self_keys = {k for k in (ident["email"].lower(), ident["name"].lower()) if k}
                if target_key in self_keys:
                    resolved_self_role = target_role
                    db.update_flow_group_role(gid, target_role)
                    cached["current_user_role"] = target_role
                    cached["is_admin"] = (target_role == "admin")
        self._sync_all_group_chrome_fast(gid, role=resolved_self_role)

        def _sync_role_after_save(_res):
            fresh = self._get_flow_group_by_id(gid)
            self._sync_all_group_chrome_fast(gid, role=(fresh or {}).get("role"))

        self._run_group_mutation(
            "set_member_role",
            gid,
            lambda mgr, grp=dict(g), mid=member_id, nr=target_role, auth=author: mgr.set_member_role(grp, mid, nr, author=auth),
            on_success=_sync_role_after_save,
            on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Ruoli"),
        )

    def _on_nk_update_group_permissions(self, _pane: EditorPane, group_id: int, permissions: dict):
        gid = int(group_id)
        g = self._get_flow_group_by_id(gid)
        if not g:
            return
        cached = self._nk_group_board_cache.get(gid)
        is_adm = bool(cached.get("is_admin")) if cached is not None else (normalize_role(g.get("role")) == "admin")
        if not is_adm:
            QMessageBox.warning(self, "FlowGroups — Permessi", "Solo un Amministratore può modificare i permessi del gruppo.")
            return
        author = self._nk_author_name()
        clean_perms = dict(permissions or {})

        # Aggiornamento ottimistico su cache, schede aperte e bacheca (nessun blocco UI)
        if cached is not None:
            cached["permissions"] = clean_perms
            can_maint = True if cached.get("is_admin") else bool(clean_perms.get("users_can_set_maintenance", True))
            cached["can_set_maintenance"] = can_maint
            ident = flow_groups._current_author_identity(author)
            cur_email = (ident.get("email") or "").strip().lower()
            cur_name = (ident.get("name") or "").strip().lower()
            for n in cached.get("notes") or []:
                if cached.get("is_admin") or clean_perms.get("users_can_delete_any"):
                    n["can_delete"] = True
                elif clean_perms.get("users_can_delete_own"):
                    cb_e = (n.get("created_by_email") or "").strip().lower()
                    cb_n = (n.get("created_by_name") or "").strip().lower()
                    n["can_delete"] = bool((cur_email and cb_e and cur_email == cb_e) or (cur_name and cb_n and cur_name == cb_n))
                else:
                    n["can_delete"] = False
            for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
                if pane is None:
                    continue
                for t in pane.tabs:
                    if t.workspace_type == "group" and t.group_id and int(t.group_id) == gid:
                        t.can_set_maintenance = can_maint
                        match_n = next((x for x in (cached.get("notes") or []) if x.get("rel_path") == t.rel_path), None)
                        if match_n is not None:
                            t.can_delete_in_group = bool(match_n.get("can_delete"))
                cur_t = pane.active_tab()
                if cur_t and cur_t.workspace_type == "group" and cur_t.group_id and int(cur_t.group_id) == gid:
                    pane.breadcrumb.update_from_tab(cur_t)
                    pane._render_tab(cur_t)
        self._sync_all_group_chrome_fast(gid)

        self._run_group_mutation(
            "update_permissions",
            gid,
            lambda mgr, grp=dict(g), perms=clean_perms, auth=author: mgr.update_group_permissions(grp, perms, author=auth),
            on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Permessi"),
        )

    def _on_nk_open_group_note_from_board(self, pane: EditorPane, item: dict):
        tab = pane.active_tab()
        g = (tab.group_rec if tab else None) or {}
        if not g and self._nk_active_workspace_group_id:
            groups = {int(x["id"]): x for x in db.get_flow_groups()}
            g = groups.get(int(self._nk_active_workspace_group_id), {})
        if g:
            self._open_group_note_in_pane(pane, g, item, in_new_tab=True)

    def _open_group_note_in_pane(
        self,
        pane: EditorPane,
        group_rec: Dict[str, Any],
        item: Dict[str, Any],
        in_new_tab: bool = False,
    ):
        try:
            title, md = flow_groups.download_note(group_rec, item)
        except Exception as exc:
            QMessageBox.warning(self, "FlowGroups", f"Impossibile aprire la nota del gruppo:\n{exc}")
            return
        gid = int(group_rec["id"])
        cached = self._nk_group_board_cache.get(gid) or {}
        is_adm = bool(cached.get("is_admin")) if cached else (normalize_role(group_rec.get("role")) == "admin")
        perms = cached.get("permissions") or {}
        can_maint = bool(cached.get("can_set_maintenance", is_adm or perms.get("users_can_set_maintenance", True)))
        can_del = bool(item.get("can_delete")) if "can_delete" in item else bool(
            is_adm or flow_groups.can_delete_note(group_rec, note_meta=item, author=self._nk_author_name())
        )
        note_status = (item.get("status") or NOTE_STATUS_PUBLISHED).strip().lower()
        maint_by = (item.get("maintenance_by_name") or "").strip()

        ctx = TabContext(
            workspace_type="group",
            group_id=gid,
            group_rec=group_rec,
            subject=item.get("subject") or "Generale",
            title=title,
            rel_path=item.get("rel_path") or f"{item.get('subject')}/{item.get('filename')}",
            group_note_item=item,
            content_markdown=md,
            is_dirty=False,
            is_locked_by_me=bool(item.get("locked_by_me")),
            lock_info=item.get("lock_info"),
            note_status=note_status,
            maintenance_by=maint_by,
            can_delete_in_group=can_del,
            can_set_maintenance=can_maint,
            created_by_name=item.get("created_by_name") or "",
            created_by_email=item.get("created_by_email") or "",
            created_by_avatar=item.get("created_by_avatar") or "",
            last_edited_by_name=item.get("last_edited_by_name") or "",
            last_edited_by_email=item.get("last_edited_by_email") or "",
            last_edited_at_utc=item.get("last_edited_at_utc") or "",
        )
        pane.open_tab(ctx, in_new_tab=in_new_tab)

    def _open_nk_tree_node(self, data: object, in_new_tab: bool = False, in_split: bool = False):
        if not data:
            return
        target_pane = self._active_nk_pane()
        if in_split:
            if self.nk_pane_right.isHidden():
                self.nk_pane_right.show()
                self._rebalance_nk_splitter()
            target_pane = self.nk_pane_right
            in_new_tab = True

        kind = data[0]
        if kind == "todos":
            self._open_all_todos_dialog()
            return
        if kind == "graph":
            self._on_nav_clicked(3)
            return
        if kind == "note":
            self._load_note_into_nk_editor(int(data[1]), pane=target_pane, in_new_tab=in_new_tab)
        elif kind == "trashed_note":
            self._load_note_into_nk_editor(int(data[1]), pane=target_pane, in_new_tab=in_new_tab)
        elif kind == "group_board":
            self._open_group_board_in_pane(target_pane, int(data[1]), in_new_tab=in_new_tab)
        elif kind == "group_channel":
            self._open_group_channel_in_pane(target_pane, int(data[1]), dict(data[2]), in_new_tab=in_new_tab)
        elif kind == "group_note":
            gid = int(data[1])
            item = data[2]
            groups = {int(x["id"]): x for x in db.get_flow_groups()}
            g = groups.get(gid)
            if g:
                self._open_group_note_in_pane(target_pane, g, item, in_new_tab=in_new_tab)
        if in_split:
            self._on_nk_pane_activated(self.nk_pane_right)
            self._sync_toolbar_from_active_pane()

    def _rebalance_nk_splitter(self):
        if not hasattr(self, "nk_panes_splitter"):
            return
        w = max(self.nk_panes_splitter.width(), 900)
        has_right = hasattr(self, "nk_pane_right") and not self.nk_pane_right.isHidden()
        has_doc = hasattr(self, "nk_doc_pane") and not self.nk_doc_pane.isHidden()
        if has_right and has_doc:
            self.nk_panes_splitter.setSizes([int(w * 0.36), int(w * 0.32), int(w * 0.32)])
        elif has_right:
            self.nk_panes_splitter.setSizes([w // 2, w // 2, 0])
        elif has_doc:
            self.nk_panes_splitter.setSizes([int(w * 0.54), 0, int(w * 0.46)])
        else:
            self.nk_panes_splitter.setSizes([w, 0, 0])

    def _on_nk_toggle_split_view(self):
        if not hasattr(self, "nk_pane_right"):
            return
        if not self.nk_pane_right.isHidden():
            self.nk_pane_right.hide()
            self._rebalance_nk_splitter()
            self._nk_active_pane = None
            self._on_nk_pane_activated(self.nk_pane_left)
            self._sync_toolbar_from_active_pane()
            return

        self.nk_pane_right.show()
        self._rebalance_nk_splitter()
        if not self.nk_pane_right.tabs:
            cur_tab = self.nk_pane_left.active_tab()
            if cur_tab is not None and cur_tab.workspace_type == "local" and cur_tab.note_id:
                self._load_note_into_nk_editor(cur_tab.note_id, pane=self.nk_pane_right, in_new_tab=True)
            elif cur_tab is not None and cur_tab.workspace_type == "group" and cur_tab.group_rec and cur_tab.group_note_item:
                self._open_group_note_in_pane(self.nk_pane_right, cur_tab.group_rec, cur_tab.group_note_item, in_new_tab=True)
            elif cur_tab is not None and cur_tab.workspace_type == "channel" and cur_tab.group_id and cur_tab.channel_meta:
                self._open_group_channel_in_pane(self.nk_pane_right, cur_tab.group_id, cur_tab.channel_meta, in_new_tab=True)
            else:
                self.nk_pane_right.open_new_empty_tab(
                    subject=self._nk_current_filter_subject or "Generale",
                    topic=self._nk_current_filter_topic or "Generale",
                    profile=self._nk_author_name(),
                )
        self._nk_active_pane = None
        self._on_nk_pane_activated(self.nk_pane_right)
        self._sync_toolbar_from_active_pane()

    # -----------------------------------------------------------------
    # PANNELLO DOCUMENTO LATERALE (PDF / PPTX) + DRAG & DROP
    # -----------------------------------------------------------------
    def _on_nk_toggle_side_document(self, checked: bool = False):
        _ = checked
        if not hasattr(self, "nk_doc_pane"):
            return
        if not self.nk_doc_pane.isHidden():
            self.nk_doc_pane.hide()
            self._rebalance_nk_splitter()
            if hasattr(self, "nk_ribbon"):
                self.nk_ribbon.set_side_document_active(False)
            return

        if not self.nk_doc_pane.is_loaded():
            if not self.nk_doc_pane.open_file_dialog():
                if hasattr(self, "nk_ribbon"):
                    self.nk_ribbon.set_side_document_active(False)
                return

        self.nk_doc_pane.show()
        self._rebalance_nk_splitter()
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_side_document_active(True)

    def _on_doc_pane_closed(self):
        self._rebalance_nk_splitter()
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_side_document_active(False)

    def _on_doc_insert_image(self, qimg, label: str):
        pane = self._active_nk_pane()
        ed = pane.editor_body if pane is not None else None
        if ed is None:
            return
        if ed.is_studio_view:
            ed.set_studio_view(False)
        ed._save_and_insert_image(qimg, alt=label or "Documento")
        ed._show_discrete_toast(f"{label} inserita nella nota")
        ed.setFocus()

    def _on_doc_insert_text(self, text: str):
        pane = self._active_nk_pane()
        ed = pane.editor_body if pane is not None else None
        if ed is None or not text:
            return
        if ed.is_studio_view:
            ed.set_studio_view(False)
        ed.insert_document_text_at_cursor(text, toast_label="Testo documento")

    def _on_doc_ask_whis(self, doc_title: str, page_text: str, page_num: int):
        excerpt = (page_text or "").strip()[:2800]
        prompt = f"Spiega e sintetizza i concetti chiave di '{doc_title}' (Pagina {page_num}):\n\n{excerpt}"
        if hasattr(self, "floating_whis"):
            self.floating_whis.set_context(self._collect_whis_ui_context())
            self.floating_whis.open_panel()
            if hasattr(self.floating_whis, "input_edit"):
                self.floating_whis.input_edit.setText(prompt)
            self.floating_whis.raise_()

    # -----------------------------------------------------------------
    # INVIO NOTE AD AMICI, ACCOUNT SUPABASE & NOTIFICHE INBOX
    # -----------------------------------------------------------------
    def _collect_active_note_dict_for_send(self) -> Optional[Dict[str, Any]]:
        pane = self._active_nk_pane()
        if pane is None:
            return None
        tab = pane.active_tab()
        if tab is None or getattr(tab, "workspace_type", "") in ("board", "channel"):
            return None
        if getattr(pane, "editor_body", None) is None:
            return None
        title = pane.editor_title.text().strip() or tab.title or "Nota senza titolo"
        md = pane.editor_body.get_markdown_text()
        if not md.strip() and not title:
            return None
        return {
            "id": tab.note_id,
            "title": title,
            "content_markdown": md,
            "subject": pane.editor_subject.text().strip() or tab.subject or "Generale",
            "topic": pane.editor_topic.text().strip() or tab.topic or "Generale",
            "note_type": pane.editor_type.currentText().strip() or tab.note_type or "appunto",
            "profile": pane.editor_profile.currentText().strip() or tab.profile or self._nk_author_name(),
        }

    def _on_nk_send_to_friend(self):
        note_dict = self._collect_active_note_dict_for_send()
        if not note_dict:
            QMessageBox.information(self, "Invia Nota", "Apri o scrivi una nota prima di inviarla ad un amico.")
            return
        dlg = SendNoteDialog(
            note_dict,
            palette=self._active_palette(),
            is_dark=self._active_is_dark(),
            on_sent_toast=lambda msg: self.show_toast(msg, title="Condivisione Note", level="success"),
            parent=self,
        )
        dlg.openAccountRequested.connect(lambda: self._on_nav_clicked(9))
        dlg.exec()

    def _on_social_note_imported(self, note_id: int):
        self._refresh_notes()
        if hasattr(self, "nk_tree"):
            self._refresh_notekeeper()
        self._on_nav_clicked(1)
        if note_id > 0:
            self._load_note_into_nk_editor(note_id, pane=self._active_nk_pane(), in_new_tab=True)
        self.show_toast(
            "Nota salvata e aperta nel tuo Quaderno con formattazione e media completi!",
            title="Inbox Note",
            level="success",
        )

    def _update_social_badge(self, count: int):
        if hasattr(self, "nk_group_rail") and hasattr(self.nk_group_rail, "set_social_badge"):
            self.nk_group_rail.set_social_badge(count)

    def _poll_social_notifications(self):
        if not social_client.is_authenticated():
            self._update_social_badge(0)
            return
        if getattr(self, "_social_poll_running", False):
            return
        self._social_poll_running = True

        def _bg():
            res = {"unread_notes": 0, "pending_requests": 0, "total": 0, "latest_note": None}
            try:
                res = social_client.poll_notifications()
            except Exception:
                pass
            self._socialPollDoneSignal.emit(res)

        threading.Thread(target=_bg, daemon=True, name="FlowLocal-SocialPoll").start()

    def _on_social_poll_done(self, res: Dict[str, Any]):
        self._social_poll_running = False
        total = int(res.get("total") or 0)
        self._update_social_badge(total)
        latest = res.get("latest_note")
        if latest and latest.get("id"):
            lid = str(latest["id"])
            if getattr(self, "_last_social_unread_id", None) != lid:
                self._last_social_unread_id = lid
                self.show_toast(
                    f"Nuova nota ricevuta: {latest.get('note_title') or 'Nota condivisa'}",
                    title="Inbox FlowLocal",
                    level="info",
                    action_label="Apri Inbox",
                    on_action=lambda: self._on_nav_clicked(9),
                )

    def _on_nk_split_specific_tab(self, source_pane: EditorPane, tab_idx: int):
        if tab_idx < 0 or tab_idx >= len(source_pane.tabs):
            return
        tab = source_pane.tabs[tab_idx]
        target_pane = self._other_nk_pane(source_pane)
        if self.nk_pane_right.isHidden():
            self.nk_pane_right.show()
            w = max(self.nk_panes_splitter.width(), 840)
            self.nk_panes_splitter.setSizes([w // 2, w // 2])
        if tab.workspace_type == "local" and tab.note_id:
            self._load_note_into_nk_editor(tab.note_id, pane=target_pane, in_new_tab=True)
        elif tab.workspace_type == "group" and tab.group_rec and tab.group_note_item:
            self._open_group_note_in_pane(target_pane, tab.group_rec, tab.group_note_item, in_new_tab=True)
        elif tab.workspace_type == "board" and tab.group_id:
            self._open_group_board_in_pane(target_pane, tab.group_id, in_new_tab=True)
        elif tab.workspace_type == "channel" and tab.group_id and tab.channel_meta:
            self._open_group_channel_in_pane(target_pane, tab.group_id, tab.channel_meta, in_new_tab=True)
        else:
            target_pane.open_new_empty_tab(profile=self._nk_author_name())
        self._nk_active_pane = None
        self._on_nk_pane_activated(target_pane)
        self._sync_toolbar_from_active_pane()

    def _on_nk_tab_dropped_from_pane(self, source_pane_id: str, tab_idx: int, target_pane: EditorPane, drop_pos: QPoint):
        source_pane = self.nk_pane_left if source_pane_id == "left" else self.nk_pane_right
        if tab_idx < 0 or tab_idx >= len(source_pane.tabs):
            return
        # Se rilasciato sulla metà destra del pannello singolo, attiva Split View e sposta a destra
        if source_pane is target_pane and self.nk_pane_right.isHidden() and drop_pos.x() > max(200, int(target_pane.width() * 0.55)):
            self.nk_pane_right.show()
            w = max(self.nk_panes_splitter.width(), 840)
            self.nk_panes_splitter.setSizes([w // 2, w // 2])
            target_pane = self.nk_pane_right
        if source_pane is target_pane:
            return
        tab = source_pane.take_tab(tab_idx)
        if tab is None:
            return
        target_pane.open_tab(tab, in_new_tab=True)
        self._nk_active_pane = None
        self._on_nk_pane_activated(target_pane)
        self._sync_toolbar_from_active_pane()

    def _on_nk_node_dropped_from_tree(self, data: object, target_pane: EditorPane):
        if not data:
            return
        self._on_nk_pane_activated(target_pane)
        self._open_nk_tree_node(data, in_new_tab=True)

    def _on_nk_send_selection_to_other_pane(self):
        pane = self._active_nk_pane()
        cur = pane.editor_body.textCursor()
        if cur.hasSelection() and cur.selectedText().strip():
            sel = (
                pane.editor_body._selection_to_markdown(cur)
                if hasattr(pane.editor_body, "_selection_to_markdown")
                else cur.selectedText().replace("\u2029", "\n")
            )
            self._on_nk_send_text_to_other_pane(sel)
        else:
            QMessageBox.information(self, "Split View", "Seleziona prima del testo o una formula da inviare al pannello affiancato.")

    def _on_nk_send_text_to_other_pane(self, text: str):
        clean = (text or "").strip()
        if not clean:
            return
        cur_pane = self._active_nk_pane()
        if self.nk_pane_right.isHidden():
            self._on_nk_toggle_split_view()
        target = self._other_nk_pane(cur_pane)
        if target.stack.currentIndex() != 0 or not target.tabs:
            target.open_new_empty_tab(profile=self._nk_author_name())
        tab = target.active_tab()
        if tab and tab.workspace_type == "group" and not tab.is_locked_by_me:
            QMessageBox.information(self, "Sola lettura", "Il pannello affiancato è in sola lettura. Acquisisci il lock o apri una nota del tuo Quaderno.")
            return
        cur_md = target.editor_body.get_markdown_text().rstrip()
        new_md = f"{cur_md}\n\n{clean}\n" if cur_md else f"{clean}\n"
        target.editor_body.set_markdown_text(new_md)
        target._on_editor_modified()
        target.set_autosave_badge(True, "✓ Selezione ricevuta dal pannello affiancato")

    def _on_nk_shortcut_new_tab(self):
        pane = self._active_nk_pane()
        pane.open_new_empty_tab(
            subject="",
            topic="",
            profile=self._nk_author_name(),
        )

    def _on_nk_shortcut_close_tab(self):
        pane = self._active_nk_pane()
        if pane.current_tab_index >= 0:
            pane.close_tab(pane.current_tab_index)

    def _on_nk_acquire_group_lock(self, pane: EditorPane):
        tab = pane.active_tab()
        if not tab or tab.workspace_type != "group" or not tab.group_rec:
            return
        fn = (tab.group_note_item or {}).get("filename") or f"{tab.title}.md"
        try:
            ok, msg, lock_data = flow_groups.acquire_lock(
                tab.group_rec,
                subject=tab.subject,
                filename=fn,
                author=self._nk_author_name(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "Acquisizione Lock", str(exc))
            return
        if not ok:
            QMessageBox.warning(self, "Nota Bloccata", msg)
            return
        tab.is_locked_by_me = True
        tab.lock_info = lock_data
        if tab.group_note_item is not None:
            tab.group_note_item["locked_by_me"] = True
            tab.group_note_item["locked_by_other"] = False
            tab.group_note_item["lock_author"] = self._nk_author_name()
            tab.group_note_item["lock_info"] = lock_data
        pane._render_tab(tab)
        self._refresh_notekeeper()

    def _on_nk_publish_group_note(self, pane: EditorPane):
        tab = pane.active_tab()
        if not tab or tab.workspace_type != "group" or not tab.group_rec:
            return
        pane._capture_current_tab_state()
        try:
            res = flow_groups.publish_note(
                tab.group_rec,
                subject=tab.subject,
                title=tab.title,
                markdown_content=tab.content_markdown,
                author=self._nk_author_name(),
                release_lock=True,
            )
            tab.is_dirty = False
            tab.is_locked_by_me = False
            tab.lock_info = None
            for k in ("created_by_name", "created_by_email", "created_by_avatar", "last_edited_by_name", "last_edited_by_email", "last_edited_at_utc"):
                if res.get(k):
                    setattr(tab, k, res[k])
            if tab.group_note_item is not None:
                tab.group_note_item["locked_by_me"] = False
                tab.group_note_item["locked_by_other"] = False
                tab.group_note_item["lock_info"] = None
                for k in ("created_by_name", "created_by_email", "created_by_avatar", "last_edited_by_name", "last_edited_by_email", "last_edited_at_utc"):
                    if res.get(k):
                        tab.group_note_item[k] = res[k]
            pane.tab_bar_widget.update_tab_title(pane.current_tab_index, tab)
            pane._render_tab(tab)
            pane.set_autosave_badge(True, f"✓ Pubblicato in {res['subject']} (.history/ aggiornato)")
            self._refresh_notekeeper()
        except Exception as exc:
            QMessageBox.warning(self, "Errore Pubblicazione", str(exc))

    def _on_nk_copy_group_to_local(self, pane: EditorPane):
        tab = pane.active_tab()
        if not tab or tab.workspace_type != "group":
            return
        pane._capture_current_tab_state()
        try:
            nid = db.add_study_note(
                title=tab.title or "Nota Gruppo",
                content_markdown=tab.content_markdown or "",
                note_type="appunto",
                profile=self._nk_author_name(),
                subject=tab.subject or "Generale",
                topic="FlowGroup",
            )
            pane.set_autosave_badge(True, f"✓ Copiata nel Quaderno Locale (ID {nid})")
            if self._nk_active_workspace_group_id is None:
                self._refresh_notekeeper()
        except Exception as exc:
            QMessageBox.warning(self, "Copia nel Quaderno", str(exc))

    def _publish_local_tab_to_group(self, pane: EditorPane, g: Dict[str, Any]):
        tab = pane.active_tab()
        if not tab or tab.workspace_type != "local":
            return
        pane._capture_current_tab_state()
        gid = int(g["id"])
        gname = g.get("group_name") or "Gruppo"
        subj = tab.subject or "Generale"
        title = tab.title or "Appunto"
        md = tab.content_markdown or ""
        author = self._nk_author_name()
        pane.set_autosave_badge(False, f"Pubblicazione in {gname}...")

        def _after_pub(res):
            self._nk_group_board_cache.pop(gid, None)
            pane.set_autosave_badge(True, f"✓ Pubblicata in {gname} ({res['subject']})")
            if hasattr(self, "show_toast"):
                self.show_toast(f"Nota '{title}' pubblicata nel gruppo {gname}.", level="success")
            fresh_g = self._get_flow_group_by_id(gid)
            if fresh_g is not None and (self._nk_active_workspace_group_id == gid or any(
                p is not None and p.active_tab() and p.active_tab().workspace_type == "board" and p.active_tab().group_id == gid
                for p in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None))
            )):
                self._request_group_board_async(fresh_g, open_board_pane=None, in_new_tab=False, force=True)

        def _on_err(err):
            pane.set_autosave_badge(True)
            QMessageBox.warning(self, "Errore Pubblicazione", err)

        self._run_group_mutation(
            "publish_local",
            gid,
            lambda mgr, grp=dict(g), s=subj, t=title, c=md, a=author: mgr.publish_note(
                grp, subject=s, title=t, markdown_content=c, author=a, release_lock=True
            ),
            on_success=_after_pub,
            on_error=_on_err,
        )

    def _on_nk_publish_local_to_specific_group(self, pane: EditorPane, group_id: int):
        g = self._get_flow_group_by_id(int(group_id))
        if g:
            self._publish_local_tab_to_group(pane, g)

    def _on_nk_publish_local_to_group(self, pane: EditorPane):
        tab = pane.active_tab()
        if not tab or tab.workspace_type != "local":
            return
        pane._capture_current_tab_state()
        groups = db.get_flow_groups()
        if not groups:
            ans = QMessageBox.question(
                self,
                "Nessun Gruppo Collegato",
                "Non hai ancora collegato nessun FlowGroup. Vuoi crearne o collegarne uno ora?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._on_nk_join_or_create_group()
            return
        menu = QMenu(self)
        for g in groups:
            is_loc = bool((g.get("local_fallback_path") or "").strip())
            prefix = "[Locale]" if is_loc else "[Drive]"
            act = menu.addAction(
                get_icon("folder" if is_loc else "cloud", theme_key=self._current_theme, size=14),
                f"{prefix} {g.get('group_name')}",
            )
            act.setData(g)
        anchor = pane.breadcrumb.status_switch_btn if pane.breadcrumb.status_switch_btn.isVisible() else pane.breadcrumb.btn_publish_local
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))
        if not chosen:
            return
        self._publish_local_tab_to_group(pane, chosen.data())

    def _apply_group_note_status_optimistic(
        self,
        group_id: int,
        rel_path: str,
        new_status: str,
        by_name: str = "",
    ):
        gid = int(group_id)
        cached = self._nk_group_board_cache.get(gid)
        if cached is not None:
            for n in cached.get("notes") or []:
                if (n.get("rel_path") or "") == rel_path:
                    n["status"] = new_status
                    n["maintenance_by_name"] = by_name if new_status == NOTE_STATUS_MAINTENANCE else ""
            if self._nk_active_workspace_group_id == gid:
                fresh_g = self._get_flow_group_by_id(gid)
                sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
                if fresh_g is not None:
                    self._refresh_group_tree(fresh_g, self._active_palette(), sq, board_data=cached, auto_fetch=False)

        for p_item in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if p_item is None:
                continue
            for t in p_item.tabs:
                if t.workspace_type == "group" and t.group_id and int(t.group_id) == gid and t.rel_path == rel_path:
                    t.note_status = new_status
                    t.maintenance_by = by_name if new_status == NOTE_STATUS_MAINTENANCE else ""
                    if t.group_note_item is not None:
                        t.group_note_item["status"] = new_status
                        t.group_note_item["maintenance_by_name"] = t.maintenance_by
            cur_t = p_item.active_tab()
            if cur_t and cur_t.workspace_type == "group" and cur_t.group_id and int(cur_t.group_id) == gid and cur_t.rel_path == rel_path:
                p_item._render_tab(cur_t)
            elif cur_t and cur_t.workspace_type == "board" and cur_t.group_id and int(cur_t.group_id) == gid and cached is not None:
                p_item.board_widget.populate(cached)

    def _on_nk_note_status_change(self, pane: EditorPane, target_status: str):
        tab = pane.active_tab()
        if not tab or tab.workspace_type != "group" or not tab.group_id or not tab.group_rec:
            return
        gid = int(tab.group_id)
        g = self._get_flow_group_by_id(gid) or dict(tab.group_rec)
        author = self._nk_author_name()

        if target_status == "make_private":
            if not tab.can_delete_in_group:
                QMessageBox.warning(self, "FlowGroups", "Non hai il permesso di rimuovere questa nota dal gruppo.")
                return
            ans = QMessageBox.question(
                self,
                "Rendi Nota Privata",
                f"Spostare '{tab.title}' nel tuo Quaderno Locale (privato) ed eliminarla dal gruppo?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            pane._capture_current_tab_state()
            nid = db.add_study_note(
                title=tab.title or "Nota Privata",
                content_markdown=tab.content_markdown or "",
                note_type=tab.note_type or "appunto",
                profile=author,
                subject=tab.subject or "Generale",
                topic=tab.topic or "Generale",
            )
            rel_path = tab.rel_path
            item = dict(tab.group_note_item or {"subject": tab.subject, "filename": f"{tab.title}.md", "rel_path": rel_path})
            self._remove_group_note_optimistic(gid, rel_path)
            self._load_note_into_nk_editor(nid, pane=pane, in_new_tab=False)
            self._run_group_mutation(
                "make_private_delete",
                gid,
                lambda mgr, grp=dict(g), s=item.get("subject") or tab.subject, fn=item.get("filename") or f"{tab.title}.md", a=author: mgr.delete_group_note(grp, s, fn, author=a),
                on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Rendi Privata"),
            )
            return

        if target_status not in (NOTE_STATUS_PUBLISHED, NOTE_STATUS_MAINTENANCE):
            return
        if not tab.can_set_maintenance:
            QMessageBox.warning(self, "FlowGroups", "Non hai il permesso di cambiare lo stato di manutenzione in questo gruppo.")
            return

        rel_path = tab.rel_path
        self._apply_group_note_status_optimistic(gid, rel_path, target_status, by_name=author)
        self._run_group_mutation(
            "set_note_status",
            gid,
            lambda mgr, grp=dict(g), rp=rel_path, st=target_status, a=author: mgr.set_note_status(grp, rp, st, author=a),
            on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Stato Nota"),
        )

    def _on_nk_toggle_group_note_maintenance(self, group_id: int, note_item: dict):
        gid = int(group_id)
        g = self._get_flow_group_by_id(gid)
        if not g:
            return
        cached = self._nk_group_board_cache.get(gid)
        can_maint = bool(cached.get("can_set_maintenance", True)) if cached is not None else flow_groups.can_set_maintenance(g, author=self._nk_author_name())
        if not can_maint:
            QMessageBox.warning(self, "FlowGroups", "Non hai il permesso di modificare lo stato di manutenzione in questo gruppo.")
            return
        cur_st = (note_item.get("status") or NOTE_STATUS_PUBLISHED).strip().lower()
        next_st = NOTE_STATUS_PUBLISHED if cur_st == NOTE_STATUS_MAINTENANCE else NOTE_STATUS_MAINTENANCE
        rel_path = note_item.get("rel_path") or f"{note_item.get('subject') or 'Generale'}/{note_item.get('filename') or ''}"
        author = self._nk_author_name()
        self._apply_group_note_status_optimistic(gid, rel_path, next_st, by_name=author)
        self._run_group_mutation(
            "toggle_maintenance",
            gid,
            lambda mgr, grp=dict(g), rp=rel_path, st=next_st, a=author: mgr.set_note_status(grp, rp, st, author=a),
            on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Manutenzione"),
        )

    def _remove_group_note_optimistic(self, group_id: int, rel_path: str):
        gid = int(group_id)
        cached = self._nk_group_board_cache.get(gid)
        if cached is not None:
            cached["notes"] = [n for n in (cached.get("notes") or []) if (n.get("rel_path") or "") != rel_path]
            cached["active_locks"] = [n for n in (cached.get("active_locks") or []) if (n.get("rel_path") or "") != rel_path]
            if self._nk_active_workspace_group_id == gid:
                fresh_g = self._get_flow_group_by_id(gid)
                sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
                if fresh_g is not None:
                    self._refresh_group_tree(fresh_g, self._active_palette(), sq, board_data=cached, auto_fetch=False)
        for p_item in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if p_item is None:
                continue
            p_item.close_tabs_for_group_note(gid, rel_path)
            cur_t = p_item.active_tab()
            if cur_t and cur_t.workspace_type == "board" and cur_t.group_id and int(cur_t.group_id) == gid and cached is not None:
                p_item.board_widget.populate(cached)

    def _on_nk_delete_note_from_switch(self, pane: EditorPane):
        tab = pane.active_tab()
        if not tab:
            return
        if tab.workspace_type == "local":
            if tab.note_id is not None:
                self._on_nk_trash_note(int(tab.note_id))
            else:
                pane.close_tab(pane.current_tab_index)
            return
        if tab.workspace_type == "group" and tab.group_id:
            item = dict(
                tab.group_note_item
                or {
                    "subject": tab.subject,
                    "filename": f"{tab.title}.md",
                    "rel_path": tab.rel_path,
                    "title": tab.title,
                    "can_delete": tab.can_delete_in_group,
                }
            )
            self._on_nk_delete_group_note(int(tab.group_id), item)

    def _on_nk_delete_group_note(self, group_id: int, note_item: dict):
        gid = int(group_id)
        g = self._get_flow_group_by_id(gid)
        if not g:
            return
        author = self._nk_author_name()
        cached = self._nk_group_board_cache.get(gid)
        can_del = bool(note_item.get("can_delete")) if "can_delete" in note_item else bool(
            (cached and cached.get("is_admin")) or flow_groups.can_delete_note(g, note_meta=note_item, author=author)
        )
        if not can_del:
            QMessageBox.warning(
                self,
                "Permesso negato",
                "Non hai il permesso di eliminare questa nota dal gruppo (verifica i permessi impostati dall'Amministratore).",
            )
            return

        title = note_item.get("title") or "Nota Gruppo"
        ans = QMessageBox.question(
            self,
            "Elimina Nota dal Gruppo",
            f"Eliminare definitivamente '{title}' dal gruppo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        subj = note_item.get("subject") or "Generale"
        fn = note_item.get("filename") or f"{title}.md"
        rel_path = note_item.get("rel_path") or f"{subj}/{fn}"
        self._remove_group_note_optimistic(gid, rel_path)
        self._run_group_mutation(
            "delete_group_note",
            gid,
            lambda mgr, grp=dict(g), s=subj, f=fn, a=author: mgr.delete_group_note(grp, s, f, author=a),
            on_success=lambda _res, t=title: self.show_toast(f"Nota '{t}' eliminata dal gruppo.", level="info") if hasattr(self, "show_toast") else None,
            on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Eliminazione"),
        )

    def _on_nk_search_changed(self):
        self._refresh_notekeeper()

    def _toggle_nk_card_view(self, force_state: Optional[bool] = None):
        if not hasattr(self, "nk_col2"):
            return
        show = (not self.nk_col2.isVisible()) if force_state is None else bool(force_state)
        self.nk_col2.setVisible(show)
        if hasattr(self, "nk_card_view_btn"):
            self.nk_card_view_btn.setChecked(show)
        if show:
            total = max(sum(self.nk_splitter.sizes()), 1020)
            sb_w = getattr(self, "_nk_sidebar_width", 260)
            c1_w = sb_w if self.nk_col1.isVisible() else 0
            self.nk_splitter.setSizes([c1_w, 280, max(420, total - c1_w - 280)])
        self._sync_nk_panel_toggles()

    def _load_nk_sidebar_width(self) -> int:
        try:
            raw = QSettings("FlowLocal", "Hub").value("nk_sidebar_width", 260)
            w = int(raw)
        except Exception:
            w = 260
        return max(160, min(520, w))

    def _save_nk_sidebar_width(self, width: int):
        w = max(160, min(520, int(width)))
        self._nk_sidebar_width = w
        try:
            QSettings("FlowLocal", "Hub").setValue("nk_sidebar_width", w)
        except Exception:
            pass

    def _on_nk_splitter_moved(self, _pos: int = 0, _idx: int = 0):
        self._sync_nk_panel_toggles()
        if not hasattr(self, "nk_splitter") or not hasattr(self, "nk_col1"):
            return
        sizes = self.nk_splitter.sizes()
        if self.nk_col1.isVisible() and sizes and sizes[0] >= 120:
            self._save_nk_sidebar_width(sizes[0])

    @staticmethod
    def _nk_tree_node_key(data: Any) -> Optional[str]:
        if not isinstance(data, (tuple, list)) or not data:
            return None
        kind = data[0]
        if kind in ("favorites", "recent", "trash_root"):
            return str(kind)
        if kind == "folder" and len(data) >= 2 and data[1] is not None:
            return f"folder:{int(data[1])}"
        return None

    def _load_nk_tree_expanded_state(self) -> Dict[str, bool]:
        try:
            raw = QSettings("FlowLocal", "Hub").value("nk_tree_expanded_state", "{}")
            parsed = json.loads(str(raw or "{}"))
            if isinstance(parsed, dict):
                return {str(k): bool(v) for k, v in parsed.items()}
        except Exception:
            pass
        return {}

    def _save_nk_tree_expanded_state(self):
        try:
            state = getattr(self, "_nk_tree_expanded_state", {}) or {}
            QSettings("FlowLocal", "Hub").setValue("nk_tree_expanded_state", json.dumps(state))
        except Exception:
            pass

    def _capture_nk_tree_expanded_state(self):
        if not hasattr(self, "nk_tree") or getattr(self, "_nk_active_workspace_group_id", None) is not None:
            return
        sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
        if sq:
            return
        state = getattr(self, "_nk_tree_expanded_state", None)
        if not isinstance(state, dict):
            state = {}
            self._nk_tree_expanded_state = state

        def _walk(it: QTreeWidgetItem):
            key = self._nk_tree_node_key(it.data(0, Qt.ItemDataRole.UserRole))
            if key is not None:
                state[key] = bool(it.isExpanded())
            for ci in range(it.childCount()):
                ch = it.child(ci)
                if ch is not None:
                    _walk(ch)

        for ti in range(self.nk_tree.topLevelItemCount()):
            top = self.nk_tree.topLevelItem(ti)
            if top is not None:
                _walk(top)

    def _on_nk_tree_item_expanded_changed(self, item: QTreeWidgetItem, expanded: bool):
        if item is None or getattr(self, "_nk_active_workspace_group_id", None) is not None:
            return
        sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
        if sq:
            return
        key = self._nk_tree_node_key(item.data(0, Qt.ItemDataRole.UserRole))
        if key is None:
            return
        if not isinstance(getattr(self, "_nk_tree_expanded_state", None), dict):
            self._nk_tree_expanded_state = {}
        self._nk_tree_expanded_state[key] = bool(expanded)
        self._save_nk_tree_expanded_state()

    def _should_expand_nk_node(self, key: str, default: bool, has_search: bool) -> bool:
        if has_search:
            return True
        state = getattr(self, "_nk_tree_expanded_state", None) or {}
        if key in state:
            return bool(state[key])
        return bool(default)

    def _is_nk_col_collapsed(self, col_idx: int) -> bool:
        col = self.nk_col1 if col_idx == 0 else self.nk_col2
        if not col.isVisible():
            return True
        sizes = self.nk_splitter.sizes()
        return col_idx < len(sizes) and sizes[col_idx] == 0

    def _sync_nk_panel_toggles(self):
        if not hasattr(self, "nk_splitter"):
            return
        col1_closed = self._is_nk_col_collapsed(0)
        col2_closed = self._is_nk_col_collapsed(1)
        self.nk_show_col1_in_col2_btn.setVisible(col1_closed and not col2_closed)
        self.nk_show_col1_btn.setVisible(col1_closed and col2_closed)
        self.nk_show_col2_btn.setVisible(False)
        if col1_closed and col2_closed:
            self.nk_focus_mode_btn.setToolTip("Ripristina Sidebar FlowNotes")
        else:
            self.nk_focus_mode_btn.setToolTip("Modalità Focus (nascondi sidebar)")

    def _hide_nk_col(self, col_idx: int):
        col = self.nk_col1 if col_idx == 0 else self.nk_col2
        col.hide()
        self._sync_nk_panel_toggles()

    def _show_nk_col(self, col_idx: int):
        col = self.nk_col1 if col_idx == 0 else self.nk_col2
        if col_idx == 0 and hasattr(self, "nk_group_rail"):
            self.nk_group_rail.show()
        target_w = getattr(self, "_nk_sidebar_width", 260) if col_idx == 0 else 280
        col.show()
        sizes = self.nk_splitter.sizes()
        if len(sizes) == 3:
            total = sum(sizes)
            if sizes[col_idx] < 100:
                sizes[col_idx] = target_w
                other_idx = 1 if col_idx == 0 else 0
                other_w = sizes[other_idx] if self.nk_col1.isVisible() and self.nk_col2.isVisible() else 0
                sizes[2] = max(420, total - target_w - other_w)
                self.nk_splitter.setSizes(sizes)
        self._sync_nk_panel_toggles()

    def _toggle_nk_focus_mode(self):
        if self._is_nk_col_collapsed(0):
            if hasattr(self, "nk_group_rail"):
                self.nk_group_rail.show()
            self.nk_col1.show()
            total = max(sum(self.nk_splitter.sizes()), 1020)
            sb_w = getattr(self, "_nk_sidebar_width", 260)
            c2_w = 280 if self.nk_col2.isVisible() else 0
            self.nk_splitter.setSizes([sb_w, c2_w, max(420, total - sb_w - c2_w)])
            if hasattr(self, "nk_ribbon"):
                prev_coll = getattr(self, "_nk_ribbon_collapsed_before_focus", None)
                if prev_coll is not None:
                    self.nk_ribbon.set_collapsed(bool(prev_coll))
                self._nk_ribbon_collapsed_before_focus = None
        else:
            # Rail globale resta visibile per permettere di cambiare mondo, aprire impostazioni/orb
            self.nk_col1.hide()
            self.nk_col2.hide()
            if hasattr(self, "nk_ribbon"):
                self._nk_ribbon_collapsed_before_focus = self.nk_ribbon.is_collapsed()
                self.nk_ribbon.set_collapsed(True)
        self._sync_nk_panel_toggles()
        self._sync_toolbar_from_active_pane()

    def _make_note_leaf_item(self, note: Dict, p: Dict[str, str], max_len: int = 32) -> QTreeWidgetItem:
        clean_t = strip_markdown_syntax((note.get("title") or "Senza titolo").replace("Nota: ", "").strip()) or "Senza titolo"
        is_sbobina = (note.get("note_type") == "sbobina") or bool(note.get("audio_path"))
        tags_str = (note.get("tags") or "")
        is_studied = bool(note.get("is_studied")) or ("Studiata" in tags_str)
        is_favorite = bool(note.get("is_favorite"))
        icon_prefix = "🎙️" if is_sbobina else ("✅" if is_studied else "📄")
        fav_prefix = "★ " if is_favorite else ""
        label = f"{fav_prefix}{icon_prefix} {clean_t[:max_len]}"
        leaf = QTreeWidgetItem([label])
        leaf.setData(0, Qt.ItemDataRole.UserRole, ("note", note["id"]))
        leaf.setData(0, ROLE_NODE_DATA, ("note", note["id"]))
        leaf.setData(0, ROLE_IS_FOLDER, False)
        live_nid = getattr(self, "_live_rec_note_id", None)
        is_rec_live = (live_nid is not None and note.get("id") is not None and int(note["id"]) == int(live_nid))
        if is_rec_live:
            leaf.setIcon(0, _make_color_dot_icon("#EF4444", size=11, ring=True))
            leaf.setToolTip(0, f"● Registrazione live in corso — {clean_t}")
        else:
            leaf.setToolTip(0, f"★ {clean_t}" if is_favorite else clean_t)
        leaf.setForeground(0, QBrush(QColor(p["text"])))
        leaf.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsDragEnabled
        )
        return leaf

    def _refresh_notekeeper(self, auto_fetch: bool = True):
        """Ricarica l'albero gerarchico (Quaderno Locale oppure FlowGroup attivo)."""
        if not hasattr(self, "nk_tree"):
            return
        groups = db.get_flow_groups()
        active_gid = getattr(self, "_nk_active_workspace_group_id", None)
        if active_gid is not None and not any(int(g["id"]) == int(active_gid) for g in groups):
            active_gid = None
            self._nk_active_workspace_group_id = None
        if hasattr(self, "nk_workspace_switcher"):
            self.nk_workspace_switcher.set_state(groups, active_gid)
        if hasattr(self, "nk_group_rail"):
            self.nk_group_rail.set_state(groups, active_gid)
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_groups(groups)
        self._sync_breadcrumb_groups(groups)

        p = self._active_palette()
        if hasattr(self.nk_tree, "set_theme_palette"):
            self.nk_tree.set_theme_palette(p)
        sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""

        if active_gid is not None:
            g = next((x for x in groups if int(x["id"]) == int(active_gid)), None)
            if g is not None:
                if hasattr(self, "nk_new_sub_btn"):
                    self.nk_new_sub_btn.setText("+ Categoria / Canale")
                    self.nk_new_sub_btn.setToolTip("Crea una nuova categoria o canale nel FlowGroup attivo")
                self._refresh_group_tree(g, p, sq, auto_fetch=auto_fetch)
                return

        if hasattr(self, "nk_new_sub_btn"):
            self.nk_new_sub_btn.setText("+ Cartella")
            self.nk_new_sub_btn.setToolTip("Crea una nuova cartella in FlowNotes")

        prof_text = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Tutti i profili"
        prof_filter = None if prof_text == "Tutti i profili" else prof_text

        all_notes = db.get_notes_by_hierarchy(
            profile=prof_filter,
            subject=None,
            topic=None,
            search_query=sq,
        )
        folders = db.get_folders_tree(profile=prof_filter)

        self.nk_tree.blockSignals(True)
        if not sq and self.nk_tree.topLevelItemCount() > 0:
            self._capture_nk_tree_expanded_state()
        self.nk_tree.clear()

        # 1. Voce fissa/collassabile in cima: Tutte le note
        all_item = QTreeWidgetItem(["Tutte le note"])
        all_item.setData(0, Qt.ItemDataRole.UserRole, ("all",))
        all_item.setData(0, ROLE_NODE_DATA, ("all",))
        all_item.setData(0, ROLE_IS_FOLDER, True)
        all_item.setData(0, ROLE_LOCKED_FOLDER, True)
        all_item.setData(0, ROLE_COUNT, len(all_notes))
        all_item.setIcon(0, make_vector_folder_icon(p.get("accent", "#6366F1"), 16))
        f_top = QFont("Segoe UI", 9)
        f_top.setWeight(QFont.Weight.DemiBold)
        all_item.setFont(0, f_top)
        all_item.setForeground(0, QBrush(QColor(p["title"])))
        all_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDropEnabled)
        self.nk_tree.addTopLevelItem(all_item)

        # 1b. Sezione rapida: Preferiti
        fav_notes = [n for n in all_notes if bool(n.get("is_favorite"))]
        fav_item = QTreeWidgetItem(["Preferiti"])
        fav_item.setData(0, Qt.ItemDataRole.UserRole, ("favorites",))
        fav_item.setData(0, ROLE_NODE_DATA, ("favorites",))
        fav_item.setData(0, ROLE_IS_FOLDER, True)
        fav_item.setData(0, ROLE_LOCKED_FOLDER, True)
        fav_item.setData(0, ROLE_COUNT, len(fav_notes))
        fav_item.setIcon(0, get_icon("star_fill" if fav_notes else "star", theme_key=self._current_theme, role="warning", size=15))
        fav_item.setFont(0, f_top)
        fav_item.setForeground(0, QBrush(QColor(p["title"])))
        fav_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDropEnabled)
        for n in fav_notes:
            fav_item.addChild(self._make_note_leaf_item(n, p, max_len=30))
        self.nk_tree.addTopLevelItem(fav_item)
        if fav_notes:
            fav_item.setExpanded(self._should_expand_nk_node("favorites", True, bool(sq)))

        # 1c. Sezione rapida: Tutti i To-Do aperti (aggregati da tutte le note)
        open_todos = db.get_all_note_todos(include_completed=False, profile=prof_filter)
        todos_item = QTreeWidgetItem(["To-Do aperti"])
        todos_item.setData(0, Qt.ItemDataRole.UserRole, ("todos",))
        todos_item.setData(0, ROLE_NODE_DATA, ("todos",))
        todos_item.setData(0, ROLE_IS_FOLDER, True)
        todos_item.setData(0, ROLE_LOCKED_FOLDER, True)
        todos_item.setData(0, ROLE_COUNT, len(open_todos))
        todos_item.setIcon(0, get_icon("check_square", theme_key=self._current_theme, role="success" if open_todos else "subtitle", size=15))
        todos_item.setFont(0, f_top)
        todos_item.setForeground(0, QBrush(QColor(p["title"])))
        todos_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.nk_tree.addTopLevelItem(todos_item)

        # 2. Sezione rapida: Recenti (ultimi appunti modificati)
        recent_slice = all_notes[:8]
        recent_item = QTreeWidgetItem(["Recenti"])
        recent_item.setData(0, Qt.ItemDataRole.UserRole, ("recent",))
        recent_item.setData(0, ROLE_NODE_DATA, ("recent",))
        recent_item.setData(0, ROLE_IS_FOLDER, True)
        recent_item.setData(0, ROLE_LOCKED_FOLDER, True)
        recent_item.setData(0, ROLE_COUNT, len(recent_slice))
        recent_item.setIcon(0, make_vector_folder_icon(p.get("subtitle", "#9CA3AF"), 16))
        recent_item.setFont(0, f_top)
        recent_item.setForeground(0, QBrush(QColor(p["badge_text"])))
        recent_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        for n in recent_slice:
            recent_item.addChild(self._make_note_leaf_item(n, p, max_len=32))
        self.nk_tree.addTopLevelItem(recent_slice and recent_item or recent_item)
        recent_item.setExpanded(self._should_expand_nk_node("recent", True, bool(sq)))

        # 3. Albero gerarchico delle cartelle & sottocartelle
        notes_by_folder: Dict[Optional[int], List[Dict]] = {}
        for n in all_notes:
            fid = n.get("folder_id")
            notes_by_folder.setdefault(fid, []).append(n)

        children_by_parent: Dict[Optional[int], List[Dict]] = {}
        for f in folders:
            children_by_parent.setdefault(f.get("parent_id"), []).append(f)

        def _build_folder_node(f_dict: Dict) -> tuple[QTreeWidgetItem, int]:
            fid = f_dict["id"]
            color_hex = f_dict.get("color") or "#6366F1"
            f_item = QTreeWidgetItem([f_dict["name"]])
            f_item.setData(0, Qt.ItemDataRole.UserRole, ("folder", fid))
            f_item.setData(0, ROLE_NODE_DATA, ("folder", fid))
            f_item.setData(0, ROLE_IS_FOLDER, True)
            f_item.setData(0, ROLE_LOCKED_FOLDER, False)
            f_item.setData(0, ROLE_FOLDER_COLOR, color_hex)
            f_item.setIcon(0, make_vector_folder_icon(color_hex, 16))
            f_font = QFont("Segoe UI", 9)
            f_font.setWeight(QFont.Weight.DemiBold)
            f_item.setFont(0, f_font)
            f_item.setForeground(0, QBrush(QColor(p["title"])))
            f_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled
                | Qt.ItemFlag.ItemIsDropEnabled
            )

            direct_notes = notes_by_folder.get(fid, [])
            total_count = len(direct_notes)

            for sub_f in children_by_parent.get(fid, []):
                sub_item, sub_cnt = _build_folder_node(sub_f)
                total_count += sub_cnt
                if not sq or sub_cnt > 0:
                    f_item.addChild(sub_item)
                    sub_item.setExpanded(self._should_expand_nk_node(f"folder:{sub_f['id']}", True, bool(sq)))

            for n in direct_notes:
                f_item.addChild(self._make_note_leaf_item(n, p, max_len=30))

            f_item.setData(0, ROLE_COUNT, total_count)
            return f_item, total_count

        # Eventuali note fuori cartella (root del Quaderno, visibili prima delle cartelle per trascinarle)
        orphan_notes = notes_by_folder.get(None, [])
        if orphan_notes:
            for n in orphan_notes:
                self.nk_tree.addTopLevelItem(self._make_note_leaf_item(n, p, max_len=32))

        for root_f in children_by_parent.get(None, []):
            r_item, r_cnt = _build_folder_node(root_f)
            if not sq or r_cnt > 0:
                self.nk_tree.addTopLevelItem(r_item)
                r_item.setExpanded(self._should_expand_nk_node(f"folder:{root_f['id']}", True, bool(sq)))

        # 3b. Accesso rapido discreto al Grafo Concettuale (Quaderno Locale)
        graph_item = QTreeWidgetItem(["Grafo Concettuale"])
        graph_item.setData(0, Qt.ItemDataRole.UserRole, ("graph",))
        graph_item.setData(0, ROLE_NODE_DATA, ("graph",))
        graph_item.setData(0, ROLE_IS_FOLDER, True)
        graph_item.setData(0, ROLE_LOCKED_FOLDER, True)
        graph_item.setIcon(0, get_icon("graph", theme_key=self._current_theme, role="subtitle", size=15))
        graph_item.setFont(0, f_top)
        graph_item.setForeground(0, QBrush(QColor(p["subtitle"])))
        graph_item.setToolTip(0, "Apri la mappa dei collegamenti tra le note del Quaderno")
        graph_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.nk_tree.addTopLevelItem(graph_item)

        # 4. Cestino ispezionabile in fondo all'albero
        trashed_notes = db.get_trashed_study_notes(profile=prof_filter, search_query=sq)
        trash_item = QTreeWidgetItem(["Cestino"])
        trash_item.setData(0, Qt.ItemDataRole.UserRole, ("trash_root",))
        trash_item.setData(0, ROLE_NODE_DATA, ("trash_root",))
        trash_item.setData(0, ROLE_IS_FOLDER, True)
        trash_item.setData(0, ROLE_LOCKED_FOLDER, True)
        trash_item.setData(0, ROLE_COUNT, len(trashed_notes))
        trash_item.setIcon(
            0,
            get_icon(
                "trash",
                theme_key=self._current_theme,
                role="danger" if trashed_notes else "subtitle",
                size=15,
            ),
        )
        trash_item.setFont(0, f_top)
        trash_item.setForeground(0, QBrush(QColor(p["title"] if trashed_notes else p["subtitle"])))
        trash_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDropEnabled)
        for tn in trashed_notes:
            clean_t = strip_markdown_syntax((tn.get("title") or "Senza titolo").replace("Nota: ", "").strip()) or "Senza titolo"
            t_leaf = QTreeWidgetItem([f"🗑 {clean_t[:30]}"])
            t_leaf.setData(0, Qt.ItemDataRole.UserRole, ("trashed_note", tn["id"]))
            t_leaf.setData(0, ROLE_NODE_DATA, ("trashed_note", tn["id"]))
            t_leaf.setData(0, ROLE_IS_FOLDER, False)
            t_leaf.setToolTip(0, f"{clean_t} (nel Cestino)")
            t_leaf.setForeground(0, QBrush(QColor(p["subtitle"])))
            t_leaf.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDragEnabled)
            trash_item.addChild(t_leaf)
        self.nk_tree.addTopLevelItem(trash_item)
        trash_item.setExpanded(self._should_expand_nk_node("trash_root", False, bool(sq and trashed_notes)))

        self.nk_tree.blockSignals(False)
        self._refresh_nk_notes_list()

    def _refresh_group_tree(
        self,
        group_rec: Dict[str, Any],
        p: Dict[str, str],
        sq: str = "",
        board_data: Optional[Dict[str, Any]] = None,
        auto_fetch: bool = True,
    ):
        """Popola l'albero della sidebar stile Discord (Categorie collassabili + Canali tipizzati + Smart Accordion)."""
        gid = int(group_rec["id"])
        self.nk_tree.blockSignals(True)
        self.nk_tree.clear()

        data = board_data if board_data is not None else self._nk_group_board_cache.get(gid)
        if data is None:
            loading_item = QTreeWidgetItem(["Caricamento canali del gruppo..."])
            loading_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            loading_item.setForeground(0, QBrush(QColor(p.get("subtitle") or p["text"])))
            self.nk_tree.addTopLevelItem(loading_item)
            self.nk_tree.blockSignals(False)
            if auto_fetch:
                self._request_group_board_async(group_rec, open_board_pane=None, in_new_tab=False)
            return

        categories = list(data.get("categories") or [])
        channels = list(data.get("channels") or [])
        subjects = list(data.get("subjects") or ["Generale"])
        notes = list(data.get("notes") or [])
        g_color = normalize_hex_color(data.get("color") or group_rec.get("color"))

        by_subj: Dict[str, List[Dict[str, Any]]] = {s: [] for s in subjects}
        for n in notes:
            s = n.get("subject") or "Generale"
            if sq and sq.lower() not in (n.get("title") or "").lower() and sq.lower() not in s.lower():
                continue
            by_subj.setdefault(s, []).append(n)

        if not categories:
            # Fallback sicuro nel caso di payload senza categorie
            categories = [{"id": "general", "name": "GENERALE", "is_general": True, "order": 0}]
            channels = [
                {
                    "id": f"subj-{s}",
                    "category_id": "general",
                    "name": s,
                    "kind": CHANNEL_KIND_NOTES,
                    "write_policy": WRITE_POLICY_EVERYONE,
                    "subject_name": s,
                }
                for s in sorted(by_subj.keys())
            ]

        if not sq:
            group_sidebar_state.prune_stale_categories(gid, categories)

        channels_by_cat: Dict[str, List[Dict[str, Any]]] = {c["id"]: [] for c in categories if isinstance(c, dict) and c.get("id")}
        for ch in channels:
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("category_id") or "")
            if cid in channels_by_cat:
                channels_by_cat[cid].append(ch)
            elif categories:
                channels_by_cat[categories[0]["id"]].append(ch)

        f_cat = QFont("Segoe UI", 8)
        f_cat.setWeight(QFont.Weight.Bold)
        f_ch = QFont("Segoe UI", 9)
        f_ch.setWeight(QFont.Weight.Medium)
        sq_low = sq.lower()

        def _make_group_note_leaf(item: Dict[str, Any], subj_label: str) -> QTreeWidgetItem:
            leaf = QTreeWidgetItem([(item.get("title") or "Nota")[:32]])
            leaf.setData(0, Qt.ItemDataRole.UserRole, ("group_note", gid, item))
            leaf.setData(0, ROLE_NODE_DATA, ("group_note", gid, item))
            leaf.setData(0, ROLE_IS_FOLDER, False)
            leaf.setIcon(0, get_icon("file", theme_key=self._current_theme, role="subtitle", size=14))
            leaf.setForeground(0, QBrush(QColor(p["text"])))

            lock_d = item.get("lock_info")
            is_maint = (item.get("status") == NOTE_STATUS_MAINTENANCE)
            if is_maint:
                leaf.setData(0, ROLE_STATUS_ICON, get_icon("warning", theme_key=self._current_theme, role="warning", size=14))
                m_by = item.get("maintenance_by_name") or ""
                leaf.setToolTip(0, f"[In manutenzione{(' · ' + m_by) if m_by else ''}] {item.get('title')} ({subj_label})")
            elif lock_d:
                auth = lock_d.get("author") or item.get("lock_author") or "Studente"
                utc_ts = lock_d.get("locked_at_utc") or ""
                if item.get("locked_by_other"):
                    leaf.setData(0, ROLE_STATUS_ICON, get_icon("lock", theme_key=self._current_theme, role="warning", size=14))
                    leaf.setToolTip(0, f"Bloccato da {auth} ({utc_ts})")
                else:
                    leaf.setData(0, ROLE_STATUS_ICON, get_icon("edit", theme_key=self._current_theme, role="success", size=14))
                    leaf.setToolTip(0, f"In modifica da te ({auth} · {utc_ts})")
            else:
                leaf.setToolTip(0, f"{item.get('title')} ({subj_label})")

            leaf.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            return leaf

        for cat in categories:
            cat_id = str(cat.get("id") or "")
            cat_name = str(cat.get("name") or "SEZIONE")
            is_gen = bool(cat.get("is_general"))
            is_pinned = group_sidebar_state.is_pinned(gid, cat_id)
            cat_channels = channels_by_cat.get(cat_id) or []

            latest_activity_utc = ""
            child_items: List[QTreeWidgetItem] = []

            for ch in cat_channels:
                ch_kind = str(ch.get("kind") or CHANNEL_KIND_POSTS)
                ch_name = str(ch.get("name") or "canale")
                ch_updated = str(ch.get("updated_at_utc") or "")
                if ch_updated > latest_activity_utc:
                    latest_activity_utc = ch_updated

                is_admin_only = (ch.get("write_policy") == WRITE_POLICY_ADMIN_ONLY)
                ch_payload = dict(ch, category_name=cat_name)

                if ch_kind == CHANNEL_KIND_NOTES:
                    subj_name = str(ch.get("subject_name") or ch_name or "Generale")
                    s_notes = list(by_subj.get(subj_name) or [])
                    for sn in s_notes:
                        ts_n = str(sn.get("last_edited_at_utc") or sn.get("modified_at") or "")
                        if ts_n > latest_activity_utc:
                            latest_activity_utc = ts_n
                    ch_match = (not sq_low) or (sq_low in ch_name.lower()) or (sq_low in cat_name.lower())
                    if sq_low and not ch_match and not s_notes:
                        continue
                    f_item = QTreeWidgetItem([ch_name])
                    f_item.setData(0, Qt.ItemDataRole.UserRole, ("group_subject", gid, subj_name, ch_payload))
                    f_item.setData(0, ROLE_NODE_DATA, ("group_subject", gid, subj_name, ch_payload))
                    f_item.setData(0, ROLE_IS_FOLDER, True)
                    f_item.setData(0, ROLE_LOCKED_FOLDER, True)
                    f_item.setData(0, ROLE_COUNT, len(s_notes))
                    f_item.setIcon(0, make_vector_folder_icon(g_color, 15))
                    f_item.setFont(0, f_ch)
                    f_item.setForeground(0, QBrush(QColor(p["title"])))
                    f_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsDropEnabled)
                    for note_obj in s_notes:
                        f_item.addChild(_make_group_note_leaf(note_obj, subj_name))
                    child_items.append(f_item)
                else:
                    if sq_low and sq_low not in ch_name.lower() and sq_low not in cat_name.lower():
                        continue
                    if ch_kind == CHANNEL_KIND_SCHEDULE:
                        icon_key = "calendar"
                    elif ch_kind == CHANNEL_KIND_RESOURCES:
                        icon_key = "bookmark"
                    else:
                        icon_key = "megaphone" if is_admin_only else "hash"

                    ch_item = QTreeWidgetItem([ch_name])
                    ch_item.setData(0, Qt.ItemDataRole.UserRole, ("group_channel", gid, ch_payload))
                    ch_item.setData(0, ROLE_NODE_DATA, ("group_channel", gid, ch_payload))
                    ch_item.setData(0, ROLE_IS_FOLDER, False)
                    ch_item.setIcon(0, get_icon(icon_key, theme_key=self._current_theme, role="subtitle", size=14))
                    ch_item.setFont(0, f_ch)
                    ch_item.setForeground(0, QBrush(QColor(p["text"])))
                    if is_admin_only:
                        ch_item.setData(0, ROLE_STATUS_ICON, get_icon("lock", theme_key=self._current_theme, role="muted", size=12))
                        ch_item.setToolTip(0, f"#{ch_name} (Solo Admin pubblica)")
                    else:
                        ch_item.setToolTip(0, f"#{ch_name}")
                    ch_item.setFlags(
                        Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable
                        | Qt.ItemFlag.ItemIsDragEnabled
                    )
                    child_items.append(ch_item)

            if sq_low and not child_items:
                continue

            cat_payload = dict(cat, is_pinned=is_pinned)
            cat_item = QTreeWidgetItem([cat_name.upper()])
            cat_item.setData(0, Qt.ItemDataRole.UserRole, ("group_category", gid, cat_payload))
            cat_item.setData(0, ROLE_NODE_DATA, ("group_category", gid, cat_payload))
            cat_item.setData(0, ROLE_IS_FOLDER, True)
            cat_item.setData(0, ROLE_LOCKED_FOLDER, True)
            cat_item.setFont(0, f_cat)
            cat_item.setForeground(0, QBrush(QColor(p.get("subtitle") or p["title"])))
            cat_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)

            is_exp = True if sq_low else group_sidebar_state.is_expanded(gid, cat_id, is_gen)
            if is_pinned:
                cat_item.setData(0, ROLE_STATUS_ICON, get_icon("pin_fill", theme_key=self._current_theme, role="accent", size=12))
            elif (not is_exp) and group_sidebar_state.has_unseen_activity(gid, cat_id, latest_activity_utc):
                cat_item.setData(0, ROLE_ACTIVITY_DOT, g_color)

            for ci in child_items:
                cat_item.addChild(ci)

            self.nk_tree.addTopLevelItem(cat_item)
            cat_item.setExpanded(is_exp)
            for ci in child_items:
                if bool(ci.data(0, ROLE_IS_FOLDER)):
                    ci.setExpanded(is_exp)

        self.nk_tree.blockSignals(False)

    def _sync_whis_study_context(self):
        """Sincronizza profilo, materia e argomento correnti con l'agente Whis."""
        if hasattr(self, "whis_agent") and self.whis_agent and hasattr(self.whis_agent, "set_study_context"):
            prof = self.nk_profile_combo.currentText() if hasattr(self, "nk_profile_combo") else "Alessandro"
            self.whis_agent.set_study_context(
                profile="Alessandro" if prof == "Tutti i profili" else prof,
                subject=self._nk_current_filter_subject or "Generale",
                topic=self._nk_current_filter_topic or "Generale"
            )

    def _on_nk_profile_changed(self):
        self._refresh_notekeeper()
        self._sync_whis_study_context()

    def _on_nk_tree_item_changed(self, current, _previous):
        if not current:
            return
        data = current.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        if data[0] in ("note", "group_board", "group_note", "group_channel", "group_category", "group_subject", "todos", "graph"):
            # L'apertura della nota/bacheca/canale/vista To-Do/Grafo avviene su click sinistro rilasciato (nodeLeftClicked),
            # mai su currentItemChanged, così tasto destro e drag & drop non la aprono per errore.
            return
        if data[0] in ("all", "recent"):
            self._nk_filter_favorites_only = False
            self._nk_current_filter_folder_id = None
            self._nk_current_filter_subject = None
            self._nk_current_filter_topic = None
        elif data[0] == "favorites":
            self._nk_filter_favorites_only = True
            self._nk_current_filter_folder_id = None
            self._nk_current_filter_subject = None
            self._nk_current_filter_topic = None
        elif data[0] == "folder":
            self._nk_filter_favorites_only = False
            self._nk_current_filter_folder_id = data[1]
            self._nk_current_filter_subject = None
            self._nk_current_filter_topic = None
        elif data[0] == "filter":
            self._nk_filter_favorites_only = False
            self._nk_current_filter_folder_id = None
            _, subj, topic = data
            if subj == "all":
                self._nk_current_filter_subject = None
                self._nk_current_filter_topic = None
            elif topic == "all":
                self._nk_current_filter_subject = subj
                self._nk_current_filter_topic = None
            else:
                self._nk_current_filter_subject = subj
                self._nk_current_filter_topic = topic
        self._refresh_nk_notes_list()
        self._sync_whis_study_context()

    def _refresh_nk_notes_list(self):
        if not hasattr(self, "nk_notes_list"):
            return
        prof_text = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Tutti i profili"
        prof_filter = None if prof_text == "Tutti i profili" else prof_text
        sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""

        notes = db.get_notes_by_hierarchy(
            profile=prof_filter,
            subject=self._nk_current_filter_subject,
            topic=self._nk_current_filter_topic,
            search_query=sq,
            folder_id=getattr(self, "_nk_current_filter_folder_id", None),
        )
        if getattr(self, "_nk_filter_favorites_only", False):
            notes = [n for n in notes if bool(n.get("is_favorite"))]

        self.nk_notes_list.clear()
        if not notes:
            self.nk_notes_list.show_empty(
                "Nessuna nota nei Preferiti" if getattr(self, "_nk_filter_favorites_only", False) else "Cartella vuota",
                icon_name="star" if getattr(self, "_nk_filter_favorites_only", False) else "notes",
                subtitle="Clicca la stella su una nota per aggiungerla ai Preferiti." if getattr(self, "_nk_filter_favorites_only", False) else "Crea una nuova nota o sbobina una lezione.",
                shortcut_hint="Ctrl+N",
                theme_key=self._current_theme,
            )
            return

        for n in notes:
            card = self._make_nk_note_card(n)
            self.nk_notes_list.add_card(card)

        # Caricamento iniziale intelligente (configurabile da Impostazioni: ultima nota visualizzata / ripristina schede / più recente / vuota)
        if not getattr(self, "_nk_initial_note_loaded", False) and getattr(self, "_nk_selected_note_id", None) is None:
            self._nk_initial_note_loaded = True
            self._restore_initial_note_if_needed(notes)

    def _restore_initial_note_if_needed(self, notes: List[Dict[str, Any]]):
        """Apre all'avvio la nota/sessione configurata dall'utente in Impostazioni."""
        mode = (db.get_setting("startup_note_mode", "restore_tabs") or "restore_tabs").strip().lower()
        if mode == "empty":
            self._active_nk_pane().open_new_empty_tab(
                subject="",
                topic="",
                profile=self._nk_author_name(),
            )
            return

        if mode == "restore_tabs":
            raw_sess = db.get_setting("flownotes_open_session", "") or ""
            if raw_sess:
                try:
                    sess = json.loads(raw_sess)

                    def _valid_ids(raw_list):
                        out = []
                        for i in (raw_list or []):
                            try:
                                nid = int(i)
                            except Exception:
                                continue
                            rec = db.get_study_note_by_id(nid)
                            if rec and not int(rec.get("trashed") or 0):
                                out.append(nid)
                        return out

                    left_ids = _valid_ids(sess.get("left_ids"))
                    right_ids = _valid_ids(sess.get("right_ids"))
                    if left_ids:
                        self._restoring_nk_session = True
                        try:
                            for idx_n, nid in enumerate(left_ids):
                                self._load_note_into_nk_editor(nid, pane=self.nk_pane_left, in_new_tab=(idx_n > 0))
                            l_act = int(sess.get("left_active", 0))
                            if 0 <= l_act < len(self.nk_pane_left.tabs):
                                self.nk_pane_left.switch_to_tab(l_act)
                            if sess.get("split_open") and right_ids:
                                self.nk_pane_right.show()
                                for idx_r, nid in enumerate(right_ids):
                                    self._load_note_into_nk_editor(nid, pane=self.nk_pane_right, in_new_tab=(idx_r > 0))
                                r_act = int(sess.get("right_active", 0))
                                if 0 <= r_act < len(self.nk_pane_right.tabs):
                                    self.nk_pane_right.switch_to_tab(r_act)
                        finally:
                            self._restoring_nk_session = False
                        self._sync_toolbar_from_active_pane()
                        return
                except Exception:
                    self._restoring_nk_session = False

        if mode in ("last_viewed", "restore_tabs"):
            raw_last = (db.get_setting("last_viewed_note_id", "") or "").strip()
            if raw_last.isdigit():
                last_note = db.get_study_note_by_id(int(raw_last))
                if last_note and not int(last_note.get("trashed") or 0):
                    self._load_note_into_nk_editor(int(raw_last))
                    return

        if notes:
            self._load_note_into_nk_editor(notes[0]["id"])

    # -----------------------------------------------------------------
    # Gestione Cartelle Gerarchiche (Samsung Notes Style)
    # -----------------------------------------------------------------
    def _on_nk_create_subfolder(self, parent_id: int):
        name, ok = QInputDialog.getText(self, "Nuova Sottocartella", "Nome sottocartella:")
        if not ok or not name.strip():
            return
        prof = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Alessandro"
        if prof == "Tutti i profili":
            prof = "Alessandro"
        db.create_folder(name=name.strip(), parent_id=parent_id, profile=prof)
        self._refresh_notekeeper()

    def _on_nk_rename_folder(self, folder_id: int):
        folders = {f["id"]: f for f in db.get_folders_tree()}
        cur_name = folders.get(folder_id, {}).get("name", "")
        new_name, ok = QInputDialog.getText(self, "Rinomina Cartella", "Nuovo nome:", text=cur_name)
        if not ok or not new_name.strip():
            return
        db.rename_folder(folder_id, new_name.strip())
        self._refresh_notekeeper()

    def _on_nk_change_folder_color(self, folder_id: int, color_hex: str):
        db.set_folder_color(folder_id, color_hex)
        self._refresh_notekeeper()

    def _on_nk_delete_folder(self, folder_id: int):
        notes_in_folder = db.get_notes_by_hierarchy(folder_id=folder_id)
        if notes_in_folder:
            box = QMessageBox(self)
            box.setWindowTitle("Elimina Cartella")
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText(f"La cartella contiene {len(notes_in_folder)} note (incluse eventuali sottocartelle).")
            box.setInformativeText("Vuoi spostare le note nella cartella Generale prima di eliminare?")
            btn_move = box.addButton("Sposta in Generale", QMessageBox.ButtonRole.AcceptRole)
            btn_del_all = box.addButton("Elimina tutto", QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton("Annulla", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is btn_cancel or clicked is None:
                return
            move_to_gen = (clicked is btn_move)
        else:
            res = QMessageBox.question(
                self,
                "Elimina Cartella",
                "Eliminare questa cartella vuota?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if res != QMessageBox.StandardButton.Yes:
                return
            move_to_gen = True

        if getattr(self, "_nk_current_filter_folder_id", None) == folder_id:
            self._nk_current_filter_folder_id = None
        db.delete_folder(folder_id, move_notes_to_generale=move_to_gen)
        self._refresh_notekeeper()

    def _on_nk_note_moved(self, note_id: int, target_folder_id: int):
        if db.move_note_to_folder(note_id, target_folder_id):
            self._refresh_notekeeper()

    def _on_nk_folder_moved(self, folder_id: int, target_parent_id: object):
        parent_val = int(target_parent_id) if target_parent_id is not None else None
        if db.move_folder(folder_id, parent_val):
            self._refresh_notekeeper()

    def _on_nk_toggle_studied(self, note_id: int):
        db.toggle_note_studied(note_id)
        self._refresh_notekeeper()

    def _on_nk_toggle_favorite(self, note_id: int):
        new_state = db.toggle_note_favorite(int(note_id))
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            for t in pane.tabs:
                if t.workspace_type == "local" and t.note_id == int(note_id):
                    t.is_favorite = new_state
        self._sync_toolbar_from_active_pane()
        self._refresh_notekeeper()

    def _on_nk_toggle_favorite_active(self):
        pane = self._active_nk_pane()
        tab = pane.active_tab()
        if tab is None or tab.workspace_type != "local" or tab.note_id is None:
            return
        self._on_nk_toggle_favorite(int(tab.note_id))

    def _on_nk_add_note_to_favorites(self, note_id: int):
        nid = int(note_id)
        note = db.get_study_note_by_id(nid)
        if not note:
            return
        db.set_note_favorite(nid, True)
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            for t in pane.tabs:
                if t.workspace_type == "local" and t.note_id == nid:
                    t.is_favorite = True
        self._sync_toolbar_from_active_pane()
        self._refresh_notekeeper()
        title_lbl = (note.get("title") or "Nota").strip()
        if hasattr(self, "show_toast"):
            self.show_toast(f"'{title_lbl}' aggiunta ai Preferiti.", title="Preferiti", level="success")

    def _on_nk_restore_note_to_folder(self, note_id: int, target_folder_id: Optional[int]):
        nid = int(note_id)
        note = db.get_study_note_by_id(nid)
        if not note:
            return
        db.restore_study_note(nid)
        if target_folder_id is not None:
            db.move_note_to_folder(nid, int(target_folder_id))
        updated_note = db.get_study_note_by_id(nid) or note
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            for idx, tab in enumerate(pane.tabs):
                if tab.workspace_type == "local" and tab.note_id is not None and int(tab.note_id) == nid:
                    tab.is_trashed = False
                    tab.subject = updated_note.get("subject") or tab.subject
                    pane.tab_bar_widget.update_tab_title(idx, tab)
                    if idx == pane.current_tab_index:
                        pane._render_tab(tab)
        self._refresh_notekeeper()
        self._sync_toolbar_from_active_pane()
        self.save_workspace_session_state()
        title_lbl = (note.get("title") or "Nota").strip()
        if hasattr(self, "show_toast"):
            self.show_toast(f"'{title_lbl}' ripristinata dal Cestino.", title="Nota ripristinata", level="success")

    def _on_nk_move_group_note_subject(self, group_id: int, note_item: dict, target_subject: str):
        gid = int(group_id)
        g = self._get_flow_group_by_id(gid)
        if not g:
            return
        src_subj = note_item.get("subject") or "Generale"
        dst_subj = (target_subject or "Generale").strip()
        if src_subj == dst_subj:
            return
        title = note_item.get("title") or "Nota Gruppo"
        fn = note_item.get("filename") or f"{title}.md"
        old_rel = note_item.get("rel_path") or f"{src_subj}/{fn}"
        new_rel = f"{dst_subj}/{fn}"
        author = self._nk_author_name()

        # Aggiornamento ottimistico su cache, tab aperte, albero e bacheca
        cached = self._nk_group_board_cache.get(gid)
        if cached is not None:
            for n in cached.get("notes") or []:
                if (n.get("rel_path") or "") == old_rel:
                    n["subject"] = dst_subj
                    n["rel_path"] = new_rel
            if self._nk_active_workspace_group_id == gid:
                sq = self.nk_search_input.text().strip() if hasattr(self, "nk_search_input") else ""
                self._refresh_group_tree(g, self._active_palette(), sq, board_data=cached, auto_fetch=False)

        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            for t in pane.tabs:
                if t.workspace_type == "group" and t.group_id and int(t.group_id) == gid and t.rel_path == old_rel:
                    t.subject = dst_subj
                    t.rel_path = new_rel
                    if t.group_note_item is not None:
                        t.group_note_item["subject"] = dst_subj
                        t.group_note_item["rel_path"] = new_rel
            cur_t = pane.active_tab()
            if cur_t and cur_t.workspace_type == "group" and cur_t.group_id and int(cur_t.group_id) == gid:
                pane.breadcrumb.update_from_tab(cur_t)
                pane._render_tab(cur_t)
            elif cur_t and cur_t.workspace_type == "board" and cur_t.group_id and int(cur_t.group_id) == gid and cached is not None:
                pane.board_widget.populate(cached)

        def _after_move(_res):
            if hasattr(self, "show_toast"):
                self.show_toast(f"'{title}' spostata in '{dst_subj}'.", title="FlowGroups", level="success")

        self._run_group_mutation(
            "move_group_subject",
            gid,
            lambda mgr, grp=dict(g), s=src_subj, f=fn, d=dst_subj, a=author: mgr.move_group_note_subject(grp, s, f, d, author=a),
            on_success=_after_move,
            on_error=lambda err, target_gid=gid: self._re_sync_group_after_error(target_gid, err, "FlowGroups — Spostamento"),
        )

    def _on_nk_node_dropped_on_rail(self, target_group_id: Optional[int], payload: dict):
        if not isinstance(payload, dict):
            return
        author = self._nk_author_name()
        src_kind = ""
        title = "Nota"
        subject = "Generale"
        markdown = ""
        src_gid: Optional[int] = None
        src_g: Optional[Dict[str, Any]] = None
        note_item: Dict[str, Any] = {}
        has_inline_content = False

        if payload.get("kind") == "tab":
            info = payload.get("data") or {}
            src_pane = self.nk_pane_left if info.get("source_pane_id") == "left" else self.nk_pane_right
            idx = int(info.get("tab_idx", -1))
            if not (0 <= idx < len(src_pane.tabs)):
                return
            tab = src_pane.tabs[idx]
            if idx == src_pane.current_tab_index:
                src_pane._capture_current_tab_state()
            if tab.workspace_type in ("board", "channel"):
                return
            if tab.workspace_type == "local":
                src_kind = "local"
                title = tab.title or "Appunto"
                subject = tab.subject or "Generale"
                markdown = tab.content_markdown or ""
                has_inline_content = True
            elif tab.workspace_type == "group" and tab.group_id is not None:
                src_kind = "group"
                src_gid = int(tab.group_id)
                src_g = self._get_flow_group_by_id(src_gid) or tab.group_rec
                title = tab.title or "Nota Gruppo"
                subject = tab.subject or "Generale"
                markdown = tab.content_markdown or ""
                note_item = dict(
                    tab.group_note_item
                    or {
                        "subject": subject,
                        "filename": f"{title}.md",
                        "rel_path": tab.rel_path,
                        "title": title,
                        "can_delete": tab.can_delete_in_group,
                    }
                )
                has_inline_content = True
        elif payload.get("kind") == "node":
            data = payload.get("data") or []
            if not data:
                return
            if data[0] == "note":
                note = db.get_study_note_by_id(int(data[1]))
                if not note:
                    return
                src_kind = "local"
                title = note.get("title") or "Appunto"
                subject = note.get("subject") or "Generale"
                markdown = note.get("content_markdown") or ""
                has_inline_content = True
            elif data[0] == "group_note":
                src_gid = int(data[1])
                note_item = dict(data[2]) if len(data) > 2 and isinstance(data[2], dict) else {}
                src_g = self._get_flow_group_by_id(src_gid)
                if not src_g:
                    return
                src_kind = "group"
                title = note_item.get("title") or "Nota Gruppo"
                subject = note_item.get("subject") or "Generale"
                has_inline_content = False

        if not src_kind:
            return

        # Caso 1: Nota Locale -> Gruppo target
        if src_kind == "local":
            if target_group_id is None:
                return
            dst_gid = int(target_group_id)
            dst_g = self._get_flow_group_by_id(dst_gid)
            if not dst_g:
                return
            dst_name = dst_g.get("group_name") or "Gruppo"

            def _after_pub(res):
                self._nk_group_board_cache.pop(dst_gid, None)
                if hasattr(self, "show_toast"):
                    self.show_toast(f"'{title}' pubblicata in {dst_name} ({res['subject']}).", title="FlowGroups", level="success")
                fresh_dst = self._get_flow_group_by_id(dst_gid)
                if fresh_dst is not None and self._nk_active_workspace_group_id == dst_gid:
                    self._request_group_board_async(fresh_dst, open_board_pane=None, in_new_tab=False, force=True)

            self._run_group_mutation(
                "drop_publish_local",
                dst_gid,
                lambda mgr, grp=dict(dst_g), s=subject, t=title, c=markdown, a=author: mgr.publish_note(
                    grp, subject=s, title=t, markdown_content=c, author=a, release_lock=True
                ),
                on_success=_after_pub,
                on_error=lambda err: QMessageBox.warning(self, "Pubblicazione Gruppo", err),
            )
            return

        # Caso 2: Nota Gruppo -> Quaderno Locale
        if src_kind == "group" and target_group_id is None:
            def _save_local(dl_title: str, dl_md: str):
                db.add_study_note(
                    title=dl_title or title,
                    content_markdown=dl_md or "",
                    note_type="appunto",
                    profile=author,
                    subject=subject or "Generale",
                    topic="FlowGroup",
                )
                if self._nk_active_workspace_group_id is None:
                    self._refresh_notekeeper()
                if hasattr(self, "show_toast"):
                    self.show_toast(f"'{dl_title or title}' copiata nel Quaderno Locale.", title="Quaderno Locale", level="success")

            if has_inline_content:
                _save_local(title, markdown)
            elif src_g is not None:
                self._run_group_mutation(
                    "drop_copy_to_local",
                    int(src_gid or 0),
                    lambda mgr, grp=dict(src_g), it=dict(note_item): mgr.download_note(grp, it),
                    on_success=lambda res: _save_local(res[0], res[1]),
                    on_error=lambda err: QMessageBox.warning(self, "Copia nel Quaderno", err),
                )
            return

        # Caso 3: Nota Gruppo A -> Gruppo B
        if src_kind == "group" and target_group_id is not None and src_gid is not None and src_g is not None:
            dst_gid = int(target_group_id)
            if dst_gid == src_gid:
                return
            dst_g = self._get_flow_group_by_id(dst_gid)
            if not dst_g:
                return
            dst_name = dst_g.get("group_name") or "Gruppo"
            src_name = src_g.get("group_name") or "Gruppo"
            cached_src = self._nk_group_board_cache.get(src_gid)
            can_del = bool(note_item.get("can_delete")) if "can_delete" in note_item else bool(
                (cached_src and cached_src.get("is_admin")) or flow_groups.can_delete_note(src_g, note_meta=note_item, author=author)
            )
            do_move = False
            if can_del:
                ans = QMessageBox.question(
                    self,
                    "Sposta o Copia Nota tra Gruppi",
                    f"Vuoi spostare '{title}' da '{src_name}' a '{dst_name}'?\n\n"
                    "Sì = Sposta (rimuove dal gruppo originale)\nNo = Copia soltanto",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.No,
                )
                if ans == QMessageBox.StandardButton.Cancel:
                    return
                do_move = (ans == QMessageBox.StandardButton.Yes)

            fn = note_item.get("filename") or f"{title}.md"
            rel_path = note_item.get("rel_path") or f"{subject}/{fn}"
            if do_move:
                self._remove_group_note_optimistic(src_gid, rel_path)

            def _transfer(mgr):
                dl_title = title
                dl_md = markdown
                if not has_inline_content:
                    dl_title, dl_md = mgr.download_note(dict(src_g), dict(note_item))
                pub_res = mgr.publish_note(
                    dict(dst_g),
                    subject=subject,
                    title=dl_title or title,
                    markdown_content=dl_md,
                    author=author,
                    release_lock=True,
                )
                if do_move:
                    mgr.delete_group_note(dict(src_g), subject, fn, author=author)
                return pub_res

            def _after_transfer(_res):
                self._nk_group_board_cache.pop(dst_gid, None)
                if self._nk_active_workspace_group_id == dst_gid:
                    fresh_dst = self._get_flow_group_by_id(dst_gid)
                    if fresh_dst is not None:
                        self._request_group_board_async(fresh_dst, open_board_pane=None, in_new_tab=False, force=True)
                verb = "spostata" if do_move else "copiata"
                if hasattr(self, "show_toast"):
                    self.show_toast(f"'{title}' {verb} in {dst_name}.", title="FlowGroups", level="success")

            self._run_group_mutation(
                "drop_transfer_group",
                dst_gid,
                _transfer,
                on_success=_after_transfer,
                on_error=lambda err, s_gid=src_gid: self._re_sync_group_after_error(s_gid, err, "Trasferimento Gruppo"),
            )

    def _on_nk_trash_note(self, note_id: int):
        nid = int(note_id)
        note = db.get_study_note_by_id(nid)
        if not note:
            return
        db.trash_study_note(nid)
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is not None:
                pane.close_tabs_for_note_id(nid)
        if getattr(self, "_nk_selected_note_id", None) == nid:
            self._nk_selected_note_id = None
        self._refresh_notekeeper()
        self.save_workspace_session_state()
        title_lbl = (note.get("title") or "Nota").strip()
        self.show_toast(
            f"'{title_lbl}' spostata nel Cestino.",
            title="Cestino",
            level="info",
            action_label="Annulla",
            on_action=lambda target_id=nid: self._on_nk_restore_note(target_id),
        )

    def _on_nk_restore_note(self, note_id: int):
        nid = int(note_id)
        note = db.get_study_note_by_id(nid)
        if not note:
            return
        db.restore_study_note(nid)
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            for idx, tab in enumerate(pane.tabs):
                if tab.workspace_type == "local" and tab.note_id is not None and int(tab.note_id) == nid:
                    tab.is_trashed = False
                    pane.tab_bar_widget.update_tab_title(idx, tab)
                    if idx == pane.current_tab_index:
                        pane._render_tab(tab)
        self._refresh_notekeeper()
        self._sync_toolbar_from_active_pane()
        self.save_workspace_session_state()
        title_lbl = (note.get("title") or "Nota").strip()
        self.show_toast(f"'{title_lbl}' ripristinata dal Cestino.", title="Nota ripristinata", level="success")

    def _on_nk_permanent_delete_note(self, note_id: int):
        nid = int(note_id)
        note = db.get_study_note_by_id(nid)
        title_lbl = (note.get("title") or "questa nota").strip() if note else "questa nota"
        reply = QMessageBox.question(
            self,
            "Elimina definitivamente",
            f"Vuoi eliminare definitivamente '{title_lbl}' e tutte le eventuali flashcard e relazioni associate?\n"
            "Questa operazione non può essere annullata.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is not None:
                pane.close_tabs_for_note_id(nid)
        db.delete_study_note(nid)
        if getattr(self, "_nk_selected_note_id", None) == nid:
            self._nk_selected_note_id = None
        self._refresh_notekeeper()
        self.save_workspace_session_state()
        self.show_toast(f"'{title_lbl}' eliminata definitivamente.", title="Cestino", level="warning")

    def _on_nk_empty_trash(self):
        trashed = db.get_trashed_study_notes()
        if not trashed:
            return
        reply = QMessageBox.question(
            self,
            "Svuota Cestino",
            f"Eliminare definitivamente tutte le {len(trashed)} note presenti nel Cestino?\n"
            "Questa operazione non può essere annullata.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        for tn in trashed:
            nid = int(tn["id"])
            for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
                if pane is not None:
                    pane.close_tabs_for_note_id(nid)
            if getattr(self, "_nk_selected_note_id", None) == nid:
                self._nk_selected_note_id = None
        removed = db.empty_trash()
        self._refresh_notekeeper()
        self.save_workspace_session_state()
        self.show_toast(f"Cestino svuotato ({removed} note eliminate).", title="Cestino", level="warning")

    def _open_note_by_wikilink_title(self, title: str):
        """Apre la nota locale corrispondente a un [[wikilink]] (o ne propone la creazione)."""
        clean = (title or "").strip()
        if not clean:
            return
        matches = db.search_note_titles_for_wikilink(clean, limit=10)
        chosen = None
        for m in matches:
            t_norm = (m.get("title") or "").strip().lower()
            if t_norm == clean.lower() or t_norm == f"nota: {clean.lower()}":
                chosen = m
                break
        if chosen is None and matches:
            chosen = matches[0]
        if chosen is not None:
            self._load_note_into_nk_editor(int(chosen["id"]))
            return
        ans = QMessageBox.question(
            self,
            "Crea nota collegata",
            f"Nessuna nota trovata per [[{clean}]].\nVuoi creare subito una nuova nota con questo titolo?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            prof = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Alessandro"
            if prof == "Tutti i profili":
                prof = "Alessandro"
            nid = db.add_study_note(
                title=clean,
                content_markdown="",
                note_type="appunto",
                profile=prof,
                subject=self._nk_current_filter_subject or "Generale",
                topic=self._nk_current_filter_topic or "Generale",
                folder_id=getattr(self, "_nk_current_filter_folder_id", None),
            )
            self._refresh_notekeeper()
            self._load_note_into_nk_editor(int(nid))

    def _reload_open_tabs_for_note(self, note_id: int):
        """Aggiorna il contenuto nei pane aperti se una nota è stata modificata esternamente (es. toggle To-Do)."""
        note = db.get_study_note_by_id(int(note_id))
        if not note:
            return
        new_md = note.get("content_markdown") or ""
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is None:
                continue
            for idx, tab in enumerate(pane.tabs):
                if tab.workspace_type == "local" and tab.note_id == int(note_id):
                    tab.content_markdown = new_md
                    tab.is_dirty = False
                    if idx == pane.current_tab_index:
                        pane.editor_body.set_markdown_text(new_md)

    def _jump_to_note_line(self, note_id: int, line_index: int):
        """Apre la nota nell'editor attivo e posiziona il cursore sulla riga del To-Do."""
        self._load_note_into_nk_editor(int(note_id))
        pane = self._active_nk_pane()
        if pane is not None and hasattr(pane, "editor_body"):
            doc = pane.editor_body.document()
            blk = doc.findBlockByNumber(max(0, int(line_index)))
            if blk.isValid():
                cur = QTextCursor(blk)
                pane.editor_body.setTextCursor(cur)
                pane.editor_body.ensureCursorVisible()
                pane.editor_body.setFocus()

    def _open_all_todos_dialog(self):
        """Apre la vista aggregata di tutti i To-Do presenti nelle note locali."""
        pal = self._active_palette()
        dlg_bg = pal.get("dialog_bg") or pal.get("root_bg") or "#0B0E16"
        text_col = pal.get("text") or "#E2E8F0"
        title_col = pal.get("title") or text_col
        sub_col = pal.get("subtitle") or "#94A3B8"
        card_bg = pal.get("card_bg") or "rgba(255, 255, 255, 0.03)"
        card_border = pal.get("card_border") or "rgba(255, 255, 255, 0.08)"

        dlg = QDialog(self)
        dlg.setWindowTitle("Tutti i To-Do delle Note")
        dlg.resize(740, 560)
        dlg.setStyleSheet(
            f"QDialog {{ background-color: {dlg_bg}; color: {text_col}; }}"
            f"QLabel {{ color: {text_col}; }}"
        )

        root = QVBoxLayout(dlg)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        title_lbl = QLabel("✅ Tutti i To-Do delle Note")
        title_lbl.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {title_col};")
        hdr.addWidget(title_lbl)
        hdr.addStretch(1)
        count_lbl = QLabel("")
        count_lbl.setStyleSheet(f"font-size: 12px; color: {sub_col};")
        hdr.addWidget(count_lbl)
        root.addLayout(hdr)

        # Barra ricerca + filtro (SEMPRE fuori dalla QScrollArea — AGENTS.md Regola 7)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        search_edit = QLineEdit()
        search_edit.setPlaceholderText("🔍 Filtra attività, nota o cartella...")
        search_edit.setMinimumHeight(36)
        filter_row.addWidget(search_edit, 1)

        show_done_cb = QCheckBox("Mostra anche completati")
        show_done_cb.setChecked(False)
        filter_row.addWidget(show_done_cb)
        root.addLayout(filter_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        container = QWidget()
        container.setStyleSheet("background: transparent;")
        cards_lay = QVBoxLayout(container)
        cards_lay.setContentsMargins(0, 4, 4, 4)
        cards_lay.setSpacing(8)
        cards_lay.addStretch(1)
        scroll.setWidget(container)
        root.addWidget(scroll, 1)

        prof_text = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Tutti i profili"
        prof_filter = None if prof_text == "Tutti i profili" else prof_text

        def _rebuild_list():
            while cards_lay.count() > 1:
                it = cards_lay.takeAt(0)
                if it.widget() is not None:
                    it.widget().deleteLater()

            include_done = show_done_cb.isChecked()
            q = search_edit.text().strip().lower()
            items = db.get_all_note_todos(include_completed=include_done, profile=prof_filter)
            if q:
                items = [
                    t for t in items
                    if q in (t.get("text") or "").lower()
                    or q in (t.get("note_title") or "").lower()
                    or q in (t.get("folder_name") or "").lower()
                    or q in (t.get("subject") or "").lower()
                ]
            open_cnt = sum(1 for t in items if not t.get("checked"))
            count_lbl.setText(f"{open_cnt} aperti · {len(items)} mostrati")

            if not items:
                empty_w = _make_empty_state(
                    "check_square",
                    "Nessun To-Do con i filtri attuali",
                    "Scrivi [] seguito da spazio in qualsiasi nota per creare una checklist interattiva.",
                    shortcut_hint="[] + Spazio",
                    theme_key=self._current_theme,
                )
                cards_lay.insertWidget(0, empty_w)
                return

            for td in items:
                card = QFrame()
                card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                card.setStyleSheet(
                    f"QFrame {{ background-color: {card_bg}; border: 1px solid {card_border}; "
                    f"border-radius: 10px; }}"
                )
                c_lay = QHBoxLayout(card)
                c_lay.setContentsMargins(12, 9, 12, 9)
                c_lay.setSpacing(10)

                cb = QCheckBox()
                cb.setChecked(bool(td.get("checked")))
                cb.setCursor(Qt.CursorShape.PointingHandCursor)

                def _on_toggle(state, nid=td["note_id"], lidx=td["line_index"]):
                    ok = db.toggle_note_todo_line(int(nid), int(lidx))
                    if ok:
                        self._reload_open_tabs_for_note(int(nid))
                        self._refresh_notekeeper()
                        _rebuild_list()

                cb.stateChanged.connect(_on_toggle)
                c_lay.addWidget(cb, 0, Qt.AlignmentFlag.AlignTop)

                txt_col = QVBoxLayout()
                txt_col.setContentsMargins(0, 0, 0, 0)
                txt_col.setSpacing(3)

                indent_prefix = "↳ " * min(int(td.get("indent") or 0), 3)
                task_lbl = QLabel(f"{indent_prefix}{td.get('text') or ''}")
                task_lbl.setWordWrap(True)
                if td.get("checked"):
                    task_lbl.setStyleSheet(
                        f"color: {sub_col}; font-size: 13px; text-decoration: line-through; border: none;"
                    )
                else:
                    task_lbl.setStyleSheet(
                        f"color: {text_col}; font-size: 13px; font-weight: 500; border: none;"
                    )
                txt_col.addWidget(task_lbl)

                meta_lbl = QLabel(f"📄 {td.get('note_title')}  ·  📁 {td.get('folder_name') or td.get('subject') or 'Generale'}")
                meta_lbl.setWordWrap(True)
                meta_lbl.setStyleSheet(f"color: {sub_col}; font-size: 11px; border: none;")
                txt_col.addWidget(meta_lbl)
                c_lay.addLayout(txt_col, 1)

                open_btn = _make_button("Apri →", "ghost")
                open_btn.setMinimumHeight(30)
                open_btn.clicked.connect(
                    lambda _c=False, nid=td["note_id"], lidx=td["line_index"]: (
                        dlg.accept(),
                        self._jump_to_note_line(int(nid), int(lidx)),
                    )
                )
                c_lay.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignVCenter)
                cards_lay.insertWidget(cards_lay.count() - 1, card)

        search_edit.textChanged.connect(lambda _t: _rebuild_list())
        show_done_cb.stateChanged.connect(lambda _s: _rebuild_list())
        _rebuild_list()

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = _make_button("Chiudi", "primary")
        close_btn.clicked.connect(dlg.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        dlg.exec()

    # -----------------------------------------------------------------
    # Command Palette Globale (Ctrl+K)
    # -----------------------------------------------------------------
    def _open_command_palette(self):
        callbacks = {
            "open_note": self._cp_open_note,
            "open_folder": self._cp_open_folder,
            "open_event": self._cp_open_event,
            "use_dictation": self._cp_use_dictation,
            "new_note": self._cp_new_note,
            "new_sbobina": self._cp_new_sbobina,
            "toggle_reading": self._cp_toggle_reading,
            "open_whats_new": self._open_whats_new_dialog,
            "open_diagnostics": self._open_diagnostics_dialog,
            "open_onboarding": self._open_onboarding_wizard,
            "open_setup_guide": self._on_open_setup_guide,
            "check_updates": self._check_updates_manual,
            "set_theme": self._set_theme,
            "navigate": self._on_nav_clicked,
        }
        dlg = GlobalCommandPalette(
            parent=self,
            palette=self._active_palette(),
            themes_map=_THEME_PALETTES,
            callbacks=callbacks,
            reading_mode_active=bool(getattr(self, "_reading_mode", False)),
        )
        dlg.exec()

    def _cp_open_note(self, note_id: Optional[int], match_line: int = 0, query: str = ""):
        if not note_id:
            return
        self._on_nav_clicked(1)
        self._load_note_into_nk_editor(note_id)
        if hasattr(self, "nk_editor_body") and match_line > 0:
            doc = self.nk_editor_body.document()
            block = doc.findBlockByNumber(match_line)
            if block.isValid():
                cur = QTextCursor(block)
                self.nk_editor_body.setTextCursor(cur)
                self.nk_editor_body.ensureCursorVisible()
            self.nk_editor_body.setFocus()

    def _cp_open_folder(self, folder_id: Optional[int]):
        self._on_nav_clicked(1)
        if folder_id is not None:
            self._nk_current_filter_folder_id = folder_id
            self._nk_current_filter_subject = None
            self._nk_current_filter_topic = None
            self._refresh_notekeeper()

    def _cp_open_event(self, event_date: str):
        self._on_nav_clicked(7)
        if event_date and hasattr(self, "ft_calendar"):
            qd = QDate.fromString(event_date[:10], "yyyy-MM-dd")
            if qd.isValid():
                self.ft_calendar.setSelectedDate(qd)
                if hasattr(self, "_refresh_flowtime_page"):
                    self._refresh_flowtime_page()

    def _cp_use_dictation(self, text: str):
        if not text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        if (
            hasattr(self, "pages")
            and self.pages.currentIndex() == 1
            and hasattr(self, "nk_editor_body")
        ):
            self.nk_editor_body.insertPlainText(text)
            self.nk_editor_body.setFocus()

    def _cp_new_note(self):
        self._on_nav_clicked(1)
        if hasattr(self, "_on_nk_new_note_clicked"):
            self._on_nk_new_note_clicked()

    def _cp_new_sbobina(self):
        self._on_nav_clicked(1)
        if hasattr(self, "_on_sbobina_clicked"):
            self._on_sbobina_clicked()

    def _cp_toggle_reading(self):
        new_state = not bool(getattr(self, "_reading_mode", False))
        if hasattr(self, "reading_mode_btn"):
            self.reading_mode_btn.setChecked(new_state)
        self._toggle_reading_mode(new_state)

    def _make_nk_note_card(self, note: Dict) -> QFrame:
        card = QFrame()
        card.setObjectName("NKNoteCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        note_id = note.get("id")
        is_selected = (note_id == getattr(self, "_nk_selected_note_id", None))
        card.setProperty("selected", is_selected)
        card.setProperty("note_id", note_id)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)

        # 1. Rimuovi il prefisso automatico "Nota: " e tag Markdown dal titolo visualizzato
        raw_title = (note.get("title") or "Senza titolo").strip()
        if raw_title.lower().startswith("nota: "):
            raw_title = raw_title[6:].strip() or "Senza titolo"
        raw_title = strip_markdown_syntax(raw_title) or "Senza titolo"
        if bool(note.get("is_favorite")):
            raw_title = f"★ {raw_title}"

        t_lbl = QLabel(raw_title)
        t_lbl.setObjectName("NKNoteTitle")
        t_lbl.setWordWrap(True)
        t_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout.addWidget(t_lbl)

        # 2. Non ripetere il corpo se è uguale al titolo o più corto di 5 caratteri
        #    (ignora puntini di sospensione '...', punteggiatura finale e case)
        content = (note.get("content_markdown") or "").strip()
        norm_title = re.sub(r'[.…\s]+$', '', raw_title).strip().lower()
        norm_body = re.sub(r'[.…\s]+$', '', content).strip().lower()
        cleaned_body = content
        if norm_title and norm_body.startswith(norm_title):
            if len(content) <= len(raw_title) + 15:
                cleaned_body = ""
            else:
                cleaned_body = content[len(norm_title):].lstrip(" \t\r\n:.-—–…")
        if cleaned_body and len(cleaned_body) >= 5 and norm_body != norm_title:
            preview = (cleaned_body[:95].replace('\n', ' ') + "...") if len(cleaned_body) > 95 else cleaned_body.replace('\n', ' ')
            p_lbl = QLabel(preview)
            p_lbl.setObjectName("NKNotePreview")
            p_lbl.setWordWrap(True)
            p_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            layout.addWidget(p_lbl)

        # 3. Metadati minimali su una sola riga discreta (dot colorato + tipo + eventuale profilo + ora)
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 2, 0, 0)
        meta_row.setSpacing(5)

        nt = (note.get("note_type") or "appunto").lower()
        if nt == "sbobina":
            dot_color, type_name = "#10B981", "Sbobina"
        elif nt == "slide":
            dot_color, type_name = "#0EA5E9", "Slide"
        else:
            dot_color, type_name = "#6366F1", "Appunto"

        dot_lbl = QLabel("●")
        dot_lbl.setStyleSheet(f"color: {dot_color}; font-size: 9px; background: transparent;")
        meta_row.addWidget(dot_lbl)

        show_all_profiles = (
            hasattr(self, "nk_profile_combo")
            and self.nk_profile_combo.currentText().strip() == "Tutti i profili"
        )
        type_text = f"{type_name} · {note.get('profile') or 'Alessandro'}" if show_all_profiles else type_name
        type_lbl = QLabel(type_text)
        type_lbl.setObjectName("NKNoteMeta")
        meta_row.addWidget(type_lbl)
        meta_row.addStretch(1)

        dt = _format_timestamp(note.get("created_at"))
        dt_lbl = QLabel(dt)
        dt_lbl.setObjectName("NKNoteMeta")
        meta_row.addWidget(dt_lbl)
        layout.addLayout(meta_row)

        card.setCursor(Qt.CursorShape.PointingHandCursor)

        def _on_card_press(ev, nid=note_id):
            if ev.button() == Qt.MouseButton.MiddleButton:
                self._load_note_into_nk_editor(nid, in_new_tab=True)
                return
            if ev.button() == Qt.MouseButton.RightButton:
                menu = QMenu(card)
                act_tab = menu.addAction(get_icon("plus", theme_key=self._current_theme, size=14), "Apri in nuova scheda")
                act_split = menu.addAction(get_icon("split_h", theme_key=self._current_theme, size=14), "Affianca a destra (Split View)")
                chosen = menu.exec(card.mapToGlobal(ev.pos()))
                if chosen == act_tab:
                    self._load_note_into_nk_editor(nid, in_new_tab=True)
                elif chosen == act_split:
                    self._open_nk_tree_node(("note", nid), in_split=True)
                return
            self._load_note_into_nk_editor(nid)

        card.mousePressEvent = _on_card_press
        return card

    def _load_note_into_nk_editor(
        self,
        note_id: int,
        pane: Optional[EditorPane] = None,
        in_new_tab: bool = False,
    ):
        note = db.get_study_note_by_id(note_id)
        if not note:
            return
        target_pane = pane or self._active_nk_pane()
        self._nk_selected_note_id = note_id
        # Aggiorna stato attivo su tutte le card nella lista centrale
        if hasattr(self, "nk_notes_list"):
            for i in range(self.nk_notes_list.vbox.count()):
                w = self.nk_notes_list.vbox.itemAt(i).widget()
                if w is not None and w.objectName() == "NKNoteCard":
                    is_sel = (w.property("note_id") == note_id)
                    if bool(w.property("selected")) != is_sel:
                        w.setProperty("selected", is_sel)
                        w.style().unpolish(w)
                        w.style().polish(w)

        title_txt = (note.get("title") or "").strip()
        if title_txt.lower().startswith("nota: "):
            title_txt = title_txt[6:].strip()
        ctx = TabContext(
            workspace_type="local",
            note_id=int(note_id),
            subject=note.get("subject") or "Generale",
            topic=note.get("topic") or "Generale",
            note_type=(note.get("note_type") or "appunto").lower(),
            profile=note.get("profile") or "Alessandro",
            title=title_txt or "Appunto senza titolo",
            content_markdown=note.get("content_markdown") or "",
            is_dirty=False,
            is_favorite=bool(note.get("is_favorite")),
            is_trashed=bool(note.get("trashed")),
            auto_title_done=bool(title_txt and title_txt.lower() not in ("nuova nota", "appunto senza titolo", "senza titolo")),
            created_by_name=note.get("created_by_name") or "",
            created_by_email=note.get("created_by_email") or "",
            created_by_avatar=note.get("created_by_avatar") or "",
            last_edited_by_name=note.get("last_edited_by_name") or "",
            last_edited_by_email=note.get("last_edited_by_email") or "",
            last_edited_at_utc=note.get("last_edited_at_utc") or "",
        )
        target_pane.open_tab(ctx, in_new_tab=in_new_tab)
        if not getattr(self, "_restoring_nk_session", False):
            try:
                db.set_setting("last_viewed_note_id", str(int(note_id)))
            except Exception:
                pass
            self.save_workspace_session_state()
        self._sync_toolbar_from_active_pane()

    def _set_nk_autosave_badge(self, saved: bool, custom_text: Optional[str] = None):
        if hasattr(self, "nk_pane_left"):
            self._active_nk_pane().set_autosave_badge(saved, custom_text)

    def _on_nk_editor_modified(self, *_args):
        if hasattr(self, "nk_pane_left"):
            self._active_nk_pane()._on_editor_modified(*_args)

    def _perform_nk_autosave(self):
        if hasattr(self, "nk_pane_left"):
            self._active_nk_pane()._perform_autosave()

    def _on_nk_autosave_finished(self, saved_id: int, title: str, content: str, subj: str, top: str, ntype: str):
        was_new = (getattr(self, "_nk_selected_note_id", None) is None)
        self._nk_selected_note_id = saved_id
        self._set_nk_autosave_badge(saved=True)
        now_ts = time.time()
        if getattr(self, "_nk_dirty_for_snapshot", False) and (now_ts - getattr(self, "_nk_last_snapshot_ts", 0.0) >= 600.0):
            try:
                db.add_note_snapshot(saved_id, title, content, "Salvataggio automatico")
                self._nk_dirty_for_snapshot = False
                self._nk_last_snapshot_ts = now_ts
            except Exception as exc:
                logger.warning(f"Time Machine auto-snapshot fallito: {exc}")

        # Aggiorna la card nella lista centrale senza mai toccare il cursore/scroll dell'editor
        updated_in_place = False
        if not was_new and hasattr(self, "nk_notes_list"):
            for i in range(self.nk_notes_list.vbox.count()):
                w = self.nk_notes_list.vbox.itemAt(i).widget()
                if w is not None and w.objectName() == "NKNoteCard" and w.property("note_id") == saved_id:
                    for lbl in w.findChildren(QLabel):
                        if lbl.objectName() == "NKNoteTitle":
                            lbl.setText(title)
                            updated_in_place = True
                            break
                    break
        if was_new or not updated_in_place:
            self._refresh_notekeeper()
        for pane in (getattr(self, "nk_pane_left", None), getattr(self, "nk_pane_right", None)):
            if pane is not None and hasattr(pane, "refresh_backlinks"):
                tab = pane.active_tab()
                if tab is not None and tab.workspace_type == "local" and tab.note_id is not None:
                    pane.refresh_backlinks(tab.note_id, tab.title)

    def _on_nk_studio_btn_clicked(self, checked: bool):
        if hasattr(self, "nk_editor_body"):
            self.nk_editor_body.set_studio_view(checked)

    def _on_nk_studio_shortcut(self):
        if hasattr(self, "nk_editor_body"):
            self.nk_editor_body.toggle_studio_view()

    def _on_nk_studio_view_changed(self, is_studio: bool):
        if hasattr(self, "nk_studio_btn"):
            self.nk_studio_btn.blockSignals(True)
            self.nk_studio_btn.setChecked(is_studio)
            self.nk_studio_btn.setText(" Modifica" if is_studio else " Vista Studio")
            self.nk_studio_btn.blockSignals(False)

    def _on_nk_rsvp_btn_clicked(self):
        if not hasattr(self, "nk_editor_body"):
            return
        cur = self.nk_editor_body.textCursor()
        has_sel = cur.hasSelection() and bool(cur.selectedText().strip())
        self._on_nk_rsvp_requested(start_block_idx=0, selection_only=has_sel)

    def _show_nk_more_menu(self):
        pal = self._active_palette()
        is_dark = self._active_is_dark()
        bg = pal.get("input_bg") or ("#1A1F29" if is_dark else "#FFFFFF")
        fg = pal.get("text") or ("#F8FAFC" if is_dark else "#0F172A")
        bd = pal.get("card_border") or ("#2D3545" if is_dark else "#CBD5E1")
        hv = pal.get("btn_hover_bg") or ("#253042" if is_dark else "#F1F5F9")

        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; padding: 6px; border-radius: 10px; }}"
            f"QMenu::item {{ padding: 7px 14px; border-radius: 6px; font-size: 12.5px; }}"
            f"QMenu::item:selected {{ background-color: {hv}; }}"
            f"QMenu::separator {{ height: 1px; background: {bd}; margin: 4px 8px; }}"
        )

        # Sottomenu Esporta (opzioni di export esistenti)
        export_sub = menu.addMenu(get_icon("download", theme_key=self._current_theme, role="subtitle", size=14), "Esporta")
        export_sub.setStyleSheet(menu.styleSheet())
        act_md = export_sub.addAction("📄 Markdown (.md)")
        act_tex = export_sub.addAction("📄 Documento LaTeX (.tex)")
        act_docx = export_sub.addAction("📘 Documento Word (.docx)")
        act_pdf = export_sub.addAction("📕 Documento PDF (.pdf)")

        act_marker = menu.addAction(get_icon("clock", theme_key=self._current_theme, role="subtitle", size=14), "Inserisci marcatore audio [HH:MM:SS]")
        act_dup = menu.addAction(get_icon("copy", theme_key=self._current_theme, role="subtitle", size=14), "Duplica nota")
        menu.addSeparator()

        act_del = menu.addAction(get_icon("trash", theme_key=self._current_theme, role="danger", size=14), "Elimina nota")
        # Colore rosso danger per l'azione Elimina nel menu
        del_font = act_del.font()
        del_font.setWeight(QFont.Weight.DemiBold)
        act_del.setFont(del_font)

        chosen = menu.exec(self.nk_more_btn.mapToGlobal(self.nk_more_btn.rect().bottomLeft()))
        if not chosen:
            return
        if chosen in (act_md, act_tex, act_docx, act_pdf):
            fmt_map = {act_md: "md", act_tex: "tex", act_docx: "docx", act_pdf: "pdf"}
            self._export_notes_by_format(fmt_map[chosen])
        elif chosen == act_marker:
            self._on_nk_insert_timestamp_marker()
        elif chosen == act_dup:
            self._on_nk_duplicate_clicked()
        elif chosen == act_del:
            self._on_nk_delete_clicked()

    def _on_nk_duplicate_clicked(self):
        if not hasattr(self, "nk_editor_body"):
            return
        raw_title = self.nk_editor_title.text().strip() or "Appunto senza titolo"
        content = self.nk_editor_body.get_markdown_text()
        prof = self.nk_editor_profile.currentText().strip() or "Alessandro"
        subj = self.nk_editor_subject.text().strip() or "Generale"
        top = self.nk_editor_topic.text().strip() or "Generale"
        ntype = self.nk_editor_type.currentText().strip() or "appunto"
        new_title = f"{raw_title} (Copia)"
        try:
            new_id = db.add_study_note(new_title, content, ntype, "", None, prof, subj, top)
            self._nk_selected_note_id = new_id
            self._refresh_study_notes_list(select_note_id=new_id)
            self._set_nk_autosave_badge(saved=True, custom_text="✓ Nota duplicata")
        except Exception as exc:
            QMessageBox.warning(self, "Duplica nota", f"Impossibile duplicare la nota:\n{exc}")

    def _on_nk_rsvp_requested(self, start_block_idx: int = 0, selection_only: bool = False):
        if not hasattr(self, "nk_editor_body"):
            return
        md_slice, base_block = self.nk_editor_body.get_rsvp_markdown_slice(
            start_block_idx=start_block_idx,
            selection_only=selection_only,
        )
        tokens = tokenize_rsvp_markdown(md_slice, start_block_idx=base_block)
        if not tokens:
            self._set_nk_autosave_badge(saved=True, custom_text="⚡ RSVP: nessun testo da leggere")
            return
        pal = self._active_palette()
        accent_hex = pal.get("accent") or pal.get("nav_checked_border") or "#818CF8"
        font_family = getattr(self, "_font_family", "Segoe UI")
        if "," in font_family:
            font_family = font_family.split(",")[0].strip().strip("'").strip('"')

        modal = RsvpReaderModal(
            tokens=tokens,
            parent=self,
            accent_hex=accent_hex,
            font_family=font_family,
            on_close_block=self.nk_editor_body.focus_block,
            palette=pal,
            is_dark=self._active_is_dark(),
        )
        self._rsvp_modal = modal
        modal.open_animated()

    def _on_nk_summarize_clicked(self):
        text = self.nk_editor_body.get_markdown_text().strip()
        if not text:
            QMessageBox.information(self, "Riassumi AI", "Scrivi prima del testo nella nota per generare il riassunto.")
            return
        self._save_nk_snapshot_now("Prima di raffinamento AI")
        self._set_nk_autosave_badge(saved=False, custom_text="✨ Riassunto AI in corso...")
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.start("Generazione riassunto AI in corso...")
        self._summarize_thread = _SummarizeNoteThread(text)
        self._summarize_thread.finished.connect(self._on_nk_summarize_finished)
        self._summarize_thread.error.connect(self._on_nk_summarize_error)
        self._summarize_thread.start()

    def _on_nk_summarize_finished(self, summary: str):
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        quoted_lines = "\n".join(f"> {line}" if line.strip() else ">" for line in summary.splitlines())
        box = f"\n\n> 📌 **Riassunto AI**\n>\n{quoted_lines}\n"
        cur_md = self.nk_editor_body.get_markdown_text().rstrip()
        self.nk_editor_body.set_markdown_text(cur_md + box)
        self._on_nk_editor_modified()

    def _on_nk_summarize_error(self, err: str):
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        self._set_nk_autosave_badge(saved=True)
        QMessageBox.warning(self, "Errore Riassunto AI", f"Impossibile generare il riassunto con Qwen 3.5:\n{err}")

    def _on_nk_new_note_clicked(self):
        self._active_nk_pane().open_new_empty_tab(
            subject="",
            topic="",
            profile=self._nk_author_name(),
        )

    def _save_nk_snapshot_now(self, reason: str = "Salvataggio manuale"):
        note_id = getattr(self, "_nk_selected_note_id", None)
        if not note_id or not hasattr(self, "nk_editor_body"):
            return
        title = (self.nk_editor_title.text().strip() if hasattr(self, "nk_editor_title") else "") or "Appunto senza titolo"
        content = self.nk_editor_body.get_markdown_text()
        try:
            db.add_note_snapshot(note_id, title, content, reason)
            self._nk_dirty_for_snapshot = False
            self._nk_last_snapshot_ts = time.time()
        except Exception as exc:
            logger.warning(f"Time Machine snapshot ({reason}) fallito: {exc}")

    def _save_nk_snapshot_if_dirty(self, reason: str = "Chiusura"):
        if getattr(self, "_nk_dirty_for_snapshot", False):
            self._save_nk_snapshot_now(reason)

    def _on_nk_history_clicked(self):
        pane = self._active_nk_pane()
        tab = pane.active_tab()
        note_id = tab.note_id if (tab and tab.workspace_type == "local") else None
        if not note_id:
            QMessageBox.information(
                self,
                "Time Machine",
                "Seleziona o salva prima una nota locale per visualizzarne la cronologia."
            )
            return
        note_title = pane.editor_title.text().strip() or "Nota"
        dlg = TimeMachineDialog(note_id, note_title, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_snapshot:
            restored_title = dlg.selected_snapshot.get("title")
            restored_content = dlg.selected_snapshot.get("content")
            if restored_content is not None:
                self._save_nk_snapshot_now("Prima di ripristino")
                pane._loading_note = True
                try:
                    pane._autosave_timer.stop()
                    if restored_title is not None:
                        pane.editor_title.setText(restored_title)
                    if pane.editor_body.is_studio_view:
                        pane.editor_body.set_studio_view(False)
                    pane.editor_body.set_markdown_text(restored_content)
                    pane._dirty_for_snapshot = False
                    pane._last_snapshot_ts = time.time()
                finally:
                    pane._loading_note = False
                pane._perform_autosave()
                pane.set_autosave_badge(True, custom_text="🕒 Versione ripristinata")

    def _show_nk_groups_menu(self):
        menu = QMenu(self)
        act_marker = menu.addAction(get_icon("clock", theme_key=self._current_theme, size=14), "Inserisci marcatore audio [HH:MM:SS]")
        act_marker.triggered.connect(self._on_nk_insert_timestamp_marker)
        menu.addSeparator()
        act_join = menu.addAction(get_icon("plus", theme_key=self._current_theme, size=14), "Crea o Unisciti a un Gruppo...")
        act_join.triggered.connect(self._on_nk_join_or_create_group)
        anchor_btn = getattr(self, "nk_groups_btn", None) or getattr(self, "nk_more_btn", None)
        if anchor_btn is not None:
            menu.exec(anchor_btn.mapToGlobal(QPoint(0, anchor_btn.height())))

    def _on_nk_groups_clicked(self):
        self._on_nk_join_or_create_group()

    def _on_nk_insert_timestamp_marker(self):
        pane = self._active_nk_pane()
        if getattr(self, "_live_rec_session", None) is not None and self._live_rec_session.is_running():
            pane.editor_body.insert_live_timestamp_marker(self._live_rec_session.elapsed_ms())
            return
        pos_ms = 0
        if hasattr(pane.audio_bar, "player"):
            try:
                pos_ms = int(pane.audio_bar.player.position())
            except Exception:
                pos_ms = 0
        total_secs = max(0, pos_ms // 1000)
        hh = total_secs // 3600
        mm = (total_secs % 3600) // 60
        ss = total_secs % 60
        marker = f"[{hh:02d}:{mm:02d}:{ss:02d}] "
        pane.editor_body.insertPlainText(marker)
        pane.editor_body.setFocus()

    def _on_nk_delete_clicked(self):
        pane = self._active_nk_pane()
        tab = pane.active_tab()
        if not tab or tab.workspace_type != "local" or not tab.note_id:
            return
        reply = QMessageBox.question(
            self, "Elimina Nota",
            "Vuoi davvero eliminare questa nota e tutte le eventuali flashcard e relazioni associate?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            pane._autosave_timer.stop()
            db.delete_study_note(tab.note_id)
            if getattr(self, "_nk_selected_note_id", None) == tab.note_id:
                self._nk_selected_note_id = None
            tab.is_dirty = False
            pane.close_tab(pane.current_tab_index)
            self._refresh_notekeeper()

    def _collect_whis_ui_context(self, explicit_selection: str = "") -> Dict[str, Any]:
        """Raccoglie in modo sicuro il contesto dell'area di lavoro attiva per Whis."""
        idx = self.pages.currentIndex() if hasattr(self, "pages") else 1

        if idx in (1, 2, 3, 8):
            title = self.nk_editor_title.text().strip() if hasattr(self, "nk_editor_title") else ""
            subj = self.nk_editor_subject.text().strip() if hasattr(self, "nk_editor_subject") else "Generale"
            top = self.nk_editor_topic.text().strip() if hasattr(self, "nk_editor_topic") else "Generale"
            ntype = self.nk_editor_type.currentText().strip() if hasattr(self, "nk_editor_type") else "appunto"
            editor = getattr(self, "nk_editor_body", None)

            sel_text = (explicit_selection or "").strip()
            note_excerpt = ""
            has_audio_sync = False
            if editor is not None:
                if not sel_text:
                    try:
                        cur = editor.textCursor()
                        if cur.hasSelection():
                            sel_text = cur.selectedText().replace("\u2029", "\n").strip()
                    except Exception:
                        pass
                try:
                    note_excerpt = editor.get_markdown_text().strip()[:4000]
                except Exception:
                    pass
                has_audio_sync = bool(getattr(editor, "_audio_sync_active", False))

            return {
                "workspace": "notes",
                "note_title": title or "Appunto corrente",
                "subject": subj or "Generale",
                "topic": top or "Generale",
                "note_type": ntype or "appunto",
                "has_audio_sync": has_audio_sync,
                "selected_text": sel_text[:3000],
                "note_excerpt": note_excerpt,
            }

        if idx == 7:
            date_str = self._selected_ft_date_str()
            day_label = date_str
            if hasattr(self, "ft_day_timeline") and hasattr(self.ft_day_timeline, "day_title_lbl"):
                lbl_txt = self.ft_day_timeline.day_title_lbl.text().strip()
                if lbl_txt:
                    day_label = lbl_txt
            view_mode = "week" if (hasattr(self, "ft_main_stack") and self.ft_main_stack.currentIndex() == 1) else "day"

            day_events: List[Dict[str, Any]] = []
            week_events: List[Dict[str, Any]] = []
            day_notes: List[Dict[str, Any]] = []
            upcoming_exams: List[Dict[str, Any]] = []

            try:
                from core.calendar_sync import calendar_manager
                day_events = calendar_manager.get_upcoming_events(days=1, target_date=date_str) or []
                d_obj = dt_date.fromisoformat(date_str)
                monday = d_obj - timedelta(days=d_obj.weekday())
                sunday = monday + timedelta(days=6)
                raw_week = db.get_calendar_events(start_date=monday.isoformat(), end_date=sunday.isoformat()) or []
                week_events = [calendar_manager._format_db_event(r) for r in raw_week]
            except Exception:
                pass
            try:
                day_notes = db.get_notes_for_date(date_str) or []
            except Exception:
                pass
            try:
                upcoming_exams = db.get_exam_countdowns() or []
            except Exception:
                pass

            return {
                "workspace": "calendar",
                "selected_date": date_str,
                "selected_date_label": day_label,
                "view_mode": view_mode,
                "day_events": day_events[:12],
                "week_events": week_events[:20],
                "day_notes": day_notes[:8],
                "upcoming_exams": upcoming_exams[:8],
            }

        if idx in (0, 5, 6):
            recent_tx = ""
            try:
                hist = db.get_history(limit=3) or []
                lines = []
                for row in hist:
                    txt = str(row.get("refined_text") or row.get("raw_text") or "").strip()
                    if txt:
                        lines.append(txt)
                recent_tx = "\n---\n".join(lines)[:2000]
            except Exception:
                pass
            return {
                "workspace": "transcription",
                "active_mode": getattr(self, "_current_mode_name", "natural"),
                "recent_transcript": recent_tx,
            }

        return {"workspace": "general"}

    def _open_floating_whis(
        self,
        explicit_selection: str = "",
        prefill: str = "",
        auto_send: bool = False,
    ):
        if not hasattr(self, "floating_whis"):
            return
        ctx = self._collect_whis_ui_context(explicit_selection=explicit_selection)
        self.floating_whis.open_floating(ui_context=ctx, prefill=prefill, auto_send=auto_send)

    def _toggle_floating_whis(self):
        if not hasattr(self, "floating_whis"):
            return
        ctx = self._collect_whis_ui_context()
        self.floating_whis.toggle_floating(ui_context=ctx)

    def _on_nk_selection_ask_whis(self, pane, sel_text: str):
        if pane is not None and hasattr(self, "_on_nk_pane_activated"):
            self._on_nk_pane_activated(pane)
        self._open_floating_whis(explicit_selection=sel_text or "")

    def _on_floating_whis_insert_into_note(self, text: str):
        editor = getattr(self, "nk_editor_body", None)
        if editor is None or not hasattr(editor, "insert_text_from_whis"):
            return
        if not editor.insert_text_from_whis(text):
            self.show_toast(
                "Apri una nota modificabile (non in sola lettura o Vista Studio) per inserire il testo.",
                title="Whis",
                kind="warning",
            )

    def _on_floating_whis_replace_selection(self, text: str):
        editor = getattr(self, "nk_editor_body", None)
        if editor is None or not hasattr(editor, "replace_selection_from_whis"):
            return
        if not editor.replace_selection_from_whis(text):
            self.show_toast(
                "Apri una nota modificabile (non in sola lettura o Vista Studio) per sostituire la selezione.",
                title="Whis",
                kind="warning",
            )

    def _on_nk_ask_whis_clicked(self):
        self._open_floating_whis()

    def _on_nk_new_subject_clicked(self):
        active_gid = getattr(self, "_nk_active_workspace_group_id", None)
        if active_gid is not None:
            gid = int(active_gid)
            g = self._get_flow_group_by_id(gid)
            if g is not None:
                cached = self._nk_group_board_cache.get(gid) or {}
                preset_key = cached.get("preset") or "student"
                cat_lbl = GROUP_PRESETS.get(preset_key, GROUP_PRESETS["student"]).get("category_label") or "Categoria"
                menu = QMenu(self)
                act_cat = menu.addAction(
                    get_icon("folder_plus", theme_key=self._current_theme, role="accent", size=14),
                    f"Nuova {cat_lbl}...",
                )
                act_ch = menu.addAction(
                    get_icon("hash", theme_key=self._current_theme, role="accent", size=14),
                    "Nuovo Canale in categoria...",
                )
                menu.addSeparator()
                act_board = menu.addAction(
                    get_icon("board", theme_key=self._current_theme, role="subtitle", size=14),
                    "Bacheca & Impostazioni Gruppo",
                )
                chosen = menu.exec(
                    self.nk_new_sub_btn.mapToGlobal(QPoint(0, -10))
                    if hasattr(self, "nk_new_sub_btn")
                    else QCursor.pos()
                )
                if chosen == act_cat:
                    self._on_nk_create_group_category_dialog(gid)
                elif chosen == act_ch:
                    self._on_nk_create_group_channel_dialog(gid)
                elif chosen == act_board:
                    self._open_group_board_in_pane(self._active_nk_pane(), gid, in_new_tab=True)
                return

        from ui.notes_tree import FOLDER_PALETTE, make_vector_folder_icon
        dlg = QDialog(self)
        dlg.setWindowTitle("Nuova Cartella")
        dlg.setFixedWidth(400)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        lay.addWidget(_make_label("Crea una nuova cartella", "CardTitle"))
        lay.addWidget(QLabel("Nome cartella:"))
        name_edit = QLineEdit()
        name_edit.setMinimumHeight(36)
        name_edit.setPlaceholderText("Es. Fisica 1, Progetti, Appunti vari...")
        lay.addWidget(name_edit)

        lay.addWidget(QLabel("Colore:"))
        color_combo = QComboBox()
        color_combo.setMinimumHeight(34)
        for c_name, c_hex in FOLDER_PALETTE:
            color_combo.addItem(make_vector_folder_icon(c_hex, 14), c_name, c_hex)
        lay.addWidget(color_combo)

        lay.addWidget(QLabel("Cartella padre (opzionale):"))
        parent_combo = QComboBox()
        parent_combo.setMinimumHeight(34)
        parent_combo.addItem("Nessuna (cartella principale)", None)
        cur_parent = getattr(self, "_nk_current_filter_folder_id", None)
        for f in db.get_folders_tree():
            parent_combo.addItem(f["name"], int(f["id"]))
            if cur_parent is not None and int(f["id"]) == int(cur_parent):
                parent_combo.setCurrentIndex(parent_combo.count() - 1)
        lay.addWidget(parent_combo)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_b = _make_button("Annulla", "ghost")
        cancel_b.clicked.connect(dlg.reject)
        btn_row.addWidget(cancel_b)
        ok_b = _make_button("Crea Cartella", "primary")
        ok_b.clicked.connect(dlg.accept)
        btn_row.addWidget(ok_b)
        lay.addLayout(btn_row)

        name_edit.setFocus()
        if dlg.exec() == QDialog.DialogCode.Accepted and name_edit.text().strip():
            prof = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Alessandro"
            if prof == "Tutti i profili":
                prof = "Alessandro"
            db.create_folder(
                name=name_edit.text().strip(),
                parent_id=parent_combo.currentData(),
                color=color_combo.currentData() or "#6366F1",
                profile=prof,
            )
            self._refresh_notekeeper()

    def _on_nk_extract_flashcards_clicked(self):
        if not getattr(self, "_nk_selected_note_id", None):
            QMessageBox.warning(self, "Attenzione", "Seleziona o salva prima una nota nell'editor.")
            return
        note = db.get_study_note_by_id(self._nk_selected_note_id)
        if not note:
            return
        self._extract_flashcards_clicked(note, getattr(self, "nk_fc_btn", getattr(self, "nk_more_btn", None)))

    # -----------------------------------------------------------------
    # FLASHCARD ESAME (PILASTRO FLOWSTUDY - SCHEDA DEDICATA)
    # -----------------------------------------------------------------
    def _build_flowstudy_flashcards_page(self) -> QWidget:
        page, layout = self._make_page("🃏 Flashcard Esame", "Ripasso attivo e interrogazione sui concetti chiave estratti dalle tue sbobine.")
        layout.insertWidget(0, self._build_back_to_notebook_bar(), 0, Qt.AlignmentFlag.AlignLeft)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self.fc_search = QLineEdit()
        self.fc_search.setPlaceholderText("🔍 Cerca nelle flashcard d'esame...")
        self.fc_search.setMinimumHeight(36)
        self.fc_search.textChanged.connect(self._refresh_flashcards_page)
        toolbar.addWidget(self.fc_search, 1)

        self.fc_profile_filter = QComboBox()
        self.fc_profile_filter.addItems(["Tutti i profili", "Alessandro", "Giada"])
        self.fc_profile_filter.setMinimumHeight(36)
        self.fc_profile_filter.currentIndexChanged.connect(self._refresh_flashcards_page)
        toolbar.addWidget(self.fc_profile_filter)

        self.fc_due_only_btn = _make_button("📅 Da ripassare oggi (0)", "ghost")
        self.fc_due_only_btn.setCheckable(True)
        self.fc_due_only_btn.setMinimumHeight(36)
        self.fc_due_only_btn.setToolTip("Mostra solo le flashcard in scadenza oggi (algoritmo SM-2)")
        self.fc_due_only_btn.toggled.connect(self._refresh_flashcards_page)
        toolbar.addWidget(self.fc_due_only_btn)

        layout.addLayout(toolbar)

        self.fc_shimmer_banner = ShimmerStatusBanner(
            theme_key=self._current_theme,
            palette=self._active_palette(),
            is_dark=self._active_is_dark(),
            parent=page,
        )
        layout.addWidget(self.fc_shimmer_banner, 0)

        self.fc_list = ScrollList("Nessuna flashcard d'esame presente. Creala da un appunto cliccando '🧠 Flashcard'.")
        layout.addWidget(self.fc_list, 1)
        return page

    def _refresh_flashcards_page(self):
        if not hasattr(self, "fc_list"):
            return
        from datetime import date as _date
        today_str = _date.today().isoformat()
        query = self.fc_search.text().strip().lower() if hasattr(self, "fc_search") else ""
        prof = self.fc_profile_filter.currentText().strip() if hasattr(self, "fc_profile_filter") else "Tutti i profili"

        all_fc = db.get_all_study_notes(note_type="Flashcard")
        if prof != "Tutti i profili":
            all_fc = [f for f in all_fc if (f.get("profile") or "Alessandro") == prof or (prof in (f.get("tags") or ""))]

        due_cnt = sum(
            1 for f in all_fc
            if not (f.get("sr_next_review") or "").strip() or (f.get("sr_next_review") or "")[:10] <= today_str
        )
        if hasattr(self, "fc_due_only_btn"):
            self.fc_due_only_btn.setText(f"📅 Da ripassare oggi ({due_cnt})")

        if hasattr(self, "fc_due_only_btn") and self.fc_due_only_btn.isChecked():
            all_fc = [
                f for f in all_fc
                if not (f.get("sr_next_review") or "").strip() or (f.get("sr_next_review") or "")[:10] <= today_str
            ]

        if query:
            all_fc = [
                f for f in all_fc
                if query in (f.get("title") or "").lower()
                or query in (f.get("content_markdown") or "").lower()
                or query in (f.get("tags") or "").lower()
            ]

        # Ordina: prima quelle da ripassare oggi, poi per data di ripasso più vicina
        all_fc.sort(
            key=lambda f: (
                0 if (not (f.get("sr_next_review") or "").strip() or (f.get("sr_next_review") or "")[:10] <= today_str) else 1,
                (f.get("sr_next_review") or "0000-00-00")[:10],
            )
        )

        self.fc_list.clear()
        if not all_fc:
            empty_msg = (
                "🎉 Tutte le flashcard di oggi sono state ripassate!"
                if (hasattr(self, "fc_due_only_btn") and self.fc_due_only_btn.isChecked())
                else "Nessuna flashcard trovata con i filtri attuali."
            )
            self.fc_list.show_empty(empty_msg)
            return

        for fc in all_fc:
            self.fc_list.add_card(self._make_flashcard_study_card(fc))

    def _on_flashcard_sm2_rated(self, fid: int, quality: int):
        db.review_flashcard_sm2(int(fid), int(quality))
        self._refresh_flashcards_page()

    def _make_flashcard_study_card(self, fc: Dict) -> QFrame:
        from datetime import date as _date
        card, layout = _make_card()
        fc_id = fc.get("id")
        title = fc.get("title") or "Domanda d'esame"
        q_text = title.replace("Flashcard:", "").strip()
        content = fc.get("content_markdown") or ""

        ans_text = content
        if "**Domanda:**" in content and "**Risposta:**" in content:
            parts = content.split("**Risposta:**", 1)
            q_part = parts[0].replace("**Domanda:**", "").strip()
            if q_part:
                q_text = q_part
            if len(parts) > 1:
                ans_text = parts[1].strip()

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(_make_label("🃏 Flashcard", "Badge"))
        subj = fc.get("subject") or "Generale"
        top = fc.get("topic") or "Generale"
        if subj != "Generale":
            meta_row.addWidget(_make_label(f"📚 {subj}", "BadgeMuted"))
        if top != "Generale":
            meta_row.addWidget(_make_label(f"🏷️ {top}", "BadgeMuted"))

        # Badge stato Spaced Repetition (SM-2)
        next_rev = (fc.get("sr_next_review") or "").strip()[:10]
        reps = int(fc.get("sr_repetitions") or 0)
        today_str = _date.today().isoformat()
        if not next_rev and reps == 0:
            sr_badge = _make_label("🆕 Nuova", "BadgeMuted")
        elif not next_rev or next_rev <= today_str:
            sr_badge = _make_label("🔥 Da ripassare", "Badge")
        else:
            try:
                delta_days = (_date.fromisoformat(next_rev) - _date.today()).days
                sr_badge = _make_label(f"✅ Tra {delta_days}g", "BadgeMuted")
            except Exception:
                sr_badge = _make_label(f"✅ {next_rev}", "BadgeMuted")
        meta_row.addWidget(sr_badge)
        meta_row.addStretch(1)

        del_btn = _make_button("🗑️", "danger")
        del_btn.setToolTip("Elimina flashcard")
        del_btn.clicked.connect(lambda _c=False, fid=fc_id: self._delete_flashcard_from_page(fid))
        meta_row.addWidget(del_btn)
        layout.addLayout(meta_row)

        q_label = QLabel(f"<b>Domanda:</b> {q_text}")
        q_label.setWordWrap(True)
        q_label.setStyleSheet("color: #38BDF8; font-size: 13.5px; font-weight: 600; margin-top: 4px;")
        layout.addWidget(q_label)

        ans_frame = QFrame()
        ans_frame.setStyleSheet("background-color: #131722; border: 1px dashed #334155; border-radius: 6px; padding: 8px;")
        ans_layout = QVBoxLayout(ans_frame)
        ans_layout.setSpacing(8)
        ans_label = QLabel(ans_text)
        ans_label.setWordWrap(True)
        ans_label.setStyleSheet("color: #E2E8F0; font-size: 12.5px; line-height: 1.4;")
        ans_layout.addWidget(ans_label)

        # Valutazione SM-2 (Anki-style)
        rate_hint = QLabel("Quanto bene la ricordavi? (aggiorna la pianificazione SM-2)")
        rate_hint.setWordWrap(True)
        rate_hint.setStyleSheet("color: #94A3B8; font-size: 11px; border: none; padding-top: 4px;")
        ans_layout.addWidget(rate_hint)

        rate_row = QHBoxLayout()
        rate_row.setSpacing(6)
        for lbl_txt, q_val, tip in (
            ("🔁 Ripeti (1g)", 1, "Non ricordata: ripeti domani"),
            ("🟠 Difficile", 3, "Ricordata con fatica"),
            ("🟢 Bene", 4, "Ricordata correttamente"),
            ("⚡ Facile", 5, "Ricordata subito: intervallo lungo"),
        ):
            r_btn = _make_button(lbl_txt, "ghost")
            r_btn.setToolTip(tip)
            r_btn.setMinimumHeight(30)
            r_btn.clicked.connect(lambda _c=False, fid=fc_id, q=q_val: self._on_flashcard_sm2_rated(fid, q))
            rate_row.addWidget(r_btn)
        ans_layout.addLayout(rate_row)

        ans_frame.hide()
        layout.addWidget(ans_frame)

        toggle_btn = _make_button("👁️ Mostra Risposta")
        def _toggle(_checked=False, f=ans_frame, b=toggle_btn):
            if f.isVisible():
                f.hide()
                b.setText("👁️ Mostra Risposta")
            else:
                f.show()
                b.setText("🙈 Nascondi Risposta")
        toggle_btn.clicked.connect(_toggle)
        layout.addWidget(toggle_btn)

        return card

    def _delete_flashcard_from_page(self, fid: int):
        db.delete_study_note(fid)
        self._refresh_flashcards_page()

    # -----------------------------------------------------------------
    # GRAFO CONCETTUALE (PILASTRO FLOWSTUDY - OBSIDIAN STYLE)
    # -----------------------------------------------------------------
    def _build_flowstudy_graph_page(self) -> QWidget:
        page, layout = self._make_page("🕸️ Grafo Concettuale", "Visualizzazione delle relazioni tra materie, argomenti, formule e sbobine (Obsidian Style).")
        layout.insertWidget(0, self._build_back_to_notebook_bar(), 0, Qt.AlignmentFlag.AlignLeft)

        self.graph_widget = KnowledgeGraphWidget(on_node_click=self._on_graph_node_clicked)
        layout.addWidget(self.graph_widget, 1)
        return page

    def _on_graph_node_clicked(self, note_id: int):
        """Quando si clicca un nodo nel Grafo, passa al Notekeeper e carica la nota nell'editor."""
        self.pages.setCurrentIndex(1)
        if 1 in self.nav_buttons_by_page:
            self.nav_buttons_by_page[1].setChecked(True)
        self._refresh_notekeeper()
        self._load_note_into_nk_editor(note_id)

    def _filtered_notes(self) -> List[Dict]:
        return db.get_notes()

    def _refresh_notes(self):
        self._refresh_notekeeper()

    def _make_note_card(self, n: Dict) -> QFrame:
        card, layout = _make_card()
        note_id = n.get("id")
        note_type = (n.get("note_type") or "").strip()
        is_quick_note = (note_type == "Appunto Rapido" or "rapido" in note_type.lower())

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(_make_label(_format_timestamp(n.get("created_at")), "CardMeta"))

        if is_quick_note:
            meta_row.addWidget(_make_label("⚡ Appunto", "BadgeQuickNote"))
        elif note_type:
            badge_text = "🎙️ Sbobina" if note_type.lower() == "sbobina" else note_type
            meta_row.addWidget(_make_label(badge_text, "Badge"))

        if n.get("tags"):
            raw_tags = str(n["tags"])
            # Normalizzazione retrocompatibile tag per visualizzazione ("Profilo: Lei" -> "Profilo: Giada")
            norm_tags = raw_tags.replace("Profilo: Lei", "Profilo: Giada")
            norm_tokens = [(t or "").strip() for t in norm_tags.split(",") if (t or "").strip()]
            norm_tokens = ["Giada" if t in ("Lei", "Profilo: Lei") else t for t in norm_tokens]
            display_tags = ", ".join(norm_tokens)
            meta_row.addWidget(_make_label(display_tags, "BadgeMuted"))
        meta_row.addStretch(1)

        content = n.get("content_markdown") or ""

        copy_btn = _make_button("Copia")
        copy_btn.clicked.connect(lambda _c=False, s=content: self._copy_to_clipboard(s))
        meta_row.addWidget(copy_btn)

        # Il pulsante Flashcard compare solo su Sbobine o Note madri (mai su Appunti Rapidi o Flashcard)
        if not is_quick_note and note_type != "Flashcard":
            flashcard_btn = _make_button("🧠 Flashcard")
            flashcard_btn.clicked.connect(lambda _c=False, note_dict=n, btn=flashcard_btn: self._extract_flashcards_clicked(note_dict, btn))
            meta_row.addWidget(flashcard_btn)

        export_single_btn = _make_button("Esporta ▾")
        export_single_btn.clicked.connect(lambda _c=False, note_dict=n, btn=export_single_btn: self._show_export_single_menu(note_dict, btn))
        meta_row.addWidget(export_single_btn)

        # Gestione anteprima compatta ed espansione su richiesta (solo per Sbobine o Note lunghe, NON per Appunti Rapidi)
        if not is_quick_note:
            is_long = len(content) > 280
            preview_text = (content[:280].rstrip() + "...") if is_long else content
            body_label = _make_label(preview_text, "CardBody", wrap=True)

            if is_long:
                expand_btn = _make_button("Espandi ▼")
                is_expanded = [False]

                def toggle_expand(b=expand_btn, lbl=body_label, full=content, prev=preview_text, state=is_expanded):
                    state[0] = not state[0]
                    if state[0]:
                        lbl.setText(full)
                        b.setText("Comprimi ▲")
                    else:
                        lbl.setText(prev)
                        b.setText("Espandi ▼")

                expand_btn.clicked.connect(toggle_expand)
                meta_row.addWidget(expand_btn)
        else:
            # Per Appunti Rapidi: mostra direttamente il testo completo in formato compatto
            body_label = _make_label(content, "CardBody", wrap=True)

        del_btn = _make_button("Elimina", "danger")
        del_btn.clicked.connect(lambda _c=False, nid=note_id: self._delete_note(nid))
        meta_row.addWidget(del_btn)
        layout.addLayout(meta_row)

        if n.get("title") and n.get("title") != "Appunto Rapido" and n.get("title") != (content or "").strip():
            layout.addWidget(_make_label(n["title"], "CardTitle", wrap=True))
        layout.addWidget(body_label)

        # Raggruppamento gerarchico flashcard collegate sotto la sbobina madre (solo per Sbobine / Note di studio, escluse Appunti Rapidi)
        if not is_quick_note:
            flashcards = db.get_flashcards_for_note(note_id, n.get("title", ""))
            if flashcards:
                fc_count = len(flashcards)
                fc_toggle_btn = QPushButton(f"🗂️ Flashcard collegate ({fc_count}) ▾")
                fc_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                fc_toggle_btn.setStyleSheet(
                    "QPushButton { background-color: #161D2B; color: #38BDF8; border: 1px solid #1E293B; border-radius: 6px; padding: 6px 12px; font-weight: 600; font-size: 11.5px; text-align: left; }"
                    "QPushButton:hover { background-color: #1E293B; color: #7DD3FC; border-color: #38BDF8; }"
                )
                layout.addWidget(fc_toggle_btn)

                fc_container = QWidget()
                fc_layout = QVBoxLayout(fc_container)
                fc_layout.setContentsMargins(4, 4, 4, 4)
                fc_layout.setSpacing(6)
                fc_container.hide()

                def make_toggle_fc_container(container=fc_container, btn=fc_toggle_btn, cnt=fc_count):
                    def _toggle():
                        if container.isVisible():
                            container.hide()
                            btn.setText(f"🗂️ Flashcard collegate ({cnt}) ▾")
                        else:
                            container.show()
                            btn.setText(f"🗂️ Flashcard collegate ({cnt}) ▴")
                    return _toggle

                fc_toggle_btn.clicked.connect(make_toggle_fc_container())

                for fc in flashcards:
                    fc_content = fc.get("content_markdown") or ""
                    q_text = ""
                    a_text = ""
                    m = re.search(r'\*\*Domanda:\*\*\s*(.*?)\s*\*\*Risposta:\*\*\s*(.*)', fc_content, re.DOTALL | re.IGNORECASE)
                    if not m:
                        m = re.search(r'\*\*D:\*\*\s*(.*?)\s*\*\*R:\*\*\s*(.*)', fc_content, re.DOTALL | re.IGNORECASE)
                    if m:
                        q_text = m.group(1).strip()
                        a_text = m.group(2).strip()
                    else:
                        q_text = fc.get("title", "").replace("Flashcard:", "").strip() or "Domanda d'esame"
                        a_text = fc_content.strip()

                    fc_card = QFrame()
                    fc_card.setStyleSheet(
                        "QFrame { background-color: #0F141F; border: 1px solid #1E293B; border-radius: 6px; padding: 6px 10px; }"
                    )
                    fc_card_layout = QVBoxLayout(fc_card)
                    fc_card_layout.setContentsMargins(8, 6, 8, 6)
                    fc_card_layout.setSpacing(4)

                    q_row = QHBoxLayout()
                    q_label = QLabel(f"❓ {q_text}")
                    q_label.setWordWrap(True)
                    q_label.setStyleSheet("color: #F8FAFC; font-size: 12px; font-weight: bold;")
                    q_row.addWidget(q_label, 1)

                    ans_btn = _make_button("Mostra Risposta")
                    ans_btn.setMinimumHeight(24)
                    ans_btn.setStyleSheet(
                        "QPushButton { background-color: #1E293B; color: #38BDF8; border: 1px solid #334155; border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 500; }"
                        "QPushButton:hover { background-color: #283548; color: #7DD3FC; }"
                    )

                    ans_label = QLabel(a_text)
                    ans_label.setWordWrap(True)
                    ans_label.setStyleSheet(
                        "background-color: #162032; color: #CBD5E1; border-left: 3px solid #10B981; padding: 6px 10px; border-radius: 4px; font-size: 11.5px; margin-top: 4px;"
                    )
                    ans_label.hide()

                    def make_ans_toggle(lbl=ans_label, b=ans_btn):
                        def _toggle():
                            if lbl.isVisible():
                                lbl.hide()
                                b.setText("Mostra Risposta")
                            else:
                                lbl.show()
                                b.setText("Nascondi Risposta")
                        return _toggle

                    ans_btn.clicked.connect(make_ans_toggle())
                    q_row.addWidget(ans_btn)

                    del_fc_btn = QPushButton("✕")
                    del_fc_btn.setFixedSize(22, 22)
                    del_fc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    del_fc_btn.setToolTip("Elimina questa flashcard")
                    del_fc_btn.setStyleSheet(
                        "QPushButton { background-color: transparent; color: #EF4444; border: 1px solid #7F1D1D; border-radius: 4px; font-size: 10px; font-weight: bold; }"
                        "QPushButton:hover { background-color: #7F1D1D; color: #FFFFFF; }"
                    )
                    del_fc_btn.clicked.connect(lambda _c=False, fid=fc["id"]: self._delete_flashcard(fid))
                    q_row.addWidget(del_fc_btn)

                    fc_card_layout.addLayout(q_row)
                    fc_card_layout.addWidget(ans_label)
                    fc_layout.addWidget(fc_card)

                layout.addWidget(fc_container)

        # Barra compatta Collegamenti & Backlink (stile Obsidian)
        links_box = QFrame()
        links_box.setObjectName("NoteLinksBox")
        links_box.setStyleSheet("""
            QFrame#NoteLinksBox {
                background-color: #0E131F;
                border: 1px solid #1E293B;
                border-radius: 6px;
                padding: 4px 8px;
                margin-top: 4px;
            }
        """)
        links_row = QHBoxLayout(links_box)
        links_row.setContentsMargins(6, 4, 6, 4)
        links_row.setSpacing(6)

        lbl_icon = QLabel("🔗 Collegamenti:")
        lbl_icon.setStyleSheet("color: #38BDF8; font-size: 11px; font-weight: bold;")
        links_row.addWidget(lbl_icon)

        note_links = db.get_linked_notes(note_id)
        if note_links:
            for lk in note_links:
                is_out = (lk.get("direction") == "outgoing")
                dir_arrow = "↗" if is_out else "↙"
                type_icon = "🎙️" if (lk.get("note_type") or "").lower() == "sbobina" else "⚡"
                raw_t = (lk.get("title") or "Nota").replace("Sbobina:", "").strip()
                trunc_t = (raw_t[:20] + "…") if len(raw_t) > 20 else raw_t

                pill_btn = QPushButton(f"{dir_arrow} {type_icon} {trunc_t}")
                pill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                dir_label = "Collegamento in uscita" if is_out else "Backlink in entrata"
                pill_btn.setToolTip(
                    f"🔗 [{dir_label}]\n"
                    f"Titolo: {lk.get('title')}\n"
                    f"Tipo: {lk.get('note_type', 'Nota')}\n"
                    f"Motivo: {lk.get('reason') or 'Correlazione concettuale'}\n\n"
                    f"(Clicca per scorrere ed evidenziare la nota)"
                )
                pill_btn.setStyleSheet("""
                    QPushButton {
                        background-color: #162032;
                        color: #7DD3FC;
                        border: 1px solid #0369A1;
                        border-radius: 11px;
                        padding: 2px 9px;
                        font-size: 11px;
                        font-weight: 500;
                    }
                    QPushButton:hover {
                        background-color: #0284C7;
                        color: #FFFFFF;
                        border-color: #38BDF8;
                    }
                """)
                target_nid = lk.get("note_id")
                pill_btn.clicked.connect(lambda _c=False, tid=target_nid: self._scroll_to_and_highlight_note(tid))

                # Menu contestuale tasto destro per eliminare il collegamento
                pill_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                def make_pill_menu(btn=pill_btn, lid=lk["link_id"], note_t=lk.get("title")):
                    def _show_menu(pos):
                        menu = QMenu(self)
                        menu.setStyleSheet("""
                            QMenu {
                                background-color: #1A1F29;
                                color: #F8FAFC;
                                border: 1px solid #2D3545;
                                padding: 4px;
                                border-radius: 6px;
                            }
                            QMenu::item:selected {
                                background-color: #EF4444;
                            }
                        """)
                        del_act = menu.addAction(f"Elimina collegamento con '{note_t[:22]}...'")
                        del_act.triggered.connect(lambda: self._delete_note_link(lid))
                        menu.exec(btn.mapToGlobal(pos))
                    return _show_menu
                pill_btn.customContextMenuRequested.connect(make_pill_menu())
                links_row.addWidget(pill_btn)
        else:
            no_link_lbl = QLabel("Nessuno")
            no_link_lbl.setStyleSheet("color: #64748B; font-size: 11px; font-style: italic;")
            links_row.addWidget(no_link_lbl)

        # Pulsante + Collega manuale
        add_link_btn = QPushButton("+ Collega")
        add_link_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_link_btn.setToolTip("Aggiungi un collegamento manuale verso un'altra nota o sbobina")
        add_link_btn.setStyleSheet("""
            QPushButton {
                background-color: #1E293B;
                color: #94A3B8;
                border: 1px dashed #334155;
                border-radius: 11px;
                padding: 2px 9px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #283548;
                color: #38BDF8;
                border-color: #38BDF8;
            }
        """)
        add_link_btn.clicked.connect(lambda _c=False, nid=note_id, t=n.get("title", ""): self._show_connect_note_dialog(nid, t))
        links_row.addWidget(add_link_btn)

        # Pulsante 🪄 Auto-Link semantico con Qwen
        autolink_btn = QPushButton("🪄 Auto-Link")
        autolink_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        autolink_btn.setToolTip("Cerca e collega automaticamente fino a 3 note correlate con Ollama Qwen")
        autolink_btn.setStyleSheet("""
            QPushButton {
                background-color: #1E293B;
                color: #C084FC;
                border: 1px dashed #6B21A8;
                border-radius: 11px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: #3B0764;
                color: #E9D5FF;
                border-color: #C084FC;
            }
        """)
        autolink_btn.clicked.connect(lambda _c=False, nid=note_id, t=n.get("title", ""), c=content: self._auto_link_single_note(nid, t, c, autolink_btn))
        links_row.addWidget(autolink_btn)

        links_row.addStretch(1)
        layout.addWidget(links_box)

        self._note_cards[note_id] = card
        return card

    def _delete_flashcard(self, flashcard_id: int):
        db.delete_study_note(flashcard_id)
        self._refresh_notes()

    def _delete_note(self, note_id: int):
        db.delete_study_note(note_id)
        self._refresh_notes()
        if hasattr(self, "graph_widget"):
            self.graph_widget.load_data()

    def _delete_note_link(self, link_id: int):
        db.delete_note_link(link_id)
        self._refresh_notes()
        if hasattr(self, "graph_widget"):
            self.graph_widget.load_data()

    def _show_connect_note_dialog(self, source_id: int, source_title: str):
        dlg = ConnectNoteDialog(self, source_id, source_title)
        if dlg.exec():
            self._refresh_notes()
            if hasattr(self, "graph_widget"):
                self.graph_widget.load_data()

    def _start_autolinking(self, note_id: int, title: str, content: str, btn: Optional[QPushButton] = None):
        """Avvia l'auto-linking asincrono in background per non bloccare la UI."""
        self._autolink_thread = AutoLinkThread(note_id, title, content)
        def _on_done(nid, count):
            if btn is not None:
                btn.setEnabled(True)
                btn.setText("🪄 Auto-Link")
            if count > 0:
                self._refresh_notes()
                if hasattr(self, "graph_widget"):
                    self.graph_widget.load_data()
        self._autolink_thread.finished.connect(_on_done)
        self._autolink_thread.start()

    def _auto_link_single_note(self, note_id: int, title: str, content: str, btn: QPushButton):
        btn.setEnabled(False)
        btn.setText("⏳ Analisi...")
        self._start_autolinking(note_id, title, content, btn=btn)

    def _set_notes_view_mode(self, mode: int):
        """0 = Vista Quaderno Notekeeper (Pagina 1), 1 = Vista Grafo Concettuale (Pagina 3)."""
        target_page = 3 if mode == 1 else 1
        self.pages.setCurrentIndex(target_page)
        if target_page in getattr(self, "nav_buttons_by_page", {}):
            self.nav_buttons_by_page[target_page].setChecked(True)
        if mode == 1 and hasattr(self, "graph_widget"):
            self.graph_widget.load_data()
        elif mode == 0:
            self._refresh_notekeeper()

    def _on_graph_node_clicked(self, note_id: int):
        """Quando si clicca un nodo nel Grafo, passa al Notekeeper e carica la nota nell'editor."""
        self.pages.setCurrentIndex(1)
        if 1 in getattr(self, "nav_buttons_by_page", {}):
            self.nav_buttons_by_page[1].setChecked(True)
        self._refresh_notekeeper()
        self._load_note_into_nk_editor(note_id)

    def _scroll_to_and_highlight_note(self, target_note_id: int):
        """Passa al Notekeeper e carica la nota nell'editor."""
        self._on_graph_node_clicked(target_note_id)

    def _on_sbobina_clicked(self):
        if self._transcribe_thread and self._transcribe_thread.isRunning():
            QMessageBox.information(self, "Sbobinatura in corso", "Una sbobinatura è già in fase di elaborazione.")
            return

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona file audio o video per sbobinatura",
            "",
            "File Audio e Video (*.mp3 *.m4a *.wav *.ogg *.mp4 *.mov *.mkv *.webm);;File Audio (*.mp3 *.m4a *.wav *.ogg);;File Video (*.mp4 *.mov *.mkv *.webm);;Tutti i file (*.*)"
        )
        if not file_path:
            return

        # Prompt opzionale per contesto e glossario della materia
        subject_context, ok = QInputDialog.getText(
            self,
            "Contesto / Materia della lezione",
            "Inserisci la materia o parole chiave (es. Diritto Sanitario, tirocinio, Legge Gelli-Bianco, colpa generica, imperizia, dolo):"
        )
        if not ok:
            subject_context = ""

        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(False)
            self.sbobina_btn.setText("⏳ In corso...")

        # Mostra barra di avanzamento e resetta stato
        self.sbobina_status_label.setText("Inizializzazione job...")
        self.sbobina_progress_bar.setValue(0)
        self.sbobina_cancel_btn.setEnabled(True)
        self.sbobina_progress_box.show()
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.start(f"Trascrizione audio in corso: {os.path.basename(file_path)}...")

        self._transcribe_thread = AudioTranscribeThread(
            file_path=file_path,
            subject_context=subject_context or "",
            engine=self.engine
        )
        self._transcribe_thread.progress.connect(self._on_sbobina_progress)
        self._transcribe_thread.finished.connect(self._on_sbobina_finished)
        self._transcribe_thread.error.connect(self._on_sbobina_error)
        self._transcribe_thread.cancelled.connect(self._on_sbobina_cancelled)
        self._transcribe_thread.start()

    # -----------------------------------------------------------------
    # REGISTRAZIONE LIVE AUDIO DI SISTEMA (WASAPI) + TRASCRIZIONE EDITABILE
    # -----------------------------------------------------------------
    def _on_live_record_clicked(self):
        if getattr(self, "_live_rec_session", None) is not None and self._live_rec_session.is_running():
            self._stop_live_recording()
            return

        from datetime import datetime
        from core.live_recorder import LiveTranscriptionSession, SOURCE_SYSTEM
        from ui.flownotes_workspace import TabContext

        pane = self._active_nk_pane()
        tab = pane.active_tab()
        can_reuse = bool(
            tab is not None
            and tab.workspace_type == "local"
            and tab.note_id is None
            and pane.editor_body.get_markdown_text().strip() == ""
        )
        if not can_reuse:
            subj = (pane.editor_subject.text().strip() if hasattr(pane, "editor_subject") else "") or "Generale"
            prof = (pane.editor_profile.currentText().strip() if hasattr(pane, "editor_profile") else "") or "Alessandro"
            live_title = f"Sbobina Live — {datetime.now().strftime('%d/%m %H:%M')}"
            new_tab = TabContext(
                workspace_type="local",
                title=live_title,
                note_type="sbobina",
                subject=subj,
                topic=subj,
                profile=prof,
                is_new_empty=False,
            )
            pane.open_tab(new_tab)
            tab = new_tab
        else:
            if not pane.editor_title.text().strip():
                pane.editor_title.setText(f"Sbobina Live — {datetime.now().strftime('%d/%m %H:%M')}")
            idx_t = pane.editor_type.findText("sbobina", Qt.MatchFlag.MatchFixedString)
            if idx_t >= 0:
                pane.editor_type.setCurrentIndex(idx_t)

        if pane.editor_body.is_studio_view:
            pane.editor_body.set_studio_view(False)

        if tab.note_id is None:
            title_val = pane.editor_title.text().strip() or tab.title or "Sbobina Live"
            prof_val = pane.editor_profile.currentText().strip() or tab.profile or "Alessandro"
            subj_val = pane.editor_subject.text().strip() or tab.subject or "Generale"
            top_val = pane.editor_topic.text().strip() or tab.topic or subj_val
            new_id = db.add_study_note(
                title=title_val,
                content_markdown=pane.editor_body.get_markdown_text(),
                profile=prof_val,
                subject=subj_val,
                topic=top_val,
                note_type="sbobina",
            )
            tab.note_id = new_id
            tab.title = title_val
            tab.is_dirty = False
            self._nk_selected_note_id = new_id
            if hasattr(self, "nk_tree"):
                self._refresh_notekeeper()

        pane.audio_bar.unload()
        if not getattr(pane, "_live_bar_wired", False):
            pane._live_bar_wired = True
            pane.live_record_bar.pauseToggled.connect(self._on_live_record_pause_toggled)
            pane.live_record_bar.stopRequested.connect(self._stop_live_recording)
            pane.live_record_bar.markerRequested.connect(self._on_live_record_marker_clicked)
            pane.live_record_bar.sourceSelected.connect(self._on_live_record_source_selected)
            pane.live_record_bar.autoScrollToggled.connect(pane.editor_body.set_live_autoscroll)
            pane.live_record_bar.diarizationToggled.connect(self._on_live_record_diarize_toggled)

        self._live_rec_pane = pane
        self._live_rec_tab_id = tab.tab_id
        self._live_rec_note_id = tab.note_id

        pane.editor_body.set_live_session_active(True)
        pane.editor_body.set_live_autoscroll(True)
        pane.live_record_bar.start_visual_session(SOURCE_SYSTEM)
        pane.set_recording_target(tab.tab_id, tab.note_id)
        if hasattr(self, "nk_tree"):
            self._refresh_notekeeper()
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_live_recording_active(True)

        sess = LiveTranscriptionSession(engine=self.engine, source_mode=SOURCE_SYSTEM, parent=self)
        target_tab_id = tab.tab_id
        sess.levelUpdated.connect(pane.live_record_bar.update_telemetry, Qt.ConnectionType.QueuedConnection)
        sess.statusChanged.connect(pane.live_record_bar.set_status_text, Qt.ConnectionType.QueuedConnection)
        sess.segmentDiarizedReady.connect(
            lambda s_ms, _e_ms, txt, cont, new_p, spk, p=pane, tid=target_tab_id: p.append_live_segment_to_tab(
                tid, s_ms, txt, continued=cont, new_paragraph=new_p, speaker=spk
            ),
            Qt.ConnectionType.QueuedConnection,
        )
        sess.recordingStopped.connect(self._on_live_recording_stopped, Qt.ConnectionType.QueuedConnection)
        sess.errorOccurred.connect(self._on_live_recording_error, Qt.ConnectionType.QueuedConnection)
        self._live_rec_session = sess
        sess.start()

    def _on_live_record_pause_toggled(self, paused: bool):
        if getattr(self, "_live_rec_session", None) is not None:
            self._live_rec_session.set_paused(bool(paused))

    def _on_live_record_diarize_toggled(self, enabled: bool):
        if getattr(self, "_live_rec_session", None) is not None:
            self._live_rec_session.set_diarization_enabled(bool(enabled))

    def _on_nk_speaker_renamed(self, old_label: str, new_label: str):
        if getattr(self, "_live_rec_session", None) is not None:
            self._live_rec_session.rename_speaker(old_label, new_label)

    def _on_live_record_source_changed(self, source_mode: str):
        if getattr(self, "_live_rec_session", None) is not None:
            self._live_rec_session.switch_source(source_mode)

    def _on_live_record_source_selected(self, source_mode: str, target_pid: int, app_name: str):
        if getattr(self, "_live_rec_session", None) is not None:
            self._live_rec_session.switch_source(
                source_mode,
                target_pid=(int(target_pid) if target_pid else None),
                target_app_name=app_name,
            )

    def _on_live_record_marker_clicked(self):
        pane = self._live_rec_pane or self._active_nk_pane()
        if getattr(self, "_live_rec_session", None) is not None and pane is not None:
            pane.editor_body.insert_live_timestamp_marker(self._live_rec_session.elapsed_ms())

    def _stop_live_recording(self):
        sess = getattr(self, "_live_rec_session", None)
        pane = getattr(self, "_live_rec_pane", None)
        if pane is not None:
            pane.live_record_bar.btn_stop.setEnabled(False)
            pane.live_record_bar.set_status_text("Salvataggio audio...")
        if sess is not None:
            sess.stop()

    def _on_live_recording_stopped(self, wav_path: str, segments: list, duration_ms: int):
        _ = duration_ms
        pane = getattr(self, "_live_rec_pane", None)
        tab_id = getattr(self, "_live_rec_tab_id", None)
        note_id = getattr(self, "_live_rec_note_id", None)
        self._live_rec_session = None
        self._live_rec_pane = None
        self._live_rec_tab_id = None
        self._live_rec_note_id = None

        if pane is not None:
            pane.set_recording_target(None, None)
            pane.editor_body.set_live_session_active(False)
            pane.live_record_bar.stop_visual_session()
        if hasattr(self, "nk_ribbon"):
            self.nk_ribbon.set_live_recording_active(False)

        # Persiste il testo corrente (incluse tutte le modifiche manuali fatte in diretta)
        target_tab = None
        if pane is not None and tab_id:
            target_tab = next((t for t in pane.tabs if t.tab_id == tab_id), None)
        if pane is not None and target_tab is not None:
            if pane.active_tab() is target_tab:
                md_final = pane.editor_body.get_markdown_text()
                title_final = pane.editor_title.text().strip() or target_tab.title or "Sbobina Live"
                prof_final = pane.editor_profile.currentText().strip() or target_tab.profile or "Alessandro"
                subj_final = pane.editor_subject.text().strip() or target_tab.subject or "Generale"
                top_final = pane.editor_topic.text().strip() or target_tab.topic or subj_final
            else:
                md_final = target_tab.content_markdown or ""
                title_final = target_tab.title or "Sbobina Live"
                prof_final = target_tab.profile or "Alessandro"
                subj_final = target_tab.subject or "Generale"
                top_final = target_tab.topic or subj_final
            if note_id is not None:
                try:
                    db.update_study_note(
                        note_id,
                        title_final,
                        md_final,
                        prof_final,
                        subj_final,
                        top_final,
                        "sbobina",
                    )
                    target_tab.is_dirty = False
                    if pane.active_tab() is target_tab:
                        pane.set_autosave_badge(True)
                except Exception:
                    pass

        if wav_path and os.path.exists(wav_path) and note_id is not None:
            try:
                archived_rel = archive_audio_for_note(note_id, wav_path)
                if archived_rel:
                    db.update_study_note_audio_path(note_id, archived_rel)
                    save_note_audio_sync(note_id, archived_rel, segments or [])
                    abs_audio = resolve_audio_path(archived_rel)
                    if pane is not None and target_tab is not None and pane.active_tab() is target_tab:
                        pane.editor_body.set_audio_sync_data(segments or [])
                        pane.audio_bar.load_audio(abs_audio)
                        pane.sbobina_timeline.rebuild_entries()
                        pane._sync_sbobina_timeline_visibility()
            except Exception as exc:
                print(f"[FlowLocal LiveRecord] Avviso salvataggio audio sync: {exc}")
            finally:
                try:
                    if os.path.exists(wav_path):
                        os.remove(wav_path)
                except Exception:
                    pass

        self._refresh_notes()
        if hasattr(self, "nk_tree"):
            self._refresh_notekeeper()

    def _on_live_recording_error(self, err_msg: str):
        pane = getattr(self, "_live_rec_pane", None)
        if pane is not None:
            pane.live_record_bar.set_status_text("Avviso audio")
        if hasattr(self, "nk_ribbon") and getattr(self, "_live_rec_session", None) is None:
            self.nk_ribbon.set_live_recording_active(False)
        if err_msg:
            QMessageBox.warning(self, "Registrazione Live Audio", err_msg)

    def _on_sbobina_progress(self, msg: str, percent: int = -1):
        self.sbobina_status_label.setText(msg)
        if hasattr(self, "nk_ai_shimmer_banner") and self.nk_ai_shimmer_banner.isVisible():
            self.nk_ai_shimmer_banner.update_message(msg)
        if percent >= 0:
            self.sbobina_progress_bar.setValue(percent)
            if getattr(self, "sbobina_btn", None) is not None:
                self.sbobina_btn.setText(f"⏳ {percent}%")
        elif getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setText("⏳ In corso...")

    def _on_cancel_sbobina_clicked(self):
        if self._transcribe_thread and self._transcribe_thread.isRunning():
            self.sbobina_status_label.setText("Annullamento sbobinatura in corso...")
            self.sbobina_cancel_btn.setEnabled(False)
            self._transcribe_thread.cancel()
        if self._import_thread and self._import_thread.isRunning():
            self.sbobina_status_label.setText("Annullamento importazione slide in corso...")
            self.sbobina_cancel_btn.setEnabled(False)
            try:
                self._import_thread.terminate()
            except Exception:
                pass
            self.sbobina_progress_box.hide()
            if hasattr(self, "import_slide_btn"):
                self.import_slide_btn.setEnabled(True)
        if self._cloud_queue_thread and self._cloud_queue_thread.isRunning():
            self.sbobina_status_label.setText("Annullamento coda cloud in corso...")
            self.sbobina_cancel_btn.setEnabled(False)
            self._cloud_queue_thread.cancel()

    # -----------------------------------------------------------------
    # GESTORE CODA CLOUD CONTROLLATA (ANTI-LAG GAMING)
    # -----------------------------------------------------------------
    def _poll_cloud_queue(self):
        """Timer 10s: aggiorna il badge della coda cloud (sola lettura disco, zero CPU/GPU)."""
        try:
            count = self.cloud_sync.get_pending_count()
            if hasattr(self, "cloud_badge"):
                is_queue_running = bool(self._cloud_queue_thread and self._cloud_queue_thread.isRunning())
                if count > 0:
                    self.cloud_badge.setText(f"☁️ Coda Cloud ({count} in attesa)")
                    self.cloud_badge.setProperty("pending", True)
                    self.cloud_badge.style().unpolish(self.cloud_badge)
                    self.cloud_badge.style().polish(self.cloud_badge)
                    is_busy = is_queue_running or bool(self._transcribe_thread and self._transcribe_thread.isRunning())
                    self.cloud_process_btn.setVisible(True)
                    self.cloud_process_btn.setEnabled(not is_busy)
                else:
                    self.cloud_badge.setText("☁️ Coda Cloud (0)")
                    self.cloud_badge.setProperty("pending", False)
                    self.cloud_badge.style().unpolish(self.cloud_badge)
                    self.cloud_badge.style().polish(self.cloud_badge)
                    if not is_queue_running:
                        self.cloud_process_btn.setEnabled(False)
                        self.cloud_process_btn.setVisible(False)
        except Exception:
            pass

    def _on_process_cloud_queue_clicked(self):
        """Avvia l'elaborazione manuale sequenziale dei file in inbox_audio/."""
        if (self._cloud_queue_thread and self._cloud_queue_thread.isRunning()) or (
            self._transcribe_thread and self._transcribe_thread.isRunning()
        ):
            QMessageBox.information(
                self, "Elaborazione in corso", "Un'altra operazione acustica o di coda è già attiva."
            )
            return

        pending = self.cloud_sync.get_pending_queue()
        if not pending:
            QMessageBox.information(
                self,
                "Coda vuota",
                f"Nessun file audio trovato in attesa nella cartella:\n{self.cloud_sync.get_inbox_audio_dir()}",
            )
            return

        total = len(pending)
        reply = QMessageBox.question(
            self,
            "Avvia Elaborazione Coda Cloud",
            f"Trovati {total} file audio in attesa.\n\n"
            f"Verranno sbobinati sequenzialmente con Qwen 3.5, salvati nel DB, "
            f"esportati in PDF/DOCX e archiviati in processed/.\n\n"
            f"Vuoi procedere ora?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        if hasattr(self, "cloud_process_btn"):
            self.cloud_process_btn.setEnabled(False)
            self.cloud_process_btn.setText("⏳ In elaborazione...")
        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(False)

        self.sbobina_status_label.setText(f"Avvio Coda Cloud: 0/{total} completati...")
        self.sbobina_progress_bar.setValue(0)
        self.sbobina_cancel_btn.setEnabled(True)
        self.sbobina_progress_box.show()

        self._cloud_queue_thread = CloudQueueProcessThread(engine=self.engine)
        self._cloud_queue_thread.progress.connect(self._on_cloud_queue_progress)
        self._cloud_queue_thread.finished.connect(self._on_cloud_queue_finished)
        self._cloud_queue_thread.error.connect(self._on_cloud_queue_error)
        self._cloud_queue_thread.cancelled.connect(self._on_cloud_queue_cancelled)
        self._cloud_queue_thread.start()

    def _on_cloud_queue_progress(self, msg: str, percent: int = -1):
        self.sbobina_status_label.setText(msg)
        if percent >= 0:
            self.sbobina_progress_bar.setValue(percent)

    def _on_cloud_queue_finished(self, count: int, results: list):
        self.sbobina_progress_box.hide()
        if hasattr(self, "cloud_process_btn"):
            self.cloud_process_btn.setEnabled(True)
            self.cloud_process_btn.setText("▶️ Elabora Coda")
        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(True)
        self._poll_cloud_queue()
        self._refresh_notes()

        msg = (
            f"Elaborazione completata per {count} lezioni audio dalla Coda Cloud!\n\n"
            f"• Sbobine e Flashcard d'esame registrate nel DB\n"
            f"• File PDF e DOCX esportati in 'outbox_study/'\n"
            f"• Indice 'library.json' aggiornato per la PWA Mobile\n"
            f"• File audio spostati in 'inbox_audio/processed/'"
        )
        QMessageBox.information(self, "Coda Cloud Completata", msg)

    def _on_cloud_queue_error(self, err_msg: str):
        self.sbobina_progress_box.hide()
        if hasattr(self, "cloud_process_btn"):
            self.cloud_process_btn.setEnabled(True)
            self.cloud_process_btn.setText("▶️ Elabora Coda")
        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(True)
        self._poll_cloud_queue()
        QMessageBox.critical(
            self, "Errore Coda Cloud", f"Si è verificato un errore durante l'elaborazione:\n{err_msg}"
        )

    def _on_cloud_queue_cancelled(self):
        self.sbobina_progress_box.hide()
        if hasattr(self, "cloud_process_btn"):
            self.cloud_process_btn.setEnabled(True)
            self.cloud_process_btn.setText("▶️ Elabora Coda")
        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(True)
        self._poll_cloud_queue()
        self._refresh_notes()
        QMessageBox.information(self, "Coda Annullata", "L'elaborazione della coda cloud è stata interrotta.")

    def _on_sync_cloud_clicked(self):
        """Rigenera manualmente outbox_study/library.json."""
        try:
            data = self.cloud_sync.generate_library_json()
            out_path = os.path.join(self.cloud_sync.get_outbox_study_dir(), "library.json")
            total_notes = data["stats"]["total_notes"]
            total_fc = data["stats"]["total_flashcards"]
            QMessageBox.information(
                self,
                "Cloud Sincronizzato",
                f"Indice libreria per PWA Mobile aggiornato con successo!\n\n"
                f"• Percorso: {out_path}\n"
                f"• Note & Sbobine: {total_notes}\n"
                f"• Flashcard: {total_fc}\n\n"
                f"Google Drive Desktop sincronizzerà il file sul cloud.",
            )
        except Exception as e:
            QMessageBox.critical(
                self, "Errore Aggiornamento Cloud", f"Impossibile aggiornare library.json:\n{e}"
            )

    def _on_cloud_folder_clicked(self):
        """Permette di visualizzare o cambiare la cartella sincronizzata da Google Drive."""
        current_dir = self.cloud_sync.get_sync_base_dir()
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Seleziona cartella sincronizzata Google Drive (FlowLocal_Sync)",
            current_dir,
        )
        if chosen and os.path.exists(chosen):
            self.cloud_sync.set_sync_base_dir(chosen)
            self._poll_cloud_queue()
            QMessageBox.information(
                self,
                "Cartella Cloud Impostata",
                f"Cartella principale impostata su:\n{chosen}\n\n"
                f"Sottocartelle verificate:\n"
                f"• inbox_audio/\n"
                f"• inbox_audio/processed/\n"
                f"• outbox_study/",
            )

    def _on_sbobina_cancelled(self):
        self.sbobina_progress_box.hide()
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(True)
            self.sbobina_btn.setText("🎙️ Sbobina File Audio")
        QMessageBox.information(
            self,
            "Sbobinatura Annullata",
            "L'operazione di sbobinatura è stata interrotta con successo."
        )

    def _on_sbobina_finished(self, markdown: str, file_name: str, source_path: str = "", sync_data=None):
        self.sbobina_progress_box.hide()
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(True)
            self.sbobina_btn.setText("🎙️ Sbobina")

        # Salva la sbobina nella tabella study_notes del database
        title = f"Sbobina: {file_name}"
        new_id = db.add_study_note(
            title=title,
            content_markdown=markdown,
            note_type="Sbobina",
            tags=f"Audio, {file_name}"
        )

        # Archivia audio in data/audio_notes/ e salva la mappa timestamp parola-per-parola
        if source_path and os.path.exists(source_path):
            try:
                archived_audio = archive_audio_for_note(new_id, source_path)
                if archived_audio:
                    db.update_study_note_audio_path(new_id, archived_audio)
                    segments = (sync_data or {}).get("segments", []) if isinstance(sync_data, dict) else []
                    save_note_audio_sync(new_id, archived_audio, segments)
            except Exception as sync_err:
                print(f"[FlowLocal Sbobina] Avviso salvataggio audio sync: {sync_err}")

        self._refresh_notes()
        if hasattr(self, "nk_tree"):
            self._refresh_notekeeper()
            self._load_note_into_nk_editor(new_id)
        self._start_autolinking(new_id, title, markdown)

        QMessageBox.information(
            self,
            "Sbobinatura completata",
            f"La lezione di '{file_name}' è stata sbobinata e salvata nelle tue Note con successo!"
        )

    def _on_sbobina_error(self, err_msg: str):
        self.sbobina_progress_box.hide()
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        if getattr(self, "sbobina_btn", None) is not None:
            self.sbobina_btn.setEnabled(True)
            self.sbobina_btn.setText("🎙️ Sbobina File Audio")
        QMessageBox.critical(
            self,
            "Errore Sbobinatura",
            f"Si è verificato un errore durante la sbobinatura dell'audio:\n{err_msg}"
        )

    def _on_import_slide_clicked(self):
        """Apre un selettore file e avvia l'importazione di PDF o immagini con OCR nel Notekeeper."""
        if self._import_thread and self._import_thread.isRunning():
            QMessageBox.information(self, "Importazione in corso", "Un'importazione di slide o documenti è già in fase di elaborazione.")
            return

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Seleziona Slide o Documento PDF",
            "",
            "Documenti e Immagini (*.pdf *.png *.jpg *.jpeg *.webp *.bmp *.txt *.md);;File PDF (*.pdf);;Immagini (*.png *.jpg *.jpeg *.webp *.bmp);;Tutti i file (*.*)"
        )
        if not file_path:
            return

        # Rileva profilo attivo dal selettore
        prof_text = self.nk_profile_combo.currentText().strip() if hasattr(self, "nk_profile_combo") else "Alessandro"
        profile = "Alessandro" if prof_text == "Tutti i profili" else prof_text

        # Rileva materia e argomento correnti dall'albero Notekeeper
        subject = self._nk_current_filter_subject or "Generale"
        topic = self._nk_current_filter_topic or "Generale"

        # Attiva barra di avanzamento
        file_name = os.path.basename(file_path)
        self.sbobina_status_label.setText(f"Inizializzazione importazione: {file_name}...")
        self.sbobina_progress_bar.setValue(0)
        self.sbobina_cancel_btn.setEnabled(True)
        self.sbobina_progress_box.show()
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.start(f"Importazione documento in corso: {file_name}...")
        if hasattr(self, "import_slide_btn"):
            self.import_slide_btn.setEnabled(False)

        self._import_thread = DocumentImportThread(
            file_path=file_path,
            profile=profile,
            subject=subject,
            topic=topic
        )
        self._import_thread.progress.connect(self._on_import_slide_progress)
        self._import_thread.finished.connect(self._on_import_slide_finished)
        self._import_thread.error.connect(self._on_import_slide_error)
        self._import_thread.start()

    def _on_import_slide_progress(self, msg: str, percent: int):
        self.sbobina_status_label.setText(msg)
        if hasattr(self, "nk_ai_shimmer_banner") and self.nk_ai_shimmer_banner.isVisible():
            self.nk_ai_shimmer_banner.update_message(msg)
        if percent >= 0:
            self.sbobina_progress_bar.setValue(percent)

    def _on_import_slide_finished(self, result: dict):
        self.sbobina_progress_box.hide()
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        if hasattr(self, "import_slide_btn"):
            self.import_slide_btn.setEnabled(True)

        self._refresh_notekeeper()
        note_id = result.get("id")
        if note_id:
            self._load_note_into_nk_editor(note_id)

        pages = result.get("pages", 1)
        ocr_pages = result.get("ocr_pages", 0)
        ocr_info = f" (di cui {ocr_pages} con OCR)" if ocr_pages > 0 else ""
        QMessageBox.information(
            self,
            "Slide Importate con Successo",
            f"Documento «{result.get('title', 'Slide')}» importato nel Quaderno!\n\n"
            f"• Pagine elaborate: {pages}{ocr_info}\n"
            f"• Materia: {result.get('subject')}\n"
            f"• Argomento: {result.get('topic')}\n"
            f"• Profilo: {result.get('profile')}"
        )

    def _on_import_slide_error(self, err_msg: str):
        self.sbobina_progress_box.hide()
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        if hasattr(self, "import_slide_btn"):
            self.import_slide_btn.setEnabled(True)
        QMessageBox.critical(
            self,
            "Errore Importazione Slide",
            f"Si è verificato un errore durante l'importazione del documento:\n\n{err_msg}"
        )

    def _extract_flashcards_clicked(self, note_dict: Dict, btn: Optional[QPushButton]):
        content = note_dict.get("content_markdown") or ""
        title = note_dict.get("title") or "Sbobina"
        note_id = note_dict.get("id")
        if not content.strip():
            QMessageBox.warning(self, "Nota vuota", "La nota non contiene testo sufficiente per estrarre flashcard.")
            return

        if btn is not None:
            btn.setEnabled(False)
            btn.setText("⏳ Estrazione...")
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.start(f"Generazione flashcard AI da «{title}»...")
        if hasattr(self, "fc_shimmer_banner"):
            self.fc_shimmer_banner.start(f"Estrazione nuove flashcard da «{title}»...")

        self._flashcard_thread = ExtractFlashcardsThread(note_id, content, title)
        self._flashcard_thread.finished.connect(lambda count, t, b=btn: self._on_flashcards_finished(count, t, b))
        self._flashcard_thread.error.connect(lambda err, b=btn: self._on_flashcards_error(err, b))
        self._flashcard_thread.start()

    def _on_flashcards_finished(self, count: int, note_title: str, btn: Optional[QPushButton]):
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        if hasattr(self, "fc_shimmer_banner"):
            self.fc_shimmer_banner.stop()
        if btn is not None:
            btn.setEnabled(True)
            btn.setText("🧠 Flashcard")
        self._refresh_notes()
        if hasattr(self, "_refresh_flashcards_page"):
            self._refresh_flashcards_page()
        QMessageBox.information(
            self,
            "Flashcard Generate",
            f"Sono state create ed estratte con successo {count} flashcard d'esame nel tuo database per '{note_title}'!"
        )

    def _on_flashcards_error(self, err_msg: str, btn: Optional[QPushButton]):
        if hasattr(self, "nk_ai_shimmer_banner"):
            self.nk_ai_shimmer_banner.stop()
        if hasattr(self, "fc_shimmer_banner"):
            self.fc_shimmer_banner.stop()
        if btn is not None:
            btn.setEnabled(True)
            btn.setText("🧠 Flashcard")
        QMessageBox.warning(
            self,
            "Errore Flashcard",
            f"Impossibile generare le flashcard:\n{err_msg}"
        )

    def _show_export_all_menu(self):
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #1A1F29; color: #F8FAFC; border: 1px solid #2D3545; padding: 4px; border-radius: 8px; }"
            "QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 13px; }"
            "QMenu::item:selected { background-color: #0284C7; }"
        )

        md_act = menu.addAction("📄 Markdown (.md)")
        tex_act = menu.addAction("📄 Scarica documento LaTeX (.tex)")
        docx_act = menu.addAction("📘 Documento Word (.docx)")
        pdf_act = menu.addAction("📕 Documento PDF (.pdf)")

        anchor = getattr(self, "nk_more_btn", None)
        pos = anchor.mapToGlobal(anchor.rect().bottomLeft()) if anchor is not None else QCursor.pos()
        chosen = menu.exec(pos)
        if not chosen:
            return
        fmt_map = {md_act: "md", tex_act: "tex", docx_act: "docx", pdf_act: "pdf"}
        self._export_notes_by_format(fmt_map[chosen])

    def _export_notes_by_format(self, fmt: str):
        notes = self._filtered_notes()
        if not notes:
            QMessageBox.information(self, "Esporta note", "Non ci sono note o sbobine da esportare.")
            return

        timestamp = datetime.now().strftime('%Y%m%d_%H%M')
        if fmt == "md":
            default_name = f"FlowLocal_Note_{timestamp}.md"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta tutte le note", default_name, "Markdown (*.md)")
            if path:
                try:
                    export_to_md(notes, path)
                    QMessageBox.information(self, "Esportazione completata", f"Tutte le note sono state esportate in:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in Markdown:\n{e}")

        elif fmt == "tex":
            # Esporta la nota corrente aperta nell'editor (o tutte le filtrate se nessuna è aperta)
            if hasattr(self, "nk_editor_title") and hasattr(self, "nk_editor_body") and (
                getattr(self, "_nk_selected_note_id", None) or self.nk_editor_body.get_markdown_text().strip()
            ):
                cur_title = self.nk_editor_title.text().strip() or "Nota_FlowLocal"
                safe_t = re.sub(r'[\/:*?"<>|]', '_', cur_title)[:40] or "Nota"
                target_data = {
                    "title": cur_title,
                    "profile": self.nk_editor_profile.currentText().strip() or "Alessandro",
                    "subject": self.nk_editor_subject.text().strip() or "Generale",
                    "topic": self.nk_editor_topic.text().strip() or "Generale",
                    "note_type": self.nk_editor_type.currentText().strip() or "appunto",
                    "content_markdown": self.nk_editor_body.get_markdown_text(),
                }
                default_name = f"{safe_t}_{timestamp}.tex"
            else:
                target_data = notes
                default_name = f"FlowLocal_Note_{timestamp}.tex"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta documento LaTeX", default_name, "LaTeX (*.tex)")
            if path:
                try:
                    export_to_tex(target_data, path)
                    QMessageBox.information(self, "Esportazione completata", f"Documento LaTeX esportato in:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in LaTeX:\n{e}")

        elif fmt == "docx":
            default_name = f"FlowLocal_Note_{timestamp}.docx"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta tutte le note", default_name, "Documento Word (*.docx)")
            if path:
                try:
                    export_to_docx(notes, path)
                    QMessageBox.information(self, "Esportazione completata", f"Tutte le note sono state esportate in:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in Word:\n{e}")

        elif fmt == "flownote":
            note_dict = self._collect_active_note_dict_for_send()
            if not note_dict:
                QMessageBox.information(self, "Esporta .flownote", "Apri una nota prima di esportarla come pacchetto .flownote.")
                return
            safe_t = re.sub(r'[\\/:*?"<>|]+', "_", note_dict.get("title") or "Nota")[:45] or "Nota"
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Esporta pacchetto FlowNote (.flownote)",
                f"{safe_t}_{timestamp}.flownote",
                "Pacchetto FlowNote (*.flownote)",
            )
            if path:
                try:
                    me = social_client.current_user() or {}
                    export_note_bundle_to_file(
                        note_dict,
                        path,
                        sender_username=me.get("username", ""),
                        sender_display_name=me.get("display_name", ""),
                    )
                    self.show_toast("Pacchetto .flownote esportato con formattazione e media!", title="FlowNotes", level="success")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione .flownote", str(e))

        elif fmt == "pdf":
            default_name = f"FlowLocal_Note_{timestamp}.pdf"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta tutte le note", default_name, "Documento PDF (*.pdf)")
            if path:
                try:
                    export_to_pdf(notes, path)
                    QMessageBox.information(self, "Esportazione completata", f"Tutte le note sono state esportate in:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in PDF:\n{e}")

    def _show_export_single_menu(self, note_dict: Dict, btn_widget: QWidget):
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #1A1F29; color: #F8FAFC; border: 1px solid #2D3545; padding: 4px; border-radius: 8px; }"
            "QMenu::item { padding: 6px 14px; border-radius: 4px; font-size: 13px; }"
            "QMenu::item:selected { background-color: #0284C7; }"
        )

        md_act = menu.addAction("📄 Markdown (.md)")
        tex_act = menu.addAction("📄 Scarica documento LaTeX (.tex)")
        docx_act = menu.addAction("📘 Documento Word (.docx)")
        pdf_act = menu.addAction("📕 Documento PDF (.pdf)")

        chosen = menu.exec(btn_widget.mapToGlobal(btn_widget.rect().bottomLeft()))
        if not chosen:
            return

        raw_title = (note_dict.get("title") or "Nota").replace("Sbobina: ", "").strip()
        safe_title = re.sub(r'[\/:*?"<>|]', '_', raw_title)[:40] or "Sbobina"
        timestamp = datetime.now().strftime('%Y%m%d_%H%M')

        if chosen == md_act:
            default_name = f"{safe_title}_{timestamp}.md"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta nota", default_name, "Markdown (*.md)")
            if path:
                try:
                    export_to_md(note_dict, path)
                    QMessageBox.information(self, "Esportazione completata", f"Nota esportata in:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in Markdown:\n{e}")

        elif chosen == tex_act:
            default_name = f"{safe_title}_{timestamp}.tex"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta documento LaTeX", default_name, "LaTeX (*.tex)")
            if path:
                try:
                    export_to_tex(note_dict, path)
                    QMessageBox.information(self, "Esportazione completata", f"Documento LaTeX esportato in:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in LaTeX:\n{e}")

        elif chosen == docx_act:
            default_name = f"{safe_title}_{timestamp}.docx"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta nota", default_name, "Documento Word (*.docx)")
            if path:
                try:
                    export_to_docx(note_dict, path)
                    QMessageBox.information(self, "Esportazione completata", f"Nota esportata in Word:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in Word:\n{e}")

        elif chosen == pdf_act:
            default_name = f"{safe_title}_{timestamp}.pdf"
            path, _ = QFileDialog.getSaveFileName(self, "Esporta nota", default_name, "Documento PDF (*.pdf)")
            if path:
                try:
                    export_to_pdf(note_dict, path)
                    QMessageBox.information(self, "Esportazione completata", f"Nota esportata in PDF:\n{path}")
                except Exception as e:
                    QMessageBox.warning(self, "Errore esportazione", f"Impossibile esportare in PDF:\n{e}")

    # -----------------------------------------------------------------
    # 3. DIZIONARIO
    # -----------------------------------------------------------------
    def _build_dictionary_page(self) -> QWidget:
        page, layout = self._make_page(
            "Dizionario & Snippet",
            "Correzioni fonetiche per guidare Whisper e scorciatoie vocali per espandere frasi a latenza zero.",
        )

        # Toggle pill Dizionario / Snippet
        pill_row = QHBoxLayout()
        pill_row.setSpacing(8)
        self.dict_tab_btn = QPushButton("📖 Dizionario")
        self.dict_tab_btn.setObjectName("FilterPill")
        self.dict_tab_btn.setCheckable(True)
        self.dict_tab_btn.setChecked(True)
        self.snippet_tab_btn = QPushButton("⚡ Snippet Vocali")
        self.snippet_tab_btn.setObjectName("FilterPill")
        self.snippet_tab_btn.setCheckable(True)

        self.dict_subtab_group = QButtonGroup(self)
        self.dict_subtab_group.setExclusive(True)
        self.dict_subtab_group.addButton(self.dict_tab_btn, 0)
        self.dict_subtab_group.addButton(self.snippet_tab_btn, 1)

        pill_row.addWidget(self.dict_tab_btn)
        pill_row.addWidget(self.snippet_tab_btn)
        pill_row.addStretch(1)
        layout.addLayout(pill_row)

        self.dict_stack = SlidingStackedWidget(duration_ms=260)

        # --- Sub-tab 0: Dizionario ---
        dict_panel = QWidget()
        dict_layout = QVBoxLayout(dict_panel)
        dict_layout.setContentsMargins(0, 4, 0, 0)
        dict_layout.setSpacing(10)

        form = QHBoxLayout()
        form.setSpacing(10)
        self.dict_alias_input = QLineEdit()
        self.dict_alias_input.setPlaceholderText("Parola errata / alias (es. antigraffiti)")
        self.dict_alias_input.setMinimumHeight(36)
        form.addWidget(self.dict_alias_input, 1)

        arrow = QLabel("→")
        arrow.setStyleSheet("color: #64748B; font-size: 16px;")
        form.addWidget(arrow)

        self.dict_term_input = QLineEdit()
        self.dict_term_input.setPlaceholderText("Parola corretta (es. Antigravity)")
        self.dict_term_input.setMinimumHeight(36)
        self.dict_term_input.returnPressed.connect(self._add_dictionary_rule)
        form.addWidget(self.dict_term_input, 1)

        add_btn = _make_button("Aggiungi", "primary")
        add_btn.clicked.connect(self._add_dictionary_rule)
        form.addWidget(add_btn)
        dict_layout.addLayout(form)

        self.dict_list = ScrollList("Il dizionario è vuoto.")
        dict_layout.addWidget(self.dict_list, 1)
        self.dict_stack.addWidget(dict_panel)

        # --- Sub-tab 1: Snippet Vocali ---
        snip_panel = QWidget()
        snip_layout = QVBoxLayout(snip_panel)
        snip_layout.setContentsMargins(0, 4, 0, 0)
        snip_layout.setSpacing(10)

        snip_top = QHBoxLayout()
        snip_top.setSpacing(10)
        self.snippet_trigger_input = QLineEdit()
        self.snippet_trigger_input.setPlaceholderText("Frase trigger vocale (es. firma cliente)")
        self.snippet_trigger_input.setMinimumHeight(36)
        snip_top.addWidget(self.snippet_trigger_input, 1)

        add_snip_btn = _make_button("Aggiungi Snippet", "primary")
        add_snip_btn.clicked.connect(self._add_snippet_rule)
        snip_top.addWidget(add_snip_btn)
        snip_layout.addLayout(snip_top)

        self.snippet_expansion_input = QTextEdit()
        self.snippet_expansion_input.setPlaceholderText("Testo completo da incollare quando pronunci il trigger...")
        self.snippet_expansion_input.setMinimumHeight(110)
        self.snippet_expansion_input.setMaximumHeight(130)
        snip_layout.addWidget(self.snippet_expansion_input)

        self.snippet_list = ScrollList("Nessuno snippet configurato.")
        snip_layout.addWidget(self.snippet_list, 1)
        self.dict_stack.addWidget(snip_panel)

        self.dict_subtab_group.idClicked.connect(self.dict_stack.setCurrentIndex)
        layout.addWidget(self.dict_stack, 1)
        return page

    def _refresh_dictionary(self):
        items = db.get_all_vocabulary()
        self.dict_list.clear()
        if not items:
            self.dict_list.show_empty()
        else:
            for v in items:
                self.dict_list.add_card(self._make_dictionary_card(v))

        if hasattr(self, "snippet_list"):
            snippets = db.get_all_snippets()
            self.snippet_list.clear()
            if not snippets:
                self.snippet_list.show_empty()
            else:
                for s in snippets:
                    self.snippet_list.add_card(self._make_snippet_card(s))

    def _make_snippet_card(self, s: Dict) -> QFrame:
        card, layout = _make_card()
        row = QHBoxLayout()
        row.setSpacing(10)

        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        text_col.addWidget(_make_label(f"⚡ \"{s['trigger_phrase']}\"", "CardTitle", wrap=True))
        text_col.addWidget(_make_label(s.get("expansion_text") or "", "CardBody", wrap=True))

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        uses = s.get("use_count", 0)
        meta_row.addWidget(_make_label(f"Usato {uses} volte", "BadgeMuted"))
        meta_row.addStretch(1)
        text_col.addLayout(meta_row)
        row.addLayout(text_col, 1)

        del_btn = _make_button("Elimina", "danger")
        del_btn.clicked.connect(lambda _c=False, sid=s["id"]: self._delete_snippet_rule(sid))
        row.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)

        layout.addLayout(row)
        return card

    def _add_snippet_rule(self):
        trigger = self.snippet_trigger_input.text().strip()
        expansion = self.snippet_expansion_input.toPlainText().strip()
        if not trigger:
            self.snippet_trigger_input.setFocus()
            return
        if not expansion:
            self.snippet_expansion_input.setFocus()
            return
        db.add_snippet(trigger, expansion)
        self.snippet_trigger_input.clear()
        self.snippet_expansion_input.clear()
        self.snippet_trigger_input.setFocus()
        self._refresh_dictionary()

    def _delete_snippet_rule(self, snippet_id: int):
        db.delete_snippet(snippet_id)
        self._refresh_dictionary()

    def _make_dictionary_card(self, v: Dict) -> QFrame:
        card, layout = _make_card()
        row = QHBoxLayout()
        row.setSpacing(10)

        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        aliases = (v.get("phonetic_aliases") or "").strip()
        rule = f"{aliases}  →  {v['correct_term']}" if aliases else v["correct_term"]
        text_col.addWidget(_make_label(rule, "CardTitle", wrap=True))

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(_make_label(v.get("category") or "Generale", "BadgeMuted"))
        if not aliases:
            meta_row.addWidget(_make_label("solo glossario", "CardMeta"))
        meta_row.addStretch(1)
        text_col.addLayout(meta_row)
        row.addLayout(text_col, 1)

        del_btn = _make_button("Elimina", "danger")
        del_btn.clicked.connect(lambda _c=False, vid=v["id"]: self._delete_dictionary_rule(vid))
        row.addWidget(del_btn, 0, Qt.AlignmentFlag.AlignTop)

        layout.addLayout(row)
        return card

    def _add_dictionary_rule(self):
        alias = self.dict_alias_input.text().strip()
        term = self.dict_term_input.text().strip()
        if not term:
            self.dict_term_input.setFocus()
            return

        if alias:
            db.learn_vocabulary_pair(alias, term)
        else:
            existing = {v["correct_term"].lower() for v in db.get_all_vocabulary()}
            if term.lower() not in existing:
                db.add_vocabulary(term, "", "Manuale")

        self.dict_alias_input.clear()
        self.dict_term_input.clear()
        self.dict_alias_input.setFocus()
        self._refresh_dictionary()

    def _delete_dictionary_rule(self, vocab_id: int):
        db.delete_vocabulary(vocab_id)
        self._refresh_dictionary()

    # -----------------------------------------------------------------
    # 4. STILI & PROMPT
    # -----------------------------------------------------------------
    def _build_styles_page(self) -> QWidget:
        page, layout = self._make_page(
            "Stili & Impostazioni",
            "Seleziona una modalità, modifica il System Prompt e configura l'audio in dettatura.",
        )

        # Card impostazione rapida Auto-Ducking
        duck_card = QFrame()
        duck_card.setObjectName("Card")
        duck_layout = QHBoxLayout(duck_card)
        duck_layout.setContentsMargins(14, 10, 14, 10)
        duck_layout.setSpacing(10)

        self.styles_auto_duck_chk = QCheckBox(
            "🎵 Abbassa automaticamente la musica durante la dettatura (Auto-Ducking)"
        )
        self.styles_auto_duck_chk.setChecked(audio_ducker.is_enabled())
        self.styles_auto_duck_chk.setCursor(Qt.CursorShape.PointingHandCursor)
        self.styles_auto_duck_chk.setStyleSheet(
            "QCheckBox { font-size: 13px; font-weight: 600; padding: 2px 0px; background: transparent; }"
        )
        self.styles_auto_duck_chk.toggled.connect(lambda checked: audio_ducker.set_enabled(bool(checked)))
        duck_layout.addWidget(self.styles_auto_duck_chk)
        duck_layout.addStretch(1)

        duck_badge = QLabel("Spotify / Browser • 15% fade")
        duck_badge.setObjectName("Badge")
        duck_layout.addWidget(duck_badge)
        layout.addWidget(duck_card)

        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(8)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        for idx, (label, name) in enumerate(MODE_TABS):
            btn = QPushButton(label)
            btn.setObjectName("ModeTab")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, n=name: self._load_mode_prompt(n))
            self.mode_group.addButton(btn, idx)
            tabs_row.addWidget(btn)
            if idx == 0:
                btn.setChecked(True)
        tabs_row.addStretch(1)
        layout.addLayout(tabs_row)

        self.prompt_editor = QTextEdit()
        self.prompt_editor.setAcceptRichText(False)
        self.prompt_editor.setMinimumHeight(110)
        self.prompt_editor.setPlaceholderText("System Prompt della modalità selezionata…")
        self.prompt_editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout.addWidget(self.prompt_editor, 1)

        footer = QHBoxLayout()
        self.prompt_status = _make_label("", "PageSubtitle")
        footer.addWidget(self.prompt_status, 1)
        save_btn = _make_button("Salva Prompt", "primary")
        save_btn.clicked.connect(self._save_mode_prompt)
        footer.addWidget(save_btn)
        layout.addLayout(footer)
        return page

    def _load_mode_prompt(self, mode_name: str):
        self._current_mode_name = mode_name
        style = db.get_style_by_name(mode_name)
        if style:
            self.prompt_editor.setPlainText(style.get("system_prompt") or "")
            self.prompt_status.setText(style.get("display_name") or "")
        else:
            self.prompt_editor.setPlainText("")
            self.prompt_status.setText("Nessuno stile salvato per questa modalità: verrà creato al salvataggio.")

    def _save_mode_prompt(self):
        prompt = self.prompt_editor.toPlainText().strip()
        if not prompt:
            self.prompt_status.setText("Il prompt non può essere vuoto.")
            return

        style = db.get_style_by_name(self._current_mode_name)
        if style:
            db.update_style_prompt(style["id"], prompt, style.get("auto_target_apps") or "")
        else:
            label = next((l for l, n in MODE_TABS if n == self._current_mode_name), self._current_mode_name)
            conn = db._get_connection()
            conn.execute(
                "INSERT INTO llm_styles (name, display_name, description, system_prompt, auto_target_apps, is_active) "
                "VALUES (?, ?, '', ?, '', 0)",
                (self._current_mode_name, label, prompt),
            )
            conn.commit()

        self.prompt_status.setText(f"Salvato · {datetime.now().strftime('%H:%M:%S')}")

    # -----------------------------------------------------------------
    # IMPOSTAZIONI & FLOWTIME (CALENDARIO LOCALE + GOOGLE SYNC + NOTE)
    # -----------------------------------------------------------------
    def _startup_google_calendar_sync(self):
        try:
            from core.calendar_sync import calendar_manager
            if calendar_manager.has_token_file():
                calendar_manager.sync_in_background(force=True)
        except Exception:
            pass

    def _periodic_google_calendar_sync(self):
        try:
            from core.calendar_sync import calendar_manager
            if calendar_manager.has_token_file():
                calendar_manager.sync_in_background(force=False)
        except Exception:
            pass

    def _probe_ollama_worker(self):
        ollama_url = db.get_setting("ollama_base_url", "http://localhost:11434") or "http://localhost:11434"
        ok = is_ollama_available(ollama_url, timeout=0.8)
        self._ollamaProbeSignal.emit(ok)

    def _on_ollama_probe_finished(self, ollama_ok: bool):
        self._ollama_detected = ollama_ok
        self._refresh_ai_onboarding_and_badge()

    def _on_ai_runtime_changed(self, label: str):
        if hasattr(self, "ai_engine_pill") and self.ai_engine_pill is not None:
            self.ai_engine_pill.setText(label)

    def _refresh_ai_onboarding_and_badge(self):
        if hasattr(self, "ai_engine_pill") and self.ai_engine_pill is not None:
            self.ai_engine_pill.setText(get_active_runtime_engine())
        if hasattr(self, "ai_onboarding_card") and self.ai_onboarding_card is not None:
            has_key = bool((db.get_setting("gemini_api_key", "") or "").strip())
            dismissed = (db.get_setting("dismissed_gemini_onboarding", "0") or "0") == "1"
            show_banner = (self._ollama_detected is False) and (not has_key) and (not dismissed)
            self.ai_onboarding_card.setVisible(show_banner)

    def _on_open_gemini_guide_from_hub(self):
        dlg = GeminiKeyGuideDialog(
            parent=self,
            theme_key=self._current_theme,
            reading_mode=self._reading_mode,
        )
        dlg.setStyleSheet(self.styleSheet())
        dlg.exec()

    def _on_open_setup_guide(self):
        dlg = SetupGuideDialog(
            parent=self,
            theme_key=self._current_theme,
            reading_mode=self._reading_mode,
            on_open_settings=lambda tab_idx: self._on_open_settings_clicked(initial_tab=tab_idx),
            on_open_social=lambda: self._on_nav_clicked(9),
            on_open_gemini_guide=self._on_open_gemini_guide_from_hub,
        )
        dlg.exec()
        self._refresh_ai_onboarding_and_badge()
        self._refresh_system_status_pill()

    def _on_dismiss_ai_onboarding(self):
        db.set_setting("dismissed_gemini_onboarding", "1")
        if hasattr(self, "ai_onboarding_card") and self.ai_onboarding_card is not None:
            self.ai_onboarding_card.setVisible(False)

    def _on_open_settings_clicked(self, initial_tab: int = 0):
        dlg = HubSettingsDialog(self, initial_tab=int(initial_tab) if isinstance(initial_tab, int) else 0)
        dlg.exec()
        self._refresh_ai_onboarding_and_badge()
        self._refresh_system_status_pill()

    def _refresh_whats_new_badge(self):
        if not hasattr(self, "whats_new_btn"):
            return
        unread = has_unread_whats_new()
        if unread:
            self.whats_new_btn.setToolTip(f"Novità v{APP_VERSION} disponibili! Clicca per leggere novità, fix e tips")
            self.whats_new_btn.setIcon(get_icon("lightbulb", theme_key=self._current_theme, color="#38BDF8", size=14))
            self.whats_new_btn.setStyleSheet(self._rail_utility_qss(active=True, accent_col="#38BDF8"))
        else:
            self.whats_new_btn.setToolTip("Novità, bug fix e suggerimenti nascosti")
            self.whats_new_btn.setIcon(get_icon("lightbulb", theme_key=self._current_theme, role="subtitle", size=14))
            self.whats_new_btn.setStyleSheet(self._rail_utility_qss())

    def _open_whats_new_dialog(self, initial_filter: str = "all"):
        dlg = WhatsNewDialog(
            parent=self,
            theme_key=self._current_theme,
            reading_mode=self._reading_mode,
            initial_filter=initial_filter if isinstance(initial_filter, str) else "all",
        )
        dlg.exec()
        self._refresh_whats_new_badge()

    def _open_onboarding_wizard(self):
        dlg = OnboardingWizardDialog(
            parent=self,
            theme_key=self._current_theme,
            reading_mode=self._reading_mode,
            on_theme_selected=self._set_theme,
            on_open_settings=lambda tab_idx: self._on_open_settings_clicked(initial_tab=tab_idx),
            on_open_setup_guide=self._on_open_setup_guide,
            ollama_detected=bool(self._ollama_detected),
        )
        dlg.exec()
        self._refresh_system_status_pill()

    def _collect_system_health(self):
        """Raccoglie stato live dei sottosistemi per Status Pill e DiagnosticsDialog."""
        items = []
        extra = {"Tema attivo": self._current_theme, "Modalità lettura": str(self._reading_mode)}
        has_warning = False

        # 1. Motore Acustico / GPU
        gpu_txt = "CUDA GPU attiva" if GPU_AVAILABLE else "Modalità CPU (fallback)"
        whisper_ok = self.engine is not None
        items.append({
            "label": "Motore Acustico (Faster-Whisper)",
            "detail": f"{gpu_txt} · Push-to-Talk: Shift Destro / F8",
            "status": "GPU" if GPU_AVAILABLE else "CPU",
            "level": "success" if whisper_ok else "warning",
        })
        extra["Hardware"] = gpu_txt

        # 2. Motore LLM (Ollama / Gemini)
        gemini_key = bool((db.get_setting("gemini_api_key", "") or "").strip())
        ollama_ok = bool(self._ollama_detected) if self._ollama_detected is not None else False
        runtime_lbl = get_active_runtime_engine() or ("Ollama locale" if ollama_ok else ("Gemini Cloud" if gemini_key else "Non configurato"))
        llm_ok = ollama_ok or gemini_key
        if not llm_ok:
            has_warning = True
        items.append({
            "label": "Motore AI (Raffinamento & Studio)",
            "detail": f"Attivo: {runtime_lbl} · Ollama: {'Online' if ollama_ok else 'Offline'} · Gemini API: {'Configurata' if gemini_key else 'Assente'}",
            "status": "Pronto" if llm_ok else "Da configurare",
            "level": "success" if llm_ok else "warning",
        })
        extra["Motore AI"] = runtime_lbl

        # 3. Google Calendar & Cloud Sync
        cal_expired = False
        cal_connected = False
        try:
            from core.calendar_sync import calendar_manager
            cal_expired = calendar_manager.is_auth_expired()
            cal_connected = calendar_manager.has_token_file()
        except Exception:
            pass

        if cal_expired:
            has_warning = True
            items.append({
                "label": "Google Calendar & Sync",
                "detail": "Sessione OAuth scaduta o revocata (invalid_grant). Riconnetti l'account per riprendere la sincronizzazione.",
                "status": "Scaduto",
                "level": "warning",
                "action": "reconnect_google",
            })
            extra["Google Calendar"] = "Token scaduto (invalid_grant)"
        elif cal_connected:
            items.append({
                "label": "Google Calendar & Sync",
                "detail": "Account Google connesso e sincronizzazione abilitata.",
                "status": "Connesso",
                "level": "success",
            })
            extra["Google Calendar"] = "Connesso"
        else:
            items.append({
                "label": "Google Calendar & Sync",
                "detail": "Nessun account Google connesso (opzionale). Puoi collegarlo in Impostazioni → Google & Gruppi.",
                "status": "Non collegato",
                "level": "info",
            })
            extra["Google Calendar"] = "Non collegato"

        # 4. Database SQLite WAL
        try:
            note_count = len(db.get_notes_by_hierarchy())
            items.append({
                "label": "Database Locale (SQLite WAL)",
                "detail": f"Connessione attiva · {note_count} note archiviate in FlowNotes.",
                "status": "OK",
                "level": "success",
            })
            extra["Note archiviate"] = str(note_count)
        except Exception as exc:
            has_warning = True
            items.append({
                "label": "Database Locale (SQLite WAL)",
                "detail": f"Errore lettura database: {exc}",
                "status": "Errore",
                "level": "error",
            })

        return items, extra, has_warning

    def _refresh_system_status_pill(self):
        if not hasattr(self, "system_status_pill"):
            return
        _, _, has_warning = self._collect_system_health()
        pal = self._active_palette()
        if has_warning:
            dot_col = "#F59E0B"
            tip = "● Avviso — Uno o più servizi richiedono attenzione (clicca per diagnostica)"
        else:
            dot_col = "#10B981"
            mode_lbl = "GPU attiva" if GPU_AVAILABLE else "CPU pronta"
            tip = f"● {mode_lbl} — Tutti i sistemi operativi (clicca per diagnostica e log)"
        self.system_status_pill.setText("●")
        self.system_status_pill.setToolTip(tip)
        hover_bg = pal.get("nav_hover") or "rgba(148, 163, 184, 0.16)"
        self.system_status_pill.setStyleSheet(
            f"QPushButton {{ background-color: transparent; color: {dot_col}; border: 1px solid transparent; "
            f"border-radius: 7px; padding: 0px; font-size: 12px; font-weight: 700; min-height: 25px; max-height: 25px; }}"
            f"QPushButton:hover {{ background-color: {hover_bg}; border-color: {dot_col}; }}"
        )

    def _open_diagnostics_dialog(self):
        items, extra, _ = self._collect_system_health()
        dlg = DiagnosticsDialog(
            parent=self,
            status_items=items,
            diagnostics_extra=extra,
            on_open_google_settings=lambda: self._on_open_settings_clicked(initial_tab=3),
            theme_key=self._current_theme,
            reading_mode=self._reading_mode,
        )
        dlg.exec()
        self._refresh_system_status_pill()

    def _run_startup_health_checks(self):
        """Esegue controlli discreti all'apertura dell'Hub e mostra toast azionabili se necessario."""
        self._refresh_system_status_pill()
        self._refresh_whats_new_badge()

        # 1. Verifica scadenza token Google Calendar (evita errori silenti solo in console)
        try:
            from core.calendar_sync import calendar_manager
            if calendar_manager.is_auth_expired():
                self.show_toast(
                    "La sessione di Google Calendar è scaduta o revocata. Riconnetti l'account per sincronizzare gli eventi.",
                    title="Sessione Google scaduta",
                    level="warning",
                    duration_ms=9000,
                    action_label="Riconnetti",
                    on_action=lambda: self._on_open_settings_clicked(initial_tab=3),
                )
        except Exception:
            pass

        # 2. Onboarding al primo avvio assoluto oppure notifica discreta novità versione
        if should_show_onboarding():
            QTimer.singleShot(250, self._open_onboarding_wizard)
        elif should_auto_show_whats_new():
            self.show_toast(
                "Scopri le ultime novità, i bug fix risolti e le funzioni nascoste di questa versione.",
                title=f"Novità in FlowLocal v{APP_VERSION}",
                level="info",
                duration_ms=8000,
                action_label="Apri Novità",
                on_action=self._open_whats_new_dialog,
            )

        # 3. Controllo silenzioso aggiornamenti GitHub Releases dopo 2.5s
        QTimer.singleShot(2500, self._check_updates_background)

    def _check_updates_background(self):
        self._start_update_check(manual=False)

    def _check_updates_manual(self):
        self._start_update_check(manual=True)

    def _start_update_check(self, manual: bool = False):
        prev = getattr(self, "_update_check_worker", None)
        if prev is not None and prev.isRunning():
            return
        w = UpdateCheckWorker(current_version=APP_VERSION, manual=manual, parent=self)
        w.completed.connect(self._on_update_check_done, Qt.ConnectionType.QueuedConnection)
        w.finished.connect(w.deleteLater)
        self._update_check_worker = w
        w.start()

    def _on_update_check_done(self, info, manual: bool):
        self._update_check_worker = None
        if info is None:
            if manual:
                self.show_toast(
                    "Impossibile contattare GitHub Releases in questo momento.",
                    title="Controllo aggiornamenti",
                    level="warning",
                    duration_ms=4500,
                )
            return

        if getattr(info, "available", False):
            if manual:
                self._open_update_dialog(info)
            else:
                self.show_toast(
                    f"È disponibile FlowLocal v{info.latest_version} (installata v{info.current_version}).",
                    title="Aggiornamento disponibile",
                    level="info",
                    duration_ms=10000,
                    action_label="Aggiorna",
                    on_action=lambda i=info: self._open_update_dialog(i),
                )
        elif manual:
            self.show_toast(
                f"FlowLocal v{APP_VERSION} è già all'ultima versione disponibile.",
                title="Nessun aggiornamento",
                level="success",
                duration_ms=4500,
            )

    def _open_update_dialog(self, info):
        dlg = UpdateAvailableDialog(
            info,
            parent=self,
            theme_key=self._current_theme,
            reading_mode=self._reading_mode,
        )
        dlg.exec()

    def _open_note_from_flowtime(self, note_id: int):
        """Apre direttamente in FlowNotes la nota cliccata da FlowTime."""
        if not note_id:
            return
        self._nk_current_filter_subject = None
        self._nk_current_filter_topic = None
        if hasattr(self, "nk_profile_combo"):
            self.nk_profile_combo.blockSignals(True)
            self.nk_profile_combo.setCurrentText("Tutti i profili")
            self.nk_profile_combo.blockSignals(False)
        if hasattr(self, "nk_search_input"):
            self.nk_search_input.blockSignals(True)
            self.nk_search_input.clear()
            self.nk_search_input.blockSignals(False)
        self._nk_selected_note_id = note_id
        self._on_nav_clicked(1)
        self._load_note_into_nk_editor(note_id)

    def _build_flowtime_page(self) -> QWidget:
        self._ft_form_item_type: str = "event"
        self._ft_form_color: str = FLOWTIME_COLOR_PALETTE[0][0]
        self._ft_form_linked_note_ids: List[int] = []
        self._ft_color_buttons: Dict[str, QPushButton] = {}

        page = QWidget()
        page.setObjectName("Page")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 14, 24, 14)
        layout.setSpacing(10)

        # Barra superiore compatta su riga unica: Titolo + Stretch + Ricerca + Pill Giorno/Settimana + Oggi (fuori da QScrollArea)
        top_ctrl = QHBoxLayout()
        top_ctrl.setContentsMargins(0, 0, 0, 0)
        top_ctrl.setSpacing(8)

        self.ft_page_title_lbl = _make_label("FlowTime", "PageTitle")
        top_ctrl.addWidget(self.ft_page_title_lbl)
        top_ctrl.addStretch(1)

        self.ft_search_input = QLineEdit()
        self.ft_search_input.setPlaceholderText("Cerca eventi, To-Do o aule...")
        self.ft_search_input.setMinimumWidth(120)
        self.ft_search_input.setMaximumWidth(260)
        self.ft_search_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.ft_search_input.setMinimumHeight(36)
        self.ft_search_input.textChanged.connect(self._on_ft_search_changed)
        top_ctrl.addWidget(self.ft_search_input)

        # Selettore Vista Giorno / Vista Settimana
        self.ft_view_group = QButtonGroup(self)
        self.ft_view_group.setExclusive(True)
        self.ft_view_day_btn = QPushButton("Giorno")
        self.ft_view_day_btn.setObjectName("FilterPill")
        self.ft_view_day_btn.setCheckable(True)
        self.ft_view_day_btn.setChecked(True)
        self.ft_view_day_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.ft_view_week_btn = QPushButton("Settimana")
        self.ft_view_week_btn.setObjectName("FilterPill")
        self.ft_view_week_btn.setCheckable(True)
        self.ft_view_week_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.ft_view_group.addButton(self.ft_view_day_btn, 0)
        self.ft_view_group.addButton(self.ft_view_week_btn, 1)
        self.ft_view_group.idClicked.connect(self._on_ft_view_mode_changed)
        top_ctrl.addWidget(self.ft_view_day_btn)
        top_ctrl.addWidget(self.ft_view_week_btn)

        self.ft_whis_btn = _make_button(" Whis", "ghost")
        self.ft_whis_btn.setIcon(get_icon("sparkles", theme_key=self._current_theme, role="accent", size=14))
        self.ft_whis_btn.setToolTip("Chiedi a Whis sull'agenda e le scadenze (Ctrl+Shift+W)")
        self.ft_whis_btn.clicked.connect(lambda: self._open_floating_whis())
        top_ctrl.addWidget(self.ft_whis_btn)

        self.ft_today_btn = _make_button(" Oggi", "ghost")
        self.ft_today_btn.setIcon(get_icon("calendar", theme_key=self._current_theme, role="text", size=14))
        self.ft_today_btn.clicked.connect(self._on_ft_today_clicked)
        top_ctrl.addWidget(self.ft_today_btn)
        layout.addLayout(top_ctrl)

        # Corpo principale: Calendario/Card Modifica a sinistra + Stack (Giorno | Settimana | Ricerca) + Sidebar To-Do a destra
        body = QHBoxLayout()
        body.setSpacing(12)

        # --- COLONNA SINISTRA: Calendario mensile custom + Card Creazione/Modifica ---
        left_col = QWidget()
        left_col.setFixedWidth(308)
        left_layout = QVBoxLayout(left_col)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        self.ft_calendar = FlowTimeCalendarWidget()
        self.ft_calendar.setMinimumHeight(206)
        self.ft_calendar.setMaximumHeight(224)
        self.ft_calendar.selectionChanged.connect(self._on_ft_date_selected)
        self.ft_calendar.currentPageChanged.connect(self._on_ft_month_changed)
        left_layout.addWidget(self.ft_calendar)

        # Form rapido creazione/modifica evento o To-Do (sempre fuori QScrollArea)
        form_card = QFrame()
        form_card.setObjectName("Card")
        fc_layout = QVBoxLayout(form_card)
        fc_layout.setContentsMargins(10, 9, 10, 9)
        fc_layout.setSpacing(6)

        hdr_form = QHBoxLayout()
        hdr_form.setSpacing(6)
        self.ft_form_title_lbl = _make_label("➕ Nuovo Impegno", "CardTitle")
        hdr_form.addWidget(self.ft_form_title_lbl, 1)
        self.ft_form_sync_lbl = _make_label("", "CardMeta")
        hdr_form.addWidget(self.ft_form_sync_lbl)
        fc_layout.addLayout(hdr_form)

        # Switch Evento / To-Do senza orario
        type_row = QHBoxLayout()
        type_row.setSpacing(6)
        self.ft_type_group = QButtonGroup(self)
        self.ft_type_group.setExclusive(True)
        self.ft_type_event_btn = QPushButton("📅 Evento")
        self.ft_type_event_btn.setObjectName("FTSegmentBtn")
        self.ft_type_event_btn.setCheckable(True)
        self.ft_type_event_btn.setChecked(True)
        self.ft_type_event_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.ft_type_todo_btn = QPushButton("☑️ To-Do")
        self.ft_type_todo_btn.setObjectName("FTSegmentBtn")
        self.ft_type_todo_btn.setCheckable(True)
        self.ft_type_todo_btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self.ft_type_group.addButton(self.ft_type_event_btn, 0)
        self.ft_type_group.addButton(self.ft_type_todo_btn, 1)
        self.ft_type_event_btn.toggled.connect(
            lambda checked: self._set_ft_form_item_type("event" if checked else "todo")
        )
        type_row.addWidget(self.ft_type_event_btn, 1)
        type_row.addWidget(self.ft_type_todo_btn, 1)
        fc_layout.addLayout(type_row)

        self.ft_title_input = QLineEdit()
        self.ft_title_input.setPlaceholderText("Titolo evento / lezione / esame…")
        self.ft_title_input.setMinimumHeight(36)
        self.ft_title_input.returnPressed.connect(self._on_ft_save_event)
        fc_layout.addWidget(self.ft_title_input)

        # Blocco orario + luogo (nascosto in modalità To-Do)
        self.ft_time_row_widget = QWidget()
        self.ft_time_row_widget.setStyleSheet("background: transparent;")
        tw_layout = QVBoxLayout(self.ft_time_row_widget)
        tw_layout.setContentsMargins(0, 0, 0, 0)
        tw_layout.setSpacing(6)

        time_row = QHBoxLayout()
        time_row.setSpacing(6)
        self.ft_start_input = QLineEdit("09:00")
        self.ft_start_input.setPlaceholderText("HH:MM")
        self.ft_start_input.setMinimumHeight(36)
        self.ft_start_input.setMaximumWidth(68)
        time_row.addWidget(self.ft_start_input)

        self.ft_duration_combo = QComboBox()
        self.ft_duration_combo.setMinimumHeight(36)
        for lbl, mins in [("30 min", 30), ("1 ora", 60), ("1h 30m", 90), ("2 ore", 120), ("3 ore", 180)]:
            self.ft_duration_combo.addItem(lbl, mins)
        self.ft_duration_combo.setCurrentIndex(1)
        time_row.addWidget(self.ft_duration_combo, 1)

        self.ft_allday_chk = QCheckBox("Giorno")
        self.ft_allday_chk.setToolTip("Evento che dura tutto il giorno")
        self.ft_allday_chk.toggled.connect(self._on_ft_allday_toggled)
        time_row.addWidget(self.ft_allday_chk)
        tw_layout.addLayout(time_row)

        self.ft_location_input = QLineEdit()
        self.ft_location_input.setPlaceholderText("Luogo / Aula (opzionale)")
        self.ft_location_input.setMinimumHeight(36)
        tw_layout.addWidget(self.ft_location_input)
        fc_layout.addWidget(self.ft_time_row_widget)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        self.ft_category_combo = QComboBox()
        self.ft_category_combo.setMinimumHeight(36)
        for cat in ("Personale", "Università", "Esame", "Studio", "Lavoro"):
            self.ft_category_combo.addItem(cat)
        meta_row.addWidget(self.ft_category_combo)

        self.ft_subject_input = QLineEdit()
        self.ft_subject_input.setPlaceholderText("Materia (opz.)")
        self.ft_subject_input.setMinimumHeight(36)
        meta_row.addWidget(self.ft_subject_input, 1)
        fc_layout.addLayout(meta_row)

        # Colori + Ripetizione
        style_row = QHBoxLayout()
        style_row.setSpacing(5)
        for hex_col, cname in FLOWTIME_COLOR_PALETTE:
            cbtn = QPushButton("")
            cbtn.setObjectName("FTColorDot")
            cbtn.setToolTip(f"Colore: {cname}")
            cbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            cbtn.clicked.connect(lambda _c=False, hc=hex_col: self._set_ft_form_color(hc))
            self._ft_color_buttons[hex_col] = cbtn
            style_row.addWidget(cbtn)

        self.ft_recurrence_combo = QComboBox()
        self.ft_recurrence_combo.setMinimumHeight(30)
        for lbl, val in [("Non si ripete", "none"), ("Ogni giorno", "daily"), ("Ogni sett.", "weekly"), ("Ogni mese", "monthly")]:
            self.ft_recurrence_combo.addItem(lbl, val)
        style_row.addWidget(self.ft_recurrence_combo, 1)
        fc_layout.addLayout(style_row)
        self._refresh_ft_form_color_buttons()

        # Note collegate all'impegno selezionato + bottone HUD ricerca note
        self.ft_form_notes_box = QWidget()
        self.ft_form_notes_box.setStyleSheet("background: transparent;")
        self.ft_form_notes_layout = QVBoxLayout(self.ft_form_notes_box)
        self.ft_form_notes_layout.setContentsMargins(0, 0, 0, 0)
        self.ft_form_notes_layout.setSpacing(3)
        self.ft_form_notes_box.setVisible(False)
        fc_layout.addWidget(self.ft_form_notes_box)

        self.ft_link_note_btn = _make_button(" Collega Nota...", "ghost")
        self.ft_link_note_btn.setIcon(get_icon("link", theme_key=self._current_theme, role="text", size=14))
        self.ft_link_note_btn.setStyleSheet("min-height: 28px; max-height: 28px; padding: 0 10px; font-size: 11.5px;")
        self.ft_link_note_btn.setToolTip("Collega appunti o sbobine a questo impegno")
        self.ft_link_note_btn.clicked.connect(self._on_ft_form_link_note_clicked)
        fc_layout.addWidget(self.ft_link_note_btn)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.ft_save_btn = _make_button(" Salva", "primary")
        self.ft_save_btn.setIcon(get_icon("save", theme_key=self._current_theme, role="on_accent", size=14))
        self.ft_save_btn.clicked.connect(self._on_ft_save_event)
        btn_row.addWidget(self.ft_save_btn, 1)

        self.ft_delete_btn = _make_button("", "danger")
        self.ft_delete_btn.setIcon(get_icon("trash", theme_key=self._current_theme, role="danger", size=14))
        self.ft_delete_btn.setToolTip("Elimina impegno")
        self.ft_delete_btn.clicked.connect(self._on_ft_delete_active_event)
        self.ft_delete_btn.setVisible(False)
        btn_row.addWidget(self.ft_delete_btn)

        self.ft_cancel_edit_btn = _make_button("Annulla", "ghost")
        self.ft_cancel_edit_btn.clicked.connect(self._reset_ft_form)
        self.ft_cancel_edit_btn.setVisible(False)
        btn_row.addWidget(self.ft_cancel_edit_btn)
        fc_layout.addLayout(btn_row)

        left_layout.addWidget(form_card)
        left_layout.addStretch(1)
        body.addWidget(left_col)

        # --- STACK DESTRO A PIENA LARGHEZZA: 0 = Giorno Timeline | 1 = Settimana Timeline | 2 = Ricerca ---
        self.ft_main_stack = SlidingStackedWidget(duration_ms=260)

        self.ft_day_timeline = FlowTimeDayTimeline(self)
        self.ft_day_timeline.event_clicked.connect(self._on_ft_edit_event)
        self.ft_day_timeline.note_clicked.connect(self._open_note_from_flowtime)
        self.ft_day_timeline.empty_slot_clicked.connect(self._on_ft_empty_slot_clicked)
        self.ft_day_timeline.todo_toggled.connect(self._on_ft_todo_toggled)
        self.ft_main_stack.addWidget(self.ft_day_timeline)  # Indice 0: Vista Giorno

        self.ft_week_view = FlowTimeWeekView(self)
        self.ft_week_view.date_selected.connect(self._on_ft_week_date_selected)
        self.ft_week_view.open_day_requested.connect(self._on_ft_open_day_from_week)
        self.ft_week_view.event_clicked.connect(self._on_ft_edit_event)
        self.ft_week_view.note_clicked.connect(self._open_note_from_flowtime)
        self.ft_week_view.empty_slot_clicked.connect(self._on_ft_empty_slot_clicked)
        self.ft_week_view.todo_toggled.connect(self._on_ft_todo_toggled)
        self.ft_week_view.prev_week_clicked.connect(lambda: self._shift_ft_selected_days(-7))
        self.ft_week_view.next_week_clicked.connect(lambda: self._shift_ft_selected_days(7))
        self.ft_main_stack.addWidget(self.ft_week_view)  # Indice 1: Vista Settimana

        # Pagina 2: Risultati ricerca FlowTime
        search_page = QFrame()
        search_page.setObjectName("Card")
        sp_layout = QVBoxLayout(search_page)
        sp_layout.setContentsMargins(12, 10, 12, 10)
        sp_layout.setSpacing(8)
        sp_hdr = QHBoxLayout()
        self.ft_search_header_lbl = _make_label("🔍 Risultati Ricerca", "CardTitle")
        sp_hdr.addWidget(self.ft_search_header_lbl, 1)
        clear_search_btn = _make_button("✕ Chiudi ricerca")
        clear_search_btn.clicked.connect(lambda: self.ft_search_input.clear())
        sp_hdr.addWidget(clear_search_btn)
        sp_layout.addLayout(sp_hdr)
        self.ft_search_results_list = ScrollList("Nessun evento o impegno trovato.")
        sp_layout.addWidget(self.ft_search_results_list, 1)
        self.ft_main_stack.addWidget(search_page)  # Indice 2: Ricerca

        body.addWidget(self.ft_main_stack, 1)

        # --- COLONNA DESTRA: Pannello Impegni (To-Do) & Scadenze ---
        self.ft_todo_sidebar = FlowTimeTodoSidebar(self)
        self.ft_todo_sidebar.date_selected.connect(self._on_ft_week_date_selected)
        self.ft_todo_sidebar.event_clicked.connect(self._on_ft_edit_event)
        self.ft_todo_sidebar.note_clicked.connect(self._open_note_from_flowtime)
        self.ft_todo_sidebar.todo_toggled.connect(self._on_ft_todo_toggled)
        self.ft_todo_sidebar.add_todo_requested.connect(self._on_ft_quick_add_todo)
        self.ft_todo_sidebar.add_deadline_requested.connect(self._on_add_exam_clicked)
        self.ft_todo_sidebar.delete_deadline_requested.connect(self._on_delete_exam_clicked)
        body.addWidget(self.ft_todo_sidebar)

        layout.addLayout(body, 1)
        return page

    def _selected_ft_date_str(self) -> str:
        if hasattr(self, "ft_calendar"):
            return self.ft_calendar.selectedDate().toString("yyyy-MM-dd")
        return dt_date.today().isoformat()

    def _set_ft_form_item_type(self, mode: str):
        self._ft_form_item_type = "todo" if mode == "todo" else "event"
        is_todo = self._ft_form_item_type == "todo"
        if hasattr(self, "ft_time_row_widget"):
            self.ft_time_row_widget.setVisible(not is_todo)
        if hasattr(self, "ft_title_input"):
            self.ft_title_input.setPlaceholderText(
                "Impegno To-Do (es. Innaffiare le piante)…"
                if is_todo
                else "Titolo evento / lezione / esame…"
            )

    def _set_ft_form_color(self, hex_col: str):
        self._ft_form_color = hex_col or FLOWTIME_COLOR_PALETTE[0][0]
        self._refresh_ft_form_color_buttons()

    def _refresh_ft_form_color_buttons(self):
        for hc, btn in getattr(self, "_ft_color_buttons", {}).items():
            border = "2px solid #FFFFFF" if hc == self._ft_form_color else "1px solid rgba(148,163,184,0.35)"
            btn.setStyleSheet(f"background-color: {hc}; border: {border}; border-radius: 10px;")

    def _refresh_ft_form_notes_ui(self):
        if not hasattr(self, "ft_form_notes_layout"):
            return
        while self.ft_form_notes_layout.count():
            item = self.ft_form_notes_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
            elif item.layout() is not None:
                sub = item.layout()
                while sub.count():
                    si = sub.takeAt(0)
                    if si.widget():
                        si.widget().hide()
                        si.widget().deleteLater()

        note_map = {int(n["id"]): n for n in db.get_all_study_notes()}
        valid_ids = [nid for nid in self._ft_form_linked_note_ids if nid in note_map]
        self._ft_form_linked_note_ids = valid_ids

        if not valid_ids:
            self.ft_form_notes_box.setVisible(False)
            self.ft_link_note_btn.setText("🔗 Collega Nota...")
            return

        self.ft_form_notes_box.setVisible(True)
        self.ft_link_note_btn.setText(f"🔗 Gestisci Note ({len(valid_ids)})...")
        for nid in valid_ids[:4]:
            note = note_map[nid]
            row = QHBoxLayout()
            row.setSpacing(4)
            open_btn = QPushButton(f"📓 {(note.get('title') or 'Nota')[:26]}")
            open_btn.setObjectName("FTNotePillBtn")
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.setToolTip(f"Apri '{note.get('title') or 'Nota'}' in FlowNotes")
            open_btn.clicked.connect(lambda _c=False, target_id=nid: self._open_note_from_flowtime(target_id))
            row.addWidget(open_btn, 1)

            rm_btn = QPushButton("×")
            rm_btn.setStyleSheet("min-height: 22px; max-height: 22px; min-width: 22px; max-width: 22px; padding: 0px; font-size: 12px;")
            rm_btn.setToolTip("Scollega questa nota")
            rm_btn.clicked.connect(lambda _c=False, target_id=nid: self._on_ft_form_unlink_note(target_id))
            row.addWidget(rm_btn)
            self.ft_form_notes_layout.addLayout(row)

    def _on_ft_form_unlink_note(self, note_id: int):
        self._ft_form_linked_note_ids = [x for x in self._ft_form_linked_note_ids if x != note_id]
        if self._ft_editing_event_id is not None:
            db.unlink_note_from_event(self._ft_editing_event_id, note_id)
        self._refresh_ft_form_notes_ui()
        self._refresh_flowtime_lists()

    def _on_ft_form_link_note_clicked(self):
        ev_title = self.ft_title_input.text().strip() or (
            "Modifica Impegno" if self._ft_editing_event_id else "Nuovo Impegno"
        )
        dlg = LinkEventNoteDialog(
            self._ft_editing_event_id,
            ev_title,
            preselected_ids=self._ft_form_linked_note_ids,
            parent=self,
        )
        dlg.open_note_requested.connect(self._open_note_from_flowtime)
        dlg.exec()
        self._ft_form_linked_note_ids = list(dlg.selected_note_ids)
        self._refresh_ft_form_notes_ui()
        self._refresh_flowtime_lists()

    def _on_ft_allday_toggled(self, checked: bool):
        if hasattr(self, "ft_start_input"):
            self.ft_start_input.setEnabled(not checked)
        if hasattr(self, "ft_duration_combo"):
            self.ft_duration_combo.setEnabled(not checked)

    def _on_ft_view_mode_changed(self, mode_idx: int):
        if hasattr(self, "ft_search_input") and self.ft_search_input.text().strip():
            self.ft_search_input.blockSignals(True)
            self.ft_search_input.clear()
            self.ft_search_input.blockSignals(False)
        if hasattr(self, "ft_main_stack"):
            self.ft_main_stack.setCurrentIndex(1 if mode_idx == 1 else 0)
            if mode_idx == 0 and hasattr(self, "ft_day_timeline"):
                QTimer.singleShot(50, self.ft_day_timeline.scroll_to_focus)
            elif mode_idx == 1 and hasattr(self, "ft_week_view"):
                QTimer.singleShot(50, self.ft_week_view.scroll_to_focus)
        self._refresh_flowtime_lists()

    def _on_ft_search_changed(self):
        q = self.ft_search_input.text().strip() if hasattr(self, "ft_search_input") else ""
        if hasattr(self, "ft_main_stack"):
            if q:
                self.ft_main_stack.setCurrentIndex(2)
            else:
                self.ft_main_stack.setCurrentIndex(1 if self.ft_view_week_btn.isChecked() else 0)
        self._refresh_flowtime_lists()

    def _on_ft_week_date_selected(self, date_str: str):
        qd = QDate.fromString(date_str, "yyyy-MM-dd")
        if qd.isValid() and hasattr(self, "ft_calendar"):
            self.ft_calendar.setSelectedDate(qd)

    def _on_ft_open_day_from_week(self, date_str: str):
        self._on_ft_week_date_selected(date_str)
        if hasattr(self, "ft_view_day_btn"):
            self.ft_view_day_btn.setChecked(True)
        self._on_ft_view_mode_changed(0)

    def _shift_ft_selected_days(self, delta_days: int):
        if hasattr(self, "ft_calendar"):
            new_qdate = self.ft_calendar.selectedDate().addDays(delta_days)
            self.ft_calendar.setSelectedDate(new_qdate)

    def _on_ft_today_clicked(self):
        if hasattr(self, "ft_search_input") and self.ft_search_input.text().strip():
            self.ft_search_input.blockSignals(True)
            self.ft_search_input.clear()
            self.ft_search_input.blockSignals(False)
            self.ft_main_stack.setCurrentIndex(1 if self.ft_view_week_btn.isChecked() else 0)
        if hasattr(self, "ft_calendar"):
            self.ft_calendar.setSelectedDate(QDate.currentDate())
            self._refresh_flowtime_page()

    def _on_ft_date_selected(self):
        self._refresh_flowtime_lists()
        if hasattr(self, "ft_main_stack"):
            if self.ft_main_stack.currentIndex() == 0 and hasattr(self, "ft_day_timeline"):
                QTimer.singleShot(40, self.ft_day_timeline.scroll_to_focus)
            elif self.ft_main_stack.currentIndex() == 1 and hasattr(self, "ft_week_view"):
                QTimer.singleShot(40, self.ft_week_view.scroll_to_focus)

    def _on_ft_month_changed(self, year: int, month: int):
        self._update_ft_calendar_highlights(year, month)

    def _on_ft_empty_slot_clicked(self, date_str: str, hhmm: str):
        qd = QDate.fromString(date_str, "yyyy-MM-dd")
        if qd.isValid() and hasattr(self, "ft_calendar") and qd != self.ft_calendar.selectedDate():
            self.ft_calendar.setSelectedDate(qd)
        dlg = TimelineQuickAddDialog(date_str, hhmm, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_flowtime_page()

    def _on_ft_quick_add_todo(self, date_str: str):
        qd = QDate.fromString(date_str, "yyyy-MM-dd")
        if qd.isValid() and hasattr(self, "ft_calendar") and qd != self.ft_calendar.selectedDate():
            self.ft_calendar.setSelectedDate(qd)
        dlg = TimelineQuickAddDialog(date_str, "09:00", parent=self)
        dlg.todo_mode_btn.setChecked(True)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_flowtime_page()

    def _on_ft_todo_toggled(self, event_id: int):
        from core.calendar_sync import calendar_manager
        calendar_manager.toggle_todo(event_id)
        self._refresh_flowtime_page()

    def _refresh_flowtime_page(self):
        if not hasattr(self, "ft_calendar"):
            return
        sel_date = self.ft_calendar.selectedDate()
        self._update_ft_calendar_highlights(sel_date.year(), sel_date.month())
        self._refresh_flowtime_lists()
        if hasattr(self, "floating_whis") and self.floating_whis.isVisible():
            if hasattr(self, "pages") and self.pages.currentIndex() == 7:
                self.floating_whis.set_context(self._collect_whis_ui_context())
        if hasattr(self, "ft_main_stack"):
            if self.ft_main_stack.currentIndex() == 0 and hasattr(self, "ft_day_timeline"):
                QTimer.singleShot(70, self.ft_day_timeline.scroll_to_focus)
            elif self.ft_main_stack.currentIndex() == 1 and hasattr(self, "ft_week_view"):
                QTimer.singleShot(70, self.ft_week_view.scroll_to_focus)

    def _update_ft_calendar_highlights(self, year: int, month: int):
        if not hasattr(self, "ft_calendar"):
            return
        activity = db.get_dates_with_activity(year, month)
        self.ft_calendar.set_activity_data(activity, self._active_is_dark(), self._reading_mode)

    def _refresh_flowtime_lists(self):
        if not hasattr(self, "ft_day_timeline"):
            return
        from core.calendar_sync import calendar_manager, ITALIAN_WEEKDAYS

        date_str = self._selected_ft_date_str()
        search_q = self.ft_search_input.text().strip() if hasattr(self, "ft_search_input") else ""
        day_events = calendar_manager.get_upcoming_events(days=1, target_date=date_str)

        try:
            d_obj = dt_date.fromisoformat(date_str)
            months_full = [
                "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
                "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"
            ]
            day_title = f"{ITALIAN_WEEKDAYS[d_obj.weekday()]} {d_obj.day} {months_full[d_obj.month - 1]} {d_obj.year}"
        except Exception:
            d_obj = dt_date.today()
            day_title = date_str

        day_notes = db.get_notes_for_date(date_str)
        notes_by_event: Dict[int, List[Dict[str, Any]]] = {}
        for ev in day_events:
            eid = int(ev.get("local_id") or ev.get("id"))
            notes_by_event[eid] = ev.get("linked_notes") or db.get_notes_for_event(eid)

        todo_cnt = sum(1 for e in day_events if e.get("item_type") == "todo")
        ev_cnt = len(day_events) - todo_cnt
        self.ft_day_timeline.day_title_lbl.setText(day_title)
        self.ft_day_timeline.day_stats_lbl.setText(
            f"{ev_cnt} event{'o' if ev_cnt == 1 else 'i'} · {todo_cnt} To-Do · {len(day_notes)} not{'a' if len(day_notes) == 1 else 'e'}"
        )
        self.ft_day_timeline.set_day_data(
            date_str=date_str,
            events=day_events,
            day_notes=day_notes,
            notes_by_event=notes_by_event,
            is_dark=self._active_is_dark(),
            reading_mode=self._reading_mode,
            selected_event_id=self._ft_editing_event_id,
        )

        # Aggiorna Vista Settimanale a 7 colonne orarie (Lun–Dom) e Sidebar destra Impegni (To-Do) & Note
        monday = d_obj - timedelta(days=d_obj.weekday())
        sunday = monday + timedelta(days=6)
        week_rows = db.get_calendar_events(start_date=monday.isoformat(), end_date=sunday.isoformat())
        week_events_by_date: Dict[str, List[Dict[str, Any]]] = {}
        for r in week_rows:
            ev_fmt = calendar_manager._format_db_event(r)
            week_events_by_date.setdefault(ev_fmt["event_date"], []).append(ev_fmt)
        week_events_by_date.setdefault(date_str, day_events)
        week_notes_by_date: Dict[str, List[Dict[str, Any]]] = {}
        for offset in range(7):
            ds = (monday + timedelta(days=offset)).isoformat()
            week_notes_by_date[ds] = db.get_notes_for_date(ds)
        week_notes_by_date.setdefault(date_str, day_notes)
        week_notes_by_event: Dict[int, List[Dict[str, Any]]] = dict(notes_by_event)
        for ev_list in week_events_by_date.values():
            for ev in ev_list:
                if ev.get("item_type") == "todo" or ev.get("is_all_day"):
                    eid = int(ev.get("local_id") or ev.get("id"))
                    if eid not in week_notes_by_event:
                        week_notes_by_event[eid] = ev.get("linked_notes") or db.get_notes_for_event(eid)

        if hasattr(self, "ft_week_view"):
            self.ft_week_view.set_week_data(
                date_str,
                week_events_by_date,
                week_notes_by_date,
                is_dark=self._active_is_dark(),
                reading_mode=self._reading_mode,
                selected_event_id=self._ft_editing_event_id,
            )

        if hasattr(self, "ft_todo_sidebar"):
            self.ft_todo_sidebar.set_sidebar_data(
                date_str,
                week_events_by_date,
                week_notes_by_date,
                week_notes_by_event,
            )
            self._refresh_exam_countdowns()

        # Popola pagina ricerca se attiva
        if search_q and hasattr(self, "ft_search_results_list"):
            raw_rows = db.search_calendar_events(query=search_q, limit=60)
            results = [calendar_manager._format_db_event(r) for r in raw_rows]
            self.ft_search_header_lbl.setText(f"🔍 Risultati ricerca: \"{search_q}\" ({len(results)})")
            self.ft_search_results_list.clear()
            if not results:
                self.ft_search_results_list.show_empty(f"Nessun evento o impegno trovato per '{search_q}'.")
            else:
                for ev in results:
                    self.ft_search_results_list.add_card(self._make_ft_search_card(ev))

    def _make_ft_search_card(self, ev: Dict[str, Any]) -> QFrame:
        card = QFrame()
        card.setObjectName("FTSearchResultCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(5)

        ev_id = int(ev.get("local_id") or ev.get("id"))
        is_todo = ev.get("item_type") == "todo"
        top = QHBoxLayout()
        top.setSpacing(6)
        time_label = f"{ev['date']} · ☑️ To-Do" if is_todo else f"{ev['date']} · {ev['time']}"
        top.addWidget(_make_label(time_label, "FTTimePill"))
        top.addWidget(_make_label(ev.get("category") or "Personale", "BadgeMuted"))
        if ev.get("subject"):
            top.addWidget(_make_label(ev["subject"], "Badge"))
        top.addStretch(1)

        if is_todo:
            done_btn = _make_button("✅ Fatto" if ev.get("is_completed") else "☐ Completa")
            done_btn.setStyleSheet("min-height: 24px; max-height: 24px; padding: 0 8px; font-size: 11px;")
            done_btn.clicked.connect(lambda _c=False, eid=ev_id: self._on_ft_todo_toggled(eid))
            top.addWidget(done_btn)

        open_btn = _make_button("✏️ Modifica & Vai", "primary")
        open_btn.setStyleSheet("min-height: 24px; max-height: 24px; padding: 0 10px; font-size: 11px;")
        open_btn.clicked.connect(lambda _c=False, e=ev: self._on_ft_open_search_result(e))
        top.addWidget(open_btn)
        layout.addLayout(top)

        t_lbl = _make_label(ev.get("summary") or "(Senza titolo)", "CardTitle", wrap=True)
        layout.addWidget(t_lbl)
        if ev.get("location"):
            layout.addWidget(_make_label(f"📍 {ev['location']}", "CardMeta", wrap=True))
        return card

    def _on_ft_open_search_result(self, ev: Dict[str, Any]):
        if hasattr(self, "ft_search_input"):
            self.ft_search_input.blockSignals(True)
            self.ft_search_input.clear()
            self.ft_search_input.blockSignals(False)
        if hasattr(self, "ft_view_day_btn"):
            self.ft_view_day_btn.setChecked(True)
        if hasattr(self, "ft_main_stack"):
            self.ft_main_stack.setCurrentIndex(0)
        self._on_ft_edit_event(ev)

    def _reset_ft_form(self):
        self._ft_editing_event_id = None
        self._ft_form_linked_note_ids = []
        self.ft_form_title_lbl.setText("➕ Nuovo Impegno")
        self.ft_form_sync_lbl.setText("")
        self.ft_save_btn.setText("💾 Salva in FlowTime")
        self.ft_delete_btn.setVisible(False)
        self.ft_cancel_edit_btn.setVisible(False)
        self.ft_type_event_btn.setChecked(True)
        self._set_ft_form_item_type("event")
        self.ft_title_input.clear()
        self.ft_start_input.setText("09:00")
        self.ft_duration_combo.setCurrentIndex(1)
        self.ft_allday_chk.setChecked(False)
        self.ft_category_combo.setCurrentIndex(0)
        self.ft_subject_input.clear()
        self.ft_location_input.clear()
        self.ft_recurrence_combo.setCurrentIndex(0)
        self._set_ft_form_color(FLOWTIME_COLOR_PALETTE[0][0])
        self._refresh_ft_form_notes_ui()
        self._refresh_flowtime_lists()

    def _on_ft_edit_event(self, ev: Dict[str, Any]):
        ev_date = (ev.get("event_date") or "").strip()
        if ev_date and hasattr(self, "ft_calendar"):
            qd = QDate.fromString(ev_date, "yyyy-MM-dd")
            if qd.isValid() and qd != self.ft_calendar.selectedDate():
                self.ft_calendar.setSelectedDate(qd)
        ev_id = int(ev.get("local_id") or ev.get("id"))
        self._ft_editing_event_id = ev_id
        is_todo = ev.get("item_type") == "todo"
        self.ft_form_title_lbl.setText("✏️ Modifica To-Do" if is_todo else "✏️ Modifica Evento")
        sync_st = ev.get("sync_status") or "local_only"
        self.ft_form_sync_lbl.setText("☁️ Google" if sync_st == "synced" else "💻 Locale")
        self.ft_save_btn.setText("💾 Aggiorna")
        self.ft_delete_btn.setVisible(True)
        self.ft_cancel_edit_btn.setVisible(True)

        if is_todo:
            done_btn = _make_button("✅ Fatto" if ev.get("is_completed") else "☐ Completa")
            done_btn.setStyleSheet("min-height: 24px; max-height: 24px; padding: 0 8px; font-size: 11px;")
            done_btn.clicked.connect(lambda _c=False, eid=ev_id: self._on_ft_todo_toggled(eid))
            top.addWidget(done_btn)

        open_btn = _make_button("✏️ Modifica & Vai", "primary")
        open_btn.setStyleSheet("min-height: 24px; max-height: 24px; padding: 0 10px; font-size: 11px;")
        open_btn.clicked.connect(lambda _c=False, e=ev: self._on_ft_open_search_result(e))
        top.addWidget(open_btn)
        layout.addLayout(top)

        t_lbl = _make_label(ev.get("summary") or "(Senza titolo)", "CardTitle", wrap=True)
        layout.addWidget(t_lbl)
        if ev.get("location"):
            layout.addWidget(_make_label(f"📍 {ev['location']}", "CardMeta", wrap=True))
        return card

    def _on_ft_open_search_result(self, ev: Dict[str, Any]):
        if hasattr(self, "ft_search_input"):
            self.ft_search_input.blockSignals(True)
            self.ft_search_input.clear()
            self.ft_search_input.blockSignals(False)
        if hasattr(self, "ft_view_day_btn"):
            self.ft_view_day_btn.setChecked(True)
        if hasattr(self, "ft_main_stack"):
            self.ft_main_stack.setCurrentIndex(0)
        self._on_ft_edit_event(ev)

    def _reset_ft_form(self):
        self._ft_editing_event_id = None
        self._ft_form_linked_note_ids = []
        self.ft_form_title_lbl.setText("➕ Nuovo Impegno")
        self.ft_form_sync_lbl.setText("")
        self.ft_save_btn.setText("💾 Salva in FlowTime")
        self.ft_delete_btn.setVisible(False)
        self.ft_cancel_edit_btn.setVisible(False)
        self.ft_type_event_btn.setChecked(True)
        self._set_ft_form_item_type("event")
        self.ft_title_input.clear()
        self.ft_start_input.setText("09:00")
        self.ft_duration_combo.setCurrentIndex(1)
        self.ft_allday_chk.setChecked(False)
        self.ft_category_combo.setCurrentIndex(0)
        self.ft_subject_input.clear()
        self.ft_location_input.clear()
        self.ft_recurrence_combo.setCurrentIndex(0)
        self._set_ft_form_color(FLOWTIME_COLOR_PALETTE[0][0])
        self._refresh_ft_form_notes_ui()
        self._refresh_flowtime_lists()

    def _on_ft_edit_event(self, ev: Dict[str, Any]):
        ev_date = (ev.get("event_date") or "").strip()
        if ev_date and hasattr(self, "ft_calendar"):
            qd = QDate.fromString(ev_date, "yyyy-MM-dd")
            if qd.isValid() and qd != self.ft_calendar.selectedDate():
                self.ft_calendar.setSelectedDate(qd)
        ev_id = int(ev.get("local_id") or ev.get("id"))
        self._ft_editing_event_id = ev_id
        is_todo = ev.get("item_type") == "todo"
        self.ft_form_title_lbl.setText("✏️ Modifica To-Do" if is_todo else "✏️ Modifica Evento")
        sync_st = ev.get("sync_status") or "local_only"
        self.ft_form_sync_lbl.setText("☁️ Google" if sync_st == "synced" else "💻 Locale")
        self.ft_save_btn.setText("💾 Aggiorna")
        self.ft_delete_btn.setVisible(True)
        self.ft_cancel_edit_btn.setVisible(True)

        if is_todo:
            self.ft_type_todo_btn.setChecked(True)
            self._set_ft_form_item_type("todo")
        else:
            self.ft_type_event_btn.setChecked(True)
            self._set_ft_form_item_type("event")

        self.ft_title_input.setText(ev.get("summary") or "")
        is_all = bool(ev.get("is_all_day"))
        self.ft_allday_chk.setChecked(is_all)
        self.ft_start_input.setText(ev.get("start_time") or "09:00")
        st_s = (ev.get("start_time") or "").strip()
        en_s = (ev.get("end_time") or "").strip()
        if not is_all and not is_todo and ":" in st_s and ":" in en_s:
            try:
                sh, sm = [int(x) for x in st_s[:5].split(":")]
                eh, em = [int(x) for x in en_s[:5].split(":")]
                diff = (eh * 60 + em) - (sh * 60 + sm)
                if diff > 0:
                    idx_d = self.ft_duration_combo.findData(diff)
                    if idx_d >= 0:
                        self.ft_duration_combo.setCurrentIndex(idx_d)
            except Exception:
                pass
        cat_idx = self.ft_category_combo.findText(ev.get("category") or "Personale")
        if cat_idx >= 0:
            self.ft_category_combo.setCurrentIndex(cat_idx)
        self.ft_subject_input.setText(ev.get("subject") or "")
        self.ft_location_input.setText(ev.get("location") or "")

        rec_val = ev.get("recurrence") or "none"
        rec_idx = self.ft_recurrence_combo.findData(rec_val)
        self.ft_recurrence_combo.setCurrentIndex(rec_idx if rec_idx >= 0 else 0)

        col_val = ev.get("color") or FLOWTIME_COLOR_PALETTE[0][0]
        self._set_ft_form_color(col_val)

        self._ft_form_linked_note_ids = [int(n["id"]) for n in db.get_notes_for_event(ev_id)]
        self._refresh_ft_form_notes_ui()
        self._refresh_flowtime_lists()
        self.ft_title_input.setFocus()

    def _on_ft_save_event(self):
        title = self.ft_title_input.text().strip()
        if not title:
            self.ft_title_input.setFocus()
            return
        from core.calendar_sync import calendar_manager

        date_str = self._selected_ft_date_str()
        item_type = self._ft_form_item_type
        is_todo = item_type == "todo"
        is_all = True if is_todo else self.ft_allday_chk.isChecked()
        start_str = "00:00" if is_todo else ("all_day" if is_all else (self.ft_start_input.text().strip() or "09:00"))
        duration = 0 if is_todo else int(self.ft_duration_combo.currentData() or 60)
        cat = self.ft_category_combo.currentText()
        subj = self.ft_subject_input.text().strip()
        loc = "" if is_todo else self.ft_location_input.text().strip()
        rec = str(self.ft_recurrence_combo.currentData() or "none")
        color = self._ft_form_color

        if self._ft_editing_event_id is not None:
            end_str = ""
            if not is_all and not is_todo:
                try:
                    _, _, start_str, end_str = calendar_manager._parse_date_and_times(date_str, start_str, duration)
                except Exception:
                    end_str = ""
            calendar_manager.update_event(
                self._ft_editing_event_id,
                summary=title,
                date_str=date_str,
                start_time_str=start_str,
                end_time_str=end_str,
                is_all_day=is_all,
                location=loc,
                category=cat,
                subject=subj,
                color=color,
                item_type=item_type,
                recurrence=rec,
            )
            for nid in self._ft_form_linked_note_ids:
                db.link_note_to_event(self._ft_editing_event_id, int(nid), link_type="manual")
        else:
            created = calendar_manager.create_event(
                summary=title,
                date_str=date_str,
                start_time_str=start_str,
                duration_minutes=duration,
                location=loc,
                category=cat,
                subject=subj,
                color=color,
                push_to_google=not is_todo,
                item_type=item_type,
                recurrence=rec,
            )
            if created and created.get("local_id"):
                cid = int(created["local_id"])
                for nid in self._ft_form_linked_note_ids:
                    db.link_note_to_event(cid, int(nid), link_type="manual")

        self._reset_ft_form()
        self._refresh_flowtime_page()

    def _on_ft_delete_active_event(self):
        if self._ft_editing_event_id is None:
            return
        self._on_ft_delete_event(self._ft_editing_event_id)

    def _on_ft_delete_event(self, event_id: int):
        from core.calendar_sync import calendar_manager
        calendar_manager.delete_event(event_id)
        if self._ft_editing_event_id == event_id:
            self._reset_ft_form()
        else:
            self._refresh_flowtime_page()

    def _on_ft_link_note_clicked(self, event_id: int, event_title: str):
        dlg = LinkEventNoteDialog(event_id, event_title, parent=self)
        dlg.open_note_requested.connect(self._open_note_from_flowtime)
        dlg.exec()
        self._refresh_flowtime_lists()

    def _on_ft_sync_google_clicked(self):
        from core.calendar_sync import calendar_manager
        if not calendar_manager.has_token_file():
            self._on_connect_calendar_clicked()
            return
        calendar_manager.sync_in_background(force=True)

    def _on_ft_sync_finished(self, ok: bool, msg: str):
        self._update_calendar_status_ui()
        if hasattr(self, "ft_calendar"):
            self._refresh_flowtime_page()
        if hasattr(self, "pomo_popover"):
            self.pomo_popover.set_theme(self._active_palette(), self._active_is_dark(), self._reading_mode)
        elif hasattr(self, "pomo_ring"):
            p = self._active_palette()
            self.pomo_ring.set_theme_colors(
                p.get("accent") or p.get("nav_checked_border") or "#6366F1",
                p.get("border") or "#334155",
                p.get("title") if self._active_is_dark() or self._reading_mode else p.get("card_body"),
                p.get("muted") or "#94A3B8",
            )

    # -----------------------------------------------------------------
    # POMODORO AMBIENT (TOP BAR) & SCADENZE / ESAMI (FLOWTIME)
    # -----------------------------------------------------------------
    def _toggle_pomo_popover(self):
        if not hasattr(self, "pomo_popover"):
            return
        if self.pomo_popover.isVisible():
            self.pomo_popover.hide()
            return
        self._refresh_pomo_subjects()
        self._refresh_weekly_study_summary()
        self._update_pomo_ui()
        self.pomo_popover.show_beside(self.pomo_top_pill)

    def _refresh_pomo_subjects(self):
        if not hasattr(self, "pomo_subject_combo"):
            return
        prev_data = self.pomo_subject_combo.currentData()
        self.pomo_subject_combo.blockSignals(True)
        self.pomo_subject_combo.clear()
        self.pomo_subject_combo.addItem("Studio / Focus Generale", None)
        try:
            folders = db.get_folders_tree()
            for f in folders:
                if f.get("parent_id") is None:
                    self.pomo_subject_combo.addItem(f"📁 {f.get('name', 'Cartella')}", int(f["id"]))
            for f in folders:
                if f.get("parent_id") is not None:
                    self.pomo_subject_combo.addItem(f"   └ {f.get('name', 'Sottocartella')}", int(f["id"]))
        except Exception as exc:
            logger.warning(f"Errore caricamento materie Pomodoro: {exc}")
        if prev_data is not None:
            idx = self.pomo_subject_combo.findData(prev_data)
            if idx >= 0:
                self.pomo_subject_combo.setCurrentIndex(idx)
        self.pomo_subject_combo.blockSignals(False)

    def _set_pomo_preset(self, focus_mins: int, break_mins: int):
        self._pomo_timer.stop()
        self._pomo_running = False
        self._pomo_focus_mins = max(1, int(focus_mins))
        self._pomo_break_mins = max(1, int(break_mins))
        if hasattr(self, "pomo_custom_focus_spin"):
            self.pomo_custom_focus_spin.setValue(self._pomo_focus_mins)
        if hasattr(self, "pomo_custom_break_spin"):
            self.pomo_custom_break_spin.setValue(self._pomo_break_mins)
        self._pomo_mode = "focus"
        self._pomo_total_secs = self._pomo_focus_mins * 60
        self._pomo_remaining_secs = self._pomo_total_secs
        self._update_pomo_ui()

    def _toggle_pomo_mode(self):
        self._pomo_timer.stop()
        self._pomo_running = False
        self._pomo_mode = "break" if self._pomo_mode == "focus" else "focus"
        mins = self._pomo_focus_mins if self._pomo_mode == "focus" else self._pomo_break_mins
        self._pomo_total_secs = max(60, mins * 60)
        self._pomo_remaining_secs = self._pomo_total_secs
        self._update_pomo_ui()

    def _toggle_pomo_running(self):
        if self._pomo_running:
            self._pomo_timer.stop()
            self._pomo_running = False
        else:
            if self._pomo_remaining_secs <= 0:
                mins = self._pomo_focus_mins if self._pomo_mode == "focus" else self._pomo_break_mins
                self._pomo_total_secs = max(60, mins * 60)
                self._pomo_remaining_secs = self._pomo_total_secs
            self._pomo_running = True
            self._pomo_timer.start()
            if hasattr(self, "pomo_popover") and self.pomo_popover.isVisible():
                self.pomo_popover.hide()
        self._update_pomo_ui()

    def _reset_pomo(self):
        self._pomo_timer.stop()
        self._pomo_running = False
        mins = self._pomo_focus_mins if self._pomo_mode == "focus" else self._pomo_break_mins
        self._pomo_total_secs = max(60, mins * 60)
        self._pomo_remaining_secs = self._pomo_total_secs
        self._update_pomo_ui()

    def _on_pomo_tick(self):
        if self._pomo_remaining_secs > 1:
            self._pomo_remaining_secs -= 1
            self._update_pomo_ui()
            return

        self._pomo_timer.stop()
        self._pomo_running = False
        self._pomo_remaining_secs = 0
        try:
            from core.audio_feedback import audio_feedback
            audio_feedback.play_soft_chime()
        except Exception:
            try:
                QApplication.beep()
            except Exception:
                pass

        if self._pomo_mode == "focus":
            subj_id = self.pomo_subject_combo.currentData() if hasattr(self, "pomo_subject_combo") else None
            note_id = getattr(self, "_nk_selected_note_id", None)
            try:
                db.add_study_session(subj_id, note_id, self._pomo_focus_mins, mode="focus")
            except Exception as exc:
                logger.warning(f"Errore salvataggio sessione Pomodoro: {exc}")
            self._refresh_weekly_study_summary()
            self._refresh_exam_countdowns()
            if hasattr(self, "toast_manager") and self.toast_manager is not None:
                self.toast_manager.show_toast(
                    f"Sessione Focus da {self._pomo_focus_mins}m completata. Inizia la pausa di {self._pomo_break_mins}m.",
                    title="Pomodoro Focus",
                    level="success",
                )
            self._pomo_mode = "break"
            self._pomo_total_secs = max(60, self._pomo_break_mins * 60)
            self._pomo_remaining_secs = self._pomo_total_secs
        else:
            if hasattr(self, "toast_manager") and self.toast_manager is not None:
                self.toast_manager.show_toast(
                    "Pausa terminata! Pronto per il prossimo ciclo Focus.",
                    title="Pomodoro Focus",
                    level="info",
                )
            self._pomo_mode = "focus"
            self._pomo_total_secs = max(60, self._pomo_focus_mins * 60)
            self._pomo_remaining_secs = self._pomo_total_secs
        self._update_pomo_ui()

    def _update_pomo_ui(self):
        mins = max(0, self._pomo_remaining_secs) // 60
        secs = max(0, self._pomo_remaining_secs) % 60
        time_str = f"{mins:02d}:{secs:02d}"
        if hasattr(self, "pomo_ring"):
            progress = (self._pomo_remaining_secs / self._pomo_total_secs) if self._pomo_total_secs > 0 else 0.0
            mode_txt = "PAUSA" if self._pomo_mode == "break" else ("FOCUS" if self._pomo_running else "PRONTO")
            self.pomo_ring.set_state(progress, time_str, mode_txt)
        if hasattr(self, "pomo_start_btn"):
            self.pomo_start_btn.setText("⏸ Pausa" if self._pomo_running else "▶ Avvia")
        if hasattr(self, "pomo_mode_switch_btn"):
            self.pomo_mode_switch_btn.setText("🎯 Focus" if self._pomo_mode == "break" else "☕ Pausa")
        if hasattr(self, "pomo_top_pill"):
            is_active = self._pomo_running or (0 < self._pomo_remaining_secs < self._pomo_total_secs)
            tkey = getattr(self, "_current_theme", "obsidian")
            self.pomo_top_pill.setText("")
            if is_active:
                role = "success" if self._pomo_mode == "break" else "accent"
                col = resolve_icon_color(tkey, role)
                phase_lbl = "Pausa" if self._pomo_mode == "break" else "Focus"
                self.pomo_top_pill.setIcon(get_icon("clock", theme_key=tkey, role=role, size=14))
                self.pomo_top_pill.setIconSize(QSize(14, 14))
                self.pomo_top_pill.setToolTip(f"Timer Pomodoro ({phase_lbl}: {time_str}) — Clicca per aprire")
                self.pomo_top_pill.setStyleSheet(self._rail_utility_qss(active=True, accent_col=col))
            else:
                self.pomo_top_pill.setIcon(get_icon("clock", theme_key=tkey, role="subtitle", size=14))
                self.pomo_top_pill.setIconSize(QSize(14, 14))
                self.pomo_top_pill.setToolTip("Timer Pomodoro — Avvia una sessione Focus senza lasciare la pagina")
                self.pomo_top_pill.setStyleSheet(self._rail_utility_qss())
            self.pomo_top_pill.setVisible(True)

    def _jump_to_flowtime_focus(self):
        self._toggle_pomo_popover()

    @staticmethod
    def _clear_vbox(vbox: QVBoxLayout):
        while vbox.count():
            item = vbox.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

    def _refresh_weekly_study_summary(self):
        if not hasattr(self, "pomo_popover"):
            return
        try:
            rows = db.get_weekly_study_summary()
        except Exception as exc:
            logger.warning(f"Errore riepilogo settimanale studio: {exc}")
            rows = []

        if not rows:
            self.pomo_popover.set_weekly_summary("Settimana: nessuna sessione registrata")
            return
        total_mins = sum(int(r.get("total_minutes") or 0) for r in rows)
        total_sess = sum(int(r.get("sessions_count") or 0) for r in rows)
        hrs_txt = f"{total_mins / 60.0:.1f}h" if total_mins >= 60 else f"{total_mins} min"
        self.pomo_popover.set_weekly_summary(f"Ultimi 7 giorni: {hrs_txt} · {total_sess} sessioni Focus")

    def _on_add_exam_clicked(self):
        try:
            folders = db.get_folders_tree()
        except Exception:
            folders = []
        dlg = ExamAddDialog(folders, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            data = dlg.result_data()
            if not data["exam_title"]:
                QMessageBox.information(self, "Nuova Scadenza", "Inserisci un titolo per la scadenza o l'esame.")
                return
            try:
                db.add_exam_countdown(
                    subject_id=data["subject_id"],
                    exam_title=data["exam_title"],
                    exam_date=data["exam_date"],
                    cfu=data["cfu"],
                )
            except Exception as exc:
                QMessageBox.warning(self, "Errore", f"Impossibile salvare la scadenza:\n{exc}")
                return
            self._refresh_exam_countdowns()

    def _on_delete_exam_clicked(self, exam_id: int):
        try:
            db.delete_exam_countdown(exam_id)
        except Exception as exc:
            logger.warning(f"Errore eliminazione scadenza {exam_id}: {exc}")
        self._refresh_exam_countdowns()

    def _refresh_exam_countdowns(self):
        if not hasattr(self, "ft_todo_sidebar"):
            return
        try:
            exams = db.get_exam_countdowns()
        except Exception as exc:
            logger.warning(f"Errore caricamento scadenze: {exc}")
            exams = []
        self.ft_todo_sidebar.set_deadlines(exams, theme_key=self._current_theme)

    def _copy_to_clipboard(text: str):
        QApplication.clipboard().setText(text or "")
