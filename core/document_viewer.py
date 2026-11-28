"""
core/document_viewer.py
Motore unificato di caricamento, rendering ad alta definizione, ritaglio, ricerca
ed estrazione testo per PDF (PyMuPDF) e Presentazioni PowerPoint (.pptx/.ppt),
con conversione trasparente PDF via LibreOffice / PowerPoint COM e fallback pure-Python OOXML.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import shutil
import subprocess
import threading
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pymupdf
from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen

from core.paths import get_cache_dir

SUPPORTED_DOC_EXTENSIONS = {".pdf", ".pptx", ".ppt"}


@dataclass
class _FallbackSlideData:
    index: int
    title: str = ""
    paragraphs: List[str] = field(default_factory=list)
    images: List[bytes] = field(default_factory=list)

    def full_text(self) -> str:
        parts = []
        if self.title:
            parts.append(self.title)
        parts.extend(self.paragraphs)
        return "\n".join(parts).strip()


def _qimage_from_pymupdf_pixmap(pix: pymupdf.Pixmap) -> QImage:
    if pix.alpha:
        fmt = QImage.Format.Format_RGBA8888
    else:
        fmt = QImage.Format.Format_RGB888
    qimg = QImage(pix.samples, pix.width, pix.height, pix.stride, fmt)
    return qimg.copy()


def _convert_ppt_to_cached_pdf(src_path: str) -> Optional[str]:
    """
    Prova a convertire un file .pptx/.ppt in PDF nella cache locale usando
    LibreOffice (`soffice`) oppure PowerPoint COM su Windows.
    Restituisce il percorso del PDF se riuscito, altrimenti None.
    """
    abs_src = os.path.abspath(src_path)
    try:
        st = os.stat(abs_src)
        sig = f"{abs_src}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")
    except OSError:
        return None
    cache_key = hashlib.sha256(sig).hexdigest()[:20]
    cache_dir = get_cache_dir() / "doc_preview"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_pdf = cache_dir / f"{cache_key}.pdf"
    if cached_pdf.exists() and cached_pdf.stat().st_size > 128:
        return str(cached_pdf)

    # 1. LibreOffice headless se disponibile
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if soffice:
        try:
            tmp_out_dir = cache_dir / f"tmp_{cache_key}"
            tmp_out_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(tmp_out_dir), abs_src],
                check=True,
                timeout=35,
                capture_output=True,
            )
            stem_pdf = tmp_out_dir / f"{Path(abs_src).stem}.pdf"
            if stem_pdf.exists() and stem_pdf.stat().st_size > 128:
                shutil.move(str(stem_pdf), str(cached_pdf))
                shutil.rmtree(tmp_out_dir, ignore_errors=True)
                return str(cached_pdf)
            shutil.rmtree(tmp_out_dir, ignore_errors=True)
        except Exception:
            pass

    # 2. PowerPoint COM su Windows (silenzioso, solo se Office installato)
    if os.name == "nt":
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            ppt_app = None
            pres = None
            try:
                ppt_app = win32com.client.DispatchEx("PowerPoint.Application")
                pres = ppt_app.Presentations.Open(abs_src, ReadOnly=True, Untitled=False, WithWindow=False)
                # 32 == ppSaveAsPDF
                pres.SaveAs(str(cached_pdf), 32)
            finally:
                if pres is not None:
                    try:
                        pres.Close()
                    except Exception:
                        pass
                if ppt_app is not None:
                    try:
                        ppt_app.Quit()
                    except Exception:
                        pass
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
            if cached_pdf.exists() and cached_pdf.stat().st_size > 128:
                return str(cached_pdf)
        except Exception:
            pass

    return None


def _parse_pptx_ooxml(src_path: str) -> List[_FallbackSlideData]:
    """Parser OOXML pure-Python per slide .pptx (titoli, paragrafi e immagini incorporate)."""
    slides_out: List[_FallbackSlideData] = []
    ns_p = "http://schemas.openxmlformats.org/presentationml/2006/main"
    ns_a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    ns_r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    with zipfile.ZipFile(src_path, "r") as zf:
        names = set(zf.namelist())
        ordered_slide_paths: List[str] = []

        # Usa presentation.xml + presentation.xml.rels per l'ordine reale delle slide
        if "ppt/presentation.xml" in names and "ppt/_rels/presentation.xml.rels" in names:
            try:
                rels_root = ET.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
                rel_map: Dict[str, str] = {}
                for rel in rels_root:
                    rid = rel.attrib.get("Id", "")
                    tgt = rel.attrib.get("Target", "")
                    if rid and tgt:
                        norm_tgt = tgt.lstrip("/")
                        if not norm_tgt.startswith("ppt/"):
                            norm_tgt = posixpath.normpath(posixpath.join("ppt", norm_tgt))
                        rel_map[rid] = norm_tgt
                pres_root = ET.fromstring(zf.read("ppt/presentation.xml"))
                for sld_id in pres_root.iter(f"{{{ns_p}}}sldId"):
                    rid = sld_id.attrib.get(f"{{{ns_r}}}id", "")
                    if rid in rel_map and rel_map[rid] in names:
                        ordered_slide_paths.append(rel_map[rid])
            except Exception:
                ordered_slide_paths = []

        if not ordered_slide_paths:
            import re

            raw_slides = [
                n for n in names
                if n.startswith("ppt/slides/slide") and n.endswith(".xml")
            ]

            def _sld_num(p: str) -> int:
                m = re.search(r"slide(\d+)\.xml$", p)
                return int(m.group(1)) if m else 999999

            ordered_slide_paths = sorted(raw_slides, key=_sld_num)

        for idx, slide_path in enumerate(ordered_slide_paths):
            sd = _FallbackSlideData(index=idx)
            try:
                root = ET.fromstring(zf.read(slide_path))
            except Exception:
                slides_out.append(sd)
                continue

            for sp in root.iter(f"{{{ns_p}}}sp"):
                ph_type = ""
                ph = sp.find(f".//{{{ns_p}}}ph")
                if ph is not None:
                    ph_type = (ph.attrib.get("type") or "").lower()

                sp_lines: List[str] = []
                for p_el in sp.iter(f"{{{ns_a}}}p"):
                    runs = [t_el.text for t_el in p_el.iter(f"{{{ns_a}}}t") if t_el.text]
                    line = "".join(runs).strip()
                    if line:
                        sp_lines.append(line)
                if not sp_lines:
                    continue
                if ph_type in ("title", "ctrtitle") and not sd.title:
                    sd.title = " ".join(sp_lines)
                else:
                    sd.paragraphs.extend(sp_lines)

            # Carica eventuali immagini dalle relazioni della slide
            slide_dir = posixpath.dirname(slide_path)
            rels_path = posixpath.join(slide_dir, "_rels", posixpath.basename(slide_path) + ".rels")
            if rels_path in names:
                try:
                    srels = ET.fromstring(zf.read(rels_path))
                    for rel in srels:
                        rtype = (rel.attrib.get("Type") or "").lower()
                        tgt = rel.attrib.get("Target") or ""
                        if "image" not in rtype or not tgt:
                            continue
                        media_path = posixpath.normpath(posixpath.join(slide_dir, tgt))
                        if media_path in names:
                            sd.images.append(zf.read(media_path))
                except Exception:
                    pass

            slides_out.append(sd)

    return slides_out


class SideDocumentModel:
    """
    Astrazione unificata di lettura/rendering per il pannello documenti laterale.
    Supporta PDF nativamente via PyMuPDF e PPTX via conversione cached PDF o parser OOXML.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.file_path: str = ""
        self.title: str = ""
        self.doc_kind: str = ""
        self._pdf_doc: Optional[pymupdf.Document] = None
        self._fallback_slides: List[_FallbackSlideData] = []
        self._slide_cache: Dict[int, QImage] = {}

    def is_loaded(self) -> bool:
        return (self._pdf_doc is not None) or bool(self._fallback_slides)

    def load(self, file_path: str) -> int:
        abs_path = os.path.abspath(file_path)
        if not os.path.exists(abs_path):
            raise FileNotFoundError(f"File non trovato: {abs_path}")

        ext = os.path.splitext(abs_path)[1].lower()
        if ext not in SUPPORTED_DOC_EXTENSIONS:
            raise ValueError(f"Formato non supportato: {ext}")

        self.close()
        self.file_path = abs_path
        self.title = os.path.basename(abs_path)

        if ext == ".pdf":
            self.doc_kind = "pdf"
            self._pdf_doc = pymupdf.open(abs_path)
            return len(self._pdf_doc)

        # Presentazione (.pptx / .ppt)
        self.doc_kind = "pptx"
        converted_pdf = _convert_ppt_to_cached_pdf(abs_path)
        if converted_pdf and os.path.exists(converted_pdf):
            self._pdf_doc = pymupdf.open(converted_pdf)
            return len(self._pdf_doc)

        if ext == ".pptx":
            self._fallback_slides = _parse_pptx_ooxml(abs_path)
            if not self._fallback_slides:
                raise RuntimeError("La presentazione .pptx non contiene slide leggibili.")
            return len(self._fallback_slides)

        raise RuntimeError(
            "Per visualizzare file .ppt legacy è necessario PowerPoint o LibreOffice installato."
        )

    def page_count(self) -> int:
        if self._pdf_doc is not None:
            return len(self._pdf_doc)
        return len(self._fallback_slides)

    def page_size_pts(self, page_idx: int) -> Tuple[float, float]:
        with self._lock:
            n = self.page_count()
            if page_idx < 0 or page_idx >= n:
                return (595.0, 842.0)
            if self._pdf_doc is not None:
                r = self._pdf_doc[page_idx].rect
                return (max(100.0, float(r.width)), max(100.0, float(r.height)))
            return (880.0, 495.0)

    def _render_fallback_slide_base(self, page_idx: int) -> QImage:
        if page_idx in self._slide_cache:
            return self._slide_cache[page_idx]
        sd = self._fallback_slides[page_idx]
        w, h = 1280, 720
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(QColor("#FFFFFF"))

        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # Barra superiore sottile stile presentazione
        p.fillRect(0, 0, w, 10, QColor("#0EA5E9"))
        p.setPen(QPen(QColor("#E2E8F0"), 2))
        p.drawRect(1, 1, w - 2, h - 2)

        y_cur = 54
        if sd.title:
            f_title = QFont("Segoe UI", 28, QFont.Weight.Bold)
            p.setFont(f_title)
            p.setPen(QColor("#0F172A"))
            title_rect = QRectF(64, y_cur, w - 128, 105)
            p.drawText(title_rect, Qt.TextFlag.TextWordWrap, sd.title)
            y_cur += 116
        else:
            f_title = QFont("Segoe UI", 22, QFont.Weight.Bold)
            p.setFont(f_title)
            p.setPen(QColor("#64748B"))
            p.drawText(QRectF(64, y_cur, w - 128, 48), Qt.TextFlag.TextSingleLine, f"Slide {page_idx + 1}")
            y_cur += 68

        has_imgs = bool(sd.images)
        text_w = (w - 144) // 2 if has_imgs and sd.paragraphs else (w - 128)
        if sd.paragraphs:
            f_body = QFont("Segoe UI", 17)
            p.setFont(f_body)
            p.setPen(QColor("#1E293B"))
            body_txt = "\n\n".join(f"• {ln}" for ln in sd.paragraphs[:14])
            p.drawText(QRectF(64, y_cur, text_w, h - y_cur - 60), Qt.TextFlag.TextWordWrap, body_txt)

        if has_imgs:
            img_x = 64 + text_w + 32 if sd.paragraphs else 80
            img_w = (w - img_x - 64)
            img_h = h - y_cur - 70
            sub = QImage.fromData(sd.images[0])
            if not sub.isNull():
                scaled = sub.scaled(
                    max(120, int(img_w)),
                    max(120, int(img_h)),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                dx = img_x + max(0, (int(img_w) - scaled.width()) // 2)
                dy = y_cur + max(0, (int(img_h) - scaled.height()) // 2)
                p.drawImage(dx, dy, scaled)

        # Numero slide in basso a destra
        p.setFont(QFont("Segoe UI", 12))
        p.setPen(QColor("#94A3B8"))
        p.drawText(QRectF(64, h - 42, w - 128, 28), Qt.AlignmentFlag.AlignRight, f"Slide {page_idx + 1}")
        p.end()

        self._slide_cache[page_idx] = img
        return img

    def render_page(self, page_idx: int, zoom: float = 1.45, dpr: float = 1.0) -> QImage:
        with self._lock:
            n = self.page_count()
            if page_idx < 0 or page_idx >= n:
                return QImage()
            z = max(0.3, min(4.0, float(zoom)))
            eff_dpr = max(1.0, min(4.0, float(dpr or 1.0)))
            if self._pdf_doc is not None:
                page = self._pdf_doc[page_idx]
                mat = pymupdf.Matrix(z * eff_dpr, z * eff_dpr)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                img = _qimage_from_pymupdf_pixmap(pix)
                img.setDevicePixelRatio(eff_dpr)
                return img

            base = self._render_fallback_slide_base(page_idx)
            target_w = max(320, int(round(880 * z * eff_dpr)))
            img = base.scaledToWidth(target_w, Qt.TransformationMode.SmoothTransformation)
            img.setDevicePixelRatio(eff_dpr)
            return img

    def render_thumbnail(self, page_idx: int, target_width: int = 108, dpr: float = 1.0) -> QImage:
        with self._lock:
            n = self.page_count()
            if page_idx < 0 or page_idx >= n:
                return QImage()
            tw = max(48, int(target_width))
            eff_dpr = max(1.0, min(4.0, float(dpr or 1.0)))
            if self._pdf_doc is not None:
                page = self._pdf_doc[page_idx]
                pw = max(1.0, float(page.rect.width))
                scale = (tw * eff_dpr) / pw
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                img = _qimage_from_pymupdf_pixmap(pix)
                img.setDevicePixelRatio(eff_dpr)
                return img
            base = self._render_fallback_slide_base(page_idx)
            img = base.scaledToWidth(int(round(tw * eff_dpr)), Qt.TransformationMode.SmoothTransformation)
            img.setDevicePixelRatio(eff_dpr)
            return img

    def render_crop(self, page_idx: int, norm_rect: QRectF, zoom: float = 3.0) -> QImage:
        with self._lock:
            n = self.page_count()
            if page_idx < 0 or page_idx >= n:
                return QImage()
            nx1 = max(0.0, min(1.0, float(norm_rect.left())))
            ny1 = max(0.0, min(1.0, float(norm_rect.top())))
            nx2 = max(nx1 + 0.01, min(1.0, float(norm_rect.right())))
            ny2 = max(ny1 + 0.01, min(1.0, float(norm_rect.bottom())))
            z = max(0.8, min(5.0, float(zoom)))

            if self._pdf_doc is not None:
                page = self._pdf_doc[page_idx]
                r = page.rect
                clip = pymupdf.Rect(
                    r.x0 + nx1 * r.width,
                    r.y0 + ny1 * r.height,
                    r.x0 + nx2 * r.width,
                    r.y0 + ny2 * r.height,
                )
                pix = page.get_pixmap(matrix=pymupdf.Matrix(z, z), clip=clip, alpha=False)
                return _qimage_from_pymupdf_pixmap(pix)

            base = self._render_fallback_slide_base(page_idx)
            bw, bh = base.width(), base.height()
            x = int(round(nx1 * bw))
            y = int(round(ny1 * bh))
            cw = max(8, int(round((nx2 - nx1) * bw)))
            ch = max(8, int(round((ny2 - ny1) * bh)))
            return base.copy(x, y, cw, ch)

    def extract_page_text(self, page_idx: int) -> str:
        with self._lock:
            n = self.page_count()
            if page_idx < 0 or page_idx >= n:
                return ""
            if self._pdf_doc is not None:
                return (self._pdf_doc[page_idx].get_text("text") or "").strip()
            return self._fallback_slides[page_idx].full_text()

    def extract_crop_text(self, page_idx: int, norm_rect: QRectF) -> str:
        with self._lock:
            n = self.page_count()
            if page_idx < 0 or page_idx >= n:
                return ""
            if self._pdf_doc is not None:
                page = self._pdf_doc[page_idx]
                r = page.rect
                nx1 = max(0.0, min(1.0, float(norm_rect.left())))
                ny1 = max(0.0, min(1.0, float(norm_rect.top())))
                nx2 = max(nx1 + 0.01, min(1.0, float(norm_rect.right())))
                ny2 = max(ny1 + 0.01, min(1.0, float(norm_rect.bottom())))
                clip = pymupdf.Rect(
                    r.x0 + nx1 * r.width,
                    r.y0 + ny1 * r.height,
                    r.x0 + nx2 * r.width,
                    r.y0 + ny2 * r.height,
                )
                return (page.get_text("text", clip=clip) or "").strip()
            return self._fallback_slides[page_idx].full_text()

    def search(self, query: str) -> List[int]:
        q = (query or "").strip().lower()
        if not q:
            return []
        hits: List[int] = []
        with self._lock:
            n = self.page_count()
            for i in range(n):
                if self._pdf_doc is not None:
                    if self._pdf_doc[i].search_for(q):
                        hits.append(i)
                else:
                    if q in self._fallback_slides[i].full_text().lower():
                        hits.append(i)
        return hits

    def close(self):
        with self._lock:
            if self._pdf_doc is not None:
                try:
                    self._pdf_doc.close()
                except Exception:
                    pass
                self._pdf_doc = None
            self._fallback_slides = []
            self._slide_cache.clear()
            self.file_path = ""
            self.title = ""
            self.doc_kind = ""
