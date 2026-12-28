---
name: suno-to-piano-vocal-sheet
description: >-
  Generate printable Piano / Vocal / Guitar (PVG) sheet music PDFs from Suno songs
  using Suno Auto Split isolated stems, adaptive per-stem transcription, LilyPond
  engraving with beat/syllable validation, and automatic upload to Google Drive
  (sheet-music-2026/<Song Name>/). Use when the user asks for piano sheet music,
  vocal sheet music, or printable PDF notation for a song.
---

# Suno to Piano / Vocal / Guitar Sheet Music Pipeline

End-to-end workflow to turn a Suno song into a publication-grade printable PVG PDF (`.pdf`), LilyPond source (`.ly`), and MIDI preview (`.midi`), synced to Google Drive.

## Default Score Preferences (Unless Overridden)
- **Key:** Original concert key (add a header note for guitar Capo shapes when helpful, e.g., `Guitar Capo 1: Am Shapes`).
- **Male Vocal Staff:** Octave treble clef (`\clef "treble_8"` — sounding pitch names in LilyPond, printed one octave up).
- **Guitar Chords:** Concert-pitch chord symbols only above the vocal staff (`\set majorSevenSymbol = \markup { maj7 }`, no fretboard diagrams).
- **Piano Accompaniment:** Intermediate playable arrangement tailored to the song's groove and voicings.
- **Page Setup:** US Letter (`letter`), clean section breaks (`\break` before major sections), zero compression warnings, no orphan 1-system final page.
- **Copyright Footer (Every Page):** Include `oddFooterMarkup` and `evenFooterMarkup = \oddFooterMarkup` in `\paper` with `© 2026 <Your Name> • Free for non-commercial use • Commercial rights reserved` (centered, `\fontsize #-2`), and add the cover page with `scripts/add_score_cover.swift` which prints the same notice at the bottom of the cover.

---

## Step 1: Acquire Isolated Stems via Suno Auto Split
Never transcribe vocal or piano parts from a full stereo mix when Suno stems are available.

1. Check `./stems/<slug>/extracted/` first — reuse cached stems if already downloaded.
2. Otherwise, use the external Chrome browser via `chrome-devtools` MCP (`new_page` with `background: true`, never steal focus, `close_page` when done; **never** use the built-in `browser` subagent):
   - Open `suno_url` from `./sources/<slug>.md`.
   - Top banner **More options** → **Download** → **Manage** (under **Stems & MIDI**) → **Auto split** → **Extract** (or download existing split).
   - Click **Download** on the split bundle (MP3 + WAV) and wait for downloads in `~/Downloads/`.
   - *(Note: Direct MIDI export / Advanced split is gated behind Suno Premier; Auto Split audio stems are available on standard/Pro tiers and are sufficient.)*
3. Move the downloaded ZIP/WAVs from `~/Downloads/` into `./stems/<slug>/` and unzip to `./stems/<slug>/extracted/`.

---

## Step 2: Run Automated Stems-to-MIDI + Unified Multi-Stem Analyzer
Always run our standard self-contained **Stems-to-MIDI + Analysis-by-Synthesis** pipeline first (`scripts/stems_to_midi.py stems/<slug>/extracted -o _work/<slug>/auto_midi --lyrics-file sources/<slug>.md`) to generate refined per-stem MIDIs (`Vocals.mid`, `Bass.mid`, `Synth.mid`/`Keyboard.mid`, `Guitar.mid`, `Drums.mid`, `combined_multitrack.mid`). For vocal notation, anchor lyrics to `Vocals.wav` via **Meta `MMS_FA` CTC Forced Alignment** on a clean **8th-note grid** with **Syllable-Driven Legato Smoothing** (155 ms vibrato-flattened WORLD F0; stretch across voiced sustain; never break same-pitch notes on the same syllable; slur melismas only on real sustained pitch changes).

Different songs produce different stems, and vocals frequently enter on **bar-crossing pickups (anacruses)** in beats 3–4 before the chord downbeat (or delayed after Beat 1). Always run the bundled analyzer script FIRST so every stem is locked to the **same piecewise real beat grid** (`np.interp` on `Drums.wav`, zero cumulative tempo drift):

```bash
uv run --with librosa --with scipy --with numpy --with faster-whisper python3 \
  .agents/skills/suno-to-piano-vocal-sheet/scripts/analyze_stems.py \
  stems/<slug>/extracted --words
```

*(Pass `--sharp` for sharp keys like E minor / D major, or `--start-bpm <N>` if the song is slow/fast.)*

