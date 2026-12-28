#!/usr/bin/env python3
"""Timbre-Matched Analysis-by-Synthesis Engine for Iterative WAV-to-MIDI Refinement.

Closes the loop without human intervention:
  1. Analyzes the original WAV stem into a high-resolution CQT spectrogram (3 bins/semitone),
     RMS envelope, onset flux, and (for monophonic/vocal stems) WORLD Harvest F0 + vocal tract.
  2. Fits an adaptive per-stem harmonic overtone profile directly from the original audio
     (or uses WORLD Vocoder timbre-locked vocal resynthesis) so synthesized MIDI matches the
     stem's actual timbre instead of a mismatched generic SoundFont.
  3. Iteratively refines candidate MIDI notes to minimize the audio-to-audio residual
     R(t, f) = C_orig(t, f) - C_synth(t, f) via five physics-grounded operators:
       A. Pitch & Octave Correction (including steady-core F0 check)
       B. Onset & Offset Boundary Optimization (attack lock + sustained-hold extension)
       C. False-Positive Pruning (negative-residual / ghost removal)
       D. Missing-Note Rescue (positive-residual island detection & harmonic comb pitch)
       E. Unbroken-Vowel / Legato Same-Pitch Merge
  4. Optionally exports real synthesized WAV audio (WORLD vocoder for vocals, adaptive
     harmonic additive synth for instruments) for before/after verification and listening.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import librosa
import numpy as np
import soundfile as sf

try:
    import pyworld as pw
except ImportError:
    pw = None


SR_DEFAULT = 22050
HOP_DEFAULT = 256  # ~11.61 ms/frame at 22050 Hz
BINS_PER_OCTAVE = 36  # 3 bins per semitone
N_OCTAVES = 8  # C1 (MIDI 24) through B8 (MIDI 119)
FMIN_HZ = float(librosa.midi_to_hz(24))  # C1 = 32.703 Hz
N_BINS = BINS_PER_OCTAVE * N_OCTAVES
MIDI_MIN_CQT = 24
MIDI_MAX_CQT = 119


@dataclass
class AudioTarget:
    """Acoustic target representation of an original WAV stem."""
    wav_path: Path
    mode: str  # "vocal", "piano", "guitar", "bass", "strings", "other", "drums"
    y: np.ndarray
    sr: int
    hop: int
    duration_ms: int
    times_ms: np.ndarray
    cqt_mag: np.ndarray       # shape (N_BINS, T), linear normalized [0, 1]
    cqt_log: np.ndarray       # shape (N_BINS, T), log1p compressed
    rms_db: np.ndarray        # shape (T,)
    oenv_norm: np.ndarray     # shape (T,)
    # Monophonic / vocal F0 & WORLD features (populated when mode in {"vocal", "bass"})
    f0_midi: np.ndarray | None = None    # shape (T,), NaN where unvoiced
    f0_voiced: np.ndarray | None = None  # shape (T,), bool
    world_data: dict[str, Any] | None = None
    pitch_range: tuple[int, int] = (24, 108)


@dataclass
class HarmonicProfile:
    """Adaptive per-stem harmonic overtone weights and envelope shape."""
    harmonics: np.ndarray  # weights for harmonics 1..H (normalized so sum = 1)
    bin_spread: float = 0.85  # Gaussian sigma in CQT bins (3 bins = 1 semitone)
    attack_frames: int = 2
    decay_rate: float = 0.015  # exponential decay per frame (0 for sustained vocal/organ)


DEFAULT_PROFILES: dict[str, tuple[list[float], float]] = {
    "vocal": ([0.48, 0.25, 0.13, 0.07, 0.04, 0.03], 0.002),
    "piano": ([0.45, 0.24, 0.14, 0.08, 0.05, 0.04], 0.022),
    "guitar": ([0.40, 0.26, 0.15, 0.09, 0.06, 0.04], 0.028),
    "bass": ([0.52, 0.28, 0.12, 0.05, 0.03, 0.00], 0.016),
    "strings": ([0.44, 0.24, 0.14, 0.09, 0.05, 0.04], 0.003),
    "other": ([0.46, 0.24, 0.14, 0.08, 0.05, 0.03], 0.012),
}

MODE_PITCH_RANGES: dict[str, tuple[int, int]] = {
    "vocal": (40, 88),    # E2 .. E6
    "piano": (24, 108),   # C1 .. C8
    "guitar": (40, 88),   # E2 .. E6
    "bass": (28, 67),     # E1 .. G4
    "strings": (36, 96),
    "other": (24, 108),
    "drums": (35, 81),
}

# Precompute harmonic bin offsets (in 3-bins-per-semitone CQT space)
HARMONIC_BIN_OFFSETS = [int(round(BINS_PER_OCTAVE * np.log2(h))) for h in range(1, 7)]


def ms_to_frame(ms: float, sr: int = SR_DEFAULT, hop: int = HOP_DEFAULT) -> int:
    return int(round((ms / 1000.0) * sr / hop))


def frame_to_ms(frame: float, sr: int = SR_DEFAULT, hop: int = HOP_DEFAULT) -> float:
    return float(frame * hop * 1000.0 / sr)


def build_audio_target(wav_path: Path | str, mode: str = "vocal", extract_world: bool = True) -> AudioTarget:
    """Analyze original WAV stem into CQT, envelope, onset flux, and (for vocals) WORLD F0."""
    wav_path = Path(wav_path)
    y, sr = librosa.load(str(wav_path), sr=SR_DEFAULT, mono=True)
    hop = HOP_DEFAULT
    duration_ms = int(round(len(y) * 1000.0 / sr))

    # High-resolution CQT (3 bins per semitone)
    C = np.abs(
        librosa.cqt(
            y,
            sr=sr,
            hop_length=hop,
            fmin=FMIN_HZ,
            n_bins=N_BINS,
            bins_per_octave=BINS_PER_OCTAVE,
        )
    ).astype(np.float32)

    n_frames = C.shape[1]
    times_ms = librosa.frames_to_time(np.arange(n_frames), sr=sr, hop_length=hop) * 1000.0

    scale = float(np.percentile(C, 99.5)) if C.size else 1.0
    if scale < 1e-6:
        scale = 1.0
    cqt_mag = np.clip(C / scale, 0.0, 2.0)
    cqt_log = np.log1p(6.0 * cqt_mag)

    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop)[0]
    if len(rms) < n_frames:
        rms = np.pad(rms, (0, n_frames - len(rms)))
    else:
        rms = rms[:n_frames]
    rms_db = librosa.amplitude_to_db(rms, ref=max(1e-6, float(np.max(rms))))

    oenv = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    if len(oenv) < n_frames:
        oenv = np.pad(oenv, (0, n_frames - len(oenv)))
    else:
        oenv = oenv[:n_frames]
    oenv_norm = oenv / max(1e-6, float(np.percentile(oenv, 95)))

    f0_midi = None
    f0_voiced = None
    world_data = None
    pmin, pmax = MODE_PITCH_RANGES.get(mode, (24, 108))

    if mode in ("vocal", "bass") and extract_world and pw is not None:
        sr_w = 24000
        y_w, _ = librosa.load(str(wav_path), sr=sr_w, mono=True)
        y64 = y_w.astype(np.float64)
        fp = 5.0  # 5 ms WORLD frame period
        f0_floor = 70.0 if mode == "vocal" else 38.0
        f0_ceil = 1100.0 if mode == "vocal" else 400.0
        f0_w, t_w = pw.harvest(y64, sr_w, f0_floor=f0_floor, f0_ceil=f0_ceil, frame_period=fp)
        sp_w = pw.cheaptrick(y64, f0_w, t_w, sr_w)
        ap_w = pw.d4c(y64, f0_w, t_w, sr_w)
        world_data = {
            "sr": sr_w,
            "frame_period": fp,
            "f0": f0_w,
            "t": t_w,
            "sp": sp_w,
            "ap": ap_w,
            "peak": float(np.max(np.abs(y_w))) if len(y_w) else 0.5,
        }
        # Resample Harvest f0 onto CQT frame grid (times_ms)
        t_w_ms = t_w * 1000.0
        f0_interp = np.interp(times_ms, t_w_ms, f0_w, left=0.0, right=0.0)
        # Keep voiced only where nearest WORLD frame is actually voiced (avoid interpolation smearing)
        nearest_idx = np.clip(np.round(times_ms / fp).astype(int), 0, len(f0_w) - 1)
        voiced = (f0_w[nearest_idx] > 0) & (f0_interp > 0) & (rms_db > -34.0)
        f0_midi = np.full(n_frames, np.nan, dtype=np.float32)
        f0_midi[voiced] = 69.0 + 12.0 * np.log2(f0_interp[voiced] / 440.0)
        f0_voiced = voiced

    return AudioTarget(
        wav_path=wav_path,
        mode=mode,
        y=y,
        sr=sr,
        hop=hop,
        duration_ms=duration_ms,
        times_ms=times_ms,
        cqt_mag=cqt_mag,
        cqt_log=cqt_log,
        rms_db=rms_db,
        oenv_norm=oenv_norm,
        f0_midi=f0_midi,
        f0_voiced=f0_voiced,
        world_data=world_data,
        pitch_range=(pmin, pmax),
    )


def fit_harmonic_profile(target: AudioTarget, seed_notes: list[dict]) -> HarmonicProfile:
    """Fit per-stem harmonic overtone weights directly from the original audio's CQT."""
    default_h, decay = DEFAULT_PROFILES.get(target.mode, DEFAULT_PROFILES["other"])
    if not seed_notes:
        return HarmonicProfile(harmonics=np.array(default_h, dtype=np.float32), decay_rate=decay)

    h_acc = np.zeros(6, dtype=np.float64)
    count = 0
    T = target.cqt_mag.shape[1]
    for n in seed_notes:
        f0 = max(0, ms_to_frame(n["start_ms"], target.sr, target.hop))
        f1 = min(T, ms_to_frame(n["end_ms"], target.sr, target.hop))
        if f1 - f0 < 3:
            continue
        mid0 = f0 + (f1 - f0) // 4
        mid1 = max(mid0 + 1, f1 - (f1 - f0) // 4)
        base_bin = (int(n["pitch"]) - MIDI_MIN_CQT) * 3
        if base_bin < 0 or base_bin >= N_BINS:
            continue
        frame_avg = np.mean(target.cqt_mag[:, mid0:mid1], axis=1)
        vals = []
        for off in HARMONIC_BIN_OFFSETS:
            b = base_bin + off
            if 0 <= b < N_BINS:
                lo, hi = max(0, b - 1), min(N_BINS, b + 2)
                vals.append(float(np.max(frame_avg[lo:hi])))
            else:
                vals.append(0.0)
        s = sum(vals)
        if s > 0.05 and vals[0] > 0.02:
            h_acc += np.array(vals) / s
            count += 1

    if count < 3:
        h = np.array(default_h, dtype=np.float32)
    else:
        emp = (h_acc / count).astype(np.float32)
        # Blend 65% empirical + 35% prior so noisy seeds don't distort timbre
        h = 0.65 * emp + 0.35 * np.array(default_h, dtype=np.float32)
        h = h / max(1e-6, float(np.sum(h)))
    return HarmonicProfile(harmonics=h, decay_rate=decay)


def _note_spectral_template(pitch: int, profile: HarmonicProfile) -> tuple[np.ndarray, np.ndarray]:
    """Return (bin_indices, weights) in CQT space for a single MIDI pitch."""
    base_bin = (pitch - MIDI_MIN_CQT) * 3
    bins_list = []
    weights_list = []
    sigma = profile.bin_spread
    for off, w in zip(HARMONIC_BIN_OFFSETS, profile.harmonics):
        if w <= 1e-4:
            continue
        center = base_bin + off
        for db in (-2, -1, 0, 1, 2):
            b = center + db
            if 0 <= b < N_BINS:
                g = float(np.exp(-0.5 * (db / sigma) ** 2))
                bins_list.append(b)
                weights_list.append(float(w) * g)
    if not bins_list:
        return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32)
    # Accumulate duplicate bins if any
    acc: dict[int, float] = {}
    for b, w in zip(bins_list, weights_list):
        acc[b] = acc.get(b, 0.0) + w
    bs = np.array(sorted(acc.keys()), dtype=np.int32)
    ws = np.array([acc[b] for b in bs], dtype=np.float32)
    return bs, ws


