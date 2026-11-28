"""
Barra compatta contestuale per la registrazione audio live (WASAPI / Mic / Singola App)
con Mini-Orb a 3 fuochi animato reattivo al volume e selettore sorgente stile Discord.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QRadialGradient
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.live_recorder import (
    SOURCE_APP,
    SOURCE_MIC,
    SOURCE_SYSTEM,
    SOURCE_SYSTEM_MIC,
    format_live_timestamp,
    list_capturable_audio_apps,
)
from ui.voice_orb import create_smooth_closed_path


def _hex_rgba(hex_color: str, alpha: float) -> str:
    col = QColor(hex_color or "#10B981")
    if not col.isValid():
        col = QColor("#10B981")
    a = max(0, min(255, int(round(alpha * 255))))
    return f"rgba({col.red()}, {col.green()}, {col.blue()}, {a})"


class _OrbVuIndicator(QWidget):
    """Mini-Orb circolare animato (28x28) a 3 fuochi fluidi che pulsa con il volume audio."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self._target_level: float = 0.0
        self._disp_level: float = 0.0
        self._paused: bool = False
        self._active: bool = False
        self._phase: float = 0.0
        self._pulse_phase: float = 0.0

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._on_anim_tick)

    def set_level(self, level: float):
        self._target_level = max(0.0, min(1.0, float(level)))
        if not self._anim_timer.isActive():
            self._disp_level = self._target_level
            self.update()

    def set_paused(self, paused: bool):
        self._paused = bool(paused)
        self.update()

    def set_recording_active(self, active: bool):
        self._active = bool(active)
        if self._active and self.isVisible():
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            self._anim_timer.stop()
            self._target_level = 0.0
            self._disp_level = 0.0
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self._active and not self._anim_timer.isActive():
            self._anim_timer.start()

    def hideEvent(self, event):
        self._anim_timer.stop()
        super().hideEvent(event)

    def _on_anim_tick(self):
        self._disp_level += (self._target_level - self._disp_level) * 0.35
        if self._paused:
            self._phase = (self._phase + 0.03) % (math.pi * 200.0)
        else:
            self._phase = (self._phase + 0.14 + self._disp_level * 0.28) % (math.pi * 200.0)
            self._pulse_phase = (self._pulse_phase + 0.14) % (math.pi * 200.0)
        self.update()

    def paintEvent(self, event):
        _ = event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        cx = w * 0.5
        cy = h * 0.5
        outer_r = min(w, h) * 0.44

        # Base Obsidian circolare con anello esterno di stato REC / Pausa
        base_grad = QRadialGradient(cx, cy, outer_r)
        base_grad.setColorAt(0.0, QColor(14, 19, 30, 252))
        base_grad.setColorAt(0.84, QColor(9, 12, 20, 248))
        base_grad.setColorAt(1.0, QColor(6, 9, 16, 235))
        p.setBrush(base_grad)

        if self._paused:
            ring_col = QColor("#F59E0B")
            ring_col.setAlpha(215)
        elif self._active:
            pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
            ring_col = QColor("#EF4444")
            ring_col.setAlpha(int(175 + 80 * pulse))
        else:
            ring_col = QColor(148, 163, 184, 110)

        p.setPen(QPen(ring_col, 1.6))
        p.drawEllipse(QPointF(cx, cy), outer_r, outer_r)

        if self._paused:
            flame_specs = [
                (QColor("#94A3B8"), 0.45, 0.86, 135),
                (QColor("#64748B"), 2.55, 0.78, 120),
                (QColor("#475569"), 4.65, 0.72, 110),
            ]
            level_eff = 0.0
        else:
            flame_specs = [
                (QColor("#38BDF8"), 0.45, 0.94, 225),
                (QColor("#A855F7"), 2.55, 0.88, 210),
                (QColor("#10B981"), 4.65, 0.82, 200),
            ]
            level_eff = self._disp_level

        # Clip morbido dentro l'anello del Mini-Orb
        clip_path = QPainterPath()
        clip_path.addEllipse(QPointF(cx, cy), outer_r - 0.9, outer_r - 0.9)
        p.save()
        p.setClipPath(clip_path)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
        p.setPen(Qt.PenStyle.NoPen)

        core_r = outer_r * (0.64 + 0.24 * level_eff)
        orbit_r = outer_r * (0.12 + 0.14 * level_eff)
        num_pts = 18

        for f_col, f_off, r_scale, f_alpha in flame_specs:
            ang = f_off + self._phase
            fx = cx + orbit_r * math.cos(ang)
            fy = cy + orbit_r * math.sin(ang * 1.15)
            pts: List[QPointF] = []
            for i in range(num_pts):
                theta = (2.0 * math.pi * i) / num_pts
                wobble = (
                    1.0
                    + (0.14 + 0.14 * level_eff) * math.sin(theta * 2.0 + ang)
                    + (0.07 + 0.08 * level_eff) * math.cos(theta * 3.0 - ang * 0.8)
                )
                r_pt = core_r * r_scale * wobble
                pts.append(QPointF(fx + r_pt * math.cos(theta), fy + r_pt * math.sin(theta)))

            f_path = create_smooth_closed_path(pts)
            f_grad = QRadialGradient(fx, fy, max(2.0, core_r * r_scale * 1.25))
            c_hot = QColor(f_col)
            c_hot.setAlpha(f_alpha)
            c_mid = QColor(f_col)
            c_mid.setAlpha(int(f_alpha * 0.62))
            c_tip = QColor(f_col)
            c_tip.setAlpha(0)
            f_grad.setColorAt(0.0, c_hot)
            f_grad.setColorAt(0.62, c_mid)
            f_grad.setColorAt(1.0, c_tip)
            p.setBrush(f_grad)
            p.drawPath(f_path)

        center_r = outer_r * (0.36 + 0.14 * level_eff)
        c_grad = QRadialGradient(cx, cy, center_r)
        c_grad.setColorAt(0.0, QColor(240, 249, 255, 75 if self._paused else int(155 + 80 * level_eff)))
        c_grad.setColorAt(1.0, QColor(240, 249, 255, 0))
        p.setBrush(c_grad)
        p.drawEllipse(QPointF(cx, cy), center_r, center_r)
        p.restore()
        p.end()


