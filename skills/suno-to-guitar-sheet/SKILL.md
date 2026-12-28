---
name: suno-to-guitar-sheet
description: >-
  End-to-end pipeline to find and download a liked song from suno.com via Chrome,
  extract its chords and audio-verified lyrics, write a markdown guitar chord sheet,
  and publish a printable single-page two-column Google Doc. Use when the user asks
  to pull a song from Suno and turn it into guitar chords/tabs or a printable chord sheet.
---

# Suno to Guitar Chord Sheet Pipeline

End-to-end workflow for turning a user's **Liked** song on `suno.com` into:
1. A local audio file (`.mp3` / `.m4a`) in the workspace
2. A local markdown guitar chord sheet (`<Song_Name>_Guitar_Chords.md`)
3. A printable **single-page** two-column Google Doc (visually verified to fit on 1 page)

## Prerequisites

- **Browser access:** Always use the user's external Chrome browser via `chrome-devtools` MCP (`new_page` with `background: true`, never steal focus, `close_page` when done). **Never** use the built-in/internal `browser` subagent (`TypeName: "browser"`).
- **Google Docs CLI** (`gdocs` skill) signed in for pushing the single-page printable Google Doc.
- **`ffmpeg` & `python3`** for local chromagram/bass/tempo analysis.

---

## Workspace Containment & Local Source Archive

- **Never write or read temporary files in `/tmp`, `/private/tmp`, `/var/folders`, or any directory outside this workspace.**
- Keep all intermediate working files (verification PDFs, temporary batch JSONs, short `ffmpeg` verification clips) inside a local **`./_work/`** subfolder of this workspace, and clean up temporary PDFs/clips after visual verification.
- **Local Source Archive (`./sources/<slug>.md`):** For every song fetched from Suno, save a permanent Markdown file with YAML frontmatter in `./sources/<slug>.md` containing:
  - YAML frontmatter: `title`, `artist`, `artist_url`, `clip_id`, `suno_url`, `created`, `published`, `duration`, `plays`, `likes`, `caption`, `audio_files`, `chord_sheet`, `gdoc_id`, `gdoc_url`, `style_summary`, `style_prompt`
  - Body: full raw **Suno Lyrics (Source Text)** and **Audio-vs-Suno Notes**
- **Cache-First Rule (Step 0):** Before launching the browser to fetch a song from Suno, ALWAYS check `./sources/` first. If `./sources/<slug>.md` and its local audio file already exist, **skip Chrome/Suno completely** — reuse the cached metadata, audio file, and `gdoc_id` (passing `--doc-id <gdoc_id>` to `md_to_gdoc.py` to update the Google Doc in place!).
- The **only** external folder that may ever be touched is `~/Downloads/` — and only if Chrome's default download location is still set to `~/Downloads/` (moving newly downloaded MP3s into the workspace).

---

## Multi-Song Batch Mode (Parallel Subagent Fan-Out)

When the user requests guitar chord sheets for **multiple songs** (e.g., "top most played", a list of titles, or an album/playlist):

1. **Single Browser Pass (Sequential in External Chrome):**
   - Use **external Chrome via `chrome-devtools` MCP** (`new_page` with `background: true`, never steal focus, `close_page` when done; **never** the built-in `browser` subagent) to gather all matching song metadata (title, URL, artist, date, style tags, Suno lyrics) and trigger all MP3 downloads in one continuous browser session (avoiding tab/session contention).
   - Move all downloaded `.mp3` files from `~/Downloads/` into the workspace in **one** batched `mv` command (so at most one sandbox approval prompt if needed).
2. **Parallel Per-Song Fan-Out (`self` Subagents):**
   - Immediately launch **one `self` subagent per song in parallel** (`invoke_subagent` with `TypeName: "self"`, `Model: "inherit"`).
   - Each subagent independently runs Steps 3–5 for its assigned song:
     1. Run `analyze_chords.py "<song.mp3>"` in parallel with `read_file` audio listening + Suno lyrics phonetic cross-check.
     2. Write `<Song_Name>_Guitar_Chords.md`.
     3. Run `md_to_gdoc.py "<Song_Name>_Guitar_Chords.md" --export-pdf` (which writes the verification PDF to `./_work/<slug>.pdf` inside the workspace) and visually verify the 1-page PDF with `read_file`, then remove the temporary PDF from `./_work/`.
     4. Return the local `.md` path, Google Doc link, key/tempo/capo summary, and any audio-vs-Suno lyric notes.
