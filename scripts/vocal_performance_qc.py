#!/usr/bin/env python3
"""Fit and independently check vocal pitch bends on a reviewed monophonic score."""
import argparse
import json
from pathlib import Path

import librosa
import mido
import numpy as np

from vocal_pitch_qc import extract_vocal_contour

SAMPLE_RATE = 22050
BEND_RANGE = 2


def periodicity_reference(wav):
    """Estimate pitch without the MIDI or pYIN, using normalized autocorrelation."""
    audio, rate = librosa.load(wav, sr=SAMPLE_RATE, mono=True)
    size = 1024
    step = round(rate * .010)
    padded = np.pad(audio, (size // 2, size // 2))
    windows = np.lib.stride_tricks.sliding_window_view(padded, size)[::step]
    first, last = int(rate / 1046.5), int(rate / 82.4)
    lags = np.arange(last + 2)
    result = np.full(len(windows), np.nan)
    for offset in range(0, len(windows), 512):
        block = windows[offset:offset + 512].astype(np.float64)
        block -= block.mean(axis=1, keepdims=True)
        spectrum = np.fft.rfft(block, n=2 * size, axis=1)
        correlation = np.fft.irfft(abs(spectrum) ** 2, axis=1)[:, :len(lags)]
        energy = np.pad(np.cumsum(block ** 2, axis=1), ((0, 0), (1, 0)))
        denominator = np.sqrt(energy[:, size - lags] * (energy[:, -1:] - energy[:, lags]))
        correlation /= np.maximum(denominator, 1e-10)
        peak = correlation[:, first:last + 1]
        candidates = ((peak > correlation[:, first - 1:last])
                      & (peak >= correlation[:, first + 1:last + 2]))
        best = np.max(np.where(candidates, peak, 0), axis=1)
        admissible = candidates & (peak >= np.maximum(.82, best[:, None] * .93))
        row = np.flatnonzero(admissible.any(axis=1) & (energy[:, -1] / size > .012 ** 2))
        lag = first + admissible[row].argmax(axis=1)
        a, b, c = (correlation[row, lag + shift] for shift in (-1, 0, 1))
        refined = lag + .5 * (a - c) / (a - 2 * b + c)
        result[offset + row] = librosa.hz_to_midi(rate / refined)
    return np.arange(len(result)) * step / rate, result


def absolute_messages(track):
    tick = 0
    for msg in track:
        tick += msg.time
        yield tick, msg


def notes_on_track(track):
    active = None
    notes = []
    for tick, msg in absolute_messages(track):
        if msg.type == "note_on" and msg.velocity:
            if active is not None:
                raise ValueError("The vocal track must have no overlapping notes.")
            active = (tick, msg.note)
        elif msg.type in ("note_off", "note_on") and active is not None and msg.note == active[1]:
            notes.append((active[0], tick, msg.note))
            active = None
    if active is not None or not notes:
        raise ValueError("The vocal track has incomplete or missing notes.")
    return notes


def predict_pitch(t, curve_time, curve_offset):
    """Read the value MIDI holds at each sample between pitch-wheel messages."""
    return curve_offset[np.maximum(0, np.searchsorted(curve_time, t, side="right") - 1)]


def smooth_bend(ls, pitch, fit_time, fit_pitch, tune_time, tune_pitch):
    """Build a gentle curve from frames supported by both pitch estimators."""
    i = np.minimum(np.searchsorted(fit_time, tune_time), len(fit_time) - 1)
    fit = fit_pitch[i]
    keep = np.isfinite(fit) & (abs(tune_pitch - fit) <= .35) & (abs(fit - pitch) <= .95)
    evidence_time = tune_time[keep]
    if (len(evidence_time) < 4 or evidence_time[0] - ls[0] > .085
            or ls[-1] - evidence_time[-1] > .085 or np.max(np.diff(evidence_time)) > .105):
        return np.zeros_like(ls)
    offset = fit[keep] - pitch
    center = np.median(offset)
    # Retain pitch movement while keeping sustained bends close to the score's note.
    bend = np.interp(ls, evidence_time, offset - center + np.clip(center, -.20, .20))
    bend = np.convolve(np.pad(bend, (2, 2), mode="edge"), [1/9, 2/9, 3/9, 2/9, 1/9], mode="valid")
    bend = np.clip(bend, -.60, .60)
    for i in range(1, len(bend)):
        bend[i] = np.clip(bend[i], bend[i - 1] - .12, bend[i - 1] + .12)
    return bend


def choose_bends(notes, ticks_per_beat, beat_times, fit_time, fit_pitch, check_time, check_pitch):
    check_index = np.arange(len(check_time))
    all_events, results = [], []
    for left, right, pitch in notes:
        start, end = np.interp(np.array([left, right]) / ticks_per_beat,
                               np.arange(len(beat_times)), beat_times)
        ls = np.arange(start, end, .010)
        frame = (check_time >= start) & (check_time < end)
        valid = frame & np.isfinite(check_pitch)
        tune = valid & (check_index % 2 == 0)
        audit = valid & (check_index % 2 == 1)
        bend = smooth_bend(ls, pitch, fit_time, fit_pitch, check_time[tune], check_pitch[tune])
        fit_ticks = np.rint(np.interp(ls, beat_times, np.arange(len(beat_times))) * ticks_per_beat).astype(int)
        ticks, unique = np.unique(np.clip(fit_ticks, left, right - 1), return_index=True)
        ts = np.interp(ticks / ticks_per_beat, np.arange(len(beat_times)), beat_times)
        bend = bend[unique]
        desired = check_pitch[tune] - pitch
        # Two bounded refinement passes. Demand a benefit before keeping a bend.
        strength = 0.0
        if len(desired) >= 3:
            base_loss = float(np.mean(abs(desired)))
            loss = base_loss
            for trial in (.5, 1.0):
                diff = float(np.mean(abs(desired - predict_pitch(check_time[tune], ts, bend * trial))))
                if diff < loss - .05:
                    loss, strength = diff, trial
        values = np.rint(bend * strength * 8192 / BEND_RANGE).astype(int)
        last = 0
        for tick, value in zip(ticks, values):
            if value != last:
                all_events.append((int(tick), int(value)))
                last = value
        if last:
            all_events.append((right, 0))
        reference = check_pitch[audit]
        offsets = predict_pitch(check_time[audit], ts, values * BEND_RANGE / 8192)
        results.append({
            "beat": left / ticks_per_beat, "start_s": float(start), "end_s": float(end),
            "pitch": pitch, "strength": strength, "frames": int(frame.sum()),
            "before": (abs(reference - pitch) * 100).tolist(),
            "after": (abs(reference - pitch - offsets) * 100).tolist(),
        })
    return all_events, results


def score_with_bends(midi, track_index, bend_events, beat_times):
    vocal = midi.tracks[track_index]
    channels = {msg.channel for msg in vocal if not msg.is_meta and hasattr(msg, "channel")}
    if len(channels) != 1 or any(msg.type == "pitchwheel" for msg in vocal):
        raise ValueError("Select a vocal track with one channel and no existing bends.")
    channel = channels.pop()
    if any(getattr(msg, "channel", None) == channel for i, track in enumerate(midi.tracks)
           if i != track_index for msg in track):
        raise ValueError("The vocal channel is shared with another track.")
    for i, track in enumerate(midi.tracks):
        events = [(tick, 20, msg) for tick, msg in absolute_messages(track)
                  if msg.type not in ("set_tempo", "end_of_track")]
        end = sum(msg.time for msg in track)
        if i == 0:
            for beat, seconds in enumerate(np.diff(beat_times)):
                events.append((beat * midi.ticks_per_beat, 0,
                               mido.MetaMessage("set_tempo", tempo=round(seconds * 1e6))))
        if i == track_index:
            events = [(tick, 40 if msg.type == "note_on" and msg.velocity else
                       10 if msg.type in ("note_on", "note_off") else order, msg)
                      for tick, order, msg in events]
            for cc, value in ((101, 0), (100, 0), (6, BEND_RANGE), (38, 0), (101, 127), (100, 127)):
                events.append((0, 21, mido.Message("control_change", channel=channel, control=cc, value=value)))
            for tick, value in bend_events:
                events.append((tick, 30, mido.Message("pitchwheel", channel=channel, pitch=value)))
        new = mido.MidiTrack()
        last = 0
        for tick, _, event in sorted(events, key=lambda e: e[:2]):
            new.append(event.copy(time=tick - last))
            last = tick
        new.append(mido.MetaMessage("end_of_track", time=max(0, end - last)))
        midi.tracks[i] = new
    return midi


def summarize(results, check_time, check_pitch, fit_time, fit_pitch):
    before = np.array([error for row in results for error in row["before"]])
    after = np.array([error for row in results for error in row["after"]])
    coverage = sum(np.isfinite(check_pitch[1::2]))
    flags = []
    for row in results:
        a, b = np.array(row["before"]), np.array(row["after"])
        worsened = len(b) >= 3 and np.median(b) > np.median(a) + 10
        if len(b) <= 2 or np.median(b) > 50 or worsened:
            flags.append({"bar": int(row["beat"] // 4) + 1, "beat": 1 + row["beat"] % 4,
                          "note": row["pitch"], "start_s": row["start_s"],
                          "end_s": row["end_s"], "audit_frames": len(b),
                          "median_error_cents": round(float(np.median(b)), 2) if len(b) else None,
                          "worsened": bool(worsened)})
    sounding = np.zeros(len(check_time), dtype=bool)
    for row in results:
        sounding |= (check_time >= row["start_s"]) & (check_time < row["end_s"])
    fit_voiced = np.isfinite(fit_pitch[np.minimum(np.searchsorted(fit_time, check_time), len(fit_time) - 1)])
    possible_timing = (~sounding & np.isfinite(check_pitch) & fit_voiced)
    boundaries = np.flatnonzero(np.diff(np.r_[False, possible_timing, False]))
    timing = [{"start_s": round(float(check_time[a]), 3), "end_s": round(float(check_time[b - 1]), 3)}
              for a, b in zip(boundaries[::2], boundaries[1::2]) if b - a >= 9]
    return {
        "notes": len(results), "notes_with_bend": sum(r["strength"] > 0 for r in results),
        "audit_voiced_frames": int(coverage), "audit_voiced_frames_with_score_note": len(after),
        "score_frames_without_confident_periodicity": int(np.sum(sounding[1::2] & ~np.isfinite(check_pitch[1::2]))),
        "overlap_median_cents_before": round(float(np.median(before)), 2) if len(before) else None,
        "overlap_median_cents_after": round(float(np.median(after)), 2) if len(after) else None,
        "fraction_of_all_voiced_frames_within_50_cents_before": round(float(np.sum(before <= 50) / coverage), 4) if coverage else None,
        "fraction_of_all_voiced_frames_within_50_cents_after": round(float(np.sum(after <= 50) / coverage), 4) if coverage else None,
        "notes_worse_by_over_10_cents_on_audit": sum(r["worsened"] for r in flags),
        "possible_unmatched_voiced_spans": timing,
        "flags": flags,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    parser.add_argument("score_midi", type=Path)
    parser.add_argument("beat_grid", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--track", type=int, default=1)
    args = parser.parse_args()
    grid = np.asarray(json.loads(args.beat_grid.read_text())["beat_times_seconds"], dtype=float)
    midi = mido.MidiFile(args.score_midi)
    notes = notes_on_track(midi.tracks[args.track])
    if (grid.ndim != 1 or len(grid) < 2 or grid[0] != 0 or not np.all(np.isfinite(grid))
            or not np.all(np.diff(grid) > 0) or notes[-1][1] > (len(grid) - 1) * midi.ticks_per_beat):
        parser.error("The increasing beat grid must start at 0 and cover the vocal notes.")
    print("Fitting pYIN contour and measuring independent periodicity.", flush=True)
    times, pitches, _ = extract_vocal_contour(args.wav, frame_length=1024)
    check_time, check_pitch = periodicity_reference(args.wav)
    bends, results = choose_bends(notes, midi.ticks_per_beat, grid, times, pitches, check_time, check_pitch)
    summary = summarize(results, check_time, check_pitch, times, pitches)
    report = json.dumps(summary, indent=2) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    score_with_bends(midi, args.track, bends, grid).save(args.output)
    args.output.with_suffix(".json").write_text(report)
    print(json.dumps({k: v for k, v in summary.items() if k not in
                      ("flags", "possible_unmatched_voiced_spans")}, indent=2))


if __name__ == "__main__":
    main()
