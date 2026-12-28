# Piano Roll QC

On the Mac, double-click **scripts/Open_Piano_Roll_QC.command** in Finder. It opens **Rah-rah-rah-Ramen** in the browser. Use the Recording menu to switch between songs already registered in MIDI QC Studio. The launcher opens the mixer edition on port 8768. Keep the Terminal window open while using the editor.

You can also run this from the sheet-music project root.

```sh
uv run --with mido python3 scripts/qc_piano_roll.py --port 8768
```

- [Piano Roll QC](http://127.0.0.1:8768/) has the editable timeline. [MIDI QC Studio](http://127.0.0.1:8765/) has the original review interface.
- The **Song map** jumps directly to a section or measure, with chord labels where the score supplies them. The **Review flags** lane above the measure ruler opens flags at their score positions. Close or delete a flag from the sidebar. The Closed and Deleted views let you reopen or restore it.
- **Focus** a track, then drag a note to move it in time or pitch. Drag its right edge to resize. Double-click a cell to add or remove a note. Use **Snap → Off** for tick-level edits. Press Space to play or pause. Pitch and time have separate zoom controls. Focused notes have a yellow outline and other tracks are dimmed. Use **Shortcuts** or press **?** for the editing cheat sheet.
- Every visible MIDI voice gets a color. When voices play the same pitch, their colors divide the overlapping part of the pitch row equally. Turn a track off to mute it and hide its notes and syllables.
- Select a syllable to move it to a neighboring note with the arrow buttons or arrow keys. **Whole word** moves linked syllables together. If a destination is occupied, the displaced syllable moves into the space just vacated. Shifts stay within the current bar by default. **Adjacent bar** permits a shift spanning two neighboring bars.
- Use the waveform checkboxes or **All**, **None**, **Vocals**, **Accomp.**, and **Rhythm** to choose visible waveforms. Use the buttons beneath the timeline to browse additional waveform lanes. Each checked audio stem plays alongside the checked MIDI tracks. Both sets of tracks have volume and left, center, or right pan controls. Mix uses the original recording with all MIDI tracks available. Add isolated stems manually if you want to hear them alongside the Mix. The beat grid keeps waveforms on the same timeline as the score. Playback uses simple synthesized MIDI sounds. **Speed** controls MIDI and audio together from 25% to 125%. **Reset view** restores the playhead, zoom, focus, speed, track visibility, and waveform defaults while keeping draft edits and flags.
- The lead vocal, backing vocals, piano, and guitar chord focus presets bring in their matching stems and set the selected parts to 90% and other parts to 50%. **No focus** restores 80% across the mixer. Click a note to inspect it, or an empty cell to seek. Enter a track focus to edit MIDI.
- The dynamics row shows written markings by measure. Selecting a note shows its attack velocity and any encoded pitch bend, volume, pan, and expression. **Flag performance** opens a review flag over the note or current measure.
- **⌘-drag** a passage or right-click a point to add a flag. **Request deeper AI review** marks it for a follow-up. Use **Copy AI review prompt** and paste it into ChatGPT when you want analysis to begin.
- **Save draft** stores note edits and syllable assignments in `_work/<slug>/piano_roll_draft.json`. **Export MIDI** downloads the current note edits. Syllable assignments stay in the draft. Neither operation rewrites the LilyPond source.
- Passage flags appear in the existing `_work/<slug>/user_qc_notes.json` review file. They carry the exact start and end tick, measure range, focus track, audible tracks, and the selected issue types. Reload the original studio's score to pick up flags from the piano roll.

The editor reads the shared `_work/qc_registry.json`. It uses Python with `mido`, LilyPond for engraved syllable mapping, and FFmpeg for waveforms and seekable audio. To install from the ZIP, extract its `scripts/` files into the existing sheet-music project.
