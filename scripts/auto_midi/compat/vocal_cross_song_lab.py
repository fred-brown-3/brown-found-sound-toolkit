#!/usr/bin/env python3
"""Cross-song monophonic vocal lab: Ramen (`lead`) + Suddenly, I Knew (`suddenly_lead_v1`).

Adds physics-based pYIN octave-ghost rejection (+12 / +19 st above true f0) to
Vocal Envelope Merge, sweeps joint Basic Pitch parameters across BOTH songs,
and pushes top `suddenly_lead_v1` experiments into MIDI Dojo Studio's SQLite DB.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import itertools
import json
from pathlib import Path
import sqlite3
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_midi import score_notes, pitch_name
from lead_vocal_postproc_lab import (
    bp_events_to_dojo_notes,
    strip_extra_fields,
    extract_audio_features,
    region_stats,
    postprocess_monophonic_vocal,
    push_experiment,
    MS_PER_BP_FRAME,
)

from basic_pitch.inference import predict
from basic_pitch.note_creation import model_output_to_notes
from basic_pitch import ICASSP_2022_MODEL_PATH
import librosa


def add_pyin_to_feat(feat: dict, fmin: float = 75.0, fmax: float = 1100.0) -> dict:
    f0, _, vprob = librosa.pyin(
        feat["y"], fmin=fmin, fmax=fmax, sr=feat["sr"], frame_length=2048, hop_length=feat["hop"]
    )
    midi_f0 = np.full_like(f0, np.nan, dtype=float)
    valid = np.isfinite(f0) & (f0 > 0)
    midi_f0[valid] = 69.0 + 12.0 * np.log2(f0[valid] / 440.0)
    feat["midi_f0"] = midi_f0
    feat["vprob"] = vprob
    return feat


def reject_harmonic_ghosts(notes: list[dict], feat: dict) -> list[dict]:
    """Reject monophonic vocal octave/harmonic ghosts (+12 or +19 semitones above true pYIN f0)."""
    times = feat["times_ms"]
    midi_f0 = feat["midi_f0"]
    vprob = feat["vprob"]
    kept = []
    for n in notes:
        mask = (times >= n["start_ms"]) & (times <= n["end_ms"]) & np.isfinite(midi_f0) & (vprob >= 0.15)
        if np.sum(mask) >= 3:
            med_f0 = float(np.median(midi_f0[mask]))
            diff = n["pitch"] - med_f0
            # Reject 2nd harmonic (+12 st ± 1.5) or 3rd harmonic (+19 st ± 1.5)
            if abs(diff - 12.0) <= 1.5 or abs(diff - 19.0) <= 1.5:
                continue
        kept.append(n)
    return kept


def postprocess_vocal_v2(
    notes: list[dict],
    feat: dict,
    *,
    max_vibrato_ms: int = 180,
    max_merge_gap_ms: int = 160,
    max_rms_dip_db: float = 7.5,
    max_boundary_oenv: float = 1.05,
    min_final_dur_ms: int = 80,
) -> list[dict]:
    # Step 0: Reject octave/harmonic ghosts using pYIN fundamental f0 BEFORE monophonic cleanup
    cleaned = reject_harmonic_ghosts(notes, feat)
    # Step 1-3: Monophonic cleanup, vibrato absorption, continuous-voicing same-pitch merge
    return postprocess_monophonic_vocal(
        cleaned,
        feat,
        max_vibrato_ms=max_vibrato_ms,
        max_merge_gap_ms=max_merge_gap_ms,
        max_rms_dip_db=max_rms_dip_db,
        max_boundary_oenv=max_boundary_oenv,
        min_final_dur_ms=min_final_dur_ms,
    )


def load_trial(trial_dir: Path):
    wav_path = trial_dir / "original.wav"
    review = json.loads((trial_dir / "review.json").read_text())
    duration_ms = round((review["end_sample"] - review["start_sample"]) * 1000 / review["sample_rate"])
    feat = add_pyin_to_feat(extract_audio_features(wav_path))
    model_output, _, _ = predict(str(wav_path), ICASSP_2022_MODEL_PATH)
    return wav_path, review["notes"], duration_ms, feat, model_output


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true")
    args = ap.parse_args()

    ramen_dir = ROOT / "midi-dojo" / "data" / "ramen-review" / "lead"
    sud_dir = ROOT / "midi-dojo" / "data" / "custom-review" / "suddenly_lead_v1"

    print("Loading Ramen `lead` and Suddenly `suddenly_lead_v1`...")
    _, r_ref, r_dur, r_feat, r_out = load_trial(ramen_dir)
    _, s_ref, s_dur, s_feat, s_out = load_trial(sud_dir)

    # Joint sweep across BOTH songs
    onset_grid = [0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.65]
    frame_grid = [0.30, 0.35, 0.40, 0.45, 0.50]
    min_ms_grid = [100, 120, 140]

    joint = []
    for on_t, fr_t, min_ms in itertools.product(onset_grid, frame_grid, min_ms_grid):
        min_frames = max(1, int(round(min_ms / MS_PER_BP_FRAME)))
        _, r_ev = model_output_to_notes(
            r_out, onset_thresh=on_t, frame_thresh=fr_t, min_note_len=min_frames,
            min_freq=80.0, max_freq=1000.0, multiple_pitch_bends=False, melodia_trick=True,
        )
        _, s_ev = model_output_to_notes(
            s_out, onset_thresh=on_t, frame_thresh=fr_t, min_note_len=min_frames,
            min_freq=80.0, max_freq=1000.0, multiple_pitch_bends=False, melodia_trick=True,
        )
        r_notes = strip_extra_fields(postprocess_vocal_v2(bp_events_to_dojo_notes(r_ev), r_feat))
        s_notes = strip_extra_fields(postprocess_vocal_v2(bp_events_to_dojo_notes(s_ev), s_feat))
        r_sc = score_notes(r_ref, r_notes, r_dur)
        s_sc = score_notes(s_ref, s_notes, s_dur)
        mean_on = 0.5 * (r_sc["onset"]["f1"] + s_sc["onset"]["f1"])
        mean_off = 0.5 * (r_sc["offset"]["f1"] + s_sc["offset"]["f1"])
        joint.append((mean_on, mean_off, on_t, fr_t, min_ms, r_sc, s_sc, r_notes, s_notes))

    joint.sort(key=lambda x: (x[0], x[1]), reverse=True)
    print("\n=== Top 12 Joint Configurations (Ramen + Suddenly) with Vocal V2 (Octave-Ghost + Envelope Merge) ===")
    for i, (m_on, m_off, on_t, fr_t, min_ms, r_sc, s_sc, r_n, s_n) in enumerate(joint[:12]):
        print(
            f"  #{i+1:2d} MeanOnF1={m_on:.4f} | "
            f"Ramen OnF1={r_sc['onset']['f1']:.4f} (TP={r_sc['onset']['tp']} FP={r_sc['onset']['fp']} FN={r_sc['onset']['fn']}) | "
            f"Suddenly OnF1={s_sc['onset']['f1']:.4f} OffF1={s_sc['offset']['f1']:.4f} "
            f"(TP={s_sc['onset']['tp']} FP={s_sc['onset']['fp']} FN={s_sc['onset']['fn']} n={len(s_n)}) | "
            f"on={on_t:.2f} fr={fr_t:.2f} min={min_ms}ms"
        )

    # Show detailed notes for top joint winner on Suddenly
    best = joint[0]
    _, _, on_t, fr_t, min_ms, r_sc, s_sc, r_notes, s_notes = best
    print(f"\n=== Best Joint Winner on suddenly_lead_v1 (on={on_t:.2f}, fr={fr_t:.2f}, min={min_ms}ms) ===")
    for n in s_notes:
        print(f"  pred: {pitch_name(n['pitch']):3s} ({n['pitch']})  {n['start_ms']:4d}–{n['end_ms']:4d} ms  (dur {n['end_ms']-n['start_ms']:4d} ms)")
    print("Diagnostics:")
    for d in s_sc["diagnostics"]:
        print("  !", d["message"])

    # Also show best Suddenly-only V2 run
    best_sud = max(joint, key=lambda x: (x[6]["onset"]["f1"], x[6]["offset"]["f1"], -x[6]["onset"]["fp"]))
    print(f"\n=== Best Suddenly-Only V2 (on={best_sud[2]:.2f}, fr={best_sud[3]:.2f}, min={best_sud[4]}ms) ===")
    print(f"  Suddenly OnF1={best_sud[6]['onset']['f1']:.4f} OffF1={best_sud[6]['offset']['f1']:.4f} (n={len(best_sud[8])}) | Ramen OnF1={best_sud[5]['onset']['f1']:.4f}")
    for n in best_sud[8]:
        print(f"  pred: {pitch_name(n['pitch']):3s} ({n['pitch']})  {n['start_ms']:4d}–{n['end_ms']:4d} ms  (dur {n['end_ms']-n['start_ms']:4d} ms)")

    if args.push:
        db_path = ROOT / "midi-dojo" / "data" / "ramen-review" / "submissions.sqlite3"
        # Push 3 clean runs for suddenly_lead_v1:
        # 1. BP Default Raw
        _, def_ev = model_output_to_notes(
            s_out, onset_thresh=0.50, frame_thresh=0.30,
            min_note_len=max(1, int(round(127.7 / MS_PER_BP_FRAME))),
            min_freq=None, max_freq=None, multiple_pitch_bends=False, melodia_trick=True,
        )
        def_notes = strip_extra_fields(bp_events_to_dojo_notes(def_ev))
        def_sc = score_notes(s_ref, def_notes, s_dur)
        eid1 = push_experiment(
            db_path, "suddenly_lead_v1",
            "BP Default (0.50 / 0.30 / 128ms) [Raw]",
            dict(onset_threshold=0.50, frame_threshold=0.30, minimum_note_ms=127.7, melodia_trick=True),
            def_notes, def_sc,
        )
        # 2. Best Joint V2 (Octave-Ghost + Envelope Merge)
        eid2 = push_experiment(
            db_path, "suddenly_lead_v1",
            f"Vocal V2 Joint ({on_t:.2f} / {fr_t:.2f} / {min_ms}ms) + Ghost/Envelope",
            dict(onset_threshold=on_t, frame_threshold=fr_t, minimum_note_ms=min_ms,
                 minimum_frequency=80.0, maximum_frequency=1000.0, melodia_trick=True,
                 postproc="vocal_v2_ghost_envelope"),
            s_notes, s_sc,
        )
        # 3. Best Suddenly-only V2 if different
        if (best_sud[2], best_sud[3], best_sud[4]) != (on_t, fr_t, min_ms):
            eid3 = push_experiment(
                db_path, "suddenly_lead_v1",
                f"Vocal V2 Ballad ({best_sud[2]:.2f} / {best_sud[3]:.2f} / {best_sud[4]}ms) + Ghost/Envelope",
                dict(onset_threshold=best_sud[2], frame_threshold=best_sud[3], minimum_note_ms=best_sud[4],
                     minimum_frequency=80.0, maximum_frequency=1000.0, melodia_trick=True,
                     postproc="vocal_v2_ghost_envelope"),
                best_sud[8], best_sud[6],
            )
            print(f"Pushed experiments #{eid1}, #{eid2}, #{eid3} to suddenly_lead_v1!")
        else:
            print(f"Pushed experiments #{eid1}, #{eid2} to suddenly_lead_v1!")


if __name__ == "__main__":
    main()
