---
name: ug-feedback-review
description: >-
  Check Gmail for Ultimate Guitar Approval Queue reviewer comments and change
  requests, propose a clear per-track fix plan for user approval, and—once
  approved—apply updates locally, in Ultimate Guitar's Approval Queue (via
  silent background Chrome tab), and on Google Drive (sheet-music-2026). Use
  when the user asks to check for Ultimate Guitar feedback, review moderator
  comments, or address change requests on submitted tabs.
---

# Ultimate Guitar Feedback Review & Fix Workflow

Structured, human-in-the-loop workflow for checking Ultimate Guitar Approval Queue feedback in Gmail, presenting a clear action plan for approval, and cleanly executing approved updates across local chord sheets, Ultimate Guitar, and Google Drive.

## Prerequisites

- **Gmail CLI (`gmail` skill):** Read-only access to check recent Ultimate Guitar Approval Queue emails.
- **Browser access (for Step 3 execution):** External Chrome browser via `chrome-devtools` MCP (`new_page` with `background: true`, never steal focus, `close_page` when done) logged into `ultimate-guitar.com`. **Never** use the built-in/internal `browser` subagent.
- **Google Drive CLI (`gdrive` skill):** Sync updated `<Song>_Ultimate_Guitar.txt` and `<Song>_Guitar_Chords.md` files to `sheet-music-2026` (root folder ID: `<YOUR_DRIVE_ROOT_FOLDER_ID>`).
- **Workspace containment:** Keep any temporary JSON payloads strictly inside `./_work/` and delete them after completion.

---

## Step 1: Check Gmail & Map Feedback to Local Archives

1. Search recent Ultimate Guitar Approval Queue notifications via `gmail`:
   ```bash
   gmail readonly read 'from:no-reply@ultimate-guitar.com subject:"Approval Queue"' --max 10
   ```
   *(If 0 hits, broaden to `gmail readonly read "from:ultimate-guitar" --max 10`.)*
2. For each unaddressed comment email, extract:
   - **Track title** & **Reviewer username**
   - **Exact comment / line numbers / rubric rule cited**
   - **Timestamp**
3. Match each track to its local archive in `./sources/<slug>.md` to retrieve:
   - `ug_queue_url` (e.g., `https://www.ultimate-guitar.com/contribution/queue/decision/view?id=...`)
   - `youtube_url` (public YouTube listening link — preferred over `suno_url` since Suno requires login for full playback)
   - `suno_url` (original Suno link)
   - `chord_sheet` (`<Song>_Guitar_Chords.md`)
   - `ug_txt_file` (`<Song>_Ultimate_Guitar.txt`) and `ug_drive_id`
4. Inspect the relevant lines in `<Song>_Guitar_Chords.md` (and `<Song>_Ultimate_Guitar.txt`) to confirm the exact root cause before proposing fixes.

---

## Step 2: Present Summary & Action Plan — STOP for User Approval

> **MANDATORY APPROVAL GATE:** Never edit local files, Google Drive files, or Ultimate Guitar submissions until the user explicitly approves the plan.

Present a concise, scannable response containing:
1. **Summary Table:** Track name, reviewer name & exact feedback, clickable link to local `<Song>_Guitar_Chords.md`, and clickable `ug_queue_url`.
2. **Proposed Fix Plan (numbered per track):**
   - Exact edit to make (e.g., replace `(stop)` with `N.C.`, expand `x2`/`x3` repeats, remove lyric padding and realign chords, share Suno audio link).
   - Exact reply text to post to the reviewer on the UG Approval Queue page.
   - Whether `<Song>_Ultimate_Guitar.txt` and `<Song>_Guitar_Chords.md` will be re-synced to Google Drive (`sheet-music-2026`).
   - Any new pre-emptive rule/validator check worth adding to `md_to_ug.py` or `publish-to-ultimate-guitar/SKILL.md` if the reviewer surfaced a new pitfall.
3. **Clear confirmation prompt** (and remind the user to include `/browser` if browser control is not yet enabled in the session).

---

## Step 3: Execute Approved Fixes

Once the user approves the plan:

