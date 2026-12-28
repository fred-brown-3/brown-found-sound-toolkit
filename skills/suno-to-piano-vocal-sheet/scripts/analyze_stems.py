#!/usr/bin/env python3
"""
Unified Multi-Stem Analyzer for Suno Auto Split Folders.

Usage:
  uv run --with librosa --with scipy --with numpy python3 \
    .agents/skills/suno-to-piano-vocal-sheet/scripts/analyze_stems.py \
    stems/<slug>/extracted [--flat | --sharp] [--start-bpm 120]

Features:
  1. Auto-discovers available WAV stems (Drums, Bass, Vocals, Keyboard, Guitar, etc.)
  2. Verifies stem duration sync across all WAVs
  3. Tracks dynamic beat grid from Drums (fallback: Bass/Keyboard) using piecewise
     interpolation (zero cumulative tempo drift!) and flags tempo dips / fermatas
  4. Outputs a unified bar-by-bar alignment table showing exact real beat positions
     for Bass roots, Keyboard chord voicings/onsets, and Vocal pickups & pitches
"""

import argparse
import glob
import os
import sys
import numpy as np
import librosa

FLAT_NAMES  = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
SHARP_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

def find_stem(stem_dir: str, keyword: str):
    matches = sorted(glob.glob(os.path.join(stem_dir, f"*({keyword})*.wav")))
    return matches[0] if matches else None

def midi_to_name(m: int, use_flats: bool = True) -> str:
    names = FLAT_NAMES if use_flats else SHARP_NAMES
    return f"{names[m % 12]}{m // 12 - 1}"

def extract_mono_notes(y, sr, fmin_note, fmax_note, hop=256, min_dur=0.08, delta=0.12, rms_mult=2.2, rms_floor=0.004):
    f0, _, prob = librosa.pyin(
        y,
        fmin=librosa.note_to_hz(fmin_note),
        fmax=librosa.note_to_hz(fmax_note),
        sr=sr,
        frame_length=2048 if fmin_note != "D1" else 4096,
        hop_length=hop,
    )
    times = librosa.frames_to_time(np.arange(len(f0)), sr=sr, hop_length=hop)
    rms = librosa.feature.rms(y=y, frame_length=2048, hop_length=hop)[0]
    thr = np.percentile(rms, 30) * rms_mult + rms_floor

    midi = np.full(len(f0), -1, dtype=int)
    for i in range(len(f0)):
        if not np.isnan(f0[i]) and prob[i] > 0.25 and rms[i] > thr:
            w = f0[max(0, i - 2):min(len(f0), i + 3)]
            w = w[~np.isnan(w)]
            if len(w) > 0:
                midi[i] = int(np.round(librosa.hz_to_midi(np.median(w))))

    onsets = set(librosa.onset.onset_detect(y=y, sr=sr, hop_length=hop, delta=delta).tolist())
    notes = []
    cur_p, cur_s = -1, 0
    for i in range(len(midi)):
        p = midi[i]
        is_on = (i in onsets) and (i - cur_s >= 8)
        if p != cur_p or (p != -1 and is_on):
            if cur_p != -1 and (times[i] - times[cur_s]) >= min_dur:
                notes.append((float(times[cur_s]), float(times[i]), int(cur_p)))
            cur_p, cur_s = p, i
    if cur_p != -1 and (times[-1] - times[cur_s]) >= min_dur:
        notes.append((float(times[cur_s]), float(times[-1]), int(cur_p)))
    return notes

