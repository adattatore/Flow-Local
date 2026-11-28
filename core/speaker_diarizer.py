"""
core/speaker_diarizer.py
Diarizzazione neurale offline con modelli 3D-Speaker CAM++ (ONNX su `onnxruntime` CPU,
zero VRAM GPU usata) con fallback conservativo su impronta acustica DSP (NumPy/SciPy):
- Invariante a cambi di volume, enfasi, tono e contenuto/lingua
- Ricorda i parlanti incontrati nella sessione (`Parlante 1`, `Parlante 2`, ...)
  mantenendo coerenza quando una persona riprende a parlare dopo altri interlocutori
- Supporta segmentazione sub-chunk su pause/punteggiatura e diarizzazione a 2 passaggi
  per le Sbobine complete.
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.fft import dct

from core.paths import get_cache_dir

_CAMPP_FILENAME = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
_CAMPP_URLS = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
    "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/main/"
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
)

_MEL_BANK_CACHE: Dict[Tuple[int, int, int, float], np.ndarray] = {}


_ITALIAN_ELISION_RE = re.compile(
    r"\b(l|un|d|c|n|s|v|m|t|gl|all|dell|nell|sull|dall|quell|quest|sant|bell|buon|anch|quant)(['’])\s+(?=\w)",
    re.IGNORECASE,
)


def _join_whisper_words(words: List[Dict[str, Any]]) -> str:
    """Ricompone i word token di Whisper correggendo gli spazi spuri attorno ad apostrofi, trattini e punteggiatura."""
    toks = [str(w.get("w") or "").strip() for w in words if str(w.get("w") or "").strip()]
    if not toks:
        return ""
    joined = " ".join(toks)
    # Rimuove spazio prima dell'apostrofo seguito da lettera (es. "l 'unico" -> "l'unico", "L 'ho" -> "L'ho")
    joined = re.sub(r"\s+(['’])(?=\w)", r"\1", joined)
    # Rimuove spazio dopo elisione italiana nota (es. "l' unico" -> "l'unico") senza toccare "po' di"
    joined = _ITALIAN_ELISION_RE.sub(r"\1\2", joined)
    # Rimuove spazio prima del trattino unito alla parola successiva (es. "start -up" -> "start-up"), preservando "a - b"
    joined = re.sub(r"(\w)\s+-(\w)", r"\1-\2", joined)
    # Rimuove spazio prima della punteggiatura e dopo parentesi aperte
    joined = re.sub(r"\s+([,.;:?!…)\]])", r"\1", joined)
    joined = re.sub(r"([(\[])\s+", r"\1", joined)
    return re.sub(r"\s{2,}", " ", joined).strip()


def _hz_to_mel(hz: float) -> float:
    return 1127.0 * float(np.log(1.0 + hz / 700.0))


def _mel_to_hz(mel: np.ndarray) -> np.ndarray:
    return 700.0 * (np.exp(mel / 1127.0) - 1.0)


def _get_mel_filterbank(
    sr: int = 16000,
    n_fft: int = 512,
    n_mels: int = 80,
    low_freq: float = 20.0,
) -> np.ndarray:
    key = (int(sr), int(n_fft), int(n_mels), float(low_freq))
    cached = _MEL_BANK_CACHE.get(key)
    if cached is not None:
        return cached

    low_mel = _hz_to_mel(low_freq)
    high_mel = _hz_to_mel(min(7600.0, sr * 0.485))
    mel_pts = np.linspace(low_mel, high_mel, n_mels + 2)
    hz_pts = _mel_to_hz(mel_pts)
    fft_freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sr))

    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for m in range(1, n_mels + 1):
        f_l, f_c, f_r = float(hz_pts[m - 1]), float(hz_pts[m]), float(hz_pts[m + 1])
        up = (fft_freqs - f_l) / max(1e-6, (f_c - f_l))
        down = (f_r - fft_freqs) / max(1e-6, (f_r - f_c))
        fb[m - 1] = np.maximum(0.0, np.minimum(up, down)).astype(np.float32)

    _MEL_BANK_CACHE[key] = fb
    return fb


def _extract_active_frames(
    audio_16k: np.ndarray,
    sample_rate: int = 16000,
    min_active_frames: int = 25,
) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Prepara frame attivi (25ms, hop 10ms) filtrando il silenzio tramite energia RMS."""
    if audio_16k is None:
        return None
    arr = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
    sr = int(sample_rate or 16000)
    frame_len = max(160, int(round(0.025 * sr)))
    hop = max(80, int(round(0.010 * sr)))

    if arr.size < frame_len + hop * min_active_frames:
        return None

    max_samples = sr * 18
    if arr.size > max_samples:
        arr = arr[:max_samples]

    arr = arr - float(np.mean(arr))
    emph = np.empty_like(arr)
    emph[0] = arr[0]
    emph[1:] = arr[1:] - 0.97 * arr[:-1]

    frames_raw = np.lib.stride_tricks.sliding_window_view(arr, frame_len)[::hop]
    frames_emph = np.lib.stride_tricks.sliding_window_view(emph, frame_len)[::hop]
    if frames_raw.shape[0] < min_active_frames:
        return None

    rms = np.sqrt(np.mean(frames_raw * frames_raw, axis=1))
    p90 = float(np.percentile(rms, 90))
    if p90 < 0.004:
        return None
    thr = max(0.003, p90 * 0.20)
    mask = rms >= thr
    if int(np.sum(mask)) < min_active_frames:
        return None
    return frames_raw[mask], frames_emph[mask]