Then review the unified bar-by-bar timeline to map available stems and preserve exact syncopation:
- **Never force lyric lines to start on Beat 1** — place vocal pickups in beats 3–4 of the preceding bar so the stressed syllable lands squarely on Beat 1 with the piano/bass chord hit (and respect delayed vocal entries when the chord hits first).
- **Respect tempo shifts / fermatas** flagged in Section 2 of the analyzer output (`\fermata`, `rit.`, `a tempo`).
- **Lead Vocal (`Vocals.wav`)** → Vocal staff melody, phrasing, and melismas (listen directly with `read_file` on the MP3 + exact beat positions from `analyze_stems.py`).
- **Drums (`Drums.wav`)** → Dynamic piecewise beat-grid anchor.
- **Bass (`Bass.wav`)** → Piano Left Hand bassline, walk-ups, and groove rhythm (also authoritative for chord roots — never let an older chord chart clash with `Bass.wav`!).
- **Keyboards / Synth / Strings (`Keyboard.wav`, etc.)** → Piano Right & Left Hand **transcribed directly from actual onsets** (`scripts/piano_onset_transcribe.py` + direct listening). **NEVER synthesize generic arpeggios or block-chord patterns from chord labels** — adapt what is actually played (exact register, rhythms, melodic motifs, rolls, and rests) for two playable hands.
- **Guitar / Lead (`Guitar.wav`, etc.)** → Written-out melodic leads for Intros and Interludes.

*(If a song has rapid-fire spoken/patter sections alongside sung choruses, use tight readable rhythmic patter notation with reduced lyric font size `-1.2` and exact syllable-per-bar validation.)*

---

## Step 3: Build, Validate & Run Automated Self-QC Loop
1. Generate `<Song_Name>_Piano_Vocal.ly` using a Python validation script that asserts BEFORE compiling:
   - Every measure in Vocal, Piano RH, and Piano LH sums to **exact time-signature beats** (e.g., `4.0` in 4/4).
   - Every bar's sung note count equals its exact lyric syllable count (tracking ties `~` and slurs `(` `)` continuously across bars; never leave standalone `—` tokens in `\lyricmode`).
2. Compile with LilyPond (`lilypond -o <Song_Name>_Piano_Vocal <Song_Name>_Piano_Vocal.ly`) and confirm **zero warnings and zero errors**.
3. **Run the Automated Self-QC Verifier (`qc_score.py`):**
   ```bash
   uv run --with mido --with librosa --with scipy --with numpy --with faster-whisper python3 \
     .agents/skills/suno-to-piano-vocal-sheet/scripts/qc_score.py \
     <Song_Name>_Piano_Vocal.midi stems/<slug>/extracted \
     --ly <Song_Name>_Piano_Vocal.ly --start-bpm <BPM>
   ```
   - Automatically checks **Vocal Pitch & Timing** (`MIDI Track` vs. `Vocals.wav`), **Word-to-Pitch & Word-Timing** (`faster-whisper` vs. `MIDI Vocal`), **Piano LH Bass Roots** vs. `Bass.wav`, and **Piano RH Harmonic Similarity** vs. `Keyboard.wav`.
   - **Self-Correction Loop:** Fix any flagged bars (pitch errors, shifted words, bass mismatches, low harmonic similarity) and re-run `qc_score.py` until all 4 checks pass cleanly (>90–95% match) BEFORE delivering to the user.
4. Render all PDF pages to PNG via Ghostscript (`gs -dNOPAUSE -dBATCH -sDEVICE=png16m -r140 ...`) into the scratch directory and **visually inspect pages with `read_file`** to verify lyric alignment, chord spacing, and clean page turns.

---

## Step 4: Sync to Google Drive (`sheet-music-2026/<Song Name>/`)
- Root Drive folder: **`sheet-music-2026`** (ID: `<YOUR_DRIVE_ROOT_FOLDER_ID>`).
- Find or create the per-song subfolder `sheet-music-2026/<Song Name>/`.
- Upload new files with `gdrive mutate upload <file> --parent <SONG_FOLDER_ID>`, or update existing files in place with `gdrive mutate update <FILE_ID> <file>` (preserving share links):
  - `<Song_Name>_Piano_Vocal.pdf`
  - `<Song_Name>_Piano_Vocal.ly`
  - `<Song_Name>_Piano_Vocal.midi`
  - Isolated Lead Vocal stem (`(Vocals).mp3`) if newly extracted