class _SourcePickerPopover(QFrame):
    """Popover stile Discord per scegliere sorgente generale o singola applicazione aperta."""

    itemChosen = pyqtSignal(str, int, str)  # source_mode, target_pid (0 se non app), label

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("LiveSourcePopover")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(316)
        self._dark_mode: bool = True
        self._reading_mode: bool = False
        self._accent: str = "#10B981"
        self._current_mode: str = SOURCE_SYSTEM
        self._current_pid: int = 0
        self._apps_provider = list_capturable_audio_apps

        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        sys_hdr = QLabel("Sorgente audio", self)
        sys_hdr.setObjectName("LiveSourceSectionLbl")
        root.addWidget(sys_hdr)

        self._sys_items_lay = QVBoxLayout()
        self._sys_items_lay.setContentsMargins(0, 0, 0, 0)
        self._sys_items_lay.setSpacing(4)
        root.addLayout(self._sys_items_lay)

        self._sep = QFrame(self)
        self._sep.setObjectName("LiveSourceSep")
        self._sep.setFixedHeight(1)
        root.addWidget(self._sep)

        app_hdr_row = QHBoxLayout()
        app_hdr_row.setContentsMargins(0, 2, 0, 0)
        app_hdr_row.setSpacing(6)
        self._app_hdr_lbl = QLabel("Applicazioni aperte (Audio isolato)", self)
        self._app_hdr_lbl.setObjectName("LiveSourceSectionLbl")
        app_hdr_row.addWidget(self._app_hdr_lbl, 1)

        self.refresh_btn = QPushButton("↻", self)
        self.refresh_btn.setObjectName("LiveSourceRefreshBtn")
        self.refresh_btn.setFixedSize(24, 24)
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.setToolTip("Aggiorna elenco applicazioni aperte")
        self.refresh_btn.clicked.connect(self.refresh_apps)
        app_hdr_row.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(app_hdr_row)

        self.apps_scroll = QScrollArea(self)
        self.apps_scroll.setObjectName("LiveSourceScroll")
        self.apps_scroll.setWidgetResizable(True)
        self.apps_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.apps_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.apps_scroll.setMaximumHeight(210)

        self._apps_container = QWidget(self.apps_scroll)
        self._apps_container.setStyleSheet("background: transparent; border: none;")
        self._apps_lay = QVBoxLayout(self._apps_container)
        self._apps_lay.setContentsMargins(0, 0, 2, 0)
        self._apps_lay.setSpacing(4)
        self.apps_scroll.setWidget(self._apps_container)
        root.addWidget(self.apps_scroll)

    def _clear_layout(self, lay: QVBoxLayout):
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.deleteLater()

    def _make_option_card(
        self,
        title: str,
        subtitle: str,
        selected: bool,
        badge_text: str = "",
        on_click=None,
    ) -> QFrame:
        card = QFrame(self)
        card.setObjectName("LiveSourceCardSelected" if selected else "LiveSourceCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        card.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(card)
        lay.setContentsMargins(9, 6, 9, 6)
        lay.setSpacing(2)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        t_lbl = QLabel(title, card)
        t_lbl.setObjectName("LiveSourceItemTitle")
        t_lbl.setWordWrap(True)
        top_row.addWidget(t_lbl, 1)

        if badge_text:
            b_lbl = QLabel(badge_text, card)
            b_lbl.setObjectName("LiveSourceAudioBadge")
            b_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            top_row.addWidget(b_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addLayout(top_row)

        if subtitle:
            s_lbl = QLabel(subtitle, card)
            s_lbl.setObjectName("LiveSourceItemSub")
            s_lbl.setWordWrap(True)
            lay.addWidget(s_lbl)

        if on_click is not None:
            def _press(ev):
                if ev.button() == Qt.MouseButton.LeftButton:
                    on_click()
                    ev.accept()
            card.mousePressEvent = _press

        return card

    def set_theme(self, dark_mode: bool, reading_mode: bool, accent_hex: str):
        self._dark_mode = bool(dark_mode)
        self._reading_mode = bool(reading_mode)
        self._accent = accent_hex or "#10B981"

        if reading_mode:
            bg = "#1F1813" if dark_mode else "#FAF3E6"
            bd = "#44372D" if dark_mode else "#D6C2A3"
            fg = "#F8EFE2" if dark_mode else "#2A1F14"
            muted = "#B6A58F" if dark_mode else "#786552"
            hover_bg = "#2D241D" if dark_mode else "#EFE2CB"
        else:
            bg = "#111827" if dark_mode else "#FFFFFF"
            bd = "#2B364B" if dark_mode else "#CBD5E1"
            fg = "#F1F5F9" if dark_mode else "#0F172A"
            muted = "#94A3B8" if dark_mode else "#64748B"
            hover_bg = "#1E293B" if dark_mode else "#F1F5F9"

        sel_bg = _hex_rgba(self._accent, 0.16)
        badge_bg = _hex_rgba("#10B981", 0.18)

        self.setStyleSheet(
            f"QFrame#LiveSourcePopover {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 10px; }}"
            f"QFrame#LiveSourceSep {{ background-color: {bd}; border: none; }}"
            f"QLabel#LiveSourceSectionLbl {{ color: {muted}; font-size: 10.5px; font-weight: 700; background: transparent; border: none; padding: 0 2px; }}"
            f"QPushButton#LiveSourceRefreshBtn {{ background: transparent; color: {muted}; border: 1px solid {bd}; border-radius: 6px; "
            f"font-size: 12px; font-weight: 700; min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; padding: 0px; margin: 0px; }}"
            f"QPushButton#LiveSourceRefreshBtn:hover {{ background-color: {hover_bg}; color: {fg}; }}"
            f"QScrollArea#LiveSourceScroll {{ background: transparent; border: none; }}"
            f"QFrame#LiveSourceCard {{ background-color: transparent; border: 1px solid transparent; border-radius: 7px; }}"
            f"QFrame#LiveSourceCard:hover {{ background-color: {hover_bg}; border: 1px solid {bd}; }}"
            f"QFrame#LiveSourceCardSelected {{ background-color: {sel_bg}; border: 1px solid {self._accent}; border-radius: 7px; }}"
            f"QLabel#LiveSourceItemTitle {{ color: {fg}; font-size: 11.5px; font-weight: 600; background: transparent; border: none; }}"
            f"QLabel#LiveSourceItemSub {{ color: {muted}; font-size: 10px; background: transparent; border: none; }}"
            f"QLabel#LiveSourceAudioBadge {{ background-color: {badge_bg}; color: #10B981; border: 1px solid #10B981; "
            f"border-radius: 4px; font-size: 9px; font-weight: 700; padding: 1px 5px; }}"
        )

    def _choose(self, source_mode: str, target_pid: int, display_label: str):
        self._current_mode = source_mode
        self._current_pid = int(target_pid or 0)
        self.hide()
        self.itemChosen.emit(source_mode, int(target_pid or 0), display_label)

    def rebuild_contents(
        self,
        current_mode: str,
        current_pid: int = 0,
        apps: Optional[List[Dict[str, Any]]] = None,
    ):
        self._current_mode = current_mode
        self._current_pid = int(current_pid or 0)

        self._clear_layout(self._sys_items_lay)
        sys_specs = [
            (SOURCE_SYSTEM, "Sistema intero (PC)", "Cattura tutto l'audio riprodotto dal PC", "Sistema (PC)"),
            (SOURCE_SYSTEM_MIC, "Sistema + Microfono", "Audio di sistema e microfono insieme", "Sistema + Mic"),
            (SOURCE_MIC, "Solo Microfono", "Solo voce dal microfono selezionato", "Microfono"),
        ]
        for mode_id, title, sub, pill_lbl in sys_specs:
            sel = (self._current_mode == mode_id)
            card = self._make_option_card(
                title=title,
                subtitle=sub,
                selected=sel,
                on_click=lambda m=mode_id, lbl=pill_lbl: self._choose(m, 0, lbl),
            )
            self._sys_items_lay.addWidget(card)

        self._rebuild_app_list(self._apps_provider() if apps is None else list(apps))

    def _rebuild_app_list(self, apps: List[Dict[str, Any]]):
        self._clear_layout(self._apps_lay)
        if not apps:
            empty = QLabel("Nessuna applicazione con finestra trovata.", self._apps_container)
            empty.setObjectName("LiveSourceItemSub")
            empty.setWordWrap(True)
            self._apps_lay.addWidget(empty)
            return

        for app in apps:
            pid = int(app.get("pid") or 0)
            app_name = str(app.get("app_name") or "Applicazione").strip()
            win_title = str(app.get("window_title") or "").strip()
            if win_title.lower() == app_name.lower():
                win_title = str(app.get("exe") or "").strip()
            elif len(win_title) > 54:
                win_title = win_title[:51].rstrip() + "..."
            has_audio = bool(app.get("has_audio"))
            sel = (self._current_mode == SOURCE_APP and self._current_pid == pid and pid > 0)
            card = self._make_option_card(
                title=app_name,
                subtitle=win_title,
                selected=sel,
                badge_text="AUDIO" if has_audio else "",
                on_click=lambda p=pid, nm=app_name: self._choose(SOURCE_APP, p, nm),
            )
            self._apps_lay.addWidget(card)
        self._apps_lay.addStretch(1)

    def refresh_apps(self):
        self._rebuild_app_list(self._apps_provider())

    def popup_below(self, anchor_btn: QWidget):
        self.adjustSize()
        pos = anchor_btn.mapToGlobal(QPoint(0, anchor_btn.height() + 6))
        screen = anchor_btn.screen()
        if screen is not None:
            geo = screen.availableGeometry()
            if pos.x() + self.width() > geo.right() - 8:
                pos.setX(max(geo.left() + 8, geo.right() - self.width() - 8))
            if pos.y() + self.sizeHint().height() > geo.bottom() - 8:
                pos.setY(anchor_btn.mapToGlobal(QPoint(0, -min(360, self.sizeHint().height()) - 6)).y())
        self.move(pos)
        self.show()


class LiveRecordBar(QFrame):
    """Barra Live Record per Sbobine in diretta (WASAPI System / Mic / Mix / Singola App)."""

    pauseToggled = pyqtSignal(bool)
    stopRequested = pyqtSignal()
    markerRequested = pyqtSignal()
    sourceChanged = pyqtSignal(str)
    sourceSelected = pyqtSignal(str, int, str)  # source_mode, target_pid, app_name
    autoScrollToggled = pyqtSignal(bool)
    diarizationToggled = pyqtSignal(bool)
    renameSpeakersRequested = pyqtSignal()

    _MODE_LABELS = {
        SOURCE_SYSTEM: "Sistema (PC)",
        SOURCE_SYSTEM_MIC: "Sistema + Mic",
        SOURCE_MIC: "Microfono",
    }

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("LiveRecordBar")
        self.setFixedHeight(48)
        self._paused: bool = False
        self._dark_mode: bool = True
        self._reading_mode: bool = False
        self._palette: Dict[str, str] = {}
        self._source_mode: str = SOURCE_SYSTEM
        self._target_pid: int = 0
        self._source_label: str = "Sistema (PC)"

        self._popover = _SourcePickerPopover(self)
        self._popover.itemChosen.connect(self._on_popover_item_chosen)

        self._build_ui()
        self.set_theme(True, False, {})
        self.hide()

    def _build_ui(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(6)

        self.orb_vu = _OrbVuIndicator(self)
        lay.addWidget(self.orb_vu, 0, Qt.AlignmentFlag.AlignVCenter)

        self.timer_lbl = QLabel("00:00", self)
        self.timer_lbl.setObjectName("LiveRecTimer")
        f_mono = QFont("Consolas", 10)
        f_mono.setBold(True)
        self.timer_lbl.setFont(f_mono)
        self.timer_lbl.setMinimumWidth(46)
        self.timer_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.timer_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.source_btn = QPushButton("Sistema (PC) ▾", self)
        self.source_btn.setObjectName("LiveRecSourceBtn")
        self.source_btn.setFixedHeight(28)
        self.source_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.source_btn.setToolTip("Scegli sorgente audio o singola applicazione da registrare")
        self.source_btn.clicked.connect(self._open_source_popover)
        lay.addWidget(self.source_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.status_lbl = QLabel("In ascolto...", self)
        self.status_lbl.setObjectName("LiveRecStatus")
        self.status_lbl.setMinimumWidth(52)
        self.status_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.status_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

        self.btn_diarize = QPushButton("Voci", self)
        self.btn_diarize.setObjectName("LiveRecSecondaryToggle")
        self.btn_diarize.setCheckable(True)
        self.btn_diarize.setChecked(True)
        self.btn_diarize.setFixedHeight(28)
        self.btn_diarize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_diarize.setToolTip(
            "Riconosci automaticamente cambi di voce (Parlante 1, Parlante 2...) mantenendo coerenza"
        )
        self.btn_diarize.toggled.connect(self.diarizationToggled.emit)
        lay.addWidget(self.btn_diarize, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_rename_speakers = QPushButton("Parlanti", self)
        self.btn_rename_speakers.setObjectName("LiveRecGhostBtn")
        self.btn_rename_speakers.setFixedHeight(28)
        self.btn_rename_speakers.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rename_speakers.setToolTip("Rinomina i parlanti in tutta la nota e nei turni live successivi")
        self.btn_rename_speakers.clicked.connect(self.renameSpeakersRequested.emit)
        lay.addWidget(self.btn_rename_speakers, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_autoscroll = QPushButton("Auto-scroll", self)
        self.btn_autoscroll.setObjectName("LiveRecSecondaryToggle")
        self.btn_autoscroll.setCheckable(True)
        self.btn_autoscroll.setChecked(True)
        self.btn_autoscroll.setFixedHeight(28)
        self.btn_autoscroll.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_autoscroll.setToolTip(
            "Segui automaticamente i nuovi segmenti in fondo alla nota (disattiva mentre modifichi sopra)"
        )
        self.btn_autoscroll.toggled.connect(self.autoScrollToggled.emit)
        lay.addWidget(self.btn_autoscroll, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_marker = QPushButton("Marcatore", self)
        self.btn_marker.setObjectName("LiveRecGhostBtn")
        self.btn_marker.setFixedHeight(28)
        self.btn_marker.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_marker.setToolTip("Inserisci marcatore [MM:SS] al cursore")
        self.btn_marker.clicked.connect(self.markerRequested.emit)
        lay.addWidget(self.btn_marker, 0, Qt.AlignmentFlag.AlignVCenter)

        self._tools_sep = QFrame(self)
        self._tools_sep.setObjectName("LiveRecToolsSep")
        self._tools_sep.setFixedSize(1, 18)
        lay.addWidget(self._tools_sep, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_pause = QPushButton("Pausa", self)
        self.btn_pause.setObjectName("LiveRecPauseBtn")
        self.btn_pause.setCheckable(True)
        self.btn_pause.setFixedHeight(28)
        self.btn_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pause.toggled.connect(self._on_pause_btn_toggled)
        lay.addWidget(self.btn_pause, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_stop = QPushButton("Stop && Salva", self)
        self.btn_stop.setObjectName("LiveRecStopBtn")
        self.btn_stop.setFixedHeight(28)
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.clicked.connect(self.stopRequested.emit)
        lay.addWidget(self.btn_stop, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_theme(self, dark_mode: bool, reading_mode: bool, palette: Optional[Dict[str, str]] = None):
        self._dark_mode = bool(dark_mode)
        self._reading_mode = bool(reading_mode)
        self._palette = dict(palette or {})

        if reading_mode:
            bg = "#241D17" if dark_mode else "#F3E8D2"
            bd = "#44372D" if dark_mode else "#DECBA8"
            fg = "#F8EFE2" if dark_mode else "#2A1F14"
            muted = "#C4B5A0" if dark_mode else "#6B5A48"
            btn_bg = "#33281F" if dark_mode else "#E5D3B3"
            hover_bg = "#3E3126" if dark_mode else "#DEC8A0"
        else:
            bg = "#131926" if dark_mode else "#F1F5F9"
            bd = "#293548" if dark_mode else "#CBD5E1"
            fg = "#F1F5F9" if dark_mode else "#0F172A"
            muted = "#94A3B8" if dark_mode else "#475569"
            btn_bg = "#1E293B" if dark_mode else "#FFFFFF"
            hover_bg = "#2B384F" if dark_mode else "#E2E8F0"

        accent = self._palette.get("accent") or self._palette.get("nav_checked_border") or "#10B981"
        active_tint = _hex_rgba(accent, 0.16)
        pause_tint = _hex_rgba("#F59E0B", 0.18)

        self._popover.set_theme(dark_mode, reading_mode, accent)
        self.setStyleSheet(
            f"QFrame#LiveRecordBar {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 8px; margin: 0px; }}"
            f"QFrame#LiveRecToolsSep {{ background-color: {bd}; border: none; }}"
            f"QLabel#LiveRecTimer {{ color: {fg}; background: transparent; border: none; }}"
            f"QLabel#LiveRecStatus {{ color: {muted}; font-size: 11px; background: transparent; border: none; }}"
            f"QPushButton#LiveRecSourceBtn {{ background-color: {btn_bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 6px; padding: 0 10px; margin: 0px; min-height: 26px; max-height: 26px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton#LiveRecSourceBtn:hover {{ background-color: {hover_bg}; }}"
            f"QPushButton#LiveRecGhostBtn, QPushButton#LiveRecSecondaryToggle {{ background-color: transparent; color: {muted}; "
            f"border: 1px solid {bd}; border-radius: 6px; padding: 0 10px; margin: 0px; min-height: 26px; max-height: 26px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton#LiveRecGhostBtn:hover, QPushButton#LiveRecSecondaryToggle:hover {{ background-color: {hover_bg}; color: {fg}; }}"
            f"QPushButton#LiveRecSecondaryToggle:checked {{ background-color: {active_tint}; color: {fg}; border: 1px solid {accent}; font-weight: 600; }}"
            f"QPushButton#LiveRecPauseBtn {{ background-color: {btn_bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 6px; padding: 0 10px; margin: 0px; min-height: 26px; max-height: 26px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton#LiveRecPauseBtn:hover {{ background-color: {hover_bg}; }}"
            f"QPushButton#LiveRecPauseBtn:checked {{ background-color: {pause_tint}; color: #F59E0B; border: 1px solid #F59E0B; font-weight: 700; }}"
            f"QPushButton#LiveRecStopBtn {{ background-color: #DC2626; color: #FFFFFF; border: 1px solid #B91C1C; "
            f"border-radius: 6px; padding: 0 12px; margin: 0px; min-height: 26px; max-height: 26px; font-size: 11px; font-weight: 700; }}"
            f"QPushButton#LiveRecStopBtn:hover {{ background-color: #B91C1C; }}"
            f"QPushButton#LiveRecStopBtn:disabled {{ background-color: #7F1D1D; color: #FCA5A5; border-color: #7F1D1D; }}"
        )

    def _open_source_popover(self):
        self._popover.rebuild_contents(self._source_mode, self._target_pid)
        self._popover.popup_below(self.source_btn)

    def _update_source_button_text(self, label: str):
        clean = (label or self._MODE_LABELS.get(self._source_mode) or "Sistema (PC)").strip()
        if len(clean) > 20:
            clean = clean[:18].rstrip() + "…"
        self._source_label = clean
        self.source_btn.setText(f"{clean} ▾")

    def _on_popover_item_chosen(self, source_mode: str, target_pid: int, display_label: str):
        self._source_mode = source_mode
        self._target_pid = int(target_pid or 0)
        self._update_source_button_text(display_label)
        self.sourceSelected.emit(source_mode, self._target_pid, display_label)
        self.sourceChanged.emit(source_mode)

    def _on_pause_btn_toggled(self, checked: bool):
        self._paused = bool(checked)
        self.btn_pause.setText("Riprendi" if self._paused else "Pausa")
        self.orb_vu.set_paused(self._paused)
        self.pauseToggled.emit(self._paused)

    def start_visual_session(
        self,
        source_mode: str = SOURCE_SYSTEM,
        target_pid: int = 0,
        source_label: str = "",
    ):
        self._paused = False
        self._source_mode = source_mode
        self._target_pid = int(target_pid or 0)
        self._update_source_button_text(source_label or self._MODE_LABELS.get(source_mode, "Sistema (PC)"))

        self.btn_pause.blockSignals(True)
        self.btn_pause.setChecked(False)
        self.btn_pause.setText("Pausa")
        self.btn_pause.blockSignals(False)

        self.btn_diarize.blockSignals(True)
        self.btn_diarize.setChecked(True)
        self.btn_diarize.blockSignals(False)

        self.btn_autoscroll.blockSignals(True)
        self.btn_autoscroll.setChecked(True)
        self.btn_autoscroll.blockSignals(False)

        self.timer_lbl.setText("00:00")
        self.status_lbl.setText("In ascolto...")
        self.btn_stop.setEnabled(True)
        self.orb_vu.set_paused(False)
        self.orb_vu.set_level(0.0)
        self.orb_vu.set_recording_active(True)
        self.show()

    def update_telemetry(self, vu_level: float, elapsed_ms: int):
        self.orb_vu.set_level(vu_level)
        self.timer_lbl.setText(format_live_timestamp(elapsed_ms))

    def set_status_text(self, text: str):
        self.status_lbl.setText(text or "")

    def set_paused_state(self, paused: bool):
        self.btn_pause.setChecked(bool(paused))

    def stop_visual_session(self):
        self._paused = False
        self.orb_vu.set_paused(False)
        self.orb_vu.set_recording_active(False)
        self.hide()
