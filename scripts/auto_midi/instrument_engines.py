#!/usr/bin/env python3
"""Multi-Instrument Rough-MIDI + Analysis-by-Synthesis Engines (Piano, Guitar, Bass, Strings, Drums).

Supports every common stem type automatically:
  - piano / keyboard : Transkun 2.0 (SOTA Semi-CRF + Transformer) -> Polyphonic AbS Refiner
  - bass             : Bass-tuned Basic Pitch -> Monophonic WORLD-F0 + CQT AbS Refiner
  - guitar           : Polyphonic Guitar-tuned Basic Pitch -> Polyphonic AbS Refiner
  - strings / other  : Polyphonic Basic Pitch -> Polyphonic AbS Refiner
  - drums            : Multi-Band Spectral Transient + Envelope-Residual AbS Drum Engine
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

import librosa
import numpy as np

ROOT = Path(__file__).resolve().parent.parent.parent
COMPAT_DIR = ROOT / "scripts" / "auto_midi" / "compat"

if str(COMPAT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPAT_DIR))

from audio_midi import read_midi_notes
from auto_midi.audio_compare import (
    build_audio_target,
    fit_harmonic_profile,
    refine_midi_iterative,
    synthesize_midi_wav,
)


def classify_stem_mode(wav_path: Path | str) -> str:
    """Infer instrument mode from stem filename, falling back to acoustic classification."""
    name = Path(wav_path).stem.lower()
    if any(k in name for k in ("vocal", "voice", "sing", "lead_vox", "vox", "choir", "vocadito")):
        return "vocal"
    if any(k in name for k in ("drum", "perc", "kit", "beat", "snare", "kick")):
        return "drums"
    if any(k in name for k in ("piano", "keyboard", "keys", "rhodes", "epiano", "organ", "synth")):
        return "piano"
    if any(k in name for k in ("bass", "sub")):
        return "bass"
    if any(k in name for k in ("guitar", "gtr", "acoustic", "ukulele", "banjo")):
        return "guitar"
    if any(k in name for k in ("string", "violin", "cello", "viola", "brass", "horn", "flute", "wind", "sax")):
        return "strings"

    # Acoustic fallback: harmonic vs percussive ratio + spectral centroid
    try:
        y, sr = librosa.load(str(wav_path), sr=22050, mono=True, duration=15.0)
        y_h, y_p = librosa.effects.hpss(y)
        eh = float(np.sum(y_h ** 2)) + 1e-8
        ep = float(np.sum(y_p ** 2)) + 1e-8
        if ep / (eh + ep) > 0.62:
            return "drums"
        cent = float(np.mean(librosa.feature.spectral_centroid(y=y_h, sr=sr)))
        if cent < 420.0:
            return "bass"
    except Exception:
        pass
    return "other"


def run_transkun_piano(wav_path: Path) -> list[dict]:
    """Run Transkun 2.0 (SOTA open-source piano transcriber) on a piano/keyboard stem."""
    import pkg_resources
    import torch
    if not hasattr(torch.jit, "script"):
        torch.jit.script = lambda fn: fn  # PyTorch 2.16+ compatibility shim
    import moduleconf

    weight_path = pkg_resources.resource_filename("transkun.transcribe", "pretrained/2.0.pt")
    conf_path = pkg_resources.resource_filename("transkun.transcribe", "pretrained/2.0.conf")
    device = "cpu"

    conf_manager = moduleconf.parseFromFile(conf_path)
    TransKun = conf_manager["Model"].module.TransKun
    conf = conf_manager["Model"].config
    checkpoint = torch.load(weight_path, map_location=device, weights_only=False)
    model = TransKun(conf=conf).to(device)
    state_key = "best_state_dict" if "best_state_dict" in checkpoint else "state_dict"
    model.load_state_dict(checkpoint[state_key], strict=False)
    model.eval()

    # Load stereo or mono resampled to model.fs (44100 Hz)
    y, _ = librosa.load(str(wav_path), sr=int(model.fs), mono=False)
    if y.ndim == 1:
        audio = np.stack([y, y], axis=-1).astype(np.float32)
    else:
        audio = y.T.astype(np.float32)
        if audio.shape[1] == 1:
            audio = np.repeat(audio, 2, axis=1)
        elif audio.shape[1] > 2:
            audio = audio[:, :2]
    x = torch.from_numpy(audio).to(device)
    with torch.no_grad():
        notes_tk = model.transcribe(x, stepInSecond=None, segmentSizeInSecond=None, discardSecondHalf=False)

    out = []
    for n in notes_tk:
        s_ms = int(round(float(n.start) * 1000.0))
        e_ms = int(round(float(n.end) * 1000.0))
        p = int(round(float(n.pitch)))
        if e_ms > s_ms and 21 <= p <= 108:
            out.append({"start_ms": s_ms, "end_ms": e_ms, "pitch": p})
    out.sort(key=lambda d: (d["start_ms"], d["pitch"]))
    return out


def run_basic_pitch_instrument(
    wav_path: Path,
    *,
    mode: str,
    onset_thresh: float = 0.50,
    frame_thresh: float = 0.32,
    min_note_ms: float = 65.0,
) -> list[dict]:
    """Run Spotify Basic Pitch with instrument-appropriate frequency bounds & polyphony."""
    from basic_pitch import ICASSP_2022_MODEL_PATH
    from basic_pitch.inference import predict as bp_predict
    from basic_pitch.note_creation import model_output_to_notes
    from lead_vocal_postproc_lab import bp_events_to_dojo_notes, strip_extra_fields, MS_PER_BP_FRAME

    freq_map = {
        "piano": (27.5, 4200.0, False),
        "guitar": (75.0, 1400.0, False),
        "bass": (36.0, 420.0, True),
        "strings": (60.0, 2600.0, False),
        "other": (32.0, 3200.0, False),
    }
    fmin, fmax, melodia = freq_map.get(mode, (32.0, 3200.0, False))
    bp_out, _, _ = bp_predict(str(wav_path), ICASSP_2022_MODEL_PATH)
    _, ev = model_output_to_notes(
        bp_out,
        onset_thresh=onset_thresh,
        frame_thresh=frame_thresh,
        min_note_len=max(1, int(round(min_note_ms / MS_PER_BP_FRAME))),
        min_freq=fmin,
        max_freq=fmax,
        multiple_pitch_bends=False,
        melodia_trick=melodia,
    )
    notes = strip_extra_fields(bp_events_to_dojo_notes(ev))
    return [
        {"start_ms": int(n["start_ms"]), "end_ms": int(n["end_ms"]), "pitch": int(n["pitch"])}
        for n in notes
    ]


def transcribe_drums_auto(wav_path: Path, *, max_iters: int = 3) -> tuple[list[dict], dict[str, Any]]:
    """Multi-Band Spectral Transient + Envelope-Residual Analysis-by-Synthesis Drum Transcriber.

    Detects GM drum hits:
      - 36 (Acoustic Bass Drum / Kick)  : 35–115 Hz punch
      - 38 (Acoustic Snare)             : 160–380 Hz body + 1.5–5.5 kHz wire snap
      - 42 (Closed Hi-Hat)              : 6.5–14 kHz crisp transient (short decay)
      - 46 (Open Hi-Hat / Crash)        : 5.5–14 kHz sustained shimmer
    Refines hits iteratively by minimizing multi-band envelope residual.
    """
    y, sr = librosa.load(str(wav_path), sr=22050, mono=True)
    hop = 256
    S = np.abs(librosa.stft(y, n_fft=2048, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=2048)
    times_ms = librosa.frames_to_time(np.arange(S.shape[1]), sr=sr, hop_length=hop) * 1000.0

    def band_env(f_lo: float, f_hi: float) -> np.ndarray:
        mask = (freqs >= f_lo) & (freqs <= f_hi)
        e = np.sqrt(np.mean(S[mask, :] ** 2, axis=0))
        pk = float(np.percentile(e, 99.5)) + 1e-8
        return np.clip(e / pk, 0.0, 2.0)

    def band_onset(env: np.ndarray) -> np.ndarray:
        diff = np.maximum(0.0, np.diff(env, prepend=env[0]))
        pk = float(np.percentile(diff, 99.0)) + 1e-8
        return diff / pk

    e_kick = band_env(35, 115)
    e_snare_body = band_env(160, 380)
    e_snare_wire = band_env(1500, 5500)
    e_snare = np.sqrt(e_snare_body * e_snare_wire)
    e_hat = band_env(6500, 14000)

    o_kick = band_onset(e_kick)
    o_snare = band_onset(e_snare)
    o_hat = band_onset(e_hat)

    bands = [
        (36, e_kick, o_kick, 0.28, 6, 80),    # Kick: decay ~6 frames, dur 80 ms
        (38, e_snare, o_snare, 0.28, 7, 90),  # Snare: decay ~7 frames, dur 90 ms
        (42, e_hat, o_hat, 0.25, 4, 55),      # Hi-Hat: decay ~4 frames, dur 55 ms
    ]

    notes: list[dict] = []
    band_reports = {}

    for gm_pitch, env, oenv, thresh, decay_f, dur_ms in bands:
        # Stage 1: peak-picked onset candidates
        peaks = librosa.util.peak_pick(
            oenv, pre_max=3, post_max=3, pre_avg=4, post_avg=4, delta=thresh, wait=5
        )
        hits = [int(p) for p in peaks if env[p] >= 0.14]

        # Stage 2: Envelope-Residual Analysis-by-Synthesis refinement
        T = len(env)
        kernel = np.exp(-np.arange(decay_f * 3, dtype=np.float32) / float(decay_f))

        def synth_band(hit_list: list[int]) -> np.ndarray:
            syn = np.zeros(T, dtype=np.float32)
            for h in hit_list:
                end = min(T, h + len(kernel))
                amp = float(env[h])
                syn[h:end] = np.maximum(syn[h:end], amp * kernel[: end - h])
            return syn

        init_loss = float(np.mean(np.abs(env - synth_band(hits))))
        for _ in range(max_iters):
            # Prune hits whose removal reduces envelope L1 residual
            kept = []
            for idx, h in enumerate(hits):
                syn_with = synth_band(hits)
                without = hits[:idx] + hits[idx + 1 :]
                syn_without = synth_band(without)
                w0, w1 = max(0, h - 2), min(T, h + decay_f * 2)
                if np.sum(np.abs(env[w0:w1] - syn_without[w0:w1])) < np.sum(np.abs(env[w0:w1] - syn_with[w0:w1])):
                    continue
                kept.append(h)
            hits = kept

            # Rescue missed hits from strong positive residual peaks
            res = np.maximum(0.0, env - synth_band(hits))
            res_o = band_onset(res)
            cand_peaks = librosa.util.peak_pick(
                res_o, pre_max=3, post_max=3, pre_avg=4, post_avg=4, delta=thresh * 1.15, wait=6
            )
            added = 0
            for cp in cand_peaks:
                if res[cp] < 0.22 or any(abs(int(cp) - h) <= 4 for h in hits):
                    continue
                w0, w1 = max(0, int(cp) - 2), min(T, int(cp) + decay_f * 2)
                l_before = float(np.sum(np.abs(env[w0:w1] - synth_band(hits)[w0:w1])))
                l_after = float(np.sum(np.abs(env[w0:w1] - synth_band(hits + [int(cp)])[w0:w1])))
                if l_after < l_before * 0.90:
                    hits.append(int(cp))
                    added += 1
            hits.sort()
            if added == 0:
                break

        final_loss = float(np.mean(np.abs(env - synth_band(hits))))
        band_reports[str(gm_pitch)] = {
            "hits": len(hits),
            "init_env_loss": round(init_loss, 4),
            "final_env_loss": round(final_loss, 4),
        }

        for h in hits:
            pitch = gm_pitch
            # Distinguish Open Hi-Hat (46) from Closed Hi-Hat (42) by tail sustain
            if gm_pitch == 42 and h + 8 < T and float(np.mean(env[h + 4 : h + 9])) > 0.35 * float(env[h]):
                pitch = 46
                d_ms = 180
            else:
                d_ms = dur_ms
            s_ms = int(round(float(times_ms[h])))
            notes.append({"start_ms": s_ms, "end_ms": s_ms + d_ms, "pitch": pitch})

    notes.sort(key=lambda d: (d["start_ms"], d["pitch"]))
    meta = {
        "wav": str(wav_path),
        "mode": "drums",
        "final_count": len(notes),
        "bands": band_reports,
    }
    return notes, meta


def transcribe_instrument_auto(
    wav_path: Path | str,
    *,
    mode: str | None = None,
    use_autorefine: bool = True,
    max_iters: int = 4,
    export_synth_dir: Path | None = None,
    verbose: bool = False,
) -> tuple[list[dict], dict[str, Any]]:
    """Run full self-contained Instrument WAV -> Rough MIDI -> Analysis-by-Synthesis Refined MIDI."""
    wav_path = Path(wav_path)
    if mode is None:
        mode = classify_stem_mode(wav_path)

    if mode == "drums":
        return transcribe_drums_auto(wav_path, max_iters=max_iters)

    # Stage 1: Specialist Rough MIDI
    engine_used = "basic_pitch"
    if mode == "piano":
        try:
            stage1 = run_transkun_piano(wav_path)
            engine_used = "transkun_2.0"
            # If Transkun (acoustic-piano specialist) returns very few notes on an active
            # electric-keyboard / organ / synth stem, fall back to Basic Pitch automatically.
            if len(stage1) < 3:
                bp_fallback = run_basic_pitch_instrument(wav_path, mode="piano")
                if len(bp_fallback) > len(stage1) + 2:
                    stage1 = bp_fallback
                    engine_used = "basic_pitch (keyboard fallback)"
        except Exception as exc:
            if verbose:
                print(f"    [piano] Transkun unavailable ({exc}), falling back to Basic Pitch")
            stage1 = run_basic_pitch_instrument(wav_path, mode="piano")
    else:
        stage1 = run_basic_pitch_instrument(wav_path, mode=mode)

    # Stage 2: Timbre-Matched Analysis-by-Synthesis Iterative Refinement
    monophonic = mode == "bass"
    target = build_audio_target(wav_path, mode=mode, extract_world=monophonic)

    if export_synth_dir is not None:
        prof = fit_harmonic_profile(target, stage1)
        synthesize_midi_wav(stage1, target, prof, Path(export_synth_dir) / f"{wav_path.stem}_iter0_synth.wav")

    if use_autorefine:
        refined, refine_report = refine_midi_iterative(
            stage1,
            target,
            max_iters=max_iters,
            monophonic=monophonic,
            # For Transkun piano, keep its micro-timing/polyphony intact and be conservative on rescue
            allow_rescue=(engine_used != "transkun_2.0"),
            verbose=verbose,
        )
    else:
        refined = stage1
        refine_report = {"skipped": True}

    if export_synth_dir is not None:
        prof = fit_harmonic_profile(target, refined)
        synthesize_midi_wav(refined, target, prof, Path(export_synth_dir) / f"{wav_path.stem}_final_synth.wav")

    meta = {
        "wav": str(wav_path),
        "mode": mode,
        "engine": engine_used,
        "stage1_count": len(stage1),
        "final_count": len(refined),
        "refine_report": refine_report,
    }
    return refined, meta
