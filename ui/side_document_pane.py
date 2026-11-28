"""
ui/side_document_pane.py
Pannello laterale FlowNotes per visualizzare documenti PDF e Presentazioni (.pptx)
affiancati alla nota, con navigazione miniature, zoom, selezione/ritaglio d'area
e Drag & Drop diretto delle pagine o dei ritagli nel punto desiderato della nota.
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import QMimeData, QPoint, QPointF, QRectF, QSize, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDrag,
    QFont,
    QImage,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.document_viewer import SUPPORTED_DOC_EXTENSIONS, SideDocumentModel
from ui.icons import get_icon

FLOWNOTES_DOC_DRAG_MIME = "application/x-flownotes-doc-item"


def _start_doc_drag(
    source_widget: QWidget,
    qimg: QImage,
    kind: str,
    label: str,
    extra_text: str = "",
):
    if qimg.isNull():
        return
    drag = QDrag(source_widget)
    mime = QMimeData()
    payload = json.dumps({"kind": kind, "label": label, "text": extra_text}, ensure_ascii=False).encode("utf-8")
    mime.setData(FLOWNOTES_DOC_DRAG_MIME, payload)
    mime.setImageData(qimg)
    drag.setMimeData(mime)

    preview = QPixmap.fromImage(
        qimg.scaled(168, 128, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    )
    drag.setPixmap(preview)
    drag.setHotSpot(QPoint(preview.width() // 2, preview.height() // 2))
    drag.exec(Qt.DropAction.CopyAction)


class _DocumentThumbnailCard(QFrame):
    """Miniatura cliccabile e trascinabile di una singola pagina/slide."""

    clicked = pyqtSignal(int)

    def __init__(
        self,
        page_idx: int,
        thumb_img: QImage,
        hi_res_provider: Callable[[int], QImage],
        dark_mode: bool = True,
        accent_hex: str = "#38BDF8",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.page_idx = int(page_idx)
        self._hi_res_provider = hi_res_provider
        self._dark_mode = bool(dark_mode)
        self._accent = accent_hex or "#38BDF8"
        self._selected = False
        self._press_pos: Optional[QPoint] = None
        self._drag_started = False

        self.setObjectName("SideDocThumbCard")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setToolTip(f"Pagina {self.page_idx + 1} — Clicca per aprire o trascina nella nota")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 5)
        lay.setSpacing(4)

        self.img_lbl = QLabel(self)
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if not thumb_img.isNull():
            self.img_lbl.setPixmap(QPixmap.fromImage(thumb_img))
        lay.addWidget(self.img_lbl, 0, Qt.AlignmentFlag.AlignCenter)

        self.num_lbl = QLabel(f"{self.page_idx + 1}", self)
        self.num_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.num_lbl.setWordWrap(True)
        lay.addWidget(self.num_lbl)
        self._refresh_style()

    def set_selected(self, selected: bool):
        self._selected = bool(selected)
        self._refresh_style()

    def set_theme(self, dark_mode: bool, accent_hex: str):
        self._dark_mode = bool(dark_mode)
        self._accent = accent_hex or "#38BDF8"
        self._refresh_style()

    def _refresh_style(self):
        if self._selected:
            bg = "rgba(56, 189, 248, 0.14)" if self._dark_mode else "rgba(14, 165, 233, 0.12)"
            bd = self._accent
            fg = self._accent
        else:
            bg = "rgba(15, 23, 42, 0.45)" if self._dark_mode else "#F8FAFC"
            bd = "#263244" if self._dark_mode else "#E2E8F0"
            fg = "#94A3B8" if self._dark_mode else "#475569"
        self.setStyleSheet(
            f"QFrame#SideDocThumbCard {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 7px; }}"
        )
        self.num_lbl.setStyleSheet(f"color: {fg}; font-size: 11px; font-weight: 700; background: transparent;")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.pos()
            self._drag_started = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (
            self._press_pos is not None
            and not self._drag_started
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.pos() - self._press_pos).manhattanLength() >= QApplication.startDragDistance()
        ):
            self._drag_started = True
            qimg = self._hi_res_provider(self.page_idx)
            if not qimg.isNull():
                _start_doc_drag(self, qimg, "page_image", f"Pagina {self.page_idx + 1}")
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self._drag_started:
            self.clicked.emit(self.page_idx)
        self._press_pos = None
        self._drag_started = False
        super().mouseReleaseEvent(event)


class _DocumentPageCanvas(QWidget):
    """Canvas della pagina corrente: supporta drag diretto dell'intera pagina o ritaglio rettangolare."""

    cropReady = pyqtSignal(QRectF)
    zoomDeltaRequested = pyqtSignal(float)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._page_idx: int = 0
        self._page_img: QImage = QImage()
        self._hi_res_provider: Optional[Callable[[int], QImage]] = None
        self._crop_provider: Optional[Callable[[int, QRectF], QImage]] = None
        self._mode: str = "drag"  # "drag" | "crop"
        self._accent: QColor = QColor("#38BDF8")
        self._dark_mode: bool = True

        self._press_pos: Optional[QPoint] = None
        self._dragging_page: bool = False
        self._sel_start: Optional[QPoint] = None
        self._sel_end: Optional[QPoint] = None
        self._norm_crop: Optional[QRectF] = None

        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def set_providers(
        self,
        hi_res_provider: Callable[[int], QImage],
        crop_provider: Callable[[int, QRectF], QImage],
    ):
        self._hi_res_provider = hi_res_provider
        self._crop_provider = crop_provider

    def set_theme(self, dark_mode: bool, accent_hex: str):
        self._dark_mode = bool(dark_mode)
        c = QColor(accent_hex or "#38BDF8")
        if c.isValid():
            self._accent = c
        self.update()

    def set_mode(self, mode: str):
        self._mode = "crop" if mode == "crop" else "drag"
        if self._mode == "drag":
            self.clear_crop()
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()

    def clear_crop(self):
        self._norm_crop = None
        self._sel_start = None
        self._sel_end = None
        self.update()

    def current_crop(self) -> Optional[QRectF]:
        return self._norm_crop

    def set_page_image(self, page_idx: int, qimg: QImage):
        self._page_idx = int(page_idx)
        self._page_img = qimg
        self.clear_crop()
        if not qimg.isNull():
            dis = qimg.deviceIndependentSize()
            lw = max(1, int(round(dis.width())))
            lh = max(1, int(round(dis.height())))
            self.setFixedSize(lw + 24, lh + 24)
        else:
            self.setFixedSize(320, 240)
        self.update()

    def _image_rect(self) -> QRectF:
        if self._page_img.isNull():
            return QRectF()
        dis = self._page_img.deviceIndependentSize()
        lw = max(1.0, float(dis.width()))
        lh = max(1.0, float(dis.height()))
        x = max(12.0, (self.width() - lw) / 2.0)
        y = max(12.0, (self.height() - lh) / 2.0)
        return QRectF(x, y, lw, lh)

    def _widget_rect_to_norm(self, r: QRectF) -> Optional[QRectF]:
        ir = self._image_rect()
        if ir.width() <= 4 or ir.height() <= 4:
            return None
        clipped = r.intersected(ir)
        if clipped.width() < 12 or clipped.height() < 12:
            return None
        return QRectF(
            (clipped.left() - ir.left()) / ir.width(),
            (clipped.top() - ir.top()) / ir.height(),
            clipped.width() / ir.width(),
            clipped.height() / ir.height(),
        )

    def _norm_to_widget_rect(self, nr: QRectF) -> QRectF:
        ir = self._image_rect()
        return QRectF(
            ir.left() + nr.left() * ir.width(),
            ir.top() + nr.top() * ir.height(),
            nr.width() * ir.width(),
            nr.height() * ir.height(),
        )

    def paintEvent(self, event):
        _ = event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if self._page_img.isNull():
            p.end()
            return
        ir = self._image_rect()
        p.drawImage(ir, self._page_img)
        p.setPen(QPen(QColor("#334155" if self._dark_mode else "#CBD5E1"), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(ir)

        active_rect: Optional[QRectF] = None
        if self._sel_start is not None and self._sel_end is not None:
            active_rect = QRectF(QPointF(self._sel_start), QPointF(self._sel_end)).normalized()
        elif self._norm_crop is not None:
            active_rect = self._norm_to_widget_rect(self._norm_crop)

        if active_rect is not None and active_rect.width() >= 4 and active_rect.height() >= 4:
            fill = QColor(self._accent)
            fill.setAlpha(46)
            p.setPen(QPen(self._accent, 2, Qt.PenStyle.DashLine))
            p.setBrush(fill)
            p.drawRect(active_rect)
        p.end()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._page_img.isNull():
            super().mousePressEvent(event)
            return

        pos = event.pos()
        # Se esiste già un ritaglio e l'utente trascina da dentro, avvia subito il drag del ritaglio
        if self._norm_crop is not None:
            crop_wr = self._norm_to_widget_rect(self._norm_crop)
            if crop_wr.contains(QPointF(pos)):
                self._press_pos = pos
                self._dragging_page = True
                return

        if self._mode == "crop":
            self._sel_start = pos
            self._sel_end = pos
            self._norm_crop = None
            self.update()
        else:
            self._press_pos = pos
            self._dragging_page = False

    def mouseMoveEvent(self, event):
        pos = event.pos()
        if self._mode == "crop" and self._sel_start is not None and not self._dragging_page:
            self._sel_end = pos
            self.update()
            return

        if (
            self._press_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (pos - self._press_pos).manhattanLength() >= QApplication.startDragDistance()
        ):
            if self._norm_crop is not None and self._crop_provider is not None:
                crop_img = self._crop_provider(self._page_idx, self._norm_crop)
                if not crop_img.isNull():
                    _start_doc_drag(self, crop_img, "crop_image", f"Ritaglio p.{self._page_idx + 1}")
            elif self._mode == "drag":
                hi_img = self._hi_res_provider(self._page_idx) if self._hi_res_provider else self._page_img
                if not hi_img.isNull():
                    _start_doc_drag(self, hi_img, "page_image", f"Pagina {self._page_idx + 1}")
            self._press_pos = None
            self._dragging_page = False

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._mode == "crop" and self._sel_start is not None:
            raw_r = QRectF(QPointF(self._sel_start), QPointF(event.pos())).normalized()
            nr = self._widget_rect_to_norm(raw_r)
            self._sel_start = None
            self._sel_end = None
            if nr is not None:
                self._norm_crop = nr
                self.cropReady.emit(nr)
            self.update()
        self._press_pos = None
        self._dragging_page = False
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = 0.15 if event.angleDelta().y() > 0 else -0.15
            self.zoomDeltaRequested.emit(delta)
            event.accept()
            return
        super().wheelEvent(event)


class SideDocumentPane(QFrame):
    """Pannello laterale FlowNotes per consultazione PDF / PPTX e drag & drop nella nota."""

    insertImageRequested = pyqtSignal(QImage, str)
    insertTextRequested = pyqtSignal(str)
    askWhisRequested = pyqtSignal(str, str, int)  # doc_title, page_text, page_num_1based
    documentLoaded = pyqtSignal(str)
    closed = pyqtSignal()

    def __init__(
        self,
        theme_key: str = "obsidian",
        palette: Optional[Dict[str, str]] = None,
        is_dark: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setObjectName("SideDocumentPane")
        self.setAcceptDrops(True)
        self.setMinimumWidth(290)

        self._theme_key = theme_key
        self._palette: Dict[str, str] = dict(palette or {})
        self._is_dark = bool(is_dark)
        self._model = SideDocumentModel()
        self._current_page: int = 0
        self._zoom: float = 1.25
        self._fit_width: bool = True
        self._thumb_cards: List[_DocumentThumbnailCard] = []

        self._resize_fit_timer = QTimer(self)
        self._resize_fit_timer.setSingleShot(True)
        self._resize_fit_timer.setInterval(90)
        self._resize_fit_timer.timeout.connect(self._reapply_fit_width_if_active)

        self._build_ui()
        self.set_theme(self._theme_key, self._palette, is_dark=self._is_dark)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 6)
        root.setSpacing(6)

        # ---- Header compatto ----
        self.header_bar = QFrame(self)
        self.header_bar.setObjectName("SideDocHeader")
        hb = QHBoxLayout(self.header_bar)
        hb.setContentsMargins(8, 5, 8, 5)
        hb.setSpacing(5)

        self.btn_open = QPushButton("Apri", self.header_bar)
        self.btn_open.setObjectName("SideDocBtn")
        self.btn_open.setMinimumHeight(28)
        self.btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open.setToolTip("Apri un file PDF o Presentazione (.pptx)")
        self.btn_open.clicked.connect(self.open_file_dialog)
        hb.addWidget(self.btn_open)

        self.doc_title_lbl = QLabel("Nessun documento", self.header_bar)
        self.doc_title_lbl.setObjectName("SideDocTitle")
        self.doc_title_lbl.setWordWrap(False)
        hb.addWidget(self.doc_title_lbl, 1)

        self.btn_prev = QPushButton("‹", self.header_bar)
        self.btn_prev.setObjectName("SideDocIconBtn")
        self.btn_prev.setFixedSize(26, 26)
        self.btn_prev.clicked.connect(lambda: self.go_to_page(self._current_page - 1))
        hb.addWidget(self.btn_prev)

        self.page_lbl = QLabel("0 / 0", self.header_bar)
        self.page_lbl.setObjectName("SideDocMeta")
        hb.addWidget(self.page_lbl)

        self.btn_next = QPushButton("›", self.header_bar)
        self.btn_next.setObjectName("SideDocIconBtn")
        self.btn_next.setFixedSize(26, 26)
        self.btn_next.clicked.connect(lambda: self.go_to_page(self._current_page + 1))
        hb.addWidget(self.btn_next)

        self.btn_zoom_out = QPushButton("-", self.header_bar)
        self.btn_zoom_out.setObjectName("SideDocIconBtn")
        self.btn_zoom_out.setFixedSize(24, 26)
        self.btn_zoom_out.setToolTip("Riduci zoom")
        self.btn_zoom_out.clicked.connect(lambda: self._adjust_zoom(-0.18))
        hb.addWidget(self.btn_zoom_out)

        self.btn_zoom_in = QPushButton("+", self.header_bar)
        self.btn_zoom_in.setObjectName("SideDocIconBtn")
        self.btn_zoom_in.setFixedSize(24, 26)
        self.btn_zoom_in.setToolTip("Aumenta zoom")
        self.btn_zoom_in.clicked.connect(lambda: self._adjust_zoom(0.18))
        hb.addWidget(self.btn_zoom_in)

        self.btn_fit_width = QPushButton("Adatta", self.header_bar)
        self.btn_fit_width.setObjectName("SideDocPillBtn")
        self.btn_fit_width.setCheckable(True)
        self.btn_fit_width.setChecked(True)
        self.btn_fit_width.setFixedHeight(26)
        self.btn_fit_width.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fit_width.setToolTip("Adatta automaticamente la pagina alla larghezza del pannello")
        self.btn_fit_width.clicked.connect(self._on_fit_width_toggled)
        hb.addWidget(self.btn_fit_width)

        self.btn_close = QPushButton("✕", self.header_bar)
        self.btn_close.setObjectName("SideDocIconBtn")
        self.btn_close.setFixedSize(26, 26)
        self.btn_close.setToolTip("Chiudi pannello documento")
        self.btn_close.clicked.connect(self._on_close_clicked)
        hb.addWidget(self.btn_close)
        root.addWidget(self.header_bar)

        # ---- Barra interazione rapida ----
        self.action_bar = QFrame(self)
        self.action_bar.setObjectName("SideDocActionBar")
        ab = QHBoxLayout(self.action_bar)
        ab.setContentsMargins(8, 4, 8, 4)
        ab.setSpacing(6)

        self.btn_mode_drag = QPushButton("Trascina Pagina", self.action_bar)
        self.btn_mode_drag.setObjectName("SideDocPillBtn")
        self.btn_mode_drag.setCheckable(True)
        self.btn_mode_drag.setChecked(True)
        self.btn_mode_drag.setMinimumHeight(26)
        self.btn_mode_drag.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_drag.setToolTip("Trascina qualsiasi pagina/slide o miniatura direttamente nella nota")
        self.btn_mode_drag.clicked.connect(lambda: self._set_interaction_mode("drag"))
        ab.addWidget(self.btn_mode_drag)

        self.btn_mode_crop = QPushButton("Ritaglia Area", self.action_bar)
        self.btn_mode_crop.setObjectName("SideDocPillBtn")
        self.btn_mode_crop.setCheckable(True)
        self.btn_mode_crop.setMinimumHeight(26)
        self.btn_mode_crop.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mode_crop.setToolTip("Disegna un rettangolo sulla pagina per ritagliare grafici o formule")
        self.btn_mode_crop.clicked.connect(lambda: self._set_interaction_mode("crop"))
        ab.addWidget(self.btn_mode_crop)

        ab.addStretch(1)

        self.btn_insert_page = QPushButton("Inserisci Pagina", self.action_bar)
        self.btn_insert_page.setObjectName("SideDocBtn")
        self.btn_insert_page.setMinimumHeight(26)
        self.btn_insert_page.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert_page.clicked.connect(self._insert_current_page_image)
        ab.addWidget(self.btn_insert_page)

        self.btn_insert_text = QPushButton("Testo", self.action_bar)
        self.btn_insert_text.setObjectName("SideDocBtn")
        self.btn_insert_text.setMinimumHeight(26)
        self.btn_insert_text.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_insert_text.setToolTip("Estrai e inserisci il testo della pagina/ritaglio al cursore")
        self.btn_insert_text.clicked.connect(self._insert_current_text)
        ab.addWidget(self.btn_insert_text)

        self.btn_ask_whis = QPushButton("Whis", self.action_bar)
        self.btn_ask_whis.setObjectName("SideDocBtn")
        self.btn_ask_whis.setMinimumHeight(26)
        self.btn_ask_whis.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_ask_whis.setToolTip("Chiedi a Whis di spiegare o riassumere questa pagina")
        self.btn_ask_whis.clicked.connect(self._ask_whis_current_page)
        ab.addWidget(self.btn_ask_whis)
        root.addWidget(self.action_bar)

        # ---- Banner contestuale ritaglio ----
        self.crop_bar = QFrame(self)
        self.crop_bar.setObjectName("SideDocCropBar")
        cb = QHBoxLayout(self.crop_bar)
        cb.setContentsMargins(8, 4, 8, 4)
        cb.setSpacing(6)
        self.crop_hint_lbl = QLabel("Area selezionata: trascinala nella nota o scegli un'azione", self.crop_bar)
        self.crop_hint_lbl.setWordWrap(True)
        cb.addWidget(self.crop_hint_lbl, 1)
        self.btn_crop_insert = QPushButton("Inserisci Ritaglio", self.crop_bar)
        self.btn_crop_insert.setObjectName("SideDocPrimaryBtn")
        self.btn_crop_insert.setMinimumHeight(26)
        self.btn_crop_insert.clicked.connect(self._insert_current_crop_image)
        cb.addWidget(self.btn_crop_insert)
        self.btn_crop_text = QPushButton("Estrai Testo", self.crop_bar)
        self.btn_crop_text.setObjectName("SideDocBtn")
        self.btn_crop_text.setMinimumHeight(26)
        self.btn_crop_text.clicked.connect(self._insert_current_crop_text)
        cb.addWidget(self.btn_crop_text)
        self.btn_crop_clear = QPushButton("Annulla", self.crop_bar)
        self.btn_crop_clear.setObjectName("SideDocBtn")
        self.btn_crop_clear.setMinimumHeight(26)
        self.btn_crop_clear.clicked.connect(self._clear_crop)
        cb.addWidget(self.btn_crop_clear)
        self.crop_bar.hide()
        root.addWidget(self.crop_bar)

        # ---- Corpo (Miniature a sinistra + Pagina a destra) o Empty State ----
        self.empty_card = QFrame(self)
        self.empty_card.setObjectName("SideDocEmptyCard")
        ec_lay = QVBoxLayout(self.empty_card)
        ec_lay.setContentsMargins(24, 32, 24, 32)
        ec_lay.setSpacing(12)
        ec_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title = QLabel("Visualizzatore Documenti Affiancato", self.empty_card)
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title.setWordWrap(True)
        ec_lay.addWidget(self.empty_title)
        self.empty_desc = QLabel(
            "Apri un PDF o una presentazione PowerPoint (.pptx) per consultarla accanto alla nota "
            "e trascinare pagine intere o ritagli di formule/grafici direttamente nel testo.",
            self.empty_card,
        )
        self.empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_desc.setWordWrap(True)
        ec_lay.addWidget(self.empty_desc)
        self.empty_open_btn = QPushButton("Apri PDF o Presentazione...", self.empty_card)
        self.empty_open_btn.setObjectName("SideDocPrimaryBtn")
        self.empty_open_btn.setMinimumHeight(36)
        self.empty_open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_open_btn.clicked.connect(self.open_file_dialog)
        ec_lay.addWidget(self.empty_open_btn, 0, Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty_card, 1)

        self.viewer_body = QWidget(self)
        vb_lay = QHBoxLayout(self.viewer_body)
        vb_lay.setContentsMargins(0, 0, 0, 0)
        vb_lay.setSpacing(6)

        self.thumbs_scroll = QScrollArea(self.viewer_body)
        self.thumbs_scroll.setWidgetResizable(True)
        self.thumbs_scroll.setFixedWidth(124)
        self.thumbs_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.thumbs_container = QWidget()
        self.thumbs_vbox = QVBoxLayout(self.thumbs_container)
        self.thumbs_vbox.setContentsMargins(2, 2, 2, 2)
        self.thumbs_vbox.setSpacing(6)
        self.thumbs_vbox.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.thumbs_scroll.setWidget(self.thumbs_container)
        vb_lay.addWidget(self.thumbs_scroll, 0)

        self.page_scroll = QScrollArea(self.viewer_body)
        self.page_scroll.setWidgetResizable(True)
        self.page_scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.page_canvas = _DocumentPageCanvas(self.page_scroll)
        self.page_canvas.set_providers(
            hi_res_provider=lambda idx: self._model.render_page(idx, zoom=3.0, dpr=1.0),
            crop_provider=lambda idx, rect: self._model.render_crop(idx, rect, zoom=3.6),
        )
        self.page_canvas.cropReady.connect(self._on_crop_ready)
        self.page_canvas.zoomDeltaRequested.connect(self._adjust_zoom)
        self.page_scroll.setWidget(self.page_canvas)
        vb_lay.addWidget(self.page_scroll, 1)

        self.viewer_body.hide()
        root.addWidget(self.viewer_body, 1)

        self._sync_controls_enabled()

    def is_loaded(self) -> bool:
        return self._model.is_loaded()

    def open_file_dialog(self) -> bool:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Apri PDF o Presentazione",
            "",
            "Documenti supportati (*.pdf *.pptx *.ppt);;PDF (*.pdf);;Presentazioni (*.pptx *.ppt)",
        )
        if not path:
            return False
        return self.load_document(path)

    def _current_dpr(self) -> float:
        try:
            dpr = float(self.devicePixelRatioF() or 1.0)
        except Exception:
            dpr = 1.0
        # Almeno 1.5x per antialiasing nitido di testo piccolo e QR/formule anche su monitor 100%
        return max(1.5, min(4.0, dpr))

    def _compute_fit_width_zoom(self, page_idx: int) -> float:
        pw, _ = self._model.page_size_pts(page_idx)
        vp_w = self.page_scroll.viewport().width() if hasattr(self, "page_scroll") else 0
        if vp_w < 80:
            vp_w = max(220, self.width() - 156)
        avail = max(140.0, float(vp_w - 34))
        return max(0.42, min(2.6, round(avail / max(100.0, pw), 3)))

    def _reapply_fit_width_if_active(self):
        if self._fit_width and self._model.is_loaded():
            self.go_to_page(self._current_page)

    def _on_fit_width_toggled(self, checked: bool):
        self._fit_width = bool(checked)
        if self._fit_width and self._model.is_loaded():
            self.go_to_page(self._current_page)

    def load_document(self, file_path: str) -> bool:
        try:
            count = self._model.load(file_path)
        except Exception as exc:
            self.doc_title_lbl.setText(f"Errore: {exc}")
            return False

        self._current_page = 0
        self._fit_width = True
        if hasattr(self, "btn_fit_width"):
            self.btn_fit_width.blockSignals(True)
            self.btn_fit_width.setChecked(True)
            self.btn_fit_width.blockSignals(False)
        self.doc_title_lbl.setText(self._model.title)
        self.doc_title_lbl.setToolTip(self._model.file_path)
        self._rebuild_thumbnails()
        self.empty_card.hide()
        self.viewer_body.show()
        self.go_to_page(0)
        self._sync_controls_enabled()
        QTimer.singleShot(40, self._reapply_fit_width_if_active)
        self.documentLoaded.emit(self._model.file_path)
        return count > 0

    def _rebuild_thumbnails(self):
        while self.thumbs_vbox.count():
            it = self.thumbs_vbox.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.deleteLater()
        self._thumb_cards.clear()

        accent = self._palette.get("accent") or "#38BDF8"
        n = self._model.page_count()
        dpr = self._current_dpr()
        hi_fn = lambda idx: self._model.render_page(idx, zoom=3.0, dpr=1.0)
        for i in range(n):
            thumb = self._model.render_thumbnail(i, target_width=92, dpr=dpr)
            card = _DocumentThumbnailCard(
                i,
                thumb,
                hi_res_provider=hi_fn,
                dark_mode=self._is_dark,
                accent_hex=accent,
                parent=self.thumbs_container,
            )
            card.clicked.connect(self.go_to_page)
            self._thumb_cards.append(card)
            self.thumbs_vbox.addWidget(card)
        self.thumbs_vbox.addStretch(1)

    def go_to_page(self, page_idx: int):
        n = self._model.page_count()
        if n <= 0:
            self.page_lbl.setText("0 / 0")
            return
        idx = max(0, min(n - 1, int(page_idx)))
        self._current_page = idx
        self.page_lbl.setText(f"{idx + 1} / {n}")
        if self._fit_width:
            self._zoom = self._compute_fit_width_zoom(idx)
        qimg = self._model.render_page(idx, zoom=self._zoom, dpr=self._current_dpr())
        self.page_canvas.set_page_image(idx, qimg)
        self.crop_bar.hide()

        for i, card in enumerate(self._thumb_cards):
            card.set_selected(i == idx)
        if 0 <= idx < len(self._thumb_cards):
            self.thumbs_scroll.ensureWidgetVisible(self._thumb_cards[idx], 10, 20)
        self._sync_controls_enabled()

    def _adjust_zoom(self, delta: float):
        if not self._model.is_loaded():
            return
        if self._fit_width:
            self._fit_width = False
            if hasattr(self, "btn_fit_width"):
                self.btn_fit_width.blockSignals(True)
                self.btn_fit_width.setChecked(False)
                self.btn_fit_width.blockSignals(False)
        new_z = max(0.42, min(3.0, round(self._zoom + float(delta), 2)))
        if abs(new_z - self._zoom) < 0.01:
            return
        self._zoom = new_z
        qimg = self._model.render_page(self._current_page, zoom=self._zoom, dpr=self._current_dpr())
        self.page_canvas.set_page_image(self._current_page, qimg)
        self.crop_bar.hide()

    def _set_interaction_mode(self, mode: str):
        is_crop = (mode == "crop")
        self.btn_mode_drag.setChecked(not is_crop)
        self.btn_mode_crop.setChecked(is_crop)
        self.page_canvas.set_mode("crop" if is_crop else "drag")
        if not is_crop:
            self.crop_bar.hide()

    def _on_crop_ready(self, _norm_rect: QRectF):
        self.crop_bar.show()

    def _clear_crop(self):
        self.page_canvas.clear_crop()
        self.crop_bar.hide()

    def _insert_current_page_image(self):
        if not self._model.is_loaded():
            return
        qimg = self._model.render_page(self._current_page, zoom=3.0, dpr=1.0)
        if not qimg.isNull():
            self.insertImageRequested.emit(qimg, f"{self._model.title} p.{self._current_page + 1}")

    def _insert_current_crop_image(self):
        nr = self.page_canvas.current_crop()
        if nr is None or not self._model.is_loaded():
            return
        qimg = self._model.render_crop(self._current_page, nr, zoom=3.6)
        if not qimg.isNull():
            self.insertImageRequested.emit(qimg, f"Ritaglio {self._model.title} p.{self._current_page + 1}")
            self._clear_crop()

    def _insert_current_text(self):
        if not self._model.is_loaded():
            return
        nr = self.page_canvas.current_crop()
        if nr is not None:
            txt = self._model.extract_crop_text(self._current_page, nr)
        else:
            txt = self._model.extract_page_text(self._current_page)
        if txt:
            self.insertTextRequested.emit(txt)

    def _insert_current_crop_text(self):
        nr = self.page_canvas.current_crop()
        if nr is None or not self._model.is_loaded():
            return
        txt = self._model.extract_crop_text(self._current_page, nr)
        if txt:
            self.insertTextRequested.emit(txt)
            self._clear_crop()

    def _ask_whis_current_page(self):
        if not self._model.is_loaded():
            return
        nr = self.page_canvas.current_crop()
        txt = (
            self._model.extract_crop_text(self._current_page, nr)
            if nr is not None
            else self._model.extract_page_text(self._current_page)
        )
        self.askWhisRequested.emit(self._model.title, txt, self._current_page + 1)

    def _sync_controls_enabled(self):
        loaded = self._model.is_loaded()
        n = self._model.page_count()
        self.btn_prev.setEnabled(loaded and self._current_page > 0)
        self.btn_next.setEnabled(loaded and self._current_page < (n - 1))
        for w in (
            self.btn_zoom_out,
            self.btn_zoom_in,
            self.btn_fit_width,
            self.btn_mode_drag,
            self.btn_mode_crop,
            self.btn_insert_page,
            self.btn_insert_text,
            self.btn_ask_whis,
        ):
            w.setEnabled(loaded)

    def showEvent(self, event):
        super().showEvent(event)
        if self._fit_width and self._model.is_loaded():
            self._resize_fit_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._fit_width and self._model.is_loaded():
            self._resize_fit_timer.start()

    def _on_close_clicked(self):
        self.hide()
        self.closed.emit()

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for u in mime.urls():
                if u.isLocalFile() and os.path.splitext(u.toLocalFile())[1].lower() in SUPPORTED_DOC_EXTENSIONS:
                    event.acceptProposedAction()
                    return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for u in mime.urls():
                if u.isLocalFile():
                    lp = u.toLocalFile()
                    if os.path.splitext(lp)[1].lower() in SUPPORTED_DOC_EXTENSIONS:
                        self.load_document(lp)
                        event.acceptProposedAction()
                        return
        super().dropEvent(event)

    def set_theme(self, theme_key: str, palette: Optional[Dict[str, str]] = None, is_dark: bool = True):
        self._theme_key = theme_key
        self._palette = dict(palette or {})
        self._is_dark = bool(is_dark)
        p = self._palette

        bg = p.get("card_bg") or ("#0F1522" if self._is_dark else "#F8FAFC")
        sub_bg = p.get("surface_bg") or ("#161E2E" if self._is_dark else "#FFFFFF")
        bd = p.get("card_border") or p.get("border") or ("#263244" if self._is_dark else "#CBD5E1")
        fg = p.get("text") or ("#F1F5F9" if self._is_dark else "#0F172A")
        muted = p.get("subtitle") or p.get("muted") or ("#94A3B8" if self._is_dark else "#475569")
        accent = p.get("accent") or "#38BDF8"
        btn_bg = p.get("btn_bg") or ("#1E293B" if self._is_dark else "#E2E8F0")
        hv = p.get("btn_hover_bg") or ("#334155" if self._is_dark else "#CBD5E1")

        self.setStyleSheet(
            f"QFrame#SideDocumentPane {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 10px; }}"
            f"QFrame#SideDocHeader, QFrame#SideDocActionBar, QFrame#SideDocEmptyCard "
            f"{{ background-color: {sub_bg}; border: 1px solid {bd}; border-radius: 8px; }}"
            f"QFrame#SideDocCropBar {{ background-color: {sub_bg}; border: 1px solid {accent}; border-radius: 8px; }}"
            f"QLabel#SideDocTitle {{ color: {fg}; font-size: 12px; font-weight: 700; background: transparent; }}"
            f"QLabel#SideDocMeta {{ color: {muted}; font-size: 11px; font-weight: 600; background: transparent; }}"
            f"QPushButton#SideDocBtn, QPushButton#SideDocIconBtn, QPushButton#SideDocPillBtn "
            f"{{ background-color: {btn_bg}; color: {fg}; border: 1px solid {bd}; border-radius: 6px; padding: 3px 8px; font-size: 11px; font-weight: 600; }}"
            f"QPushButton#SideDocBtn:hover, QPushButton#SideDocIconBtn:hover, QPushButton#SideDocPillBtn:hover {{ background-color: {hv}; }}"
            f"QPushButton#SideDocPillBtn:checked {{ background-color: {accent}; color: #0F172A; border: 1px solid {accent}; font-weight: 700; }}"
            f"QPushButton#SideDocPrimaryBtn {{ background-color: {accent}; color: #0F172A; border: none; border-radius: 6px; padding: 4px 12px; font-size: 11.5px; font-weight: 700; }}"
        )
        self.empty_title.setStyleSheet(f"color: {fg}; font-size: 14px; font-weight: 700; background: transparent;")
        self.empty_desc.setStyleSheet(f"color: {muted}; font-size: 12px; background: transparent;")
        self.crop_hint_lbl.setStyleSheet(f"color: {fg}; font-size: 11px; font-weight: 600; background: transparent;")
        self.btn_open.setIcon(get_icon("folder", theme_key=theme_key, role="accent", size=13))
        self.btn_ask_whis.setIcon(get_icon("sparkles", theme_key=theme_key, role="accent", size=13))
        self.page_canvas.set_theme(self._is_dark, accent)
        for card in self._thumb_cards:
            card.set_theme(self._is_dark, accent)
