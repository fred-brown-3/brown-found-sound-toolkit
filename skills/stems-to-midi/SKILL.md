---
name: stems-to-midi
description: >-
  Convert isolated audio stems (Vocals, Piano/Keyboard, Bass, Guitar, Strings, Drums)
  into refined per-stem and combined multi-track MIDI using stem-specialized free SOTA
  models and closed-loop Timbre-Matched Analysis-by-Synthesis, plus Syllable-Driven
  Legato Vocal Engraving with Meta MMS_FA forced alignment. Use whenever converting
  Suno Auto Split stems, Demucs/UVR stems, or DAW bounces into MIDI or vocal notation.
---

# Automated Stems-to-MIDI & Syllable-Driven Legato Vocal Pipeline

Self-contained, zero-human-intervention workflow to turn isolated WAV stems into accurate MIDI and clean, vibrato-free vocal sheet music.

## Step 1: Run Automated Stems-to-MIDI + Analysis-by-Synthesis

Point `scripts/stems_to_midi.py` at a single WAV stem or a directory of extracted stems:

```bash
uv run --python 3.11 --with "setuptools<81" --with-requirements requirements.txt \
  python scripts/stems_to_midi.py path/to/extracted_stems/ \
  -o _work/<slug>/auto_midi \
  --lyrics-file sources/<slug>.md \
  --export-synth
```

What it runs automatically per stem:
- **Vocals (`Vocals.wav`):** Auto-detects male vs. female register via WORLD Harvest F0, then runs the **Tailored-Input 3-Model Ensemble** (Hard Zero-Vibrato Auto-Tuned `Basic Pitch V2` + `+5th UP` natural `SOME` for male voices + `ROSVOT` tie-breaker) followed by calibrated **Timbre-Matched Analysis-by-Synthesis** pitch/octave re-scoring. *(Works out of the box with Basic Pitch + WORLD F0; set `BFS_MODELS_DIR` or place `SOME`/`ROSVOT` in `./models/` for the full 3-model ensemble.)*
- **Piano / Keyboard (`Keyboard.wav` / `Piano.wav`):** **`Transkun 2.0`** (Semi-CRF + Transformer) with automatic `Basic Pitch` fallback for electric keys/organs/synths, followed by polyphonic Analysis-by-Synthesis refinement.
- **Bass / Guitar / Strings / Other:** Instrument-tuned `Basic Pitch` + Analysis-by-Synthesis refinement.
- **Drums (`Drums.wav`):** Multi-band spectral transient engine (Kick `36`, Snare `38`, Closed/Open Hi-Hat `42`/`46`) with envelope-residual refinement.

Outputs:
- Per-stem `.mid` files (`Vocals.mid`, `Bass.mid`, `Synth.mid`, `Keyboard.mid`, `Guitar.mid`, `Drums.mid`)
- `combined_multitrack.mid` (synchronized Type-1 GM multi-track MIDI)
- `autorefine_report.json` (per-iteration Audio Loss & CQT Cosine Similarity convergence log)
- Optional `synth_compare/*_iter0_synth.wav` and `*_final_synth.wav` when `--export-synth` is passed

## Step 2: Syllable-Driven Legato Vocal Engraving (Anti-Jitter Rule)

When turning `Vocals.mid` into sheet music (LilyPond / MusicXML), prevent vibrato re-tapping and mid-phrase lyric drift by anchoring lyrics directly to `Vocals.wav`:

1. **Forced Syllable Alignment:** Run Meta's **`MMS_FA` CTC Forced Aligner** (`torchaudio.pipelines.MMS_FA`) on `Vocals.wav` with the exact song lyrics to get 20 ms frame-accurate syllable timestamps.
2. **Vibrato-Flattened F0 Contour:** Extract WORLD Harvest F0 (`pyworld`, 5 ms hop) and apply a **155 ms median filter** inside contiguous voiced segments to flatten 5–7 Hz vibrato.
3. **Clean 8th-Note Grid & Legato Stretching:**
   - Quantize syllable onsets to a clean **8th-note grid** (avoid jittery 16th-note micro-taps unless genuine fast patter requires them).
   - **Stretch by default:** Hold each syllable smoothly across its voiced sustain (legato right up to the next syllable when voiced, resting only on genuine silences `< -26 dB`).
   - **Never break a note on the same syllable if the pitch stays the same.**
   - **Only split a syllable into a slurred melisma when the pitch genuinely changes** to a new sustained pitch (filtering out `±1 st` vibrato bounces).

## Step 3: Automated QC & Visual Audition

1. Run strict vocal pitch & melodic contour QC (`±0.85 st`, no octave folding):
   ```bash
   uv run --with mido --with librosa --with scipy --with numpy \
     python3 scripts/vocal_pitch_qc.py _work/<slug>/beat_grid.json \
     path/to/Vocals.wav --midi <Song>_Piano_Vocal.midi
   ```
2. Register the song in **MIDI QC Studio** (`scripts/qc_midi_player.py --register ...`) and audition the score MIDI + click track + karaoke lyrics directly against the isolated stems at `http://127.0.0.1:8765/song/<slug>`.
