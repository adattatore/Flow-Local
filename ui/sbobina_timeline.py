"""
Timeline verticale sincronizzata per le sbobine di FlowNotes.
Mostra una barra laterale interattiva accanto all'editor con i minutaggi
([HH:MM:SS] o segmenti Whisper allineati), il cursore animato sincronizzato
alla riproduzione di AudioSyncBar e il seek immediato su clic / trascinamento.
"""

from __future__ import annotations

import bisect
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QMouseEvent, QPainter, QPen
from PyQt6.QtWidgets import QWidget


class SbobinaTimelineWidget(QWidget):
    """Barra verticale del tempo sincronizzata per ogni riga della sbobina."""

    seekRequested = pyqtSignal(int)

    def __init__(self, editor, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._editor = editor
        self._dark_mode: bool = True
        self._reading_mode: bool = False
        self._accent_color: QColor = QColor("#6366F1")

        self._entries: List[Dict[str, Any]] = []
        self._playback_ms: int = 0
        self._duration_ms: int = 0
        self._hovered_idx: int = -1
        self._is_dragging: bool = False

        self.setObjectName("SbobinaTimelineWidget")
        self.setFixedWidth(74)
        self.setMouseTracking(True)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(80)
        self._refresh_timer.timeout.connect(self.rebuild_entries)

        if self._editor is not None:
            vbar = self._editor.verticalScrollBar()
            if vbar is not None:
                vbar.valueChanged.connect(self.update)
                vbar.rangeChanged.connect(self.update)
            self._editor.markdownModified.connect(self._schedule_refresh)
            if hasattr(self._editor, "audioSyncDataChanged"):
                self._editor.audioSyncDataChanged.connect(self.rebuild_entries)

    def set_theme(self, dark_mode: bool, reading_mode: bool, accent_hex: str = "#6366F1"):
        self._dark_mode = bool(dark_mode)
        self._reading_mode = bool(reading_mode)
        col = QColor(accent_hex or "#6366F1")
        if col.isValid():
            self._accent_color = col
        self.update()

    def _schedule_refresh(self):
        self._refresh_timer.start()

    def rebuild_entries(self):
        if self._editor is None or not hasattr(self._editor, "get_block_timestamp_entries"):
            self._entries = []
        else:
            self._entries = list(self._editor.get_block_timestamp_entries() or [])
        self.update()

    def entries(self) -> List[Dict[str, Any]]:
        return list(self._entries)

    def has_timeline_data(self) -> bool:
        return len(self._entries) > 0

    def set_playback_position_ms(self, pos_ms: int):
        self._playback_ms = max(0, int(pos_ms))
        self.update()

    def set_duration_ms(self, dur_ms: int):
        self._duration_ms = max(0, int(dur_ms))
        self.update()

    def _viewport_y_offset(self) -> float:
        if self._editor is None:
            return 0.0
        vp = self._editor.viewport()
        if vp is None:
            return 0.0
        if self.isVisible() and vp.isVisible():
            try:
                return float(self.mapFromGlobal(vp.mapToGlobal(QPoint(0, 0))).y())
            except Exception:
                pass
        return float(vp.y())

    def _compute_node_points(self) -> List[Tuple[float, Dict[str, Any]]]:
        """Calcola la coordinata Y nel widget per ciascun blocco con timestamp."""
        if self._editor is None or not self._entries:
            return []
        doc = self._editor.document()
        doc_layout = doc.documentLayout()
        vbar = self._editor.verticalScrollBar()
        vy = -float(vbar.value()) if vbar is not None else 0.0
        vp_top = self._viewport_y_offset()

        pts: List[Tuple[float, Dict[str, Any]]] = []
        for entry in self._entries:
            blk = doc.findBlockByNumber(int(entry["block_number"]))
            if not blk.isValid():
                continue
            b_rect = doc_layout.blockBoundingRect(blk).translated(0.0, vy + vp_top)
            line_h = float(b_rect.height())
            blk_lay = blk.layout()
            if blk_lay is not None and blk_lay.lineCount() > 0:
                lh = float(blk_lay.lineAt(0).height() or 0.0)
                if lh > 0.0:
                    line_h = lh
            y_center = b_rect.top() + max(10.0, line_h / 2.0)
            pts.append((y_center, entry))
        return pts

    def _active_entry_index(self, pts: List[Tuple[float, Dict[str, Any]]], pos_ms: int) -> int:
        if not pts:
            return -1
        starts = [int(e["start_ms"]) for _, e in pts]
        idx = bisect.bisect_right(starts, int(pos_ms)) - 1
        return max(0, idx) if pos_ms >= starts[0] else 0

    def playhead_y_for_ms(self, pos_ms: int) -> Optional[float]:
        """Calcola la posizione Y interpolata del cursore di riproduzione."""
        pts = self._compute_node_points()
        if not pts:
            return None
        pos = max(0, int(pos_ms))
        if len(pts) == 1:
            return pts[0][0]
        first_ms = int(pts[0][1]["start_ms"])
        if pos <= first_ms:
            return pts[0][0]
        for idx in range(len(pts) - 1):
            y0, e0 = pts[idx]
            y1, e1 = pts[idx + 1]
            s0 = int(e0["start_ms"])
            s1 = int(e1["start_ms"])
            if s0 <= pos <= s1:
                if s1 <= s0:
                    return y0
                ratio = (pos - s0) / float(s1 - s0)
                return y0 + (y1 - y0) * ratio
        last_y, last_e = pts[-1]
        last_end = max(int(last_e.get("end_ms") or last_e["start_ms"]), self._duration_ms)
        if last_end > int(last_e["start_ms"]):
            extra = min(1.0, (pos - int(last_e["start_ms"])) / float(last_end - int(last_e["start_ms"])))
            return last_y + extra * 14.0
        return last_y

    def _ms_for_y(self, y_pos: float) -> Optional[int]:
        pts = self._compute_node_points()
        if not pts:
            return None
        # Trova il nodo più vicino o interpola tra i due adiacenti
        best_idx = min(range(len(pts)), key=lambda i: abs(pts[i][0] - y_pos))
        if abs(pts[best_idx][0] - y_pos) <= 10.0 or len(pts) == 1:
            return int(pts[best_idx][1]["start_ms"])
        if y_pos <= pts[0][0]:
            return int(pts[0][1]["start_ms"])
        if y_pos >= pts[-1][0]:
            return int(pts[-1][1]["start_ms"])
        for i in range(len(pts) - 1):
            y0, e0 = pts[i]
            y1, e1 = pts[i + 1]
            if y0 <= y_pos <= y1 and y1 > y0:
                ratio = (y_pos - y0) / float(y1 - y0)
                s0 = int(e0["start_ms"])
                s1 = int(e1["start_ms"])
                return int(round(s0 + (s1 - s0) * ratio))
        return int(pts[best_idx][1]["start_ms"])

    def mouseMoveEvent(self, event: QMouseEvent):
        pts = self._compute_node_points()
        y_f = float(event.position().y())
        new_hov = -1
        best_dist = 13.0
        for idx, (ny, _entry) in enumerate(pts):
            d = abs(ny - y_f)
            if d < best_dist:
                best_dist = d
                new_hov = idx
        if new_hov != self._hovered_idx:
            self._hovered_idx = new_hov
            self.update()
        self.setCursor(Qt.CursorShape.PointingHandCursor if pts else Qt.CursorShape.ArrowCursor)
        if self._is_dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            target_ms = self._ms_for_y(y_f)
            if target_ms is not None:
                self._playback_ms = target_ms
                self.seekRequested.emit(target_ms)
                self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hovered_idx != -1:
            self._hovered_idx = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._is_dragging = True
            target_ms = self._ms_for_y(float(event.position().y()))
            if target_ms is not None:
                self._playback_ms = target_ms
                self.seekRequested.emit(target_ms)
                self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        self._is_dragging = False
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        rail_x = w - 13.0

        if self._reading_mode:
            rail_col = QColor("#44372D" if self._dark_mode else "#D6C5A7")
            tick_col = QColor("#A3917B" if self._dark_mode else "#7D6B57")
            sep_col = QColor("#3A2F26" if self._dark_mode else "#E2D2B5")
        else:
            rail_col = QColor("#2D3748" if self._dark_mode else "#CBD5E1")
            tick_col = QColor("#64748B" if self._dark_mode else "#64748B")
            sep_col = QColor(148, 163, 184, 38 if self._dark_mode else 55)

        # Sottile divisore destro tra timeline e foglio editor
        painter.setPen(QPen(sep_col, 1.0))
        painter.drawLine(QPointF(w - 1.0, 6.0), QPointF(w - 1.0, h - 6.0))

        pts = self._compute_node_points()
        if not pts:
            painter.end()
            return

        # Linea verticale principale (binario della timeline)
        rail_top = max(8.0, min(pts[0][0], h - 10.0))
        rail_bot = min(h - 8.0, max(pts[-1][0], 10.0))
        if rail_bot <= rail_top:
            rail_top, rail_bot = 8.0, max(16.0, h - 8.0)

        painter.setPen(QPen(rail_col, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(rail_x, rail_top), QPointF(rail_x, rail_bot))

        play_y = self.playhead_y_for_ms(self._playback_ms)
        if play_y is not None:
            clamped_py = max(rail_top, min(rail_bot, play_y))
            accent_rail = QColor(self._accent_color)
            accent_rail.setAlpha(210)
            painter.setPen(QPen(accent_rail, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(rail_x, rail_top), QPointF(rail_x, clamped_py))

        active_idx = self._active_entry_index(pts, self._playback_ms)

        lbl_font = QFont("Consolas", 8)
        if not lbl_font.exactMatch():
            lbl_font = QFont("Segoe UI", 8)
        painter.setFont(lbl_font)

        last_label_y = -100.0
        min_gap = 18.0

        for idx, (ny, entry) in enumerate(pts):
            if ny < -16.0 or ny > h + 16.0:
                continue
            is_active = (idx == active_idx)
            is_hovered = (idx == self._hovered_idx)
            is_passed = (play_y is not None and ny <= play_y)

            if is_active or is_hovered:
                halo = QColor(self._accent_color)
                halo.setAlpha(60)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(halo))
                painter.drawEllipse(QPointF(rail_x, ny), 7.5, 7.5)

            dot_col = self._accent_color if (is_active or is_hovered or is_passed) else tick_col
            dot_r = 4.0 if (is_active or is_hovered) else 2.8
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(dot_col))
            painter.drawEllipse(QPointF(rail_x, ny), dot_r, dot_r)

            can_draw_label = is_active or is_hovered or (abs(ny - last_label_y) >= min_gap)
            if can_draw_label:
                last_label_y = ny
                if is_active or is_hovered:
                    txt_col = self._accent_color.lighter(125) if self._dark_mode else self._accent_color.darker(120)
                    f_bold = QFont(lbl_font)
                    f_bold.setWeight(QFont.Weight.Bold)
                    painter.setFont(f_bold)
                else:
                    txt_col = tick_col
                    painter.setFont(lbl_font)
                painter.setPen(QPen(txt_col))
                lbl_rect = QRectF(4.0, ny - 8.5, rail_x - 10.0, 17.0)
                painter.drawText(
                    lbl_rect,
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    str(entry["label"]),
                )

        # Playhead orizzontale morbido sul binario
        if play_y is not None and -8.0 <= play_y <= h + 8.0:
            ph_col = QColor(self._accent_color)
            painter.setPen(QPen(ph_col, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(rail_x - 6.0, play_y), QPointF(w - 2.0, play_y))

        painter.end()
