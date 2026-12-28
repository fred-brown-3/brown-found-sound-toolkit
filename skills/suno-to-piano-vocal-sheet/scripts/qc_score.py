#!/usr/bin/env python3
"""
Automated Self-QC Verifier: compares generated LilyPond MIDI + lyrics
directly against Suno Auto Split stems (Drums, Vocals, Bass, Keyboard).

Usage:
  uv run --with mido --with librosa --with scipy --with numpy --with faster-whisper python3 \
    .agents/skills/suno-to-piano-vocal-sheet/scripts/qc_score.py \
    Folded_Spacetime_Piano_Vocal.midi \
    stems/folded_spacetime/extracted \
    --ly Folded_Spacetime_Piano_Vocal.ly \
    --start-bpm 123 \
    --max-bar 20
"""

import argparse
import glob
import os
import re
import sys
import numpy as np
import mido
import librosa

FLAT_NAMES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]

def midi_to_name(m: int) -> str:
    return f"{FLAT_NAMES[m % 12]}{m // 12 - 1}"

def find_stem(stem_dir: str, keyword: str):
    matches = sorted(glob.glob(os.path.join(stem_dir, f"*({keyword})*.wav")))
    return matches[0] if matches else None

def parse_midi_tracks(midi_path: str):
    """Return dict of track_label -> list of (start_beat, end_beat, pitch)."""
    mid = mido.MidiFile(midi_path)
    tpb = mid.ticks_per_beat
    tracks = {}
    for idx, tr in enumerate(mid.tracks):
        name = (tr.name or f"track_{idx}").strip()
        abs_tick = 0
        active = {}
        notes = []
        for msg in tr:
            abs_tick += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                active[msg.note] = abs_tick
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                if msg.note in active:
                    st = active.pop(msg.note) / tpb
                    en = abs_tick / tpb
                    if en > st:
                        notes.append((st, en, msg.note))
        if notes:
            tracks[f"{idx}:{name}"] = sorted(notes)
    return tracks

def identify_tracks(tracks: dict):
    """Identify vocal, piano_rh, piano_lh tracks by LilyPond track name or pitch register."""
    voc, rh, lh = None, None, None
    for k, notes in tracks.items():
        kl = k.lower()
        if "melody" in kl or "vocal" in kl:
            voc = (k, notes)
        elif "right" in kl:
            rh = (k, notes)
        elif "left" in kl:
            lh = (k, notes)
    # Fallback by track order if unnamed (skip ChordNames track if 4 note tracks exist)
    items = list(tracks.items())
    if voc is None and len(items) >= 4:
        voc = items[1]
    if rh is None and len(items) >= 4:
        rh = items[2]
    if lh is None and len(items) >= 4:
        lh = items[3]
    return voc, rh, lh

def extract_ly_lyrics(ly_path: str):
    """Extract ordered lyric syllables/words from vocalLyrics = \\lyricmode { ... }."""
    with open(ly_path) as f:
        txt = f.read()
    m = re.search(r'vocalLyrics\s*=\s*\\lyricmode\s*\{(.*?)\n\}', txt, re.S)
    if not m:
        return []
    body = re.sub(r'%.*', '', m.group(1))
    toks = [t for t in body.split() if t not in ('--', '__') and not t.startswith('\\')]
    return toks