3. **Consolidated Summary:**
   - Once all parallel subagents report back, present a single clean summary table with clickable links to every `.md` file and single-page Google Doc.

---

## Step 1: Locate the Song in Suno ("Liked" Library)

Using the user's external Chrome browser via `chrome-devtools` MCP (**never** the built-in `browser` subagent):

> **Background-Only Rule (NEVER Steal Focus):** Always open a **new background tab** (`new_page` with `background: true`), **never** pass `bringToFront: true` or steal OS/keyboard focus from the user, and **close the background tab (`close_page`)** as soon as the metadata & downloads are finished.

1. Open `https://suno.com/me` (Library).
2. Click the **`Liked`** filter toggle button (`button "Liked"`). *(Note: `Hide Stems` is enabled by default, so Filters will show `Filters (2)`.)*
   - **Rule:** Any song the user requests for download will be flagged as **Liked**. Always filter to Liked songs first.
3. Type the **exact** requested song title into the **`Search`** textbox (`textbox "Search"`). Do **not** run secondary broad keyword searches unless the exact-title search returns 0 results.
4. **Handle duplicate titles / variants:**
   - Multiple liked generations or covers may share the same or similar title (e.g., `Folded Spacetime`, `Folded Spacetime (Jazz)`, `Folded Spacetime (Supersonic v2)`).
   - If there is **more than one** matching liked track (and the user's prompt doesn't unambiguously single out one exact title), **STOP and ask the user to pick** before downloading. Distinguish candidates clearly by listing for each:
     - Exact title & cover lineage (if any)
     - Date published / created
     - Duration
     - Style / genre prompt tags
     - Clip URL / ID

---

## Step 2: Capture Metadata & Download Audio

Once the exact song is confirmed:

1. Click the song title link to open its detail page (`https://suno.com/song/<clip-id>`).
2. Extract metadata from the page (expand **`... More`** under **Lyrics** and **Styles** if collapsed):
   - **Exact Title** & **Artist**
   - **Song URL / Clip ID** & cover lineage (`Made from`, if applicable)
   - **Date published / created** (and whether published or unpublished)
   - **Duration**
   - **Full Style prompt / summary style tags**
   - **Full Suno lyrics text**
3. **Download the audio (Suno Modal UI):**
   - Click the **`...`** (**More options**) button on the song (works from either the Library row or the song detail page).
   - Click **`Download`** (`menuitem "Download"`). *(This opens the `Download '<Song Title>'` modal dialog.)*
   - Select **`MP3`** (preferred) or **`M4A`** in the modal, then click the **`Download`** (or **`Unlock & Download`** if not previously unlocked) button and wait for the download to finish.
   - Move or copy the downloaded audio file from `~/Downloads/` into the active workspace folder so it is archived alongside the chord sheet.

---

## Step 3: Audio-First Lyrics & Chord Extraction

### 3A. Spectral / Harmonic Analysis
Run the bundled analysis script on the downloaded audio file:

```bash
python3 .agents/skills/suno-to-guitar-sheet/scripts/analyze_chords.py "<path/to/song.mp3>"
```

This prints:
- Global pitch-class distribution (for exact key detection)
- Per-second bass note, best-matching chord (including maj7, m7, 7, sus4, m7b5), and top pitch classes
- Estimated BPM

### 3B. Direct Listening & Lyrics Reconciliation
Listen to the audio file directly with `read_file` (and slice short 15–20s verification clips with `ffmpeg` into the scratch directory for any ambiguous lines or chord transitions).

> **CRITICAL LYRICS RULE — Audio Is Always the Source of Truth:**
> - Suno's sung audio frequently diverges from the written lyrics on the Suno page (dropped/added words, mispronunciations, or intentional/unintentional variations).
> - **Always transcribe what is actually sung in the audio file.**
> - Use the **Suno lyrics text** only as a **phonetic / language-barrier reference** to untangle tricky pronunciation or strange phonetic spellings the user wrote to guide Suno's singing.

