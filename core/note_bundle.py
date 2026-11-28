"""
core/note_bundle.py
Serializzatore e deserializzatore portatile per pacchetti nota `.flownote` (archivio ZIP)
che conserva integralmente Markdown, formule LaTeX, badge di stato, immagini inline e allegati.
"""

from __future__ import annotations

import io
import json
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from core.paths import get_user_data_dir, get_user_data_path

BUNDLE_EXT = ".flownote"
BUNDLE_FORMAT_VERSION = 1

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\r\n]+)\)")
_MD_FILE_BLOCK_RE = re.compile(r"\[📄\s*([^\]]+)\]\(([^)\r\n]+)\)")


def _resolve_local_asset(raw_path: str) -> Optional[Path]:
    clean = (raw_path or "").strip().strip('"').strip("'")
    if not clean or re.match(r"^(?:https?://|data:|mailto:)", clean, re.IGNORECASE):
        return None
    p = Path(clean)
    if p.is_absolute() and p.is_file():
        return p
    rel = get_user_data_dir() / clean
    if rel.is_file():
        return rel
    if p.is_file():
        return p
    return None


def _make_preview_text(md_text: str, max_len: int = 180) -> str:
    txt = (md_text or "").strip()
    txt = re.sub(r"```[\s\S]*?```", " ", txt)
    txt = re.sub(r"!\[([^\]]*)\]\([^)]+\)", "[Immagine]", txt)
    txt = re.sub(r"\[📄\s*([^\]]+)\]\([^)]+\)", r"[\1]", txt)
    txt = re.sub(r"^\s*[-*]\s+\[status:[a-z_]+\]\s*", "", txt, flags=re.MULTILINE)
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) > max_len:
        return txt[: max_len - 1].rstrip() + "…"
    return txt