def _compute_kaldi_fbank_80(act_emph: np.ndarray, sr: int = 16000) -> np.ndarray:
    """Calcola Fbank 80-bin compatibile Kaldi con Cepstral Mean Normalization (CMN)."""
    frame_len = act_emph.shape[1]
    # Finestra Povey (simmetrica / Kaldi) o Hamming
    win = np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(frame_len) / float(frame_len - 1)), 0.85).astype(np.float32)
    windowed = act_emph * win[None, :]
    n_fft = 512
    spec = np.fft.rfft(windowed, n=n_fft, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)
    fb = _get_mel_filterbank(sr=sr, n_fft=n_fft, n_mels=80, low_freq=20.0)
    mel_e = np.log(np.maximum(power @ fb.T, 1e-6)).astype(np.float32)
    # CMN per singolo enunciato -> invarianza al guadagno/microfono/EQ costante
    mel_e = mel_e - np.mean(mel_e, axis=0, keepdims=True)
    return mel_e


class _NeuralSpeakerEncoder:
    """
    Caricatore lazy thread-safe del modello ONNX 3D-Speaker CAM++ (`onnxruntime` CPU).
    Scarica automaticamente il modello al primo utilizzo se assente e fa fallback
    silenzioso su DSP se offline.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._session = None
        self._input_name: str = "feats"
        self._output_name: str = "embs"
        self._failed_until_ts: float = 0.0

    @staticmethod
    def model_path() -> Path:
        candidates = []
        if os.name == "nt":
            candidates.append(
                Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
                / "FlowLocal"
                / "models"
            )
        candidates.append(get_cache_dir() / "models")
        for d in candidates:
            target = d / _CAMPP_FILENAME
            try:
                if target.exists() and target.stat().st_size > 1_000_000:
                    return target
            except OSError:
                continue
        for d in candidates:
            try:
                d.mkdir(parents=True, exist_ok=True)
                return d / _CAMPP_FILENAME
            except OSError:
                continue
        return get_cache_dir() / "models" / _CAMPP_FILENAME

    def ensure_downloaded(self, allow_network: bool = True) -> Optional[Path]:
        target = self.model_path()
        try:
            if target.exists() and target.stat().st_size > 1_000_000:
                return target
        except OSError:
            pass
        if not allow_network:
            return None

        import time
        if time.monotonic() < self._failed_until_ts:
            return None

        try:
            import requests
        except Exception:
            return None

        part = target.with_suffix(".onnx.part")
        for url in _CAMPP_URLS:
            try:
                with requests.get(url, stream=True, timeout=25) as r:
                    if r.status_code >= 400:
                        continue
                    with open(part, "wb") as f:
                        for chunk in r.iter_content(chunk_size=131072):
                            if chunk:
                                f.write(chunk)
                if part.exists() and part.stat().st_size > 1_000_000:
                    os.replace(part, target)
                    return target
            except Exception:
                try:
                    if part.exists():
                        part.unlink()
                except Exception:
                    pass
        self._failed_until_ts = time.monotonic() + 300.0
        return None

    def _ensure_session(self, allow_network: bool = True) -> bool:
        if self._session is not None:
            return True
        with self._lock:
            if self._session is not None:
                return True
            path = self.ensure_downloaded(allow_network=allow_network)
            if path is None:
                return False
            try:
                import onnxruntime as ort

                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2
                opts.inter_op_num_threads = 1
                opts.log_severity_level = 3
                sess = ort.InferenceSession(
                    str(path),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                self._input_name = sess.get_inputs()[0].name
                self._output_name = sess.get_outputs()[0].name
                self._session = sess
                return True
            except Exception:
                return False

    def encode(
        self,
        audio_16k: np.ndarray,
        sample_rate: int = 16000,
        allow_network: bool = True,
    ) -> Optional[Tuple[np.ndarray, float]]:
        if not self._ensure_session(allow_network=allow_network):
            return None
        frames = _extract_active_frames(audio_16k, sample_rate=sample_rate, min_active_frames=28)
        if frames is None:
            return None
        _, act_emph = frames
        active_dur_s = float(act_emph.shape[0]) * 0.010
        feats = _compute_kaldi_fbank_80(act_emph, sr=int(sample_rate or 16000))
        x = feats[None, :, :].astype(np.float32, copy=False)
        out = self._session.run([self._output_name], {self._input_name: x})[0]
        emb = np.asarray(out, dtype=np.float32).reshape(-1)
        n = float(np.linalg.norm(emb))
        if n < 1e-6 or not np.isfinite(n):
            return None
        return (emb / n), active_dur_s


_NEURAL_ENCODER = _NeuralSpeakerEncoder()


def preload_speaker_model() -> bool:
    """Scarica/inizializza opzionalmente il modello CAM++ ONNX."""
    return _NEURAL_ENCODER._ensure_session(allow_network=True)


def _extract_dsp_voiceprint(audio_16k: np.ndarray, sample_rate: int = 16000) -> Optional[np.ndarray]:
    """Fallback conservativo offline (MFCC C2..C18 senza sensitività a tono/volume)."""
    frames = _extract_active_frames(audio_16k, sample_rate=sample_rate, min_active_frames=16)
    if frames is None:
        return None
    _, act_emph = frames
    frame_len = act_emph.shape[1]
    win = np.hamming(frame_len).astype(np.float32)
    spec = np.fft.rfft(act_emph * win[None, :], n=512, axis=1)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32) + 1e-10
    fb = _get_mel_filterbank(sr=int(sample_rate or 16000), n_fft=512, n_mels=24, low_freq=80.0)
    mel_e = np.log(np.maximum(power @ fb.T, 1e-8))
    mfccs = dct(mel_e, type=2, axis=1, norm="ortho")[:, 2:19]
    vec = np.concatenate([
        np.mean(mfccs, axis=0) / 10.0,
        (np.std(mfccs, axis=0) / 10.0) * 0.45,
    ]).astype(np.float32)
    n = float(np.linalg.norm(vec))
    return (vec / n) if (n > 1e-6 and np.isfinite(n)) else None


@dataclass
class VoicePrint:
    """Impronta vocale con indicazione del backend (`neural` o `dsp`) e durata attiva parlata."""

    embedding: np.ndarray
    backend: str  # "neural" | "dsp"
    active_dur_s: float = 0.0


def extract_voiceprint_features(
    audio_16k: np.ndarray,
    sample_rate: int = 16000,
    allow_network: bool = True,
) -> Optional[VoicePrint]:
    """Estrae l'embedding neurale CAM++ (512-dim) o, se non disponibile, il fallback DSP."""
    enc = _NEURAL_ENCODER.encode(audio_16k, sample_rate=sample_rate, allow_network=allow_network)
    if enc is not None:
        emb, active_s = enc
        return VoicePrint(embedding=emb, backend="neural", active_dur_s=active_s)
    dsp = _extract_dsp_voiceprint(audio_16k, sample_rate=sample_rate)
    if dsp is not None:
        frames = _extract_active_frames(audio_16k, sample_rate=sample_rate, min_active_frames=16)
        act_s = float(frames[0].shape[0]) * 0.010 if frames is not None else 0.0
        return VoicePrint(embedding=dsp, backend="dsp", active_dur_s=act_s)
    return None


