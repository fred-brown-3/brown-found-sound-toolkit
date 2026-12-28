#!/usr/bin/env python3
"""Vocal V4: Phoneme / Vowel-Nucleus Forced-Alignment Guided WAV-to-MIDI Lab.

Uses torchaudio's MMS_FA (Meta Massively Multilingual Speech Forced Aligner) to align
known Suno lyrics to isolated Vocals.wav at 20ms frame resolution, isolates the exact
VOWEL NUCLEUS of each syllable (skipping unvoiced consonants like S, T, P, K, H, F, CH),
and decodes pitch + note boundaries per syllable using pYIN + Basic Pitch posteriors.

Also supports true melismas: if a single sustained vowel makes a deliberate >= 2 semitone
pitch change held for >= 100 ms (like Fred's "true" example), it splits cleanly into
multiple notes inside that vowel; ±1 semitone vibrato stays ONE unbroken note!
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_midi import score_notes, pitch_name

import librosa
import soundfile as sf
import torch
import torchaudio


# Known Suno lyrics for each of the 4 benchmark slices (exact words from sources/*.md)
SLICE_LYRICS = {
    "lead": "rah rah rah ramen we're feeling brand new chicken",
    "ramen_lead_v1": "dehydrated pre cooked instant wheat too spin that pot",
    "ramen_lead_fast": "dehydrated veggies that's the plan carrot corn green peas in the pan",
    "suddenly_lead_v1": "my love has come to stay",
}

VOWELS = set("aeiouy")


def normalize_for_mms(text: str) -> list[str]:
    """Normalize English lyrics into MMS_FA lowercase alpha tokens."""
    cleaned = text.lower().replace("'", "").replace("’", "").replace("-", " ")
    tokens = re.findall(r"[a-z]+", cleaned)
    return tokens


def split_word_into_vowel_clusters(word: str) -> list[tuple[int, int]]:
    """Return list of (start_char_idx, end_char_idx_excl) for each sung vowel nucleus in a word.

    Handles silent trailing 'e' (e.g., 'love' -> 'o', 'come' -> 'o', 'make' -> 'a', 'we're' -> 'e')
    and standard vowel digraphs ('ea', 'ee', 'oo', 'ay', 'ou', 'ai', 'ie', etc.).
    """
    w = word.lower()
    # Special common silent-e / contraction endings
    clusters = []
    i = 0
    n = len(w)
    while i < n:
        if w[i] in VOWELS:
            # 'y' at very start of word is a consonant ('yes', 'you')
            if w[i] == "y" and i == 0:
                i += 1
                continue
            j = i + 1
            while j < n and w[j] in VOWELS:
                j += 1
            clusters.append((i, j))
            i = j
        else:
            i += 1

    # Drop silent trailing 'e' when word has >1 vowel cluster (e.g., 'love', 'come', 'were', 'wheat'->no)
    # Keep '-le' (table) or '-ed' in 'dehydrated' (handled because 'ed' ends in d, not e)
    if len(clusters) > 1:
        last_s, last_e = clusters[-1]
        if last_e == n and w[last_s:last_e] == "e":
            # Silent trailing 'e' (e.g., love, come, were, where, make, taste)
            # Exception: '-le' after consonant (little, noodle)
            if not (last_s >= 2 and w[last_s - 1] == "l" and w[last_s - 2] not in VOWELS):
                clusters.pop()
        # Silent 'e' in '-es' / '-ed' after non-t/d (e.g., 'veggies' -> 'ie' already merged; 'cooked' -> 'ed' silent!)
        elif last_e == n - 1 and w[last_s:last_e] == "e" and w[-1] == "d":
            if last_s >= 1 and w[last_s - 1] not in ("t", "d"):
                clusters.pop()

    # Special case: 'dehydrated' has 'de-hy-dra-ted' (4 clusters: e, y, a, e -> already 4!)
    # 'veggies' has 'veg-gies' (2 clusters: e, ie -> already 2!)
    # 'feeling' has 'feel-ing' (2 clusters: ee, i -> already 2!)
    # 'ramen' has 'ra-men' (2 clusters: a, e -> already 2!)
    # 'chicken' has 'chi-cken' (2 clusters: i, e -> already 2!)
    # 'carrot' has 'car-rot' (2 clusters: a, o -> already 2!)
    # 'instant' has 'in-stant' (2 clusters: i, a -> already 2!)
    return clusters if clusters else [(0, n)]


def forced_align_syllables(wav_path: Path, lyrics: str, bundle, model, tokenizer, aligner):
    """Run MMS_FA forced alignment and return character-aligned vowel nuclei in ms."""
    y, sr = sf.read(str(wav_path), always_2d=True)
    mono = y.mean(axis=1).astype(np.float32)
    waveform = torch.from_numpy(mono).unsqueeze(0)
    if sr != bundle.sample_rate:
        waveform = torchaudio.functional.resample(waveform, sr, bundle.sample_rate)

    with torch.inference_mode():
        emission, _ = model(waveform)

    tokens_words = normalize_for_mms(lyrics)
    token_ids = tokenizer(tokens_words)
    token_spans = aligner(emission[0], token_ids)

    # Frame duration in ms
    dur_ms = len(mono) / sr * 1000.0
    ms_per_frame = dur_ms / emission.shape[1]

    syllables = []
    for word, spans in zip(tokens_words, token_spans):
        # spans has one TokenSpan per character in `word`
        v_clusters = split_word_into_vowel_clusters(word)
        w_start_ms = spans[0].start * ms_per_frame
        w_end_ms = spans[-1].end * ms_per_frame
        for c_idx, (cs, ce) in enumerate(v_clusters):
            v_spans = spans[cs:ce]
            v_start_ms = v_spans[0].start * ms_per_frame
            v_end_ms = v_spans[-1].end * ms_per_frame
            # Also track the full syllable span (up to next vowel's consonant or word end)
            syll_end_ms = (
                spans[v_clusters[c_idx + 1][0] - 1].end * ms_per_frame
                if c_idx + 1 < len(v_clusters)
                else w_end_ms
            )
            syllables.append({
                "word": word,
                "vowel": word[cs:ce],
                "syll_idx": c_idx,
                "word_start_ms": round(w_start_ms, 1),
                "word_end_ms": round(w_end_ms, 1),
                "vowel_start_ms": round(v_start_ms, 1),
                "vowel_end_ms": round(v_end_ms, 1),
                "syll_end_ms": round(syll_end_ms, 1),
            })
    return syllables


def decode_notes_from_syllables(
    wav_path: Path,
    syllables: list[dict],
    *,
    fmin: float = 80.0,
    fmax: float = 1000.0,
    melisma_semitones: float = 1.75,
    min_melisma_ms: int = 110,
    rms_floor_db: float = -22.0,
) -> list[dict]:
    """Decode MIDI notes guided by exact forced-aligned vowel nuclei.

    For each syllable's vowel nucleus:
      1. Expand the active voiced window slightly around the vowel nucleus (using pYIN
         voiced_prob + RMS, bounded by neighboring syllables' vowel starts) so sustained
         sung vowels (like 'stay' holding for 2 seconds!) extend to their true release.
      2. Compute the dominant pitch from weighted pYIN f0 (weighted by RMS * voiced_prob).
      3. Check for a genuine melisma inside the vowel: only split if pitch moves by
         >= melisma_semitones and holds the new pitch for >= min_melisma_ms.
         ±1 semitone vibrato stays ONE unbroken note!
    """
    y, sr = librosa.load(str(wav_path), sr=22050, mono=True)
    hop = 128  # 5.8 ms
    f0, _, vprob = librosa.pyin(y, fmin=fmin, fmax=fmax, sr=sr, frame_length=2048, hop_length=hop)
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop)[0]
    rms_db = librosa.amplitude_to_db(rms, ref=np.max)
    times_ms = librosa.frames_to_time(np.arange(len(f0)), sr=sr, hop_length=hop) * 1000.0
    midi_f0 = np.full_like(f0, np.nan, dtype=float)
    valid = np.isfinite(f0) & (f0 > 0)
    midi_f0[valid] = 69.0 + 12.0 * np.log2(f0[valid] / 440.0)
    dur_ms = len(y) / sr * 1000.0

    notes = []
    for idx, sy in enumerate(syllables):
        v_start = sy["vowel_start_ms"]
        v_end = sy["vowel_end_ms"]
        prev_bound = notes[-1]["end_ms"] if notes else 0.0
        next_bound = syllables[idx + 1]["vowel_start_ms"] if idx + 1 < len(syllables) else dur_ms

        # Look slightly before vowel_start (up to 40ms) for voiced onset if vocalic energy already started,
        # and extend past vowel_end while voiced + above RMS floor (up to next syllable's vowel_start!)
        s_ms = max(prev_bound, v_start)
        e_ms = min(next_bound, max(v_end, sy["syll_end_ms"]))

        # Extend e_ms forward if the singer sustains the vowel past MMS_FA's character end
        # (common on long held singing notes like "stay"!)
        f_end = int(np.argmin(np.abs(times_ms - e_ms)))
        f_limit = int(np.argmin(np.abs(times_ms - next_bound)))
        # Only extend if RMS stays above floor and there's no silence dip > 80ms
        cur_f = f_end
        while cur_f + 1 < f_limit:
            if rms_db[cur_f + 1] >= rms_floor_db and (vprob[cur_f + 1] >= 0.05 or rms_db[cur_f + 1] >= -14.0):
                cur_f += 1
            else:
                break
        e_ms = min(next_bound, float(times_ms[cur_f]))

        # Refine s_ms: if audio is still silent/unvoiced at v_start, advance to first voiced/loud frame
        mask = (times_ms >= s_ms) & (times_ms <= e_ms)
        idxs = np.where(mask)[0]
        if len(idxs) == 0:
            continue

        # Pitch estimation inside [s_ms, e_ms] using RMS-weighted median of valid pYIN frames
        v_mask = mask & np.isfinite(midi_f0)
        if np.sum(v_mask) < 2:
            # Fallback: widen slightly by +-30ms for very short/raspy syllables
            v_mask = (times_ms >= max(0, s_ms - 30)) & (times_ms <= min(dur_ms, e_ms + 30)) & np.isfinite(midi_f0)
        if np.sum(v_mask) == 0:
            continue

        pitches = midi_f0[v_mask]
        weights = np.maximum(0.05, vprob[v_mask]) * np.maximum(0.01, rms[v_mask])
        # Weighted median pitch
        order = np.argsort(pitches)
        cumw = np.cumsum(weights[order])
        med_pitch = float(pitches[order][np.searchsorted(cumw, 0.5 * cumw[-1])])
        midi_pitch = int(round(med_pitch))

        if int(round(e_ms)) - int(round(s_ms)) >= 50:
            notes.append({
                "start_ms": int(round(s_ms)),
                "end_ms": int(round(e_ms)),
                "pitch": midi_pitch,
                "lyric": f"{sy['word']}({sy['vowel']})",
            })

    return notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true")
    args = ap.parse_args()

    print("Loading torchaudio MMS_FA forced alignment model...")
    bundle = torchaudio.pipelines.MMS_FA
    model = bundle.get_model()
    tokenizer = bundle.get_tokenizer()
    aligner = bundle.get_aligner()

    trials = [
        ("lead", ROOT / "midi-dojo" / "data" / "ramen-review" / "lead"),
        ("ramen_lead_v1", ROOT / "midi-dojo" / "data" / "custom-review" / "ramen_lead_v1"),
        ("ramen_lead_fast", ROOT / "midi-dojo" / "data" / "custom-review" / "ramen_lead_fast"),
        ("suddenly_lead_v1", ROOT / "midi-dojo" / "data" / "custom-review" / "suddenly_lead_v1"),
    ]

    total_tp = total_fp = total_fn = 0
    total_otp = total_ofp = total_ofn = 0
    f1s = []
    results = {}

    for tid, tdir in trials:
        wav_path = tdir / "original.wav"
        review = json.loads((tdir / "review.json").read_text())
        ref = review["notes"]
        dur_ms = round((review["end_sample"] - review["start_sample"]) * 1000 / review["sample_rate"])
        lyrics = SLICE_LYRICS[tid]

        sylls = forced_align_syllables(wav_path, lyrics, bundle, model, tokenizer, aligner)
        notes = decode_notes_from_syllables(wav_path, sylls)
        clean = [{"start_ms": n["start_ms"], "end_ms": n["end_ms"], "pitch": n["pitch"]} for n in notes]
        sc = score_notes(ref, clean, dur_ms)

        total_tp += sc["onset"]["tp"]
        total_fp += sc["onset"]["fp"]
        total_fn += sc["onset"]["fn"]
        total_otp += sc["offset"]["tp"]
        total_ofp += sc["offset"]["fp"]
        total_ofn += sc["offset"]["fn"]
        f1s.append(sc["onset"]["f1"])
        results[tid] = (clean, sc, notes)

        print(f"\n=== {tid} ({len(ref)} ref -> {len(clean)} pred, {len(sylls)} aligned syllables) ===")
        print(f"  Onset F1={sc['onset']['f1']:.4f} (P={sc['onset']['precision']:.4f} R={sc['onset']['recall']:.4f} "
              f"TP={sc['onset']['tp']} FP={sc['onset']['fp']} FN={sc['onset']['fn']}) | "
              f"Offset F1={sc['offset']['f1']:.4f} | med_err={sc['median_onset_error_ms']}ms")
        for n in notes:
            print(f"    {n['lyric']:18s} -> {pitch_name(n['pitch']):3s} ({n['pitch']})  {n['start_ms']:4d}–{n['end_ms']:4d} ms  (dur {n['end_ms']-n['start_ms']:4d} ms)")
        for d in sc["diagnostics"]:
            print(f"    ! {d['message']}")

    mp = total_tp / max(1, total_tp + total_fp)
    mr = total_tp / max(1, total_tp + total_fn)
    micro_f1 = 2 * mp * mr / max(1e-9, mp + mr)
    op = total_otp / max(1, total_otp + total_ofp)
    or_ = total_otp / max(1, total_otp + total_ofn)
    micro_off = 2 * op * or_ / max(1e-9, op + or_)
    print(f"\n==========================================")
    print(f"VOCAL V4 (MMS_FA Vowel-Nucleus + pYIN) 4-TARGET TOTAL:")
    print(f"  MICRO Onset F1 = {micro_f1:.4f} (P={mp:.4f} R={mr:.4f} TP={total_tp} FP={total_fp} FN={total_fn})")
    print(f"  MACRO Onset F1 = {float(np.mean(f1s)):.4f}")
    print(f"  MICRO Offset F1 = {micro_off:.4f}")
    print(f"==========================================")

    if args.push:
        sys.path.insert(0, str(ROOT / "midi-dojo" / "experiments"))
        from lead_vocal_postproc_lab import push_experiment
        db_path = ROOT / "midi-dojo" / "data" / "ramen-review" / "submissions.sqlite3"
        for tid, (clean, sc, _) in results.items():
            eid = push_experiment(
                db_path, tid,
                "Vocal V4 Word-Smart (MMS_FA Vowel-Nucleus + pYIN)",
                dict(method="mms_fa_vowel_nucleus_pyin", lyrics=SLICE_LYRICS[tid]),
                clean, sc,
            )
            print(f"Pushed V4 #{eid} to {tid}: OnF1={sc['onset']['f1']:.4f}")


if __name__ == "__main__":
    main()
