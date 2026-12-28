---
name: publish-to-ultimate-guitar
description: >-
  Convert a local Guitar Chord Sheet (.md) into Ultimate Guitar Chords format and
  populate the Ultimate Guitar tab submission form in Chrome (with Artist Name,
  Key, Tuning, Capo, Difficulty, Backing Track Suno link, and Notes). Use when the
  user asks to publish, submit, or save a chord sheet/tab on ultimate-guitar.com.
---

# Publish Guitar Chord Sheet to Ultimate Guitar

Fast, repeatable workflow to convert any local `<Song>_Guitar_Chords.md` sheet into Ultimate Guitar's exact Chords format and submit (or save as personal) on `ultimate-guitar.com`.

## Prerequisites

- **YouTube Audio/Video Published First (REQUIRED for UG Public Queue):** Suno requires listeners to log in to hear full tracks, so UG reviewers cannot verify songs via `suno.com` links. **Before submitting any track to Ultimate Guitar**, upload the song to YouTube first (using `skills/suno-to-youtube/SKILL.md`) and record `youtube_url` in `./sources/<slug>.md` (and `**YouTube Link:**` in `<Song>_Guitar_Chords.md`).
- **Browser access:** Always use the user's external Chrome browser via `chrome-devtools` MCP (`new_page` with `background: true`, never steal focus, `close_page` when done) where the user is logged into `ultimate-guitar.com`. **Never** use the built-in/internal `browser` subagent.
- **Local files:** `<Song>_Guitar_Chords.md` and `./sources/<slug>.md` (with `youtube_url` and metadata).
- **Workspace containment:** Write any intermediate JSON payload only inside `./_work/` (never `/tmp` or `/var/folders`).

---

## Ultimate Guitar Approval Rubric Checklist (`/rubric` & `/howTo`)

To avoid rejection in UG's moderation queue (and qualify for immediate approval without the 3-day fix window):

1. **Artist & Song Naming (`1.1`, `1.2`, `1.3.C` — CRITICAL for Originals):**
   - If the song **IS publicly available on YouTube** (recommended): use **`Artist: <Your Artist Name>`**, **`Song: <Official Song Title>`**, and include the public `youtube.com` / `youtu.be` URL directly in `version_description` so UG reviewers can listen to the full track without logging in.
   - If the song is **NOT yet on YouTube**: run `suno-to-youtube` first to publish it on YouTube (with user approval), OR use **`Save as personal`** (private to your UG account, bypasses public approval).
   - Never add qualifiers like `(acoustic)`, `(live)`, `intro`, or `feat.` to the Song Name unless part of the official title.
2. **Listening Link & `version_description` (`1.4.B`, `1.8` & Server Validation):**
   - **CRITICAL Domain & Character Allowlist:** UG's server validator on `<input name="version_description">`:
     - **Rejects `|`** — separate clauses with ` - ` or `. ` (allowed punctuation: `()[]-,.%/:&+'"^#~`).
     - **Allowlists `youtube.com`/`youtu.be`**, `open.spotify.com`, `music.apple.com`, `soundcloud.com`, `deezer.com`, `tidal.com`, `amazon.com` (**rejects `suno.com`**). Always use the public YouTube URL in `version_description` (e.g., `Listen: https://youtu.be/...`) — do not rely on Suno links since Suno gates full playback behind login.
   - Keep `version_description` strictly musical (capo/arrangement notes + YouTube link). Never include personal chat (`"enjoy!"`, `"please rate"`) or zero-value claims (`"first version"`).
3. **Section Labels & Full Lyrics (`3.2.A`, `3.2.B`):**
   - Always write out **full lyrics & chords** for every repeated section and repeated line (never shorthand `[Chorus]` alone, and **never `x2` / `(x2)` / `x3` / `(x3)`** on lyric lines — required for beginners and Autoscroll).
   - Label every section explicitly in square brackets (`[Intro]`, `[Verse 1]`, `[Pre-Chorus]`, `[Chorus]`, `[Solo]`, `[Bridge]`, `[Outro]`) with a blank line between sections.
