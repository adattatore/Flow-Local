"""
core/live_recorder.py
Cattura live dell'audio di sistema Windows (WASAPI Loopback via pycaw/comtypes),
microfono opzionale o mix Sistema + Microfono, chunking adattivo con scrittura WAV
continua e trascrizione streaming thread-safe su Faster-Whisper.
"""

from __future__ import annotations

import collections
import ctypes
import math
import os
import queue
import threading
import time
import wave
from ctypes import POINTER, c_ubyte, c_uint32, c_uint64
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import numpy as np
from PyQt6.QtCore import QObject, pyqtSignal
from scipy import signal

from core.ai_pipeline import (
    DEFAULT_WHISPER_INITIAL_PROMPT,
    WHISPER_SAMPLE_RATE,
    compute_dynamic_beam_size,
    is_whisper_hallucination,
    normalize_audio_robust,
)
from core.paths import get_temp_dir
from core.speaker_diarizer import SessionSpeakerTracker, split_chunk_by_speaker_turns
from core.transcriber import normalize_phonetic_variants
from database import db

LIVE_SAMPLE_RATE = 16000
SOURCE_SYSTEM = "system"
SOURCE_SYSTEM_MIC = "system_mic"
SOURCE_MIC = "mic"
SOURCE_APP = "app"

_IGNORED_WINDOW_EXES = frozenset({
    "textinputhost.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "lockapp.exe",
    "systemsettings.exe",
    "nvidia overlay.exe",
})

_FRIENDLY_APP_NAMES = {
    "chrome.exe": "Google Chrome",
    "msedge.exe": "Microsoft Edge",
    "brave.exe": "Brave",
    "firefox.exe": "Firefox",
    "opera.exe": "Opera",
    "vivaldi.exe": "Vivaldi",
    "teams.exe": "Microsoft Teams",
    "ms-teams.exe": "Microsoft Teams",
    "zoom.exe": "Zoom",
    "discord.exe": "Discord",
    "spotify.exe": "Spotify",
    "vlc.exe": "VLC",
    "obs64.exe": "OBS Studio",
    "slack.exe": "Slack",
    "telegram.exe": "Telegram",
    "whatsapp.exe": "WhatsApp",
    "code.exe": "VS Code",
    "Acrobat.exe": "Adobe Acrobat",
}


def _resolve_root_process(pid: int) -> Optional[Tuple[int, str]]:
    """Risale l'albero dei processi con lo stesso eseguibile per catturare l'intero Process Tree."""
    try:
        import psutil

        proc = psutil.Process(int(pid))
        exe = (proc.name() or "").strip()
        if not exe:
            return None
        exe_low = exe.lower()
        root = proc
        for _ in range(10):
            parent = root.parent()
            if parent is None:
                break
            if (parent.name() or "").strip().lower() != exe_low:
                break
            root = parent
        return int(root.pid), exe
    except Exception:
        return None


def _friendly_app_label(exe: str) -> str:
    clean = (exe or "").strip()
    if not clean:
        return "Applicazione"
    low = clean.lower()
    if low in _FRIENDLY_APP_NAMES:
        return _FRIENDLY_APP_NAMES[low]
    for k, v in _FRIENDLY_APP_NAMES.items():
        if k.lower() == low:
            return v
    stem = os.path.splitext(clean)[0].replace("_", " ").replace("-", " ").strip()
    return stem.title() if stem else clean


