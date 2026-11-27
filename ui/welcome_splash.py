"""
StartupWelcomeOverlay & StartupAnimationPreviewWidget (PyQt6)

Animazioni di apertura non invasive, ad alta reattività e coerenti con l'identità
dei 3 fuochi di FlowLocal (Ciano #38BDF8, Viola #A855F7, Smeraldo #10B981):
1. orb_ignition : Orb Ignition + Impulso Sonar (Consigliato · ~0.6s)
2. orb_docking  : Orb Docking — scia dei 3 fuochi che atterra sull'Orb (~0.65s)
3. top_pill     : Pillola Dynamic Island sul bordo superiore (~1.45s)
4. aurora_sweep : Aurora Edge Sweep lungo il bordo superiore (~0.6s)
5. none         : Nessuna animazione (apertura istantanea)

Tutte le finestre overlay mantengono sempre attive le window flags click-through e
zero-focus-steal previste da AGENTS.md §1.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable, Dict, Optional, Tuple

from PyQt6.QtCore import Qt, QTimer, QPoint, QPointF, QRect, QRectF, QSettings
from PyQt6.QtGui import (
    QPainter,
    QPainterPath,
    QColor,
    QLinearGradient,
    QRadialGradient,
    QPen,
    QFont,
    QFontMetrics,
    QCursor,
    QGuiApplication,
)
from PyQt6.QtWidgets import QApplication, QSizePolicy, QWidget

from database import db


STARTUP_ANIMATION_SETTING_KEY = "startup_animation_style"
DEFAULT_STARTUP_ANIMATION = "orb_ignition"

STARTUP_ANIMATION_MODES: Tuple[Dict[str, str], ...] = (
    {
        "key": "orb_ignition",
        "label": "Orb Ignition",
        "short_label": "Orb Ignition",
        "duration_label": "Consigliato · ~0.6s",
        "description": "Risveglio rapido dei 3 fuochi dell'Orb con un sottile impulso sonar trasparente, zero intrusione.",
    },
    {
        "key": "orb_docking",
        "label": "Orb Docking",
        "short_label": "Orb Docking",
        "duration_label": "~0.65s",
        "description": "La scia dei 3 fuochi parte dal basso e atterra dentro l'Orb dell'Hub accendendolo.",
    },
    {
        "key": "top_pill",
        "label": "Pillola Dynamic Island",
        "short_label": "Dynamic Island",
        "duration_label": "~1.4s",
        "description": "Micro-pillola coerente col tema sul bordo alto dell'Hub con il saluto e stato pronto.",
    },
    {
        "key": "aurora_sweep",
        "label": "Aurora Edge Sweep",
        "short_label": "Aurora Sweep",
        "duration_label": "~0.6s",
        "description": "Fascio luminoso ciano-viola-smeraldo che scorre lungo il bordo superiore senza testo extra.",
    },
    {
        "key": "none",
        "label": "Nessuna",
        "short_label": "Nessuna",
        "duration_label": "Istantaneo",
        "description": "Nessuna animazione all'avvio: l'applicazione si apre immediatamente.",
    },
)

_MODE_MAP: Dict[str, Dict[str, str]] = {m["key"]: m for m in STARTUP_ANIMATION_MODES}


def normalize_startup_animation_mode(mode: Optional[str]) -> str:
    key = (mode or "").strip().lower()
    if key in _MODE_MAP:
        return key
    return DEFAULT_STARTUP_ANIMATION


def get_saved_startup_animation_mode() -> str:
    try:
        raw = db.get_setting(STARTUP_ANIMATION_SETTING_KEY, DEFAULT_STARTUP_ANIMATION)
    except Exception:
        raw = DEFAULT_STARTUP_ANIMATION
    return normalize_startup_animation_mode(raw)


def resolve_welcome_greeting(mark_launched: bool = True) -> tuple[str, bool]:
    """Determina 'Benvenuto' al primo avvio sulla macchina o 'Bentornato' agli avvii successivi."""
    settings = QSettings("FlowLocal", "App")
    raw_val = settings.value("has_launched_before", False)
    has_launched = (
        raw_val
        if isinstance(raw_val, bool)
        else str(raw_val).strip().lower() in ("1", "true", "yes")
    )
    is_first_launch = not has_launched

    if mark_launched:
        settings.setValue("has_launched_before", True)
        try:
            count = int(settings.value("launch_count", 0) or 0)
        except Exception:
            count = 0
        settings.setValue("launch_count", count + 1)
        settings.sync()

    greeting = "Benvenuto" if is_first_launch else "Bentornato"
    return greeting, is_first_launch


def _ease_out_cubic(x: float) -> float:
    x = max(0.0, min(1.0, float(x)))
    return 1.0 - ((1.0 - x) ** 3)


def _ease_in_out_cubic(x: float) -> float:
    x = max(0.0, min(1.0, float(x)))
    if x < 0.5:
        return 4.0 * (x ** 3)
    return 1.0 - ((-2.0 * x + 2.0) ** 3) / 2.0


def _draw_mini_three_flames(
    painter: QPainter,
    cx: float,
    cy: float,
    radius: float,
    phase: float,
    alpha_scale: float = 1.0,
):
    """Disegna un compatto mini-orb con i 3 fuochi canonici di FlowLocal."""
    a_scale = max(0.0, min(1.0, float(alpha_scale)))
    if a_scale <= 0.01 or radius <= 0.5:
        return
    painter.save()
    base = QRadialGradient(cx, cy, radius * 1.15)
    base.setColorAt(0.0, QColor(10, 14, 24, int(235 * a_scale)))
    base.setColorAt(0.8, QColor(10, 14, 24, int(190 * a_scale)))
    base.setColorAt(1.0, QColor(10, 14, 24, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(base)
    painter.drawEllipse(QPointF(cx, cy), radius * 1.15, radius * 1.15)

    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
    flames = (
        (QColor("#38BDF8"), phase, 0.92, 225),
        (QColor("#A855F7"), phase * 1.3 + 2.1, 0.86, 210),
        (QColor("#10B981"), -phase * 0.95 + 4.2, 0.80, 200),
    )
    orbit = radius * 0.22
    for col, ang, r_mul, base_a in flames:
        fx = cx + orbit * math.cos(ang)
        fy = cy + orbit * math.sin(ang * 1.15)
        fr = radius * r_mul
        grad = QRadialGradient(fx, fy, fr)
        c0 = QColor(col)
        c0.setAlpha(int(base_a * a_scale))
        c1 = QColor(col)
        c1.setAlpha(int(base_a * 0.45 * a_scale))
        c2 = QColor(col)
        c2.setAlpha(0)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(0.6, c1)
        grad.setColorAt(1.0, c2)
        painter.setBrush(grad)
        painter.drawEllipse(QPointF(fx, fy), fr, fr)
    painter.restore()


class _BaseStartupOverlay(QWidget):
    """Base click-through e zero-focus-steal per tutte le animazioni d'apertura."""

    TOTAL_DURATION = 0.60

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        self._start_time = 0.0
        self._elapsed = 0.0
        self._total_duration = float(self.TOTAL_DURATION)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._start_time = time.perf_counter()
        self._elapsed = 0.0
        self.show()
        self.raise_()
        if not self._timer.isActive():
            self._timer.start(16)

    def _on_tick(self, elapsed: float):
        pass

    def _tick(self):
        self._elapsed = time.perf_counter() - self._start_time
        self._on_tick(self._elapsed)
        if self._elapsed >= self._total_duration:
            self._timer.stop()
            self.close()
            return
        self.update()

    def closeEvent(self, event):
        if self._timer.isActive():
            self._timer.stop()
        super().closeEvent(event)