def extract_voiceprint(audio_16k: np.ndarray, sample_rate: int = 16000) -> Optional[np.ndarray]:
    vp = extract_voiceprint_features(audio_16k, sample_rate=sample_rate)
    return vp.embedding if vp is not None else None


@dataclass
class SpeakerProfile:
    """Profilo vocale memorizzato all'interno di una sessione."""

    label: str
    centroid: np.ndarray
    backend: str = "neural"
    count: int = 1
    total_dur_s: float = 0.0


class SessionSpeakerTracker:
    """
    Mantiene la memoria dei parlanti nella sessione corrente:
    usa embedding neurali 3D-Speaker CAM++ (invarianti a volume, intonazione e tono)
    per evitare falsi cambi su un solo parlante e riconoscere le voci che ritornano.
    """

    def __init__(
        self,
        neural_threshold: float = 0.44,
        dsp_threshold: float = 0.80,
        stickiness_bonus: float = 0.04,
        min_match_active_s: float = 0.35,
        min_new_speaker_active_s: float = 1.10,
        short_new_speaker_max_sim: float = 0.25,
        min_switch_duration_s: Optional[float] = None,
        max_speakers: int = 8,
    ):
        self._lock = threading.Lock()
        self.neural_threshold = float(neural_threshold)
        self.dsp_threshold = float(dsp_threshold)
        self.stickiness_bonus = float(stickiness_bonus)
        self.min_match_active_s = float(min_match_active_s)
        self.min_new_speaker_active_s = float(
            min_switch_duration_s if min_switch_duration_s is not None else min_new_speaker_active_s
        )
        self.min_switch_duration_s = self.min_new_speaker_active_s
        self.short_new_speaker_max_sim = float(short_new_speaker_max_sim)
        self.max_speakers = max(2, int(max_speakers))
        self._speakers: List[SpeakerProfile] = []
        self._current_label: str = ""

    def reset(self):
        with self._lock:
            self._speakers.clear()
            self._current_label = ""

    def speaker_count(self) -> int:
        with self._lock:
            return len(self._speakers)

    def known_speakers(self) -> List[str]:
        with self._lock:
            return [sp.label for sp in self._speakers]

    def current_speaker(self) -> str:
        with self._lock:
            return self._current_label

    def rename_speaker(self, old_label: str, new_label: str) -> bool:
        clean_new = (new_label or "").strip()
        if not clean_new:
            return False
        with self._lock:
            for sp in self._speakers:
                if sp.label == old_label:
                    sp.label = clean_new
                    if self._current_label == old_label:
                        self._current_label = clean_new
                    return True
            return False

    def identify(
        self,
        audio_16k: np.ndarray,
        sample_rate: int = 16000,
        duration_s: Optional[float] = None,
    ) -> Tuple[str, bool]:
        """
        Identifica il parlante di `audio_16k`.
        Restituisce `(speaker_label, changed)`.
        """
        arr = np.asarray(audio_16k, dtype=np.float32).reshape(-1) if audio_16k is not None else np.empty(0, dtype=np.float32)
        dur = float(duration_s) if duration_s is not None else (len(arr) / float(sample_rate or 16000))

        with self._lock:
            if dur < 0.40 and self._current_label:
                return self._current_label, False

            vp = extract_voiceprint_features(arr, sample_rate=sample_rate)
            if vp is None or (vp.active_dur_s < self.min_match_active_s and self._current_label):
                return (self._current_label or "Parlante 1"), (not bool(self._current_label))

            compatible = [sp for sp in self._speakers if sp.backend == vp.backend and sp.centroid.shape == vp.embedding.shape]
            if not compatible:
                if vp.active_dur_s < 0.75:
                    changed = not bool(self._current_label)
                    self._current_label = "Parlante 1"
                    return "Parlante 1", changed
                sp = SpeakerProfile(
                    label=f"Parlante {len(self._speakers) + 1}",
                    centroid=vp.embedding,
                    backend=vp.backend,
                    count=1,
                    total_dur_s=vp.active_dur_s,
                )
                self._speakers.append(sp)
                changed = (sp.label != self._current_label)
                self._current_label = sp.label
                return sp.label, changed

            best_sp: Optional[SpeakerProfile] = None
            best_raw_sim = -10.0
            best_adj_sim = -10.0

            for sp in compatible:
                raw_sim = float(np.dot(vp.embedding, sp.centroid))
                bonus = self.stickiness_bonus if (sp.label == self._current_label and vp.active_dur_s < 1.80) else 0.0
                adj_sim = raw_sim + bonus
                if adj_sim > best_adj_sim:
                    best_adj_sim = adj_sim
                    best_raw_sim = raw_sim
                    best_sp = sp

            if vp.backend == "neural":
                if vp.active_dur_s >= 1.50:
                    eff_thr = self.neural_threshold + 0.02
                elif vp.active_dur_s >= self.min_new_speaker_active_s:
                    eff_thr = self.neural_threshold - 0.04
                else:
                    eff_thr = self.neural_threshold
            else:
                eff_thr = self.dsp_threshold

            is_short_turn = vp.active_dur_s < self.min_new_speaker_active_s
            radically_diff = (
                vp.backend == "neural"
                and vp.active_dur_s >= 0.58
                and best_raw_sim < self.short_new_speaker_max_sim
            )
            strong_known_switch = (
                is_short_turn
                and best_sp is not None
                and best_sp.label != self._current_label
                and best_raw_sim >= eff_thr
            )
            if (
                is_short_turn
                and bool(self._current_label)
                and not strong_known_switch
                and not radically_diff
                and (best_sp is None or best_sp.label != self._current_label)
            ):
                return self._current_label, False

            if best_sp is not None and (
                strong_known_switch
                or (not is_short_turn and best_raw_sim >= eff_thr)
                or (best_sp.label == self._current_label and best_adj_sim >= eff_thr)
                or (is_short_turn and not radically_diff)
                or len(self._speakers) >= self.max_speakers
            ):
                if best_raw_sim >= eff_thr and vp.active_dur_s >= 0.70:
                    alpha = 0.25 if best_sp.count < 3 else 0.14
                    updated = (1.0 - alpha) * best_sp.centroid + alpha * vp.embedding
                    unorm = float(np.linalg.norm(updated))
                    if unorm > 1e-6:
                        best_sp.centroid = updated / unorm
                    best_sp.count += 1
                    best_sp.total_dur_s += vp.active_dur_s
                changed = (best_sp.label != self._current_label)
                self._current_label = best_sp.label
                return best_sp.label, changed

            new_lbl = f"Parlante {len(self._speakers) + 1}"
            new_sp = SpeakerProfile(
                label=new_lbl,
                centroid=vp.embedding,
                backend=vp.backend,
                count=1,
                total_dur_s=vp.active_dur_s,
            )
            self._speakers.append(new_sp)
            changed = (new_lbl != self._current_label)
            self._current_label = new_lbl
            return new_lbl, changed


