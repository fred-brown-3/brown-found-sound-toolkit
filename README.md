# Brown Found Sound Toolkit

**Open-source, self-contained WAV-stems → MIDI → Sheet Music, Audio QC & AI Agent Skills toolkit** built by [Brown Found Sound](https://brown-found-sound.fred-brown-3.chatgpt.site).

Point a single command (or an AI coding agent using the bundled `skills/`) at isolated audio stems — from **Suno Auto Split**, **Demucs / UVR**, or any DAW bounce — to generate:
1. **Automatically refined per-stem & multi-track MIDI** using stem-specialized free SOTA models + closed-loop **Timbre-Matched Analysis-by-Synthesis**.
2. **Strict acoustic Quality Control reports** (no octave folding, ±0.85 semitone pitch & melodic contour checks, lyric-to-audio timing checks, and onset-level piano transcription).
3. **Interactive browser-based MIDI + Audio + Karaoke QC Studio** (`:8765`) and **Canvas Piano Roll Viewer** for instant side-by-side listening against the original stems.
4. **Publication-ready LilyPond Piano / Vocal / Guitar-Chord PDFs**, Guitar Chords / Ultimate Guitar `.txt` & `.gp5` validation, and 1080p looping YouTube music videos.

> **A Note on Moving Fast:** This toolkit is shared so other musicians, arrangers, and builders can produce faster *today* without starting from scratch. That said, open-source AI music transcription and audio tooling are evolving at breakneck speed — new models (such as `MuScriptor`, next-gen singing-voice transcribers, and differentiable synths) are landing every few months. Treat this repo as a modular launchpad, swap in stronger models as they arrive, and keep an eye on what's next!

---

## Visual Tour of the Tools

### 1. MIDI + Audio + Karaoke QC Studio (`scripts/qc_midi_player.py`)
Audition your engraved score MIDI synced bar-by-bar with the original full mix, isolated stems, click track, stereo L/R panning, and live karaoke lyrics — click any bar or word to loop and log QC flags.

![MIDI QC Studio](docs/images/midi-qc-studio.png)

### 2. Interactive Canvas Piano Roll + Waveform Viewer (`scripts/qc_piano_roll.py`)
Inspect note onsets, durations, and pitch against the synchronized audio waveform with Split L/R playback (Original Left / MIDI Right), pitch-shift nudging, and live diff inspection.

![Canvas Piano Roll Viewer](docs/images/piano-roll-viewer.png)

### 3. Publication-Grade Engraved Sheet Music (`LilyPond` + `scripts/add_score_cover.swift`)
Syllable-locked legato vocal notation, concert-pitch guitar chord symbols, playable two-hand piano accompaniment, and plain duplex title pages compiled with zero warnings.

![Engraved Sheet Music Sample](docs/images/sheet-music-sample.png)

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
    Q --> S["LilyPond Sheet Music PDF<br/>+ Guitar Chords + YouTube Video"]
```

---

## Installation & Setup

### 1. Install System Prerequisites
- **[`uv`](https://docs.astral.sh/uv/)** (manages Python 3.11 and all ML/audio dependencies automatically — no manual `venv` juggling):
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```
- **`ffmpeg`** (for decoding MP3/M4A stems to WAV and rendering looping videos):
  ```bash
  # macOS (Homebrew)
  brew install ffmpeg
  # Ubuntu / Debian
  sudo apt install ffmpeg
  ```
- **LilyPond 2.24+** *(optional — needed to compile `.ly` files into sheet music PDFs & MIDIs)*:
  ```bash
  brew install lilypond
  ```

### 2. Clone the Repository
```bash
git clone https://github.com/fred-brown-3/brown-found-sound-toolkit.git
cd brown-found-sound-toolkit
```

### 3. Run Your First Automated Stems-to-MIDI Conversion
Works out of the box with **Basic Pitch**, **Transkun 2.0**, **`pyworld`**, and our **Analysis-by-Synthesis** refiner (zero manual weight downloads required):

```bash
uv run --python 3.11 --with "setuptools<81" --with-requirements requirements.txt \
  python scripts/stems_to_midi.py path/to/extracted_stems/ -o out/auto_midi --export-synth
```

Useful flags:
- `--mode auto|vocal|piano|guitar|bass|strings|drums|other` — override automatic stem classification
- `--lyrics-file lyrics.txt` — optional lyrics file (plain `.txt` or markdown with `## Suno Lyrics`) for vocal alignment
- `--max-iters 4` — max Analysis-by-Synthesis refinement passes per stem
- `--export-synth` — saves before/after resynthesized WAVs (`out/auto_midi/synth_compare/`) so you can hear the audio-to-audio convergence

### 4. Optional: Enable the Full 3-Model Vocal Ensemble (`SOME` + `ROSVOT`)
Out of the box, vocals run Hard Auto-Tuned Basic Pitch V2 + Analysis-by-Synthesis. To unlock the full **63.44% Onset F1** 3-Model Ensemble, clone these two free open-source checkpoints into `./models/` (or set `export BFS_MODELS_DIR=/path/to/models`):
- **SOME:** [`openvpi/SOME`](https://github.com/openvpi/SOME) → place pretrained checkpoint under `models/SOME/pretrained/0119_continuous256_5spk/`
- **ROSVOT:** [`RickyL-2000/ROSVOT`](https://github.com/RickyL-2000/ROSVOT) → place `rosvot`, `rwbd`, and `rmvpe` checkpoints under `models/ROSVOT/checkpoints/`

### 5. Optional: Launch Interactive MIDI + Audio + Karaoke QC Studio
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

### 6. Optional: Customize the Cover Page Copyright Notice
When adding a plain duplex title page with `scripts/add_score_cover.swift` (macOS):
```bash
BFS_COPYRIGHT_HOLDER="Your Name" swift scripts/add_score_cover.swift \
  "Song Title" score_nocover.pdf Song_Title_Piano_Vocal.pdf
```

---

## AI Agent Skills (`skills/`)

If you use an AI coding agent (**Antigravity**, **Claude Code**, **Codex**, **Cursor**, or any `SKILL.md`-compatible agent), this repo ships **7 ready-to-use AI skills** under `skills/` so your agent can run the entire music-production workflow end-to-end.

### Installing the Skills Into Your Project
Copy the `skills/` folders into your workspace's `.agents/skills/` directory (or your agent's global skills folder):
```bash
mkdir -p /path/to/your-music-project/.agents/skills
cp -R skills/* /path/to/your-music-project/.agents/skills/
```
*(If a skill references Google Drive sync, replace `<YOUR_DRIVE_ROOT_FOLDER_ID>` in its `SKILL.md` with your own Drive folder ID, and replace `<Your Name>` / `<Your Artist Name>` with your credits.)*

### Included Skills & How They Chain Together

| Step | Skill | Purpose & When to Use | Bundled Scripts |
|---:|---|---|---|
| 1 | [`skills/stems-to-midi`](skills/stems-to-midi/SKILL.md) | **Core WAV → MIDI engine.** Runs `stems_to_midi.py` + Timbre-Matched Analysis-by-Synthesis across all stems and applies the `MMS_FA` Syllable-Driven Legato Vocal Engraving anti-jitter rule. | Uses `scripts/stems_to_midi.py` + `scripts/auto_midi/` |
| 2 | [`skills/suno-to-piano-vocal-sheet`](skills/suno-to-piano-vocal-sheet/SKILL.md) | **Full Piano / Vocal / Guitar-Chord PDF.** Acquires Suno Auto Split stems, builds a Drums-anchored piecewise beat grid, validates exact bar durations & syllable counts in LilyPond, runs 4-way automated self-QC, and compiles PDF + MIDI. | `analyze_stems.py`, `qc_score.py`, `validate_and_build_ly.py` |
| 3 | [`skills/suno-to-guitar-sheet`](skills/suno-to-guitar-sheet/SKILL.md) | **Guitar Chord Sheets.** Extracts chords & audio-verified lyrics into a clean markdown guitar chord chart and printable 1-page two-column Google Doc. | `analyze_chords.py`, `md_to_gdoc.py` |
| 4 | [`skills/suno-to-youtube`](skills/suno-to-youtube/SKILL.md) | **Looping Music Videos.** Generates seamless 1080p AI-art morphing loops synchronized to your audio track for YouTube publishing. | `morph_loop.py`, `render.py`, `references/morph.md` |
| 5 | [`skills/suno-publish`](skills/suno-publish/SKILL.md) | **Suno Visibility.** Publishes private Suno tracks to Public in a background Chrome tab and archives metadata locally. | — |
| 6 | [`skills/publish-to-ultimate-guitar`](skills/publish-to-ultimate-guitar/SKILL.md) | **Ultimate Guitar Submission & GP5 Validation.** Converts markdown chord charts to Ultimate Guitar Chords format, validates Guitar Pro 5 (`.gp5`) tabs, and populates the UG submission form. | `md_to_ug.py`, `validate_ug_tab_gp5.py` |
| 7 | [`skills/ug-feedback-review`](skills/ug-feedback-review/SKILL.md) | **Moderation Follow-Up.** Reviews Ultimate Guitar Approval Queue moderator comments, proposes a per-track fix plan, and applies approved revisions cleanly. | — |

---

## Script Reference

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

## License

MIT License — see [LICENSE](LICENSE). Free to use, remix, and build on for your own music!
