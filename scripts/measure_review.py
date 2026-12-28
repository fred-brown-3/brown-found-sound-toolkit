#!/usr/bin/env python3
"""Inspect an aligned score window against its source stems."""

import argparse
import json
from pathlib import Path
import sys

import librosa
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] /
                       ".agents/skills/suno-to-piano-vocal-sheet/scripts"))
from analyze_stems import extract_mono_notes, find_stem, midi_to_name
from qc_score import parse_midi_tracks


def print_notes(label, notes, first_beat, stop_beat, beats_per_bar):
    print(f"\n{label}")
    for start, end, pitch in notes:
        if end <= first_beat or start >= stop_beat:
            continue
        bar = int(start // beats_per_bar) + 1
        beat = start % beats_per_bar + 1
        carry = " (carried in)" if start < first_beat else ""
        print(f"  m{bar} b{beat:.2f}: {midi_to_name(pitch)} for {end-start:.2f} beats{carry}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("beat_grid", type=Path, help="JSON beat_times_seconds array, starting at score beat 1")
    parser.add_argument("stem_dir")
    parser.add_argument("midi")
    parser.add_argument("first_measure", type=int)
    parser.add_argument("last_measure", type=int)
    parser.add_argument("--beats-per-bar", type=int, default=4)
    args = parser.parse_args()
    if args.beats_per_bar < 1 or not 1 <= args.first_measure <= args.last_measure:
        parser.error("Use a positive meter and an ascending range of measures.")

    times = np.asarray(json.loads(args.beat_grid.read_text())["beat_times_seconds"], dtype=float)
    start = (args.first_measure - 1) * args.beats_per_bar
    stop = args.last_measure * args.beats_per_bar
    if times.ndim != 1 or not np.all(np.isfinite(times)) or not np.all(np.diff(times) > 0):
        parser.error("The beat grid must contain finite, strictly increasing times.")
    if len(times) <= stop:
        parser.error("The grid must include the first beat after the requested range.")
    context_start = times[max(0, start - args.beats_per_bar)]
    context_end = times[min(len(times) - 1, stop + args.beats_per_bar)]
    beat_indices = np.arange(len(times))

    def beat_at(second):
        return float(np.interp(second, times, beat_indices))

    print(f"Measures {args.first_measure}–{args.last_measure}: {times[start]:.2f}–{times[stop]:.2f}s")
    for role, low, high in (
        ("Vocals", "E2", "C6"),
        ("Bass", "D1", "G3"),
        ("Guitar", "E2", "E6"),
        ("Woodwinds", "C2", "C7"),
    ):
        path = find_stem(args.stem_dir, role)
        if not path:
            continue
        signal, sr = librosa.load(path, sr=22050, offset=float(context_start),
                                  duration=float(context_end-context_start))
        notes = extract_mono_notes(signal, sr, low, high)
        print_notes(f"{role} stem pitch candidates", (
            (beat_at(s + context_start), beat_at(e + context_start), p)
            for s, e, p in notes
        ), start, stop, args.beats_per_bar)

    keyboard = find_stem(args.stem_dir, "Keyboard") or find_stem(args.stem_dir, "Piano")
    if keyboard:
        signal, sr = librosa.load(keyboard, sr=22050, offset=float(context_start),
                                  duration=float(context_end-context_start))
        attacks = librosa.onset.onset_detect(y=signal, sr=sr, hop_length=256,
                                             units="time", backtrack=True)
        print("\nKeyboard stem attack candidates")
        for second in attacks + context_start:
            beat = beat_at(second)
            if start <= beat < stop:
                print(f"  m{int(beat // args.beats_per_bar) + 1} "
                      f"b{beat % args.beats_per_bar + 1:.2f} at {second:.2f}s")

    for label, notes in parse_midi_tracks(args.midi).items():
        print_notes(label, notes, start, stop, args.beats_per_bar)


if __name__ == "__main__":
    main()
