"""
core/app_config.py
Configurazione centralizzata di FlowLocal (versione, URL PWA pubblico e default Supabase).

Per abilitare la sezione Amici "chiavi in mano" per tutti i beta tester:
1. Crea un progetto gratuito su https://supabase.com e esegui `docs/supabase_social_schema.sql`.
2. Incolla Project URL e Anon Public Key nelle costanti DEFAULT_SUPABASE_URL / DEFAULT_SUPABASE_ANON_KEY
   (oppure imposta le variabili d'ambiente FLOWLOCAL_SUPABASE_URL / FLOWLOCAL_SUPABASE_ANON_KEY).
"""

from __future__ import annotations

import os
from typing import Dict

APP_NAME = "FlowLocal"
APP_VERSION = "3.3.0"
GITHUB_REPO = "adattatore/Flow-Local"
PWA_PUBLIC_URL = "https://adattatore.github.io/Flow-Local/"

# Compilare qui prima della build di distribuzione per pre-configurare la sezione Amici:
DEFAULT_SUPABASE_URL = "https://vtentnsfuzuyjfqawdno.supabase.co"
DEFAULT_SUPABASE_ANON_KEY = "sb_publishable_i0XWc4v1rdJz6r-TyvL12Q_ViX6rlwS"


def get_default_supabase_config() -> Dict[str, str]:
    """
    Restituisce la configurazione Supabase predefinita (prima variabili d'ambiente, poi costanti di release).
    """
    env_url = (os.environ.get("FLOWLOCAL_SUPABASE_URL") or "").strip().rstrip("/")
    env_key = (os.environ.get("FLOWLOCAL_SUPABASE_ANON_KEY") or "").strip()
    url = env_url or DEFAULT_SUPABASE_URL.strip().rstrip("/")
    key = env_key or DEFAULT_SUPABASE_ANON_KEY.strip()
    return {"url": url, "anon_key": key}