4. **Chord Lines, Alignment & Red Line (`1.6`, `3.1`, `3.3`):**
   - **No line over ~78 characters** (never cross UG's red vertical margin line).
   - **No extra text/parentheticals on chord lines or as fake lyric lines** (`3.3.B`) — never `(hold & fade)`, `(stop)`, `(x2)`, `(instrumental turnaround...)`, or `(hold)` sitting under chords; always use **`N.C.`** for no-chord pauses/stops (`3.3.C`).
   - **Align chords to lyrics, NEVER lyrics to chords (`3.1.B`):** Never insert large spaces or hyphenated word-splits inside lyric lines to make room for chords. Keep natural single-space prose in lyrics and position chords above the syllables.
   - **Custom voicings (`3.3.D`):** Include a clean `[Chords]` block at the top (`Gbmaj7  2x332x`) so players see exact jazz/extended shapes.
   - **No indented lyrics (`3.3.E`)** and **no empty line between a chord line and its lyric line (`3.1.D`)**.
   - Chords must be aligned directly above the syllable where they change (`3.1.B`).
5. **Guitar Pro 5 (`.gp5`) Section Markers (`4.8` — REQUIRED on ALL `.gp5` Submissions):**
   - UG moderators reject `.gp5` files under **Rule `4.8. Missing GP song parts`** if section markers (`Intro`, `Verse 1`, `Pre-Chorus`, `Chorus 1`, `Bridge`, `Solo`, `Outro`, `Coda`) are missing.
   - Always set `mh.marker = gp.Marker(title=...)` on the `MeasureHeader`s of every `.gp5` file (matching the exact bar numbers from `<Song>_Piano_Vocal.ly`) and verify with `validate_ug_tab_gp5.py` before uploading.
6. **ASCII Guitar Tabs (`*_Guitar_Tab.txt`) — No Empty Tab Parts:**
   - Never leave completely empty 6-string tab blocks (`e|---|`..`E|---|` with zero fret numbers) where the guitar stem rests — UG moderators flag and hold tabs with empty staves (`Please remove/fix empty tab parts`).
   - Omit empty tab blocks; if an entire `[Section]` is guitar-tacet, write `(Guitar tacet / rests)` under the section header instead of empty staves. Always run `validate_ug_tab_gp5.py` before submitting.

---

## Step 1: Generate the Ultimate Guitar Chord Sheet & Payload

Run the bundled converter script to produce both the permanent UG-compliant plain-text chord sheet (`<Song>_Ultimate_Guitar.txt`) and the temporary submission payload (`_work/<slug>_ug.json`):

```bash
python3 .agents/skills/publish-to-ultimate-guitar/scripts/md_to_ug.py \
  "<Song>_Guitar_Chords.md" \
  --source "sources/<slug>.md" \
  --artist "<Your Artist Name>" \
  --txt "<Song>_Ultimate_Guitar.txt" \
  --out "_work/<slug>_ug.json"
```

This automatically:
- Writes `<Song>_Ultimate_Guitar.txt` — a dedicated, copy-paste-ready UG-compliant chord sheet (pure ASCII, `[Chords]` block, standard `[Section]` tags, `N.C.` stops, zero markdown/pipes, ≤78 chars/line)
- Normalizes Unicode flats/sharps (`♭` → `b`, `♯` → `#`) so UG's chord parser recognizes 100% of chords
- Converts section headers to UG's standard brackets (`[Intro]`, `[Verse 1]`, `[Pre-Chorus]`, `[Chorus]`, `[Solo]`, `[Interlude]`, `[Bridge]`, `[Outro]`)
- Strips markdown fences and pipe bars so UG auto-highlights all chords cleanly with `Manually highlight chords = OFF`
- Validates against UG Rubric warnings (long lines >78 chars, `x2`/`x3` lyric shorthand, extra spaces inside lyrics) — **resolve all warnings before submitting!**
- Extracts `artist`, `song`, `key`, `tuning`, `capo`, `difficulty`, `suno_url`, and musical `notes`

### Step 1A: Validate ASCII Guitar Tabs & Guitar Pro 5 Files (When Submitting Tab / GP5)

Before submitting any `<Song>_Guitar_Tab.txt` or `<Song>.gp5` to Ultimate Guitar, run the bundled validator (and optional `--fix` auto-remediator) and verify **0 warnings**:

```bash
uv run --with pyguitarpro python3 \
  .agents/skills/publish-to-ultimate-guitar/scripts/validate_ug_tab_gp5.py \
  "<Song>_Guitar_Tab.txt" "<Song>.gp5" --ly "<Song>_Piano_Vocal.ly" --fix
```

This automatically strips any completely empty 6-string tab blocks (replacing guitar-tacet sections with `(Guitar tacet / rests)`), checks the 78-character margin line, and injects exact `MeasureHeader.marker` section labels from `<Song>_Piano_Vocal.ly` into `<Song>.gp5` (preventing Rule `4.8` rejections).

### Step 1B: Archive `<Song>_Ultimate_Guitar.txt` to Google Drive

As part of the formal workflow, upload (or update in-place) `<Song>_Ultimate_Guitar.txt` inside the song's folder under **`sheet-music-2026`** on Google Drive (root folder ID: `<YOUR_DRIVE_ROOT_FOLDER_ID>`):

```bash
# First time for a song (create song folder if needed, then upload):
gdrive mutate upload "<Song>_Ultimate_Guitar.txt" --parent <SONG_FOLDER_ID>

# Updating an existing UG sheet on Drive (preserves file ID & link):
gdrive mutate update <UG_DRIVE_ID> "<Song>_Ultimate_Guitar.txt"
```

Record `ug_txt_file` and `ug_drive_id` in `sources/<slug>.md` frontmatter so future revisions update in-place cleanly.

---

## Step 2: Populate Ultimate Guitar Submission Form (Background-Only 4-Call Fast Path)

> **CRITICAL Background & Focus Rule (NEVER Steal Focus):**
> - **Always** open a **new background tab** (`new_page` with `background: true`). **NEVER** pass `bringToFront: true` or steal Chrome/OS focus from the user!
> - **NEVER** use OS-level `press_key` (`Meta+V`) or mutate the user's real OS clipboard — instead, dispatch a **synthetic `ClipboardEvent('paste', { clipboardData })`** directly into Draft.js inside `evaluate_script` so the entire paste runs silently in the background!
> - **Always close the background tab** (`close_page`) as soon as submission finishes (unless explicitly asked to leave a draft open for review).
> - Always use the user's external Chrome browser via `chrome-devtools` MCP (**never** the built-in/internal `browser` subagent).

Open `https://www.ultimate-guitar.com/contribution/submit/tabs/?app_utm_source=ug&app_utm_medium=internal&app_utm_campaign=tpa_menu&app_utm_content=button&app_utm_term=submit` in a **new background tab** (`background: true`) and complete the form silently:

1. **Call 1 — Fill ALL metadata fields + paste `tab_content` into Draft.js silently (1 `evaluate_script`):**
   - **Prevent duplicate UG drafts:** Set **Artist** and **Song** first, then wait ~1.5s (`await new Promise(r => setTimeout(r, 1500))`) so UG's first autosave returns and locks in a single `draft_id` before filling the remaining fields (firing all 7 React `change` events simultaneously creates 7 orphaned draft rows!).
   - Expand `Add Tuning, Difficulty, Capo` if collapsed, then set **Type** (`Chords`), **Part** (`Whole song`), **Tuning** (`Standard`), **Capo** (`No capo`), **Key**, and **`<input name="version_description">`** via React-compatible native value setter + `input`/`change` events. *(Skip **Difficulty** — disabled on `Chords`. Leave **Manually highlight chords** = **`OFF`**.)*
   - **Silent Draft.js Paste (NO focus stealing, NO OS clipboard):**
     ```js
     const ce = document.querySelector('[contenteditable="true"]');
     const dt = new DataTransfer();
     dt.setData('text/plain', tabContent);
     ce.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
     ```
     *(Draft.js handles `paste` events natively in the background, preserves all newlines, and syncs `#js-tab-text` automatically without focusing the window!)*
2. **Call 2 — Click `Re-check` (Automagic) & Read Status via 1-Line JS:**
   - Click **`Re-check`** (`includeSnapshot: false`), then run a tiny `evaluate_script` to verify `#js-tab-text.value.length > 500`, Automagic score, warnings, and any `.has-error` elements directly — **do NOT read 20KB accessibility snapshots** with `view_file`.
3. **Call 3 — Submit Tab & Close Background Tab:**
   - Click **`Submit tab`** (`includeSnapshot: false`), wait ~2s, verify the redirect URL (`contribution/queue/decision/view?id=...`) via a 1-line `evaluate_script`.
   - Record `ug_queue_url` in `sources/<slug>.md`, then **immediately close the background tab (`close_page`)**. *(Because `youtube_url` is already included in `version_description`, reviewers can listen to the full track immediately without logging in.)*

---

## Step 3: Save or Submit (Always Respect User Intent)

- **Default safety:** Unless the user explicitly says *"go ahead and submit it publicly"* or *"save as personal"*, pause with the form completely filled & previewed and ask whether they want to:
  1. **`Submit tab`** *(publishes to Ultimate Guitar's public approval queue)*, or
  2. **`Save as personal`** *(saves immediately as a private Personal Tab in their UG account)*.
- If a CAPTCHA or verification prompt appears on submit, stop immediately and ask the user to complete it directly in Chrome.
- Clean up `_work/<slug>_ug.json` after completion.
