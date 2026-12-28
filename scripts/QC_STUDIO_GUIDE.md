# Sheet Music MIDI QC Studio — Multi-Song & Cross-Agent Guide

The **MIDI QC Studio** (`scripts/qc_midi_player.py`) runs as **one shared local server** on `http://127.0.0.1:8765` backed by `_work/qc_registry.json`.

Multiple sessions — including other Gemini sessions, **ChatGPT**, Codex, or manual terminals — can load their songs into the same running QC Studio without port collisions. Each song gets its own direct URL:

```text
http://127.0.0.1:8765/song/<slug>
```
*(Query-param URLs like `http://127.0.0.1:8765/?song=<slug>` also work.)*

The user can keep separate browser tabs pinned to different songs or jump between all loaded songs using the **🎵 Songs** switcher bar at the top of the UI.

---

## 1. Before Loading a Song: Convert Suno MP3 Stems to Uncompressed WAV

> **Important:** Suno Auto Split `.mp3` stems **and full mix `.mp3` files** are VBR MP3s without Xing seek headers, which causes browser `<audio>` seeking to drift by 2–4+ measures. Always convert both the full mix (`mix.wav`) and extracted `.mp3` stems to uncompressed `.wav` before loading into QC Studio (`qc_midi_player.py` automatically prioritizes `.wav` over `.mp3`):

```sh
ffmpeg -y -i "stems/<slug>/extracted/0 Lead Vocals.mp3"    "stems/<slug>/extracted/Vocals.wav"
ffmpeg -y -i "stems/<slug>/extracted/1 Backing Vocals.mp3" "stems/<slug>/extracted/Backing Vocals.wav"
ffmpeg -y -i "stems/<slug>/extracted/2 Drums.mp3"          "stems/<slug>/extracted/Drums.wav"
ffmpeg -y -i "stems/<slug>/extracted/3 Bass.mp3"           "stems/<slug>/extracted/Bass.wav"
ffmpeg -y -i "stems/<slug>/extracted/4 Keyboard.mp3"       "stems/<slug>/extracted/Keyboard.wav"
ffmpeg -y -i "stems/<slug>/extracted/5 Strings.mp3"        "stems/<slug>/extracted/Strings.wav"
```

---

## 2. Ensure the Shared Server Is Running

Check if QC Studio is already running on port `8765`:

```sh
curl -s http://127.0.0.1:8765/api/songs
```

If nothing responds, start the shared server once in the background from `<repo-root>`:

```sh
uv run --with mido python3 scripts/qc_midi_player.py --serve --port 8765
```

---

## 3. Load / Register a Song (Pick Any Method)

### Option A — CLI Registration (Recommended for Shell / Terminal Agents)

Run from `<repo-root>`. This updates `_work/qc_registry.json`, exports `qc_with_click.midi`, prints the direct URL, and exits cleanly — **no server restart required**:

```sh
uv run --with mido python3 scripts/qc_midi_player.py --register \
  --slug <slug> \
  --title "<Song Title>" \
  --midi "<Song>_Piano_Vocal.midi" \
  --ly "<Song>_Piano_Vocal.ly" \
  --beat-grid "_work/<slug>/beat_grid.json" \
  --stems-dir "stems/<slug>/extracted" \
  --mix "<Song>.mp3" \
  --notes-out "_work/<slug>/user_qc_notes.json"
```

*Minimal form:* Only `--midi` is strictly required. If omitted, `--slug`, `--title`, `--ly`, `--beat-grid`, `--stems-dir`, `--mix`, and `--notes-out` are auto-discovered from standard workspace paths.

### Option B — HTTP API Registration (Ideal for External Agents like ChatGPT)

Send a `POST` request with absolute paths (or paths relative to the server's working directory):

```sh
curl -s -X POST http://127.0.0.1:8765/api/register \
  -H "Content-Type: application/json" \
  -d '{
    "slug": "<slug>",
    "title": "<Song Title>",
    "midi": "<repo-root>/<Song>_Piano_Vocal.midi",
    "ly": "<repo-root>/<Song>_Piano_Vocal.ly",
    "beat_grid": "<repo-root>/_work/<slug>/beat_grid.json",
    "stems_dir": "<repo-root>/stems/<slug>/extracted",
    "mix": "<repo-root>/<Song>.mp3",
    "notes_out": "<repo-root>/_work/<slug>/user_qc_notes.json"
  }'
```

Response:
```json
{
  "ok": true,
  "slug": "<slug>",
  "url": "http://127.0.0.1:8765/song/<slug>",
  "entry": { "..." }
}
```

### Option C — Direct Registry File Edit

Any agent with filesystem access can add/update an entry under `"songs": { "<slug>": { ... } }` in `<repo-root>/_work/qc_registry.json`. The server reads `_work/qc_registry.json` fresh on every request, so changes appear immediately.

---

## 4. Live Iteration Loop (Recompile → Reload → Read Flags)

1. **Give the user their song URL:** `http://127.0.0.1:8765/song/<slug>`
2. **Read user flags:** Every flag the user submits (measure flags, karaoke word flags, and `Open` / `Fixed ✓` / `Still Off ⚠` status updates) is saved immediately to:
   ```text
   _work/<slug>/user_qc_notes.json
   ```
   Filter for open items (`status != "fixed"`). Each flag includes `start_bar`, `end_bar`, `categories`, `word_refs` (exact word/bar/beat when clicked in the karaoke strip), `active_tracks`, and `note`.
3. **After recompiling `.ly` / `.midi`:** No need to re-register or restart the server! Every score fetch reads `.midi` and `.ly` fresh from disk. Tell the user to click **🔄 Reload Score** (top right) — it refreshes the MIDI, lyrics, and flags in place without losing their playhead, loop selection, speed, or mixer settings.

---

## 5. Useful Management Commands & Endpoints

| Action | CLI | HTTP API |
|---|---|---|
| List loaded songs | `uv run --with mido python3 scripts/qc_midi_player.py --list` | `GET /api/songs` |
| Load/update a song | `... --register --slug <slug> --midi <path>` | `POST /api/register` |
| Unregister a song *(keeps files & notes on disk)* | `... --unregister <slug>` | `DELETE /api/song/<slug>` |
| Fetch fresh score & notes JSON | — | `GET /api/song/<slug>/score` |
| Open song in browser | — | `GET /song/<slug>` |