def _note_time_envelope(n_len: int, profile: HarmonicProfile, amp: float = 1.0) -> np.ndarray:
    """Compute ADSR-like amplitude envelope for a note of length n_len frames."""
    if n_len <= 0:
        return np.empty(0, dtype=np.float32)
    t = np.arange(n_len, dtype=np.float32)
    env = np.exp(-profile.decay_rate * t)
    atk = min(profile.attack_frames, n_len)
    if atk > 1:
        env[:atk] *= np.linspace(0.35, 1.0, atk, dtype=np.float32)
    if n_len >= 3:
        env[-1] *= 0.6
    return (env * amp).astype(np.float32)


def estimate_note_amplitude(note: dict, target: AudioTarget, profile: HarmonicProfile) -> float:
    """Estimate optimal linear amplitude for a note by projecting onto target CQT."""
    T = target.cqt_mag.shape[1]
    f0 = max(0, ms_to_frame(note["start_ms"], target.sr, target.hop))
    f1 = min(T, ms_to_frame(note["end_ms"], target.sr, target.hop))
    if f1 <= f0:
        return 0.0
    bs, ws = _note_spectral_template(int(note["pitch"]), profile)
    if len(bs) == 0:
        return 0.0
    env = _note_time_envelope(f1 - f0, profile, amp=1.0)
    patch_orig = target.cqt_mag[bs, f0:f1]
    patch_unit = ws[:, None] * env[None, :]
    denom = float(np.sum(patch_unit * patch_unit))
    if denom < 1e-8:
        return 0.0
    amp = float(np.sum(patch_orig * patch_unit) / denom)
    return float(np.clip(amp, 0.08, 1.8))