def export_note_bundle_bytes(
    note_dict: Dict[str, Any],
    sender_username: str = "",
    sender_display_name: str = "",
    message: str = "",
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Impacchetta una nota (Markdown + LaTeX + immagini note_media + allegati)
    in un archivio ZIP `.flownote` pronto per salvataggio su file o invio cloud.
    """
    raw_md = str(note_dict.get("content_markdown") or "")
    title = str(note_dict.get("title") or "Nota condivisa").strip() or "Nota condivisa"
    subject = str(note_dict.get("subject") or "Generale").strip() or "Generale"
    topic = str(note_dict.get("topic") or subject).strip() or subject
    note_type = str(note_dict.get("note_type") or "appunto").strip() or "appunto"
    tags = str(note_dict.get("tags") or "").strip()

    packaged_files: Dict[str, bytes] = {}
    src_to_arc: Dict[str, str] = {}
    media_count = 0
    attachment_count = 0

    def _package_asset(raw_target: str, folder_prefix: str, is_media: bool) -> str:
        nonlocal media_count, attachment_count
        resolved = _resolve_local_asset(raw_target)
        if resolved is None:
            return raw_target
        key = str(resolved.resolve())
        if key in src_to_arc:
            return src_to_arc[key]
        try:
            data = resolved.read_bytes()
        except OSError:
            return raw_target

        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", resolved.name).strip("._") or "asset.bin"
        idx = (media_count + 1) if is_media else (attachment_count + 1)
        arc_path = f"{folder_prefix}/{idx:03d}_{safe_name}"
        while arc_path in packaged_files:
            arc_path = f"{folder_prefix}/{idx:03d}_{uuid.uuid4().hex[:5]}_{safe_name}"
        packaged_files[arc_path] = data
        src_to_arc[key] = arc_path
        if is_media:
            media_count += 1
        else:
            attachment_count += 1
        return arc_path

    def _repl_img(m: re.Match) -> str:
        alt = m.group(1)
        target = m.group(2)
        arc = _package_asset(target, "media", True)
        return f"![{alt}]({arc})"

    def _repl_file(m: re.Match) -> str:
        fname = m.group(1)
        target = m.group(2)
        arc = _package_asset(target, "attachments", False)
        return f"[📄 {fname}]({arc})"

    portable_md = _MD_IMAGE_RE.sub(_repl_img, raw_md)
    portable_md = _MD_FILE_BLOCK_RE.sub(_repl_file, portable_md)

    preview = _make_preview_text(raw_md)
    manifest: Dict[str, Any] = {
        "format": "flownote",
        "version": BUNDLE_FORMAT_VERSION,
        "exported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "title": title,
        "subject": subject,
        "topic": topic,
        "note_type": note_type,
        "tags": tags,
        "sender_username": str(sender_username or "").strip(),
        "sender_display_name": str(sender_display_name or "").strip(),
        "message": str(message or "").strip(),
        "preview_text": preview,
        "media_count": media_count,
        "attachment_count": attachment_count,
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("note.md", portable_md)
        for arc_path, data in packaged_files.items():
            zf.writestr(arc_path, data)

    out_bytes = buf.getvalue()
    stats = {
        "media_count": media_count,
        "attachment_count": attachment_count,
        "size_bytes": len(out_bytes),
        "preview_text": preview,
        "manifest": manifest,
    }
    return out_bytes, stats


def export_note_bundle_to_file(
    note_dict: Dict[str, Any],
    dest_path: Union[str, Path],
    sender_username: str = "",
    sender_display_name: str = "",
    message: str = "",
) -> Dict[str, Any]:
    raw_bytes, stats = export_note_bundle_bytes(
        note_dict,
        sender_username=sender_username,
        sender_display_name=sender_display_name,
        message=message,
    )
    out = Path(dest_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw_bytes)
    stats["path"] = str(out)
    return stats


def import_note_bundle(
    bundle_source: Union[bytes, bytearray, str, Path],
    target_subject: Optional[str] = None,
    target_profile: Optional[str] = None,
    sender_fallback: str = "",
) -> Dict[str, Any]:
    """
    Estrae un archivio `.flownote` (bytes o file), copia media e allegati nelle cartelle
    locali di FlowLocal, riscrive i percorsi nel Markdown e salva la nota nel Quaderno locale.
    """
    from database import db

    if isinstance(bundle_source, (bytes, bytearray)):
        stream: Any = io.BytesIO(bytes(bundle_source))
    else:
        stream = str(bundle_source)

    with zipfile.ZipFile(stream, "r") as zf:
        names = set(zf.namelist())
        if "note.md" not in names:
            raise ValueError("Archivio .flownote non valido: note.md mancante.")
        md_text = zf.read("note.md").decode("utf-8", errors="replace")
        manifest: Dict[str, Any] = {}
        if "manifest.json" in names:
            try:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8", errors="replace"))
            except Exception:
                manifest = {}

        media_dir = get_user_data_path("note_media")
        media_dir.mkdir(parents=True, exist_ok=True)
        att_dir = get_user_data_path("note_attachments")
        att_dir.mkdir(parents=True, exist_ok=True)

        arc_to_local: Dict[str, str] = {}
        media_imported = 0
        att_imported = 0

        for name in sorted(names):
            if name.endswith("/"):
                continue
            if name.startswith("media/"):
                base = os.path.basename(name) or f"img_{uuid.uuid4().hex[:6]}.png"
                stem, ext = os.path.splitext(base)
                unique = f"{stem}_{uuid.uuid4().hex[:6]}{ext or '.png'}"
                dest = media_dir / unique
                dest.write_bytes(zf.read(name))
                arc_to_local[name] = f"note_media/{unique}"
                media_imported += 1
            elif name.startswith("attachments/"):
                base = os.path.basename(name) or f"file_{uuid.uuid4().hex[:6]}.bin"
                stem, ext = os.path.splitext(base)
                unique = f"{stem}_{uuid.uuid4().hex[:6]}{ext}"
                dest = att_dir / unique
                dest.write_bytes(zf.read(name))
                arc_to_local[name] = str(dest.resolve()).replace("\\", "/")
                att_imported += 1

    def _rewrite_img(m: re.Match) -> str:
        alt = m.group(1)
        tgt = m.group(2).strip()
        return f"![{alt}]({arc_to_local.get(tgt, tgt)})"

    def _rewrite_file(m: re.Match) -> str:
        fname = m.group(1)
        tgt = m.group(2).strip()
        return f"[📄 {fname}]({arc_to_local.get(tgt, tgt)})"

    local_md = _MD_IMAGE_RE.sub(_rewrite_img, md_text)
    local_md = _MD_FILE_BLOCK_RE.sub(_rewrite_file, local_md)

    title = str(manifest.get("title") or "Nota ricevuta").strip() or "Nota ricevuta"
    subject = str(target_subject or manifest.get("subject") or "Condivise").strip() or "Condivise"
    topic = str(manifest.get("topic") or subject).strip() or subject
    note_type = str(manifest.get("note_type") or "appunto").strip() or "appunto"
    tags = str(manifest.get("tags") or "").strip()

    sender_disp = str(
        manifest.get("sender_display_name")
        or manifest.get("sender_username")
        or sender_fallback
        or "Amico FlowLocal"
    ).strip()
    sender_user = str(manifest.get("sender_username") or "").strip()
    author_label = f"@{sender_user}" if sender_user else sender_disp

    acc = db.get_google_account()
    profile_val = str(target_profile or acc.get("display_name") or "Alessandro").strip() or "Alessandro"

    note_id = db.add_study_note(
        title=title,
        content_markdown=local_md,
        note_type=note_type,
        tags=tags,
        profile=profile_val,
        subject=subject,
        topic=topic,
        created_by_name=author_label,
        last_edited_by_name=author_label,
    )

    return {
        "note_id": int(note_id),
        "title": title,
        "subject": subject,
        "media_count": media_imported,
        "attachment_count": att_imported,
        "manifest": manifest,
    }