### 3A. Update Local Files & Validate (0 Warnings)
1. Apply approved edits to each `<Song>_Guitar_Chords.md`.
2. Regenerate both the permanent `<Song>_Ultimate_Guitar.txt` and temporary `_work/<slug>_ug.json` using the bundled converter:
   ```bash
   python3 .agents/skills/publish-to-ultimate-guitar/scripts/md_to_ug.py \
     "<Song>_Guitar_Chords.md" \
     --source "sources/<slug>.md" \
     --txt "<Song>_Ultimate_Guitar.txt" \
     --out "_work/<slug>_ug.json"
   ```
3. Verify **zero `WARNING:` lines** from `md_to_ug.py` before pushing to Ultimate Guitar.
4. For **ASCII Guitar Tab (`.txt`)** or **Guitar Pro 5 (`.gp5`)** feedback (e.g., Rule `4.8. Missing GP song parts` or `empty tab parts`), run:
   ```bash
   uv run --with pyguitarpro python3 \
     .agents/skills/publish-to-ultimate-guitar/scripts/validate_ug_tab_gp5.py \
     "<Song>_Guitar_Tab.txt" "<Song>.gp5" --ly "<Song>_Piano_Vocal.ly" --fix
   ```
   and verify **0 warnings** before uploading.

### 3B. Update Ultimate Guitar Queue & Reply (Silent Background Tab)
Use the user's external Chrome browser via `chrome-devtools` MCP (**never** the built-in/internal `browser` subagent) to process all approved queue items sequentially in a **single silent background tab** (`new_page` with `background: true`, **NEVER** `bringToFront: true`, close tab with `close_page` when done):

- **Tab Editing (live on the queue view page):**
  - On `contribution/queue/decision/view?id=...`, the tab body is already loaded in a live Draft.js editor (`div.public-DraftEditor-content[role="textbox"]` synced to hidden `textarea#js-tab-text`) with a **`Save`** button (`button.btn.btn-success[type="submit"]`).
  - Select all existing content before dispatching a synthetic `ClipboardEvent('paste', { clipboardData })` with the updated `tab_content` from `_work/<slug>_ug.json` so the content is **replaced** (never appended).
  - Verify the specific issue (e.g., `(stop)`, `(x2)`, large lyric spaces, empty tab blocks) is gone and the fix is present, then click **`Save`** and verify revision increment / Automagic status.
- **Guitar Pro 5 (`.gp5`) Replacement (live on the queue view page):**
  - On `contribution/queue/decision/view?id=...` for a Guitar Pro submission, locate the file upload button (`Choose Files`, `<input type="file" name="content" accept=".gp3, .gp4, .gp5, ...">`) via `take_snapshot`, call `upload_file` with the absolute workspace path to `<Song>.gp5`, and click **`Save`** (`button.btn.btn-success[type="submit"]`). Verify `** Tab has been corrected` / `Ver 2` appears before replying.
- **Posting Reply Comments:**
  - Under **Votes & comments**, click **`Reply`** on the reviewer's comment (or use `div.public-DraftEditor-content[role="combobox"]`) and click **`Post comment`**.
  - Include the public `suno_url` whenever helpful for reviewer verification.
  - Verify the posted comment appears on the page.
- **CAPTCHA / Login Gate:** If any CAPTCHA or auth wall appears, stop immediately and ask the user to complete it in Chrome.

### 3C. Sync to Google Drive & Clean Up
1. Update each modified `<Song>_Ultimate_Guitar.txt` and `<Song>_Guitar_Chords.md` in Google Drive (`sheet-music-2026/<Song>/`) using `gdrive mutate update <FILE_ID> <LOCAL_FILE>` (or `gdrive mutate upload <LOCAL_FILE> --parent <SONG_FOLDER_ID>` if new, then record `ug_drive_id` / `ug_drive_url` in `sources/<slug>.md`).
2. Remove temporary `_work/*_ug.json` files.

---

## Step 4: Report Results & Continuous Improvement

Present a concise completion table showing for each track:
- **UG Tab Edit Status** (Rev number & Automagic check)
- **Reviewer Reply Status**
- **Google Drive Sync Status**

If any reviewer comment revealed a **new** UG formatting or rubric rule not yet enforced automatically, highlight it and offer to add a pre-emptive check to `md_to_ug.py` and `publish-to-ultimate-guitar/SKILL.md`.