def render_notes_cqt(notes: list[dict], target: AudioTarget, profile: HarmonicProfile) -> np.ndarray:
    """Render a full MIDI note list into a timbre-matched linear CQT spectrogram."""
    T = target.cqt_mag.shape[1]
    C_synth = np.zeros((N_BINS, T), dtype=np.float32)
    for n in notes:
        f0 = max(0, ms_to_frame(n["start_ms"], target.sr, target.hop))
        f1 = min(T, ms_to_frame(n["end_ms"], target.sr, target.hop))
        if f1 <= f0:
            continue
        bs, ws = _note_spectral_template(int(n["pitch"]), profile)
        if len(bs) == 0:
            continue
        amp = float(n.get("_amp", 0.0))
        if amp <= 0.0:
            amp = estimate_note_amplitude(n, target, profile)
        env = _note_time_envelope(f1 - f0, profile, amp=amp)
        C_synth[bs, f0:f1] += ws[:, None] * env[None, :]
    return C_synth


def add_or_sub_note_cqt(
    C_synth: np.ndarray,
    note: dict,
    target: AudioTarget,
    profile: HarmonicProfile,
    sign: float = 1.0,
) -> tuple[int, int]:
    """In-place add (+1) or subtract (-1) a single note in C_synth. Returns (f0, f1)."""
    T = C_synth.shape[1]
    f0 = max(0, ms_to_frame(note["start_ms"], target.sr, target.hop))
    f1 = min(T, ms_to_frame(note["end_ms"], target.sr, target.hop))
    if f1 <= f0:
        return f0, f1
    bs, ws = _note_spectral_template(int(note["pitch"]), profile)
    if len(bs) == 0:
        return f0, f1
    amp = float(note.get("_amp", 0.0))
    if amp <= 0.0:
        amp = estimate_note_amplitude(note, target, profile)
        note["_amp"] = amp
    env = _note_time_envelope(f1 - f0, profile, amp=amp)
    C_synth[bs, f0:f1] += (sign * ws[:, None]) * env[None, :]
    return f0, f1


