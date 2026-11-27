"""
core/flow_groups.py
Engine FlowGroups per la collaborazione su appunti e sbobine universitarie.

Supporta 3 modalità con struttura identica (group_manifest.json, .lock UTC TTL 30m, .history/ 15 versioni):
  1. Creazione in-app su Google Drive API v3 con scope non-sensibile `drive.file` (+ link condivisibile opzionale)
  2. Unione a cartelle condivise (ID / Link Drive o selezionate via Google Picker nella PWA)
  3. Fallback su Cartella Locale / Google Drive Desktop (PC)

Anti-duplicati Drive API: ogni scrittura verifica prima l'esistenza tramite query
`name = '...' and '<parent_id>' in parents and trashed = false` ed esegue `files().update` invece di `files().create`.
"""

from __future__ import annotations

import io
import json
import os
import re
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
    GOOGLE_DRIVE_AVAILABLE = True
except ImportError:
    GOOGLE_DRIVE_AVAILABLE = False

from core.cloud_sync import sanitize_filename
from core.paths import get_resource_path, get_user_data_path, is_frozen
from database.db_manager import db

GOOGLE_ACCOUNT_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/drive.file",
]
DRIVE_SCOPES = GOOGLE_ACCOUNT_SCOPES
LOCK_TTL_SECONDS = 1800  # 30 minuti
HISTORY_MAX_VERSIONS = 15

DEFAULT_GROUP_COLOR = "#6366F1"
GROUP_COLOR_PALETTE = [
    "#6366F1",
    "#3B82F6",
    "#10B981",
    "#F59E0B",
    "#EF4444",
    "#8B5CF6",
    "#EC4899",
    "#14B8A6",
    "#F97316",
    "#06B6D4",
]
DEFAULT_GROUP_PERMISSIONS: Dict[str, bool] = {
    "users_can_delete_own": True,
    "users_can_delete_any": False,
    "users_can_set_maintenance": True,
    "users_can_manage_bots": False,
}

NOTE_STATUS_PUBLISHED = "published"
NOTE_STATUS_MAINTENANCE = "maintenance"
VALID_NOTE_STATUSES = (NOTE_STATUS_PUBLISHED, NOTE_STATUS_MAINTENANCE)

CHANNEL_KIND_NOTES = "notes"
CHANNEL_KIND_POSTS = "posts"
CHANNEL_KIND_SCHEDULE = "schedule"
CHANNEL_KIND_RESOURCES = "resources"
VALID_CHANNEL_KINDS = (
    CHANNEL_KIND_NOTES,
    CHANNEL_KIND_POSTS,
    CHANNEL_KIND_SCHEDULE,
    CHANNEL_KIND_RESOURCES,
)

WRITE_POLICY_EVERYONE = "everyone"
WRITE_POLICY_ADMIN_ONLY = "admin_only"
VALID_WRITE_POLICIES = (WRITE_POLICY_EVERYONE, WRITE_POLICY_ADMIN_ONLY)

DEFAULT_GROUP_PRESET = "student"
GROUP_PRESETS: Dict[str, Dict[str, Any]] = {
    "student": {
        "label": "Studio / Università",
        "subtitle": "Materie, appunti condivisi, bacheca avvisi, orari lezioni ed esami",
        "category_label": "Materia / Corso",
        "general_category_name": "GENERALE",
        "general_channels": [
            ("annunci", CHANNEL_KIND_POSTS, WRITE_POLICY_ADMIN_ONLY),
            ("bacheca", CHANNEL_KIND_POSTS, WRITE_POLICY_EVERYONE),
            ("orari-esami", CHANNEL_KIND_SCHEDULE, WRITE_POLICY_EVERYONE),
            ("fonti-utili", CHANNEL_KIND_RESOURCES, WRITE_POLICY_EVERYONE),
        ],
        "subject_starter_channels": [
            ("appunti", CHANNEL_KIND_NOTES, WRITE_POLICY_EVERYONE),
            ("domande", CHANNEL_KIND_POSTS, WRITE_POLICY_EVERYONE),
            ("materiali", CHANNEL_KIND_RESOURCES, WRITE_POLICY_EVERYONE),
        ],
    },
    "work": {
        "label": "Lavoro / Team",
        "subtitle": "Progetti, documentazione, aggiornamenti, riunioni e risorse",
        "category_label": "Progetto / Area",
        "general_category_name": "TEAM",
        "general_channels": [
            ("aggiornamenti", CHANNEL_KIND_POSTS, WRITE_POLICY_ADMIN_ONLY),
            ("bacheca-team", CHANNEL_KIND_POSTS, WRITE_POLICY_EVERYONE),
            ("riunioni-scadenze", CHANNEL_KIND_SCHEDULE, WRITE_POLICY_EVERYONE),
            ("link-risorse", CHANNEL_KIND_RESOURCES, WRITE_POLICY_EVERYONE),
            ("documenti", CHANNEL_KIND_NOTES, WRITE_POLICY_EVERYONE),
        ],
        "subject_starter_channels": [
            ("documenti", CHANNEL_KIND_NOTES, WRITE_POLICY_EVERYONE),
            ("aggiornamenti", CHANNEL_KIND_POSTS, WRITE_POLICY_EVERYONE),
            ("risorse", CHANNEL_KIND_RESOURCES, WRITE_POLICY_EVERYONE),
        ],
    },
    "free": {
        "label": "Libero / Personalizzato",
        "subtitle": "Spazio flessibile per progetti personali, associazioni, viaggi o gruppi misti",
        "category_label": "Sezione",
        "general_category_name": "GENERALE",
        "general_channels": [
            ("bacheca", CHANNEL_KIND_POSTS, WRITE_POLICY_EVERYONE),
            ("calendario", CHANNEL_KIND_SCHEDULE, WRITE_POLICY_EVERYONE),
            ("fonti", CHANNEL_KIND_RESOURCES, WRITE_POLICY_EVERYONE),
            ("note", CHANNEL_KIND_NOTES, WRITE_POLICY_EVERYONE),
        ],
        "subject_starter_channels": [
            ("note", CHANNEL_KIND_NOTES, WRITE_POLICY_EVERYONE),
            ("bacheca", CHANNEL_KIND_POSTS, WRITE_POLICY_EVERYONE),
            ("fonti", CHANNEL_KIND_RESOURCES, WRITE_POLICY_EVERYONE),
        ],
    },
}

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug_id(name: str, fallback: str = "item") -> str:
    """Restituisce uno slug ASCII minuscolo sicuro per ID e nomi cartella."""
    cleaned = (name or "").strip().lower()
    for src, dst in (("à", "a"), ("è", "e"), ("é", "e"), ("ì", "i"), ("ò", "o"), ("ù", "u")):
        cleaned = cleaned.replace(src, dst)
    slug = _SLUG_RE.sub("-", cleaned).strip("-")
    return slug or fallback


def _unique_slug(base: str, used: set[str], fallback: str = "item") -> str:
    root = _slug_id(base, fallback=fallback)
    cand = root
    idx = 2
    while cand in used:
        cand = f"{root}-{idx}"
        idx += 1
    used.add(cand)
    return cand


