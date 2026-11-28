"""
core/social_sync.py
Client REST Supabase per Account Utente (@username), Amicizie e Invio Note In-App.
Utilizza `requests` sulle API ufficiali Auth, PostgREST e Storage di Supabase,
con persistenza sicura di configurazione e sessione in `flow_hub.db`.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import requests

from core.app_config import PWA_PUBLIC_URL, get_default_supabase_config
from core.note_bundle import export_note_bundle_bytes, import_note_bundle

_SETTING_URL = "supabase_url"
_SETTING_ANON_KEY = "supabase_anon_key"
_SETTING_SESSION = "social_session_json"

_DEFAULT_AVATAR_COLORS = (
    "#38BDF8",
    "#818CF8",
    "#34D399",
    "#F472B6",
    "#FBBF24",
    "#A78BFA",
)


def _db():
    from database import db

    return db


def normalize_username(raw: str) -> str:
    clean = re.sub(r"[^a-z0-9_.-]+", "", (raw or "").strip().lower().lstrip("@"))
    return clean[:32]


class SocialSyncError(RuntimeError):
    """Errore leggibile da mostrare all'utente per operazioni Account / Supabase."""


class SocialSyncClient:
    """Client thread-safe per autenticazione, amicizie e scambio pacchetti .flownote su Supabase."""

    def __init__(self, timeout_s: float = 15.0):
        self._lock = threading.RLock()
        self._timeout = float(timeout_s)
        self._session_cache: Optional[Dict[str, Any]] = None

    # -----------------------------------------------------------------
    # CONFIGURAZIONE & SESSIONE
    # -----------------------------------------------------------------
    def get_config(self) -> Dict[str, str]:
        d = _db()
        defaults = get_default_supabase_config()
        url = (d.get_setting(_SETTING_URL, "") or "").strip().rstrip("/") or defaults["url"]
        key = (d.get_setting(_SETTING_ANON_KEY, "") or "").strip() or defaults["anon_key"]
        return {"url": url, "anon_key": key}

    def has_builtin_defaults(self) -> bool:
        defaults = get_default_supabase_config()
        return bool(defaults["url"].startswith("http") and len(defaults["anon_key"]) >= 16)

    def using_default_config(self) -> bool:
        d = _db()
        db_url = (d.get_setting(_SETTING_URL, "") or "").strip()
        db_key = (d.get_setting(_SETTING_ANON_KEY, "") or "").strip()
        return (not db_url or not db_key) and self.has_builtin_defaults()

    def save_config(self, url: str, anon_key: str):
        d = _db()
        clean_url = (url or "").strip().rstrip("/")
        clean_key = (anon_key or "").strip()
        d.set_setting(_SETTING_URL, clean_url)
        d.set_setting(_SETTING_ANON_KEY, clean_key)

    def is_configured(self) -> bool:
        cfg = self.get_config()
        return bool(cfg["url"].startswith("http") and len(cfg["anon_key"]) >= 16)

    def _load_session(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            if self._session_cache is not None:
                return dict(self._session_cache)
            raw = (_db().get_setting(_SETTING_SESSION, "") or "").strip()
            if not raw:
                return None
            try:
                data = json.loads(raw)
                if isinstance(data, dict) and data.get("access_token") and data.get("user_id"):
                    self._session_cache = data
                    return dict(data)
            except Exception:
                pass
            return None

    def _save_session(self, data: Optional[Dict[str, Any]]):
        with self._lock:
            self._session_cache = dict(data) if data else None
            _db().set_setting(
                _SETTING_SESSION,
                json.dumps(data, ensure_ascii=False) if data else "",
            )

    def is_authenticated(self) -> bool:
        return self.is_configured() and self._load_session() is not None

    def current_user(self) -> Optional[Dict[str, Any]]:
        sess = self._load_session()
        if not sess:
            return None
        return {
            "user_id": sess.get("user_id", ""),
            "email": sess.get("email", ""),
            "username": sess.get("username", ""),
            "display_name": sess.get("display_name", "") or sess.get("username", ""),
            "avatar_color": sess.get("avatar_color", "#38BDF8"),
        }

    def _headers(self, token: Optional[str] = None, content_type: Optional[str] = "application/json") -> Dict[str, str]:
        cfg = self.get_config()
        anon = cfg["anon_key"]
        h = {"apikey": anon}
        if token:
            h["Authorization"] = f"Bearer {token}"
        elif anon.startswith("eyJ"):
            h["Authorization"] = f"Bearer {anon}"
        if content_type:
            h["Content-Type"] = content_type
        return h

    def _extract_error(self, resp: requests.Response) -> str:
        try:
            j = resp.json()
            if isinstance(j, dict):
                return str(
                    j.get("msg")
                    or j.get("error_description")
                    or j.get("message")
                    or j.get("error")
                    or resp.text
                ).strip()
        except Exception:
            pass
        return (resp.text or f"HTTP {resp.status_code}").strip()

    def test_connection(self) -> Tuple[bool, str]:
        cfg = self.get_config()
        if not self.is_configured():
            return False, "Inserisci URL Supabase e Anon Key prima di testare."
        try:
            r = requests.get(
                f"{cfg['url']}/auth/v1/settings",
                headers=self._headers(),
                timeout=self._timeout,
            )
            if r.status_code < 400:
                return True, "Connessione a Supabase riuscita!"
            return False, f"Risposta Supabase {r.status_code}: {self._extract_error(r)}"
        except Exception as exc:
            return False, f"Errore di rete verso Supabase: {exc}"

    def _ensure_valid_token(self) -> str:
        sess = self._load_session()
        if not sess:
            raise SocialSyncError("Sessione non attiva: accedi con il tuo account FlowLocal.")
        exp = float(sess.get("expires_at") or 0)
        if exp > 0 and time.time() >= (exp - 60):
            if not self.refresh_session():
                raise SocialSyncError("Sessione scaduta: effettua nuovamente l'accesso.")
            sess = self._load_session() or {}
        return str(sess.get("access_token") or "")

    def _request_rest(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Any = None,
        extra_headers: Optional[Dict[str, str]] = None,
        retry_refresh: bool = True,
    ) -> requests.Response:
        cfg = self.get_config()
        token = self._ensure_valid_token()
        headers = self._headers(token=token)
        if extra_headers:
            headers.update(extra_headers)
        url = f"{cfg['url']}/rest/v1/{path.lstrip('/')}"
        resp = requests.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json_body,
            timeout=self._timeout,
        )
        if resp.status_code == 401 and retry_refresh:
            if self.refresh_session():
                return self._request_rest(
                    method,
                    path,
                    params=params,
                    json_body=json_body,
                    extra_headers=extra_headers,
                    retry_refresh=False,
                )
        return resp

    # -----------------------------------------------------------------
    # AUTENTICAZIONE & PROFILO
    # -----------------------------------------------------------------
    def refresh_session(self) -> bool:
        sess = self._load_session()
        if not sess or not sess.get("refresh_token") or not self.is_configured():
            return False
        cfg = self.get_config()
        try:
            r = requests.post(
                f"{cfg['url']}/auth/v1/token",
                params={"grant_type": "refresh_token"},
                headers=self._headers(),
                json={"refresh_token": sess["refresh_token"]},
                timeout=self._timeout,
            )
            if r.status_code >= 400:
                return False
            data = r.json()
            user_obj = data.get("user") or {}
            sess["access_token"] = data.get("access_token") or sess.get("access_token")
            sess["refresh_token"] = data.get("refresh_token") or sess.get("refresh_token")
            expires_in = int(data.get("expires_in") or 3600)
            sess["expires_at"] = int(time.time()) + expires_in
            if user_obj.get("email"):
                sess["email"] = user_obj["email"]
            self._save_session(sess)
            return True
        except Exception:
            return False

    def sign_up(
        self,
        email: str,
        password: str,
        username: str,
        display_name: str = "",
    ) -> Dict[str, Any]:
        if not self.is_configured():
            raise SocialSyncError("Configura prima URL e Anon Key di Supabase.")
        clean_email = (email or "").strip().lower()
        clean_user = normalize_username(username)
        clean_disp = (display_name or clean_user).strip() or clean_user
        if not clean_email or "@" not in clean_email:
            raise SocialSyncError("Inserisci un indirizzo email valido.")
        if len(password or "") < 6:
            raise SocialSyncError("La password deve avere almeno 6 caratteri.")
        if len(clean_user) < 3:
            raise SocialSyncError("Lo @username deve avere almeno 3 caratteri (a-z, 0-9, ., _, -).")

        cfg = self.get_config()
        avatar_col = _DEFAULT_AVATAR_COLORS[abs(hash(clean_user)) % len(_DEFAULT_AVATAR_COLORS)]
        r = requests.post(
            f"{cfg['url']}/auth/v1/signup",
            params={"redirect_to": PWA_PUBLIC_URL},
            headers=self._headers(),
            json={
                "email": clean_email,
                "password": password,
                "data": {"username": clean_user, "display_name": clean_disp},
            },
            timeout=self._timeout,
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Registrazione fallita: {self._extract_error(r)}")

        data = r.json()
        user_obj = data.get("user") or data
        user_id = str(user_obj.get("id") or "")
        access_token = str(data.get("access_token") or "")
        if not access_token:
            return {
                "email_confirmation_required": True,
                "email": clean_email,
                "username": clean_user,
            }

        expires_in = int(data.get("expires_in") or 3600)
        sess = {
            "user_id": user_id,
            "email": clean_email,
            "username": clean_user,
            "display_name": clean_disp,
            "avatar_color": avatar_col,
            "access_token": access_token,
            "refresh_token": str(data.get("refresh_token") or ""),
            "expires_at": int(time.time()) + expires_in,
        }
        self._save_session(sess)
        self._upsert_own_profile(clean_user, clean_disp, avatar_col)
        return {"email_confirmation_required": False, "user": self.current_user()}

    def sign_in(
        self,
        email: str,
        password: str,
        fallback_username: str = "",
        fallback_display_name: str = "",
    ) -> Dict[str, Any]:
        if not self.is_configured():
            raise SocialSyncError("Configura prima URL e Anon Key di Supabase.")
        clean_email = (email or "").strip().lower()
        if not clean_email or not password:
            raise SocialSyncError("Inserisci email e password.")
        cfg = self.get_config()
        r = requests.post(
            f"{cfg['url']}/auth/v1/token",
            params={"grant_type": "password"},
            headers=self._headers(),
            json={"email": clean_email, "password": password},
            timeout=self._timeout,
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Accesso fallito: {self._extract_error(r)}")

        data = r.json()
        user_obj = data.get("user") or {}
        meta = user_obj.get("user_metadata") or {}
        user_id = str(user_obj.get("id") or "")
        access_token = str(data.get("access_token") or "")
        expires_in = int(data.get("expires_in") or 3600)

        uname = normalize_username(str(meta.get("username") or fallback_username or clean_email.split("@")[0]))
        if len(uname) < 3:
            uname = f"user_{user_id[:6]}"
        dname = str(meta.get("display_name") or fallback_display_name or uname).strip() or uname
        acol = _DEFAULT_AVATAR_COLORS[abs(hash(uname)) % len(_DEFAULT_AVATAR_COLORS)]

        sess = {
            "user_id": user_id,
            "email": str(user_obj.get("email") or clean_email),
            "username": uname,
            "display_name": dname,
            "avatar_color": acol,
            "access_token": access_token,
            "refresh_token": str(data.get("refresh_token") or ""),
            "expires_at": int(time.time()) + expires_in,
        }
        self._save_session(sess)

        # Sincronizza profilo dalla tabella profiles (o crealo se primo login post-verifica email)
        prof = self._fetch_profile_by_id(user_id)
        if prof is not None:
            sess["username"] = prof.get("username") or uname
            sess["display_name"] = prof.get("display_name") or dname
            sess["avatar_color"] = prof.get("avatar_color") or acol
            self._save_session(sess)
        else:
            self._upsert_own_profile(uname, dname, acol)

        return self.current_user() or {}

    def sign_out(self):
        sess = self._load_session()
        if sess and self.is_configured():
            cfg = self.get_config()
            try:
                requests.post(
                    f"{cfg['url']}/auth/v1/logout",
                    headers=self._headers(token=sess.get("access_token")),
                    timeout=5.0,
                )
            except Exception:
                pass
        self._save_session(None)

    def _fetch_profile_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        r = self._request_rest(
            "GET",
            "profiles",
            params={"id": f"eq.{user_id}", "select": "id,username,display_name,avatar_color,bio"},
        )
        if r.status_code < 400:
            rows = r.json()
            if isinstance(rows, list) and rows:
                return dict(rows[0])
        return None

    def _fetch_profiles_map(self, user_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        clean_ids = sorted({str(u).strip() for u in user_ids if str(u).strip()})
        if not clean_ids:
            return {}
        in_expr = f"({','.join(clean_ids)})"
        r = self._request_rest(
            "GET",
            "profiles",
            params={"id": f"in.{in_expr}", "select": "id,username,display_name,avatar_color"},
        )
        out: Dict[str, Dict[str, Any]] = {}
        if r.status_code < 400:
            for row in r.json() or []:
                out[str(row["id"])] = dict(row)
        return out

    def _upsert_own_profile(self, username: str, display_name: str, avatar_color: str = "#38BDF8"):
        sess = self._load_session()
        if not sess:
            return
        clean_u = normalize_username(username)
        if len(clean_u) < 3:
            raise SocialSyncError("Lo @username deve avere almeno 3 caratteri validi.")
        payload = {
            "id": sess["user_id"],
            "username": clean_u,
            "display_name": (display_name or clean_u).strip(),
            "avatar_color": avatar_color or "#38BDF8",
        }
        r = self._request_rest(
            "POST",
            "profiles",
            params={"on_conflict": "id"},
            json_body=payload,
            extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Salvataggio profilo fallito: {self._extract_error(r)}")
        sess["username"] = clean_u
        sess["display_name"] = payload["display_name"]
        sess["avatar_color"] = payload["avatar_color"]
        self._save_session(sess)

    # -----------------------------------------------------------------
    # RICERCA UTENTI & AMICIZIE
    # -----------------------------------------------------------------
    def search_users(self, query: str) -> List[Dict[str, Any]]:
        q = normalize_username(query)
        if len(q) < 2:
            return []
        me = self.current_user() or {}
        my_id = me.get("user_id", "")
        r = self._request_rest(
            "GET",
            "profiles",
            params={
                "or": f"(username.ilike.*{q}*,display_name.ilike.*{q}*)",
                "select": "id,username,display_name,avatar_color",
                "limit": "20",
            },
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Ricerca utenti fallita: {self._extract_error(r)}")
        rows = [dict(row) for row in (r.json() or []) if str(row.get("id") or "") != my_id]
        return rows

    def list_friendships(self) -> Dict[str, List[Dict[str, Any]]]:
        me = self.current_user()
        if not me:
            return {"friends": [], "incoming": [], "outgoing": []}
        my_id = me["user_id"]
        r = self._request_rest(
            "GET",
            "friendships",
            params={
                "or": f"(requester_id.eq.{my_id},addressee_id.eq.{my_id})",
                "select": "id,requester_id,addressee_id,status,created_at,updated_at",
                "order": "updated_at.desc",
            },
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Caricamento amicizie fallito: {self._extract_error(r)}")
        rows = list(r.json() or [])
        other_ids = []
        for row in rows:
            req_id = str(row.get("requester_id") or "")
            addr_id = str(row.get("addressee_id") or "")
            other_ids.append(addr_id if req_id == my_id else req_id)
        pmap = self._fetch_profiles_map(other_ids)

        friends: List[Dict[str, Any]] = []
        incoming: List[Dict[str, Any]] = []
        outgoing: List[Dict[str, Any]] = []
        for row in rows:
            st = str(row.get("status") or "pending")
            req_id = str(row.get("requester_id") or "")
            addr_id = str(row.get("addressee_id") or "")
            other_id = addr_id if req_id == my_id else req_id
            prof = pmap.get(other_id, {"id": other_id, "username": "utente", "display_name": "Utente", "avatar_color": "#64748B"})
            entry = {
                "friendship_id": row["id"],
                "status": st,
                "other_user_id": other_id,
                "username": prof.get("username") or "utente",
                "display_name": prof.get("display_name") or prof.get("username") or "Utente",
                "avatar_color": prof.get("avatar_color") or "#38BDF8",
                "created_at": row.get("created_at") or "",
            }
            if st == "accepted":
                friends.append(entry)
            elif st == "pending":
                if addr_id == my_id:
                    incoming.append(entry)
                else:
                    outgoing.append(entry)
        return {"friends": friends, "incoming": incoming, "outgoing": outgoing}

    def send_friend_request(self, target_user_id: str) -> Dict[str, Any]:
        me = self.current_user()
        if not me:
            raise SocialSyncError("Devi accedere per inviare richieste di amicizia.")
        r = self._request_rest(
            "POST",
            "friendships",
            json_body={
                "requester_id": me["user_id"],
                "addressee_id": target_user_id,
                "status": "pending",
            },
            extra_headers={"Prefer": "return=representation"},
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Richiesta amicizia fallita: {self._extract_error(r)}")
        rows = r.json()
        return dict(rows[0]) if isinstance(rows, list) and rows else {}

    def respond_friend_request(self, friendship_id: str, accept: bool):
        status = "accepted" if accept else "declined"
        r = self._request_rest(
            "PATCH",
            "friendships",
            params={"id": f"eq.{friendship_id}"},
            json_body={"status": status},
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Aggiornamento richiesta fallito: {self._extract_error(r)}")

    def remove_friend(self, friendship_id: str):
        r = self._request_rest(
            "DELETE",
            "friendships",
            params={"id": f"eq.{friendship_id}"},
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Rimozione amicizia fallita: {self._extract_error(r)}")

    # -----------------------------------------------------------------
    # INVIO & RICEZIONE NOTE IN-APP (PACCHETTI .flownote)
    # -----------------------------------------------------------------
    def send_note_to_friend(
        self,
        recipient_id: str,
        note_dict: Dict[str, Any],
        message: str = "",
    ) -> Dict[str, Any]:
        me = self.current_user()
        if not me:
            raise SocialSyncError("Accedi al tuo account per inviare note a un amico.")

        zip_bytes, stats = export_note_bundle_bytes(
            note_dict,
            sender_username=me.get("username", ""),
            sender_display_name=me.get("display_name", ""),
            message=message,
        )

        cfg = self.get_config()
        token = self._ensure_valid_token()
        storage_path = f"{me['user_id']}/{uuid.uuid4().hex}.flownote"
        uploaded_ok = False
        try:
            up_resp = requests.post(
                f"{cfg['url']}/storage/v1/object/note-bundles/{storage_path}",
                headers={
                    "apikey": cfg["anon_key"],
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/zip",
                },
                data=zip_bytes,
                timeout=max(20.0, self._timeout),
            )
            uploaded_ok = up_resp.status_code < 300
        except Exception:
            uploaded_ok = False

        bundle_b64 = ""
        if not uploaded_ok:
            if len(zip_bytes) > 4_000_000:
                raise SocialSyncError(
                    "Impossibile caricare il pacchetto su Supabase Storage (bucket note-bundles mancante o limite 4MB superato)."
                )
            storage_path = ""
            bundle_b64 = base64.b64encode(zip_bytes).decode("ascii")

        manifest = stats.get("manifest") or {}
        r = self._request_rest(
            "POST",
            "shared_notes",
            json_body={
                "sender_id": me["user_id"],
                "recipient_id": recipient_id,
                "note_title": manifest.get("title") or "Nota condivisa",
                "subject": manifest.get("subject") or "Generale",
                "topic": manifest.get("topic") or "Generale",
                "note_type": manifest.get("note_type") or "appunto",
                "message": (message or "").strip(),
                "preview_text": stats.get("preview_text") or "",
                "media_count": int(stats.get("media_count") or 0),
                "attachment_count": int(stats.get("attachment_count") or 0),
                "bundle_storage_path": storage_path,
                "bundle_b64": bundle_b64,
            },
            extra_headers={"Prefer": "return=representation"},
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Invio nota fallito (verifica amicizia accettata): {self._extract_error(r)}")
        rows = r.json()
        return dict(rows[0]) if isinstance(rows, list) and rows else {}

    def _list_shared_notes(self, direction: str = "inbox") -> List[Dict[str, Any]]:
        me = self.current_user()
        if not me:
            return []
        col = "recipient_id" if direction == "inbox" else "sender_id"
        other_col = "sender_id" if direction == "inbox" else "recipient_id"
        r = self._request_rest(
            "GET",
            "shared_notes",
            params={
                col: f"eq.{me['user_id']}",
                "select": (
                    "id,sender_id,recipient_id,note_title,subject,topic,note_type,message,"
                    "preview_text,media_count,attachment_count,bundle_storage_path,bundle_b64,"
                    "is_read,imported_locally,created_at"
                ),
                "order": "created_at.desc",
                "limit": "60",
            },
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Caricamento note condivise fallito: {self._extract_error(r)}")
        rows = list(r.json() or [])
        other_ids = [str(row.get(other_col) or "") for row in rows]
        pmap = self._fetch_profiles_map(other_ids)
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            oid = str(row.get(other_col) or "")
            prof = pmap.get(oid, {"username": "utente", "display_name": "Utente", "avatar_color": "#38BDF8"})
            item["peer_username"] = prof.get("username") or "utente"
            item["peer_display_name"] = prof.get("display_name") or prof.get("username") or "Utente"
            item["peer_avatar_color"] = prof.get("avatar_color") or "#38BDF8"
            out.append(item)
        return out

    def list_inbox_notes(self) -> List[Dict[str, Any]]:
        return self._list_shared_notes("inbox")

    def list_sent_notes(self) -> List[Dict[str, Any]]:
        return self._list_shared_notes("sent")

    def mark_shared_note_read(self, shared_id: str, imported: Optional[bool] = None):
        patch: Dict[str, Any] = {"is_read": True}
        if imported is not None:
            patch["imported_locally"] = bool(imported)
        self._request_rest(
            "PATCH",
            "shared_notes",
            params={"id": f"eq.{shared_id}"},
            json_body=patch,
        )

    def delete_shared_note(self, shared_id: str):
        r = self._request_rest(
            "DELETE",
            "shared_notes",
            params={"id": f"eq.{shared_id}"},
        )
        if r.status_code >= 400:
            raise SocialSyncError(f"Eliminazione nota fallita: {self._extract_error(r)}")

    def download_and_import_shared_note(
        self,
        shared_rec: Dict[str, Any],
        target_subject: Optional[str] = None,
    ) -> Dict[str, Any]:
        storage_path = str(shared_rec.get("bundle_storage_path") or "").strip()
        bundle_b64 = str(shared_rec.get("bundle_b64") or "").strip()
        raw_bytes = b""

        if storage_path:
            cfg = self.get_config()
            token = self._ensure_valid_token()
            r = requests.get(
                f"{cfg['url']}/storage/v1/object/note-bundles/{storage_path}",
                headers={"apikey": cfg["anon_key"], "Authorization": f"Bearer {token}"},
                timeout=max(20.0, self._timeout),
            )
            if r.status_code >= 400:
                raise SocialSyncError(f"Download pacchetto nota fallito: {self._extract_error(r)}")
            raw_bytes = r.content
        elif bundle_b64:
            raw_bytes = base64.b64decode(bundle_b64)
        else:
            raise SocialSyncError("Il messaggio non contiene un pacchetto nota valido.")

        res = import_note_bundle(
            raw_bytes,
            target_subject=target_subject or shared_rec.get("subject") or "Condivise",
            sender_fallback=str(shared_rec.get("peer_username") or shared_rec.get("peer_display_name") or ""),
        )
        if shared_rec.get("id"):
            try:
                self.mark_shared_note_read(str(shared_rec["id"]), imported=True)
            except Exception:
                pass
        return res

    def poll_notifications(self) -> Dict[str, Any]:
        if not self.is_authenticated():
            return {"unread_notes": 0, "pending_requests": 0, "total": 0, "latest_note": None}
        me = self.current_user() or {}
        my_id = me.get("user_id", "")

        unread_notes = 0
        latest_note = None
        r_notes = self._request_rest(
            "GET",
            "shared_notes",
            params={
                "recipient_id": f"eq.{my_id}",
                "is_read": "eq.false",
                "select": "id,note_title,sender_id,created_at",
                "order": "created_at.desc",
                "limit": "20",
            },
        )
        if r_notes.status_code < 400:
            rows = list(r_notes.json() or [])
            unread_notes = len(rows)
            if rows:
                latest_note = dict(rows[0])

        pending_req = 0
        r_fr = self._request_rest(
            "GET",
            "friendships",
            params={
                "addressee_id": f"eq.{my_id}",
                "status": "eq.pending",
                "select": "id",
            },
        )
        if r_fr.status_code < 400:
            pending_req = len(r_fr.json() or [])

        return {
            "unread_notes": unread_notes,
            "pending_requests": pending_req,
            "total": unread_notes + pending_req,
            "latest_note": latest_note,
        }


social_client = SocialSyncClient()
