# FlowLocal (v3.3.0 Beta)

**FlowLocal** è la suite AI per dettatura vocale contestuale, sbobinatura lezioni, appunti scientifici in LaTeX, flashcard e condivisione note tra amici — progettata per adattarsi automaticamente a **PC potenti (GPU)**, **portatili leggeri senza GPU**, **Tablet** e **Telefoni**.

---

## Download & Installazione Rapida

- **Windows (`FlowLocal_Setup.exe`):**
  - Download diretto: [**FlowLocal_Setup.exe (Ultima Release)**](https://github.com/adattatore/Flow-Local/releases/latest/download/FlowLocal_Setup.exe)
  - Tutte le release: [github.com/adattatore/Flow-Local/releases/latest](https://github.com/adattatore/Flow-Local/releases/latest)
  - *Nota prima installazione:* alla prima esecuzione Windows SmartScreen può mostrare *"PC protetto da Windows"* — clicca **Ulteriori informazioni → Esegui comunque**.
  - **Aggiornamenti automatici:** l'app controlla le nuove release su GitHub e aggiorna con un clic mantenendo intatti note, flashcard e impostazioni.

- **Linux (Ubuntu / Linux Mint):**
  - Scarica `flowlocal_3.3.0_amd64.deb` dalla [pagina Releases](https://github.com/adattatore/Flow-Local/releases/latest) e installa con:
    ```bash
    sudo apt install ./flowlocal_3.3.0_amd64.deb
    ```

- **Telefoni, Tablet, Mac & Chromebook (Web App PWA):**
  - Apri [**https://adattatore.github.io/Flow-Local/**](https://adattatore.github.io/Flow-Local/)
  - **iPhone / iPad (Safari):** tocca **Condividi → Aggiungi a schermata Home**.
  - **Android / Tablet (Chrome):** menu **`⋮` → Installa app**.

---

## Funzionalità Principali

- **FlowType (Dettatura Vocale Universale):**
  - **Push-to-Talk:** tieni premuto **`Shift Destro`** (oppure **`F8`**) per dettare in qualsiasi finestra senza rubare mai il focus grazie al **Voice Orb** click-through.
  - **Hands-Free (Mani Libere):** doppio tap su **`Shift Destro`** (o **`Ctrl Destro`** / **`Alt Gr`**) per dettare in continuo.
  - **Formule LaTeX & Italiano preservato:** converte automaticamente espressioni matematiche/fisiche in `$...$` e mantiene l'italiano corretto anche in modalità codice (lasciando in inglese solo i termini tecnici pronunciati).

- **FlowNotes (Studio, Sbobine & Editor Scientifico):**
  - Trascrizione **live modificabile** in tempo reale durante la registrazione e sbobinatura completa di file audio d'aula.
  - Apertura laterale di **PDF e presentazioni** con drag & drop delle pagine direttamente dentro la nota.
  - **Flashcard** a ripetizione spaziata (SM-2) e **Grafo delle note**.

- **FlowTime & Whis:**
  - Timer Pomodoro, conto alla rovescia esami e sincronizzazione bidirezionale con **Google Calendar**.
  - **Whis**, assistente contestuale con **OCR** da foto e screenshot.

- **Amici & FlowGroups:**
  - Aggiungi compagni tramite **`@username`** e invia/ricevi pacchetti **`.flownote`** (completi di Markdown, formule LaTeX e immagini) tra PC, Tablet e Telefono.
  - Gruppi di studio condivisi su **Google Drive** (`FlowGroups`) e sincronizzazione automatica tra dispositivi (`FlowLocal_Sync`).

---

## Adattamento Automatico all'Hardware

FlowLocal rileva automaticamente il tuo dispositivo al primo avvio e seleziona il profilo ottimale:

| Dispositivo | Profilo | Trascrizione Voce | Raffinamento AI & Studio |
| :--- | :--- | :--- | :--- |
| **PC Potenti (GPU NVIDIA ≥ 6 GB VRAM)** | `PRO` | Faster-Whisper `large-v3-turbo` (CUDA `float16`) | Ollama (`qwen3.5:4b` / `9b`) offline o Gemini Cloud |
| **PC Medi (GPU leggera o ≥ 16 GB RAM)** | `STANDARD` | Faster-Whisper `small` | Ollama (`qwen3.5:2b` / `4b`) o Gemini Cloud |
| **Portatili Leggeri / Vecchi senza GPU** | `ECO` | **Cloud Gemini Audio** (0 MB RAM locale) o Whisper `base` CPU | Gemini Cloud (chiave gratuita Google AI Studio) |
| **Telefoni / Tablet / Mac / Chromebook** | `PWA` | Dettatura & Audio Gemini in-loco | Gemini Cloud + IndexedDB offline + Google Drive Sync |

---

## Configurazione Rapida in 60 Secondi

1. Avvia FlowLocal e apri **Impostazioni → Guida & Servizi** (oppure `Ctrl + K` → *Guida Configurazione & Servizi*).
2. **Chiave Gemini Gratuita (consigliata su PC leggeri, obbligatoria su Mobile/Tablet):** crea una chiave gratuita su [Google AI Studio](https://aistudio.google.com/apikey), incollala in **Impostazioni → Motore AI** e premi **Verifica**.
3. **Sync PC ↔ Telefono/Tablet:** collega Google Drive in **Impostazioni → Google & Gruppi** (e nella PWA) per sincronizzare note, calendario e chiave Gemini automaticamente.
4. **Sezione Amici:** apri la scheda **Amici** (sia su PC che su Mobile/Tablet) e crea il tuo `@username`.

---

## Sviluppo da Sorgente (Python 3.12 + `uv`)

```bash
# Avvio in locale
uv sync
uv run python main.py

# Test suite
.venv\Scripts\python.exe -m unittest tests/test_beta_readiness.py tests/test_ui_themes.py -v

# Build Windows Standalone + Inno Setup (dist/FlowLocal_Setup.exe)
uv run python build_release.py

# Build pacchetto Debian / Ubuntu / Linux Mint (dist/flowlocal_3.3.0_amd64.deb)
uv run python export_linux_deb.py
```