def list_capturable_audio_apps() -> List[Dict[str, Any]]:
    """
    Elenca le finestre/applicazioni catturabili stile Discord (WASAPI Process Loopback):
    ordina prima le app che stanno riproducendo audio attivo nelle sessioni Windows.
    """
    if os.name != "nt":
        return []

    active_audio_pids: set[int] = set()
    session_apps: Dict[Tuple[str, int], str] = {}
    try:
        from pycaw.pycaw import AudioUtilities

        for sess in AudioUtilities.GetAllSessions() or []:
            proc = getattr(sess, "Process", None)
            if proc is None:
                continue
            spid = int(getattr(proc, "pid", 0) or 0)
            if not spid or spid == os.getpid():
                continue
            resolved = _resolve_root_process(spid)
            if not resolved:
                continue
            rpid, exe = resolved
            if exe.lower() in _IGNORED_WINDOW_EXES:
                continue
            is_active = (int(getattr(sess, "State", 0) or 0) == 1)
            if is_active:
                active_audio_pids.add(rpid)
            dname = (getattr(sess, "DisplayName", "") or "").strip()
            session_apps.setdefault((exe.lower(), rpid), dname or "Sessione audio attiva")
    except Exception:
        pass

    apps_map: Dict[Tuple[str, int], Dict[str, Any]] = {}
    try:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        enum_proc_t = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        own_pid = os.getpid()

        def _enum_cb(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                tlen = user32.GetWindowTextLengthW(hwnd)
                if tlen <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(tlen + 1)
                user32.GetWindowTextW(hwnd, buf, tlen + 1)
                title = (buf.value or "").strip()
                if not title:
                    return True
                pid_val = wt.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
                wpid = int(pid_val.value or 0)
                if not wpid or wpid == own_pid:
                    return True
                resolved = _resolve_root_process(wpid)
                if not resolved:
                    return True
                rpid, exe = resolved
                exe_low = exe.lower()
                if exe_low in _IGNORED_WINDOW_EXES:
                    return True
                if exe_low == "explorer.exe" and title.lower() == "program manager":
                    return True
                if exe_low == "applicationframehost.exe" and len(title) < 2:
                    return True
                key = (exe_low, rpid)
                if key not in apps_map:
                    apps_map[key] = {
                        "pid": rpid,
                        "exe": exe,
                        "app_name": _friendly_app_label(exe),
                        "window_title": title,
                        "has_audio": (rpid in active_audio_pids),
                    }
            except Exception:
                pass
            return True

        user32.EnumWindows(enum_proc_t(_enum_cb), 0)
    except Exception:
        pass

    for (exe_low, rpid), dname in session_apps.items():
        key = (exe_low, rpid)
        if key not in apps_map and rpid in active_audio_pids:
            exe = f"{exe_low}"
            apps_map[key] = {
                "pid": rpid,
                "exe": exe,
                "app_name": _friendly_app_label(exe),
                "window_title": dname,
                "has_audio": True,
            }

    results = list(apps_map.values())
    results.sort(key=lambda item: (not bool(item.get("has_audio")), str(item.get("app_name") or "").lower()))
    return results


def format_live_timestamp(ms: int) -> str:
    """Formatta millisecondi in MM:SS oppure H:MM:SS."""
    total_sec = max(0, int(ms) // 1000)
    hours = total_sec // 3600
    minutes = (total_sec % 3600) // 60
    seconds = total_sec % 60
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def _resample_mono_to_16k(
    audio: np.ndarray,
    src_rate: int,
    src_channels: int = 1,
) -> np.ndarray:
    """Converte un buffer audio in float32 mono a 16kHz."""
    if audio is None or audio.size == 0:
        return np.empty(0, dtype=np.float32)

    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim == 2:
        mono = np.mean(arr, axis=1, dtype=np.float32)
    elif src_channels > 1:
        usable = (arr.size // src_channels) * src_channels
        if usable <= 0:
            return np.empty(0, dtype=np.float32)
        mono = np.mean(arr[:usable].reshape(-1, src_channels), axis=1, dtype=np.float32)
    else:
        mono = arr.reshape(-1)

    sr = int(src_rate or LIVE_SAMPLE_RATE)
    if sr == LIVE_SAMPLE_RATE or mono.size == 0:
        return mono.astype(np.float32, copy=False)
    if sr % LIVE_SAMPLE_RATE == 0:
        down = sr // LIVE_SAMPLE_RATE
        return signal.resample_poly(mono, up=1, down=down).astype(np.float32)
    g = math.gcd(LIVE_SAMPLE_RATE, sr)
    return signal.resample_poly(
        mono,
        up=LIVE_SAMPLE_RATE // g,
        down=sr // g,
    ).astype(np.float32)


class LiveAudioChunker:
    """
    Scrive in tempo reale un file WAV 16kHz mono e segmenta il flusso in chunk
    vocali pronti per la trascrizione incrementale.
    """

    def __init__(
        self,
        wav_path: str,
        sample_rate: int = LIVE_SAMPLE_RATE,
        speech_rms_threshold: float = 0.008,
        min_chunk_s: float = 2.0,
        pause_commit_s: float = 1.05,
        soft_max_chunk_s: float = 8.5,
        max_chunk_s: float = 13.5,
        preroll_s: float = 0.30,
    ):
        self.wav_path = wav_path
        self.sample_rate = int(sample_rate)
        self.speech_rms_threshold = float(speech_rms_threshold)
        self.min_chunk_s = float(min_chunk_s)
        self.pause_commit_s = float(pause_commit_s)
        self.max_chunk_s = max(float(min_chunk_s) + 1.0, float(max_chunk_s))
        self.soft_max_chunk_s = min(float(soft_max_chunk_s), self.max_chunk_s * 0.72)
        self.preroll_samples = max(0, int(round(float(preroll_s) * self.sample_rate)))

        parent_dir = os.path.dirname(os.path.abspath(wav_path))
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        self._wf = wave.open(wav_path, "wb")
        self._wf.setnchannels(1)
        self._wf.setsampwidth(2)
        self._wf.setframerate(self.sample_rate)
        self._closed = False

        self._total_samples: int = 0
        self._in_speech: bool = False
        self._chunk_start_sample: int = 0
        self._active_parts: List[np.ndarray] = []
        self._active_rms: List[float] = []
        self._active_samples: int = 0
        self._silence_samples: int = 0
        self._preroll_buf: Deque[np.ndarray] = collections.deque()
        self._preroll_len: int = 0
        self._subframe_samples: int = max(320, int(round(0.10 * self.sample_rate)))
        self.last_commit_reasons: List[bool] = []

    @property
    def elapsed_ms(self) -> int:
        return int(round(self._total_samples * 1000.0 / float(self.sample_rate)))

    def _append_preroll(self, sub: np.ndarray):
        if self.preroll_samples <= 0 or sub.size == 0:
            return
        self._preroll_buf.append(sub)
        self._preroll_len += int(sub.size)
        while self._preroll_len > self.preroll_samples and self._preroll_buf:
            head = self._preroll_buf[0]
            excess = self._preroll_len - self.preroll_samples
            if head.size <= excess:
                self._preroll_buf.popleft()
                self._preroll_len -= int(head.size)
            else:
                self._preroll_buf[0] = head[excess:]
                self._preroll_len -= excess
                break

    def _consume_preroll(self) -> np.ndarray:
        if not self._preroll_buf:
            return np.empty(0, dtype=np.float32)
        arr = np.concatenate(list(self._preroll_buf))
        self._preroll_buf.clear()
        self._preroll_len = 0
        return arr.astype(np.float32, copy=False)

    def _pop_active_chunk(self) -> Optional[Tuple[int, int, np.ndarray]]:
        if not self._active_parts or self._active_samples <= 0:
            self._in_speech = False
            self._active_parts.clear()
            self._active_rms.clear()
            self._active_samples = 0
            self._silence_samples = 0
            return None
        audio = np.concatenate(self._active_parts).astype(np.float32, copy=False)
        start_ms = int(round(self._chunk_start_sample * 1000.0 / float(self.sample_rate)))
        end_sample = self._chunk_start_sample + int(audio.size)
        end_ms = max(start_ms + 100, int(round(end_sample * 1000.0 / float(self.sample_rate))))
        self._in_speech = False
        self._active_parts = []
        self._active_rms = []
        self._active_samples = 0
        self._silence_samples = 0
        return (start_ms, end_ms, audio)

    def _pop_at_lowest_energy_boundary(self) -> Optional[Tuple[int, int, np.ndarray]]:
        """
        Taglia il chunk sul subframe con energia RMS minima nell'ultimo secondo di parlato,
        mantenendo la coda successiva nel buffer attivo per evitare parole mozzate.
        """
        n_parts = len(self._active_parts)
        if n_parts < 6 or len(self._active_rms) != n_parts:
            return self._pop_active_chunk()

        lookback = min(12, n_parts - 4)
        start_scan = n_parts - lookback
        best_idx = min(range(start_scan, n_parts), key=lambda idx: self._active_rms[idx])
        split_idx = best_idx + 1
        if split_idx >= n_parts:
            return self._pop_active_chunk()

        head_parts = self._active_parts[:split_idx]
        tail_parts = self._active_parts[split_idx:]
        tail_rms = self._active_rms[split_idx:]

        head_audio = np.concatenate(head_parts).astype(np.float32, copy=False)
        head_len = int(head_audio.size)
        start_ms = int(round(self._chunk_start_sample * 1000.0 / float(self.sample_rate)))
        end_sample = self._chunk_start_sample + head_len
        end_ms = max(start_ms + 100, int(round(end_sample * 1000.0 / float(self.sample_rate))))

        self._chunk_start_sample = end_sample
        self._active_parts = tail_parts
        self._active_rms = tail_rms
        self._active_samples = sum(int(p.size) for p in tail_parts)
        self._silence_samples = 0
        self._in_speech = self._active_samples > 0
        return (start_ms, end_ms, head_audio)

    def feed(
        self,
        samples_16k: np.ndarray,
        paused: bool = False,
    ) -> Tuple[List[Tuple[int, int, np.ndarray]], float, int]:
        self.last_commit_reasons = []
        if paused or self._closed:
            return [], 0.0, self.elapsed_ms

        arr = np.asarray(samples_16k, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return [], 0.0, self.elapsed_ms

        pcm16 = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16)
        self._wf.writeframes(pcm16.tobytes())

        block_rms = float(np.sqrt(np.mean(arr * arr)))
        vu_level = min(1.0, block_rms * 6.0)

        committed: List[Tuple[int, int, np.ndarray]] = []
        offset = 0
        n_total = int(arr.size)
        step = self._subframe_samples

        while offset < n_total:
            sub = arr[offset : offset + step]
            sub_len = int(sub.size)
            cur_sample = self._total_samples
            self._total_samples += sub_len
            offset += sub_len

            sub_rms = float(np.sqrt(np.mean(sub * sub)))
            is_speech = sub_rms >= self.speech_rms_threshold

            if not self._in_speech:
                if is_speech:
                    pre = self._consume_preroll()
                    self._chunk_start_sample = max(0, cur_sample - int(pre.size))
                    if pre.size > 0:
                        self._active_parts = [pre, sub]
                        self._active_rms = [float(np.sqrt(np.mean(pre * pre))), sub_rms]
                    else:
                        self._active_parts = [sub]
                        self._active_rms = [sub_rms]
                    self._active_samples = int(pre.size) + sub_len
                    self._silence_samples = 0
                    self._in_speech = True
                else:
                    self._append_preroll(sub)
            else:
                self._active_parts.append(sub)
                self._active_rms.append(sub_rms)
                self._active_samples += sub_len
                if is_speech:
                    self._silence_samples = 0
                else:
                    self._silence_samples += sub_len

                active_s = self._active_samples / float(self.sample_rate)
                silence_s = self._silence_samples / float(self.sample_rate)
                if silence_s >= self.pause_commit_s and active_s >= self.min_chunk_s:
                    chunk = self._pop_active_chunk()
                    if chunk is not None:
                        committed.append(chunk)
                        self.last_commit_reasons.append(True)
                elif active_s >= self.soft_max_chunk_s and silence_s >= 0.28:
                    chunk = self._pop_active_chunk()
                    if chunk is not None:
                        committed.append(chunk)
                        self.last_commit_reasons.append(False)
                elif active_s >= self.max_chunk_s:
                    chunk = self._pop_at_lowest_energy_boundary()
                    if chunk is not None:
                        committed.append(chunk)
                        self.last_commit_reasons.append(False)
                elif silence_s >= self.pause_commit_s and active_s < 0.35:
                    # Rumore breve / click isolato: scarta senza trascrivere
                    self._in_speech = False
                    self._active_parts = []
                    self._active_rms = []
                    self._active_samples = 0
                    self._silence_samples = 0

        return committed, vu_level, self.elapsed_ms

    def flush(self) -> Optional[Tuple[int, int, np.ndarray]]:
        if not self._in_speech or self._active_samples < int(0.35 * self.sample_rate):
            self._in_speech = False
            self._active_parts = []
            self._active_rms = []
            self._active_samples = 0
            self._silence_samples = 0
            return None
        return self._pop_active_chunk()

    def close(self) -> str:
        if not self._closed:
            self._closed = True
            try:
                self._wf.close()
            except Exception:
                pass
        return self.wav_path


class _WasapiLoopbackCapture:
    """Cattura l'audio di sistema Windows (WASAPI Loopback) su thread COM dedicato."""

    def __init__(
        self,
        on_audio: Callable[[np.ndarray], None],
        on_error: Callable[[str], None],
    ):
        self._on_audio = on_audio
        self._on_error = on_error
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name="FlowLocalWasapiLoopback",
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0):
        self._stop_ev.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def _run(self):
        import comtypes
        from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown
        from pycaw.api.audioclient import IAudioClient
        from pycaw.pycaw import AudioUtilities

        class IAudioCaptureClient(IUnknown):
            _iid_ = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
            _methods_ = [
                COMMETHOD(
                    [],
                    HRESULT,
                    "GetBuffer",
                    (["out"], POINTER(POINTER(c_ubyte)), "ppData"),
                    (["out"], POINTER(c_uint32), "pNumFramesToRead"),
                    (["out"], POINTER(c_uint32), "pdwFlags"),
                    (["out"], POINTER(c_uint64), "pu64DevicePosition"),
                    (["out"], POINTER(c_uint64), "pu64QPCPosition"),
                ),
                COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "NumFramesRead")),
                COMMETHOD([], HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "pNumFramesInNextPacket")),
            ]

        ac = None
        comtypes.CoInitialize()
        try:
            spk = AudioUtilities.GetSpeakers()
            if spk is None:
                raise RuntimeError("Nessun dispositivo di uscita audio predefinito trovato.")
            dev = getattr(spk, "_dev", spk)
            ac = dev.Activate(IAudioClient._iid_, CLSCTX_ALL, None).QueryInterface(IAudioClient)
            wf_ptr = ac.GetMixFormat()
            wf = wf_ptr.contents
            src_rate = int(wf.nSamplesPerSec or 48000)
            src_ch = int(wf.nChannels or 2)
            bits = int(wf.wBitsPerSample or 32)
            wfmt_tag = int(wf.wFormatTag or 0)
            block_align = int(wf.nBlockAlign or (src_ch * max(1, bits // 8)))

            audclnt_streamflags_loopback = 0x00020000
            ac.Initialize(0, audclnt_streamflags_loopback, 10_000_000, 0, wf_ptr, None)
            cap = ac.GetService(IAudioCaptureClient._iid_).QueryInterface(IAudioCaptureClient)
            ac.Start()

            t_start = time.monotonic()
            emitted_samples_16k = 0
            audclnt_bufferflags_silent = 0x2

            while not self._stop_ev.is_set():
                got_packet = False
                pkt_frames = int(cap.GetNextPacketSize())
                while pkt_frames > 0 and not self._stop_ev.is_set():
                    got_packet = True
                    data_ptr, n_frames, flags, _dev_pos, _qpc_pos = cap.GetBuffer()
                    try:
                        n_fr = int(n_frames)
                        if n_fr > 0:
                            if flags & audclnt_bufferflags_silent:
                                mono_src = np.zeros(n_fr, dtype=np.float32)
                                resampled = _resample_mono_to_16k(mono_src, src_rate, src_channels=1)
                            else:
                                n_bytes = n_fr * block_align
                                raw_bytes = ctypes.string_at(data_ptr, n_bytes)
                                if bits == 16:
                                    arr = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                                elif bits == 32 and wfmt_tag == 1:
                                    arr = np.frombuffer(raw_bytes, dtype=np.int32).astype(np.float32) / 2147483648.0
                                else:
                                    arr = np.frombuffer(raw_bytes, dtype=np.float32)
                                resampled = _resample_mono_to_16k(arr, src_rate, src_channels=src_ch)

                            if resampled.size > 0:
                                emitted_samples_16k += int(resampled.size)
                                self._on_audio(resampled)
                    finally:
                        cap.ReleaseBuffer(n_frames)
                    pkt_frames = int(cap.GetNextPacketSize())

                # Se Windows non sta riproducendo alcun suono, WASAPI Loopback non emette pacchetti:
                # generiamo silenzio allineato al clock reale per tenere sincronizzati WAV e [MM:SS].
                if not got_packet:
                    expected_samples = int((time.monotonic() - t_start) * LIVE_SAMPLE_RATE)
                    missing = expected_samples - emitted_samples_16k
                    if missing >= int(0.06 * LIVE_SAMPLE_RATE):
                        silence = np.zeros(missing, dtype=np.float32)
                        emitted_samples_16k += missing
                        self._on_audio(silence)
                    time.sleep(0.015)
        except Exception as exc:
            if not self._stop_ev.is_set():
                self._on_error(f"Errore cattura audio di sistema (WASAPI): {exc}")
        finally:
            if ac is not None:
                try:
                    ac.Stop()
                except Exception:
                    pass
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


class _WasapiProcessLoopbackCapture:
    """Cattura isolata dell'audio di una singola applicazione (Windows 10 2004+ / 11 Process Loopback)."""

    def __init__(
        self,
        on_audio: Callable[[np.ndarray], None],
        on_error: Callable[[str], None],
        target_pid: int,
    ):
        self._on_audio = on_audio
        self._on_error = on_error
        self._target_pid = int(target_pid)
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name=f"FlowLocalProcessLoopback-{self._target_pid}",
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0):
        self._stop_ev.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def _run(self):
        import sys
        import comtypes
        from comtypes import COMObject, COMMETHOD, GUID, HRESULT, IUnknown
        from ctypes import Structure, byref, c_uint16, c_void_p, c_wchar_p, sizeof
        from pycaw.api.audioclient import IAudioClient
        from pycaw.api.audioclient.depend import WAVEFORMATEX

        if os.name != "nt" or sys.getwindowsversion().build < 19041:
            self._on_error("La cattura per singola applicazione richiede Windows 10 (2004+) o Windows 11.")
            return

        class AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(Structure):
            _fields_ = [
                ("TargetProcessId", c_uint32),
                ("ProcessLoopbackMode", c_uint32),
            ]

        class AUDIOCLIENT_ACTIVATION_PARAMS(Structure):
            _fields_ = [
                ("ActivationType", c_uint32),
                ("ProcessLoopbackParams", AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS),
            ]

        class BLOB(Structure):
            _fields_ = [
                ("cbSize", c_uint32),
                ("pBlobData", c_void_p),
            ]

        class PROPVARIANT(Structure):
            _fields_ = [
                ("vt", c_uint16),
                ("r1", c_uint16),
                ("r2", c_uint16),
                ("r3", c_uint16),
                ("blob", BLOB),
            ]

        class IActivateAudioInterfaceAsyncOperation(IUnknown):
            _iid_ = GUID("{72A22D78-CDE4-431D-B8CC-843A71199B6D}")
            _methods_ = [
                COMMETHOD(
                    [],
                    HRESULT,
                    "GetActivateResult",
                    (["out"], POINTER(HRESULT), "activateResult"),
                    (["out"], POINTER(POINTER(IUnknown)), "activatedInterface"),
                ),
            ]

        class IActivateAudioInterfaceCompletionHandler(IUnknown):
            _iid_ = GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
            _methods_ = [
                COMMETHOD(
                    [],
                    HRESULT,
                    "ActivateCompleted",
                    (["in"], POINTER(IActivateAudioInterfaceAsyncOperation), "activateOperation"),
                ),
            ]

        class IAgileObject(IUnknown):
            _iid_ = GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")
            _methods_ = []

        class IAudioCaptureClient(IUnknown):
            _iid_ = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
            _methods_ = [
                COMMETHOD(
                    [],
                    HRESULT,
                    "GetBuffer",
                    (["out"], POINTER(POINTER(c_ubyte)), "ppData"),
                    (["out"], POINTER(c_uint32), "pNumFramesToRead"),
                    (["out"], POINTER(c_uint32), "pdwFlags"),
                    (["out"], POINTER(c_uint64), "pu64DevicePosition"),
                    (["out"], POINTER(c_uint64), "pu64QPCPosition"),
                ),
                COMMETHOD([], HRESULT, "ReleaseBuffer", (["in"], c_uint32, "NumFramesRead")),
                COMMETHOD([], HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "pNumFramesInNextPacket")),
            ]

        ac = None
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        try:
            done_ev = threading.Event()
            res_box: Dict[str, Any] = {}

            class _ActivationHandler(COMObject):
                _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler, IAgileObject]

                def IActivateAudioInterfaceCompletionHandler_ActivateCompleted(self, this, op):
                    _ = this
                    try:
                        act_hr, unk = op.GetActivateResult()
                        res_box["hr"] = int(act_hr)
                        res_box["unk"] = unk
                    except Exception as exc:
                        res_box["err"] = str(exc)
                    done_ev.set()
                    return 0

            params = AUDIOCLIENT_ACTIVATION_PARAMS(
                1,  # AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
                AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS(self._target_pid, 0),  # INCLUDE_TARGET_PROCESS_TREE
            )
            pv = PROPVARIANT(65, 0, 0, 0, BLOB(sizeof(params), ctypes.addressof(params)))

            mmdevapi = ctypes.WinDLL("Mmdevapi.dll")
            activate_fn = mmdevapi.ActivateAudioInterfaceAsync
            activate_fn.argtypes = [
                c_wchar_p,
                POINTER(GUID),
                POINTER(PROPVARIANT),
                POINTER(IActivateAudioInterfaceCompletionHandler),
                POINTER(POINTER(IActivateAudioInterfaceAsyncOperation)),
            ]
            activate_fn.restype = HRESULT

            handler = _ActivationHandler()
            handler_ptr = handler.QueryInterface(IActivateAudioInterfaceCompletionHandler)
            op_ptr = POINTER(IActivateAudioInterfaceAsyncOperation)()
            activate_fn("VAD\\Process_Loopback", byref(IAudioClient._iid_), byref(pv), handler_ptr, byref(op_ptr))

            if not done_ev.wait(timeout=3.0):
                raise TimeoutError("Timeout attivazione loopback applicazione.")
            if res_box.get("err"):
                raise RuntimeError(res_box["err"])
            if int(res_box.get("hr", 0)) < 0 or not res_box.get("unk"):
                raise RuntimeError(f"ActivateAudioInterfaceAsync fallita (0x{int(res_box.get('hr', 0)) & 0xFFFFFFFF:08X})")

            ac = res_box["unk"].QueryInterface(IAudioClient)
            wfx = WAVEFORMATEX()
            wfx.wFormatTag = 1  # WAVE_FORMAT_PCM
            wfx.nChannels = 1
            wfx.nSamplesPerSec = LIVE_SAMPLE_RATE
            wfx.wBitsPerSample = 16
            wfx.nBlockAlign = 2
            wfx.nAvgBytesPerSec = LIVE_SAMPLE_RATE * 2
            wfx.cbSize = 0

            flags = 0x00020000 | 0x80000000 | 0x08000000  # LOOPBACK | AUTOCONVERTPCM | SRC_DEFAULT_QUALITY
            ac.Initialize(0, flags, 10_000_000, 0, byref(wfx), None)
            cap = ac.GetService(IAudioCaptureClient._iid_).QueryInterface(IAudioCaptureClient)
            ac.Start()

            t_start = time.monotonic()
            emitted_samples_16k = 0
            audclnt_bufferflags_silent = 0x2

            while not self._stop_ev.is_set():
                got_packet = False
                pkt_frames = int(cap.GetNextPacketSize())
                while pkt_frames > 0 and not self._stop_ev.is_set():
                    got_packet = True
                    data_ptr, n_frames, bflags, _dev_pos, _qpc_pos = cap.GetBuffer()
                    try:
                        n_fr = int(n_frames)
                        if n_fr > 0:
                            if bflags & audclnt_bufferflags_silent:
                                out_16k = np.zeros(n_fr, dtype=np.float32)
                            else:
                                raw_bytes = ctypes.string_at(data_ptr, n_fr * 2)
                                out_16k = (np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0)
                            emitted_samples_16k += int(out_16k.size)
                            self._on_audio(out_16k)
                    finally:
                        cap.ReleaseBuffer(n_frames)
                    pkt_frames = int(cap.GetNextPacketSize())

                if not got_packet:
                    expected_samples = int((time.monotonic() - t_start) * LIVE_SAMPLE_RATE)
                    missing = expected_samples - emitted_samples_16k
                    if missing >= int(0.06 * LIVE_SAMPLE_RATE):
                        silence = np.zeros(missing, dtype=np.float32)
                        emitted_samples_16k += missing
                        self._on_audio(silence)
                    time.sleep(0.015)
        except Exception as exc:
            if not self._stop_ev.is_set():
                self._on_error(f"Errore cattura audio applicazione (PID {self._target_pid}): {exc}")
        finally:
            if ac is not None:
                try:
                    ac.Stop()
                except Exception:
                    pass
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


