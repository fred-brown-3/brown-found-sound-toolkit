#!/usr/bin/env python3
"""
High-precision vocal melody extractor & strict pitch/contour QC verifier.
Fixes two root issues:
  1. High-resolution (~6ms) note segmentation + word-aligned pitch extraction (no coarse grid smearing).
  2. Strict pitch QC (±0.85 semitones, NO octave folding) + melodic interval/contour direction check.
"""
import argparse
import json
import numpy as np
import librosa
import mido

NOTE_NAMES_FLAT = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B']

def midi_to_name(m: float) -> str:
    mi = int(round(m))
    return f"{NOTE_NAMES_FLAT[mi % 12]}{mi // 12 - 1}"

def extract_vocal_contour(vocal_wav: str, sr: int = 22050, hop: int = 128,
                          *, frame_length=2048, offset=0.0, duration=None):
    y, _ = librosa.load(vocal_wav, sr=sr, mono=True, offset=offset, duration=duration)
    f0, voiced, probs = librosa.pyin(
        y, fmin=librosa.note_to_hz('E2'), fmax=librosa.note_to_hz('C6'),
        sr=sr, hop_length=hop, frame_length=frame_length, fill_na=np.nan
    )
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop)[0]
    times = offset + librosa.frames_to_time(np.arange(len(f0)), sr=sr, hop_length=hop)
    midi = np.where((~np.isnan(f0)) & (rms > 0.012), librosa.hz_to_midi(f0), np.nan)
    return times, midi, rms


def review_pitch_landing(vocal_wav, note_span, landing_span):
    """Compare the whole note with a selected stable, voiced landing."""
    start, end = note_span
    attack, release = landing_span
    if not (0 <= start <= attack < release <= end and release - attack >= 0.06):
        raise ValueError("Select at least 60 ms inside the note span for the landing.")

    offset = max(0.0, start - 1.0)
    results = []
    for frame_length in (2048, 1024):
        times, contour, _ = extract_vocal_contour(
            vocal_wav, frame_length=frame_length, offset=offset, duration=end + 1.0 - offset
        )
        note = contour[(times >= start) & (times < end)]
        landing = contour[(times >= attack) & (times < release)]
        voiced_note = note[np.isfinite(note)]
        voiced_landing = landing[np.isfinite(landing)]
        median = float(np.median(voiced_landing)) if voiced_landing.size else None
        supported = (
            voiced_landing.size >= 6
            and voiced_landing.size >= 0.7 * landing.size
            and np.ptp(np.percentile(voiced_landing, [10, 90])) <= 0.75
        )
        results.append({
            "frame_ms": frame_length / 22050 * 1000,
            "note_midi": float(np.median(voiced_note)) if voiced_note.size else None,
            "landing_midi": median,
            "voiced_landing_frames": int(voiced_landing.size),
            "stable": bool(supported),
        })
    pitches = {round(result["landing_midi"]) for result in results if result["stable"]}
    candidate = pitches.pop() if len(pitches) == 1 and all(r["stable"] for r in results) else None
    return {"note_span": note_span, "landing_span": landing_span, "windows": results,
            "landing_candidate_midi": candidate}

