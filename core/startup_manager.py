"""Gestione avvio automatico di FlowLocal su Windows (Registro HKCU\\...\\Run)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Tuple

_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "FlowLocal"


def get_windows_startup_command() -> str:
    """Restituisce la command line da registrare in HKCU Run per avviare FlowLocal."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'

    exe_path = Path(sys.executable)
    pythonw = exe_path.with_name("pythonw.exe")
    py_exe = str(pythonw if pythonw.is_file() else exe_path)
    root_dir = Path(__file__).resolve().parent.parent
    main_py = root_dir / "main.py"
    return f'"{py_exe}" "{main_py}"'


def is_windows_autostart_enabled() -> bool:
    """Verifica se FlowLocal è configurato per l'avvio automatico nel registro utente Windows."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUBKEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _VALUE_NAME)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_windows_autostart_enabled(enabled: bool) -> Tuple[bool, str]:
    """Abilita o disabilita l'avvio automatico di FlowLocal su Windows senza toccare altre voci."""
    if sys.platform != "win32":
        return (False, "Disponibile solo su Windows")
    try:
        import winreg

        if enabled:
            cmd = get_windows_startup_command()
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, cmd)
            return (True, "Avvio automatico con Windows attivato.")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, _VALUE_NAME)
            except FileNotFoundError:
                pass
        return (True, "Avvio automatico con Windows disattivato.")
    except Exception as exc:
        return (False, str(exc))
