---
name: suno-to-youtube
description: Turn a Suno song or local song mix into a widescreen music video with original artwork that transforms and returns in a seamless 15-second loop, the exact title, and the <Your Artist Name> logo. Preview the full cut and publish it as Public in the user's local Chrome when approved.
---

# Turn a Suno song into a YouTube video

In sheet-music, open the [production inventory](../../Music_Production_Inventory.md) before starting. Update the same recording row after the full preview is rendered, when the exact cut is approved, and after upload or verification. Capture the MP4 path, draft or watch URL when available, visibility, and the next action. Before retrying an interrupted upload, check the tracker, song source and Studio together.

1. Identify the exact song and version. In sheet-music, check `sources/<slug>.md` for title, artist, Suno URL, and local audio files. Use the full mix. If the song is only on Suno, use its download option in the user's signed-in local browser.
2. Choose one visible transformation grounded in the song's lyrics and mood. Default to a recognizable subject emerging from the opening artwork and returning to it, with matching shapes or lines that carry through both moments. For *Folded Spacetime (Jazz)*, two amber ripples in a teal cosmic fold became the soft silhouettes of two lovers embracing. Keep the camera locked for a morph. A slow pan or zoom is available as a simpler treatment when requested or when only one usable keyframe is available.
3. Generate two matched full-bleed 16:9 keyframes with the image tool. Once the opening is ready, use it as a visual reference for the transformed keyframe. Preserve framing, palette, lighting, and nearby shapes. Leave the lower left and right quiet so the renderer can add the exact title and official logo once, in steady positions. Generate the art without text, logos, packaging, or watermarks. Keep lyrics off-screen unless requested. Use supplied art or motion when requested, and disclose a material fallback.
4. Build a loop that spends about six seconds forming the subject, holds long enough to read it, and unfolds to the opening pose by 15 seconds. For matched stills, use [the morph workflow](references/morph.md). For supplied animation, inspect its seam, as clip mode preserves the source cut.
5. Run the renderer with Python 3, Pillow, and recent FFmpeg with ffprobe, libx264, and the scale filter's `reset_sar` option. Use `--clip` for the silent morph loop and `--title` for stationary branding. Export a new version under `exports/youtube/` so prior previews remain available. Inspect the opening, midpoint, and seam. Verify the entire song is present, the MP4 is 1920×1080, and the title and logo are legible. Automatically reveal the rendered preview in Finder (`open -R "<absolute-path>"`) when presenting it for review (the inline player is limited to 20 MB), and wait for approval of that exact cut before uploading, unless the user explicitly authorizes publishing without a preview.

```sh
python3 <skill-dir>/scripts/render.py "Song.m4a" --clip "Motion Loop.mp4" --title "Song Title" --output "exports/youtube/song.mp4"
```

## Upload in the user's local browser

- Use the user's connected local Chrome profile and signed-in [YouTube Studio](https://studio.youtube.com/). Reuse its Studio tab and verify the intended channel before selecting a file. Use the artist name from the song record for credit.
- Check the song's project record and the Studio list for an upload or draft of the same version, especially after interruptions. Reuse a matching published link unless the user asks for another upload. Resume a matching draft.
- In Studio, choose **Create → Upload videos**.
  - **In Gemini / Antigravity sessions (`chrome-devtools` MCP):** Do **not** call `upload_file` on `exports/youtube/*.mp4` — it is blocked by the MCP workspace-root policy and wastes a round-trip. Instead, immediately open the **Upload videos** drag-and-drop dialog in YouTube Studio, run `open -R "<absolute-path-to-mp4>"` to highlight the exact file in Finder right away, and pause with a short handoff giving:
    1. The exact MP4 filename and clickable `file://` links to the file and `exports/youtube/` folder, and
    2. A clear prompt to drag the highlighted file from Finder into the open YouTube Studio upload tab and reply **"continue"** (or **"uploaded"**).
    As soon as the user confirms the file is dropped/uploading, take over automatically to fill in all remaining fields, verify checks, publish as Public, and capture the verified `youtu.be` watch link.
  - **In ChatGPT browser sessions:** Click **Select files** and use the browser's documented file chooser with the absolute path to the approved MP4. A site-access block and a file-selection error require separate fixes:
    - For blocked site access, have the user check **ChatGPT desktop → Settings → Computer Use → Google Chrome → Manage** and allow `studio.youtube.com`. If prompted, site-specific or one-time approval is sufficient. Respect any managed restriction.
    - If Chrome rejects the local file selection, have the user open `chrome://extensions`, choose **Details** on the ChatGPT extension, and enable **Allow access to file URLs**. The extension may reconnect under a new browser binding. Reacquire the same local Chrome profile and its Studio tab, then check for a draft before retrying. See the [Chrome extension upload instructions](https://learn.chatgpt.com/docs/chrome-extension#upload-files).
- Use `<Song Title> | <Artist>` and a brief track-specific description. Set **Music** as the category when available and select the audience designation appropriate for the content. In **Details → Show more → AI use**, disclose AI-generated music. Update any stale draft metadata before publishing.
- Use **Public** unless the user requests another visibility. Address blocking checks, select **Public**, then **Publish**. Verify the **Video published** confirmation or the published row with its visibility; the draft watch link alone is insufficient. Report any processing that still affects playback. Record the verified `youtube_url` and `youtube_visibility` in the existing song source YAML and return the watch link.
- After verifying a new or changed public watch link, follow the [<Your Artist Name> catalog workflow](../../AGENTS.md#brown-found-sound-catalog) and offer to sync that link with the site.

Official references: [upload flow](https://support.google.com/youtube/answer/57407), [visibility](https://support.google.com/youtube/answer/157177), [AI disclosure](https://support.google.com/youtube/answer/14328491).