def main():
    ap = argparse.ArgumentParser(description="Self-QC MIDI/LilyPond against Suno stems")
    ap.add_argument("midi_path", help="Generated .midi file from LilyPond")
    ap.add_argument("stem_dir", help="Extracted Suno stems directory")
    ap.add_argument("--ly", help="Optional .ly file for lyric word QC")
    ap.add_argument("--start-bpm", type=float, default=123.0)
    ap.add_argument("--min-bar", type=int, default=1)
    ap.add_argument("--max-bar", type=int, default=999)
    ap.add_argument("--grid", type=float, default=0.25, help="Base subdivision grid in beats (default 0.25 = 16th note; ratchets to 0.125 = 32nd note on dense/tricky bars)")
    ap.add_argument("--whisper-model", default="base.en")
    args = ap.parse_args()

    # 1. Load MIDI tracks
    tracks = parse_midi_tracks(args.midi_path)
    voc_t, rh_t, lh_t = identify_tracks(tracks)
    print(f"=== SELF-QC REPORT: Bars {args.min_bar}..{args.max_bar} ===")
    print("MIDI tracks found:", list(tracks.keys()))
    if not voc_t or not rh_t or not lh_t:
        print("ERROR: Could not identify Vocal, Piano RH, and Piano LH tracks in MIDI.", file=sys.stderr)
        sys.exit(1)
    print(f"Mapped -> Vocal: {voc_t[0]} ({len(voc_t[1])} notes), RH: {rh_t[0]} ({len(rh_t[1])} notes), LH: {lh_t[0]} ({len(lh_t[1])} notes)")

    # 2. Load Drums beat grid (piecewise real beats!)
    drm_path = find_stem(args.stem_dir, "Drums")
    voc_path = find_stem(args.stem_dir, "Vocals")
    bas_path = find_stem(args.stem_dir, "Bass")
    key_path = find_stem(args.stem_dir, "Keyboard") or find_stem(args.stem_dir, "Piano")

    y_drm, sr = librosa.load(drm_path, sr=22050, mono=True)
    _, beat_frames = librosa.beat.beat_track(y=y_drm, sr=sr, start_bpm=args.start_bpm, tightness=100)
    beat_times = librosa.frames_to_time(beat_frames, sr=sr)
    med_ibi = float(np.median(np.diff(beat_times)))
    max_bar = min(args.max_bar, len(beat_times) // 4)

    def beat_to_t(b: float) -> float:
        if b < 0:
            return beat_times[0] + b * med_ibi
        if b >= len(beat_times) - 1:
            return beat_times[-1] + (b - (len(beat_times) - 1)) * med_ibi
        return float(np.interp(b, np.arange(len(beat_times)), beat_times))

    def t_to_beat(t: float) -> float:
        if t < beat_times[0]:
            return (t - beat_times[0]) / med_ibi
        if t > beat_times[-1]:
            return (len(beat_times) - 1) + (t - beat_times[-1]) / med_ibi
        return float(np.interp(t, beat_times, np.arange(len(beat_times))))

    # Slice audio up to max_bar + 2 bars for fast QC!
    t_limit = beat_to_t((max_bar + 1) * 4) + 1.0

    # 3. Analyze Vocals stem (f0 + whisper word timestamps)
    y_voc, _ = librosa.load(voc_path, sr=sr, mono=True, duration=t_limit)
    f0_v, _, prob_v = librosa.pyin(y_voc, fmin=librosa.note_to_hz("E2"), fmax=librosa.note_to_hz("C5"), sr=sr, frame_length=2048, hop_length=256)
    t_v = librosa.frames_to_time(np.arange(len(f0_v)), sr=sr, hop_length=256)
    rms_v = librosa.feature.rms(y=y_voc, frame_length=2048, hop_length=256)[0]
    v_thr = np.percentile(rms_v, 30) * 2.2 + 0.004
    midi_v = np.where((~np.isnan(f0_v)) & (prob_v > 0.25) & (rms_v > v_thr), librosa.hz_to_midi(f0_v), np.nan)

    # 4. Analyze Bass stem (f0)
    y_bas, _ = librosa.load(bas_path, sr=sr, mono=True, duration=t_limit)
    f0_b, _, prob_b = librosa.pyin(y_bas, fmin=librosa.note_to_hz("D1"), fmax=librosa.note_to_hz("G3"), sr=sr, frame_length=4096, hop_length=256)
    t_b = librosa.frames_to_time(np.arange(len(f0_b)), sr=sr, hop_length=256)
    rms_b = librosa.feature.rms(y=y_bas, frame_length=4096, hop_length=256)[0]
    b_thr = np.percentile(rms_b, 25) * 2.0 + 0.005
    midi_b = np.where((~np.isnan(f0_b)) & (prob_b > 0.25) & (rms_b > b_thr), librosa.hz_to_midi(f0_b), np.nan)

    # 5. Analyze Keyboard stem (chroma)
    y_key, _ = librosa.load(key_path, sr=sr, mono=True, duration=t_limit)
    chroma_k = librosa.feature.chroma_cqt(y=y_key, sr=sr, hop_length=512)
    t_k = librosa.frames_to_time(np.arange(chroma_k.shape[1]), sr=sr, hop_length=512)

    # -------------------------------------------------------------------------
    # CHECK 1: VOCAL PITCH & TIMING (MIDI vs Vocals.wav)
    # -------------------------------------------------------------------------
    print("\n--- CHECK 1: VOCAL PITCH & ACTIVITY (MIDI Track vs Vocals.wav) ---")
    voc_notes_range = [(st, en, p) for st, en, p in voc_t[1] if (args.min_bar - 1) * 4 <= st < max_bar * 4]
    checked_notes, good_notes = 0, 0
    voc_issues = []

    for st, en, p in voc_notes_range:
        ts, te = beat_to_t(st), beat_to_t(en)
        mask = (t_v >= ts) & (t_v <= te)
        vals = midi_v[mask]
        vals = vals[~np.isnan(vals)]
        bar_n = int(st // 4) + 1
        bt = (st % 4) + 1.0
        if len(vals) < 3:
            voc_issues.append(f"  [SILENT/TIMING] Bar {bar_n:2d} b{bt:4.2f}: MIDI has {midi_to_name(p)} ({en-st:.2f}b), but Vocals.wav is mostly silent here")
        else:
            checked_notes += 1
            med = float(np.median(vals))
            err = abs(p - med)
            if err <= 1.5:
                good_notes += 1
            else:
                voc_issues.append(f"  [PITCH ERR {err:4.1f}st] Bar {bar_n:2d} b{bt:4.2f}: MIDI={midi_to_name(p)} vs Stem={midi_to_name(int(round(med)))} (dur {en-st:.2f}b)")

    # Check bars at 16th-note (0.25b) resolution — and dynamically ratchet to 32nd-note (0.125b)
    # resolution on high-density (rap/patter) or flagged bars to catch false rests / chopped sustains!
    voc_onset_frames = librosa.onset.onset_detect(y=y_voc, sr=sr, hop_length=256, delta=0.10)
    voc_onset_beats = [t_to_beat(t) for t in librosa.frames_to_time(voc_onset_frames, sr=sr, hop_length=256)]

    for bar in range(args.min_bar, max_bar + 1):
        b0, b1 = (bar - 1) * 4.0, bar * 4.0
        bar_onsets = [b for b in voc_onset_beats if b0 <= b < b1]
        is_dense = len(bar_onsets) >= 6  # fast rap / rapid patter bar
        step = min(args.grid, 0.125) if is_dense else args.grid
        min_false_rest_beats = 0.25 if is_dense else 0.50

        # Scan sub-beat grid across this bar for FALSE RESTS (stem singing, MIDI silent)
        # and OVER-HELD NOTES (MIDI holding, stem silent)
        cur_false_start = None
        cur_false_pitches = []
        cur_over_start = None

        sub_beats = np.arange(b0, b1 + 1e-6, step)
        for sb in sub_beats[:-1]:
            sb_end = sb + step
            ts, te = beat_to_t(sb), beat_to_t(sb_end)
            mask = (t_v >= ts) & (t_v <= te)
            vals = midi_v[mask]
            valid = vals[~np.isnan(vals)]
            stem_active = (len(valid) >= max(1, int(0.45 * np.sum(mask))))
            midi_active = any( (en > sb + 0.02 and st < sb_end - 0.02) for st, en, _ in voc_t[1] )

            if stem_active and not midi_active:
                if cur_false_start is None:
                    cur_false_start = sb
                cur_false_pitches.extend(valid.tolist())
            else:
                if cur_false_start is not None:
                    dur_r = sb - cur_false_start
                    if dur_r >= min_false_rest_beats:
                        med_p = int(round(float(np.median(cur_false_pitches))))
                        voc_issues.append(
                            f"  [FALSE REST / CHOPPED SUSTAIN] Bar {bar:2d} b{(cur_false_start-b0)+1:4.2f}..{(sb-b0)+1:4.2f} "
                            f"({dur_r:.2f}b, grid={step}b): MIDI has rest, but Vocals.wav is singing {midi_to_name(med_p)}"
                        )
                    cur_false_start = None
                    cur_false_pitches = []

            if midi_active and not stem_active and len(vals) > 0:
                if cur_over_start is None:
                    cur_over_start = sb
            else:
                if cur_over_start is not None:
                    dur_o = sb - cur_over_start
                    if dur_o >= 0.75:
                        voc_issues.append(
                            f"  [OVER-HELD / EARLY ENTRY]      Bar {bar:2d} b{(cur_over_start-b0)+1:4.2f}..{(sb-b0)+1:4.2f} "
                            f"({dur_o:.2f}b): MIDI holds note, but Vocals.wav is silent"
                        )
                    cur_over_start = None

        if cur_false_start is not None:
            dur_r = b1 - cur_false_start
            if dur_r >= min_false_rest_beats:
                med_p = int(round(float(np.median(cur_false_pitches))))
                voc_issues.append(
                    f"  [FALSE REST / CHOPPED SUSTAIN] Bar {bar:2d} b{(cur_false_start-b0)+1:4.2f}..5.00 "
                    f"({dur_r:.2f}b, grid={step}b): MIDI has rest, but Vocals.wav is singing {midi_to_name(med_p)}"
                )
        if cur_over_start is not None:
            dur_o = b1 - cur_over_start
            if dur_o >= 0.75:
                voc_issues.append(
                    f"  [OVER-HELD / EARLY ENTRY]      Bar {bar:2d} b{(cur_over_start-b0)+1:4.2f}..5.00 "
                    f"({dur_o:.2f}b): MIDI holds note, but Vocals.wav is silent"
                )

    pct_v = (100.0 * good_notes / checked_notes) if checked_notes else 100.0
    print(f"Vocal Pitch Match (<=1.5st): {good_notes}/{checked_notes} ({pct_v:.1f}%)")
    for iss in voc_issues:
        print(iss)

    # -------------------------------------------------------------------------
    # CHECK 2: WORD TIMING & PITCH (faster-whisper vs MIDI Vocal)
    # -------------------------------------------------------------------------
    print("\n--- CHECK 2: WORD-TO-PITCH & TIMING (faster-whisper vs MIDI Vocal) ---")
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel(args.whisper_model, device="cpu", compute_type="int8")
        y_voc_16k, _ = librosa.load(voc_path, sr=16000, mono=True, duration=t_limit)
        segs, _ = model.transcribe(y_voc_16k, word_timestamps=True, vad_filter=False)
        word_issues = []
        w_total, w_ok = 0, 0
        for seg in segs:
            for w in (seg.words or []):
                ws, we = float(w.start), float(w.end)
                bs = t_to_beat(ws)
                bar_n = int(bs // 4) + 1
                if bar_n < args.min_bar or bar_n > max_bar:
                    continue
                bt = (bs % 4) + 1.0
                pad = 0.04 if (we - ws) > 0.18 else 0.0
                vals = midi_v[(t_v >= ws + pad) & (t_v <= we)]
                vals = vals[~np.isnan(vals)]
                if len(vals) == 0:
                    continue
                actual_p = int(round(float(np.median(vals))))
                # Find MIDI vocal notes overlapping [bs - 0.35, t_to_beat(we) + 0.35]
                be = t_to_beat(we)
                ov = [p for st, en, p in voc_t[1] if en >= bs - 0.35 and st <= be + 0.35]
                w_total += 1
                if not ov:
                    word_issues.append(f"  [WORD MISSING] Bar {bar_n:2d} b{bt:4.2f} '{w.word.strip()}' (stem={midi_to_name(actual_p)}): no MIDI vocal note nearby")
                else:
                    best_err = min(abs(p - actual_p) for p in ov)
                    if best_err <= 1.5:
                        w_ok += 1
                    else:
                        ov_names = ",".join(sorted({midi_to_name(p) for p in ov}))
                        word_issues.append(f"  [WORD PITCH]   Bar {bar_n:2d} b{bt:4.2f} '{w.word.strip()}': stem={midi_to_name(actual_p)} vs MIDI={ov_names} (err {best_err}st)")
        pct_w = (100.0 * w_ok / w_total) if w_total else 100.0
        print(f"Word-to-Pitch Match: {w_ok}/{w_total} ({pct_w:.1f}%)")
        for iss in word_issues:
            print(iss)
    except Exception as e:
        print(f"  Word QC skipped: {e}")

    # -------------------------------------------------------------------------
    # CHECK 3: PIANO LH vs BASS STEM (Root Pitch-Class Match)
    # -------------------------------------------------------------------------
    print("\n--- CHECK 3: PIANO LEFT HAND vs BASS STEM ---")
    b_checked, b_ok = 0, 0
    bass_issues = []
    for bar in range(args.min_bar, max_bar + 1):
        ts, te = beat_to_t((bar - 1) * 4), beat_to_t(bar * 4)
        vals = midi_b[(t_b >= ts) & (t_b <= te)]
        vals = vals[~np.isnan(vals)]
        if len(vals) < 5:
            continue
        b_checked += 1
        stem_pcs = set(int(round(v)) % 12 for v in vals)
        # Most common bass pitch class in this bar
        pcs_arr = np.array([int(round(v)) % 12 for v in vals])
        dom_pc = int(np.bincount(pcs_arr).argmax())
        lh_bar = [p % 12 for st, en, p in lh_t[1] if en > (bar - 1) * 4 and st < bar * 4]
        if dom_pc in lh_bar:
            b_ok += 1
        else:
            lh_names = ",".join(sorted({FLAT_NAMES[pc] for pc in lh_bar})) or "NONE"
            bass_issues.append(f"  [BASS MISMATCH] Bar {bar:2d}: Bass.wav dominant={FLAT_NAMES[dom_pc]} vs Piano LH={lh_names}")
    pct_b = (100.0 * b_ok / b_checked) if b_checked else 100.0
    print(f"Piano LH Bass Root Match: {b_ok}/{b_checked} ({pct_b:.1f}%)")
    for iss in bass_issues:
        print(iss)

    # -------------------------------------------------------------------------
    # CHECK 4: PIANO RH vs KEYBOARD STEM (Chroma Cosine Similarity)
    # -------------------------------------------------------------------------
    print("\n--- CHECK 4: PIANO RIGHT HAND vs KEYBOARD STEM (Harmonic Similarity) ---")
    k_checked, k_ok = 0, 0
    key_issues = []
    for bar in range(args.min_bar, max_bar + 1):
        ts, te = beat_to_t((bar - 1) * 4), beat_to_t(bar * 4)
        mask = (t_k >= ts) & (t_k <= te)
        if not np.any(mask):
            continue
        stem_ch = np.mean(chroma_k[:, mask], axis=1)
        if np.linalg.norm(stem_ch) < 0.05:
            continue
        rh_bar = [p % 12 for st, en, p in rh_t[1] if en > (bar - 1) * 4 and st < bar * 4]
        if not rh_bar:
            continue
        midi_ch = np.zeros(12)
        for pc in rh_bar:
            midi_ch[pc] += 1.0
        sim = float(np.dot(stem_ch, midi_ch) / (np.linalg.norm(stem_ch) * np.linalg.norm(midi_ch) + 1e-9))
        k_checked += 1
        if sim >= 0.70:
            k_ok += 1
        else:
            top_stem = ",".join(FLAT_NAMES[i] for i in np.argsort(stem_ch)[::-1][:4])
            top_midi = ",".join(sorted({FLAT_NAMES[pc] for pc in rh_bar}))
            key_issues.append(f"  [HARMONY LOW sim={sim:.2f}] Bar {bar:2d}: Keyboard.wav top={top_stem} vs Piano RH={top_midi}")
    pct_k = (100.0 * k_ok / k_checked) if k_checked else 100.0
    print(f"Piano RH Harmonic Match (sim>=0.70): {k_ok}/{k_checked} ({pct_k:.1f}%)")
    for iss in key_issues:
        print(iss)

if __name__ == "__main__":
    main()
