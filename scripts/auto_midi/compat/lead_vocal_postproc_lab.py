#!/usr/bin/env python3
"""Scientific lab for monophonic vocal WAV-to-MIDI decoding & post-processing.

1. Inspects Basic Pitch raw posteriors + audio RMS/onset_strength at key boundaries
   (true syllable splits vs false vibrato/formant splits).
2. Evaluates principled, generalizable vocal post-processing rules:
   - Monophonic overlap cleanup
   - Vibrato ±1st spike absorption + continuous-RMS same-pitch merge
   - Consonant-to-vowel onset refinement (optional test)
   - Hysteresis / adaptive decoding on Basic Pitch posteriors
3. Saves top distinct experiments directly into MIDI Dojo Studio's SQLite
   `experiments` table when --push is passed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_midi import score_notes, pitch_name

from basic_pitch.inference import predict
from basic_pitch.note_creation import model_output_to_notes
from basic_pitch import ICASSP_2022_MODEL_PATH
import librosa

MS_PER_BP_FRAME = 256.0 / 22050.0 * 1000.0  # 11.609977 ms


def bp_events_to_dojo_notes(note_events) -> list[dict]:
    out = []
    for start_s, end_s, pitch, amp, _bends in note_events:
        s_ms = int(round(float(start_s) * 1000.0))
        e_ms = int(round(float(end_s) * 1000.0))
        if e_ms > s_ms:
            out.append({
                "start_ms": s_ms,
                "end_ms": e_ms,
                "pitch": int(pitch),
                "amp": round(float(amp), 4),
            })
    out.sort(key=lambda n: (n["start_ms"], n["pitch"]))
    return out


def strip_extra_fields(notes: list[dict]) -> list[dict]:
    return [{"start_ms": int(n["start_ms"]), "end_ms": int(n["end_ms"]), "pitch": int(n["pitch"])} for n in notes]


def extract_audio_features(wav_path: Path):
    y, sr = librosa.load(str(wav_path), sr=22050, mono=True)
    hop = 128  # 5.805 ms
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop)[0]
    rms_db = librosa.amplitude_to_db(rms, ref=np.max)
    oenv = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    # Normalize onset strength by its 95th percentile so threshold is recording-agnostic
    oenv_norm = oenv / max(1e-6, float(np.percentile(oenv, 95)))
    times_ms = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=hop) * 1000.0
    return {
        "y": y,
        "sr": sr,
        "hop": hop,
        "rms_db": rms_db,
        "oenv": oenv,
        "oenv_norm": oenv_norm,
        "times_ms": times_ms,
    }


def region_stats(feat: dict, t0_ms: float, t1_ms: float) -> dict:
    times = feat["times_ms"]
    mask = (times >= t0_ms) & (times <= t1_ms)
    if not np.any(mask):
        idx = int(np.argmin(np.abs(times - 0.5 * (t0_ms + t1_ms))))
        return {
            "min_rms_db": float(feat["rms_db"][idx]),
            "med_rms_db": float(feat["rms_db"][idx]),
            "max_oenv_norm": float(feat["oenv_norm"][idx]),
        }
    return {
        "min_rms_db": float(np.min(feat["rms_db"][mask])),
        "med_rms_db": float(np.median(feat["rms_db"][mask])),
        "max_oenv_norm": float(np.max(feat["oenv_norm"][mask])),
    }


def postprocess_monophonic_vocal(
    notes: list[dict],
    feat: dict,
    *,
    max_vibrato_ms: int = 170,
    max_merge_gap_ms: int = 160,
    max_rms_dip_db: float = 7.5,
    max_boundary_oenv: float = 1.05,
    enforce_monophonic: bool = True,
    absorb_vibrato: bool = True,
    merge_continuous_same_pitch: bool = True,
    min_final_dur_ms: int = 80,
) -> list[dict]:
    """Principled acoustic post-processing for monophonic lead vocals.

    1. Monophonic cleanup: if two notes start within 25 ms, keep the stronger/longer one;
       otherwise truncate the earlier note at the next note's onset (if overlap > 0).
    2. Vibrato ±1 semitone spike absorption: if a brief note (<= max_vibrato_ms) is
       ±1 semitone from both its predecessor and successor (which share the same pitch),
       and RMS stays continuous across the span, absorb it into one held note.
    3. Continuous-voicing same-pitch merge: if two adjacent notes have the same pitch
       with gap <= max_merge_gap_ms, check the boundary window [prev.end - 25ms, next.start + 25ms].
       If RMS does not dip more than max_rms_dip_db below the mean of the two notes'
       median RMS AND onset_strength stays below max_boundary_oenv, merge them into one held note.
       (True re-articulated syllables like "feel-ing | brand" or "Chi- | cken" show a clear
       RMS dip or consonant onset spike and are preserved!)
    """
    if not notes:
        return []
    cur = [dict(n) for n in sorted(notes, key=lambda x: (x["start_ms"], -x.get("amp", 0.5)))]

    # 1. Monophonic cleanup
    if enforce_monophonic:
        mono = []
        for n in cur:
            if not mono:
                mono.append(n)
                continue
            prev = mono[-1]
            # Simultaneous onset collision (chord/harmonic bleed on monophonic lead)
            if abs(n["start_ms"] - prev["start_ms"]) <= 25:
                # Keep higher amplitude (or longer)
                if n.get("amp", 0.5) > prev.get("amp", 0.5):
                    mono[-1] = n
                continue
            # Truncate previous note if it overlaps new onset
            if prev["end_ms"] > n["start_ms"]:
                # If new note is completely nested inside prev and much shorter, drop it if tiny
                if n["end_ms"] <= prev["end_ms"] and (n["end_ms"] - n["start_ms"]) < 70:
                    continue
                prev["end_ms"] = n["start_ms"]
            mono.append(n)
        cur = [n for n in mono if (n["end_ms"] - n["start_ms"]) >= 30]

    # 2. Vibrato ±1 semitone spike absorption (A -> A±1 -> A)
    if absorb_vibrato and len(cur) >= 3:
        changed = True
        while changed:
            changed = False
            out = []
            i = 0
            while i < len(cur):
                if (
                    i + 2 < len(cur)
                    and cur[i]["pitch"] == cur[i + 2]["pitch"]
                    and abs(cur[i + 1]["pitch"] - cur[i]["pitch"]) == 1
                    and (cur[i + 1]["end_ms"] - cur[i + 1]["start_ms"]) <= max_vibrato_ms
                    and (cur[i + 1]["start_ms"] - cur[i]["end_ms"]) <= 80
                    and (cur[i + 2]["start_ms"] - cur[i + 1]["end_ms"]) <= 80
                ):
                    a, mid, b = cur[i], cur[i + 1], cur[i + 2]
                    sa = region_stats(feat, a["start_ms"], a["end_ms"])
                    sb = region_stats(feat, b["start_ms"], b["end_ms"])
                    smid = region_stats(feat, mid["start_ms"], mid["end_ms"])
                    ref_rms = 0.5 * (sa["med_rms_db"] + sb["med_rms_db"])
                    dip = ref_rms - smid["min_rms_db"]
                    if dip <= max_rms_dip_db and smid["max_oenv_norm"] <= max_boundary_oenv:
                        merged = dict(a)
                        merged["end_ms"] = b["end_ms"]
                        merged["amp"] = max(a.get("amp", 0.5), b.get("amp", 0.5))
                        out.append(merged)
                        i += 3
                        changed = True
                        continue
                out.append(cur[i])
                i += 1
            cur = out

    # 3. Continuous-voicing same-pitch merge (A -> A)
    if merge_continuous_same_pitch and len(cur) >= 2:
        changed = True
        while changed:
            changed = False
            out = [cur[0]]
            for n in cur[1:]:
                prev = out[-1]
                gap = n["start_ms"] - prev["end_ms"]
                if n["pitch"] == prev["pitch"] and -10 <= gap <= max_merge_gap_ms:
                    s_prev = region_stats(feat, prev["start_ms"], prev["end_ms"])
                    s_next = region_stats(feat, n["start_ms"], n["end_ms"])
                    # Check boundary zone around the split
                    b0 = min(prev["end_ms"], n["start_ms"]) - 25
                    b1 = max(prev["end_ms"], n["start_ms"]) + 25
                    s_bnd = region_stats(feat, b0, b1)
                    ref_rms = 0.5 * (s_prev["med_rms_db"] + s_next["med_rms_db"])
                    dip = ref_rms - s_bnd["min_rms_db"]
                    if dip <= max_rms_dip_db and s_bnd["max_oenv_norm"] <= max_boundary_oenv:
                        prev["end_ms"] = max(prev["end_ms"], n["end_ms"])
                        prev["amp"] = max(prev.get("amp", 0.5), n.get("amp", 0.5))
                        changed = True
                        continue
                out.append(n)
            cur = out

    cur = [n for n in cur if (n["end_ms"] - n["start_ms"]) >= min_final_dur_ms]
    return cur


def inspect_boundaries(feat: dict, model_output: dict):
    print("\n=== Acoustic Boundary Comparison: False Splits vs True Syllable Splits ===")
    cases = [
        ("FALSE SPLIT: C4 mid-vowel (642-847, split ~805ms)", 642, 800, 805, 960),
        ("FALSE SPLIT: A#3 vibrato (2450-2578 -> 2690-2887)", 2450, 2578, 2690, 2887),
        ("TRUE SPLIT:  feel-ing | brand (A#3 2207-2476 -> A#3 2502-2940)", 2207, 2476, 2502, 2940),
        ("TRUE SPLIT:  Chi- | cken (G3 4509-4705 -> G3 4705-4834)", 4509, 4705, 4705, 4834),
    ]
    for label, a0, a1, b0, b1 in cases:
        sa = region_stats(feat, a0, a1)
        sb = region_stats(feat, b0, b1)
        s_bnd = region_stats(feat, min(a1, b0) - 25, max(a1, b0) + 25)
        ref_rms = 0.5 * (sa["med_rms_db"] + sb["med_rms_db"])
        dip = ref_rms - s_bnd["min_rms_db"]
        print(f"  {label}")
        print(f"    ref_rms={ref_rms:5.1f}dB  bnd_min_rms={s_bnd['min_rms_db']:5.1f}dB  dip={dip:4.1f}dB  bnd_max_oenv_norm={s_bnd['max_oenv_norm']:.2f}")

    # Inspect Basic Pitch raw note & onset posteriors around missed A#3 (MIDI 58 -> bin 58-21=37) at 1600-1900 ms
    print("\n=== Basic Pitch Posteriors around Missed A#3 (ref 1670-1870 ms, MIDI 58) ===")
    note_mat = model_output["note"]   # (T, 88), bin 0 = MIDI 21 (A0)
    onset_mat = model_output["onset"]
    for t_ms in range(1600, 1920, 23):
        f = int(round(t_ms / MS_PER_BP_FRAME))
        if f >= len(note_mat):
            break
        # Check MIDI 57 (A3), 58 (A#3), 59 (B3), 60 (C4)
        vals = " ".join(
            f"{pitch_name(m)}:n={note_mat[f, m-21]:.2f}/o={onset_mat[f, m-21]:.2f}"
            for m in (57, 58, 59, 60)
        )
        print(f"  {t_ms:4d}ms | {vals}")


def push_experiment(db_path: Path, trial_id: str, label: str, params: dict, notes: list[dict], scorecard: dict):
    when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    clean_notes = strip_extra_fields(notes)
    with sqlite3.connect(db_path) as con:
        # Remove any previous run with exact same label so re-runs stay clean
        con.execute("DELETE FROM experiments WHERE trial=? AND label=?", (trial_id, label))
        cur = con.execute(
            "INSERT INTO experiments(trial, created_at, label, params, notes, scorecard) VALUES(?,?,?,?,?,?)",
            (trial_id, when, label, json.dumps(params), json.dumps(clean_notes), json.dumps(scorecard)),
        )
        con.commit()
        return cur.lastrowid


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true", help="Push top experiments into MIDI Dojo SQLite DB")
    args = ap.parse_args()

    trial_dir = ROOT / "midi-dojo" / "data" / "ramen-review" / "lead"
    wav_path = trial_dir / "original.wav"
    review = json.loads((trial_dir / "review.json").read_text())
    ref_notes = review["notes"]
    duration_ms = round((review["end_sample"] - review["start_sample"]) * 1000 / review["sample_rate"])

    feat = extract_audio_features(wav_path)
    model_output, _, _ = predict(str(wav_path), ICASSP_2022_MODEL_PATH)
    inspect_boundaries(feat, model_output)

    # Test combinations of Basic Pitch decoding + vocal post-processing
    print("\n=== Post-Processing Experiments on Basic Pitch Output ===")
    configs = [
        ("BP Default (0.50 / 0.30 / 128ms) [Raw]",
         dict(onset_threshold=0.50, frame_threshold=0.30, minimum_note_ms=127.7, minimum_frequency=None, maximum_frequency=None, melodia_trick=True),
         None),
        ("BP Tuned Vocal (0.30 / 0.40 / 120ms, 85-900Hz) [Raw]",
         dict(onset_threshold=0.30, frame_threshold=0.40, minimum_note_ms=120.0, minimum_frequency=85.0, maximum_frequency=900.0, melodia_trick=True),
         None),
        ("BP Sensitive (0.25 / 0.25 / 85ms, 85-900Hz) [Raw]",
         dict(onset_threshold=0.25, frame_threshold=0.25, minimum_note_ms=85.0, minimum_frequency=85.0, maximum_frequency=900.0, melodia_trick=True),
         None),
        ("BP Default + Vocal Envelope Merge",
         dict(onset_threshold=0.50, frame_threshold=0.30, minimum_note_ms=127.7, minimum_frequency=85.0, maximum_frequency=900.0, melodia_trick=True),
         dict(max_vibrato_ms=170, max_merge_gap_ms=160, max_rms_dip_db=7.5, max_boundary_oenv=1.05)),
        ("BP Tuned (0.30 / 0.40 / 120ms) + Vocal Envelope Merge",
         dict(onset_threshold=0.30, frame_threshold=0.40, minimum_note_ms=120.0, minimum_frequency=85.0, maximum_frequency=900.0, melodia_trick=True),
         dict(max_vibrato_ms=170, max_merge_gap_ms=160, max_rms_dip_db=7.5, max_boundary_oenv=1.05)),
        ("BP Sensitive (0.25 / 0.25 / 85ms) + Vocal Envelope Merge",
         dict(onset_threshold=0.25, frame_threshold=0.25, minimum_note_ms=85.0, minimum_frequency=85.0, maximum_frequency=900.0, melodia_trick=True),
         dict(max_vibrato_ms=170, max_merge_gap_ms=160, max_rms_dip_db=7.5, max_boundary_oenv=1.05)),
        ("BP Mid (0.30 / 0.30 / 90ms) + Vocal Envelope Merge",
         dict(onset_threshold=0.30, frame_threshold=0.30, minimum_note_ms=90.0, minimum_frequency=85.0, maximum_frequency=900.0, melodia_trick=True),
         dict(max_vibrato_ms=170, max_merge_gap_ms=160, max_rms_dip_db=7.5, max_boundary_oenv=1.05)),
        ("BP LowFrame (0.35 / 0.20 / 85ms) + Vocal Envelope Merge",
         dict(onset_threshold=0.35, frame_threshold=0.20, minimum_note_ms=85.0, minimum_frequency=85.0, maximum_frequency=900.0, melodia_trick=True),
         dict(max_vibrato_ms=170, max_merge_gap_ms=160, max_rms_dip_db=7.5, max_boundary_oenv=1.05)),
    ]

    db_path = ROOT / "midi-dojo" / "data" / "ramen-review" / "submissions.sqlite3"
    run_outputs = []
    for label, bp_p, pp_p in configs:
        min_frames = max(1, int(round(bp_p["minimum_note_ms"] / MS_PER_BP_FRAME)))
        _, events = model_output_to_notes(
            model_output,
            onset_thresh=bp_p["onset_threshold"],
            frame_thresh=bp_p["frame_threshold"],
            min_note_len=min_frames,
            min_freq=bp_p["minimum_frequency"],
            max_freq=bp_p["maximum_frequency"],
            multiple_pitch_bends=False,
            melodia_trick=bp_p["melodia_trick"],
        )
        notes = bp_events_to_dojo_notes(events)
        if pp_p is not None:
            notes = postprocess_monophonic_vocal(notes, feat, **pp_p)
        clean = strip_extra_fields(notes)
        sc = score_notes(ref_notes, clean, duration_ms)
        print(f"\n[{label}]")
        print(f"  Onset F1={sc['onset']['f1']:.4f} (P={sc['onset']['precision']:.4f} R={sc['onset']['recall']:.4f} "
              f"TP={sc['onset']['tp']} FP={sc['onset']['fp']} FN={sc['onset']['fn']}) | "
              f"Offset F1={sc['offset']['f1']:.4f} | mean_abs_err={sc['mean_abs_onset_error_ms']}ms | n={len(clean)}")
        for d in sc["diagnostics"]:
            print(f"    - {d['message']}")
        run_outputs.append((label, bp_p, pp_p, clean, sc))

    if args.push:
        # Push the most informative runs so Fred can A/B them in Basic Pitch Lab
        to_push = [
            run_outputs[0],  # Default raw
            run_outputs[1],  # Tuned raw (0.80 F1)
            run_outputs[4],  # Tuned + Vocal Envelope Merge
            run_outputs[6],  # Mid + Vocal Envelope Merge
        ]
        # Also include whichever config scored highest overall if not already in to_push
        best_overall = max(run_outputs, key=lambda x: (x[4]["onset"]["f1"], x[4]["offset"]["f1"]))
        if best_overall[0] not in {x[0] for x in to_push}:
            to_push.append(best_overall)
        for label, bp_p, pp_p, clean, sc in to_push:
            full_params = dict(bp_p)
            if pp_p:
                full_params["postproc"] = pp_p
            exp_id = push_experiment(db_path, "lead", label, full_params, clean, sc)
            print(f"Pushed experiment #{exp_id} to SQLite: {label} (OnF1={sc['onset']['f1']:.4f}, OffF1={sc['offset']['f1']:.4f})")


if __name__ == "__main__":
    main()