### 3C. Guitar Voicings & Capo Option
- Determine the concert-pitch key, time signature, feel/groove, and section-by-section chord progression (Intro, Verse, Pre-Chorus, Chorus, Bridge/Solo, Outro) with timestamps.
- If the concert key uses many barre chords (e.g., B♭m, E♭m, A♭, G♭, D♭), always include a **Guitar-Friendly Capo Option** (e.g., Capo 1 in A minor shapes) with a side-by-side chord & voicing transpose table.

---

## Step 4: Write Local Markdown Chord Sheet

Create `<Song_Name>_Guitar_Chords.md` in the workspace root containing:
- **Header:** Title, Suno Style tags, Date Published, Key, Time/Tempo/Feel, and Capo option
- **Chord Voicing Reference:** Concert-pitch voicings + Capo-friendly transpose table
- **Aligned Chords & Lyrics:** Monospace fenced `text` blocks per section with timestamps and brief groove/transition cues
- **Playing & Groove Tips:** Concise strumming/fingerstyle comping notes

> **UG-Clean Authoring Rules (Avoid Approval Queue Rejections Later):**
> - **Align chords to lyrics, NEVER lyrics to chords:** Keep normal single-space prose in every lyric line. Never insert extra mid-line spaces (e.g., `would     keep`) or split words with hyphens (`sur-  vivors`) just to make room for chords.
> - **Write out all repeated lyrics in full:** Never use `(x2)`, `(x3)`, or `x2`/`x3` repeat shorthand on lyric lines or choruses — type out every repeated line and its chords (required by Ultimate Guitar Rubric `3.2.A` for Autoscroll).
> - **Use `N.C.` for stops/breaks:** Always write `N.C.` on the chord line instead of `(stop)`, `(break)`, or `(rest)` (UG Rubric `3.3.C`).

---

## Step 5: Push Printable Single-Page Google Doc

Use the bundled one-command publisher script (no hand-written batch JSON needed!):

```bash
python3 .agents/skills/suno-to-guitar-sheet/scripts/md_to_gdoc.py \
  "<Song_Name>_Guitar_Chords.md" \
  --export-pdf
```

This automatically:
- Parses the markdown header, No Capo + Capo chord voicing cards, and all sections
- Auto-balances the **two-column** US Letter layout and picks the exact `Roboto Mono` font size (`6.4–8.2pt`) so the entire song fits on **1 single printable page** with bold indigo chords over dark charcoal lyrics
- Writes any temporary batch JSON to `./_work/` inside the workspace (never `/tmp` or `/var/folders`) and deletes it immediately after pushing
- Creates the paged Google Doc (`--pageless=false`), pushes all styling in 1 batch API call, and exports `./_work/<Song_Name>_Guitar_Chords.pdf`

**Visual Verification:**
- Inspect `./_work/<Song_Name>_Guitar_Chords.pdf` with `read_file` to confirm it renders cleanly on **1 single page** with zero overflow or orphan wraps, then delete the temporary PDF from `./_work/` (or keep `./_work/` tidy).
- If any tweak is needed, edit `<Song_Name>_Guitar_Chords.md` and re-run `md_to_gdoc.py --doc-id <DOC_ID>` to update in place.
- Provide clickable links to both the local `.md` file and the Google Doc in your final response.

---

## Step 6: Sync to Google Drive (`sheet-music-2026/<Song Name>/`)

After creating/updating the local chord sheet and Google Doc, sync the song's assets to its subfolder in Google Drive under **`sheet-music-2026`** (Folder ID: `<YOUR_DRIVE_ROOT_FOLDER_ID>`):

1. Search inside `<YOUR_DRIVE_ROOT_FOLDER_ID>` for `<Song Name>` (create it with `gdrive mutate mkdir "<Song Name>" --parent <YOUR_DRIVE_ROOT_FOLDER_ID>` if it does not exist).
2. Upload (or `gdrive mutate update` if already present) the song's audio file (`.mp3`), guitar chord sheet (`<Song_Name>_Guitar_Chords.md`), and source metadata (`./sources/<slug>.md`) into `<Song Name>/`.
3. Move the newly created printable Google Doc into `<Song Name>/` (`gdrive mutate mv <GDOC_ID> <SONG_FOLDER_ID>`) so all assets for the song live in one folder.
