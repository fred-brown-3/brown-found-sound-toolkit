# Brown Found Sound Toolkit

**Open-source, self-contained WAV-stems → MIDI → Sheet Music & Audio QC toolkit** built by [Brown Found Sound](https://brown-found-sound.fred-brown-3.chatgpt.site).

Point a single command at isolated audio stems (from **Suno Auto Split**, **Demucs / UVR**, or any DAW bounce) to generate:
1. **Automatically refined per-stem & multi-track MIDI** using stem-specialized free SOTA models + closed-loop **Timbre-Matched Analysis-by-Synthesis** refinement.
2. **Strict acoustic Quality Control reports** (no octave folding, ±0.85 semitone pitch & melodic contour checks, lyric-to-audio timing checks, and onset-level piano transcription).
3. **Interactive browser-based MIDI + Audio + Karaoke QC Studio** (`http://127.0.0.1:8765`) and **Canvas Piano Roll Viewer** for instant side-by-side listening against the original stems.
4. **Publication-ready LilyPond Piano / Vocal / Guitar-Chord PDFs** with plain duplex title pages (`add_score_cover.swift`).

---

## Why We Built This (The Research Story)

Turning real singing and multi-instrument stems into playable MIDI and clean sheet music is notoriously hard. Out of the box, general-purpose audio-to-MIDI tools like Spotify's Basic Pitch are trained primarily on instruments — on human vocals, they shatter held vibrato notes into rapid "machine-gun" re-attacks, hallucinate +12 semitone overtone ghosts, and struggle with male registers.

Over a series of controlled experiments benchmarked against **40 unseen singers in the public Vocadito dataset (2,237 expert-annotated notes, where two trained human musicologists agree at `71.1%` strict ±50 ms Onset F1)** plus real Suno Auto Split stems, we iteratively cracked the problem:

### Benchmark Progression (All 15 Male Vocadito Singers = 897 Expert Notes)

| Stage | **Onset F1** | Precision | Recall | **Durations (`Off F1`)** | **Pitch Errors** | What Changed |
|---|---:|---:|---:|---:|---:|---|
| 1. Stock Spotify Basic Pitch (raw) | 46.99% | — | 51.4% | 27.73% | 115 | Vibrato shattering + octave ghosts |
| 2. Basic Pitch + `Vocal V2` | 50.10% | — | — | — | — | `pYIN` octave-ghost killer + spectral-flux continuity merge |
| 3. `openvpi/SOME` (raw singing model) | 55.31% | — | 51.4% | 24.72% | 161 | Dedicated singing-voice neural network |
| 4. 3-Model Specialist Composite (`SOME` + `BP V2` + `ROSVOT`) | 61.18% | 67.0% | 56.3% | — | 114 | Role-based voting + Sustained-Hold Guard (`61.5%` held-out across all 40 singers) |
| 5. **Tailored-Input 3-Model Ensemble** | **62.35%** | 68.2% | 57.4% | 44.31% | 111 | **Hard Zero-Vibrato Auto-Tune (`pyworld` WORLD Vocoder)** fed to Basic Pitch (**+6.38 pts** solo!) + **+5th UP (`+7 st`)** natural audio fed to `SOME` for male voices |
| 6. **+ Calibrated Analysis-by-Synthesis Auto-Refine** | **63.44%** | **69.4%** | **58.4%** | **47.34%** | **106** | Closed-loop timbre-matched CQT + steady-core WORLD F0 pitch/octave re-scoring (**+16.5 pts over stock Basic Pitch**, lowest pitch errors ever!) |

### Key Breakthroughs Built Into This Toolkit

1. **Tailored Audio Inputs Per Model:** Instead of feeding every neural network the same raw WAV, we feed each specialist the exact signal it excels on:
   - **Spotify Basic Pitch V2** receives a **Hard Zero-Vibrato Chromatic Auto-Tuned WAV** (via `pyworld` WORLD Vocoder), turning wavy human vibrato into the razor-flat pitch center Basic Pitch was trained on.
   - **`openvpi/SOME`** receives natural singing shifted **+5th UP (`+7 st`)** whenever a male register is automatically detected (shifting MIDI back `-7 st`).
   - **`ROSVOT`** (`+70 ms` vowel-aligned) serves as the tie-breaker with its built-in `RMVPE` pitch tracker and word-boundary detector.
2. **Timbre-Matched Analysis-by-Synthesis (Zero Human Intervention):**
   - Comparing a generic SoundFont render against an original stem fails because 90% of the difference is timbre mismatch.
   - `scripts/auto_midi/audio_compare.py` fits each stem's **own harmonic overtone profile** directly from the original stem's high-resolution CQT (3 bins/semitone) — and uses **WORLD Vocoder vocal-tract resynthesis** for vocals — then iteratively minimizes the audio-to-audio spectral residual $R(t,f) = C_{\text{orig}} - C_{\text{synth}}$ until convergence.
   - On real polyphonic stems (e.g., *Folded Spacetime* `Synth.wav`), this loop boosted CQT cosine similarity from **`0.290 → 0.723`** automatically.
3. **Syllable-Driven Legato Vocal Engraving (Anti-Jitter Rule):**
   - Raw audio-to-MIDI notes often re-tap on vocal vibrato or drift away from lyrics on mid-phrase melismas.
   - Anchoring the exact lyrics to `Vocals.wav` via **Meta's `MMS_FA` CTC Forced Aligner** on a clean **8th-note grid** with **155 ms vibrato-flattened WORLD Harvest F0** eliminates vibrato jitter: stretch each syllable smoothly across its voiced sustain, **never break a note on the same syllable if the pitch stays the same**, and only slur melismas on genuine sustained pitch changes.

---

## Pipeline Architecture

```mermaid
flowchart LR
    A["Isolated WAV Stems<br/>(Suno Auto Split / Demucs / DAW)"] --> B["Auto Stem Classifier<br/>(vocal / piano / bass / guitar / drums / strings)"]
    B -->|Vocal| V1["Tailored 3-Model Ensemble<br/>(Auto-Tuned Basic Pitch + 5th-UP SOME + ROSVOT)"]
    B -->|Piano / Keys| P1["Transkun 2.0<br/>(with Basic Pitch fallback)"]
    B -->|Bass / Guitar / Strings| I1["Instrument-Tuned<br/>Basic Pitch"]
    B -->|Drums| D1["Multi-Band Spectral<br/>Transient Engine"]
    V1 --> R["Timbre-Matched Analysis-by-Synthesis<br/>(CQT + WORLD Vocoder Residual Loop)"]
    P1 --> R
    I1 --> R
    D1 --> R
    R --> M["Per-Stem .mid + combined_multitrack.mid<br/>+ autorefine_report.json"]
    M --> Q["Strict Pitch/Contour/Lyric QC<br/>+ Interactive MIDI QC Studio (:8765)"]
    Q --> S["LilyPond Sheet Music PDF<br/>+ Duplex Cover Page"]
```

---

## Quickstart

### Prerequisites
- **Python 3.11** + [`uv`](https://docs.astral.sh/uv/) (recommended — handles all audio/ML dependencies cleanly in an isolated environment)
- **`ffmpeg`** (for MP3/WAV conversion)
- **LilyPond 2.24+** (optional, for engraving `.ly` scores to PDF/MIDI)
- **Swift / macOS** (optional, for `add_score_cover.swift` duplex cover pages)

### 1. Run Automated Stems-to-MIDI on a Folder of Stems (or a Single WAV)

Works out of the box with **Basic Pitch**, **Transkun 2.0**, **`pyworld`**, and our **Analysis-by-Synthesis** engine:

```bash
uv run --python 3.11 --with "setuptools<81" --with-requirements requirements.txt \
  python scripts/stems_to_midi.py path/to/extracted_stems/ -o out/auto_midi --export-synth
```

Options:
- `--mode auto|vocal|piano|guitar|bass|strings|drums|other` — override automatic stem classification
- `--lyrics-file lyrics.txt` — optional lyrics file (plain `.txt` or markdown with `## Suno Lyrics`) for vocal alignment
- `--max-iters 4` — max Analysis-by-Synthesis refinement passes per stem
- `--export-synth` — writes before/after resynthesized WAVs (`synth_compare/`) so you can hear the audio-to-audio convergence

### 2. Optional: Enable Full 3-Model Vocal Ensemble (`SOME` + `ROSVOT`)

Out of the box, `stems_to_midi.py` runs Hard Auto-Tuned Basic Pitch V2 + Analysis-by-Synthesis on vocals with zero manual downloads. For the full **63.44% Onset F1** 3-Model Vocal Ensemble, clone these two open-source checkpoints into `./models/` (or set `BFS_MODELS_DIR=/path/to/models`):
- **SOME:** [`openvpi/SOME`](https://github.com/openvpi/SOME) → place pretrained checkpoint under `models/SOME/pretrained/0119_continuous256_5spk/`
- **ROSVOT:** [`RickyL-2000/ROSVOT`](https://github.com/RickyL-2000/ROSVOT) → place `rosvot`, `rwbd`, and `rmvpe` checkpoints under `models/ROSVOT/checkpoints/`

### 3. Launch Interactive MIDI + Audio + Karaoke QC Studio

Audition your generated score MIDI synced with the original full mix, isolated stems, click track, and live karaoke lyrics in your browser:

```bash
# Register a song
uv run --with mido python3 scripts/qc_midi_player.py --register \
  --slug my_song \
  --title "My Song" \
  --midi My_Song_Piano_Vocal.midi \
  --beat-grid _work/my_song/beat_grid.json \
  --ly My_Song_Piano_Vocal.ly \
  --stems-dir stems/my_song/extracted \
  --mix stems/my_song/mix.wav

# Start the shared QC Studio server on http://127.0.0.1:8765
uv run --with mido python3 scripts/qc_midi_player.py --serve
```

See [scripts/QC_STUDIO_GUIDE.md](scripts/QC_STUDIO_GUIDE.md) for the full QC Studio guide.

---

## Toolkit Reference

| Script | Purpose |
|---|---|
| `scripts/stems_to_midi.py` | **Main CLI:** auto-classifies stems, runs specialist transcribers + Analysis-by-Synthesis, outputs per-stem `.mid`, `combined_multitrack.mid`, and `autorefine_report.json` |
| `scripts/auto_midi/audio_compare.py` | Timbre-Matched Analysis-by-Synthesis iterative refiner (high-res CQT harmonic profile + WORLD Vocoder resynthesis) |
| `scripts/auto_midi/vocal_engine.py` | Tailored-Input 3-Model Vocal Ensemble (Hard Auto-Tuned Basic Pitch + `+5th UP` Male `SOME` + `ROSVOT`) + calibrated AbS pitch re-scoring |
| `scripts/auto_midi/instrument_engines.py` | `Transkun 2.0` Piano (with Basic Pitch fallback), Bass, Guitar, Strings, and Multi-Band Drum transient engine |
| `scripts/vocal_composite_midi.py` | Standalone 3-Model Specialist Vocal Composite CLI |
| `scripts/vocal_pitch_qc.py` | Strict `±0.85 st` vocal pitch QC (no octave folding) + melodic contour direction QC + word-aligned pitch contour dump |
| `scripts/lyric_timing_qc.py` | Compares engraved LilyPond lyrics against Whisper/forced-alignment word onsets |
| `scripts/piano_onset_transcribe.py` | Direct onset-level piano/keyboard transcription aligned to `beat_grid.json` |
| `scripts/measure_review.py` | Measure-by-measure multi-stem acoustic review against score MIDI |
| `scripts/vocal_performance_qc.py` | Expressive monophonic vocal pitch-bend MIDI generator & smoothness auditor |
| `scripts/activity_sync_qc.py` | Multi-stem audio activity synchronization checker |
| `scripts/qc_midi_player.py` | Multi-song browser **MIDI + Audio + Karaoke QC Studio** (`http://127.0.0.1:8765`) |
| `scripts/qc_piano_roll.py` + `scripts/piano_roll/` | Interactive Canvas Piano Roll + Waveform QC Viewer |
| `scripts/add_score_cover.swift` | Prepends a clean white duplex title page with customizable copyright footer (`BFS_COPYRIGHT_HOLDER`) |

---

## AI Agent Skills (`skills/`)

Every workflow in this repo also ships as a ready-to-use **`SKILL.md`** package under `skills/` (compatible with Antigravity, Claude Code, Codex, Cursor, and any `SKILL.md`-aware coding agent). Copy any folder into your project's `.agents/skills/` directory to let an AI agent run the pipeline autonomously:

| Skill | What It Automates | Bundled Scripts |
|---|---|---|
| [`skills/stems-to-midi`](skills/stems-to-midi/SKILL.md) | Automated multi-stem WAV → MIDI + Timbre-Matched Analysis-by-Synthesis + `MMS_FA` Syllable-Driven Legato Vocal Engraving | Uses `scripts/stems_to_midi.py` + `scripts/auto_midi/` |
| [`skills/suno-to-piano-vocal-sheet`](skills/suno-to-piano-vocal-sheet/SKILL.md) | End-to-end Suno Auto Split stems → piecewise beat-grid analysis → validated LilyPond PVG PDF/MIDI → automated self-QC | `analyze_stems.py`, `qc_score.py`, `validate_and_build_ly.py` |
| [`skills/suno-to-guitar-sheet`](skills/suno-to-guitar-sheet/SKILL.md) | Extract chords & audio-verified lyrics into a guitar chord chart and printable 1-page two-column Google Doc | `analyze_chords.py`, `md_to_gdoc.py` |
| [`skills/publish-to-ultimate-guitar`](skills/publish-to-ultimate-guitar/SKILL.md) | Convert local chord sheets to Ultimate Guitar Chords format, validate Guitar Pro 5 (`.gp5`) tabs, and populate UG submissions | `md_to_ug.py`, `validate_ug_tab_gp5.py` |
| [`skills/suno-to-youtube`](skills/suno-to-youtube/SKILL.md) | Render 1080p seamless AI-art morphing looping music videos from audio tracks for YouTube | `morph_loop.py`, `render.py`, `references/morph.md` |
| [`skills/suno-publish`](skills/suno-publish/SKILL.md) | Publish private Suno tracks cleanly in a background Chrome tab and archive metadata | — |
| [`skills/ug-feedback-review`](skills/ug-feedback-review/SKILL.md) | Review Ultimate Guitar Approval Queue moderator feedback and apply approved chart revisions | — |

---

## License

MIT License — see [LICENSE](LICENSE). Free to use, remix, and build on for your own music!
