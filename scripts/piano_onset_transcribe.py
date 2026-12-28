#!/usr/bin/env python3
"""
Onset-level polyphonic keyboard/piano transcriber aligned to beat_grid.json.
Extracts actual newly-attacked pitches (delta-CQT) and exact beat positions bar-by-bar
so piano parts are adapted directly from what is played — NEVER synthesized from chord labels.
"""
import argparse
import json
import numpy as np
import librosa

NOTE_NAMES = ['C', 'Db', 'D', 'Eb', 'E', 'F', 'Gb', 'G', 'Ab', 'A', 'Bb', 'B']

def m2n(m: int) -> str:
    return f"{NOTE_NAMES[m % 12]}{m // 12 - 1}"

def main():
    ap = argparse.ArgumentParser(description="Bar-by-bar onset-level piano transcription from Keyboard.wav")
    ap.add_argument("beat_grid", help="Path to beat_grid.json")
    ap.add_argument("keyboard_wav", help="Path to isolated Keyboard.wav")
    ap.add_argument("--start-bar", type=int, default=1)
    ap.add_argument("--end-bar", type=int, default=0, help="0 = all bars")
    ap.add_argument("--out", help="Optional output text file")
    args = ap.parse_args()

    with open(args.beat_grid) as f:
        bt = np.array(json.load(f)["beat_times_seconds"])

    sr = 22050
    hop = 128
    y, _ = librosa.load(args.keyboard_wav, sr=sr, mono=True)
    C = np.abs(librosa.cqt(y, sr=sr, hop_length=hop, fmin=librosa.note_to_hz('C1'), n_bins=73, bins_per_octave=12))
    times = librosa.frames_to_time(np.arange(C.shape[1]), sr=sr, hop_length=hop)

    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    onsets = librosa.onset.onset_detect(onset_envelope=onset_env, sr=sr, hop_length=hop, backtrack=True, delta=0.06, wait=8)

    num_bars = len(bt) // 4
    end_bar = args.end_bar if args.end_bar > 0 else num_bars

    lines = []
    lines.append(f"=== ONSET-LEVEL PIANO TRANSCRIPTION (Bars {args.start_bar}-{end_bar}) ===")
    for b in range(args.start_bar - 1, min(end_bar, num_bars)):
        t0 = bt[b * 4]
        t1 = bt[b * 4 + 4] if (b * 4 + 4) < len(bt) else times[-1]
        lines.append(f"\nBar {b+1:2d} ({t0:6.2f}s - {t1:6.2f}s):")
        bar_onsets = [f for f in onsets if t0 - 0.04 <= times[f] < t1 - 0.04]
        if not bar_onsets:
            lines.append("  (sustained / no new attacks)")
            continue
        for f in bar_onsets:
            t = times[f]
            beat_pos = float(np.interp(t, bt[b*4:min(b*4+5, len(bt))], np.arange(1, min(6, len(bt)-b*4+1))))
            pre = np.mean(C[:, max(0, f-8):max(1, f)], axis=1) if f > 0 else np.zeros(73)
            post = np.mean(C[:, f:min(C.shape[1], f+14)], axis=1)
            delta = np.maximum(0, post - pre * 0.85)
            thr = max(np.max(delta) * 0.25, 0.14)
            lo_peaks, hi_peaks = [], []
            for k in range(1, 72):
                if delta[k] >= thr and delta[k] >= delta[k-1] and delta[k] >= delta[k+1]:
                    midi = 24 + k
                    if midi < 60:
                        lo_peaks.append((delta[k], midi))
                    else:
                        hi_peaks.append((delta[k], midi))
            lo_peaks.sort(reverse=True)
            hi_peaks.sort(reverse=True)
            lo_s = ", ".join(m2n(m) for _, m in sorted(lo_peaks[:3], key=lambda x: x[1])) or "-"
            hi_s = ", ".join(m2n(m) for _, m in sorted(hi_peaks[:4], key=lambda x: x[1])) or "-"
            lines.append(f"  b{beat_pos:4.2f} ({t:6.2f}s) | LH(<C4): {lo_s:16s} | RH(>=C4): {hi_s}")

    text = "\n".join(lines) + "\n"
    if args.out:
        with open(args.out, "w") as f:
            f.write(text)
        print(f"Wrote {args.out}")
    else:
        print(text)

if __name__ == "__main__":
    main()
