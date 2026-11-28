"""
Barra compatta contestuale per la registrazione audio di sistema live (WASAPI)
con trascrizione in tempo reale e VU-meter integrato.
"""

from __future__ import annotations

from typing import Dict, Optional

from PyQt6.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from core.live_recorder import (
    SOURCE_MIC,
    SOURCE_SYSTEM,
    SOURCE_SYSTEM_MIC,
    format_live_timestamp,
)


class _VuLevelMeter(QWidget):
    """Indicatore livello audio compatto disegnato nativamente con QPainter."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._level: float = 0.0
        self._dark_mode: bool = True
        self._accent: QColor = QColor("#10B981")
        self.setFixedSize(74, 10)

    def set_level(self, level: float):
        self._level = max(0.0, min(1.0, float(level)))
        self.update()

    def set_theme(self, dark_mode: bool, accent_hex: str = "#10B981"):
        self._dark_mode = bool(dark_mode)
        c = QColor(accent_hex or "#10B981")
        if c.isValid():
            self._accent = c
        self.update()

    def paintEvent(self, event):
        _ = event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        track_col = QColor(148, 163, 184, 52 if self._dark_mode else 70)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(track_col))
        p.drawRoundedRect(QRectF(0.0, 1.0, w, h - 2.0), 4.0, 4.0)

        fill_w = w * self._level
        if fill_w > 1.5:
            bar_col = QColor("#EF4444" if self._level > 0.85 else self._accent)
            p.setBrush(QBrush(bar_col))
            p.drawRoundedRect(QRectF(0.0, 1.0, fill_w, h - 2.0), 4.0, 4.0)
        p.end()


class LiveRecordBar(QFrame):
    """Barra Live Record per Sbobine in diretta (WASAPI System / Mic / Mix)."""

    pauseToggled = pyqtSignal(bool)
    stopRequested = pyqtSignal()
    markerRequested = pyqtSignal()
    sourceChanged = pyqtSignal(str)
    autoScrollToggled = pyqtSignal(bool)
    diarizationToggled = pyqtSignal(bool)
    renameSpeakersRequested = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("LiveRecordBar")
        self.setFixedHeight(44)
        self._paused: bool = False
        self._blink_on: bool = True
        self._dark_mode: bool = True
        self._reading_mode: bool = False
        self._palette: Dict[str, str] = {}

        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(500)
        self._blink_timer.timeout.connect(self._on_blink_tick)

        self._build_ui()
        self.set_theme(True, False, {})
        self.hide()

    def _build_ui(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)

        self.rec_dot = QLabel("●", self)
        self.rec_dot.setObjectName("LiveRecDot")
        self.rec_dot.setFixedWidth(14)
        self.rec_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.rec_dot)

        self.timer_lbl = QLabel("00:00", self)
        self.timer_lbl.setObjectName("LiveRecTimer")
        f_mono = QFont("Consolas", 10)
        f_mono.setBold(True)
        self.timer_lbl.setFont(f_mono)
        self.timer_lbl.setMinimumWidth(46)
        lay.addWidget(self.timer_lbl)

        self.vu_meter = _VuLevelMeter(self)
        lay.addWidget(self.vu_meter)

        self.source_combo = QComboBox(self)
        self.source_combo.setObjectName("LiveRecSourceCombo")
        self.source_combo.setFixedHeight(26)
        self.source_combo.addItem("Sistema (PC)", SOURCE_SYSTEM)
        self.source_combo.addItem("Sistema + Mic", SOURCE_SYSTEM_MIC)
        self.source_combo.addItem("Microfono", SOURCE_MIC)
        self.source_combo.setToolTip("Seleziona la sorgente audio da registrare e sbobinare live")
        self.source_combo.currentIndexChanged.connect(self._on_source_combo_changed)
        lay.addWidget(self.source_combo)

        self.status_lbl = QLabel("In ascolto...", self)
        self.status_lbl.setObjectName("LiveRecStatus")
        self.status_lbl.setMinimumWidth(56)
        lay.addWidget(self.status_lbl, 1)

        self.btn_diarize = QPushButton("Voci", self)
        self.btn_diarize.setObjectName("LiveRecDiarizeBtn")
        self.btn_diarize.setCheckable(True)
        self.btn_diarize.setChecked(True)
        self.btn_diarize.setFixedHeight(26)
        self.btn_diarize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_diarize.setToolTip(
            "Riconosci automaticamente cambi di voce (Parlante 1, Parlante 2...) mantenendo coerenza"
        )
        self.btn_diarize.toggled.connect(self.diarizationToggled.emit)
        lay.addWidget(self.btn_diarize)

        self.btn_rename_speakers = QPushButton("Parlanti", self)
        self.btn_rename_speakers.setObjectName("LiveRecMarkerBtn")
        self.btn_rename_speakers.setFixedHeight(26)
        self.btn_rename_speakers.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rename_speakers.setToolTip("Rinomina i parlanti in tutta la nota e nei turni live successivi")
        self.btn_rename_speakers.clicked.connect(self.renameSpeakersRequested.emit)
        lay.addWidget(self.btn_rename_speakers)

        self.btn_autoscroll = QPushButton("Auto-scroll", self)
        self.btn_autoscroll.setObjectName("LiveRecAutoScrollBtn")
        self.btn_autoscroll.setCheckable(True)
        self.btn_autoscroll.setChecked(True)
        self.btn_autoscroll.setFixedHeight(26)
        self.btn_autoscroll.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_autoscroll.setToolTip(
            "Segui automaticamente i nuovi segmenti in fondo alla nota (disattiva mentre modifichi sopra)"
        )
        self.btn_autoscroll.toggled.connect(self.autoScrollToggled.emit)
        lay.addWidget(self.btn_autoscroll)

        self.btn_marker = QPushButton("Marcatore", self)
        self.btn_marker.setObjectName("LiveRecMarkerBtn")
        self.btn_marker.setFixedHeight(26)
        self.btn_marker.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_marker.setToolTip("Inserisci marcatore [MM:SS] al cursore")
        self.btn_marker.clicked.connect(self.markerRequested.emit)
        lay.addWidget(self.btn_marker)

        self.btn_pause = QPushButton("Pausa", self)
        self.btn_pause.setObjectName("LiveRecPauseBtn")
        self.btn_pause.setCheckable(True)
        self.btn_pause.setFixedHeight(26)
        self.btn_pause.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pause.toggled.connect(self._on_pause_btn_toggled)
        lay.addWidget(self.btn_pause)

        self.btn_stop = QPushButton("Stop & Salva", self)
        self.btn_stop.setObjectName("LiveRecStopBtn")
        self.btn_stop.setFixedHeight(26)
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop.clicked.connect(self.stopRequested.emit)
        lay.addWidget(self.btn_stop)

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
        else:
            bg = "#131926" if dark_mode else "#F1F5F9"
            bd = "#293548" if dark_mode else "#CBD5E1"
            fg = "#F1F5F9" if dark_mode else "#0F172A"
            muted = "#94A3B8" if dark_mode else "#475569"
            btn_bg = "#1E293B" if dark_mode else "#FFFFFF"

        accent = self._palette.get("accent") or "#10B981"
        self.vu_meter.set_theme(dark_mode, accent)
        self.setStyleSheet(
            f"QFrame#LiveRecordBar {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 8px; }}"
            f"QLabel#LiveRecTimer {{ color: {fg}; background: transparent; }}"
            f"QLabel#LiveRecStatus {{ color: {muted}; font-size: 11px; background: transparent; }}"
            f"QComboBox#LiveRecSourceCombo {{ background-color: {btn_bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 6px; padding: 2px 8px; font-size: 11px; }}"
            f"QPushButton#LiveRecMarkerBtn, QPushButton#LiveRecPauseBtn, QPushButton#LiveRecAutoScrollBtn, QPushButton#LiveRecDiarizeBtn {{ background-color: {btn_bg}; color: {fg}; "
            f"border: 1px solid {bd}; border-radius: 6px; padding: 3px 10px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton#LiveRecMarkerBtn:hover, QPushButton#LiveRecPauseBtn:hover, QPushButton#LiveRecAutoScrollBtn:hover, QPushButton#LiveRecDiarizeBtn:hover {{ background-color: #334155; color: #FFFFFF; }}"
            f"QPushButton#LiveRecAutoScrollBtn:checked, QPushButton#LiveRecDiarizeBtn:checked {{ background-color: {accent}; color: #0F172A; border: 1px solid {accent}; font-weight: 700; }}"
            f"QPushButton#LiveRecStopBtn {{ background-color: #DC2626; color: #FFFFFF; border: 1px solid #B91C1C; "
            f"border-radius: 6px; padding: 3px 10px; font-size: 11px; font-weight: 700; }}"
            f"QPushButton#LiveRecStopBtn:hover {{ background-color: #B91C1C; }}"
        )
        self._refresh_dot_style()

    def _refresh_dot_style(self):
        if self._paused:
            col = "#F59E0B"
        elif self._blink_on:
            col = "#EF4444"
        else:
            col = "#7F1D1D"
        self.rec_dot.setStyleSheet(f"color: {col}; font-size: 12px; background: transparent;")

    def _on_blink_tick(self):
        if not self._paused:
            self._blink_on = not self._blink_on
            self._refresh_dot_style()

    def _on_source_combo_changed(self, idx: int):
        src = str(self.source_combo.itemData(idx) or SOURCE_SYSTEM)
        self.sourceChanged.emit(src)

    def _on_pause_btn_toggled(self, checked: bool):
        self._paused = bool(checked)
        self.btn_pause.setText("Riprendi" if self._paused else "Pausa")
        self._refresh_dot_style()
        self.pauseToggled.emit(self._paused)

    def start_visual_session(self, source_mode: str = SOURCE_SYSTEM):
        self._paused = False
        self._blink_on = True
        self.btn_pause.blockSignals(True)
        self.btn_pause.setChecked(False)
        self.btn_pause.setText("Pausa")
        self.btn_pause.blockSignals(False)

        if hasattr(self, "btn_diarize"):
            self.btn_diarize.blockSignals(True)
            self.btn_diarize.setChecked(True)
            self.btn_diarize.blockSignals(False)

        if hasattr(self, "btn_autoscroll"):
            self.btn_autoscroll.blockSignals(True)
            self.btn_autoscroll.setChecked(True)
            self.btn_autoscroll.blockSignals(False)

        self.source_combo.blockSignals(True)
        idx = self.source_combo.findData(source_mode)
        if idx >= 0:
            self.source_combo.setCurrentIndex(idx)
        self.source_combo.blockSignals(False)

        self.timer_lbl.setText("00:00")
        self.vu_meter.set_level(0.0)
        self.status_lbl.setText("In ascolto...")
        self.btn_stop.setEnabled(True)
        self._refresh_dot_style()
        self._blink_timer.start()
        self.show()

    def update_telemetry(self, vu_level: float, elapsed_ms: int):
        self.vu_meter.set_level(vu_level)
        self.timer_lbl.setText(format_live_timestamp(elapsed_ms))

    def set_status_text(self, text: str):
        self.status_lbl.setText(text or "")

    def set_paused_state(self, paused: bool):
        self.btn_pause.setChecked(bool(paused))

    def stop_visual_session(self):
        self._blink_timer.stop()
        self._paused = False
        self.vu_meter.set_level(0.0)
        self.hide()
