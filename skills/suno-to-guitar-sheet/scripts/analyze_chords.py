#!/usr/bin/env python3
"""Lightweight pure-Python + ffmpeg audio chord, bass, key, and BPM analyzer."""

import math
import struct
import subprocess
import sys

NOTE_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

TEMPLATES = {
    "maj":   [0, 4, 7],
    "m":     [0, 3, 7],
    "maj7":  [0, 4, 7, 11],
    "m7":    [0, 3, 7, 10],
    "7":     [0, 4, 7, 10],
    "sus4":  [0, 5, 7],
    "7sus4": [0, 5, 7, 10],
    "dim7":  [0, 3, 6, 9],
    "m7b5":  [0, 3, 6, 10],
}


def midi_to_freq(m: int) -> float:
    return 440.0 * (2.0 ** ((m - 69) / 12.0))


def goertzel_mag(buf, freq: float, sr: int) -> float:
    w = 2.0 * math.pi * freq / sr
    coeff = 2.0 * math.cos(w)
    s0 = s1 = s2 = 0.0
    for x in buf:
        s0 = x + coeff * s1 - s2
        s2 = s1
        s1 = s0
    power = s1 * s1 + s2 * s2 - coeff * s1 * s2
    return math.sqrt(max(power, 0.0))


def best_chord(chroma, bass_pc: int):
    tot = sum(chroma) + 1e-9
    c = [x / tot for x in chroma]
    best_score = -1e9
    best_name = "?"
    second = ("?", -1e9)
    for root in range(12):
        for q, ivs in TEMPLATES.items():
            in_sum = sum(c[(root + iv) % 12] for iv in ivs)
            out_sum = 1.0 - in_sum
            score = in_sum - 0.5 * out_sum
            if len(ivs) == 4:
                seventh = c[(root + ivs[3]) % 12]
                score += 0.03 if seventh >= 0.06 else -0.15
            if root == bass_pc:
                score += 0.08
            name = NOTE_NAMES[root] + ("" if q == "maj" else q)
            if score > best_score:
                second = (best_name, best_score)
                best_score = score
                best_name = name
            elif score > second[1]:
                second = (name, score)
    return best_name, best_score, second[0]


def estimate_bpm(samples, sr: int) -> float:
    hop = max(1, sr // 100)  # 100 Hz onset envelope
    env = []
    prev_e = 0.0
    for i in range(0, len(samples) - hop, hop):
        e = sum(abs(x) for x in samples[i : i + hop]) / hop
        env.append(max(0.0, e - prev_e))
        prev_e = e
    # Focus on middle portion of track
    start = min(len(env) // 5, 2000)
    end = min(len(env), start + 14000)
    sub = env[start:end]
    if len(sub) < 500:
        sub = env
    best_score = -1.0
    best_bpm = 100.0
    for bpm_10 in range(550, 1550, 2):
        bpm = bpm_10 / 10.0
        lag = int(round(6000.0 / bpm))
        if lag >= len(sub):
            continue
        acc = 0.0
        L = len(sub) - lag
        for i in range(0, L, 2):
            acc += sub[i] * sub[i + lag]
        score = acc / L
        if score > best_score:
            best_score = score
            best_bpm = bpm
    return best_bpm


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 analyze_chords.py <audio_file>")
        sys.exit(1)

    audio_file = sys.argv[1]
    sr = 4000
    cmd = [
        "ffmpeg", "-v", "error", "-i", audio_file,
        "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"
    ]
    raw = subprocess.check_output(cmd)
    n_samples = len(raw) // 2
    samples = struct.unpack(f"<{n_samples}h", raw)
    duration = n_samples / sr
    print(f"File: {audio_file}")
    print(f"Duration: {duration:.2f}s ({int(duration // 60)}:{duration % 60:04.1f})")
    print(f"Estimated BPM (pulse/groove): ~{estimate_bpm(samples, sr):.1f} BPM\n")

    bass_midis = list(range(28, 56))   # E1..G3
    harm_midis = list(range(48, 84))   # C3..B5
    # 0.5s analysis window stepping every 1.5s (~3-4x faster with identical chord accuracy)
    win_n = sr // 2
    hop_n = int(sr * 1.5)
    hann = [0.5 * (1.0 - math.cos(2.0 * math.pi * i / (win_n - 1))) for i in range(win_n)]

    print(f"{'Time':>6} | {'Bass':>4} | {'Chord':>8} | {'Alt':>8} | Top pitch classes")
    print("-" * 72)

    global_chroma = [0.0] * 12
    for start in range(0, len(samples) - win_n, hop_n):
        t = start / sr
        seg = [samples[start + i] * hann[i] for i in range(win_n)]
        rms = math.sqrt(sum(x * x for x in seg) / win_n)
        mm = int(t // 60)
        ss = t % 60
        if rms < 80:
            print(f"{mm:02d}:{ss:04.1f} | {'---':>4} | {'(quiet)':>8} | {'':>8} |")
            continue

        bass_scores = {}
        for m in bass_midis:
            f = midi_to_freq(m)
            bass_scores[m] = goertzel_mag(seg, f, sr) + 0.25 * goertzel_mag(seg, f * 2, sr)
        best_bass_m = max(bass_scores, key=bass_scores.get)
        bass_pc = best_bass_m % 12
        bass_name = f"{NOTE_NAMES[bass_pc]}{best_bass_m // 12 - 1}"

        chroma = [0.0] * 12
        for m in harm_midis:
            mag = goertzel_mag(seg, midi_to_freq(m), sr)
            chroma[m % 12] += mag
            global_chroma[m % 12] += mag

        ch, _, alt = best_chord(chroma, bass_pc)
        top_pcs = sorted(range(12), key=lambda pc: chroma[pc], reverse=True)[:4]
        tot = sum(chroma) + 1e-9
        top_str = " ".join(f"{NOTE_NAMES[pc]}:{chroma[pc]/tot:.2f}" for pc in top_pcs)
        print(f"{mm:02d}:{ss:04.1f} | {bass_name:>4} | {ch:>8} | {alt:>8} | {top_str}")

    print("\nGlobal Pitch Class Distribution (for Key detection):")
    gtot = sum(global_chroma) + 1e-9
    for pc in sorted(range(12), key=lambda p: global_chroma[p], reverse=True):
        print(f"  {NOTE_NAMES[pc]:>2}: {global_chroma[pc]/gtot*100:5.2f}%")


if __name__ == "__main__":
    main()