def dump_word_pitches(beat_grid_path: str, vocal_wav: str, words_json: str, out_path: str):
    with open(beat_grid_path) as f:
        bt = np.array(json.load(f)["beat_times_seconds"])
    with open(words_json) as f:
        raw = json.load(f)
        words = raw["words"] if isinstance(raw, dict) else [{"word": r[0], "start": r[1], "end": r[2]} for r in raw]

    times, midi, rms = extract_vocal_contour(vocal_wav)

    lines = []
    lines.append("Bar.Beat  | Time(s)       | Word            | Pitch Contour (start -> mid -> end, [min..max])")
    lines.append("-" * 100)
    for w in words:
        t0, t1 = float(w["start"]), float(w["end"])
        dur = max(t1 - t0, 0.12)
        m = (times >= t0 - 0.02) & (times <= t0 + dur + 0.04) & (~np.isnan(midi)) & (rms > 0.018)
        # Trim leading Whisper silence/breath: snap t_voiced to the FIRST actual voiced frame!
        voiced_times = times[m]
        t_voiced = float(voiced_times[0]) if len(voiced_times) >= 3 else t0
        b_idx = float(np.interp(t_voiced, bt, np.arange(len(bt))))
        bar = int(b_idx // 4) + 1
        beat = (b_idx % 4) + 1.0
        vals = midi[m]
        if len(vals) >= 3:
            n = len(vals)
            p_start = np.median(vals[:max(1, n//3)])
            p_mid = np.median(vals[n//3:max(n//3+1, 2*n//3)])
            p_end = np.median(vals[2*n//3:])
            p_med = np.median(vals)
            p_min, p_max = np.percentile(vals, 10), np.percentile(vals, 90)
            # Detect distinct pitch plateaus inside melisma
            q = np.round(vals).astype(int)
            # Run-length compress plateaus >= 4 frames (~23ms)
            plateaus = []
            cur, cnt = q[0], 1
            for x in q[1:]:
                if abs(x - cur) <= 0:
                    cnt += 1
                else:
                    if cnt >= 5:
                        plateaus.append((cur, cnt))
                    cur, cnt = x, 1
            if cnt >= 5:
                plateaus.append((cur, cnt))
            p_seq = "->".join(midi_to_name(p) for p, _ in plateaus[:6]) if plateaus else midi_to_name(p_med)
            contour = f"med={midi_to_name(p_med):3s} ({p_med:5.1f}) | {midi_to_name(p_start):3s} -> {midi_to_name(p_mid):3s} -> {midi_to_name(p_end):3s} | seq: {p_seq}"
        else:
            contour = "(unvoiced/breathy)"
        lines.append(f"m{bar:02d} b{beat:4.2f} | {t0:6.2f}-{t1:6.2f} | {w['word']:15s} | {contour}")

    with open(out_path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(f"Wrote word-level pitch contour to {out_path}")


def note_window_findings(times, audio_midi, start, end, tol):
    """Return review cues a whole-note median cannot see."""
    window = (times >= start) & (times < end)
    values = audio_midi[window]
    if values.size < 3:
        return []
    voiced = np.isfinite(values)
    if voiced.sum() < 3:
        return ["no voiced support inside the engraved note"]

    findings = []
    if end - start >= 0.12 and voiced.mean() < 0.3:
        findings.append(f"voiced frames occupy only {voiced.mean():.0%} of the engraved note")
    delay = times[window][np.flatnonzero(voiced)[0]] - start
    if delay >= 0.08:
        findings.append(f"first voiced frame {delay:.2f}s after the engraved onset")

    midpoint = len(values) // 2
    halves = (values[:midpoint], values[midpoint:])
    if end - start >= 0.16 and all(np.isfinite(half).mean() >= 0.7 for half in halves):
        first, last = (half[np.isfinite(half)] for half in halves)
        if all(np.subtract(*np.percentile(half, [75, 25])) <= 1 for half in (first, last)):
            first_pitch, last_pitch = np.median(first), np.median(last)
            if abs(last_pitch - first_pitch) > max(1.5, 2 * tol):
                findings.append(f"internal pitch change {midi_to_name(first_pitch)} to {midi_to_name(last_pitch)}")
    return findings


def strict_qc(beat_grid_path: str, vocal_wav: str, midi_path: str, track_idx: int = 2, tol: float = 0.85):
    with open(beat_grid_path) as f:
        bt = np.array(json.load(f)["beat_times_seconds"])
    times, audio_midi, rms = extract_vocal_contour(vocal_wav)

    mid = mido.MidiFile(midi_path)
    tpb = mid.ticks_per_beat
    t = 0
    active = {}
    notes = []
    for msg in mid.tracks[track_idx]:
        t += msg.time
        if msg.type == 'note_on' and msg.velocity > 0:
            active[msg.note] = t / tpb
        elif msg.type == 'note_off' or (msg.type == 'note_on' and msg.velocity == 0):
            if msg.note in active:
                notes.append((active.pop(msg.note), t / tpb, msg.note))
    notes.sort()

    def b2s(b):
        return float(np.interp(b, np.arange(len(bt)), bt))

    total, exact_ok, contour_total, contour_ok = 0, 0, 0, 0
    pitch_errors = []
    contour_errors = []
    window_findings = []
    nearby_only = 0
    matched_audio = []

    for s, e, p in notes:
        t0, t1 = b2s(s), b2s(e)
        bar = int(s // 4) + 1
        beat = (s % 4) + 1.0
        for finding in note_window_findings(times, audio_midi, t0, t1, tol):
            window_findings.append((bar, beat, t0, t1, finding))
        # Check exact window first; if silent, allow tiny ±0.12s rubato padding
        m = (times >= t0) & (times < t1) & (~np.isnan(audio_midi))
        if np.sum(m) < 3:
            m = (times >= t0 - 0.12) & (times < t1 + 0.12) & (~np.isnan(audio_midi))
            nearby_only += int(np.sum(m) >= 3)
        if np.sum(m) >= 3:
            med = float(np.median(audio_midi[m]))
            total += 1
            err = p - med  # STRICT: no octave folding!
            matched_audio.append((bar, beat, s, p, med))
            if abs(err) <= tol:
                exact_ok += 1
            else:
                pitch_errors.append((bar, round(beat, 2), midi_to_name(p), midi_to_name(med), round(err, 2)))
        else:
            matched_audio.append(None)

    # Melodic contour direction check on consecutive notes within 2 beats
    for i in range(len(matched_audio) - 1):
        a, b = matched_audio[i], matched_audio[i + 1]
        if a is None or b is None:
            continue
        if b[2] - a[2] > 2.5:
            continue
        dp_score = b[3] - a[3]
        dp_audio = b[4] - a[4]
        # Only check when audio has a clear interval (>= 1.5 semitones)
        if abs(dp_audio) >= 1.5:
            contour_total += 1
            if (dp_audio > 0 and dp_score > 0) or (dp_audio < 0 and dp_score < 0):
                contour_ok += 1
            else:
                contour_errors.append((
                    f"m{a[0]} b{a[1]:.2f}->m{b[0]} b{b[1]:.2f}",
                    f"score:{midi_to_name(a[3])}->{midi_to_name(b[3])} ({dp_score:+d})",
                    f"audio:{midi_to_name(a[4])}->{midi_to_name(b[4])} ({dp_audio:+.1f})"
                ))

    print(f"STRICT VOCAL PITCH QC (±{tol} st, NO octave folding): {exact_ok}/{total} ({100*exact_ok/max(total,1):.1f}%)")
    print(f"MELODIC CONTOUR DIRECTION QC (intervals >= 1.5 st):  {contour_ok}/{contour_total} ({100*contour_ok/max(contour_total,1):.1f}%)")
    print(f"\nPitch Errors ({len(pitch_errors)}):")
    for bar, beat, sp, ap, err in pitch_errors:
        print(f"  m{bar:02d} b{beat:4.2f}: score={sp:3s} vs audio={ap:3s} (err={err:+.2f} st)")
    print(f"\nContour Direction Errors ({len(contour_errors)}):")
    for loc, sc, au in contour_errors:
        print(f"  {loc:22s} | {sc:22s} | {au}")

    print(f"\nVoiced coverage: {total - nearby_only}/{len(notes)} notes in-window, "
          f"{nearby_only} nearby-only, {len(notes) - total} without usable pitch.")
    print(f"Note-window review cues ({len(window_findings)}):")
    for bar, beat, start, end, finding in window_findings:
        print(f"  m{bar:02d} b{beat:4.2f} ({start:.2f}–{end:.2f}s): {finding}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("beat_grid")
    ap.add_argument("vocal_wav")
    ap.add_argument("--words-json")
    ap.add_argument("--dump-words")
    ap.add_argument("--midi")
    ap.add_argument("--track", type=int, default=2)
    ap.add_argument("--review-landing", type=float, nargs=4,
                    metavar=("NOTE_START", "NOTE_END", "LANDING_START", "LANDING_END"),
                    help="Check an explicitly selected stable landing in recording seconds")
    args = ap.parse_args()
    if args.words_json and args.dump_words:
        dump_word_pitches(args.beat_grid, args.vocal_wav, args.words_json, args.dump_words)
    if args.midi:
        strict_qc(args.beat_grid, args.vocal_wav, args.midi, args.track)
    if args.review_landing:
        print(json.dumps(review_pitch_landing(
            args.vocal_wav, args.review_landing[:2], args.review_landing[2:]
        ), indent=2))

if __name__ == "__main__":
    main()
