---
name: suno-publish
description: >-
  Publish one or more unpublished Suno songs to Public visibility in a silent
  background Chrome tab (zero focus stealing), verify publication, and update
  the local sources/<slug>.md archive. Use when the user asks to publish a song
  on suno.com or make a private Suno track public before submitting to Ultimate Guitar.
---

# Publish Songs on Suno (Background-Only Fast Path)

Fast, silent workflow to flip one or more private Suno songs to **Public** without stealing Chrome/OS focus.

## Prerequisites

- **Browser access:** Always use the user's external Chrome browser via `chrome-devtools` MCP (`new_page` with `background: true`, never steal focus, `close_page` when done) where the user is logged into `suno.com`. **Never** use the built-in/internal `browser` subagent.
- **Song URL(s):** Read `suno_url` (`https://suno.com/song/<clip-id>`) directly from `./sources/<slug>.md` (no Library search needed if already archived!).

---

## Background-Only Rules (NEVER Steal Focus)

- Always open a **single new background tab** via `new_page` with **`background: true`**.
- **NEVER** call `select_page(..., bringToFront: true)` or `press_key`.
- Reuse that **same single background tab** when publishing multiple songs sequentially (`navigate_page` to the next song URL).
- Immediately call **`close_page`** on the background tab as soon as the last song is confirmed published.

---

## Step-by-Step UI Path (Per Song URL)

For each `https://suno.com/song/<clip-id>`:

1. Navigate the background tab to `https://suno.com/song/<clip-id>`.
2. Click the banner **`button "More options for <Song Title>"`** (`haspopup="menu"`). *(Use the top banner button — NOT the bottom `Playbar: More options...` button.)*
3. Click **`menuitem "Publish"`** in the dropdown menu. *(If the menu already shows `menuitem "Unpublish"`, the song is already Public — skip to step 5!)*
4. In the **`dialog "Publish Song"`** confirmation modal, click **`button "Publish"`** (`includeSnapshot: false`).
5. Wait ~1.5s and verify via a tiny 1-line `evaluate_script` that the dialog text contains **`"Published"`** (or `"Share"` button appears).

---

## Step 2: Update Local Source Archive

For each published song, update its `./sources/<slug>.md` YAML frontmatter from:
```yaml
published: false
```
to:
```yaml
published: true
```

Then report the confirmed public Suno URL(s) concisely to the user.