def _strip_word_meta(ws: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"w": w.get("w", ""), "s": w.get("s", 0.0), "e": w.get("e", 0.0)} for w in ws]


def split_chunk_by_speaker_turns(
    chunk_audio: np.ndarray,
    start_ms: int,
    end_ms: int,
    text: str,
    words: List[Dict[str, Any]],
    tracker: SessionSpeakerTracker,
    sample_rate: int = 16000,
) -> List[Dict[str, Any]]:
    """
    Rileva i cambi di voce *all'interno* dei chunk preservando i confini di segmento
    nativi di Faster-Whisper (`w["seg"]`) quando presenti, altrimenti punteggiatura/pause.
    """
    clean_text = (text or "").strip()
    if not clean_text:
        return []

    arr = np.asarray(chunk_audio, dtype=np.float32).reshape(-1) if chunk_audio is not None else np.empty(0, dtype=np.float32)
    sr = int(sample_rate or 16000)
    total_dur_s = len(arr) / float(sr)

    has_seg_ids = (
        bool(words)
        and all("seg" in w for w in words)
        and len({w["seg"] for w in words}) >= 2
    )

    if (not has_seg_ids and (len(words) < 4 or total_dur_s < 1.8)) or (has_seg_ids and total_dur_s < 1.2):
        lbl, chg = tracker.identify(arr, sample_rate=sr, duration_s=total_dur_s)
        return [{
            "start_ms": int(start_ms),
            "end_ms": int(end_ms),
            "text": _join_whisper_words(words) if words else clean_text,
            "words": _strip_word_meta(words),
            "speaker": lbl,
            "changed": bool(chg),
        }]

    base_s = start_ms / 1000.0
    raw_groups: List[List[Dict[str, Any]]] = []

    if has_seg_ids:
        seg_buckets: List[List[Dict[str, Any]]] = []
        cur_seg_id = None
        for w in words:
            sid = w["seg"]
            if cur_seg_id is None or sid != cur_seg_id:
                seg_buckets.append([w])
                cur_seg_id = sid
            else:
                seg_buckets[-1].append(w)

        for sb in seg_buckets:
            sb_start = float(sb[0].get("s", base_s) or base_s)
            sb_end = float(sb[-1].get("e", sb_start) or sb_start)
            if (sb_end - sb_start) <= 4.5 or len(sb) < 4:
                raw_groups.append(sb)
            else:
                cur_sub: List[Dict[str, Any]] = []
                sub_start_s = sb_start
                for idx_w, w in enumerate(sb):
                    cur_sub.append(w)
                    ws = float(w.get("s", sub_start_s) or sub_start_s)
                    we = float(w.get("e", ws) or ws)
                    dur_so_far = we - sub_start_s
                    w_str = str(w.get("w") or "").strip()
                    if idx_w == len(sb) - 1:
                        raw_groups.append(cur_sub)
                        cur_sub = []
                        break
                    next_ws = float(sb[idx_w + 1].get("s", we) or we)
                    inter_gap = next_ws - we
                    hit_punct = bool(w_str) and w_str[-1] in (".", "?", "!")
                    if dur_so_far >= 1.20 and (hit_punct or inter_gap >= 0.25):
                        raw_groups.append(cur_sub)
                        cur_sub = []
                        sub_start_s = next_ws
    else:
        cur_grp: List[Dict[str, Any]] = []
        grp_start_s = float(words[0].get("s", base_s) or base_s)
        for idx_w, w in enumerate(words):
            cur_grp.append(w)
            ws = float(w.get("s", grp_start_s) or grp_start_s)
            we = float(w.get("e", ws) or ws)
            dur_so_far = we - grp_start_s
            w_str = str(w.get("w") or "").strip()
            if idx_w == len(words) - 1:
                raw_groups.append(cur_grp)
                cur_grp = []
                break

            next_ws = float(words[idx_w + 1].get("s", we) or we)
            inter_gap = next_ws - we
            hit_punct = bool(w_str) and w_str[-1] in (".", "?", "!")
            punct_soon = any(
                str(words[idx_w + k].get("w") or "").strip().endswith((".", "?", "!"))
                for k in (1, 2)
                if (idx_w + k) < len(words)
            )
            should_cut = (
                (dur_so_far >= 0.85 and hit_punct)
                or (dur_so_far >= 0.90 and inter_gap >= 0.22)
                or (dur_so_far >= 2.20 and not punct_soon)
                or dur_so_far >= 3.00
            )
            if should_cut:
                raw_groups.append(cur_grp)
                cur_grp = []
                grp_start_s = next_ws

    # Fusione intelligente dei micro-blocchi (<0.45s), es. "No." legato alla risposta seguente invece che alla domanda
    sub_groups: List[List[Dict[str, Any]]] = []
    idx_g = 0
    while idx_g < len(raw_groups):
        grp = list(raw_groups[idx_g])
        gs = float(grp[0].get("s", base_s) or base_s)
        ge = float(grp[-1].get("e", gs) or gs)
        if (ge - gs) < 0.45:
            prev_last_w = str(sub_groups[-1][-1].get("w") or "").strip() if sub_groups else ""
            prev_ends_punct = bool(prev_last_w) and prev_last_w[-1] in ("?", ".", "!")
            if prev_ends_punct and (idx_g + 1) < len(raw_groups):
                next_s = float(raw_groups[idx_g + 1][0].get("s", ge) or ge)
                if (next_s - ge) < 0.85:
                    raw_groups[idx_g + 1] = grp + list(raw_groups[idx_g + 1])
                    idx_g += 1
                    continue
            if sub_groups:
                sub_groups[-1].extend(grp)
                idx_g += 1
                continue
            elif (idx_g + 1) < len(raw_groups):
                raw_groups[idx_g + 1] = grp + list(raw_groups[idx_g + 1])
                idx_g += 1
                continue
        sub_groups.append(grp)
        idx_g += 1

    identified: List[Dict[str, Any]] = []
    for grp in sub_groups:
        gs = float(grp[0].get("s", base_s) or base_s)
        ge = float(grp[-1].get("e", gs) or gs)
        i0 = max(0, min(arr.size, int(round((gs - base_s) * sr))))
        i1 = max(i0, min(arr.size, int(round((ge - base_s) * sr))))
        sl = arr[i0:i1]
        sdur = max(0.0, ge - gs)
        lbl, chg = tracker.identify(sl, sample_rate=sr, duration_s=sdur)
        s_ms = max(int(start_ms), int(round(gs * 1000.0)))
        e_ms = max(s_ms + 100, int(round(ge * 1000.0)))
        clean_grp = _strip_word_meta(grp)

        if identified and identified[-1]["speaker"] == lbl:
            identified[-1]["end_ms"] = max(identified[-1]["end_ms"], e_ms)
            identified[-1]["words"].extend(clean_grp)
        else:
            identified.append({
                "start_ms": s_ms,
                "end_ms": e_ms,
                "words": clean_grp,
                "speaker": lbl,
                "changed": bool(chg),
            })

    if len(identified) == 1:
        identified[0]["start_ms"] = int(start_ms)
        identified[0]["end_ms"] = int(end_ms)
        identified[0]["text"] = _join_whisper_words(identified[0]["words"]) if identified[0]["words"] else clean_text
        return identified

    for turn in identified:
        turn["text"] = _join_whisper_words(turn["words"])
    return [t for t in identified if t["text"]]