class _MicCapture:
    """Cattura microfono via sounddevice convertita a 16kHz mono."""

    def __init__(
        self,
        on_audio: Callable[[np.ndarray], None],
        on_error: Callable[[str], None],
        device_idx: Optional[int] = None,
    ):
        self._on_audio = on_audio
        self._on_error = on_error
        self._device_idx = device_idx
        self._stream = None

    def start(self):
        import sounddevice as sd

        try:
            dev_info = sd.query_devices(self._device_idx, "input")
            src_rate = int(dev_info.get("default_samplerate") or 48000)

            def _cb(indata, _frames, _time_info, _status):
                if indata is None or indata.size == 0:
                    return
                res = _resample_mono_to_16k(indata.copy(), src_rate, src_channels=1)
                if res.size > 0:
                    self._on_audio(res)

            self._stream = sd.InputStream(
                samplerate=src_rate,
                channels=1,
                dtype="float32",
                device=self._device_idx,
                blocksize=int(src_rate * 0.05),
                callback=_cb,
            )
            self._stream.start()
        except Exception as exc:
            self._on_error(f"Errore cattura microfono: {exc}")

    def stop(self, timeout: float = 2.0):
        _ = timeout
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class _MixedSystemMicCapture:
    """Combina WASAPI Loopback (PC) e microfono su clock 16kHz condiviso."""

    def __init__(
        self,
        on_audio: Callable[[np.ndarray], None],
        on_error: Callable[[str], None],
        device_idx: Optional[int] = None,
    ):
        self._on_audio = on_audio
        self._on_error = on_error
        self._mic_lock = threading.Lock()
        self._mic_buf: Deque[np.ndarray] = collections.deque()
        self._mic_len: int = 0
        self._sys_cap = _WasapiLoopbackCapture(self._on_sys_samples, on_error)
        self._mic_cap = _MicCapture(self._on_mic_samples, lambda _err: None, device_idx=device_idx)

    def _on_mic_samples(self, arr: np.ndarray):
        with self._mic_lock:
            self._mic_buf.append(arr)
            self._mic_len += int(arr.size)
            max_cap = LIVE_SAMPLE_RATE * 2
            while self._mic_len > max_cap and self._mic_buf:
                drop = self._mic_buf.popleft()
                self._mic_len -= int(drop.size)

    def _pop_mic_samples(self, n: int) -> np.ndarray:
        out = np.zeros(n, dtype=np.float32)
        if n <= 0:
            return out
        with self._mic_lock:
            taken = 0
            while taken < n and self._mic_buf:
                head = self._mic_buf[0]
                need = n - taken
                if head.size <= need:
                    out[taken : taken + head.size] = head
                    taken += int(head.size)
                    self._mic_buf.popleft()
                    self._mic_len -= int(head.size)
                else:
                    out[taken : taken + need] = head[:need]
                    self._mic_buf[0] = head[need:]
                    self._mic_len -= need
                    taken += need
        return out

    def _on_sys_samples(self, sys_arr: np.ndarray):
        mic_arr = self._pop_mic_samples(int(sys_arr.size))
        mixed = np.clip(sys_arr + mic_arr, -1.0, 1.0).astype(np.float32, copy=False)
        self._on_audio(mixed)

    def start(self):
        self._mic_cap.start()
        self._sys_cap.start()

    def stop(self, timeout: float = 2.0):
        self._sys_cap.stop(timeout=timeout)
        self._mic_cap.stop(timeout=timeout)