def local_window_loss(
    C_synth: np.ndarray,
    target: AudioTarget,
    f0: int,
    f1: int,
    note_for_f0: dict | None = None,
    neg_weight: float = 1.25,
) -> float:
    """Compute purely audio-to-audio loss over frame slice [f0:f1].

    Lower is better:
      - Log-CQT L1 residual (asymmetric: false energy in synth penalized by neg_weight)
      - Plus (for vocal/bass with WORLD F0) steady-core F0 pitch alignment
    """
    T = target.cqt_mag.shape[1]
    a = max(0, f0)
    b = min(T, f1)
    if b <= a:
        return 0.0
    S_orig = target.cqt_log[:, a:b]
    S_syn = np.log1p(6.0 * np.maximum(0.0, C_synth[:, a:b]))
    diff = S_orig - S_syn
    pos = np.maximum(0.0, diff)
    neg = np.maximum(0.0, -diff)
    spec_loss = float(np.sum(pos) + neg_weight * np.sum(neg))

    f0_penalty = 0.0
    if note_for_f0 is not None and target.f0_midi is not None and target.f0_voiced is not None:
        nf0 = max(a, ms_to_frame(note_for_f0["start_ms"], target.sr, target.hop))
        nf1 = min(b, ms_to_frame(note_for_f0["end_ms"], target.sr, target.hop))
        if nf1 > nf0:
            # Focus on steady middle 60% of the note to ignore onset scoops & vibrato tails
            pad = max(0, int((nf1 - nf0) * 0.20))
            c0, c1 = nf0 + pad, max(nf0 + pad + 1, nf1 - pad)
            vmask = target.f0_voiced[c0:c1]
            if np.any(vmask):
                med_f0 = float(np.median(target.f0_midi[c0:c1][vmask]))
                err = abs(float(note_for_f0["pitch"]) - med_f0)
                # Weight scales with number of voiced frames so F0 and CQT stay balanced
                f0_penalty = 6.0 * float(np.sum(vmask)) * min(err, 12.0)
            else:
                # Note placed over completely unvoiced silence!
                f0_penalty = 4.5 * float(nf1 - nf0)

    return spec_loss + f0_penalty


def global_audio_metrics(notes: list[dict], target: AudioTarget, profile: HarmonicProfile) -> dict[str, float]:
    """Compute global unsupervised Audio-to-Audio fidelity metrics (zero ground truth)."""
    C_synth = render_notes_cqt(notes, target, profile)
    S_orig = target.cqt_log
    S_syn = np.log1p(6.0 * np.maximum(0.0, C_synth))
    diff = S_orig - S_syn
    pos = np.maximum(0.0, diff)
    neg = np.maximum(0.0, -diff)
    l1_total = float(np.mean(pos + 1.25 * neg))
    orig_energy = float(np.sum(S_orig * S_orig)) + 1e-8
    res_energy = float(np.sum(diff * diff))
    explained_var = float(1.0 - res_energy / orig_energy)
    cos_sim = float(
        np.sum(S_orig * S_syn)
        / (np.sqrt(np.sum(S_orig * S_orig) * np.sum(S_syn * S_syn)) + 1e-8)
    )

    out = {
        "audio_loss": round(l1_total, 5),
        "cqt_cosine_sim": round(cos_sim, 4),
        "explained_energy": round(explained_var, 4),
        "pos_residual_mean": round(float(np.mean(pos)), 5),
        "neg_residual_mean": round(float(np.mean(neg)), 5),
        "note_count": len(notes),
    }

    # If WORLD F0 is available, also report voiced F0 agreement
    if target.f0_midi is not None and target.f0_voiced is not None and np.any(target.f0_voiced):
        T = len(target.f0_midi)
        midi_track = np.full(T, np.nan, dtype=np.float32)
        for n in notes:
            a = max(0, ms_to_frame(n["start_ms"], target.sr, target.hop))
            b = min(T, ms_to_frame(n["end_ms"], target.sr, target.hop))
            midi_track[a:b] = float(n["pitch"])
        v = target.f0_voiced
        covered = v & np.isfinite(midi_track)
        out["voiced_coverage"] = round(float(np.mean(covered[v])), 4)
        if np.any(covered):
            errs = np.abs(midi_track[covered] - target.f0_midi[covered])
            out["f0_within_half_st"] = round(float(np.mean(errs <= 0.65)), 4)
            out["f0_median_err_st"] = round(float(np.median(errs)), 3)
        else:
            out["f0_within_half_st"] = 0.0
            out["f0_median_err_st"] = 12.0
    return out