def diarize_offline_segments(
    audio_16k: np.ndarray,
    segments: List[Dict[str, Any]],
    sample_rate: int = 16000,
) -> Tuple[List[str], int]:
    """
    Diarizzazione a 2 passaggi per file audio completi (Sbobina):
    1. Scopre i parlanti con embedding neurali CAM++ (o fallback DSP).
    2. Riallinea ogni segmento sul centroide finale più vicino e smorza micro-blip (<1.2s).
    Restituisce `(labels_per_segment, unique_speaker_count)`.
    """
    if not segments:
        return [], 0
    arr = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
    sr = int(sample_rate or 16000)

    tracker = SessionSpeakerTracker()
    vps: List[Optional[VoicePrint]] = []
    durs: List[float] = []

    for seg in segments:
        s_sec = max(0.0, float(seg.get("start", 0.0) or 0.0))
        e_sec = max(s_sec, float(seg.get("end", s_sec) or s_sec))
        i0 = max(0, min(arr.size, int(round(s_sec * sr))))
        i1 = max(i0, min(arr.size, int(round(e_sec * sr))))
        sl = arr[i0:i1]
        dur = max(0.0, e_sec - s_sec)
        durs.append(dur)
        vps.append(extract_voiceprint_features(sl, sample_rate=sr))
        tracker.identify(sl, sample_rate=sr, duration_s=dur)

    profiles = tracker._speakers
    if len(profiles) > 1:
        substantial = [sp for sp in profiles if sp.count >= 2 or sp.total_dur_s >= 0.85]
        if substantial:
            profiles = substantial
    if len(profiles) <= 1:
        return ["Parlante 1"] * len(segments), 1

    refined: List[str] = []
    last_lbl = profiles[0].label
    for idx, vp in enumerate(vps):
        if vp is None or durs[idx] < 0.45:
            refined.append(last_lbl)
            continue
        compat = [sp for sp in profiles if sp.backend == vp.backend and sp.centroid.shape == vp.embedding.shape]
        if not compat:
            refined.append(last_lbl)
            continue
        best_lbl = max(compat, key=lambda sp: float(np.dot(vp.embedding, sp.centroid))).label
        refined.append(best_lbl)
        last_lbl = best_lbl

    for i in range(1, len(refined) - 1):
        if durs[i] < 0.60 and refined[i - 1] == refined[i + 1] and refined[i] != refined[i - 1]:
            refined[i] = refined[i - 1]

    remap: Dict[str, str] = {}
    ordered: List[str] = []
    for lbl in refined:
        if lbl not in remap:
            remap[lbl] = f"Parlante {len(remap) + 1}"
        ordered.append(remap[lbl])

    return ordered, len(remap)