class _SonarIgnitionOverlay(_BaseStartupOverlay):
    """Onda sonar radiale non invasiva che parte dall'Orb e si dissolve senza coprire il contenuto."""

    TOTAL_DURATION = 0.62

    def __init__(
        self,
        bounds: QRect,
        origin_local: QPointF,
        is_dark: bool = True,
        tray_only: bool = False,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._origin = QPointF(origin_local)
        self._is_dark = bool(is_dark)
        self._tray_only = bool(tray_only)
        self._max_radius = 220.0 if tray_only else max(340.0, min(520.0, bounds.width() * 0.42))
        self.setGeometry(bounds)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        p = max(0.0, min(1.0, self._elapsed / self._total_duration))
        eased = _ease_out_cubic(p)
        fade = (1.0 - p) ** 1.35

        ox, oy = self._origin.x(), self._origin.y()

        # In modalità solo tray disegna un piccolo nucleo 3-fuochi all'origine così il risveglio è visibile
        if self._tray_only:
            orb_fade = math.sin(math.pi * min(1.0, p / 0.88)) if p < 0.88 else 0.0
            _draw_mini_three_flames(painter, ox, oy, 15.0 + 4.0 * orb_fade, self._elapsed * 5.2, orb_fade)

        # Halo radiale leggerissimo (<= 20% opacità)
        halo_r = 28.0 + self._max_radius * 0.48 * eased
        halo_grad = QRadialGradient(ox, oy, halo_r)
        halo_alpha = int(48 * fade)
        halo_grad.setColorAt(0.0, QColor(56, 189, 248, halo_alpha))
        halo_grad.setColorAt(0.55, QColor(168, 85, 247, int(halo_alpha * 0.55)))
        halo_grad.setColorAt(1.0, QColor(16, 185, 129, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo_grad)
        painter.drawEllipse(QPointF(ox, oy), halo_r, halo_r)

        # Anello sonar principale con gradiente dei 3 fuochi
        r1 = 18.0 + self._max_radius * eased
        alpha1 = int((175 if self._is_dark else 195) * fade)
        if alpha1 > 2:
            ring_grad = QLinearGradient(ox - r1, oy - r1, ox + r1, oy + r1)
            ring_grad.setColorAt(0.0, QColor(56, 189, 248, alpha1))
            ring_grad.setColorAt(0.5, QColor(168, 85, 247, alpha1))
            ring_grad.setColorAt(1.0, QColor(16, 185, 129, alpha1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(ring_grad, 2.2 - 0.8 * eased))
            painter.drawEllipse(QPointF(ox, oy), r1, r1)

        # Secondo eco sottile leggermente ritardato
        if p > 0.12:
            p2 = min(1.0, (p - 0.12) / 0.88)
            e2 = _ease_out_cubic(p2)
            r2 = 16.0 + self._max_radius * 0.68 * e2
            alpha2 = int(90 * ((1.0 - p2) ** 1.4))
            if alpha2 > 2:
                painter.setPen(QPen(QColor(56, 189, 248, alpha2), 1.2))
                painter.drawEllipse(QPointF(ox, oy), r2, r2)


class _OrbDockingOverlay(_BaseStartupOverlay):
    """Scia dei 3 fuochi dal basso che vola ed atterra esattamente sull'Orb in-app."""

    TOTAL_DURATION = 0.68
    FLIGHT_DURATION = 0.42

    def __init__(
        self,
        bounds: QRect,
        start_local: QPointF,
        target_local: QPointF,
        is_dark: bool = True,
        on_impact: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._start_pt = QPointF(start_local)
        self._target_pt = QPointF(target_local)
        self._is_dark = bool(is_dark)
        self._on_impact = on_impact
        self._impact_fired = False
        self.setGeometry(bounds)

    def _on_tick(self, elapsed: float):
        if not self._impact_fired and elapsed >= self.FLIGHT_DURATION * 0.94:
            self._impact_fired = True
            if self._on_impact is not None:
                try:
                    self._on_impact()
                except Exception:
                    pass

    @staticmethod
    def _quad_bezier(p0: QPointF, ctrl: QPointF, p2: QPointF, t: float) -> QPointF:
        u = 1.0 - t
        return QPointF(
            (u * u) * p0.x() + 2.0 * u * t * ctrl.x() + (t * t) * p2.x(),
            (u * u) * p0.y() + 2.0 * u * t * ctrl.y() + (t * t) * p2.y(),
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        t_flight = min(1.0, self._elapsed / self.FLIGHT_DURATION)
        eased = _ease_in_out_cubic(t_flight)

        sx, sy = self._start_pt.x(), self._start_pt.y()
        tx, ty = self._target_pt.x(), self._target_pt.y()
        dx, dy = tx - sx, ty - sy
        dist = max(1.0, math.hypot(dx, dy))
        nx, ny = -dy / dist, dx / dist  # normale per separare leggermente le 3 curve

        flame_specs = (
            (QColor("#38BDF8"), -0.11 * dist, 1.00),
            (QColor("#A855F7"), 0.03 * dist, 0.92),
            (QColor("#10B981"), 0.13 * dist, 0.86),
        )

        # Fase 1: volo delle 3 sfere luminose con scia affusolata
        if t_flight < 1.0:
            head_fade = 1.0 if t_flight < 0.85 else max(0.0, 1.0 - (t_flight - 0.85) / 0.15)
            painter.save()
            if self._is_dark:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
            painter.setPen(Qt.PenStyle.NoPen)

            for col, curve_off, r_scale in flame_specs:
                ctrl = QPointF(
                    (sx + tx) * 0.5 + nx * curve_off,
                    (sy + ty) * 0.5 + ny * curve_off - min(50.0, dist * 0.08),
                )
                # Scia a 7 campioni
                samples = 7
                for s_idx in range(samples):
                    back = s_idx / float(samples)
                    t_s = max(0.0, eased - back * 0.18)
                    pt = self._quad_bezier(self._start_pt, ctrl, self._target_pt, t_s)
                    tail_w = 1.0 - back
                    r_dot = (8.5 * r_scale) * (0.35 + 0.65 * tail_w)
                    alpha = int(215 * (tail_w ** 1.7) * head_fade)
                    if alpha <= 2:
                        continue
                    grad = QRadialGradient(pt.x(), pt.y(), r_dot * 1.45)
                    c0 = QColor(col)
                    c0.setAlpha(alpha)
                    c1 = QColor(col)
                    c1.setAlpha(0)
                    grad.setColorAt(0.0, c0)
                    grad.setColorAt(1.0, c1)
                    painter.setBrush(grad)
                    painter.drawEllipse(pt, r_dot * 1.45, r_dot * 1.45)
            painter.restore()

        # Fase 2: eco concentrico morbido all'atterraggio sull'Orb
        if self._elapsed >= self.FLIGHT_DURATION * 0.88:
            land_elapsed = self._elapsed - self.FLIGHT_DURATION * 0.88
            land_dur = max(0.12, self._total_duration - self.FLIGHT_DURATION * 0.88)
            lp = max(0.0, min(1.0, land_elapsed / land_dur))
            le = _ease_out_cubic(lp)
            l_fade = (1.0 - lp) ** 1.4
            ring_r = 12.0 + 52.0 * le
            alpha = int(170 * l_fade)
            if alpha > 2:
                grad = QLinearGradient(tx - ring_r, ty - ring_r, tx + ring_r, ty + ring_r)
                grad.setColorAt(0.0, QColor(56, 189, 248, alpha))
                grad.setColorAt(0.5, QColor(168, 85, 247, alpha))
                grad.setColorAt(1.0, QColor(16, 185, 129, alpha))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(grad, 2.0))
                painter.drawEllipse(QPointF(tx, ty), ring_r, ring_r)


class _TopPillOverlay(_BaseStartupOverlay):
    """Micro-pillola Dynamic Island ancorata in alto al centro con saluto e stato pronto."""

    WIDGET_W = 324
    WIDGET_H = 56
    IN_DURATION = 0.22
    HOLD_DURATION = 1.05
    OUT_DURATION = 0.20
    TOTAL_DURATION = IN_DURATION + HOLD_DURATION + OUT_DURATION

    def __init__(
        self,
        anchor_top_center: QPoint,
        greeting: str = "Bentornato",
        is_dark: bool = True,
        palette: Optional[Dict[str, str]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._greeting = (greeting or "Bentornato").strip()
        self._is_dark = bool(is_dark)
        self._palette = dict(palette or {})
        self.setFixedSize(self.WIDGET_W, self.WIDGET_H)
        self.move(
            int(anchor_top_center.x() - self.WIDGET_W // 2),
            int(anchor_top_center.y()),
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        t = self._elapsed
        if t < self.IN_DURATION:
            p = _ease_out_cubic(t / self.IN_DURATION)
            alpha = p
            y_slide = -12.0 * (1.0 - p)
        elif t < self.IN_DURATION + self.HOLD_DURATION:
            alpha = 1.0
            y_slide = 0.0
        else:
            p = max(0.0, min(1.0, (t - self.IN_DURATION - self.HOLD_DURATION) / self.OUT_DURATION))
            alpha = 1.0 - _ease_out_cubic(p)
            y_slide = -10.0 * p

        if alpha <= 0.01:
            return
        painter.setOpacity(alpha)

        main_text = f"{self._greeting} · Pronto"
        key_text = "Shift dx"
        f_main = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        f_key = QFont("Segoe UI", 8, QFont.Weight.Medium)
        fm_main = QFontMetrics(f_main)
        fm_key = QFontMetrics(f_key)

        key_w = fm_key.horizontalAdvance(key_text) + 14
        pill_w = min(float(self.WIDGET_W - 12), float(34 + fm_main.horizontalAdvance(main_text) + 12 + key_w + 12))
        pill_h = 34.0
        pill_x = (self.WIDGET_W - pill_w) / 2.0
        pill_y = 8.0 + y_slide
        rect = QRectF(pill_x, pill_y, pill_w, pill_h)
        radius = pill_h / 2.0

        # Ombra morbida leggera
        for s_idx in range(2, 0, -1):
            pad = s_idx * 2.2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 22 if self._is_dark else 14))
            painter.drawRoundedRect(rect.adjusted(-pad, -pad + 1.5, pad, pad + 2.5), radius + pad * 0.4, radius + pad * 0.4)

        bg_col = QColor(self._palette.get("bg_surface", "#111622")) if self._is_dark else QColor(250, 252, 255)
        bg_col.setAlpha(240 if self._is_dark else 245)
        border_grad = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
        border_grad.setColorAt(0.0, QColor(56, 189, 248, 175))
        border_grad.setColorAt(0.5, QColor(168, 85, 247, 165))
        border_grad.setColorAt(1.0, QColor(16, 185, 129, 175))

        painter.setBrush(bg_col)
        painter.setPen(QPen(border_grad, 1.3))
        painter.drawRoundedRect(rect, radius, radius)

        # Mini-orb animato a sinistra
        _draw_mini_three_flames(painter, pill_x + 18.0, pill_y + pill_h / 2.0, 7.5, t * 4.2, 1.0)

        # Testo principale
        txt_col = QColor(self._palette.get("text_primary", "#F1F5F9")) if self._is_dark else QColor(15, 23, 42)
        painter.setFont(f_main)
        painter.setPen(txt_col)
        text_rect = QRectF(pill_x + 32.0, pill_y, pill_w - 32.0 - key_w - 14.0, pill_h)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, main_text)

        # Keycap compatto a destra
        cap_rect = QRectF(pill_x + pill_w - key_w - 8.0, pill_y + 7.0, key_w, pill_h - 14.0)
        cap_bg = QColor(255, 255, 255, 18) if self._is_dark else QColor(15, 23, 42, 14)
        cap_bdr = QColor(148, 163, 184, 75)
        painter.setBrush(cap_bg)
        painter.setPen(QPen(cap_bdr, 0.9))
        painter.drawRoundedRect(cap_rect, 6.0, 6.0)
        painter.setFont(f_key)
        painter.setPen(QColor(self._palette.get("text_muted", "#94A3B8")) if self._is_dark else QColor(71, 85, 105))
        painter.drawText(cap_rect, Qt.AlignmentFlag.AlignCenter, key_text)


class _AuroraSweepOverlay(_BaseStartupOverlay):
    """Fascio luminoso ciano-viola-smeraldo che scorre lungo il bordo superiore."""

    TOTAL_DURATION = 0.58

    def __init__(
        self,
        bounds: QRect,
        origin_x_local: float = 28.0,
        is_dark: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._origin_x = float(origin_x_local)
        self._is_dark = bool(is_dark)
        self.setGeometry(bounds)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        p = max(0.0, min(1.0, self._elapsed / self._total_duration))
        eased = _ease_out_cubic(p)
        fade = 1.0 if p < 0.60 else max(0.0, 1.0 - (p - 0.60) / 0.40)

        w = float(self.width())
        beam_w = max(140.0, w * 0.34)
        start_x = max(-beam_w * 0.25, self._origin_x - beam_w * 0.2)
        end_x = w + beam_w * 0.15
        head_x = start_x + (end_x - start_x) * eased
        x0 = head_x - beam_w
        x1 = head_x

        # Bagliore verticale morbido che scende dal bordo superiore
        glow_h = 26.0
        horiz_grad = QLinearGradient(x0, 0.0, x1, 0.0)
        a_peak = int((140 if self._is_dark else 160) * fade)
        horiz_grad.setColorAt(0.0, QColor(56, 189, 248, 0))
        horiz_grad.setColorAt(0.32, QColor(56, 189, 248, int(a_peak * 0.85)))
        horiz_grad.setColorAt(0.66, QColor(168, 85, 247, a_peak))
        horiz_grad.setColorAt(0.92, QColor(16, 185, 129, int(a_peak * 0.9)))
        horiz_grad.setColorAt(1.0, QColor(16, 185, 129, 0))

        painter.save()
        if self._is_dark:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)

        # Linea nitida 2.5px lungo il bordo
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(horiz_grad)
        painter.drawRoundedRect(QRectF(max(0.0, x0), 0.0, max(0.0, min(w, x1) - max(0.0, x0)), 2.5), 1.2, 1.2)

        # Sfumatura morbida sottostante (decresce verticalmente)
        for step_idx in range(4):
            y_top = 2.5 + step_idx * (glow_h / 4.0)
            step_h = glow_h / 4.0
            step_alpha = (0.38 * ((1.0 - step_idx / 4.0) ** 1.6)) * fade
            if step_alpha <= 0.01:
                continue
            painter.setOpacity(step_alpha)
            painter.drawRect(QRectF(max(0.0, x0), y_top, max(0.0, min(w, x1) - max(0.0, x0)), step_h))

        painter.restore()


_active_startup_overlay: Optional[_BaseStartupOverlay] = None


def _cancel_active_startup_overlay():
    global _active_startup_overlay
    if _active_startup_overlay is not None:
        old = _active_startup_overlay
        _active_startup_overlay = None
        try:
            old.close()
        except Exception:
            pass


def _clear_startup_overlay_ref(overlay: _BaseStartupOverlay):
    global _active_startup_overlay
    if _active_startup_overlay is overlay:
        _active_startup_overlay = None


def _launch_overlay(overlay: _BaseStartupOverlay) -> _BaseStartupOverlay:
    global _active_startup_overlay
    _cancel_active_startup_overlay()
    _active_startup_overlay = overlay
    overlay.destroyed.connect(lambda _obj=None, ov=overlay: _clear_startup_overlay_ref(ov))
    overlay.start()
    return overlay


def _resolve_hub_context(hub: Any):
    """Restituisce (hub_visible, bounds, orb_global_center, is_dark, palette, in_app_orb)."""
    screen = QGuiApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
    screen_geo = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)

    hub_visible = False
    is_dark = True
    palette: Dict[str, str] = {}
    in_app_orb = None
    bounds = screen_geo

    if hub is not None:
        try:
            is_dark = bool(hub._active_is_dark()) if hasattr(hub, "_active_is_dark") else True
            palette = dict(hub._active_palette()) if hasattr(hub, "_active_palette") else {}
            in_app_orb = getattr(hub, "top_orb", None)
            if hub.isVisible() and not hub.isMinimized():
                top_left = hub.mapToGlobal(QPoint(0, 0))
                bounds = QRect(top_left, hub.size())
                hub_visible = True
        except Exception:
            hub_visible = False

    if hub_visible and in_app_orb is not None:
        try:
            orb_global = in_app_orb.global_orb_center()
        except Exception:
            orb_global = QPoint(bounds.x() + 28, bounds.y() + 28)
    else:
        orb_global = QPoint(screen_geo.x() + screen_geo.width() // 2, screen_geo.y() + screen_geo.height() - 48)

    return hub_visible, bounds, screen_geo, orb_global, is_dark, palette, in_app_orb


def show_startup_welcome(
    orb=None,
    greeting: Optional[str] = None,
    hub=None,
    mode: Optional[str] = None,
    preview: bool = False,
):
    """Esegue l'animazione d'apertura scelta senza rubare focus né rallentare il flusso di lavoro."""
    selected_mode = normalize_startup_animation_mode(
        mode if mode is not None else get_saved_startup_animation_mode()
    )
    if selected_mode == "none":
        _cancel_active_startup_overlay()
        return

    if not preview and orb is not None and getattr(orb, "state", "IDLE") != "IDLE":
        return

    if greeting is None:
        greeting, _ = resolve_welcome_greeting(mark_launched=not preview)

    hub_visible, bounds, screen_geo, orb_global, is_dark, palette, in_app_orb = _resolve_hub_context(hub)

    if selected_mode == "orb_ignition":
        if hub_visible and in_app_orb is not None and hasattr(in_app_orb, "play_startup_ignition"):
            in_app_orb.play_startup_ignition(intensity=1.0, duration_s=0.58)
        origin_local = QPointF(orb_global.x() - bounds.x(), orb_global.y() - bounds.y())
        _launch_overlay(
            _SonarIgnitionOverlay(
                bounds=bounds,
                origin_local=origin_local,
                is_dark=is_dark,
                tray_only=not hub_visible,
            )
        )
        return

    if selected_mode == "orb_docking":
        start_local = QPointF(bounds.width() * 0.5, bounds.height() + 14.0)
        target_local = QPointF(orb_global.x() - bounds.x(), orb_global.y() - bounds.y())

        def _on_dock_impact():
            if hub_visible and in_app_orb is not None and hasattr(in_app_orb, "play_startup_ignition"):
                in_app_orb.play_startup_ignition(intensity=1.25, duration_s=0.52)

        _launch_overlay(
            _OrbDockingOverlay(
                bounds=bounds,
                start_local=start_local,
                target_local=target_local,
                is_dark=is_dark,
                on_impact=_on_dock_impact,
            )
        )
        return

    if selected_mode == "top_pill":
        if hub_visible and in_app_orb is not None and hasattr(in_app_orb, "play_startup_ignition"):
            in_app_orb.play_startup_ignition(intensity=0.75, duration_s=0.52)
        if hub_visible:
            anchor = QPoint(bounds.x() + bounds.width() // 2, bounds.y() + 6)
        else:
            anchor = QPoint(screen_geo.x() + screen_geo.width() // 2, screen_geo.y() + 12)
        _launch_overlay(
            _TopPillOverlay(
                anchor_top_center=anchor,
                greeting=greeting,
                is_dark=is_dark,
                palette=palette,
            )
        )
        return

    if selected_mode == "aurora_sweep":
        if hub_visible:
            if in_app_orb is not None and hasattr(in_app_orb, "play_startup_ignition"):
                in_app_orb.play_startup_ignition(intensity=0.80, duration_s=0.50)
            strip_bounds = QRect(bounds.x(), bounds.y(), bounds.width(), 44)
            origin_x_local = float(orb_global.x() - bounds.x())
        else:
            strip_w = min(400, screen_geo.width())
            strip_x = screen_geo.x() + (screen_geo.width() - strip_w) // 2
            strip_y = screen_geo.y() + screen_geo.height() - 48
            strip_bounds = QRect(strip_x, strip_y, strip_w, 44)
            origin_x_local = 0.0
        _launch_overlay(
            _AuroraSweepOverlay(
                bounds=strip_bounds,
                origin_x_local=origin_x_local,
                is_dark=is_dark,
            )
        )


class StartupAnimationPreviewWidget(QWidget):
    """Mini-stage interattivo per le Impostazioni: mostra l'anteprima animata in loop del mode selezionato."""

    REST_DURATION = 0.95

    def __init__(
        self,
        mode: str = DEFAULT_STARTUP_ANIMATION,
        theme_key: str = "obsidian",
        palette: Optional[Dict[str, str]] = None,
        is_dark: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._mode = normalize_startup_animation_mode(mode)
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        self._is_dark = bool(is_dark)

        self.setFixedHeight(156)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

        self._cycle_start = time.perf_counter()
        self._elapsed = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def _active_duration(self) -> float:
        if self._mode == "orb_ignition":
            return 0.65
        if self._mode == "orb_docking":
            return 0.72
        if self._mode == "top_pill":
            return 1.35
        if self._mode == "aurora_sweep":
            return 0.62
        return 0.50

    def set_mode(self, mode_key: str, restart: bool = True):
        self._mode = normalize_startup_animation_mode(mode_key)
        if restart:
            self.replay()
        else:
            self.update()

    def set_theme(self, theme_key: str = "obsidian", palette: Optional[Dict[str, str]] = None, is_dark: bool = True):
        self._theme_key = theme_key
        if palette is not None:
            self._palette = dict(palette)
        self._is_dark = bool(is_dark)
        self.update()

    def replay(self):
        self._cycle_start = time.perf_counter()
        self._elapsed = 0.0
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.replay()
        if not self._timer.isActive():
            self._timer.start(16)

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def _tick(self):
        total = self._active_duration() + self.REST_DURATION
        self._elapsed = (time.perf_counter() - self._cycle_start) % total
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        outer = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        w = outer.width()
        h = outer.height()

        bg_base = QColor(self._palette.get("bg_base", "#0B0E17" if self._is_dark else "#F4F6FA"))
        bg_side = QColor(self._palette.get("bg_sidebar", "#0E121D" if self._is_dark else "#E9EEF5"))
        bg_surf = QColor(self._palette.get("bg_surface", "#131926" if self._is_dark else "#FFFFFF"))
        bdr_col = QColor(self._palette.get("border", "#242C3D" if self._is_dark else "#CBD5E1"))
        txt_col = QColor(self._palette.get("text_primary", "#F1F5F9" if self._is_dark else "#0F172A"))
        mut_col = QColor(self._palette.get("text_muted", "#94A3B8" if self._is_dark else "#64748B"))

        # Cornice miniatura FlowLocal Hub
        painter.setBrush(bg_base)
        painter.setPen(QPen(bdr_col, 1.2))
        painter.drawRoundedRect(outer, 12.0, 12.0)

        clip = QPainterPath()
        clip.addRoundedRect(outer.adjusted(1.0, 1.0, -1.0, -1.0), 11.0, 11.0)
        painter.save()
        painter.setClipPath(clip)

        # Mini rail sinistra + mini sidebar note
        rail_w = 34.0
        side_w = min(98.0, w * 0.22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg_side)
        painter.drawRect(QRectF(outer.left(), outer.top(), rail_w + side_w, h))

        painter.setPen(QPen(bdr_col, 0.8))
        painter.drawLine(QPointF(outer.left() + rail_w, outer.top()), QPointF(outer.left() + rail_w, outer.bottom()))
        painter.drawLine(QPointF(outer.left() + rail_w + side_w, outer.top()), QPointF(outer.left() + rail_w + side_w, outer.bottom()))

        # Placeholder minimali nella rail & sidebar
        painter.setPen(Qt.PenStyle.NoPen)
        for idx in range(3):
            ry = outer.top() + 46.0 + idx * 24.0
            painter.setBrush(QColor(56, 189, 248, 45 if idx == 0 else 16))
            painter.drawRoundedRect(QRectF(outer.left() + 8.0, ry, 18.0, 16.0), 4.0, 4.0)
        for idx in range(4):
            sy = outer.top() + 26.0 + idx * 18.0
            sw = side_w - 22.0 - (idx % 2) * 14.0
            painter.setBrush(QColor(mut_col.red(), mut_col.green(), mut_col.blue(), 45 if idx == 0 else 26))
            painter.drawRoundedRect(QRectF(outer.left() + rail_w + 10.0, sy, max(20.0, sw), 7.0), 3.5, 3.5)

        # Area editor a destra (titolo + righe testo simulate)
        ed_x = outer.left() + rail_w + side_w + 18.0
        ed_w = max(80.0, outer.right() - ed_x - 20.0)
        painter.setBrush(QColor(txt_col.red(), txt_col.green(), txt_col.blue(), 170))
        painter.drawRoundedRect(QRectF(ed_x, outer.top() + 34.0, min(145.0, ed_w * 0.45), 11.0), 4.0, 4.0)
        for idx, frac in enumerate((0.86, 0.68, 0.78, 0.52)):
            ly = outer.top() + 58.0 + idx * 15.0
            painter.setBrush(QColor(mut_col.red(), mut_col.green(), mut_col.blue(), 55))
            painter.drawRoundedRect(QRectF(ed_x, ly, ed_w * frac, 6.0), 3.0, 3.0)

        # Centro dell'Orb in alto a sinistra nella rail
        orb_cx = outer.left() + rail_w * 0.5
        orb_cy = outer.top() + 22.0

        dur = self._active_duration()
        t = self._elapsed
        in_anim = t < dur
        p = (t / dur) if in_anim else 1.0

        orb_pulse = 0.0
        if self._mode == "orb_ignition" and in_anim:
            orb_pulse = math.sin(math.pi * p)
        elif self._mode == "orb_docking" and in_anim and p >= 0.54:
            sub_p = min(1.0, (p - 0.54) / 0.46)
            orb_pulse = math.sin(math.pi * sub_p) * 1.15
        elif self._mode in ("top_pill", "aurora_sweep") and in_anim:
            orb_pulse = math.sin(math.pi * min(1.0, p * 1.4)) * 0.65

        # Mini Orb vivo nell'angolo in alto a sinistra
        _draw_mini_three_flames(
            painter,
            orb_cx,
            orb_cy,
            8.5 + 1.8 * orb_pulse,
            time.perf_counter() * (1.8 + 4.0 * orb_pulse),
            1.0,
        )

        # ---- Simulazione specifica per ciascuna delle 5 modalità ----
        if self._mode == "orb_ignition" and in_anim:
            eased = _ease_out_cubic(p)
            fade = (1.0 - p) ** 1.3
            r1 = 10.0 + min(w, h * 1.6) * 0.62 * eased
            alpha = int(185 * fade)
            rg = QLinearGradient(orb_cx - r1, orb_cy - r1, orb_cx + r1, orb_cy + r1)
            rg.setColorAt(0.0, QColor(56, 189, 248, alpha))
            rg.setColorAt(0.5, QColor(168, 85, 247, alpha))
            rg.setColorAt(1.0, QColor(16, 185, 129, alpha))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(rg, 1.8))
            painter.drawEllipse(QPointF(orb_cx, orb_cy), r1, r1)
            if p > 0.14:
                p2 = (p - 0.14) / 0.86
                r2 = 10.0 + min(w, h * 1.6) * 0.42 * _ease_out_cubic(p2)
                painter.setPen(QPen(QColor(56, 189, 248, int(95 * ((1.0 - p2) ** 1.4))), 1.0))
                painter.drawEllipse(QPointF(orb_cx, orb_cy), r2, r2)

        elif self._mode == "orb_docking" and in_anim:
            flight_frac = 0.58
            if p < flight_frac:
                fp = _ease_in_out_cubic(p / flight_frac)
                start_pt = QPointF(outer.center().x(), outer.bottom() + 6.0)
                end_pt = QPointF(orb_cx, orb_cy)
                dx, dy = end_pt.x() - start_pt.x(), end_pt.y() - start_pt.y()
                dist = max(1.0, math.hypot(dx, dy))
                nx, ny = -dy / dist, dx / dist
                painter.save()
                if self._is_dark:
                    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Screen)
                painter.setPen(Qt.PenStyle.NoPen)
                for col, off in ((QColor("#38BDF8"), -16.0), (QColor("#A855F7"), 4.0), (QColor("#10B981"), 18.0)):
                    ctrl = QPointF((start_pt.x() + end_pt.x()) * 0.5 + nx * off, (start_pt.y() + end_pt.y()) * 0.5 + ny * off)
                    for s_i in range(5):
                        ts = max(0.0, fp - (s_i / 5.0) * 0.22)
                        u = 1.0 - ts
                        pt = QPointF(
                            (u * u) * start_pt.x() + 2 * u * ts * ctrl.x() + (ts * ts) * end_pt.x(),
                            (u * u) * start_pt.y() + 2 * u * ts * ctrl.y() + (ts * ts) * end_pt.y(),
                        )
                        tw = 1.0 - s_i / 5.0
                        rad = 6.0 * (0.4 + 0.6 * tw)
                        g = QRadialGradient(pt, rad)
                        c0 = QColor(col)
                        c0.setAlpha(int(210 * (tw ** 1.5)))
                        c1 = QColor(col)
                        c1.setAlpha(0)
                        g.setColorAt(0.0, c0)
                        g.setColorAt(1.0, c1)
                        painter.setBrush(g)
                        painter.drawEllipse(pt, rad, rad)
                painter.restore()
            else:
                lp = (p - flight_frac) / (1.0 - flight_frac)
                rr = 9.0 + 28.0 * _ease_out_cubic(lp)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(56, 189, 248, int(175 * (1.0 - lp))), 1.6))
                painter.drawEllipse(QPointF(orb_cx, orb_cy), rr, rr)

        elif self._mode == "top_pill" and in_anim:
            if p < 0.18:
                pp = _ease_out_cubic(p / 0.18)
                p_alpha, y_off = pp, -10.0 * (1.0 - pp)
            elif p < 0.82:
                p_alpha, y_off = 1.0, 0.0
            else:
                pp = (p - 0.82) / 0.18
                p_alpha, y_off = 1.0 - _ease_out_cubic(pp), -8.0 * pp
            painter.save()
            painter.setOpacity(p_alpha)
            pw, ph = min(158.0, w * 0.42), 22.0
            px = outer.center().x() - pw * 0.5
            py = outer.top() + 8.0 + y_off
            prect = QRectF(px, py, pw, ph)
            pg = QLinearGradient(prect.left(), prect.top(), prect.right(), prect.bottom())
            pg.setColorAt(0.0, QColor(56, 189, 248, 180))
            pg.setColorAt(0.5, QColor(168, 85, 247, 165))
            pg.setColorAt(1.0, QColor(16, 185, 129, 180))
            painter.setBrush(bg_surf)
            painter.setPen(QPen(pg, 1.1))
            painter.drawRoundedRect(prect, ph * 0.5, ph * 0.5)
            _draw_mini_three_flames(painter, px + 12.0, py + ph * 0.5, 4.8, self._elapsed * 4.5, 1.0)
            f_p = QFont("Segoe UI", 7, QFont.Weight.DemiBold)
            painter.setFont(f_p)
            painter.setPen(txt_col)
            painter.drawText(prect.adjusted(22, 0, -6, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "Bentornato · Pronto")
            painter.restore()

        elif self._mode == "aurora_sweep" and in_anim:
            eased = _ease_out_cubic(p)
            fade = 1.0 if p < 0.55 else max(0.0, 1.0 - (p - 0.55) / 0.45)
            bw = w * 0.36
            hx = (orb_cx - bw * 0.15) + (w + bw * 0.25 - orb_cx) * eased
            x0 = max(outer.left(), hx - bw)
            x1 = min(outer.right(), hx)
            if x1 > x0:
                ag = QLinearGradient(hx - bw, 0.0, hx, 0.0)
                ap = int(175 * fade)
                ag.setColorAt(0.0, QColor(56, 189, 248, 0))
                ag.setColorAt(0.35, QColor(56, 189, 248, ap))
                ag.setColorAt(0.7, QColor(168, 85, 247, ap))
                ag.setColorAt(1.0, QColor(16, 185, 129, 0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(ag)
                painter.drawRect(QRectF(x0, outer.top(), x1 - x0, 2.5))
                painter.save()
                painter.setOpacity(0.28 * fade)
                painter.drawRect(QRectF(x0, outer.top() + 2.5, x1 - x0, 14.0))
                painter.restore()

        # Badge in basso a destra con nome modalità e durata
        mode_meta = _MODE_MAP[self._mode]
        badge_txt = f"{mode_meta['short_label']} · {mode_meta['duration_label']}"
        f_b = QFont("Segoe UI", 8, QFont.Weight.Medium)
        fm_b = QFontMetrics(f_b)
        bw_pill = fm_b.horizontalAdvance(badge_txt) + 18.0
        bh_pill = 20.0
        brect = QRectF(outer.right() - bw_pill - 10.0, outer.bottom() - bh_pill - 8.0, bw_pill, bh_pill)
        b_bg = QColor(bg_surf)
        b_bg.setAlpha(215)
        painter.setBrush(b_bg)
        painter.setPen(QPen(bdr_col, 0.9))
        painter.drawRoundedRect(brect, 10.0, 10.0)
        painter.setFont(f_b)
        painter.setPen(mut_col)
        painter.drawText(brect, Qt.AlignmentFlag.AlignCenter, badge_txt)

        painter.restore()
