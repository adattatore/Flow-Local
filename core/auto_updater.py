"""
core/auto_updater.py
Controllo leggero e download aggiornamenti di FlowLocal tramite GitHub Releases API.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.app_config import APP_VERSION, GITHUB_REPO

RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"


@dataclass(frozen=True)
class UpdateInfo:
    available: bool
    current_version: str
    latest_version: str
    release_name: str
    release_notes: str
    html_url: str
    download_url: str
    asset_name: str
    asset_size: int = 0


def parse_version(version_str: str) -> Tuple[int, ...]:
    """Converte una stringa versione (es. 'v3.3.1-beta') in una tupla di interi confrontabile."""
    clean = (version_str or "").strip()
    if clean.lower().startswith("v"):
        clean = clean[1:]
    core = re.split(r"[-+]", clean, maxsplit=1)[0]
    nums: List[int] = []
    for part in core.split("."):
        m = re.match(r"^(\d+)", part.strip())
        if m:
            nums.append(int(m.group(1)))
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_tag: str, current_version: str = APP_VERSION) -> bool:
    """Restituisce True se remote_tag è strettamente maggiore di current_version."""
    r = list(parse_version(remote_tag))
    c = list(parse_version(current_version))
    max_len = max(len(r), len(c))
    r.extend([0] * (max_len - len(r)))
    c.extend([0] * (max_len - len(c)))
    return tuple(r) > tuple(c)


def select_platform_asset(
    assets: List[Dict[str, Any]],
    platform_name: str = sys.platform,
) -> Tuple[str, str, int]:
    """Seleziona l'asset installer più adatto alla piattaforma corrente -> (download_url, name, size)."""
    if not assets:
        return "", "", 0

    if platform_name == "win32":
        for a in assets:
            name = str(a.get("name") or "")
            if name.lower() == "flowlocal_setup.exe":
                return str(a.get("browser_download_url") or ""), name, int(a.get("size") or 0)
        for a in assets:
            name = str(a.get("name") or "")
            if name.lower().endswith(".exe"):
                return str(a.get("browser_download_url") or ""), name, int(a.get("size") or 0)
    elif platform_name.startswith("linux"):
        for a in assets:
            name = str(a.get("name") or "")
            if name.lower().endswith(".deb"):
                return str(a.get("browser_download_url") or ""), name, int(a.get("size") or 0)
        for a in assets:
            name = str(a.get("name") or "")
            if name.lower().endswith(".tar.gz"):
                return str(a.get("browser_download_url") or ""), name, int(a.get("size") or 0)

    return "", "", 0


def check_for_updates(
    current_version: str = APP_VERSION,
    timeout: float = 6.0,
) -> Optional[UpdateInfo]:
    """
    Interroga GitHub Releases (/releases/latest).
    Restituisce None in caso di offline, timeout o assenza di release pubblicate.
    """
    req = urllib.request.Request(
        RELEASES_API_URL,
        headers={
            "User-Agent": f"FlowLocal/{current_version}",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None

    if not isinstance(data, dict) or data.get("draft"):
        return None

    tag_name = str(data.get("tag_name") or data.get("name") or "").strip()
    if not tag_name:
        return None

    latest_clean = tag_name[1:] if tag_name.lower().startswith("v") else tag_name
    available = is_newer_version(tag_name, current_version=current_version)
    dl_url, asset_name, asset_size = select_platform_asset(list(data.get("assets") or []))

    return UpdateInfo(
        available=available,
        current_version=current_version,
        latest_version=latest_clean,
        release_name=str(data.get("name") or f"FlowLocal v{latest_clean}").strip(),
        release_notes=str(data.get("body") or "").strip(),
        html_url=str(data.get("html_url") or RELEASES_PAGE_URL).strip(),
        download_url=dl_url,
        asset_name=asset_name,
        asset_size=asset_size,
    )


def download_update_installer(
    download_url: str,
    dest_name: str = "FlowLocal_Setup.exe",
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 30.0,
) -> Path:
    """Scarica l'installer dalla GitHub Release nella cartella temporanea di sistema."""
    if not download_url or not download_url.startswith("http"):
        raise ValueError("URL di download non valido.")

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", dest_name or "FlowLocal_Setup.exe")
    out_dir = Path(tempfile.gettempdir()) / "FlowLocal_Updates"
    out_dir.mkdir(parents=True, exist_ok=True)
    part_path = out_dir / f"{safe_name}.part"
    final_path = out_dir / safe_name

    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": f"FlowLocal/{APP_VERSION}"},
    )
    downloaded = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(part_path, "wb") as out_f:
        total = int(resp.headers.get("Content-Length") or 0)
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Download annullato dall'utente.")
            chunk = resp.read(65536)
            if not chunk:
                break
            out_f.write(chunk)
            downloaded += len(chunk)
            if progress_cb is not None:
                progress_cb(downloaded, total)

    if final_path.exists():
        try:
            final_path.unlink()
        except OSError:
            pass
    part_path.replace(final_path)
    return final_path


def launch_windows_installer(installer_path: Path, silent: bool = True) -> None:
    """Avvia l'installer Inno Setup su Windows per aggiornare l'app in autonomia."""
    if sys.platform != "win32":
        raise OSError("L'esecuzione automatica di .exe è supportata solo su Windows.")
    cmd = [str(installer_path)]
    if silent:
        cmd.extend(["/SILENT", "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"])
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(cmd, creationflags=creationflags, close_fds=True)