class LiveTranscriptionSession(QObject):
    """
    Coordina cattura live WASAPI/Mic, scrittura WAV continua, chunking adattivo
    e trascrizione incrementale thread-safe con Faster-Whisper.
    """

    segmentReady = pyqtSignal(int, int, str, list)       # start_ms, end_ms, text, words_list
    segmentFormattedReady = pyqtSignal(int, int, str, bool, bool)  # start_ms, end_ms, text, continued, new_paragraph
    segmentDiarizedReady = pyqtSignal(int, int, str, bool, bool, str)  # start_ms, end_ms, text, continued, new_paragraph, speaker_label
    levelUpdated = pyqtSignal(float, int)                # vu_level (0..1), elapsed_ms
    statusChanged = pyqtSignal(str)
    recordingStopped = pyqtSignal(str, list, int)        # wav_path, segments, total_duration_ms
    errorOccurred = pyqtSignal(str)

    def __init__(
        self,
        engine: Any = None,
        source_mode: str = SOURCE_SYSTEM,
        wav_path: Optional[str] = None,
        transcribe_fn: Optional[Callable[[np.ndarray, int], Tuple[str, List[Dict[str, Any]]]]] = None,
        custom_capture_factory: Optional[
            Callable[[str, Callable[[np.ndarray], None], Callable[[str], None]], Any]
        ] = None,
        chunker_kwargs: Optional[Dict[str, Any]] = None,
        target_pid: Optional[int] = None,
        target_app_name: str = "",
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._engine = engine
        self._source_mode = source_mode if source_mode in (SOURCE_SYSTEM, SOURCE_SYSTEM_MIC, SOURCE_MIC, SOURCE_APP) else SOURCE_SYSTEM
        self._target_pid: Optional[int] = int(target_pid) if target_pid else None
        self._target_app_name: str = str(target_app_name or "").strip()
        self._transcribe_fn = transcribe_fn
        self._custom_capture_factory = custom_capture_factory

        if wav_path:
            self._wav_path = wav_path
        else:
            ts_tag = f"{time.strftime('%Y%m%d_%H%M%S')}_{int((time.time() % 1) * 1000):03d}"
            self._wav_path = str(get_temp_dir() / f"live_sbobina_{ts_tag}.wav")

        c_kw = dict(chunker_kwargs or {})
        self._chunker = LiveAudioChunker(self._wav_path, **c_kw)

        self._lock = threading.Lock()
        self._running = False
        self._paused = False
        self._stop_requested = False
        self._capture: Any = None
        self._job_queue: "queue.Queue[Optional[Tuple[int, int, np.ndarray, bool]]]" = queue.Queue()
        self._worker_thread: Optional[threading.Thread] = None
        self._recorded_segments: List[Dict[str, Any]] = []
        self._tail_context: str = ""
        self._prev_chunk_end_ms: Optional[int] = None
        self._prev_ended_by_pause: bool = True
        self._cur_para_chars: int = 0
        self._diarization_enabled: bool = True
        self._speaker_tracker = SessionSpeakerTracker()
        self._last_level_emit_ts: float = 0.0

    def is_running(self) -> bool:
        return bool(self._running)

    def is_paused(self) -> bool:
        return bool(self._paused)

    def elapsed_ms(self) -> int:
        return self._chunker.elapsed_ms

    def source_mode(self) -> str:
        return self._source_mode

    def _create_capture(self, mode: str):
        if self._custom_capture_factory is not None:
            return self._custom_capture_factory(mode, self._on_audio_samples, self._on_capture_error)
        mic_idx = getattr(self._engine, "current_device_idx", None) if self._engine is not None else None
        if mode == SOURCE_APP and self._target_pid:
            return _WasapiProcessLoopbackCapture(
                self._on_audio_samples,
                self._on_capture_error,
                target_pid=self._target_pid,
            )
        if mode == SOURCE_MIC:
            return _MicCapture(self._on_audio_samples, self._on_capture_error, device_idx=mic_idx)
        if mode == SOURCE_SYSTEM_MIC:
            return _MixedSystemMicCapture(self._on_audio_samples, self._on_capture_error, device_idx=mic_idx)
        return _WasapiLoopbackCapture(self._on_audio_samples, self._on_capture_error)

    def start(self):
        if self._running:
            return
        self._running = True
        self._paused = False
        self._stop_requested = False
        self._recorded_segments = []
        self._tail_context = ""
        self._prev_chunk_end_ms = None
        self._prev_ended_by_pause = True
        self._cur_para_chars = 0
        self._speaker_tracker.reset()

        self._worker_thread = threading.Thread(
            target=self._transcribe_worker_loop,
            daemon=True,
            name="FlowLocalLiveWhisperWorker",
        )
        self._worker_thread.start()

        self._capture = self._create_capture(self._source_mode)
        self._capture.start()
        self.statusChanged.emit("In ascolto...")

    def set_paused(self, paused: bool):
        self._paused = bool(paused)
        self.levelUpdated.emit(0.0 if self._paused else 0.05, self._chunker.elapsed_ms)
        self.statusChanged.emit("In pausa" if self._paused else "In ascolto...")

    def set_diarization_enabled(self, enabled: bool):
        self._diarization_enabled = bool(enabled)

    def rename_speaker(self, old_label: str, new_label: str) -> bool:
        """Aggiorna in tempo reale il nome di un parlante nella sessione attiva e nei segmenti."""
        clean_old = (old_label or "").strip()
        clean_new = (new_label or "").strip()
        if not clean_old or not clean_new:
            return False
        ok = self._speaker_tracker.rename_speaker(clean_old, clean_new)
        with self._lock:
            for seg in self._recorded_segments:
                if seg.get("speaker") == clean_old:
                    seg["speaker"] = clean_new
        return ok

    def switch_source(
        self,
        new_source: str,
        target_pid: Optional[int] = None,
        target_app_name: str = "",
    ):
        if new_source not in (SOURCE_SYSTEM, SOURCE_SYSTEM_MIC, SOURCE_MIC, SOURCE_APP):
            return
        clean_pid = int(target_pid) if (new_source == SOURCE_APP and target_pid) else None
        if new_source == SOURCE_APP and not clean_pid:
            return
        if new_source == self._source_mode and clean_pid == self._target_pid:
            return
        self._source_mode = new_source
        self._target_pid = clean_pid
        self._target_app_name = str(target_app_name or "").strip() if clean_pid else ""
        if not self._running:
            return
        old_cap = self._capture
        self._capture = None
        if old_cap is not None:
            try:
                old_cap.stop(timeout=1.5)
            except Exception:
                pass
        self._capture = self._create_capture(self._source_mode)
        self._capture.start()

    def stop(self):
        if not self._running or self._stop_requested:
            return
        self._stop_requested = True
        self.statusChanged.emit("Finalizzazione trascrizione...")

        def _finalize():
            cap = self._capture
            self._capture = None
            if cap is not None:
                try:
                    cap.stop(timeout=2.0)
                except Exception:
                    pass

            with self._lock:
                rem = self._chunker.flush()
            if rem is not None:
                self._job_queue.put((*rem, True))
            self._job_queue.put(None)

            if self._worker_thread is not None and self._worker_thread.is_alive():
                self._worker_thread.join(timeout=25.0)

            with self._lock:
                dur_ms = self._chunker.elapsed_ms
                wav_path = self._chunker.close()
                segs = list(self._recorded_segments)

            self._running = False
            self.recordingStopped.emit(wav_path, segs, dur_ms)

        threading.Thread(target=_finalize, daemon=True, name="FlowLocalLiveStop").start()

    def _on_capture_error(self, msg: str):
        self.errorOccurred.emit(msg)

    def _on_audio_samples(self, samples_16k: np.ndarray):
        if not self._running or self._stop_requested:
            return
        with self._lock:
            chunks, vu, elapsed = self._chunker.feed(samples_16k, paused=self._paused)
            reasons = list(getattr(self._chunker, "last_commit_reasons", []))
        for idx, ch in enumerate(chunks):
            ended_by_pause = reasons[idx] if idx < len(reasons) else True
            self._job_queue.put((*ch, bool(ended_by_pause)))
        now = time.monotonic()
        if (now - self._last_level_emit_ts) >= 0.06:
            self._last_level_emit_ts = now
            self.levelUpdated.emit(float(vu), int(elapsed))

    def _transcribe_worker_loop(self):
        while True:
            item = self._job_queue.get()
            if item is None:
                break
            start_ms, end_ms, chunk_audio, ended_by_pause = item
            try:
                self.statusChanged.emit("Trascrizione live...")
                text, words = self._transcribe_chunk(chunk_audio, start_ms, end_ms)
                if text:
                    if self._diarization_enabled:
                        turns = split_chunk_by_speaker_turns(
                            chunk_audio,
                            start_ms,
                            end_ms,
                            text,
                            words,
                            self._speaker_tracker,
                            sample_rate=LIVE_SAMPLE_RATE,
                        )
                    else:
                        turns = [{
                            "start_ms": int(start_ms),
                            "end_ms": int(end_ms),
                            "text": text,
                            "words": words,
                            "speaker": "",
                            "changed": False,
                        }]

                    for t_idx, turn in enumerate(turns):
                        t_start = int(turn["start_ms"])
                        t_end = int(turn["end_ms"])
                        t_txt = str(turn["text"] or "").strip()
                        if not t_txt:
                            continue
                        t_words = list(turn.get("words") or [])
                        speaker_lbl = str(turn.get("speaker") or "")
                        spk_changed = bool(turn.get("changed"))
                        is_first_in_chunk = (t_idx == 0)

                        gap_ms = max(0, t_start - int(self._prev_chunk_end_ms)) if self._prev_chunk_end_ms is not None else 99999
                        prev_was_pause = self._prev_ended_by_pause if is_first_in_chunk else True
                        continued = (
                            (self._prev_chunk_end_ms is not None)
                            and (not spk_changed)
                            and ((not prev_was_pause) or gap_ms < 950)
                        )
                        new_paragraph = (
                            self._prev_chunk_end_ms is None
                            or spk_changed
                            or gap_ms >= 1500
                            or (prev_was_pause and self._cur_para_chars >= 260)
                        )
                        if new_paragraph:
                            self._cur_para_chars = len(t_txt)
                        else:
                            self._cur_para_chars += len(t_txt)
                        self._prev_chunk_end_ms = t_end
                        self._prev_ended_by_pause = bool(ended_by_pause) if (t_idx == len(turns) - 1) else False

                        seg_entry = {
                            "start": round(t_start / 1000.0, 3),
                            "end": round(max(t_end, t_start + 200) / 1000.0, 3),
                            "text": t_txt,
                            "speaker": speaker_lbl,
                            "words": t_words,
                        }
                        self._recorded_segments.append(seg_entry)
                        self._tail_context = f"{self._tail_context} {t_txt}".strip()[-120:]
                        self.segmentReady.emit(t_start, t_end, t_txt, t_words)
                        self.segmentFormattedReady.emit(t_start, t_end, t_txt, continued, new_paragraph)
                        self.segmentDiarizedReady.emit(
                            t_start, t_end, t_txt, continued, new_paragraph, speaker_lbl
                        )
            except Exception as exc:
                self.errorOccurred.emit(f"Errore trascrizione live: {exc}")
            finally:
                if not self._stop_requested and not self._paused:
                    self.statusChanged.emit("In ascolto...")

    def _transcribe_chunk(
        self,
        chunk_audio: np.ndarray,
        start_ms: int,
        end_ms: int,
    ) -> Tuple[str, List[Dict[str, Any]]]:
        _ = end_ms
        if self._transcribe_fn is not None:
            res = self._transcribe_fn(chunk_audio, start_ms)
            if isinstance(res, tuple):
                return str(res[0] or "").strip(), list(res[1] or [])
            return str(res or "").strip(), []

        if self._engine is None:
            return "", []

        dur_s = len(chunk_audio) / float(WHISPER_SAMPLE_RATE)
        if dur_s < 0.20:
            return "", []

        norm_audio, p98 = normalize_audio_robust(chunk_audio)
        if p98 < 0.005:
            return "", []

        tail_sil = np.zeros(int(WHISPER_SAMPLE_RATE * 0.35), dtype=np.float32)
        audio_in = np.concatenate([norm_audio, tail_sil])

        if not self._engine._model_ready.is_set():
            self._engine._model_ready.wait(timeout=30.0)
        if self._engine.model is None:
            return "", []

        db_prompt = ""
        try:
            db_prompt = db.get_whisper_initial_prompt(limit=18)
        except Exception:
            pass
        base_prompt = f"{DEFAULT_WHISPER_INITIAL_PROMPT} {db_prompt}".strip() if db_prompt else DEFAULT_WHISPER_INITIAL_PROMPT
        prompt = f"{base_prompt} {self._tail_context}".strip() if self._tail_context else base_prompt

        beam_sz = compute_dynamic_beam_size(dur_s)
        with self._engine._whisper_lock:
            segs, _ = self._engine.model.transcribe(
                audio_in,
                beam_size=beam_sz,
                language="it",
                temperature=0.0,
                condition_on_previous_text=False,
                compression_ratio_threshold=2.2,
                log_prob_threshold=-1.0,
                no_speech_threshold=0.6,
                word_timestamps=True,
                vad_filter=True,
                vad_parameters=dict(min_silence_duration_ms=500, speech_pad_ms=200),
                initial_prompt=prompt,
            )
            segs = list(segs)

        base_s = start_ms / 1000.0
        parts: List[str] = []
        words_out: List[Dict[str, Any]] = []
        last_norm = ""
        rep = 0
        seg_idx = 0

        for seg in segs:
            if getattr(seg, "no_speech_prob", 0.0) > 0.6:
                continue
            avg_lp = getattr(seg, "avg_logprob", 0.0)
            if avg_lp is not None and avg_lp < -1.15:
                continue
            seg_txt = (getattr(seg, "text", "") or "").strip()
            if not seg_txt or is_whisper_hallucination(seg_txt):
                continue
            seg_txt = normalize_phonetic_variants(seg_txt).strip()
            if not seg_txt:
                continue

            norm_key = seg_txt.lower().rstrip(".,!?")
            if norm_key == last_norm:
                rep += 1
                if rep >= 2:
                    continue
            else:
                last_norm = norm_key
                rep = 1

            parts.append(seg_txt)
            for w in getattr(seg, "words", None) or []:
                w_str = (getattr(w, "word", "") or "").strip()
                if not w_str:
                    continue
                ws = float(getattr(w, "start", getattr(seg, "start", 0.0)) or 0.0)
                we = float(getattr(w, "end", ws) or ws)
                words_out.append({
                    "w": w_str,
                    "s": round(base_s + ws, 3),
                    "e": round(base_s + max(ws + 0.02, we), 3),
                    "seg": seg_idx,
                })
            seg_idx += 1

        return " ".join(parts).strip(), words_out
