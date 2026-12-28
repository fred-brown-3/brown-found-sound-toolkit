#!/usr/bin/env python3
"""
Beat-level Activity / Silence Sync QC between a compiled MIDI track and its corresponding audio stem.

Detects two classes of timing/presence mismatches on every beat (or sub-beat):
  - AUDIO_ONLY: Significant voiced/audible energy in the stem, but MIDI track is silent (rest).
  - MIDI_ONLY:  MIDI note is sounding, but the audio stem is silent.
"""
import argparse
import json
import numpy as np
import librosa
import mido


def main():
    ap = argparse.ArgumentParser(description="Beat-level MIDI vs. Audio activity/silence sync QC")
    ap.add_argument("beat_grid", help="Path to beat_grid.json")
    ap.add_argument("stem_wav", help="Path to isolated audio stem (e.g. Vocals.wav)")
    ap.add_argument("midi", help="Path to compiled .midi file")
    ap.add_argument("--track", type=int, default=2, help="MIDI track index (default: 2 = Lead Vocal)")
    ap.add_argument("--subdiv", type=int, default=1, help="Subdivisions per quarter-note beat (1=beat, 2=eighth-note)")
    ap.add_argument("--rms-thresh", type=float, default=0.018, help="RMS threshold for significant audio activity")
    ap.add_argument("--min-coverage", type=float, default=0.35, help="Fraction of slot required to count as active")
    args = ap.parse_args()

    with open(args.beat_grid) as f:
        bt = np.array(json.load(f)["beat_times_seconds"])

    mid = mido.MidiFile(args.midi)
    tpb = mid.ticks_per_beat
    t = 0
    active = {}
    notes = []
    for msg in mid.tracks[args.track]:
        t += msg.time
        if msg.type == "note_on" and msg.velocity > 0:
            active[msg.note] = t / tpb
        elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
            if msg.note in active:
                notes.append((active.pop(msg.note), t / tpb, msg.note))

    sr = 22050
    hop = 256
    y, _ = librosa.load(args.stem_wav, sr=sr, mono=True)
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop)[0]
    times = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=hop)

    total_bars = min(len(bt) // 4, int(round(max(e for _, e, _ in notes) / 4.0)))
    slots_per_bar = 4 * args.subdiv

    def b2s(b):
        return float(np.interp(b, np.arange(len(bt)), bt))

    total_slots = 0
    matched = 0
    audio_only = []
    midi_only = []

    for bar in range(total_bars):
        for s_idx in range(slots_per_bar):
            b0 = bar * 4.0 + s_idx / args.subdiv
            b1 = bar * 4.0 + (s_idx + 1) / args.subdiv
            t0, t1 = b2s(b0), b2s(b1)

            # Audio activity in [t0, t1)
            m = (times >= t0) & (times < t1)
            if not np.any(m):
                continue
            audio_rms = float(np.mean(rms[m]))
            audio_cov = float(np.mean(rms[m] >= args.rms_thresh))
            audio_active = (audio_cov >= args.min_coverage) and (audio_rms >= args.rms_thresh)

            # MIDI activity in [b0, b1)
            midi_ov = 0.0
            for ns, ne, _ in notes:
                ov = max(0.0, min(ne, b1) - max(ns, b0))
                midi_ov += ov
            midi_cov = min(1.0, midi_ov / (b1 - b0))
            midi_active = midi_cov >= args.min_coverage

            total_slots += 1
            beat_in_bar = (b0 % 4.0) + 1.0
            if audio_active == midi_active:
                matched += 1
            elif audio_active and not midi_active:
                audio_only.append((bar + 1, beat_in_bar, t0, audio_rms, audio_cov, midi_cov))
            else:
                midi_only.append((bar + 1, beat_in_bar, t0, audio_rms, audio_cov, midi_cov))

    pct = 100.0 * matched / max(total_slots, 1)
    unit = "beat" if args.subdiv == 1 else f"1/{args.subdiv}-beat"
    print(f"=== ACTIVITY / SILENCE SYNC QC (Track {args.track}: {mid.tracks[args.track].name}, {unit} level) ===")
    print(f"Aligned slots: {matched}/{total_slots} ({pct:.1f}%) | AUDIO_ONLY: {len(audio_only)} | MIDI_ONLY: {len(midi_only)}")

    # Group mismatches by bar for clean reading
    by_bar = {}
    for bar, beat, t0, arms, acov, mcov in audio_only:
        by_bar.setdefault(bar, []).append(f"b{beat:.2f}: AUDIO_ONLY (rms={arms:.3f}, audio={acov*100:.0f}%, midi={mcov*100:.0f}%)")
    for bar, beat, t0, arms, acov, mcov in midi_only:
        by_bar.setdefault(bar, []).append(f"b{beat:.2f}: MIDI_ONLY  (rms={arms:.3f}, audio={acov*100:.0f}%, midi={mcov*100:.0f}%)")

    print(f"\nFlagged Bars ({len(by_bar)}/{total_bars}):")
    for bar in sorted(by_bar):
        print(f"  Bar {bar:2d}: " + " | ".join(by_bar[bar]))


if __name__ == "__main__":
    main()