def build_preset_structure(
    preset: str = DEFAULT_GROUP_PRESET,
    subjects: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    """Costruisce categorie, canali tipizzati e cartelle materie iniziali da un preset."""
    p_key = preset if preset in GROUP_PRESETS else DEFAULT_GROUP_PRESET
    cfg = GROUP_PRESETS[p_key]
    now_iso = _utc_iso()

    raw_subjs: List[str] = []
    seen_s: set[str] = set()
    for s in (subjects or []):
        cs = (s or "").strip()
        if cs and cs.lower() not in seen_s:
            seen_s.add(cs.lower())
            raw_subjs.append(cs)

    non_general = [s for s in raw_subjs if s.lower() != "generale"]
    categories: List[Dict[str, Any]] = []
    channels: List[Dict[str, Any]] = []
    used_cat_ids: set[str] = {"general"}
    used_ch_ids: set[str] = set()
    resolved_subjects: List[str] = []
    seen_resolved: set[str] = set()

    def _add_subj(subj_label: str) -> str:
        s_dir = sanitize_filename(subj_label or "Generale") or "Generale"
        if s_dir.lower() not in seen_resolved:
            seen_resolved.add(s_dir.lower())
            resolved_subjects.append(s_dir)
        return s_dir

    general_name = cfg["general_category_name"]
    categories.append({
        "id": "general",
        "name": general_name,
        "is_general": True,
        "order": 0,
    })

    has_general_notes = False
    for ch_name, ch_kind, ch_policy in cfg["general_channels"]:
        ch_id = _unique_slug(f"gen-{ch_name}", used_ch_ids, fallback="ch")
        subj_name = ""
        if ch_kind == CHANNEL_KIND_NOTES:
            has_general_notes = True
            default_note_dir = "Documenti" if p_key == "work" else "Generale"
            subj_name = _add_subj(default_note_dir)
        channels.append({
            "id": ch_id,
            "category_id": "general",
            "name": ch_name,
            "kind": ch_kind,
            "write_policy": ch_policy,
            "subject_name": subj_name,
            "created_at_utc": now_iso,
            "updated_at_utc": "",
        })

    if p_key == "student" and (not non_general or "generale" in seen_s):
        if not has_general_notes:
            ch_id = _unique_slug("gen-appunti-generali", used_ch_ids, fallback="appunti")
            channels.append({
                "id": ch_id,
                "category_id": "general",
                "name": "appunti-generali",
                "kind": CHANNEL_KIND_NOTES,
                "write_policy": WRITE_POLICY_EVERYONE,
                "subject_name": _add_subj("Generale"),
                "created_at_utc": now_iso,
                "updated_at_utc": "",
            })

    for idx, subj in enumerate(non_general, start=1):
        cat_id = _unique_slug(subj, used_cat_ids, fallback=f"cat-{idx}")
        categories.append({
            "id": cat_id,
            "name": subj,
            "is_general": False,
            "order": idx,
        })
        s_dir = _add_subj(subj)
        for ch_name, ch_kind, ch_policy in cfg["subject_starter_channels"]:
            ch_id = _unique_slug(f"{cat_id}-{ch_name}", used_ch_ids, fallback="ch")
            channels.append({
                "id": ch_id,
                "category_id": cat_id,
                "name": ch_name,
                "kind": ch_kind,
                "write_policy": ch_policy,
                "subject_name": s_dir if ch_kind == CHANNEL_KIND_NOTES else "",
                "created_at_utc": now_iso,
                "updated_at_utc": "",
            })

    if not resolved_subjects:
        resolved_subjects.append("Generale")
    return categories, channels, resolved_subjects


def normalize_hex_color(color: Optional[str], default: str = DEFAULT_GROUP_COLOR) -> str:
    """Valida e normalizza un colore esadecimale #RRGGBB."""
    c = (color or "").strip()
    if _HEX_COLOR_RE.match(c):
        return c.upper()
    d = (default or DEFAULT_GROUP_COLOR).strip()
    return d.upper() if _HEX_COLOR_RE.match(d) else DEFAULT_GROUP_COLOR


def normalize_role(role: Optional[str]) -> str:
    """Normalizza i ruoli legacy ('owner'/'member') nei ruoli v3 ('admin'/'user')."""
    r = (role or "").strip().lower()
    if r in ("admin", "owner", "amministratore"):
        return "admin"
    return "user"


def normalize_group_manifest(
    raw: Optional[Dict[str, Any]],
    group_name: str = "Gruppo",
    fallback_color: str = DEFAULT_GROUP_COLOR,
) -> Dict[str, Any]:
    """Normalizza un group_manifest.json (v1/v2/v3) allo schema v3 preservando campi extra."""
    data: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    clean_name = (data.get("group_name") or group_name or "Gruppo").strip() or "Gruppo"
    clean_color = normalize_hex_color(data.get("color"), fallback_color)

    created_by = str(data.get("created_by") or "").strip()
    created_by_email = str(data.get("created_by_email") or "").strip()

    normalized_members: List[Dict[str, str]] = []
    seen_emails: Dict[str, int] = {}
    seen_names: Dict[str, int] = {}

    def _add_or_merge_member(name: str, email: str, role: str, joined_at: str = ""):
        n_clean = (name or "").strip()
        e_clean = (email or "").strip()
        if not n_clean and not e_clean:
            return
        r_norm = normalize_role(role)
        e_key = e_clean.lower()
        n_key = n_clean.lower()

        idx: Optional[int] = None
        if e_key and e_key in seen_emails:
            idx = seen_emails[e_key]
        elif n_key and n_key in seen_names:
            idx = seen_names[n_key]

        if idx is not None:
            existing = normalized_members[idx]
            if not existing["name"] and n_clean:
                existing["name"] = n_clean
            if not existing["email"] and e_clean:
                existing["email"] = e_clean
            if r_norm == "admin":
                existing["role"] = "admin"
            if not existing["joined_at_utc"] and joined_at:
                existing["joined_at_utc"] = joined_at
            if existing["email"]:
                seen_emails[existing["email"].lower()] = idx
            if existing["name"]:
                seen_names[existing["name"].lower()] = idx
            return

        new_idx = len(normalized_members)
        entry = {
            "name": n_clean or e_clean,
            "email": e_clean,
            "role": r_norm,
            "joined_at_utc": (joined_at or "").strip(),
        }
        normalized_members.append(entry)
        if e_key:
            seen_emails[e_key] = new_idx
        if n_key:
            seen_names[n_key] = new_idx

    raw_members = data.get("members") or []
    if isinstance(raw_members, list):
        for item in raw_members:
            if isinstance(item, dict):
                _add_or_merge_member(
                    str(item.get("name") or ""),
                    str(item.get("email") or ""),
                    str(item.get("role") or "user"),
                    str(item.get("joined_at_utc") or ""),
                )
            elif isinstance(item, str) and item.strip():
                is_creator = bool(created_by and item.strip().lower() == created_by.lower())
                _add_or_merge_member(item.strip(), "", "admin" if is_creator else "user", "")

    if created_by or created_by_email:
        _add_or_merge_member(created_by or created_by_email, created_by_email, "admin", str(data.get("updated_at_utc") or ""))

    raw_perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
    perms = dict(DEFAULT_GROUP_PERMISSIONS)
    for k, default_v in DEFAULT_GROUP_PERMISSIONS.items():
        if k in raw_perms:
            perms[k] = bool(raw_perms[k])
        else:
            perms[k] = bool(default_v)

    subjs = data.get("subjects")
    if not isinstance(subjs, list) or not subjs:
        subjs = ["Generale"]
    clean_subjs: List[str] = []
    seen_subj_low: set[str] = set()
    for s in subjs:
        cs = str(s or "").strip()
        if cs and cs.lower() not in seen_subj_low:
            seen_subj_low.add(cs.lower())
            clean_subjs.append(cs)
    if not clean_subjs:
        clean_subjs = ["Generale"]
    notes_meta = data.get("notes_meta") if isinstance(data.get("notes_meta"), dict) else {}

    preset_raw = str(data.get("preset") or DEFAULT_GROUP_PRESET).strip().lower()
    preset = preset_raw if preset_raw in GROUP_PRESETS else DEFAULT_GROUP_PRESET
    preset_cfg = GROUP_PRESETS[preset]

    raw_cats = data.get("categories")
    raw_chs = data.get("channels")
    norm_cats: List[Dict[str, Any]] = []
    norm_chs: List[Dict[str, Any]] = []
    used_cat_ids: set[str] = set()
    used_ch_ids: set[str] = set()
    cat_id_map: Dict[str, str] = {}

    if isinstance(raw_cats, list) and raw_cats:
        for idx, c in enumerate(raw_cats):
            if not isinstance(c, dict):
                continue
            cname = str(c.get("name") or "").strip() or f"Sezione {idx + 1}"
            raw_cid = str(c.get("id") or "").strip()
            cid = raw_cid if (raw_cid and raw_cid not in used_cat_ids) else _unique_slug(raw_cid or cname, used_cat_ids, fallback=f"cat-{idx + 1}")
            used_cat_ids.add(cid)
            if raw_cid:
                cat_id_map[raw_cid] = cid
            norm_cats.append({
                "id": cid,
                "name": cname,
                "is_general": bool(c.get("is_general", False)),
                "order": int(c.get("order", idx)) if str(c.get("order", "")).lstrip("-").isdigit() else idx,
            })

    if not norm_cats:
        # Migrazione automatica da v1/v2/v3 -> v4
        used_cat_ids.add("general")
        norm_cats.append({
            "id": "general",
            "name": preset_cfg["general_category_name"],
            "is_general": True,
            "order": 0,
        })
        for cname, ckind, cpol in (
            ("bacheca", CHANNEL_KIND_POSTS, WRITE_POLICY_EVERYONE),
            ("orari-scadenze", CHANNEL_KIND_SCHEDULE, WRITE_POLICY_EVERYONE),
            ("fonti", CHANNEL_KIND_RESOURCES, WRITE_POLICY_EVERYONE),
        ):
            chid = _unique_slug(f"gen-{cname}", used_ch_ids, fallback="ch")
            norm_chs.append({
                "id": chid,
                "category_id": "general",
                "name": cname,
                "kind": ckind,
                "write_policy": cpol,
                "subject_name": "",
                "created_at_utc": str(data.get("updated_at_utc") or ""),
                "updated_at_utc": "",
            })
        has_non_gen = any(s.lower() != "generale" for s in clean_subjs)
        if any(s.lower() == "generale" for s in clean_subjs) or not has_non_gen:
            chid = _unique_slug("gen-appunti-generali", used_ch_ids, fallback="appunti")
            norm_chs.append({
                "id": chid,
                "category_id": "general",
                "name": "appunti-generali",
                "kind": CHANNEL_KIND_NOTES,
                "write_policy": WRITE_POLICY_EVERYONE,
                "subject_name": "Generale",
                "created_at_utc": str(data.get("updated_at_utc") or ""),
                "updated_at_utc": "",
            })
        order_idx = 1
        for s in clean_subjs:
            if s.lower() == "generale":
                continue
            cat_id = _unique_slug(s, used_cat_ids, fallback=f"cat-{order_idx}")
            norm_cats.append({
                "id": cat_id,
                "name": s,
                "is_general": False,
                "order": order_idx,
            })
            order_idx += 1
            chid = _unique_slug(f"{cat_id}-appunti", used_ch_ids, fallback="appunti")
            norm_chs.append({
                "id": chid,
                "category_id": cat_id,
                "name": "appunti",
                "kind": CHANNEL_KIND_NOTES,
                "write_policy": WRITE_POLICY_EVERYONE,
                "subject_name": s,
                "created_at_utc": str(data.get("updated_at_utc") or ""),
                "updated_at_utc": "",
            })
    else:
        if not any(c.get("is_general") for c in norm_cats):
            norm_cats[0]["is_general"] = True
        general_cid = next((c["id"] for c in norm_cats if c.get("is_general")), norm_cats[0]["id"])
        valid_cids = {c["id"] for c in norm_cats}

        if isinstance(raw_chs, list):
            for idx, ch in enumerate(raw_chs):
                if not isinstance(ch, dict):
                    continue
                ch_name = str(ch.get("name") or "").strip() or f"canale-{idx + 1}"
                raw_chid = str(ch.get("id") or "").strip()
                chid = raw_chid if (raw_chid and raw_chid not in used_ch_ids) else _unique_slug(raw_chid or ch_name, used_ch_ids, fallback=f"ch-{idx + 1}")
                used_ch_ids.add(chid)
                cat_ref = cat_id_map.get(str(ch.get("category_id") or "").strip(), str(ch.get("category_id") or "").strip())
                if cat_ref not in valid_cids:
                    cat_ref = general_cid
                kind = str(ch.get("kind") or CHANNEL_KIND_POSTS).strip().lower()
                if kind not in VALID_CHANNEL_KINDS:
                    kind = CHANNEL_KIND_POSTS
                pol = str(ch.get("write_policy") or WRITE_POLICY_EVERYONE).strip().lower()
                if pol not in VALID_WRITE_POLICIES:
                    pol = WRITE_POLICY_EVERYONE
                subj_name = str(ch.get("subject_name") or "").strip()
                if kind == CHANNEL_KIND_NOTES and not subj_name:
                    subj_name = sanitize_filename(ch_name) or "Generale"
                norm_chs.append({
                    "id": chid,
                    "category_id": cat_ref,
                    "name": ch_name,
                    "kind": kind,
                    "write_policy": pol,
                    "subject_name": subj_name if kind == CHANNEL_KIND_NOTES else "",
                    "created_at_utc": str(ch.get("created_at_utc") or ""),
                    "updated_at_utc": str(ch.get("updated_at_utc") or ""),
                })

    # Assicura che ogni cartella materia abbia almeno un canale 'notes' e sincronizza `subjects`
    general_cid = next((c["id"] for c in norm_cats if c.get("is_general")), norm_cats[0]["id"])
    cat_by_name = {c["name"].lower(): c["id"] for c in norm_cats}
    notes_subjects_low = {
        (ch.get("subject_name") or "").strip().lower()
        for ch in norm_chs
        if ch.get("kind") == CHANNEL_KIND_NOTES and (ch.get("subject_name") or "").strip()
    }
    next_order = max((int(c.get("order", 0)) for c in norm_cats), default=0) + 1
    for s in clean_subjs:
        if s.lower() not in notes_subjects_low:
            if s.lower() == "generale":
                target_cid = general_cid
                ch_label = "appunti-generali"
            elif s.lower() in cat_by_name:
                target_cid = cat_by_name[s.lower()]
                ch_label = "appunti"
            else:
                target_cid = _unique_slug(s, used_cat_ids, fallback=f"cat-{next_order}")
                norm_cats.append({
                    "id": target_cid,
                    "name": s,
                    "is_general": False,
                    "order": next_order,
                })
                cat_by_name[s.lower()] = target_cid
                next_order += 1
                ch_label = "appunti"
            chid = _unique_slug(f"{target_cid}-{ch_label}", used_ch_ids, fallback="appunti")
            norm_chs.append({
                "id": chid,
                "category_id": target_cid,
                "name": ch_label,
                "kind": CHANNEL_KIND_NOTES,
                "write_policy": WRITE_POLICY_EVERYONE,
                "subject_name": s,
                "created_at_utc": str(data.get("updated_at_utc") or ""),
                "updated_at_utc": "",
            })
            notes_subjects_low.add(s.lower())

    final_subj_map: Dict[str, str] = {}
    for s in clean_subjs:
        final_subj_map.setdefault(s.lower(), s)
    for ch in norm_chs:
        if ch.get("kind") == CHANNEL_KIND_NOTES and (ch.get("subject_name") or "").strip():
            sn = ch["subject_name"].strip()
            final_subj_map.setdefault(sn.lower(), sn)
    final_subjects = sorted(final_subj_map.values()) or ["Generale"]
    norm_cats.sort(key=lambda c: (0 if c.get("is_general") else 1, int(c.get("order", 0)), c["name"].lower()))

    data["schema_version"] = 4
    data["preset"] = preset
    data["group_name"] = clean_name
    data["color"] = clean_color
    data["created_by"] = created_by
    data["created_by_email"] = created_by_email
    data["subjects"] = final_subjects
    data["categories"] = norm_cats
    data["channels"] = norm_chs
    data["members"] = normalized_members
    data["permissions"] = perms
    data["notes_meta"] = notes_meta
    data["updated_at_utc"] = str(data.get("updated_at_utc") or "")
    return data

_USER_CREDS_PATH = str(get_user_data_path("credentials.json"))
_BUNDLED_CREDS_PATH = str(get_resource_path("credentials.json"))
DEFAULT_CREDENTIALS_PATH = _USER_CREDS_PATH if os.path.exists(_USER_CREDS_PATH) else _BUNDLED_CREDS_PATH
DEFAULT_DRIVE_TOKEN_PATH = str(get_user_data_path("token_drive.json"))

_DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso(dt: Optional[datetime] = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc_iso(ts_str: str) -> Optional[datetime]:
    s = (ts_str or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def extract_drive_folder_id(folder_id_or_url: str) -> str:
    """Estrae l'ID cartella da un URL Google Drive oppure restituisce l'ID grezzo."""
    raw = (folder_id_or_url or "").strip()
    if not raw:
        return ""
    m = re.search(r"/folders/([a-zA-Z0-9_-]+)", raw)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", raw)
    if m2:
        return m2.group(1)
    return raw


def _escape_drive_q(val: str) -> str:
    return (val or "").replace("\\", "\\\\").replace("'", "\\'")


_AUTHOR_META_KEYS = (
    "created_by_name",
    "created_by_email",
    "created_by_avatar",
    "last_edited_by_name",
    "last_edited_by_email",
    "last_edited_at_utc",
)


def parse_md_frontmatter(raw_text: str) -> Tuple[Dict[str, str], str]:
    """Estrae eventuale frontmatter YAML (--- ... ---) da un file .md e restituisce (meta, body)."""
    text = raw_text or ""
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return ({}, text)
    lines = text.splitlines()
    end_idx = -1
    for i in range(1, min(len(lines), 40)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx == -1:
        return ({}, text)
    meta: Dict[str, str] = {}
    for line in lines[1:end_idx]:
        if ":" in line:
            k, v = line.split(":", 1)
            key = k.strip()
            val = v.strip().strip('"').strip("'")
            if key:
                meta[key] = val
    body = "\n".join(lines[end_idx + 1 :]).lstrip("\r\n")
    return (meta, body)


def build_md_with_frontmatter(body: str, meta: Dict[str, str]) -> str:
    """Compone un file .md con frontmatter YAML contenente i metadati autore/provenienza."""
    clean_meta = {k: str(meta.get(k) or "").replace("\n", " ").strip() for k in _AUTHOR_META_KEYS}
    for extra_k in ("archived_by_name", "archived_by_email", "archived_at_utc"):
        if meta.get(extra_k):
            clean_meta[extra_k] = str(meta[extra_k]).replace("\n", " ").strip()
    fm_lines = ["---"]
    for k, v in clean_meta.items():
        if v:
            fm_lines.append(f"{k}: {v}")
    fm_lines.append("---")
    fm_lines.append("")
    return "\n".join(fm_lines) + (body or "").lstrip("\r\n")


class FlowGroupsManager:
    """Gestore unificato FlowGroups (Google Drive API `drive.file` + Cartella Locale)."""

    def __init__(
        self,
        credentials_path: Optional[str] = None,
        token_path: Optional[str] = None,
    ):
        self.credentials_path = credentials_path or DEFAULT_CREDENTIALS_PATH
        self.token_path = token_path or DEFAULT_DRIVE_TOKEN_PATH
        self._service = None

    def _resolve_paths(self):
        if not os.path.exists(self.credentials_path):
            candidates = [
                str(get_user_data_path("credentials.json")),
                str(get_resource_path("credentials.json")),
            ]
            if not is_frozen():
                candidates.append(os.path.join(os.getcwd(), "credentials.json"))
            for cand in candidates:
                if os.path.exists(cand):
                    self.credentials_path = cand
                    break

    def has_token(self) -> bool:
        return os.path.exists(self.token_path)

    def has_credentials_file(self) -> bool:
        self._resolve_paths()
        return os.path.exists(self.credentials_path)

    def fetch_and_save_userinfo(self, creds) -> Dict[str, str]:
        """Recupera sub, name, email e picture da Google UserInfo e li salva localmente."""
        if not creds or not getattr(creds, "token", None):
            return db.get_google_account()
        try:
            req = urllib.request.Request(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {creds.token}"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            user_id = str(data.get("sub") or "").strip()
            display_name = str(data.get("name") or data.get("given_name") or "").strip()
            email = str(data.get("email") or "").strip()
            avatar_url = str(data.get("picture") or "").strip()
            if user_id or email or display_name:
                db.set_google_account(user_id, display_name, email, avatar_url)
            return db.get_google_account()
        except Exception as e:
            print(f"[GoogleAuth] Avviso recupero userinfo: {e}")
            return db.get_google_account()

    def get_drive_service(self, interactive: bool = False):
        """Restituisce il client Google Drive API v3 autenticato con scope unificato (openid, profile, email, drive.file)."""
        if not GOOGLE_DRIVE_AVAILABLE:
            raise RuntimeError("Librerie Google API non installate.")
        self._resolve_paths()

        creds = None
        if os.path.exists(self.token_path):
            try:
                creds = Credentials.from_authorized_user_file(self.token_path)
            except Exception:
                creds = None

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                with open(self.token_path, "w", encoding="utf-8") as f:
                    f.write(creds.to_json())
            except Exception:
                creds = None

        # Se mancano gli scope identità e l'utente ha chiesto login interattivo, riesegui il consenso
        if creds and creds.valid and interactive:
            existing_scopes = set(getattr(creds, "scopes", None) or [])
            if existing_scopes and not {"https://www.googleapis.com/auth/userinfo.email", "https://www.googleapis.com/auth/userinfo.profile"}.issubset(existing_scopes):
                if not db.get_google_account().get("email"):
                    creds = None

        if not creds or not creds.valid:
            if not interactive:
                return None
            if not os.path.exists(self.credentials_path):
                raise FileNotFoundError(
                    "File credentials.json non trovato per l'autenticazione Google Drive."
                )
            flow = InstalledAppFlow.from_client_secrets_file(self.credentials_path, GOOGLE_ACCOUNT_SCOPES)
            creds = flow.run_local_server(port=0)
            os.makedirs(os.path.dirname(self.token_path), exist_ok=True)
            with open(self.token_path, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
            self.fetch_and_save_userinfo(creds)
        else:
            acc = db.get_google_account()
            if not acc.get("email") and getattr(creds, "token", None):
                self.fetch_and_save_userinfo(creds)

        self._service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def disconnect_drive(self):
        self._service = None
        if os.path.exists(self.token_path):
            try:
                os.remove(self.token_path)
            except Exception:
                pass
        db.clear_google_account()

    # ------------------------------------------------------------------
    # DRIVE API HELPERS (ANTI-DUPLICATI)
    # ------------------------------------------------------------------
    def _find_drive_item(
        self,
        service,
        name: str,
        parent_id: Optional[str] = None,
        mime_type: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        parts = [f"name = '{_escape_drive_q(name)}'", "trashed = false"]
        if parent_id:
            parts.append(f"'{_escape_drive_q(parent_id)}' in parents")
        if mime_type:
            parts.append(f"mimeType = '{_escape_drive_q(mime_type)}'")
        q = " and ".join(parts)
        resp = (
            service.files()
            .list(
                q=q,
                spaces="drive",
                fields="files(id, name, mimeType, modifiedTime)",
                pageSize=5,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        files = resp.get("files") or []
        return files[0] if files else None

    def _ensure_drive_folder(self, service, name: str, parent_id: Optional[str] = None) -> str:
        existing = self._find_drive_item(service, name, parent_id=parent_id, mime_type=_DRIVE_FOLDER_MIME)
        if existing:
            return existing["id"]
        meta: Dict[str, Any] = {"name": name, "mimeType": _DRIVE_FOLDER_MIME}
        if parent_id:
            meta["parents"] = [parent_id]
        created = (
            service.files()
            .create(body=meta, fields="id", supportsAllDrives=True)
            .execute()
        )
        return created["id"]

    def _upsert_drive_text(
        self,
        service,
        name: str,
        parent_id: str,
        text_content: str,
        mime_type: str = "text/markdown",
    ) -> str:
        data = (text_content or "").encode("utf-8")
        media = MediaIoBaseUpload(io.BytesIO(data), mimetype=mime_type, resumable=False)
        existing = self._find_drive_item(service, name, parent_id=parent_id)
        if existing:
            updated = (
                service.files()
                .update(
                    fileId=existing["id"],
                    media_body=media,
                    fields="id",
                    supportsAllDrives=True,
                )
                .execute()
            )
            return updated["id"]
        meta = {"name": name, "parents": [parent_id]}
        created = (
            service.files()
            .create(body=meta, media_body=media, fields="id", supportsAllDrives=True)
            .execute()
        )
        return created["id"]

    def _download_drive_text(self, service, file_id: str) -> str:
        req = service.files().get_media(fileId=file_id, supportsAllDrives=True)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue().decode("utf-8", errors="replace")

    def _delete_drive_item(self, service, file_id: str):
        try:
            service.files().delete(fileId=file_id, supportsAllDrives=True).execute()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # CREAZIONE & UNIONE GRUPPI
    # ------------------------------------------------------------------
    @staticmethod
    def _current_author_identity(fallback_author: str = "Studente") -> Dict[str, str]:
        acc = db.get_google_account()
        name = acc.get("display_name") or (fallback_author or "").strip() or "Studente"
        return {
            "name": name,
            "email": acc.get("email") or "",
            "avatar": acc.get("avatar_url") or "",
        }

    def create_group(
        self,
        group_name: str,
        subjects: Optional[List[str]] = None,
        author: str = "Studente",
        local_fallback_path: str = "",
        share_link: bool = True,
        color: str = DEFAULT_GROUP_COLOR,
        preset: str = DEFAULT_GROUP_PRESET,
    ) -> Dict[str, Any]:
        clean_name = (group_name or "FlowGroup").strip()
        clean_color = normalize_hex_color(color, DEFAULT_GROUP_COLOR)
        clean_preset = preset if preset in GROUP_PRESETS else DEFAULT_GROUP_PRESET
        categories, channels, subj_list = build_preset_structure(clean_preset, subjects)
        ident = self._current_author_identity(author)
        now_iso = _utc_iso()
        manifest = normalize_group_manifest(
            {
                "schema_version": 4,
                "preset": clean_preset,
                "group_name": clean_name,
                "color": clean_color,
                "created_by": ident["name"],
                "created_by_email": ident["email"],
                "subjects": subj_list,
                "categories": categories,
                "channels": channels,
                "members": [
                    {
                        "name": ident["name"],
                        "email": ident["email"],
                        "role": "admin",
                        "joined_at_utc": now_iso,
                    }
                ],
                "permissions": dict(DEFAULT_GROUP_PERMISSIONS),
                "notes_meta": {},
                "updated_at_utc": now_iso,
            },
            group_name=clean_name,
            fallback_color=clean_color,
        )

        drive_folder_id = ""
        web_link = ""
        lpath = (local_fallback_path or "").strip()

        if lpath:
            os.makedirs(lpath, exist_ok=True)
            os.makedirs(os.path.join(lpath, ".history"), exist_ok=True)
            os.makedirs(os.path.join(lpath, ".channels"), exist_ok=True)
            for subj in manifest["subjects"]:
                os.makedirs(os.path.join(lpath, sanitize_filename(subj)), exist_ok=True)
            manifest_path = os.path.join(lpath, "group_manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=2)
        else:
            service = self.get_drive_service(interactive=True)
            if not service:
                raise RuntimeError("Google Drive non autenticato.")
            drive_folder_id = self._ensure_drive_folder(service, f"FlowGroup - {clean_name}")
            self._ensure_drive_folder(service, ".history", parent_id=drive_folder_id)
            self._ensure_drive_folder(service, ".channels", parent_id=drive_folder_id)
            for subj in manifest["subjects"]:
                self._ensure_drive_folder(service, sanitize_filename(subj), parent_id=drive_folder_id)
            self._upsert_drive_text(
                service,
                "group_manifest.json",
                drive_folder_id,
                json.dumps(manifest, ensure_ascii=False, indent=2),
                mime_type="application/json",
            )
            if share_link:
                try:
                    service.permissions().create(
                        fileId=drive_folder_id,
                        body={"type": "anyone", "role": "writer"},
                        fields="id",
                        supportsAllDrives=True,
                    ).execute()
                except Exception:
                    pass
            web_link = f"https://drive.google.com/drive/folders/{drive_folder_id}"

        gid = db.add_flow_group(
            group_name=clean_name,
            drive_folder_id=drive_folder_id,
            local_fallback_path=lpath,
            role="admin",
            color=clean_color,
        )
        return {
            "id": gid,
            "group_name": clean_name,
            "drive_folder_id": drive_folder_id,
            "local_fallback_path": lpath,
            "share_link": web_link,
            "color": clean_color,
            "role": "admin",
            "preset": clean_preset,
        }

    def join_group(
        self,
        folder_id_or_url: str = "",
        group_name: str = "",
        local_fallback_path: str = "",
        author: str = "Studente",
    ) -> Dict[str, Any]:
        lpath = (local_fallback_path or "").strip()
        fid = extract_drive_folder_id(folder_id_or_url)
        resolved_name = (group_name or "").strip()
        resolved_color = DEFAULT_GROUP_COLOR
        resolved_role = "user"
        ident = self._current_author_identity(author)
        loaded_manifest: Optional[Dict[str, Any]] = None

        if lpath:
            if not os.path.isdir(lpath):
                raise FileNotFoundError(f"Cartella locale non trovata: {lpath}")
            manifest_path = os.path.join(lpath, "group_manifest.json")
            if os.path.exists(manifest_path):
                try:
                    with open(manifest_path, "r", encoding="utf-8") as f:
                        m = json.load(f)
                    loaded_manifest = normalize_group_manifest(m, group_name=resolved_name or os.path.basename(lpath))
                    resolved_name = resolved_name or loaded_manifest.get("group_name") or os.path.basename(lpath)
                    resolved_color = loaded_manifest["color"]
                    resolved_role = self.get_member_role(
                        loaded_manifest,
                        email=ident["email"],
                        name=ident["name"],
                        local_fallback_role="user",
                    )
                    self._ensure_member_in_manifest(loaded_manifest, ident, default_role=resolved_role)
                    loaded_manifest["updated_at_utc"] = _utc_iso()
                    with open(manifest_path, "w", encoding="utf-8") as wf:
                        json.dump(loaded_manifest, wf, ensure_ascii=False, indent=2)
                except Exception:
                    pass
            resolved_name = resolved_name or os.path.basename(lpath) or "Gruppo Locale"
        elif fid:
            service = self.get_drive_service(interactive=True)
            if service:
                try:
                    meta = (
                        service.files()
                        .get(fileId=fid, fields="id,name", supportsAllDrives=True)
                        .execute()
                    )
                    if not resolved_name:
                        resolved_name = meta.get("name", "").replace("FlowGroup - ", "").strip()
                    m_item = self._find_drive_item(service, "group_manifest.json", parent_id=fid)
                    if m_item:
                        m_data = json.loads(self._download_drive_text(service, m_item["id"]))
                        loaded_manifest = normalize_group_manifest(m_data, group_name=resolved_name or "Gruppo")
                        resolved_name = resolved_name or loaded_manifest.get("group_name") or resolved_name
                        resolved_color = loaded_manifest["color"]
                        resolved_role = self.get_member_role(
                            loaded_manifest,
                            email=ident["email"],
                            name=ident["name"],
                            local_fallback_role="user",
                        )
                except Exception:
                    pass
            resolved_name = resolved_name or f"Gruppo {fid[:8]}"
        else:
            raise ValueError("Inserisci un link/ID cartella Google Drive o una cartella locale.")

        gid = db.add_flow_group(
            group_name=resolved_name,
            drive_folder_id=fid,
            local_fallback_path=lpath,
            role=resolved_role,
            color=resolved_color,
        )
        return {
            "id": gid,
            "group_name": resolved_name,
            "drive_folder_id": fid,
            "local_fallback_path": lpath,
            "color": resolved_color,
            "role": resolved_role,
        }

    # ------------------------------------------------------------------
    # LOCK DISTRIBUITO UTC (TTL 30 MIN)
    # ------------------------------------------------------------------
    @staticmethod
    def _is_lock_valid(lock_data: Dict[str, Any]) -> bool:
        if not lock_data:
            return False
        dt = _parse_utc_iso(lock_data.get("locked_at_utc", ""))
        if not dt:
            return False
        age = (_utc_now() - dt).total_seconds()
        return 0 <= age < LOCK_TTL_SECONDS

    @classmethod
    def _is_lock_active(cls, lock_data: Dict[str, Any], current_author: str, current_email: str = "") -> bool:
        if not cls._is_lock_valid(lock_data):
            return False
        lock_email = (lock_data.get("author_email") or "").strip().lower()
        cur_email = (current_email or "").strip().lower()
        if lock_email and cur_email and lock_email == cur_email:
            return False
        lock_author = (lock_data.get("author_name") or lock_data.get("author") or "").strip()
        if lock_author and lock_author == (current_author or "").strip():
            return False
        return True

    def acquire_lock(
        self,
        group_rec: Dict[str, Any],
        subject: str,
        filename: str,
        author: str,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        subj_dir = sanitize_filename(subject or "Generale")
        safe_fn = filename if filename.endswith(".md") else f"{filename}.md"
        lock_name = f"{safe_fn}.lock"
        ident = self._current_author_identity(author)
        payload = {
            "author": ident["name"],
            "author_name": ident["name"],
            "author_email": ident["email"],
            "locked_at_utc": _utc_iso(),
            "ttl_seconds": LOCK_TTL_SECONDS,
            "file": f"{subj_dir}/{safe_fn}",
        }

        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            target_dir = os.path.join(lpath, subj_dir)
            os.makedirs(target_dir, exist_ok=True)
            lock_path = os.path.join(target_dir, lock_name)
            if os.path.exists(lock_path):
                try:
                    with open(lock_path, "r", encoding="utf-8") as f:
                        existing = json.load(f)
                    if self._is_lock_active(existing, ident["name"], ident["email"]):
                        return (False, f"File bloccato da {existing.get('author_name') or existing.get('author')} (UTC {existing.get('locked_at_utc')}).", existing)
                except Exception:
                    pass
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return (True, "Lock acquisito", payload)

        fid = (group_rec.get("drive_folder_id") or "").strip()
        service = self.get_drive_service(interactive=False)
        if not service or not fid:
            return (False, "Google Drive non connesso.", None)

        subj_id = self._ensure_drive_folder(service, subj_dir, parent_id=fid)
        existing_item = self._find_drive_item(service, lock_name, parent_id=subj_id)
        if existing_item:
            try:
                existing = json.loads(self._download_drive_text(service, existing_item["id"]))
                if self._is_lock_active(existing, ident["name"], ident["email"]):
                    return (False, f"File bloccato da {existing.get('author_name') or existing.get('author')} (UTC {existing.get('locked_at_utc')}).", existing)
            except Exception:
                pass
        self._upsert_drive_text(
            service,
            lock_name,
            subj_id,
            json.dumps(payload, ensure_ascii=False, indent=2),
            mime_type="application/json",
        )
        return (True, "Lock acquisito", payload)

    def release_lock(self, group_rec: Dict[str, Any], subject: str, filename: str):
        subj_dir = sanitize_filename(subject or "Generale")
        safe_fn = filename if filename.endswith(".md") else f"{filename}.md"
        lock_name = f"{safe_fn}.lock"

        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            lock_path = os.path.join(lpath, subj_dir, lock_name)
            if os.path.exists(lock_path):
                try:
                    os.remove(lock_path)
                except Exception:
                    pass
            return

        fid = (group_rec.get("drive_folder_id") or "").strip()
        service = self.get_drive_service(interactive=False)
        if not service or not fid:
            return
        subj_item = self._find_drive_item(service, subj_dir, parent_id=fid, mime_type=_DRIVE_FOLDER_MIME)
        if not subj_item:
            return
        lock_item = self._find_drive_item(service, lock_name, parent_id=subj_item["id"])
        if lock_item:
            self._delete_drive_item(service, lock_item["id"])

    # ------------------------------------------------------------------
    # PUBBLICAZIONE, STORICO (.history/ 15 VERSIONI) & DOWNLOAD
    # ------------------------------------------------------------------
    def _prune_local_history(self, history_dir: str, stem: str):
        if not os.path.isdir(history_dir):
            return
        prefix = f"{stem}_"
        matches = sorted(
            [f for f in os.listdir(history_dir) if f.startswith(prefix) and f.endswith(".md")],
            reverse=True,
        )
        for old_f in matches[HISTORY_MAX_VERSIONS:]:
            try:
                os.remove(os.path.join(history_dir, old_f))
            except Exception:
                pass

    def _prune_drive_history(self, service, history_folder_id: str, stem: str):
        q = (
            f"name contains '{_escape_drive_q(stem)}_' and '{_escape_drive_q(history_folder_id)}' in parents "
            "and trashed = false"
        )
        resp = (
            service.files()
            .list(
                q=q,
                orderBy="name desc",
                fields="files(id,name)",
                pageSize=50,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        files = [f for f in (resp.get("files") or []) if f["name"].startswith(f"{stem}_") and f["name"].endswith(".md")]
        for old_f in files[HISTORY_MAX_VERSIONS:]:
            self._delete_drive_item(service, old_f["id"])

    def publish_note(
        self,
        group_rec: Dict[str, Any],
        subject: str,
        title: str,
        markdown_content: str,
        author: str = "Studente",
        release_lock: bool = True,
        created_by_meta: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        subj_dir = sanitize_filename(subject or "Generale")
        stem = sanitize_filename(title or "Appunto")
        md_name = f"{stem}.md"
        rel_key = f"{subj_dir}/{md_name}"
        ident = self._current_author_identity(author)
        now_iso = _utc_iso()

        ok, msg, lock_info = self.acquire_lock(group_rec, subj_dir, md_name, ident["name"])
        if not ok:
            raise RuntimeError(msg)

        ts_tag = _utc_now().strftime("%Y%m%dT%H%M%SZ")
        lpath = (group_rec.get("local_fallback_path") or "").strip()

        # Rimuovi eventuale frontmatter duplicato dal corpo markdown
        _, clean_body = parse_md_frontmatter(markdown_content or "")
        final_meta: Dict[str, str] = {}

        try:
            if lpath:
                target_dir = os.path.join(lpath, subj_dir)
                hist_dir = os.path.join(lpath, ".history")
                os.makedirs(target_dir, exist_ok=True)
                os.makedirs(hist_dir, exist_ok=True)
                target_file = os.path.join(target_dir, md_name)

                manifest_path = os.path.join(lpath, "group_manifest.json")
                raw_manifest: Dict[str, Any] = {
                    "schema_version": 3,
                    "group_name": group_rec.get("group_name"),
                    "color": group_rec.get("color") or DEFAULT_GROUP_COLOR,
                    "subjects": [subj_dir],
                    "notes_meta": {},
                }
                if os.path.exists(manifest_path):
                    try:
                        with open(manifest_path, "r", encoding="utf-8") as mf:
                            raw_manifest = json.load(mf)
                    except Exception:
                        pass
                manifest = normalize_group_manifest(
                    raw_manifest,
                    group_name=group_rec.get("group_name") or "Gruppo",
                    fallback_color=group_rec.get("color") or DEFAULT_GROUP_COLOR,
                )

                prev_meta: Dict[str, str] = {}
                if os.path.exists(target_file):
                    with open(target_file, "r", encoding="utf-8") as f:
                        prev_raw = f.read()
                    prev_meta, prev_body = parse_md_frontmatter(prev_raw)
                    if prev_body.strip() != clean_body.strip():
                        hist_meta = dict(prev_meta)
                        hist_meta["archived_by_name"] = ident["name"]
                        hist_meta["archived_by_email"] = ident["email"]
                        hist_meta["archived_at_utc"] = now_iso
                        hist_file = os.path.join(hist_dir, f"{stem}_{ts_tag}.md")
                        with open(hist_file, "w", encoding="utf-8") as hf:
                            hf.write(build_md_with_frontmatter(prev_body, hist_meta))
                        self._prune_local_history(hist_dir, stem)

                existing_manifest_meta = (manifest.get("notes_meta") or {}).get(rel_key) or {}
                cb = created_by_meta or {}
                final_meta = {
                    "created_by_name": prev_meta.get("created_by_name") or existing_manifest_meta.get("created_by_name") or cb.get("created_by_name") or ident["name"],
                    "created_by_email": prev_meta.get("created_by_email") or existing_manifest_meta.get("created_by_email") or cb.get("created_by_email") or ident["email"],
                    "created_by_avatar": prev_meta.get("created_by_avatar") or existing_manifest_meta.get("created_by_avatar") or cb.get("created_by_avatar") or ident["avatar"],
                    "last_edited_by_name": ident["name"],
                    "last_edited_by_email": ident["email"],
                    "last_edited_at_utc": now_iso,
                    "status": existing_manifest_meta.get("status") or NOTE_STATUS_PUBLISHED,
                    "maintenance_by_name": existing_manifest_meta.get("maintenance_by_name") or "",
                    "maintenance_by_email": existing_manifest_meta.get("maintenance_by_email") or "",
                    "maintenance_at_utc": existing_manifest_meta.get("maintenance_at_utc") or "",
                    "maintenance_reason": existing_manifest_meta.get("maintenance_reason") or "",
                }
                with open(target_file, "w", encoding="utf-8") as f:
                    f.write(build_md_with_frontmatter(clean_body, final_meta))

                subjs = set(manifest.get("subjects") or [])
                subjs.add(subj_dir)
                manifest["subjects"] = sorted(subjs)
                self._ensure_member_in_manifest(
                    manifest,
                    ident,
                    default_role=normalize_role(group_rec.get("role") or "user"),
                )
                notes_meta = manifest.get("notes_meta") if isinstance(manifest.get("notes_meta"), dict) else {}
                notes_meta[rel_key] = final_meta
                manifest["notes_meta"] = notes_meta
                manifest["updated_at_utc"] = now_iso
                with open(manifest_path, "w", encoding="utf-8") as mf:
                    json.dump(manifest, mf, ensure_ascii=False, indent=2)
            else:
                fid = (group_rec.get("drive_folder_id") or "").strip()
                service = self.get_drive_service(interactive=True)
                if not service or not fid:
                    raise RuntimeError("Google Drive non connesso.")
                subj_id = self._ensure_drive_folder(service, subj_dir, parent_id=fid)
                hist_id = self._ensure_drive_folder(service, ".history", parent_id=fid)

                m_item = self._find_drive_item(service, "group_manifest.json", parent_id=fid)
                raw_manifest = {
                    "schema_version": 3,
                    "group_name": group_rec.get("group_name"),
                    "color": group_rec.get("color") or DEFAULT_GROUP_COLOR,
                    "subjects": [subj_dir],
                    "notes_meta": {},
                }
                if m_item:
                    try:
                        raw_manifest = json.loads(self._download_drive_text(service, m_item["id"]))
                    except Exception:
                        pass
                manifest = normalize_group_manifest(
                    raw_manifest,
                    group_name=group_rec.get("group_name") or "Gruppo",
                    fallback_color=group_rec.get("color") or DEFAULT_GROUP_COLOR,
                )

                prev_meta = {}
                existing_md = self._find_drive_item(service, md_name, parent_id=subj_id)
                if existing_md:
                    prev_raw = self._download_drive_text(service, existing_md["id"])
                    prev_meta, prev_body = parse_md_frontmatter(prev_raw)
                    if prev_body.strip() != clean_body.strip():
                        hist_meta = dict(prev_meta)
                        hist_meta["archived_by_name"] = ident["name"]
                        hist_meta["archived_by_email"] = ident["email"]
                        hist_meta["archived_at_utc"] = now_iso
                        self._upsert_drive_text(
                            service,
                            f"{stem}_{ts_tag}.md",
                            hist_id,
                            build_md_with_frontmatter(prev_body, hist_meta),
                        )
                        self._prune_drive_history(service, hist_id, stem)

                existing_manifest_meta = (manifest.get("notes_meta") or {}).get(rel_key) or {}
                cb = created_by_meta or {}
                final_meta = {
                    "created_by_name": prev_meta.get("created_by_name") or existing_manifest_meta.get("created_by_name") or cb.get("created_by_name") or ident["name"],
                    "created_by_email": prev_meta.get("created_by_email") or existing_manifest_meta.get("created_by_email") or cb.get("created_by_email") or ident["email"],
                    "created_by_avatar": prev_meta.get("created_by_avatar") or existing_manifest_meta.get("created_by_avatar") or cb.get("created_by_avatar") or ident["avatar"],
                    "last_edited_by_name": ident["name"],
                    "last_edited_by_email": ident["email"],
                    "last_edited_at_utc": now_iso,
                    "status": existing_manifest_meta.get("status") or NOTE_STATUS_PUBLISHED,
                    "maintenance_by_name": existing_manifest_meta.get("maintenance_by_name") or "",
                    "maintenance_by_email": existing_manifest_meta.get("maintenance_by_email") or "",
                    "maintenance_at_utc": existing_manifest_meta.get("maintenance_at_utc") or "",
                    "maintenance_reason": existing_manifest_meta.get("maintenance_reason") or "",
                }
                self._upsert_drive_text(service, md_name, subj_id, build_md_with_frontmatter(clean_body, final_meta))

                subjs = set(manifest.get("subjects") or [])
                subjs.add(subj_dir)
                manifest["subjects"] = sorted(subjs)
                self._ensure_member_in_manifest(
                    manifest,
                    ident,
                    default_role=normalize_role(group_rec.get("role") or "user"),
                )
                notes_meta = manifest.get("notes_meta") if isinstance(manifest.get("notes_meta"), dict) else {}
                notes_meta[rel_key] = final_meta
                manifest["notes_meta"] = notes_meta
                manifest["updated_at_utc"] = now_iso
                self._upsert_drive_text(
                    service,
                    "group_manifest.json",
                    fid,
                    json.dumps(manifest, ensure_ascii=False, indent=2),
                    mime_type="application/json",
                )
        finally:
            if release_lock:
                self.release_lock(group_rec, subj_dir, md_name)

        if group_rec.get("id"):
            db.update_flow_group_sync(int(group_rec["id"]))
        return {"subject": subj_dir, "filename": md_name, "updated_at_utc": now_iso, **final_meta}

    @staticmethod
    def _ensure_member_in_manifest(
        manifest: Dict[str, Any],
        ident: Dict[str, str],
        default_role: str = "user",
    ) -> Dict[str, Any]:
        """Aggiunge o aggiorna un membro nel manifest senza declassare un admin esistente."""
        name = (ident.get("name") or "").strip()
        email = (ident.get("email") or "").strip()
        if not name and not email:
            return manifest
        members = manifest.get("members")
        if not isinstance(members, list):
            members = []
            manifest["members"] = members

        e_low = email.lower()
        n_low = name.lower()
        for m in members:
            if not isinstance(m, dict):
                continue
            m_email = (m.get("email") or "").strip().lower()
            m_name = (m.get("name") or "").strip().lower()
            if (e_low and m_email and e_low == m_email) or (n_low and m_name and n_low == m_name):
                if not m.get("name") and name:
                    m["name"] = name
                if not m.get("email") and email:
                    m["email"] = email
                if normalize_role(m.get("role")) != "admin" and normalize_role(default_role) == "admin":
                    m["role"] = "admin"
                return manifest

        members.append({
            "name": name or email,
            "email": email,
            "role": normalize_role(default_role),
            "joined_at_utc": _utc_iso(),
        })
        return manifest

    def _save_group_manifest(
        self,
        group_rec: Dict[str, Any],
        manifest: Dict[str, Any],
        interactive: bool = False,
    ) -> None:
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        payload = json.dumps(manifest, ensure_ascii=False, indent=2)
        if lpath:
            os.makedirs(lpath, exist_ok=True)
            with open(os.path.join(lpath, "group_manifest.json"), "w", encoding="utf-8") as mf:
                mf.write(payload)
            return

        fid = (group_rec.get("drive_folder_id") or "").strip()
        service = self.get_drive_service(interactive=interactive)
        if not service or not fid:
            raise RuntimeError("Google Drive non connesso.")
        self._upsert_drive_text(
            service,
            "group_manifest.json",
            fid,
            payload,
            mime_type="application/json",
        )

    def get_member_role(
        self,
        manifest: Dict[str, Any],
        email: str = "",
        name: str = "",
        local_fallback_role: str = "user",
    ) -> str:
        """Risolve il ruolo ('admin' | 'user') di un utente rispetto al manifest."""
        e_low = (email or "").strip().lower()
        n_low = (name or "").strip().lower()
        c_email = (manifest.get("created_by_email") or "").strip().lower()
        c_name = (manifest.get("created_by") or "").strip().lower()
        if (e_low and c_email and e_low == c_email) or (n_low and c_name and n_low == c_name):
            return "admin"

        members = manifest.get("members") or []
        if e_low:
            for m in members:
                if isinstance(m, dict) and (m.get("email") or "").strip().lower() == e_low:
                    return normalize_role(m.get("role"))
        if n_low:
            for m in members:
                if isinstance(m, dict):
                    if (m.get("name") or "").strip().lower() == n_low:
                        return normalize_role(m.get("role"))
                elif isinstance(m, str) and m.strip().lower() == n_low:
                    return "admin" if (c_name and n_low == c_name) else "user"

        return normalize_role(local_fallback_role)

    def is_admin(
        self,
        group_rec: Dict[str, Any],
        manifest: Optional[Dict[str, Any]] = None,
        author: str = "",
    ) -> bool:
        mf = manifest if manifest is not None else self.read_group_manifest(group_rec)
        ident = self._current_author_identity(author)
        role = self.get_member_role(
            mf,
            email=ident["email"],
            name=ident["name"],
            local_fallback_role=group_rec.get("role") or "user",
        )
        return role == "admin"

    def can_delete_note(
        self,
        group_rec: Dict[str, Any],
        note_meta: Optional[Dict[str, Any]] = None,
        manifest: Optional[Dict[str, Any]] = None,
        author: str = "",
    ) -> bool:
        mf = manifest if manifest is not None else self.read_group_manifest(group_rec)
        if self.is_admin(group_rec, mf, author=author):
            return True
        perms = mf.get("permissions") if isinstance(mf.get("permissions"), dict) else DEFAULT_GROUP_PERMISSIONS
        if perms.get("users_can_delete_any"):
            return True
        if perms.get("users_can_delete_own") and isinstance(note_meta, dict):
            ident = self._current_author_identity(author)
            cur_email = (ident.get("email") or "").strip().lower()
            cur_name = (ident.get("name") or "").strip().lower()
            cb_email = (note_meta.get("created_by_email") or "").strip().lower()
            cb_name = (note_meta.get("created_by_name") or "").strip().lower()
            if cur_email and cb_email and cur_email == cb_email:
                return True
            if cur_name and cb_name and cur_name == cb_name:
                return True
        return False

    def can_set_maintenance(
        self,
        group_rec: Dict[str, Any],
        manifest: Optional[Dict[str, Any]] = None,
        author: str = "",
    ) -> bool:
        mf = manifest if manifest is not None else self.read_group_manifest(group_rec)
        if self.is_admin(group_rec, mf, author=author):
            return True
        perms = mf.get("permissions") if isinstance(mf.get("permissions"), dict) else DEFAULT_GROUP_PERMISSIONS
        return bool(perms.get("users_can_set_maintenance", True))

    def set_note_status(
        self,
        group_rec: Dict[str, Any],
        rel_path: str,
        status: str,
        reason: str = "",
        author: str = "",
    ) -> Dict[str, Any]:
        st = (status or NOTE_STATUS_PUBLISHED).strip().lower()
        if st not in VALID_NOTE_STATUSES:
            raise ValueError(f"Stato nota non valido: {status}")
        clean_rel = (rel_path or "").strip()
        if not clean_rel:
            raise ValueError("Percorso nota mancante.")

        manifest = self.read_group_manifest(group_rec)
        if not self.can_set_maintenance(group_rec, manifest, author=author):
            raise PermissionError("Non hai il permesso di cambiare lo stato di manutenzione in questo gruppo.")

        ident = self._current_author_identity(author)
        notes_meta = manifest.get("notes_meta") if isinstance(manifest.get("notes_meta"), dict) else {}
        meta = dict(notes_meta.get(clean_rel) or {})
        meta["status"] = st
        if st == NOTE_STATUS_MAINTENANCE:
            meta["maintenance_by_name"] = ident["name"]
            meta["maintenance_by_email"] = ident["email"]
            meta["maintenance_at_utc"] = _utc_iso()
            meta["maintenance_reason"] = (reason or "").strip()
        else:
            meta["maintenance_by_name"] = ""
            meta["maintenance_by_email"] = ""
            meta["maintenance_at_utc"] = ""
            meta["maintenance_reason"] = ""
        notes_meta[clean_rel] = meta
        manifest["notes_meta"] = notes_meta
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return dict(meta)

    def delete_group_note(
        self,
        group_rec: Dict[str, Any],
        subject: str,
        filename: str,
        author: str = "",
    ) -> bool:
        subj_dir = sanitize_filename(subject or "Generale")
        raw_fn = (filename or "").strip()
        safe_fn = raw_fn if raw_fn.endswith(".md") else f"{raw_fn}.md"
        rel_key = f"{subj_dir}/{safe_fn}"
        alt_key = f"{(subject or 'Generale').strip()}/{safe_fn}"

        manifest = self.read_group_manifest(group_rec)
        notes_meta = manifest.get("notes_meta") if isinstance(manifest.get("notes_meta"), dict) else {}
        note_meta = dict(notes_meta.get(rel_key) or notes_meta.get(alt_key) or {})

        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath and not note_meta.get("created_by_name"):
            local_md = os.path.join(lpath, subj_dir, safe_fn)
            if os.path.exists(local_md):
                try:
                    with open(local_md, "r", encoding="utf-8") as lf:
                        fm, _ = parse_md_frontmatter(lf.read(1200))
                    note_meta.update({k: v for k, v in fm.items() if v})
                except Exception:
                    pass

        if not self.can_delete_note(group_rec, note_meta=note_meta, manifest=manifest, author=author):
            raise PermissionError("Non hai il permesso di eliminare questa nota dal gruppo.")

        if lpath:
            target_md = os.path.join(lpath, subj_dir, safe_fn)
            target_lock = os.path.join(lpath, subj_dir, f"{safe_fn}.lock")
            for p_del in (target_md, target_lock):
                if os.path.exists(p_del):
                    os.remove(p_del)
        else:
            fid = (group_rec.get("drive_folder_id") or "").strip()
            service = self.get_drive_service(interactive=True)
            if not service or not fid:
                raise RuntimeError("Google Drive non connesso.")
            subj_item = self._find_drive_item(service, subj_dir, parent_id=fid, mime_type=_DRIVE_FOLDER_MIME)
            if subj_item:
                for fn_del in (safe_fn, f"{safe_fn}.lock"):
                    item_del = self._find_drive_item(service, fn_del, parent_id=subj_item["id"])
                    if item_del:
                        self._delete_drive_item(service, item_del["id"])

        notes_meta.pop(rel_key, None)
        notes_meta.pop(alt_key, None)
        manifest["notes_meta"] = notes_meta
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return True

    def move_group_note_subject(
        self,
        group_rec: Dict[str, Any],
        subject: str,
        filename: str,
        target_subject: str,
        author: str = "",
    ) -> Dict[str, Any]:
        """Sposta una nota di gruppo in un'altra materia/cartella preservando autore e stato manutenzione."""
        src_subj = sanitize_filename(subject or "Generale")
        dst_subj = sanitize_filename(target_subject or "Generale")
        raw_fn = (filename or "").strip()
        safe_fn = raw_fn if raw_fn.endswith(".md") else f"{raw_fn}.md"
        src_rel = f"{src_subj}/{safe_fn}"
        alt_src_rel = f"{(subject or 'Generale').strip()}/{safe_fn}"
        if src_subj == dst_subj:
            return {
                "old_rel_path": src_rel,
                "new_rel_path": src_rel,
                "subject": dst_subj,
                "filename": safe_fn,
            }

        manifest = self.read_group_manifest(group_rec)
        notes_meta = manifest.get("notes_meta") if isinstance(manifest.get("notes_meta"), dict) else {}
        prev_entry = dict(notes_meta.get(src_rel) or notes_meta.get(alt_src_rel) or {})

        lpath = (group_rec.get("local_fallback_path") or "").strip()
        note_item: Dict[str, Any] = {
            "subject": src_subj,
            "filename": safe_fn,
            "title": os.path.splitext(safe_fn)[0].replace("_", " "),
            "local_path": "",
            "file_id": "",
        }
        if lpath:
            src_md = os.path.join(lpath, src_subj, safe_fn)
            if not os.path.exists(src_md) and (subject or "").strip() != src_subj:
                alt_md = os.path.join(lpath, (subject or "Generale").strip(), safe_fn)
                if os.path.exists(alt_md):
                    src_md = alt_md
            if not os.path.exists(src_md):
                raise FileNotFoundError(f"Nota sorgente non trovata: {src_rel}")
            note_item["local_path"] = src_md
        else:
            fid = (group_rec.get("drive_folder_id") or "").strip()
            service = self.get_drive_service(interactive=True)
            if not service or not fid:
                raise RuntimeError("Google Drive non connesso.")
            subj_item = self._find_drive_item(service, src_subj, parent_id=fid, mime_type=_DRIVE_FOLDER_MIME)
            if not subj_item:
                raise FileNotFoundError(f"Cartella sorgente non trovata su Drive: {src_subj}")
            md_item = self._find_drive_item(service, safe_fn, parent_id=subj_item["id"])
            if not md_item:
                raise FileNotFoundError(f"Nota sorgente non trovata su Drive: {src_rel}")
            note_item["file_id"] = md_item["id"]

        title, body = self.download_note(group_rec, note_item)
        created_meta = {
            "created_by_name": note_item.get("created_by_name") or prev_entry.get("created_by_name") or "",
            "created_by_email": note_item.get("created_by_email") or prev_entry.get("created_by_email") or "",
            "created_by_avatar": note_item.get("created_by_avatar") or prev_entry.get("created_by_avatar") or "",
        }
        stem = os.path.splitext(safe_fn)[0]
        pub_res = self.publish_note(
            group_rec,
            subject=dst_subj,
            title=stem,
            markdown_content=body,
            author=author,
            release_lock=True,
            created_by_meta=created_meta,
        )
        dst_rel = f"{pub_res['subject']}/{pub_res['filename']}"

        # Rileggi manifest aggiornato da publish_note, preserva eventuale stato manutenzione e rimuovi sorgente
        fresh_manifest = self.read_group_manifest(group_rec)
        fresh_meta = fresh_manifest.get("notes_meta") if isinstance(fresh_manifest.get("notes_meta"), dict) else {}
        if prev_entry.get("status"):
            dst_entry = dict(fresh_meta.get(dst_rel) or {})
            dst_entry["status"] = prev_entry.get("status") or NOTE_STATUS_PUBLISHED
            for mk in ("maintenance_by_name", "maintenance_by_email", "maintenance_at_utc", "maintenance_reason"):
                if prev_entry.get(mk):
                    dst_entry[mk] = prev_entry[mk]
            fresh_meta[dst_rel] = dst_entry

        if lpath:
            for p_del in (
                os.path.join(lpath, src_subj, safe_fn),
                os.path.join(lpath, src_subj, f"{safe_fn}.lock"),
            ):
                if os.path.exists(p_del):
                    os.remove(p_del)
        else:
            fid = (group_rec.get("drive_folder_id") or "").strip()
            service = self.get_drive_service(interactive=True)
            if service and fid:
                subj_item = self._find_drive_item(service, src_subj, parent_id=fid, mime_type=_DRIVE_FOLDER_MIME)
                if subj_item:
                    for fn_del in (safe_fn, f"{safe_fn}.lock"):
                        item_del = self._find_drive_item(service, fn_del, parent_id=subj_item["id"])
                        if item_del:
                            self._delete_drive_item(service, item_del["id"])

        fresh_meta.pop(src_rel, None)
        fresh_meta.pop(alt_src_rel, None)
        fresh_manifest["notes_meta"] = fresh_meta
        fresh_manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, fresh_manifest, interactive=True)
        return {
            "old_rel_path": src_rel,
            "new_rel_path": dst_rel,
            "subject": pub_res["subject"],
            "filename": pub_res["filename"],
            "title": title,
        }

    def update_group_color(
        self,
        group_rec: Dict[str, Any],
        color_hex: str,
        author: str = "",
    ) -> str:
        clean_color = normalize_hex_color(color_hex)
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può cambiare il colore del gruppo.")
        manifest["color"] = clean_color
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        if group_rec.get("id"):
            db.update_flow_group_color(int(group_rec["id"]), clean_color)
        return clean_color

    def set_member_role(
        self,
        group_rec: Dict[str, Any],
        target_identifier: str,
        new_role: str,
        author: str = "",
    ) -> Dict[str, Any]:
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può modificare i ruoli dei membri.")
        target_key = (target_identifier or "").strip().lower()
        if not target_key:
            raise ValueError("Identificativo membro non valido.")
        target_role = normalize_role(new_role)
        members = manifest.get("members") or []
        found_idx: Optional[int] = None
        for idx, m in enumerate(members):
            if not isinstance(m, dict):
                continue
            m_email = (m.get("email") or "").strip().lower()
            m_name = (m.get("name") or "").strip().lower()
            if target_key in (m_email, m_name):
                found_idx = idx
                break
        if found_idx is None:
            raise ValueError(f"Membro non trovato nel gruppo: {target_identifier}")

        current_role = normalize_role(members[found_idx].get("role"))
        if current_role == "admin" and target_role != "admin":
            admin_count = sum(
                1 for m in members if isinstance(m, dict) and normalize_role(m.get("role")) == "admin"
            )
            if admin_count <= 1:
                raise ValueError("Il gruppo deve avere almeno un Amministratore.")

        members[found_idx]["role"] = target_role
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)

        ident = self._current_author_identity(author)
        cur_keys = {k for k in (ident["email"].lower(), ident["name"].lower()) if k}
        if target_key in cur_keys and group_rec.get("id"):
            db.update_flow_group_role(int(group_rec["id"]), target_role)
        return manifest

    def update_group_permissions(
        self,
        group_rec: Dict[str, Any],
        permissions: Dict[str, bool],
        author: str = "",
    ) -> Dict[str, bool]:
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può modificare i permessi del gruppo.")
        cur_perms = dict(DEFAULT_GROUP_PERMISSIONS)
        if isinstance(manifest.get("permissions"), dict):
            for k in DEFAULT_GROUP_PERMISSIONS:
                if k in manifest["permissions"]:
                    cur_perms[k] = bool(manifest["permissions"][k])
        for k in DEFAULT_GROUP_PERMISSIONS:
            if k in permissions:
                cur_perms[k] = bool(permissions[k])
        manifest["permissions"] = cur_perms
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return dict(cur_perms)

    def read_group_manifest(self, group_rec: Dict[str, Any]) -> Dict[str, Any]:
        """Legge group_manifest.json dal gruppo (Locale o Drive) e lo normalizza allo schema v4."""
        fallback_color = normalize_hex_color(group_rec.get("color"), DEFAULT_GROUP_COLOR)
        raw_manifest: Dict[str, Any] = {
            "schema_version": 4,
            "group_name": group_rec.get("group_name") or "Gruppo",
            "color": fallback_color,
            "subjects": ["Generale"],
            "members": [],
            "permissions": dict(DEFAULT_GROUP_PERMISSIONS),
            "notes_meta": {},
            "updated_at_utc": "",
        }
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            manifest_path = os.path.join(lpath, "group_manifest.json")
            if os.path.exists(manifest_path):
                try:
                    with open(manifest_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        raw_manifest.update(data)
                except Exception:
                    pass
        else:
            fid = (group_rec.get("drive_folder_id") or "").strip()
            service = self.get_drive_service(interactive=False)
            if service and fid:
                try:
                    m_item = self._find_drive_item(service, "group_manifest.json", parent_id=fid)
                    if m_item:
                        data = json.loads(self._download_drive_text(service, m_item["id"]))
                        if isinstance(data, dict):
                            raw_manifest.update(data)
                except Exception:
                    pass

        manifest = normalize_group_manifest(
            raw_manifest,
            group_name=group_rec.get("group_name") or "Gruppo",
            fallback_color=fallback_color,
        )
        if group_rec.get("id"):
            try:
                gid = int(group_rec["id"])
                if normalize_hex_color(group_rec.get("color")) != manifest["color"]:
                    db.update_flow_group_color(gid, manifest["color"])
                ident = self._current_author_identity()
                resolved_role = self.get_member_role(
                    manifest,
                    email=ident["email"],
                    name=ident["name"],
                    local_fallback_role=group_rec.get("role") or "user",
                )
                if normalize_role(group_rec.get("role")) != resolved_role:
                    db.update_flow_group_role(gid, resolved_role)
            except Exception:
                pass
        return manifest

    def create_group_subject(self, group_rec: Dict[str, Any], subject_name: str) -> str:
        """Crea una nuova cartella materia/canale nel gruppo e aggiorna group_manifest.json (v4)."""
        clean_label = (subject_name or "").strip() or "Generale"
        subj_dir = sanitize_filename(clean_label) or "Generale"
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            os.makedirs(os.path.join(lpath, subj_dir), exist_ok=True)
        else:
            fid = (group_rec.get("drive_folder_id") or "").strip()
            service = self.get_drive_service(interactive=True)
            if not service or not fid:
                raise RuntimeError("Google Drive non connesso.")
            self._ensure_drive_folder(service, subj_dir, parent_id=fid)

        manifest = self.read_group_manifest(group_rec)
        subjs = set(manifest.get("subjects") or [])
        subjs.add(subj_dir)
        manifest["subjects"] = sorted(subjs)
        manifest["updated_at_utc"] = _utc_iso()
        manifest = normalize_group_manifest(
            manifest,
            group_name=group_rec.get("group_name") or manifest.get("group_name") or "Gruppo",
            fallback_color=manifest.get("color") or DEFAULT_GROUP_COLOR,
        )
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return subj_dir

    # ------------------------------------------------------------------
    # CATEGORIE & CANALI TIPIZZATI (SCHEMA V4)
    # ------------------------------------------------------------------
    def can_write_channel(
        self,
        group_rec: Dict[str, Any],
        channel_meta: Optional[Dict[str, Any]] = None,
        manifest: Optional[Dict[str, Any]] = None,
        author: str = "",
    ) -> bool:
        mf = manifest if manifest is not None else self.read_group_manifest(group_rec)
        if self.is_admin(group_rec, mf, author=author):
            return True
        pol = str((channel_meta or {}).get("write_policy") or WRITE_POLICY_EVERYONE).strip().lower()
        return pol != WRITE_POLICY_ADMIN_ONLY

    def _find_channel_in_manifest(self, manifest: Dict[str, Any], channel_id: str) -> Optional[Dict[str, Any]]:
        cid = (channel_id or "").strip()
        for ch in manifest.get("channels") or []:
            if isinstance(ch, dict) and ch.get("id") == cid:
                return ch
        return None

    def create_category(
        self,
        group_rec: Dict[str, Any],
        name: str,
        starter_kinds: Optional[List[str]] = None,
        author: str = "",
    ) -> Dict[str, Any]:
        """Crea una nuova categoria/materia nel gruppo e relativi canali iniziali."""
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Inserisci il nome della categoria.")
        manifest = self.read_group_manifest(group_rec)
        cats = list(manifest.get("categories") or [])
        chs = list(manifest.get("channels") or [])
        used_cat_ids = {c["id"] for c in cats if isinstance(c, dict) and c.get("id")}
        used_ch_ids = {c["id"] for c in chs if isinstance(c, dict) and c.get("id")}

        cat_id = _unique_slug(clean_name, used_cat_ids, fallback="cat")
        next_order = max((int(c.get("order", 0)) for c in cats), default=0) + 1
        cat_obj = {
            "id": cat_id,
            "name": clean_name,
            "is_general": False,
            "order": next_order,
        }
        cats.append(cat_obj)

        preset_key = manifest.get("preset") or DEFAULT_GROUP_PRESET
        preset_cfg = GROUP_PRESETS.get(preset_key, GROUP_PRESETS[DEFAULT_GROUP_PRESET])
        kinds_to_add = [k for k in (starter_kinds or [CHANNEL_KIND_NOTES, CHANNEL_KIND_POSTS]) if k in VALID_CHANNEL_KINDS]
        default_names = {
            CHANNEL_KIND_NOTES: "documenti" if preset_key == "work" else ("note" if preset_key == "free" else "appunti"),
            CHANNEL_KIND_POSTS: "aggiornamenti" if preset_key == "work" else ("domande" if preset_key == "student" else "bacheca"),
            CHANNEL_KIND_SCHEDULE: "riunioni-scadenze" if preset_key == "work" else "orari-scadenze",
            CHANNEL_KIND_RESOURCES: "risorse" if preset_key == "work" else ("materiali" if preset_key == "student" else "fonti"),
        }
        if not kinds_to_add and starter_kinds is None:
            kinds_to_add = [k for _, k, _ in preset_cfg.get("subject_starter_channels", [])]

        now_iso = _utc_iso()
        created_channels: List[Dict[str, Any]] = []
        subjs = set(manifest.get("subjects") or [])

        lpath = (group_rec.get("local_fallback_path") or "").strip()
        service = None if lpath else self.get_drive_service(interactive=True)
        fid = (group_rec.get("drive_folder_id") or "").strip()
        if not lpath and (not service or not fid):
            raise RuntimeError("Google Drive non connesso.")

        for kind in kinds_to_add:
            ch_label = default_names.get(kind, kind)
            ch_id = _unique_slug(f"{cat_id}-{ch_label}", used_ch_ids, fallback="ch")
            subj_name = ""
            if kind == CHANNEL_KIND_NOTES:
                subj_name = sanitize_filename(clean_name) or cat_id
                if subj_name in subjs:
                    subj_name = sanitize_filename(f"{clean_name}_{ch_label}")
                subjs.add(subj_name)
                if lpath:
                    os.makedirs(os.path.join(lpath, subj_name), exist_ok=True)
                else:
                    self._ensure_drive_folder(service, subj_name, parent_id=fid)
            else:
                if lpath:
                    os.makedirs(os.path.join(lpath, ".channels", sanitize_filename(ch_id)), exist_ok=True)
                else:
                    ch_root = self._ensure_drive_folder(service, ".channels", parent_id=fid)
                    self._ensure_drive_folder(service, sanitize_filename(ch_id), parent_id=ch_root)

            ch_obj = {
                "id": ch_id,
                "category_id": cat_id,
                "name": ch_label,
                "kind": kind,
                "write_policy": WRITE_POLICY_EVERYONE,
                "subject_name": subj_name,
                "created_at_utc": now_iso,
                "updated_at_utc": "",
            }
            chs.append(ch_obj)
            created_channels.append(ch_obj)

        manifest["categories"] = cats
        manifest["channels"] = chs
        manifest["subjects"] = sorted(subjs) or ["Generale"]
        manifest["updated_at_utc"] = now_iso
        manifest = normalize_group_manifest(
            manifest,
            group_name=group_rec.get("group_name") or manifest.get("group_name") or "Gruppo",
            fallback_color=manifest.get("color") or DEFAULT_GROUP_COLOR,
        )
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return {"category": cat_obj, "channels": created_channels}

    def rename_category(
        self,
        group_rec: Dict[str, Any],
        category_id: str,
        new_name: str,
        author: str = "",
    ) -> Dict[str, Any]:
        clean_name = (new_name or "").strip()
        if not clean_name:
            raise ValueError("Il nome della categoria non può essere vuoto.")
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può rinominare le categorie.")
        cats = manifest.get("categories") or []
        target = next((c for c in cats if isinstance(c, dict) and c.get("id") == category_id), None)
        if target is None:
            raise ValueError("Categoria non trovata.")
        target["name"] = clean_name
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return dict(target)

    def delete_category(
        self,
        group_rec: Dict[str, Any],
        category_id: str,
        author: str = "",
    ) -> bool:
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può eliminare una categoria.")
        cats = manifest.get("categories") or []
        target = next((c for c in cats if isinstance(c, dict) and c.get("id") == category_id), None)
        if target is None:
            return False
        if target.get("is_general"):
            raise ValueError("La categoria principale non può essere eliminata.")
        manifest["categories"] = [c for c in cats if c.get("id") != category_id]
        removed_chs = [ch for ch in (manifest.get("channels") or []) if ch.get("category_id") == category_id]
        removed_subjs = {ch.get("subject_name") for ch in removed_chs if ch.get("subject_name")}
        manifest["channels"] = [ch for ch in (manifest.get("channels") or []) if ch.get("category_id") != category_id]
        manifest["subjects"] = [s for s in (manifest.get("subjects") or []) if s not in removed_subjs] or ["Generale"]
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return True

    def create_channel(
        self,
        group_rec: Dict[str, Any],
        category_id: str,
        name: str,
        kind: str,
        write_policy: str = WRITE_POLICY_EVERYONE,
        author: str = "",
    ) -> Dict[str, Any]:
        clean_name = (name or "").strip().lower().replace(" ", "-")
        clean_name = re.sub(r"[^a-zA-Z0-9àèéìòù_-]+", "-", clean_name).strip("-")
        if not clean_name:
            raise ValueError("Inserisci un nome valido per il canale.")
        k_norm = (kind or CHANNEL_KIND_POSTS).strip().lower()
        if k_norm not in VALID_CHANNEL_KINDS:
            raise ValueError(f"Tipo di canale non valido: {kind}")

        manifest = self.read_group_manifest(group_rec)
        cats = manifest.get("categories") or []
        target_cat = next((c for c in cats if isinstance(c, dict) and c.get("id") == category_id), None)
        if target_cat is None:
            target_cat = next((c for c in cats if c.get("is_general")), None)
        if target_cat is None:
            raise ValueError("Categoria di destinazione non trovata.")

        pol_norm = (write_policy or WRITE_POLICY_EVERYONE).strip().lower()
        if pol_norm not in VALID_WRITE_POLICIES:
            pol_norm = WRITE_POLICY_EVERYONE
        if pol_norm == WRITE_POLICY_ADMIN_ONLY and not self.is_admin(group_rec, manifest, author=author):
            pol_norm = WRITE_POLICY_EVERYONE

        chs = list(manifest.get("channels") or [])
        used_ch_ids = {c["id"] for c in chs if isinstance(c, dict) and c.get("id")}
        ch_id = _unique_slug(f"{target_cat['id']}-{clean_name}", used_ch_ids, fallback="ch")
        now_iso = _utc_iso()

        lpath = (group_rec.get("local_fallback_path") or "").strip()
        service = None if lpath else self.get_drive_service(interactive=True)
        fid = (group_rec.get("drive_folder_id") or "").strip()
        if not lpath and (not service or not fid):
            raise RuntimeError("Google Drive non connesso.")

        subj_name = ""
        subjs = set(manifest.get("subjects") or [])
        if k_norm == CHANNEL_KIND_NOTES:
            base_subj = clean_name if target_cat.get("is_general") else f"{target_cat['name']}_{clean_name}"
            subj_name = sanitize_filename(base_subj) or ch_id
            idx_s = 2
            while subj_name in subjs:
                subj_name = sanitize_filename(f"{base_subj}_{idx_s}")
                idx_s += 1
            subjs.add(subj_name)
            if lpath:
                os.makedirs(os.path.join(lpath, subj_name), exist_ok=True)
            else:
                self._ensure_drive_folder(service, subj_name, parent_id=fid)
        else:
            if lpath:
                os.makedirs(os.path.join(lpath, ".channels", sanitize_filename(ch_id)), exist_ok=True)
            else:
                ch_root = self._ensure_drive_folder(service, ".channels", parent_id=fid)
                self._ensure_drive_folder(service, sanitize_filename(ch_id), parent_id=ch_root)

        ch_obj = {
            "id": ch_id,
            "category_id": target_cat["id"],
            "name": clean_name,
            "kind": k_norm,
            "write_policy": pol_norm,
            "subject_name": subj_name,
            "created_at_utc": now_iso,
            "updated_at_utc": "",
        }
        chs.append(ch_obj)
        manifest["channels"] = chs
        manifest["subjects"] = sorted(subjs) or ["Generale"]
        manifest["updated_at_utc"] = now_iso
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return ch_obj

    def update_channel_policy(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        write_policy: str,
        author: str = "",
    ) -> Dict[str, Any]:
        pol_norm = (write_policy or WRITE_POLICY_EVERYONE).strip().lower()
        if pol_norm not in VALID_WRITE_POLICIES:
            raise ValueError(f"Policy non valida: {write_policy}")
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può modificare i permessi di un canale.")
        ch = self._find_channel_in_manifest(manifest, channel_id)
        if ch is None:
            raise ValueError("Canale non trovato.")
        ch["write_policy"] = pol_norm
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return dict(ch)

    def delete_channel(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        author: str = "",
    ) -> bool:
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può eliminare un canale.")
        chs = manifest.get("channels") or []
        target = next((ch for ch in chs if ch.get("id") == channel_id), None)
        if target is None:
            return False
        manifest["channels"] = [ch for ch in chs if ch.get("id") != channel_id]
        if target.get("subject_name"):
            manifest["subjects"] = [
                s for s in (manifest.get("subjects") or []) if s != target["subject_name"]
            ] or ["Generale"]
        manifest["updated_at_utc"] = _utc_iso()
        self._save_group_manifest(group_rec, manifest, interactive=True)
        return True

    # ------------------------------------------------------------------
    # STORAGE CONFLITTO-ZERO CANALI (.channels/<channel_id>/*.json)
    # ------------------------------------------------------------------
    def _ensure_channel_storage(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        interactive: bool = True,
    ) -> Tuple[str, Any, str]:
        safe_cid = sanitize_filename(channel_id or "channel") or "channel"
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            cdir = os.path.join(lpath, ".channels", safe_cid)
            os.makedirs(cdir, exist_ok=True)
            return (cdir, None, "")
        fid = (group_rec.get("drive_folder_id") or "").strip()
        service = self.get_drive_service(interactive=interactive)
        if not service or not fid:
            if interactive:
                raise RuntimeError("Google Drive non connesso.")
            return ("", None, "")
        ch_root = self._ensure_drive_folder(service, ".channels", parent_id=fid)
        ch_dir_id = self._ensure_drive_folder(service, safe_cid, parent_id=ch_root)
        return ("", service, ch_dir_id)

    def _write_channel_json(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        filename: str,
        payload: Dict[str, Any],
        interactive: bool = True,
    ) -> None:
        cdir, service, ch_dir_id = self._ensure_channel_storage(group_rec, channel_id, interactive=interactive)
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if cdir:
            with open(os.path.join(cdir, filename), "w", encoding="utf-8") as f:
                f.write(text)
            return
        if service and ch_dir_id:
            self._upsert_drive_text(service, filename, ch_dir_id, text, mime_type="application/json")

    def _list_channel_jsons(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        prefix: str = "",
        interactive: bool = False,
    ) -> List[Tuple[str, Dict[str, Any]]]:
        safe_cid = sanitize_filename(channel_id or "channel") or "channel"
        results: List[Tuple[str, Dict[str, Any]]] = []
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            cdir = os.path.join(lpath, ".channels", safe_cid)
            if not os.path.isdir(cdir):
                return []
            for fn in sorted(os.listdir(cdir)):
                if not fn.endswith(".json") or (prefix and not fn.startswith(prefix)):
                    continue
                try:
                    with open(os.path.join(cdir, fn), "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        results.append((fn, data))
                except Exception:
                    pass
            return results

        fid = (group_rec.get("drive_folder_id") or "").strip()
        service = self.get_drive_service(interactive=interactive)
        if not service or not fid:
            return []
        ch_root = self._find_drive_item(service, ".channels", parent_id=fid, mime_type=_DRIVE_FOLDER_MIME)
        if not ch_root:
            return []
        ch_dir = self._find_drive_item(service, safe_cid, parent_id=ch_root["id"], mime_type=_DRIVE_FOLDER_MIME)
        if not ch_dir:
            return []
        resp = (
            service.files()
            .list(
                q=f"'{_escape_drive_q(ch_dir['id'])}' in parents and trashed = false",
                fields="files(id,name)",
                pageSize=200,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        for item in resp.get("files") or []:
            fn = item.get("name") or ""
            if not fn.endswith(".json") or (prefix and not fn.startswith(prefix)):
                continue
            try:
                data = json.loads(self._download_drive_text(service, item["id"]))
                if isinstance(data, dict):
                    results.append((fn, data))
            except Exception:
                pass
        return results

    def _delete_channel_json(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        filename: str,
        interactive: bool = True,
    ) -> bool:
        safe_cid = sanitize_filename(channel_id or "channel") or "channel"
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            fp = os.path.join(lpath, ".channels", safe_cid, filename)
            if os.path.exists(fp):
                os.remove(fp)
                return True
            return False
        fid = (group_rec.get("drive_folder_id") or "").strip()
        service = self.get_drive_service(interactive=interactive)
        if not service or not fid:
            return False
        ch_root = self._find_drive_item(service, ".channels", parent_id=fid, mime_type=_DRIVE_FOLDER_MIME)
        if not ch_root:
            return False
        ch_dir = self._find_drive_item(service, safe_cid, parent_id=ch_root["id"], mime_type=_DRIVE_FOLDER_MIME)
        if not ch_dir:
            return False
        item = self._find_drive_item(service, filename, parent_id=ch_dir["id"])
        if item:
            self._delete_drive_item(service, item["id"])
            return True
        return False

    def _touch_channel_activity(self, group_rec: Dict[str, Any], channel_id: str, ts_iso: str) -> None:
        try:
            manifest = self.read_group_manifest(group_rec)
            ch = self._find_channel_in_manifest(manifest, channel_id)
            if ch is not None:
                ch["updated_at_utc"] = ts_iso
                manifest["updated_at_utc"] = ts_iso
                self._save_group_manifest(group_rec, manifest, interactive=False)
        except Exception:
            pass

    def _can_delete_channel_entry(
        self,
        group_rec: Dict[str, Any],
        manifest: Dict[str, Any],
        entry: Dict[str, Any],
        author: str = "",
    ) -> bool:
        if self.is_admin(group_rec, manifest, author=author):
            return True
        perms = manifest.get("permissions") if isinstance(manifest.get("permissions"), dict) else DEFAULT_GROUP_PERMISSIONS
        if perms.get("users_can_delete_any"):
            return True
        if not perms.get("users_can_delete_own", True):
            return False
        ident = self._current_author_identity(author)
        cur_email = (ident.get("email") or "").strip().lower()
        cur_name = (ident.get("name") or "").strip().lower()
        cb_email = (entry.get("author_email") or "").strip().lower()
        cb_name = (entry.get("author_name") or "").strip().lower()
        if cur_email and cb_email and cur_email == cb_email:
            return True
        if cur_name and cb_name and cur_name == cb_name:
            return True
        return False

    # ------------------------------------------------------------------
    # CANALE BACHECA POST (posts)
    # ------------------------------------------------------------------
    def list_channel_posts(self, group_rec: Dict[str, Any], channel_id: str) -> List[Dict[str, Any]]:
        entries = self._list_channel_jsons(group_rec, channel_id, interactive=False)
        posts_by_id: Dict[str, Dict[str, Any]] = {}
        comments_by_post: Dict[str, List[Dict[str, Any]]] = {}
        for fn, data in entries:
            if fn.startswith("post_"):
                pid = str(data.get("id") or os.path.splitext(fn)[0])
                post = dict(data)
                post["id"] = pid
                post["_filename"] = fn
                post["comments"] = []
                posts_by_id[pid] = post
            elif fn.startswith("comment_"):
                pid = str(data.get("post_id") or "")
                if pid:
                    comments_by_post.setdefault(pid, []).append(dict(data))

        for pid, post in posts_by_id.items():
            cmts = comments_by_post.get(pid) or []
            cmts.sort(key=lambda c: str(c.get("created_at_utc") or ""))
            post["comments"] = cmts

        ordered = list(posts_by_id.values())
        ordered.sort(
            key=lambda p: (1 if p.get("is_pinned") else 0, str(p.get("created_at_utc") or "")),
            reverse=True,
        )
        return ordered

    def create_channel_post(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        title: str,
        body: str,
        tag: str = "Discussione",
        author: str = "",
    ) -> Dict[str, Any]:
        manifest = self.read_group_manifest(group_rec)
        ch = self._find_channel_in_manifest(manifest, channel_id)
        if ch is None:
            raise ValueError("Canale non trovato.")
        if not self.can_write_channel(group_rec, ch, manifest=manifest, author=author):
            raise PermissionError("Solo gli Amministratori possono pubblicare in questo canale.")
        clean_title = (title or "").strip()
        clean_body = (body or "").strip()
        if not clean_title and not clean_body:
            raise ValueError("Inserisci un titolo o un testo per il post.")
        ident = self._current_author_identity(author)
        now_dt = _utc_now()
        now_iso = _utc_iso(now_dt)
        post_id = uuid.uuid4().hex[:10]
        fn = f"post_{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{post_id}.json"
        payload: Dict[str, Any] = {
            "id": post_id,
            "channel_id": channel_id,
            "title": clean_title or "Post senza titolo",
            "body": clean_body,
            "tag": (tag or "Discussione").strip() or "Discussione",
            "author_name": ident["name"],
            "author_email": ident["email"],
            "created_at_utc": now_iso,
            "updated_at_utc": now_iso,
            "is_pinned": False,
        }
        self._write_channel_json(group_rec, channel_id, fn, payload, interactive=True)
        self._touch_channel_activity(group_rec, channel_id, now_iso)
        payload["comments"] = []
        payload["_filename"] = fn
        return payload

    def add_post_comment(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        post_id: str,
        body: str,
        author: str = "",
    ) -> Dict[str, Any]:
        clean_body = (body or "").strip()
        if not clean_body:
            raise ValueError("Inserisci un commento.")
        ident = self._current_author_identity(author)
        now_dt = _utc_now()
        now_iso = _utc_iso(now_dt)
        cid = uuid.uuid4().hex[:8]
        fn = f"comment_{sanitize_filename(post_id)}_{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{cid}.json"
        payload = {
            "id": cid,
            "post_id": post_id,
            "channel_id": channel_id,
            "body": clean_body,
            "author_name": ident["name"],
            "author_email": ident["email"],
            "created_at_utc": now_iso,
        }
        self._write_channel_json(group_rec, channel_id, fn, payload, interactive=True)
        self._touch_channel_activity(group_rec, channel_id, now_iso)
        return payload

    def toggle_pin_post(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        post_id: str,
        author: str = "",
    ) -> Dict[str, Any]:
        manifest = self.read_group_manifest(group_rec)
        if not self.is_admin(group_rec, manifest, author=author):
            raise PermissionError("Solo un Amministratore può fissare un post.")
        for fn, data in self._list_channel_jsons(group_rec, channel_id, prefix="post_", interactive=True):
            if str(data.get("id") or os.path.splitext(fn)[0]) == post_id:
                updated = dict(data)
                updated["is_pinned"] = not bool(data.get("is_pinned"))
                updated["updated_at_utc"] = _utc_iso()
                self._write_channel_json(group_rec, channel_id, fn, updated, interactive=True)
                return updated
        raise ValueError("Post non trovato.")

    def edit_channel_post(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        post_id: str,
        title: str,
        body: str,
        tag: str = "Discussione",
        author: str = "",
    ) -> Dict[str, Any]:
        """Modifica titolo, testo o tag di un post esistente (autore o admin), preservando i commenti."""
        manifest = self.read_group_manifest(group_rec)
        entries = self._list_channel_jsons(group_rec, channel_id, interactive=True)
        target_fn = ""
        target_data: Optional[Dict[str, Any]] = None
        for fn, data in entries:
            if fn.startswith("post_") and str(data.get("id") or os.path.splitext(fn)[0]) == post_id:
                target_fn = fn
                target_data = data
                break
        if target_data is None:
            raise ValueError("Post non trovato.")

        ident = self._current_author_identity(author)
        is_adm = self.is_admin(group_rec, manifest, author=author)
        entry_email = (target_data.get("author_email") or "").strip().lower()
        entry_name = (target_data.get("author_name") or "").strip().lower()
        cur_email = (ident.get("email") or "").strip().lower()
        cur_name = (ident.get("name") or "").strip().lower()
        is_owner = bool(
            (cur_email and entry_email and cur_email == entry_email)
            or (cur_name and entry_name and cur_name == entry_name)
        )
        if not (is_adm or is_owner):
            raise PermissionError("Puoi modificare solo i tuoi post o essere Amministratore.")

        clean_title = (title or "").strip()
        clean_body = (body or "").strip()
        if not clean_title and not clean_body:
            raise ValueError("Inserisci un titolo o un testo per il post.")

        now_iso = _utc_iso()
        updated = dict(target_data)
        updated["title"] = clean_title or "Post senza titolo"
        updated["body"] = clean_body
        updated["tag"] = (tag or updated.get("tag") or "Discussione").strip() or "Discussione"
        updated["updated_at_utc"] = now_iso
        updated["edited_at_utc"] = now_iso
        updated["edited_by"] = ident["name"]
        self._write_channel_json(group_rec, channel_id, target_fn, updated, interactive=True)
        self._touch_channel_activity(group_rec, channel_id, now_iso)

        safe_pid = sanitize_filename(post_id)
        comments: List[Dict[str, Any]] = []
        for fn, data in entries:
            if fn.startswith(f"comment_{safe_pid}_") or (fn.startswith("comment_") and str(data.get("post_id") or "") == post_id):
                comments.append(dict(data))
        comments.sort(key=lambda c: c.get("created_at_utc") or "")
        updated["comments"] = comments
        updated["_filename"] = target_fn
        return updated

    def delete_channel_post(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        post_id: str,
        author: str = "",
    ) -> bool:
        manifest = self.read_group_manifest(group_rec)
        entries = self._list_channel_jsons(group_rec, channel_id, interactive=True)
        target_fn = ""
        target_data: Optional[Dict[str, Any]] = None
        for fn, data in entries:
            if fn.startswith("post_") and str(data.get("id") or os.path.splitext(fn)[0]) == post_id:
                target_fn = fn
                target_data = data
                break
        if target_data is None:
            return False
        if not self._can_delete_channel_entry(group_rec, manifest, target_data, author=author):
            raise PermissionError("Non hai il permesso di eliminare questo post.")
        self._delete_channel_json(group_rec, channel_id, target_fn, interactive=True)
        safe_pid = sanitize_filename(post_id)
        for fn, data in entries:
            if fn.startswith(f"comment_{safe_pid}_") or (fn.startswith("comment_") and str(data.get("post_id") or "") == post_id):
                self._delete_channel_json(group_rec, channel_id, fn, interactive=True)
        return True

    # ------------------------------------------------------------------
    # CANALE ORARI & SCADENZE (schedule)
    # ------------------------------------------------------------------
    def list_channel_schedule(self, group_rec: Dict[str, Any], channel_id: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for fn, data in self._list_channel_jsons(group_rec, channel_id, prefix="sched_", interactive=False):
            obj = dict(data)
            obj["id"] = str(obj.get("id") or os.path.splitext(fn)[0])
            obj["_filename"] = fn
            items.append(obj)
        items.sort(
            key=lambda x: (
                0 if x.get("entry_type") == "recurring" else 1,
                int(x.get("weekday", 0)) if x.get("entry_type") == "recurring" else 99,
                str(x.get("date_str") or "9999-99-99"),
                str(x.get("start_time") or "09:00"),
            )
        )
        return items

    def add_schedule_item(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        title: str,
        entry_type: str = "recurring",
        weekday: int = 0,
        date_str: str = "",
        start_time: str = "09:00",
        duration_minutes: int = 60,
        location: str = "",
        notes: str = "",
        author: str = "",
    ) -> Dict[str, Any]:
        manifest = self.read_group_manifest(group_rec)
        ch = self._find_channel_in_manifest(manifest, channel_id)
        if ch is None:
            raise ValueError("Canale non trovato.")
        if not self.can_write_channel(group_rec, ch, manifest=manifest, author=author):
            raise PermissionError("Solo gli Amministratori possono aggiungere orari in questo canale.")
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Inserisci un titolo per l'impegno o la lezione.")
        etype = "deadline" if (entry_type or "").strip().lower() == "deadline" else "recurring"
        ident = self._current_author_identity(author)
        now_dt = _utc_now()
        now_iso = _utc_iso(now_dt)
        iid = uuid.uuid4().hex[:10]
        fn = f"sched_{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{iid}.json"
        payload = {
            "id": iid,
            "channel_id": channel_id,
            "title": clean_title,
            "entry_type": etype,
            "weekday": max(0, min(6, int(weekday or 0))),
            "date_str": (date_str or "").strip(),
            "start_time": (start_time or "09:00").strip(),
            "duration_minutes": max(15, min(720, int(duration_minutes or 60))),
            "location": (location or "").strip(),
            "notes": (notes or "").strip(),
            "author_name": ident["name"],
            "author_email": ident["email"],
            "created_at_utc": now_iso,
        }
        self._write_channel_json(group_rec, channel_id, fn, payload, interactive=True)
        self._touch_channel_activity(group_rec, channel_id, now_iso)
        payload["_filename"] = fn
        return payload

    def delete_schedule_item(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        item_id: str,
        author: str = "",
    ) -> bool:
        manifest = self.read_group_manifest(group_rec)
        for fn, data in self._list_channel_jsons(group_rec, channel_id, prefix="sched_", interactive=True):
            if str(data.get("id") or os.path.splitext(fn)[0]) == item_id:
                if not self._can_delete_channel_entry(group_rec, manifest, data, author=author):
                    raise PermissionError("Non hai il permesso di eliminare questa voce.")
                return self._delete_channel_json(group_rec, channel_id, fn, interactive=True)
        return False

    # ------------------------------------------------------------------
    # CANALE FONTI & MATERIALI (resources)
    # ------------------------------------------------------------------
    def list_channel_resources(self, group_rec: Dict[str, Any], channel_id: str) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for fn, data in self._list_channel_jsons(group_rec, channel_id, prefix="res_", interactive=False):
            obj = dict(data)
            obj["id"] = str(obj.get("id") or os.path.splitext(fn)[0])
            obj["_filename"] = fn
            items.append(obj)
        items.sort(key=lambda x: str(x.get("created_at_utc") or ""), reverse=True)
        return items

    def add_resource_item(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        title: str,
        url: str,
        category: str = "Link Web",
        description: str = "",
        author: str = "",
    ) -> Dict[str, Any]:
        manifest = self.read_group_manifest(group_rec)
        ch = self._find_channel_in_manifest(manifest, channel_id)
        if ch is None:
            raise ValueError("Canale non trovato.")
        if not self.can_write_channel(group_rec, ch, manifest=manifest, author=author):
            raise PermissionError("Solo gli Amministratori possono aggiungere fonti in questo canale.")
        clean_title = (title or "").strip()
        clean_url = (url or "").strip()
        if not clean_title and not clean_url:
            raise ValueError("Inserisci un titolo o un link/percorso per la fonte.")
        ident = self._current_author_identity(author)
        now_dt = _utc_now()
        now_iso = _utc_iso(now_dt)
        rid = uuid.uuid4().hex[:10]
        fn = f"res_{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{rid}.json"
        payload = {
            "id": rid,
            "channel_id": channel_id,
            "title": clean_title or clean_url,
            "url": clean_url,
            "category": (category or "Link Web").strip() or "Link Web",
            "description": (description or "").strip(),
            "author_name": ident["name"],
            "author_email": ident["email"],
            "created_at_utc": now_iso,
        }
        self._write_channel_json(group_rec, channel_id, fn, payload, interactive=True)
        self._touch_channel_activity(group_rec, channel_id, now_iso)
        payload["_filename"] = fn
        return payload

    def delete_resource_item(
        self,
        group_rec: Dict[str, Any],
        channel_id: str,
        item_id: str,
        author: str = "",
    ) -> bool:
        manifest = self.read_group_manifest(group_rec)
        for fn, data in self._list_channel_jsons(group_rec, channel_id, prefix="res_", interactive=True):
            if str(data.get("id") or os.path.splitext(fn)[0]) == item_id:
                if not self._can_delete_channel_entry(group_rec, manifest, data, author=author):
                    raise PermissionError("Non hai il permesso di eliminare questa fonte.")
                return self._delete_channel_json(group_rec, channel_id, fn, interactive=True)
        return False

    def list_group_notes(self, group_rec: Dict[str, Any], current_author: str = "") -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        author_norm = (current_author or "").strip()
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath:
            if not os.path.isdir(lpath):
                return []
            for entry in sorted(os.listdir(lpath)):
                if entry.startswith("."):
                    continue
                full_subj = os.path.join(lpath, entry)
                if not os.path.isdir(full_subj):
                    continue
                files = os.listdir(full_subj)
                locks: Dict[str, Dict[str, Any]] = {}
                for fn in files:
                    if fn.endswith(".md.lock"):
                        try:
                            with open(os.path.join(full_subj, fn), "r", encoding="utf-8") as lf:
                                ld = json.load(lf)
                            if self._is_lock_valid(ld):
                                locks[fn[:-5]] = ld
                        except Exception:
                            pass
                for fn in sorted(files):
                    if fn.endswith(".md"):
                        full_md = os.path.join(full_subj, fn)
                        try:
                            mtime = datetime.fromtimestamp(os.path.getmtime(full_md), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        except Exception:
                            mtime = ""
                        lock_d = locks.get(fn)
                        lock_auth = (lock_d.get("author") or "").strip() if lock_d else ""
                        results.append({
                            "subject": entry,
                            "filename": fn,
                            "rel_path": f"{entry}/{fn}",
                            "title": os.path.splitext(fn)[0].replace("_", " "),
                            "local_path": full_md,
                            "file_id": "",
                            "modified_at": mtime,
                            "lock_info": lock_d,
                            "lock_author": lock_auth,
                            "locked_by_other": bool(lock_d and lock_auth != author_norm),
                            "locked_by_me": bool(lock_d and lock_auth == author_norm),
                        })
            return results

        fid = (group_rec.get("drive_folder_id") or "").strip()
        service = self.get_drive_service(interactive=False)
        if not service or not fid:
            return []
        folders_resp = (
            service.files()
            .list(
                q=f"'{_escape_drive_q(fid)}' in parents and mimeType = '{_DRIVE_FOLDER_MIME}' and trashed = false",
                fields="files(id,name)",
                pageSize=50,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        for folder in folders_resp.get("files") or []:
            fname = folder["name"]
            if fname.startswith("."):
                continue
            files_resp = (
                service.files()
                .list(
                    q=f"'{_escape_drive_q(folder['id'])}' in parents and trashed = false",
                    fields="files(id,name,modifiedTime)",
                    pageSize=100,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            f_list = files_resp.get("files") or []
            locks: Dict[str, Any] = {}
            for item in f_list:
                if item["name"].endswith(".md.lock"):
                    try:
                        ld = json.loads(self._download_drive_text(service, item["id"]))
                        if self._is_lock_valid(ld):
                            locks[item["name"][:-5]] = ld
                    except Exception:
                        pass
            for item in f_list:
                if item["name"].endswith(".md"):
                    lock_d = locks.get(item["name"])
                    lock_auth = (lock_d.get("author") or "").strip() if lock_d else ""
                    results.append({
                        "subject": fname,
                        "filename": item["name"],
                        "rel_path": f"{fname}/{item['name']}",
                        "title": os.path.splitext(item["name"])[0].replace("_", " "),
                        "local_path": "",
                        "file_id": item["id"],
                        "modified_at": item.get("modifiedTime") or "",
                        "lock_info": lock_d,
                        "lock_author": lock_auth,
                        "locked_by_other": bool(lock_d and lock_auth != author_norm),
                        "locked_by_me": bool(lock_d and lock_auth == author_norm),
                    })
        return results

    def get_group_board_data(self, group_rec: Dict[str, Any], current_author: str = "") -> Dict[str, Any]:
        """Restituisce riepilogo completo per la Bacheca & Stato Sbobine del gruppo."""
        manifest = self.read_group_manifest(group_rec)
        notes = self.list_group_notes(group_rec, current_author=current_author)
        notes_meta = manifest.get("notes_meta") if isinstance(manifest.get("notes_meta"), dict) else {}
        for n in notes:
            rel = n.get("rel_path") or f"{n.get('subject')}/{n.get('filename')}"
            m = notes_meta.get(rel) or {}
            # Per note locali, leggi anche eventuale frontmatter se manca nel manifest
            if not m and n.get("local_path") and os.path.exists(n["local_path"]):
                try:
                    with open(n["local_path"], "r", encoding="utf-8") as lf:
                        head = lf.read(1200)
                    fm, _ = parse_md_frontmatter(head)
                    m = fm
                except Exception:
                    pass
            for k in _AUTHOR_META_KEYS:
                if m.get(k) and not n.get(k):
                    n[k] = m[k]
            n["status"] = m.get("status") or NOTE_STATUS_PUBLISHED
            n["maintenance_by_name"] = m.get("maintenance_by_name") or ""
            n["maintenance_at_utc"] = m.get("maintenance_at_utc") or ""
            n["maintenance_reason"] = m.get("maintenance_reason") or ""
            n["can_delete"] = self.can_delete_note(group_rec, note_meta=n, manifest=manifest, author=current_author)
        subj_set = set(manifest.get("subjects") or [])
        for n in notes:
            if n.get("subject"):
                subj_set.add(n["subject"])
        lpath = (group_rec.get("local_fallback_path") or "").strip()
        if lpath and os.path.isdir(lpath):
            for entry in os.listdir(lpath):
                if not entry.startswith(".") and os.path.isdir(os.path.join(lpath, entry)):
                    subj_set.add(entry)
        active_locks = [n for n in notes if n.get("lock_info")]
        ident = self._current_author_identity(current_author)
        cur_role = self.get_member_role(
            manifest,
            email=ident["email"],
            name=ident["name"],
            local_fallback_role=group_rec.get("role") or "user",
        )
        members_detailed = manifest.get("members") or []
        members_names = [
            (m.get("name") or m.get("email") or "Membro") if isinstance(m, dict) else str(m)
            for m in members_detailed
        ]
        return {
            "group_id": group_rec.get("id"),
            "group_name": group_rec.get("group_name") or manifest.get("group_name") or "Gruppo",
            "preset": manifest.get("preset") or DEFAULT_GROUP_PRESET,
            "color": manifest.get("color") or DEFAULT_GROUP_COLOR,
            "mode": "local" if lpath else "drive",
            "source": lpath or (group_rec.get("drive_folder_id") or ""),
            "members": members_names,
            "members_detailed": members_detailed,
            "permissions": dict(manifest.get("permissions") or DEFAULT_GROUP_PERMISSIONS),
            "current_user_role": cur_role,
            "is_admin": (cur_role == "admin"),
            "can_set_maintenance": self.can_set_maintenance(group_rec, manifest=manifest, author=current_author),
            "subjects": sorted(subj_set) or ["Generale"],
            "categories": list(manifest.get("categories") or []),
            "channels": list(manifest.get("channels") or []),
            "notes": notes,
            "active_locks": active_locks,
            "updated_at_utc": manifest.get("updated_at_utc") or "",
        }

    def download_note(self, group_rec: Dict[str, Any], note_item: Dict[str, Any]) -> Tuple[str, str]:
        title = note_item.get("title") or "Nota Gruppo"
        local_p = note_item.get("local_path") or ""
        raw_md = ""
        if local_p and os.path.exists(local_p):
            with open(local_p, "r", encoding="utf-8") as f:
                raw_md = f.read()
        else:
            file_id = note_item.get("file_id") or ""
            service = self.get_drive_service(interactive=True)
            if not service or not file_id:
                raise RuntimeError("Impossibile scaricare la nota dal gruppo.")
            raw_md = self._download_drive_text(service, file_id)
        fm, body = parse_md_frontmatter(raw_md)
        for k in _AUTHOR_META_KEYS:
            if fm.get(k):
                note_item[k] = fm[k]
        return (title, body)


class GroupSidebarStateManager:
    """Gestore locale (per-utente, su SQLite) dello stato Smart Accordion della sidebar gruppi."""

    SETTINGS_KEY = "flowgroups_sidebar_state"
    MAX_EXPANDED_NON_GENERAL = 2
    AUTO_COLLAPSE_INACTIVE_DAYS = 10

    def __init__(
        self,
        storage_getter: Optional[Callable[[str, str], str]] = None,
        storage_setter: Optional[Callable[[str, str], None]] = None,
    ):
        self._getter = storage_getter or (lambda k, d="": db.get_setting(k, d))
        self._setter = storage_setter or (lambda k, v: db.set_setting(k, v))

    def _load_all(self) -> Dict[str, Any]:
        try:
            raw = self._getter(self.SETTINGS_KEY, "") or ""
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {}

    def _save_all(self, data: Dict[str, Any]) -> None:
        try:
            self._setter(self.SETTINGS_KEY, json.dumps(data, ensure_ascii=False))
        except Exception:
            pass

    def get_group_state(self, group_id: int) -> Dict[str, Any]:
        all_s = self._load_all()
        gkey = str(int(group_id))
        gs = all_s.get(gkey)
        if not isinstance(gs, dict):
            gs = {}
        return {
            "expanded": list(gs.get("expanded") or []),
            "collapsed_general": list(gs.get("collapsed_general") or []),
            "pinned": list(gs.get("pinned") or []),
            "last_opened": dict(gs.get("last_opened") or {}),
            "last_seen_utc": dict(gs.get("last_seen_utc") or {}),
        }

    def _save_group_state(self, group_id: int, gs: Dict[str, Any]) -> None:
        all_s = self._load_all()
        all_s[str(int(group_id))] = gs
        self._save_all(all_s)

    def is_pinned(self, group_id: int, category_id: str) -> bool:
        gs = self.get_group_state(group_id)
        return category_id in gs["pinned"]

    def is_expanded(self, group_id: int, category_id: str, is_general: bool) -> bool:
        gs = self.get_group_state(group_id)
        if is_general:
            return category_id not in gs["collapsed_general"]
        return category_id in gs["expanded"] or category_id in gs["pinned"]

    def toggle_pin_category(self, group_id: int, category_id: str) -> bool:
        gs = self.get_group_state(group_id)
        pinned = list(gs["pinned"])
        if category_id in pinned:
            pinned.remove(category_id)
            now_pinned = False
        else:
            pinned.append(category_id)
            if category_id not in gs["expanded"]:
                gs["expanded"].append(category_id)
            gs["last_opened"][category_id] = _utc_iso()
            now_pinned = True
        gs["pinned"] = pinned
        self._save_group_state(group_id, gs)
        return now_pinned

    def prune_stale_categories(
        self,
        group_id: int,
        categories: List[Dict[str, Any]],
        now_dt: Optional[datetime] = None,
    ) -> List[str]:
        now = now_dt or _utc_now()
        gs = self.get_group_state(group_id)
        cat_map = {str(c.get("id")): c for c in (categories or []) if isinstance(c, dict)}
        pinned_set = set(gs["pinned"])
        kept: List[str] = []
        collapsed: List[str] = []
        changed = False

        for cid in gs["expanded"]:
            c_meta = cat_map.get(cid)
            if c_meta is None:
                changed = True
                continue
            if c_meta.get("is_general") or cid in pinned_set:
                kept.append(cid)
                continue
            opened_dt = _parse_utc_iso(str(gs["last_opened"].get(cid) or ""))
            if opened_dt is not None and (now - opened_dt) >= timedelta(days=self.AUTO_COLLAPSE_INACTIVE_DAYS):
                collapsed.append(cid)
                changed = True
            else:
                kept.append(cid)

        if changed:
            gs["expanded"] = kept
            self._save_group_state(group_id, gs)
        return collapsed

    def on_category_expanded(
        self,
        group_id: int,
        category_id: str,
        categories: List[Dict[str, Any]],
        now_dt: Optional[datetime] = None,
    ) -> List[str]:
        now = now_dt or _utc_now()
        now_iso = _utc_iso(now)
        gs = self.get_group_state(group_id)
        cat_map = {str(c.get("id")): c for c in (categories or []) if isinstance(c, dict)}
        c_meta = cat_map.get(category_id) or {}

        gs["last_opened"][category_id] = now_iso
        gs["last_seen_utc"][category_id] = now_iso

        if c_meta.get("is_general"):
            if category_id in gs["collapsed_general"]:
                gs["collapsed_general"].remove(category_id)
            self._save_group_state(group_id, gs)
            return []

        if category_id not in gs["expanded"]:
            gs["expanded"].append(category_id)

        pinned_set = set(gs["pinned"])
        active_lru_candidates = [
            cid
            for cid in gs["expanded"]
            if cid != category_id
            and cid not in pinned_set
            and not bool((cat_map.get(cid) or {}).get("is_general"))
        ]
        # Conta anche category_id se non è pinnata
        non_general_open = [
            cid
            for cid in gs["expanded"]
            if cid not in pinned_set and not bool((cat_map.get(cid) or {}).get("is_general"))
        ]
        evicted: List[str] = []
        if len(non_general_open) > self.MAX_EXPANDED_NON_GENERAL:
            active_lru_candidates.sort(key=lambda cid: str(gs["last_opened"].get(cid) or ""))
            need_drop = len(non_general_open) - self.MAX_EXPANDED_NON_GENERAL
            for cid in active_lru_candidates[:need_drop]:
                if cid in gs["expanded"]:
                    gs["expanded"].remove(cid)
                    evicted.append(cid)

        self._save_group_state(group_id, gs)
        return evicted

    def on_category_collapsed(
        self,
        group_id: int,
        category_id: str,
        is_general: bool = False,
    ) -> None:
        gs = self.get_group_state(group_id)
        if is_general:
            if category_id not in gs["collapsed_general"]:
                gs["collapsed_general"].append(category_id)
        else:
            if category_id in gs["expanded"]:
                gs["expanded"].remove(category_id)
        self._save_group_state(group_id, gs)

    def mark_seen(
        self,
        group_id: int,
        category_id: str,
        channel_id: str = "",
        now_dt: Optional[datetime] = None,
    ) -> None:
        now_iso = _utc_iso(now_dt or _utc_now())
        gs = self.get_group_state(group_id)
        if category_id:
            gs["last_seen_utc"][category_id] = now_iso
        if channel_id:
            gs["last_seen_utc"][f"ch:{channel_id}"] = now_iso
        self._save_group_state(group_id, gs)

    def has_unseen_activity(
        self,
        group_id: int,
        category_id: str,
        latest_activity_utc: str,
    ) -> bool:
        latest_dt = _parse_utc_iso(latest_activity_utc or "")
        if latest_dt is None:
            return False
        gs = self.get_group_state(group_id)
        seen_dt = _parse_utc_iso(str(gs["last_seen_utc"].get(category_id) or ""))
        if seen_dt is None:
            return True
        return latest_dt > seen_dt


flow_groups = FlowGroupsManager()
group_sidebar_state = GroupSidebarStateManager()