def main():
    ap = argparse.ArgumentParser(description="Unified multi-stem bar-locked analyzer")
    ap.add_argument("stem_dir", help="Path to extracted Suno stems directory")
    ap.add_argument("--sharp", action="store_true", help="Spell notes with sharps instead of flats")
    ap.add_argument("--start-bpm", type=float, default=120.0, help="Initial BPM prior for beat tracker")
    ap.add_argument("--words", action="store_true", help="Run faster-whisper word-level timestamp alignment on Vocals stem")
    ap.add_argument("--whisper-model", default="base.en", help="Whisper model size (default: base.en)")
    args = ap.parse_args()

    use_flats = not args.sharp
    wavs = sorted(glob.glob(os.path.join(args.stem_dir, "*.wav")))
    if not wavs:
        print(f"ERROR: No .wav files found in {args.stem_dir}", file=sys.stderr)
        sys.exit(1)

    print("=== 1. DISCOVERED STEMS & DURATION SYNC CHECK ===")
    durations = []
    for w in wavs:
        dur = librosa.get_duration(path=w)
        durations.append(dur)
        print(f"  {dur:7.3f}s  {os.path.basename(w)}")
    if max(durations) - min(durations) > 0.05:
        print(f"  WARNING: Stem duration spread is {max(durations)-min(durations):.3f}s (> 50ms)!")
    else:
        print(f"  OK: All {len(wavs)} WAV stems are duration-locked (spread {(max(durations)-min(durations))*1000:.1f}ms).")

    drm_path = find_stem(args.stem_dir, "Drums")
    bas_path = find_stem(args.stem_dir, "Bass")
    voc_path = find_stem(args.stem_dir, "Vocals")
    key_path = find_stem(args.stem_dir, "Keyboard") or find_stem(args.stem_dir, "Piano")
    gtr_path = find_stem(args.stem_dir, "Guitar")

    grid_path = drm_path or bas_path or key_path or wavs[0]
    y_grid, sr = librosa.load(grid_path, sr=22050, mono=True)
    tempo, beat_frames = librosa.beat.beat_track(y=y_grid, sr=sr, start_bpm=args.start_bpm, tightness=100)
    beat_times = librosa.frames_to_time(beat_frames, sr=sr)
    med_ibi = float(np.median(np.diff(beat_times)))
    med_bpm = 60.0 / med_ibi
    n_bars = len(beat_times) // 4

    print(f"\n=== 2. DYNAMIC TEMPO MAP (source: {os.path.basename(grid_path)}, median={med_bpm:.2f} BPM, {n_bars} bars) ===")
    for b_idx in range(0, len(beat_times) - 16, 16):
        dt = beat_times[b_idx + 16] - beat_times[b_idx]
        lbpm = 60.0 * 16.0 / dt
        flag = "  <-- TEMPO SHIFT / RUBATO" if abs(lbpm - med_bpm) / med_bpm > 0.03 else ""
        bn = (b_idx // 4) + 1
        print(f"  Bars {bn:3d}-{bn+3:3d} ({beat_times[b_idx]:6.2f}s - {beat_times[b_idx+16]:6.2f}s): {lbpm:6.2f} BPM{flag}")

    def t_to_beat(t: float) -> float:
        """Piecewise-linear real beat index (0-based), extrapolated linearly outside beat_times."""
        if t < beat_times[0]:
            return (t - beat_times[0]) / med_ibi
        if t > beat_times[-1]:
            return (len(beat_times) - 1) + (t - beat_times[-1]) / med_ibi
        return float(np.interp(t, beat_times, np.arange(len(beat_times))))

    # Optional: word-level timestamp alignment on Vocals stem
    word_events = []
    if args.words and voc_path:
        try:
            from faster_whisper import WhisperModel
            model = WhisperModel(args.whisper_model, device="cpu", compute_type="int8")
            y_voc_16k, _ = librosa.load(voc_path, sr=16000, mono=True)
            segments, _ = model.transcribe(y_voc_16k, word_timestamps=True, vad_filter=False)
            for seg in segments:
                for w in (seg.words or []):
                    word_events.append((float(w.start), float(w.end), w.word.strip()))
            print(f"\n=== 2B. WORD-LEVEL ALIGNMENT ({len(word_events)} words via faster-whisper {args.whisper_model}) ===")
        except Exception as e:
            print(f"\nWARNING: Word alignment skipped ({e})", file=sys.stderr)

    # Extract notes from available stems
    y_voc = librosa.load(voc_path, sr=sr, mono=True)[0] if voc_path else None
    voc_notes = extract_mono_notes(y_voc, sr, "E2", "C5") if y_voc is not None else []
    bas_notes = extract_mono_notes(librosa.load(bas_path, sr=sr, mono=True)[0], sr, "D1", "G3", rms_floor=0.005) if bas_path else []
    gtr_notes = extract_mono_notes(librosa.load(gtr_path, sr=sr, mono=True)[0], sr, "E2", "E5") if gtr_path else []

    # Precompute raw frame-level vocal f0 for Word-First Pitch Table
    voc_f0_times, voc_f0_midi = None, None
    if word_events and y_voc is not None:
        f0_w, _, prob_w = librosa.pyin(
            y_voc, fmin=librosa.note_to_hz("E2"), fmax=librosa.note_to_hz("C5"),
            sr=sr, frame_length=2048, hop_length=256
        )
        voc_f0_times = librosa.frames_to_time(np.arange(len(f0_w)), sr=sr, hop_length=256)
        voc_f0_midi = np.where((~np.isnan(f0_w)) & (prob_w > 0.25), librosa.hz_to_midi(f0_w), np.nan)

    def match_words_for_note(st, en):
        if not word_events:
            return ""
        mid = 0.5 * (st + en)
        hits = [w for ws, we, w in word_events if (ws - 0.08 <= mid <= we + 0.08) or (ws <= en and we >= st and min(en, we) - max(st, ws) >= 0.05)]
        return f'"{",".join(hits[:2])}"' if hits else ""

    key_cqt, key_times, key_onsets = None, None, []
    if key_path:
        y_key, _ = librosa.load(key_path, sr=sr, mono=True)
        key_cqt = np.abs(librosa.cqt(y_key, sr=sr, hop_length=512, fmin=librosa.note_to_hz("C3"), n_bins=36, bins_per_octave=12))
        key_times = librosa.frames_to_time(np.arange(key_cqt.shape[1]), sr=sr, hop_length=512)
        key_onsets = librosa.frames_to_time(
            librosa.onset.onset_detect(y=y_key, sr=sr, hop_length=512, delta=0.10), sr=sr, hop_length=512
        )

    # Group events by real bar number (1-indexed)
    print("\n=== 3. UNIFIED BAR-BY-BAR MULTI-STEM TIMELINE (PIECEWISE REAL BEATS) ===")
    for bar in range(1, n_bars + 1):
        b0 = (bar - 1) * 4
        b1 = bar * 4
        t_s = beat_times[b0]
        t_e = beat_times[b1] if b1 < len(beat_times) else beat_times[-1] + med_ibi * 4

        # Bass in this bar
        b_ev = []
        for st, en, mp in bas_notes:
            bs = t_to_beat(st)
            if b0 <= bs < b1:
                b_ev.append(f"b{(bs-b0)+1:.2f}:{midi_to_name(mp, use_flats)}")

        # Keyboard CQT top pitches + onset beats
        k_str = "-"
        if key_cqt is not None:
            mask = (key_times >= t_s) & (key_times < t_e)
            if np.any(mask):
                sp = np.mean(key_cqt[:, mask], axis=1)
                mx = float(np.max(sp))
                if mx >= 0.08:
                    top_p = [midi_to_name(48 + int(idx), use_flats) for idx in np.argsort(sp)[::-1] if sp[idx] >= mx * 0.40][:4]
                    k_ons = [f"{(t_to_beat(t)-b0)+1:.2f}" for t in key_onsets if t_s <= t < t_e][:4]
                    k_str = f"{','.join(sorted(top_p))} @[{','.join(k_ons)}]"

        # Vocal in this bar (with matched words if --words enabled)
        v_ev = []
        for st, en, mp in voc_notes:
            bs = t_to_beat(st)
            if b0 <= bs < b1:
                dur = t_to_beat(en) - bs
                wtag = match_words_for_note(st, en)
                v_ev.append(f"b{(bs-b0)+1:.2f}({dur:.1f}b):{midi_to_name(mp, use_flats)}{wtag}")

        # Also list raw words starting in this bar when --words is enabled
        w_bar = []
        if word_events:
            for ws, we, wtxt in word_events:
                bs = t_to_beat(ws)
                if b0 <= bs < b1:
                    w_bar.append(f"b{(bs-b0)+1:.2f}:{wtxt}")

        if b_ev or v_ev or k_str != "-" or w_bar:
            print(f"Bar {bar:3d} ({t_s:5.1f}s) | BASS: {' '.join(b_ev) or '-':28s} | KEY: {k_str:30s} | VOC: {' '.join(v_ev) or '-'}")
            if w_bar:
                print(f"    WORDS: {' '.join(w_bar)}")

    # Section 4: WORD-FIRST PITCH TABLE (eliminates consonant-scoop misassignment!)
    if word_events and voc_f0_times is not None:
        print("\n=== 4. WORD-FIRST PITCH TABLE (DOMINANT VOWEL PITCH PER WORD) ===")
        for ws, we, wtxt in word_events:
            bs = t_to_beat(ws)
            bar_n = int(bs // 4) + 1
            bt_in = (bs % 4) + 1.0
            dur_b = t_to_beat(we) - bs
            # Focus on the core vowel window (skip tiny initial consonant blip if word > 180ms)
            pad = 0.04 if (we - ws) > 0.18 else 0.0
            mask = (voc_f0_times >= ws + pad) & (voc_f0_times <= we)
            vals = voc_f0_midi[mask]
            vals = vals[~np.isnan(vals)]
            if len(vals) == 0:
                mask2 = (voc_f0_times >= ws - 0.05) & (voc_f0_times <= we + 0.05)
                vals = voc_f0_midi[mask2]
                vals = vals[~np.isnan(vals)]
            if len(vals) == 0:
                p_str = "---"
            else:
                med = int(np.round(np.median(vals)))
                first = int(np.round(np.median(vals[:max(1, len(vals)//3)])))
                last  = int(np.round(np.median(vals[-max(1, len(vals)//3):])))
                if abs(first - last) >= 2:
                    p_str = f"{midi_to_name(first, use_flats)}->{midi_to_name(last, use_flats)} (med {midi_to_name(med, use_flats)})"
                else:
                    p_str = midi_to_name(med, use_flats)
            print(f"  Bar {bar_n:3d} b{bt_in:4.2f} ({dur_b:3.1f}b) | {wtxt:14s} -> {p_str}")

if __name__ == "__main__":
    main()
