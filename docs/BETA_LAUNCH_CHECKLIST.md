# FlowLocal Beta — Checklist Operativa di Lancio Multi-Dispositivo

Questa guida riassume gli ultimi **4 passaggi operativi esterni al codice** per condividere FlowLocal con i tuoi amici su **PC potenti**, **PC vecchi/leggeri**, **Tablet** e **Telefoni**.

---

## 1. Attivare il Backend Amici (Supabase — 3 minuti, gratis)

1. Crea un account gratuito su [supabase.com](https://supabase.com) e clicca **New Project**.
2. Nel menu laterale vai su **SQL Editor → New Query**, incolla tutto il contenuto di [`docs/supabase_social_schema.sql`](supabase_social_schema.sql) e clicca **Run**.
3. Configura **Authentication**:
   - **URL Configuration → Site URL**: imposta `https://adattatore.github.io/Flow-Local/` (così i link email non puntano più a `localhost:3000`).
   - **Providers → Email**: per una beta immediata con amici, puoi disattivare **Confirm email** così accedono subito senza dover confermare la casella.
4. Vai su **Project Settings → API** e copia:
   - **Project URL** (`https://<id>.supabase.co`)
   - **Anon Public / Publishable Key**
5. **Incollali in 2 punti** (già precompilati nel progetto attuale):
   - [`core/app_config.py`](../core/app_config.py) → `DEFAULT_SUPABASE_URL` e `DEFAULT_SUPABASE_ANON_KEY`
   - [`mobile_pwa/index.html`](../mobile_pwa/index.html) → `DEFAULT_SUPABASE_URL` e `DEFAULT_SUPABASE_ANON_KEY`

*(In alternativa puoi inserirli dentro FlowLocal → Amici → Configura Cloud: con Google Drive attivo si sincronizzano automaticamente verso la PWA tramite `account_config.json`.)*

---

## 2. Pubblicare la Web App Mobile & Tablet (GitHub Pages — 1 minuto)

1. Apri il repository su GitHub (`adattatore/Flow-Local`) → **Settings → Pages**.
2. Alla voce **Build and deployment → Source**, seleziona **GitHub Actions**.
3. Dopo il push della cartella `mobile_pwa/`, GitHub Actions pubblicherà automaticamente la PWA all'indirizzo:
   - **`https://adattatore.github.io/Flow-Local/`**

---

## 3. Abilitare i Beta Tester su Google Cloud Console (2 minuti)

Per far funzionare **Google Drive Sync**, **Google Calendar** e **FlowGroups** anche agli amici:

1. Apri [Google Cloud Console](https://console.cloud.google.com) → **APIs & Services → OAuth consent screen**.
2. Se l'app è in stato **Testing**, vai su **Test users → + ADD USERS** e aggiungi le email Gmail dei tuoi amici.
3. Vai su **Credentials** → apri il Client ID OAuth Web usato dalla PWA (`532605028528-...apps.googleusercontent.com`) e aggiungi in **Authorized JavaScript origins**:
   - `https://adattatore.github.io`

---

## 4. Generare e Distribuire i Pacchetti agli Amici

- **Windows (PC potenti e portatili leggeri):**
  ```powershell
  uv run python build_release.py
  ```
  Condividi `dist\FlowLocal_Setup.exe`.
  - Su **PC potenti (GPU NVIDIA)**: usa automaticamente Whisper `large-v3-turbo` CUDA + Ollama locale (opzionale).
  - Su **PC non potenti (CPU / poca RAM)**: attiva automaticamente il profilo `ECO` e, con una chiave gratuita Gemini AI Studio, usa **Cloud Gemini Audio (0 MB RAM locale)** per dettatura e sbobine.

- **Linux (Ubuntu / Linux Mint):**
  ```powershell
  uv run python export_linux_deb.py
  ```
  Condividi `dist\flowlocal_3.3.0_amd64.deb` (`sudo apt install ./flowlocal_3.3.0_amd64.deb`).

- **Telefoni, Tablet (iPhone, iPad, Android), Mac & Chromebook:**
  Condividi il link **`https://adattatore.github.io/Flow-Local/`**:
  - **iPhone / iPad (Safari):** Condividi → *Aggiungi a schermata Home*
  - **Android / Tablet (Chrome):** Menu `⋮` → *Installa app*