def synthesize_midi_wav(
    notes: list[dict],
    target: AudioTarget,
    profile: HarmonicProfile,
    out_wav: Path,
) -> Path:
    """Render candidate MIDI to an actual WAV file matching the stem's timbre.

    - For vocals (when pyworld is available): WORLD vocoder resynthesis using the
      singer's exact spectral envelope (sp) and aperiodicity (ap) driven by MIDI f0!
    - For instruments: adaptive harmonic additive synthesis using the fitted overtone profile.
    """
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    if target.mode == "vocal" and target.world_data is not None and pw is not None:
        wd = target.world_data
        fp = wd["frame_period"]
        n_w = len(wd["f0"])
        f0_midi = np.zeros(n_w, dtype=np.float64)
        for n in notes:
            i0 = max(0, int(round(n["start_ms"] / fp)))
            i1 = min(n_w, int(round(n["end_ms"] / fp)))
            if i1 > i0:
                f0_midi[i0:i1] = float(librosa.midi_to_hz(int(n["pitch"])))
        y_syn = pw.synthesize(f0_midi, wd["sp"], wd["ap"], wd["sr"], frame_period=fp)
        pk = float(np.max(np.abs(y_syn))) if len(y_syn) else 0.0
        if pk > 1e-6:
            y_syn = y_syn * (min(0.95, wd["peak"]) / pk)
        sf.write(str(out_wav), y_syn.astype(np.float32), wd["sr"])
        return out_wav

    # Additive harmonic synthesis for instruments
    sr = target.sr
    n_samples = len(target.y)
    y_syn = np.zeros(n_samples, dtype=np.float64)
    for n in notes:
        s0 = max(0, int(round(n["start_ms"] * sr / 1000.0)))
        s1 = min(n_samples, int(round(n["end_ms"] * sr / 1000.0)))
        if s1 - s0 < 64:
            continue
        t = np.arange(s1 - s0, dtype=np.float64) / sr
        f0 = float(librosa.midi_to_hz(int(n["pitch"])))
        sig = np.zeros_like(t)
        for h_idx, w in enumerate(profile.harmonics, start=1):
            if w <= 1e-4 or f0 * h_idx >= sr * 0.45:
                continue
            sig += float(w) * np.sin(2.0 * np.pi * f0 * h_idx * t)
        # Smooth attack/release + decay
        amp = float(n.get("_amp", 0.5))
        env = np.exp(-profile.decay_rate * (t * sr / target.hop))
        atk = min(int(0.012 * sr), len(t) // 3)
        rel = min(int(0.020 * sr), len(t) // 3)
        if atk > 1:
            env[:atk] *= np.linspace(0.0, 1.0, atk)
        if rel > 1:
            env[-rel:] *= np.linspace(1.0, 0.0, rel)
        y_syn[s0:s1] += amp * env * sig
    pk = float(np.max(np.abs(y_syn))) if len(y_syn) else 0.0
    if pk > 1e-6:
        y_syn = y_syn * (min(0.90, float(np.max(np.abs(target.y)))) / pk)
    sf.write(str(out_wav), y_syn.astype(np.float32), sr)
    return out_wav


def _harmonic_comb_pitch(cqt_slice: np.ndarray, profile: HarmonicProfile, pmin: int, pmax: int) -> tuple[int, float]:
    """Find the MIDI pitch whose harmonic comb best explains a CQT slice."""
    avg_spec = np.mean(cqt_slice, axis=1)
    best_p, best_score = pmin, -1.0
    for p in range(pmin, pmax + 1):
        base = (p - MIDI_MIN_CQT) * 3
        if base < 0 or base >= N_BINS:
            continue
        # Fundamental must have meaningful energy (prevents subharmonic/octave errors)
        f_lo, f_hi = max(0, base - 1), min(N_BINS, base + 2)
        f_e = float(np.max(avg_spec[f_lo:f_hi]))
        if f_e < 0.05:
            continue
        score = 0.0
        for off, w in zip(HARMONIC_BIN_OFFSETS, profile.harmonics):
            b = base + off
            if 0 <= b < N_BINS and w > 1e-4:
                lo, hi = max(0, b - 1), min(N_BINS, b + 2)
                score += float(w) * float(np.max(avg_spec[lo:hi]))
        if score > best_score:
            best_score = score
            best_p = p
    return best_p, best_score


def refine_midi_iterative(
    seed_notes: list[dict],
    target: AudioTarget,
    *,
    max_iters: int = 4,
    monophonic: bool | None = None,
    allow_pitch_refine: bool = True,
    allow_boundary_refine: bool = True,
    allow_prune: bool = True,
    allow_rescue: bool = True,
    allow_merge: bool = True,
    min_note_ms: int = 60,
    verbose: bool = False,
) -> tuple[list[dict], dict[str, Any]]:
    """Closed-loop Analysis-by-Synthesis MIDI refiner (zero human intervention).

    Returns (refined_notes, report_dict).
    """
    if monophonic is None:
        monophonic = target.mode in ("vocal", "bass")

    # Clean copy of notes
    notes = [
        {
            "start_ms": int(round(n["start_ms"])),
            "end_ms": int(round(n["end_ms"])),
            "pitch": int(n["pitch"]),
        }
        for n in seed_notes
        if int(round(n["end_ms"])) - int(round(n["start_ms"])) >= 35
    ]
    notes.sort(key=lambda x: (x["start_ms"], x["pitch"]))

    profile = fit_harmonic_profile(target, notes)
    for n in notes:
        n["_amp"] = estimate_note_amplitude(n, target, profile)

    init_metrics = global_audio_metrics(notes, target, profile)
    history = [{"iter": 0, "edits": {}, **init_metrics}]

    pmin, pmax = target.pitch_range
    T = target.cqt_mag.shape[1]
    C_synth = render_notes_cqt(notes, target, profile)

    for it in range(1, max_iters + 1):
        edits = {"pitch": 0, "boundary": 0, "pruned": 0, "rescued": 0, "merged": 0}

        # --- Operator A: Pitch & Octave Re-Scoring ---
        if allow_pitch_refine:
            for n in notes:
                f0 = max(0, ms_to_frame(n["start_ms"], target.sr, target.hop) - 2)
                f1 = min(T, ms_to_frame(n["end_ms"], target.sr, target.hop) + 2)
                base_loss = local_window_loss(C_synth, target, f0, f1, note_for_f0=n if monophonic else None)
                orig_p, orig_amp = n["pitch"], n["_amp"]

                # Candidate pitches: local semitone neighbors + octaves + steady-core F0
                cand_pitches = {orig_p + d for d in (-12, -2, -1, 1, 2, 12) if pmin <= orig_p + d <= pmax}
                if monophonic and target.f0_midi is not None and target.f0_voiced is not None:
                    nf0 = max(0, ms_to_frame(n["start_ms"], target.sr, target.hop))
                    nf1 = min(T, ms_to_frame(n["end_ms"], target.sr, target.hop))
                    if nf1 > nf0:
                        pad = max(0, int((nf1 - nf0) * 0.20))
                        c0, c1 = nf0 + pad, max(nf0 + pad + 1, nf1 - pad)
                        vm = target.f0_voiced[c0:c1]
                        if np.any(vm):
                            p_f0 = int(round(float(np.median(target.f0_midi[c0:c1][vm]))))
                            if pmin <= p_f0 <= pmax:
                                cand_pitches.add(p_f0)

                # Temporarily remove current note from C_synth
                add_or_sub_note_cqt(C_synth, n, target, profile, sign=-1.0)
                best_p, best_amp, best_loss = orig_p, orig_amp, base_loss
                # Require meaningful relative improvement (>= 2.5%) to avoid jitter
                threshold_loss = base_loss * 0.975

                for cp in sorted(cand_pitches):
                    n["pitch"] = cp
                    n["_amp"] = estimate_note_amplitude(n, target, profile)
                    add_or_sub_note_cqt(C_synth, n, target, profile, sign=+1.0)
                    loss_c = local_window_loss(C_synth, target, f0, f1, note_for_f0=n if monophonic else None)
                    add_or_sub_note_cqt(C_synth, n, target, profile, sign=-1.0)
                    if loss_c < best_loss and loss_c < threshold_loss:
                        best_loss = loss_c
                        best_p = cp
                        best_amp = n["_amp"]

                n["pitch"] = best_p
                n["_amp"] = best_amp
                add_or_sub_note_cqt(C_synth, n, target, profile, sign=+1.0)
                if best_p != orig_p:
                    edits["pitch"] += 1

        # --- Operator B: Onset & Offset Boundary Refinement ---
        if allow_boundary_refine:
            notes.sort(key=lambda x: (x["start_ms"], x["pitch"]))
            for idx, n in enumerate(notes):
                prev_end = notes[idx - 1]["end_ms"] if (monophonic and idx > 0) else 0
                next_start = notes[idx + 1]["start_ms"] if (monophonic and idx + 1 < len(notes)) else target.duration_ms
                orig_s, orig_e, orig_amp = n["start_ms"], n["end_ms"], n["_amp"]

                # Evaluate end-time first (catches cut-short sustained holds & long reverb tails!)
                w0 = max(0, ms_to_frame(max(0, orig_s - 80), target.sr, target.hop))
                w1 = min(T, ms_to_frame(min(target.duration_ms, orig_e + 360), target.sr, target.hop))
                base_loss = local_window_loss(C_synth, target, w0, w1, note_for_f0=None)

                add_or_sub_note_cqt(C_synth, n, target, profile, sign=-1.0)
                best_s, best_e, best_amp, best_loss = orig_s, orig_e, orig_amp, base_loss

                # Test end-time deltas
                for de in (-80, -40, -20, 20, 40, 80, 160, 300):
                    cand_e = min(next_start, orig_e + de)
                    if cand_e - orig_s < min_note_ms or cand_e > target.duration_ms:
                        continue
                    n["end_ms"] = cand_e
                    n["_amp"] = estimate_note_amplitude(n, target, profile)
                    add_or_sub_note_cqt(C_synth, n, target, profile, sign=+1.0)
                    lc = local_window_loss(C_synth, target, w0, w1, note_for_f0=None)
                    add_or_sub_note_cqt(C_synth, n, target, profile, sign=-1.0)
                    if lc < best_loss * 0.992:
                        best_loss, best_e, best_amp = lc, cand_e, n["_amp"]

                n["end_ms"] = best_e

                # Test start-time deltas (small window so we lock precisely onto acoustic onset)
                for ds in (-45, -30, -15, 15, 30, 45):
                    cand_s = max(prev_end, orig_s + ds)
                    if best_e - cand_s < min_note_ms or cand_s < 0:
                        continue
                    n["start_ms"] = cand_s
                    n["_amp"] = estimate_note_amplitude(n, target, profile)
                    add_or_sub_note_cqt(C_synth, n, target, profile, sign=+1.0)
                    lc = local_window_loss(C_synth, target, w0, w1, note_for_f0=None)
                    add_or_sub_note_cqt(C_synth, n, target, profile, sign=-1.0)
                    if lc < best_loss * 0.992:
                        best_loss, best_s, best_amp = lc, cand_s, n["_amp"]

                n["start_ms"], n["end_ms"], n["_amp"] = best_s, best_e, best_amp
                add_or_sub_note_cqt(C_synth, n, target, profile, sign=+1.0)
                if best_s != orig_s or best_e != orig_e:
                    edits["boundary"] += 1

        # --- Operator C: False-Positive Pruning (Negative Residual / Ghost Killer) ---
        if allow_prune:
            kept = []
            for n in notes:
                f0 = max(0, ms_to_frame(n["start_ms"], target.sr, target.hop) - 1)
                f1 = min(T, ms_to_frame(n["end_ms"], target.sr, target.hop) + 1)
                loss_with = local_window_loss(C_synth, target, f0, f1, note_for_f0=None)
                add_or_sub_note_cqt(C_synth, n, target, profile, sign=-1.0)
                loss_without = local_window_loss(C_synth, target, f0, f1, note_for_f0=None)
                # Prune if removing the note actually IMPROVES audio-to-audio fit!
                if loss_without < loss_with * 0.998:
                    edits["pruned"] += 1
                    continue
                add_or_sub_note_cqt(C_synth, n, target, profile, sign=+1.0)
                kept.append(n)
            notes = kept

        # --- Operator D: Missing-Note Rescue (Positive Residual Islands) ---
        if allow_rescue:
            S_orig = target.cqt_log
            S_syn = np.log1p(6.0 * np.maximum(0.0, C_synth))
            pos_res = np.maximum(0.0, S_orig - S_syn)
            # Frame-wise unexplained energy
            frame_res = np.mean(pos_res, axis=0)
            frame_syn = np.mean(S_syn, axis=0)
            # Candidate gap: strong positive residual while synth is nearly silent (for monophonic)
            if monophonic:
                gap_mask = (frame_res > 0.16) & (frame_syn < 0.04) & (target.rms_db > -28.0)
                if target.f0_voiced is not None:
                    gap_mask = gap_mask & target.f0_voiced
            else:
                # For polyphonic, look for frames with high unexplained residual energy
                gap_mask = (frame_res > 0.24) & (target.rms_db > -26.0)

            min_gap_frames = max(5, ms_to_frame(min_note_ms, target.sr, target.hop))
            i = 0
            while i < T:
                if not gap_mask[i]:
                    i += 1
                    continue
                j = i
                while j < T and gap_mask[j]:
                    j += 1
                if j - i >= min_gap_frames:
                    # Extract candidate pitch for this residual island
                    if monophonic and target.f0_midi is not None and target.f0_voiced is not None:
                        vm = target.f0_voiced[i:j]
                        if np.any(vm):
                            cand_p = int(round(float(np.median(target.f0_midi[i:j][vm]))))
                        else:
                            cand_p, _ = _harmonic_comb_pitch(pos_res[:, i:j], profile, pmin, pmax)
                    else:
                        cand_p, _ = _harmonic_comb_pitch(pos_res[:, i:j], profile, pmin, pmax)

                    if pmin <= cand_p <= pmax:
                        cand = {
                            "start_ms": int(round(frame_to_ms(i, target.sr, target.hop))),
                            "end_ms": int(round(frame_to_ms(j, target.sr, target.hop))),
                            "pitch": cand_p,
                        }
                        cand["_amp"] = estimate_note_amplitude(cand, target, profile)
                        if cand["_amp"] >= 0.12:
                            loss_before = local_window_loss(C_synth, target, max(0, i - 1), min(T, j + 1), note_for_f0=None)
                            add_or_sub_note_cqt(C_synth, cand, target, profile, sign=+1.0)
                            loss_after = local_window_loss(C_synth, target, max(0, i - 1), min(T, j + 1), note_for_f0=None)
                            # Keep only if it meaningfully reduces audio residual (>= 6% reduction)
                            if loss_after < loss_before * 0.94:
                                notes.append(cand)
                                edits["rescued"] += 1
                            else:
                                add_or_sub_note_cqt(C_synth, cand, target, profile, sign=-1.0)
                i = j

        # --- Operator E: Unbroken Same-Pitch Merge (Monophonic) ---
        if allow_merge and monophonic and len(notes) >= 2:
            notes.sort(key=lambda x: (x["start_ms"], x["pitch"]))
            merged = [notes[0]]
            for nxt in notes[1:]:
                prev = merged[-1]
                gap_ms = nxt["start_ms"] - prev["end_ms"]
                if nxt["pitch"] == prev["pitch"] and -15 <= gap_ms <= 55:
                    # Check onset strength at boundary: low onset flux = unbroken vowel!
                    bf = ms_to_frame(nxt["start_ms"], target.sr, target.hop)
                    lo, hi = max(0, bf - 2), min(T, bf + 3)
                    peak_oenv = float(np.max(target.oenv_norm[lo:hi])) if hi > lo else 1.0
                    if peak_oenv < 0.70:
                        # Remove both, add merged, verify audio loss doesn't worsen
                        w0 = max(0, ms_to_frame(prev["start_ms"], target.sr, target.hop) - 1)
                        w1 = min(T, ms_to_frame(nxt["end_ms"], target.sr, target.hop) + 1)
                        l_before = local_window_loss(C_synth, target, w0, w1, note_for_f0=None)
                        add_or_sub_note_cqt(C_synth, prev, target, profile, sign=-1.0)
                        add_or_sub_note_cqt(C_synth, nxt, target, profile, sign=-1.0)
                        comb = {
                            "start_ms": prev["start_ms"],
                            "end_ms": max(prev["end_ms"], nxt["end_ms"]),
                            "pitch": prev["pitch"],
                        }
                        comb["_amp"] = estimate_note_amplitude(comb, target, profile)
                        add_or_sub_note_cqt(C_synth, comb, target, profile, sign=+1.0)
                        l_after = local_window_loss(C_synth, target, w0, w1, note_for_f0=None)
                        if l_after <= l_before * 1.005:
                            merged[-1] = comb
                            edits["merged"] += 1
                            continue
                        # Revert
                        add_or_sub_note_cqt(C_synth, comb, target, profile, sign=-1.0)
                        add_or_sub_note_cqt(C_synth, prev, target, profile, sign=+1.0)
                        add_or_sub_note_cqt(C_synth, nxt, target, profile, sign=+1.0)
                merged.append(nxt)
            notes = merged

        # Enforce clean non-overlapping ordering for monophonic stems
        notes.sort(key=lambda x: (x["start_ms"], x["pitch"]))
        if monophonic:
            for k in range(len(notes) - 1):
                if notes[k]["end_ms"] > notes[k + 1]["start_ms"]:
                    notes[k]["end_ms"] = notes[k + 1]["start_ms"]
            notes = [n for n in notes if n["end_ms"] - n["start_ms"] >= 35]

        # Re-render C_synth cleanly to prevent floating-point drift
        C_synth = render_notes_cqt(notes, target, profile)
        m = global_audio_metrics(notes, target, profile)
        history.append({"iter": it, "edits": edits, **m})
        total_edits = sum(edits.values())
        if verbose:
            print(
                f"    [AutoRefine iter {it}] loss={m['audio_loss']:.5f} cos={m['cqt_cosine_sim']:.4f} "
                f"notes={m['note_count']} edits={edits}"
            )
        if total_edits == 0:
            break

    clean_notes = [
        {"start_ms": int(n["start_ms"]), "end_ms": int(n["end_ms"]), "pitch": int(n["pitch"])}
        for n in notes
    ]
    report = {
        "mode": target.mode,
        "monophonic": monophonic,
        "harmonic_profile": [round(float(x), 4) for x in profile.harmonics],
        "initial": history[0],
        "final": history[-1],
        "iterations": history,
    }
    return clean_notes, report
