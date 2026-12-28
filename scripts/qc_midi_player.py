#!/usr/bin/env python3
"""
Interactive Multi-Track MIDI + Original Audio + Karaoke Lyric & Guitar Chord QC Studio.

Features:
  - Exports a click-track-augmented MIDI file (<out_dir>/qc_with_click.midi).
  - Piecewise beat_grid.json clock so MIDI playback stays 100% locked to uncompressed .wav stems.
  - Pitch-preserved speed control (50%-125%) with one-click 100% reset.
  - Per-track Stereo Panning (L - C - R) with one-click "MIDI Left / Audio Right" split-ear preset.
  - Acoustic Guitar Chords synth track (strummed) + live chord & Capo display.
  - Real-time Karaoke Lyric Highlighter synced to exact engraved syllable beats.
  - Click = Jump · Cmd+Click/Drag = Select & Auto-Repeat measures.
  - Quick feedback category chips (Off Beat, Off Pitch, Pitch & Timing, Words Off, Chord Wrong, Piano Off)
    + Review Action Log (Open -> Mark Fixed ✓ / Still Off ⚠ with timestamped history).
"""
import argparse
import datetime
import json
import mimetypes
import os
import re
import socket
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import mido

TOKEN_RE = re.compile(r'<[^>]+>[^\s]*|\S+')
WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_REGISTRY_PATH = os.path.join(WORKSPACE_ROOT, "_work", "qc_registry.json")
REGISTRY_LOCK = threading.Lock()


def slugify(text: str) -> str:
    s = re.sub(r'[^a-z0-9]+', '_', (text or '').lower()).strip('_')
    s = re.sub(r'_piano_vocal$', '', s)
    return s or 'untitled'


def _abs_or_none(p: str):
    if not p:
        return None
    return os.path.abspath(os.path.expanduser(p))


def load_registry(registry_path: str = DEFAULT_REGISTRY_PATH) -> dict:
    with REGISTRY_LOCK:
        if not os.path.exists(registry_path):
            return {"songs": {}}
        try:
            with open(registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or "songs" not in data:
                return {"songs": {}}
            return data
        except Exception:
            return {"songs": {}}


def save_registry(data: dict, registry_path: str = DEFAULT_REGISTRY_PATH):
    with REGISTRY_LOCK:
        os.makedirs(os.path.dirname(os.path.abspath(registry_path)), exist_ok=True)
        tmp = f"{registry_path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, registry_path)


def register_song_entry(
    midi: str,
    slug: str = None,
    title: str = None,
    beat_grid: str = None,
    ly: str = None,
    stems_dir: str = None,
    mix: str = None,
    notes_out: str = None,
    click_midi_out: str = None,
    registry_path: str = DEFAULT_REGISTRY_PATH,
) -> dict:
    midi_abs = _abs_or_none(midi)
    if not midi_abs:
        raise ValueError("midi path is required")

    stem_base = os.path.splitext(os.path.basename(midi_abs))[0]
    derived_title = title or re.sub(r'_Piano_Vocal$', '', stem_base).replace('_', ' ')
    derived_slug = slugify(slug or derived_title or stem_base)

    # Auto-discover standard companion files if not explicitly provided
    ly_abs = _abs_or_none(ly)
    if not ly_abs:
        cand_ly = os.path.splitext(midi_abs)[0] + ".ly"
        if os.path.exists(cand_ly):
            ly_abs = cand_ly

    work_dir = os.path.join(WORKSPACE_ROOT, "_work", derived_slug)
    bg_abs = _abs_or_none(beat_grid)
    if not bg_abs:
        for cand_bg in [
            os.path.join(work_dir, "beat_grid.json"),
            os.path.join(WORKSPACE_ROOT, "_work", f"{derived_slug}_beat_grid.json"),
        ]:
            if os.path.exists(cand_bg):
                bg_abs = cand_bg
                break

    stems_abs = _abs_or_none(stems_dir)
    if not stems_abs:
        for cand_st in [
            os.path.join(WORKSPACE_ROOT, "stems", derived_slug, "extracted"),
            os.path.join(WORKSPACE_ROOT, "stems", derived_slug),
        ]:
            if os.path.isdir(cand_st):
                stems_abs = cand_st
                break

    mix_abs = _abs_or_none(mix)
    if not mix_abs:
        for ext in (".wav", ".mp3", ".m4a"):
            for cand_name in (derived_title + ext, f"{derived_slug}{ext}"):
                cand_mix = os.path.join(WORKSPACE_ROOT, cand_name)
                if os.path.exists(cand_mix):
                    mix_abs = cand_mix
                    break
            if mix_abs:
                break

    notes_abs = _abs_or_none(notes_out) or os.path.join(work_dir, "user_qc_notes.json")
    click_abs = _abs_or_none(click_midi_out) or os.path.join(os.path.dirname(notes_abs), "qc_with_click.midi")

    reg = load_registry(registry_path)
    entry = {
        "slug": derived_slug,
        "title": derived_title,
        "midi": midi_abs,
        "ly": ly_abs,
        "beat_grid": bg_abs,
        "stems_dir": stems_abs,
        "mix": mix_abs,
        "notes_out": notes_abs,
        "click_midi_out": click_abs,
        "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    reg["songs"][derived_slug] = entry
    save_registry(reg, registry_path)
    return entry


def unregister_song_entry(slug: str, registry_path: str = DEFAULT_REGISTRY_PATH) -> bool:
    reg = load_registry(registry_path)
    if slug in reg["songs"]:
        del reg["songs"][slug]
        save_registry(reg, registry_path)
        return True
    return False


def discover_audio_for_song(entry: dict):
    """Build (audio_map, audio_files) for a registered song, prioritizing uncompressed .wav stems."""
    slug = entry["slug"]
    q_slug = urllib.parse.quote(slug, safe="")
    audio_map = {}
    audio_files = []

    mix_path = entry.get("mix")
    if mix_path and os.path.exists(mix_path):
        audio_map["mix"] = os.path.abspath(mix_path)
        audio_files.append({
            "id": "audio_mix",
            "label": "Original Mix (Audio)",
            "url": f"/api/song/{q_slug}/audio/mix",
        })

    stems_dir = entry.get("stems_dir")
    if stems_dir and os.path.isdir(stems_dir):
        candidates = [
            ("vocals", "audio_vocals", "Original Vocals (Stem)", ["Vocals.wav", "Lead Vocals.wav", "0 Lead Vocals.wav", "0 Lead Vocals.mp3"]),
            ("piano", "audio_piano", "Original Piano (Stem)", ["Keyboard.wav", "Piano.wav", "4 Keyboard.wav", "4 Keyboard.mp3"]),
            ("bass", "audio_bass", "Original Bass (Stem)", ["Bass.wav", "3 Bass.wav", "3 Bass.mp3"]),
            ("backing", "audio_backing", "Original Backing (Stem)", ["Backing Vocals.wav", "1 Backing Vocals.wav", "1 Backing Vocals.mp3"]),
            ("guitar", "audio_guitar", "Original Guitar (Stem)", ["Guitar.wav", "Acoustic Guitar.wav", "Electric Guitar.wav"]),
            ("strings", "audio_strings", "Original Strings (Stem)", ["Strings.wav", "5 Strings.wav", "5 Strings.mp3"]),
            ("drums", "audio_drums", "Original Drums (Stem)", ["Drums.wav", "2 Drums.wav", "2 Drums.mp3"]),
        ]
        for key, aid, label, names in candidates:
            for nm in names:
                p = os.path.join(stems_dir, nm)
                if os.path.exists(p):
                    audio_map[key] = os.path.abspath(p)
                    audio_files.append({
                        "id": aid,
                        "label": label,
                        "url": f"/api/song/{q_slug}/audio/{key}",
                    })
                    break

    return audio_map, audio_files


def load_song_notes(entry: dict) -> list:
    notes_path = entry.get("notes_out")
    if not notes_path or not os.path.exists(notes_path):
        return []
    try:
        with open(notes_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def is_server_running(port: int) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/songs", method="GET")
        with urllib.request.urlopen(req, timeout=0.8) as resp:
            return resp.status == 200
    except Exception:
        return False


def parse_ly_metadata(ly_path: str):
    """Extract section rehearsal marks, chord names per bar, and vocal syllable tokens from .ly."""
    sections = {}
    chords_by_bar = {}
    lyric_syllables = []
    vocal_note_starts = []  # list of (is_syllable_start) aligned to MIDI vocal notes

    if not ly_path or not os.path.exists(ly_path):
        return sections, chords_by_bar, lyric_syllables, vocal_note_starts

    with open(ly_path) as f:
        text = f.read()

    # 1. Section marks
    pending_sec = None
    for line in text.splitlines():
        m_sec = re.search(r'\\mark\s+\\markup\s*\{[^}]*"([^"]+)"', line)
        if m_sec:
            pending_sec = m_sec.group(1)
        m_bar = re.search(r'%\s*Bar\s+(\d+)', line)
        if m_bar and pending_sec:
            sections[int(m_bar.group(1))] = pending_sec
            pending_sec = None

    # 2. ChordNames per bar
    m_ch = re.search(r'chordNames\s*=\s*\\chordmode\s*\{(.*?)\n\}', text, re.S)
    if m_ch:
        for line in m_ch.group(1).splitlines():
            m_b = re.search(r'%\s*Bar\s+(\d+)', line)
            if m_b:
                bar_num = int(m_b.group(1))
                code = line.split('|')[0].strip()
                # Format LilyPond chord tokens into readable names
                pretty = []
                for tok in code.split():
                    if tok.startswith('\\'):
                        continue
                    pretty.append(_fmt_ly_chord(tok))
                chords_by_bar[bar_num] = "  ".join(p for p in pretty if p)

    # 3. Extract vocalLyrics syllable sequence (keeping hyphen join info)
    m_lyr = re.search(r'vocalLyrics\s*=\s*\\lyricmode\s*\{(.*?)\n\}', text, re.S)
    if m_lyr:
        raw_lines = []
        for line in m_lyr.group(1).splitlines():
            line = re.sub(r'%.*', '', line).strip()
            if line:
                raw_lines.append(line)
        toks = " ".join(raw_lines).split()
        i = 0
        while i < len(toks):
            t = toks[i]
            if t in ('--', '__', '|'):
                i += 1
                continue
            join_next = (i + 1 < len(toks) and toks[i + 1] == '--')
            lyric_syllables.append({"text": t, "join_next": join_next})
            i += 1

    # 4. Walk vocalMelody to map each non-tied note to whether it starts a new syllable
    m_vm = re.search(r'vocalMelody\s*=\s*\{(.*?)\n\}', text, re.S)
    if m_vm:
        tied = False
        in_slur = False
        for line in m_vm.group(1).splitlines():
            code = re.sub(r'%.*', '', line)
            code = re.sub(r'\\markup\s*\{[^}]*\}', '', code)
            code = re.sub(r'"[^"]*"', '', code)
            for tok in TOKEN_RE.findall(code):
                if tok in ('|', '{', '}', '<<', '>>') or tok.startswith('\\'):
                    continue
                is_note = bool(re.match(r'^(?:<[^>]+>|[a-g][eis]*[,\']*)\d', tok))
                is_rest = bool(re.match(r'^[rRs]\d', tok))
                if is_note:
                    if not tied:
                        # MIDI merges tied notes into a single note_on, so only record non-tied notes!
                        vocal_note_starts.append(not in_slur)
                    tied = '~' in tok
                    if '(' in tok and ')' not in tok:
                        in_slur = True
                    elif ')' in tok and '(' not in tok:
                        in_slur = False
                elif is_rest:
                    tied = False

    return sections, chords_by_bar, lyric_syllables, vocal_note_starts


def _fmt_ly_chord(tok: str) -> str:
    m = re.match(r'^([a-g](?:es|is)?)\d+\.*(?::([^\s/]+))?(?:/([a-g](?:es|is)?))?$', tok)
    if not m:
        return ""
    root_map = {
        'c': 'C', 'cis': 'C#', 'des': 'Db', 'd': 'D', 'dis': 'D#', 'ees': 'Eb',
        'e': 'E', 'f': 'F', 'fis': 'F#', 'ges': 'Gb', 'g': 'G', 'gis': 'G#',
        'aes': 'Ab', 'a': 'A', 'ais': 'A#', 'bes': 'Bb', 'b': 'B',
    }
    root = root_map.get(m.group(1), m.group(1).upper())
    qual = m.group(2) or ""
    bass = root_map.get(m.group(3), "") if m.group(3) else ""
    q_map = {'5.9': 'add9', 'm7': 'm7', 'm': 'm', 'maj7': 'maj7', '7sus4': '7sus4', '7': '7'}
    q_str = q_map.get(qual, qual)
    return f"{root}{q_str}" + (f"/{bass}" if bass else "")


def parse_midi_and_add_click(midi_path: str, click_out_path: str, beat_grid_path: str = None, ly_path: str = None):
    mid = mido.MidiFile(midi_path)
    tpb = mid.ticks_per_beat

    tempo_us = 857143
    for tr in mid.tracks:
        for msg in tr:
            if msg.type == "set_tempo":
                tempo_us = msg.tempo
                break
    bpm = round(60_000_000 / tempo_us, 2)

    def extract_notes(track):
        t = 0
        active = {}
        notes = []
        for msg in track:
            t += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                active[msg.note] = (t / tpb, msg.velocity)
            elif msg.type == "note_off" or (msg.type == "note_on" and msg.velocity == 0):
                if msg.note in active:
                    s, vel = active.pop(msg.note)
                    notes.append({"start": round(s, 4), "end": round(t / tpb, 4), "midi": msg.note, "vel": vel})
        notes.sort(key=lambda x: (x["start"], x["midi"]))
        return notes

    raw_tracks = []
    max_beat = 0.0
    for idx, tr in enumerate(mid.tracks):
        notes = extract_notes(tr)
        if notes:
            max_beat = max(max_beat, max(n["end"] for n in notes))
        raw_tracks.append({"idx": idx, "name": tr.name or f"Track {idx}", "notes": notes})

    total_bars = max(1, int(round(max_beat / 4.0)))

    named_tracks = []
    lead_vocal_notes = []
    for rt in raw_tracks:
        if not rt["notes"]:
            continue
        lname = rt["name"].lower()
        if "vocal" in lname and "backing" not in lname:
            tid, label, kind = "lead_vocal", "Lead Vocal (MIDI)", "vocal"
            lead_vocal_notes = rt["notes"]
        elif "backing" in lname:
            tid, label, kind = "backing_vocal", "Backing Vocals (MIDI)", "choir"
        elif "right" in lname:
            tid, label, kind = "piano_rh", "Piano RH (MIDI)", "piano"
        elif "left" in lname:
            tid, label, kind = "piano_lh", "Piano LH (MIDI)", "piano_bass"
        elif rt["idx"] == 1:
            tid, label, kind = "guitar_chords", "Guitar Chords (MIDI)", "guitar"
            # Expand static whole-note ChordNames into musical ballad strums aligned to chord changes:
            # - Keep exact chord start/end beats (including mid-bar beat-3 changes like Dm7 -> Gm7)
            # - For full-bar (4-beat) chords, add a gentle ballad comping re-strum on Beat 3 & soft brush on Beat 4.5
            # - For 2-beat chords, add a soft brush on beat +1.5
            by_start = {}
            for n in rt["notes"]:
                by_start.setdefault(round(n["start"], 3), []).append(n)
            guitar_notes = []
            for st_b in sorted(by_start):
                chord = sorted(by_start[st_b], key=lambda x: x["midi"])
                dur = chord[0]["end"] - chord[0]["start"]
                # Transpose ChordNames down 1 octave if above C4 so it sits in warm acoustic guitar range (E2-E4)
                voiced = []
                for cn in chord:
                    m = cn["midi"]
                    while m > 67:
                        m -= 12
                    voiced.append(m)
                voiced = sorted(set(voiced))
                # Primary down-strum on exact chord onset
                for m in voiced:
                    guitar_notes.append({"start": st_b, "end": round(st_b + min(dur, 2.0), 4), "midi": m, "vel": 82})
                # Gentle ballad comping re-strums inside long chords (never crossing next chord!)
                if dur >= 3.9:
                    # Soft arpeggio/strum on beat +2.0 (Beat 3) and light brush on beat +3.5 (Beat 4.5)
                    for m in voiced:
                        guitar_notes.append({"start": round(st_b + 2.0, 4), "end": round(st_b + 3.5, 4), "midi": m, "vel": 64})
                    for m in voiced[1:] or voiced:
                        guitar_notes.append({"start": round(st_b + 3.5, 4), "end": round(st_b + 3.95, 4), "midi": m, "vel": 48})
                elif dur >= 1.9:
                    for m in voiced[1:] or voiced:
                        guitar_notes.append({"start": round(st_b + 1.5, 4), "end": round(st_b + 1.95, 4), "midi": m, "vel": 50})
            rt["notes"] = guitar_notes
        else:
            tid, label, kind = f"track_{rt['idx']}", f"{rt['name']} (MIDI)", "piano"
        named_tracks.append({
            "id": tid,
            "label": label,
            "kind": kind,
            "default_muted": (tid == "guitar_chords"),
            "notes": rt["notes"],
        })

    click_notes = []
    for b in range(total_bars * 4):
        is_downbeat = (b % 4 == 0)
        click_notes.append({
            "start": float(b),
            "end": float(b) + 0.12,
            "midi": 76 if is_downbeat else 77,
            "vel": 110 if is_downbeat else 75,
        })

    if click_out_path:
        os.makedirs(os.path.dirname(os.path.abspath(click_out_path)), exist_ok=True)
        out_mid = mido.MidiFile(ticks_per_beat=tpb)
        for tr in mid.tracks:
            out_mid.tracks.append(tr.copy())
        click_tr = mido.MidiTrack()
        click_tr.append(mido.MetaMessage("track_name", name="Click Track", time=0))
        prev_tick = 0
        for cn in click_notes:
            on_tick = int(round(cn["start"] * tpb))
            off_tick = int(round(cn["end"] * tpb))
            click_tr.append(mido.Message("note_on", channel=9, note=cn["midi"], velocity=cn["vel"], time=max(0, on_tick - prev_tick)))
            click_tr.append(mido.Message("note_off", channel=9, note=cn["midi"], velocity=0, time=max(1, off_tick - on_tick)))
            prev_tick = off_tick
        out_mid.tracks.append(click_tr)
        out_mid.save(click_out_path)

    named_tracks.insert(0, {
        "id": "click",
        "label": "Click Track (Tempo)",
        "kind": "click",
        "default_muted": False,
        "notes": click_notes,
    })

    beat_times = None
    if beat_grid_path and os.path.exists(beat_grid_path):
        with open(beat_grid_path) as f:
            beat_times = json.load(f).get("beat_times_seconds")

    # Build Karaoke Lyric Events synced 1-to-1 with Lead Vocal MIDI notes
    sections, chords_by_bar, lyric_syllables, vocal_note_starts = parse_ly_metadata(ly_path)
    karaoke = []
    if lead_vocal_notes and lyric_syllables:
        syl_idx = 0
        for n_idx, note in enumerate(lead_vocal_notes):
            starts_syl = vocal_note_starts[n_idx] if n_idx < len(vocal_note_starts) else True
            if starts_syl and syl_idx < len(lyric_syllables):
                s = lyric_syllables[syl_idx]
                karaoke.append({
                    "text": s["text"],
                    "join_next": s["join_next"],
                    "start": note["start"],
                    "end": note["end"],
                    "bar": int(note["start"] // 4) + 1,
                })
                syl_idx += 1
            elif karaoke:
                # Melisma continuation extends the active syllable highlight!
                karaoke[-1]["end"] = max(karaoke[-1]["end"], note["end"])

    return {
        "bpm": bpm,
        "total_bars": total_bars,
        "total_beats": total_bars * 4,
        "beat_times": beat_times,
        "sections": sections,
        "chords_by_bar": chords_by_bar,
        "karaoke": karaoke,
        "tracks": named_tracks,
        "click_midi_path": click_out_path,
    }


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Sheet Music MIDI QC Studio</title>
<style>
  :root {
    --bg: #0f131a; --panel: #171d27; --card: #1f2735; --border: #2c3648;
    --text: #e8edf5; --muted: #94a3b8; --accent: #3b82f6; --accent2: #f59e0b;
    --danger: #ef4444; --green: #10b981;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", sans-serif; background: var(--bg); color: var(--text); }
  header { display: flex; justify-content: space-between; align-items: center; padding: 11px 20px; background: var(--panel); border-bottom: 1px solid var(--border); gap: 12px; flex-wrap: wrap; }
  header h1 { margin: 0; font-size: 17px; font-weight: 600; }
  header .meta { font-size: 12px; color: var(--muted); }
  .wrap { max-width: 1320px; margin: 0 auto; padding: 14px 18px 60px; display: grid; gap: 12px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 13px 16px; }
  .transport { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  button { background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 6px 11px; font-size: 12.5px; font-weight: 500; cursor: pointer; transition: 0.12s; }
  button:hover { border-color: var(--accent); background: #263144; }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }
  button.primary:hover { background: #2563eb; }
  button.warn { background: rgba(245,158,11,0.18); border-color: var(--accent2); color: #fbbf24; font-weight: 600; }
  button.warn:hover { background: rgba(245,158,11,0.28); }
  button.ok { background: rgba(16,185,129,0.16); border-color: var(--green); color: #34d399; font-weight: 600; }
  button.ok:hover { background: rgba(16,185,129,0.28); }
  button.danger { background: rgba(239,68,68,0.14); border-color: var(--danger); color: #fca5a5; }
  button.active-solo { background: #eab308; color: #111; border-color: #eab308; font-weight: 700; }
  button.active-mute { background: #ef4444; color: #fff; border-color: #ef4444; font-weight: 700; }
  button.chip { padding: 4px 9px; font-size: 11.5px; border-radius: 99px; }
  button.chip.active { background: var(--accent2); border-color: var(--accent2); color: #111; font-weight: 700; }
  button.tab { padding: 4px 9px; font-size: 11.5px; border-radius: 6px; }
  button.tab.active { background: var(--accent); border-color: var(--accent); color: #fff; }
  button.sm { padding: 4px 8px; font-size: 11.5px; }
  .readout { margin-left: auto; display: flex; align-items: center; gap: 10px; font-variant-numeric: tabular-nums; }
  .bar-badge { font-size: 20px; font-weight: 700; color: #60a5fa; min-width: 104px; text-align: right; }
  .sec-badge { font-size: 12px; padding: 3px 10px; border-radius: 99px; background: var(--card); border: 1px solid var(--border); color: var(--accent2); }
  .chord-badge { font-size: 13px; font-weight: 700; padding: 3px 10px; border-radius: 99px; background: rgba(16,185,129,0.16); border: 1px solid var(--green); color: #34d399; min-width: 64px; text-align: center; }

  /* Karaoke Lyric Strip */
  .karaoke-box {
    background: #111722; border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 16px; display: flex; flex-direction: column; gap: 8px;
  }
  .karaoke-head { display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: var(--muted); }
  .karaoke-line { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: flex-end; min-height: 46px; }
  .k-bar-grp { display: inline-flex; flex-direction: column; gap: 2px; padding: 4px 8px; border-radius: 7px; background: rgba(31,39,53,0.55); border: 1px solid transparent; }
  .k-bar-grp.k-cur-bar { border-color: rgba(59,130,246,0.65); background: rgba(59,130,246,0.10); }
  .k-chord { font-size: 11px; font-weight: 700; color: #34d399; min-height: 14px; }
  .k-words { font-size: 16px; line-height: 1.35; letter-spacing: 0.1px; }
  .k-syl { color: #cbd5e1; padding: 1px 3px; border-radius: 4px; transition: background 0.06s, color 0.06s; cursor: pointer; display: inline-block; }
  .k-syl:hover { background: rgba(59,130,246,0.32); color: #fff; }
  .k-syl.past { color: #64748b; }
  .k-syl.now { background: #f59e0b; color: #0f131a; font-weight: 800; box-shadow: 0 0 10px rgba(245,158,11,0.5); }
  .k-syl.word-selected { outline: 2px solid #38bdf8; background: rgba(56,189,248,0.22); color: #fff; }
  .k-syl.word-flagged { text-decoration: underline wavy #ef4444; text-underline-offset: 3px; }
  .word-pop {
    position: fixed; z-index: 999; background: #1e293b; border: 1px solid #475569; border-radius: 10px;
    padding: 10px 12px; box-shadow: 0 10px 28px rgba(0,0,0,0.6); display: none; flex-direction: column; gap: 8px; width: 310px;
  }
  .word-pop-title { font-size: 12px; color: #fbbf24; font-weight: 700; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .word-pop-btns { display: flex; flex-wrap: wrap; gap: 5px; }

  .sub-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--border); font-size: 12px; color: var(--muted); }
  .sel-pill { padding: 3px 10px; border-radius: 99px; font-weight: 600; font-size: 12px; background: rgba(16,185,129,0.15); border: 1px solid var(--green); color: #34d399; }
  .sel-pill.empty { background: var(--card); border-color: var(--border); color: var(--muted); font-weight: 400; }
  input[type=text] { background: #141a23; color: var(--text); border: 1px solid var(--border); border-radius: 7px; padding: 7px 10px; font-size: 12.5px; width: 100%; }
  input[type=range] { accent-color: var(--accent); cursor: pointer; }

  /* Measure Map */
  .timeline { display: grid; grid-template-columns: repeat(auto-fill, minmax(52px, 1fr)); gap: 5px; margin-top: 10px; user-select: none; }
  .bar-cell { position: relative; background: var(--card); border: 2px solid var(--border); border-radius: 7px; padding: 5px 3px 6px; text-align: center; cursor: pointer; transition: background 0.08s, border-color 0.08s; }
  .bar-cell:hover { border-color: #64748b; }
  .bar-cell.selected { background: rgba(16,185,129,0.20); border-color: var(--green); color: #ecfdf5; }
  .bar-cell.current { background: var(--accent); border-color: #93c5fd; color: #fff; box-shadow: 0 0 0 2px rgba(59,130,246,0.45); }
  .bar-cell.selected.current { background: var(--accent); border-color: var(--green); box-shadow: 0 0 0 2px rgba(16,185,129,0.65); }
  .bar-cell.flagged::after { content: ""; position: absolute; left: 6px; right: 6px; bottom: 2px; height: 3px; border-radius: 2px; background: var(--accent2); }
  .bar-cell.flagged-fixed::after { content: ""; position: absolute; left: 6px; right: 6px; bottom: 2px; height: 3px; border-radius: 2px; background: var(--green); }
  .bar-cell .sec-tag { display: block; font-size: 9px; color: var(--accent2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; height: 11px; }
  .bar-cell.current .sec-tag { color: #fef08a; }
  .bar-num { font-size: 13.5px; font-weight: 700; line-height: 1.3; }

  .grid-2 { display: grid; grid-template-columns: 1.25fr 1fr; gap: 14px; }
  @media (max-width: 980px) { .grid-2 { grid-template-columns: 1fr; } }
  .preset-row { display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 9px; }
  .track-row { display: grid; grid-template-columns: 168px 30px 30px 1fr 36px 96px 26px; align-items: center; gap: 6px; padding: 6px 9px; background: var(--card); border: 1px solid var(--border); border-radius: 8px; margin-bottom: 6px; }
  .track-name { font-size: 12.5px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .track-name small { color: var(--muted); font-weight: 400; font-size: 10.5px; }
  .track-row button { padding: 4px 0; text-align: center; font-size: 11.5px; }
  .vol-pct, .pan-lbl { font-size: 10.5px; color: var(--muted); text-align: right; font-variant-numeric: tabular-nums; }
  .pan-slider { width: 100%; accent-color: #a78bfa; }

  .flag-box { background: var(--card); border: 1px solid var(--border); border-radius: 9px; padding: 11px 12px; display: grid; gap: 8px; margin-bottom: 10px; }
  .flag-meta { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; font-size: 12px; }
  .track-chip { font-size: 10.5px; color: #93c5fd; background: rgba(59,130,246,0.16); padding: 2px 6px; border-radius: 5px; }
  .cat-chip { font-size: 10.5px; color: #fcd34d; background: rgba(245,158,11,0.18); padding: 2px 6px; border-radius: 5px; font-weight: 600; }
  .notes-list { display: grid; gap: 8px; max-height: 360px; overflow-y: auto; }
  .note-item { background: var(--card); border: 1px solid var(--border); border-left: 3px solid var(--accent2); border-radius: 8px; padding: 9px 11px; display: grid; gap: 6px; }
  .note-item.status-fixed { border-left-color: var(--green); opacity: 0.78; }
  .note-item.status-still_off { border-left-color: var(--danger); }
  .note-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; }
  .note-bars { font-weight: 700; color: #fbbf24; font-size: 13px; cursor: pointer; }
  .note-bars:hover { text-decoration: underline; }
  .badge { font-size: 10px; font-weight: 700; padding: 2px 6px; border-radius: 99px; text-transform: uppercase; }
  .badge-open { background: rgba(245,158,11,0.2); color: #fbbf24; }
  .badge-fixed { background: rgba(16,185,129,0.2); color: #34d399; }
  .badge-still_off { background: rgba(239,68,68,0.2); color: #fca5a5; }
  .note-txt { font-size: 12.5px; color: var(--text); }
  .note-log { font-size: 10.5px; color: var(--muted); border-top: 1px dashed var(--border); padding-top: 4px; }
  .status { font-size: 12px; color: var(--green); min-height: 16px; }
  .hint { font-size: 11.5px; color: var(--muted); margin-top: 5px; line-height: 1.4; }
  .song-nav { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 8px 20px; background: #121720; border-bottom: 1px solid var(--border); font-size: 12px; }
  .song-nav select { background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 7px; padding: 5px 10px; font-size: 12.5px; font-weight: 600; cursor: pointer; min-width: 220px; }
  .song-pills { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  .song-pill { padding: 4px 10px; border-radius: 99px; font-size: 11.5px; background: var(--card); border: 1px solid var(--border); color: var(--muted); cursor: pointer; display: inline-flex; align-items: center; gap: 5px; text-decoration: none; }
  .song-pill:hover { border-color: var(--accent); color: var(--text); }
  .song-pill.active { background: rgba(59,130,246,0.22); border-color: var(--accent); color: #fff; font-weight: 600; }
  .song-pill .pill-cnt { font-size: 10px; padding: 1px 5px; border-radius: 99px; background: rgba(245,158,11,0.25); color: #fbbf24; font-weight: 700; }
  .song-pill .pill-cnt.zero { background: rgba(16,185,129,0.2); color: #34d399; }
</style>
</head>
<body>
<header>
  <div>
    <h1 id="songTitle">Sheet Music MIDI QC Studio</h1>
    <div class="meta" id="songMeta">Loading score...</div>
  </div>
  <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
    <span class="meta"><b>Space</b> Play · <b>⇧+←/→</b> Resize Loop · <b>⌘+←/→</b> Shift Loop · <b>Esc</b> Clear</span>
    <button class="sm" onclick="reloadCurrentScore()" title="Reload MIDI, lyrics, and flags from disk without losing your place">🔄 Reload Score</button>
    <button class="sm" onclick="copySongUrl()" title="Copy direct URL for this song">🔗 Copy Link</button>
    <button class="sm" onclick="resetAllControls()" title="Reset speed, pan, selection, solos, mutes, and volumes (keeps saved flags)">↺ Reset All</button>
  </div>
</header>
<nav class="song-nav" id="songNav">
  <span style="color:var(--muted); font-weight:600;">🎵 Songs:</span>
  <select id="songSelect" onchange="onSongSelectChange(this.value)" title="Switch loaded song"></select>
  <div class="song-pills" id="songPills"></div>
  <button class="sm" style="margin-left:auto;" onclick="refreshSongsList()" title="Refresh loaded songs list">↻ Refresh List</button>
</nav>

<div class="wrap">
  <!-- Karaoke Lyric & Chord Checker -->
  <div class="karaoke-box" id="karaokePanel">
    <div class="karaoke-head">
      <span>🎤 <b>Karaoke Lyric &amp; Chord Checker</b> — <b>click</b> (or <b>⌘+click</b> multiple) words to flag timing, rhythm, pitch, or lyrics</span>
      <label style="cursor:pointer; display:flex; align-items:center; gap:5px;">
        <input type="checkbox" id="chkKaraokeTrack" checked onchange="updateFlagTargetUI()" /> Include Lyrics in active QC context
      </label>
    </div>
    <div class="karaoke-line" id="karaokeLine"></div>
  </div>
  <div class="word-pop" id="wordPopover">
    <div class="word-pop-title">
      <span id="wpLabel">Word</span>
      <button class="sm" style="padding:1px 6px;" onclick="closeWordPopover()">✕</button>
    </div>
    <div class="word-pop-btns" id="wpChips">
      <button class="chip" onclick="toggleWordIssue('Too Early')">⏪ Too Early</button>
      <button class="chip" onclick="toggleWordIssue('Too Late')">⏩ Too Late</button>
      <button class="chip" onclick="toggleWordIssue('Rhythm Off')">🥁 Rhythm Off</button>
      <button class="chip" onclick="toggleWordIssue('Pitch Off')">🎵 Pitch Off</button>
      <button class="chip" onclick="toggleWordIssue('Wrong Word')">📝 Wrong Word</button>
    </div>
    <input type="text" id="wpNote" placeholder="Optional note (⌘+click more words to group)..." onkeydown="if(event.key==='Enter') submitWordFlag();" />
    <div style="display:flex; justify-content:space-between; align-items:center;">
      <span style="font-size:10.5px; color:var(--muted);">Select all that apply</span>
      <button class="warn sm" onclick="submitWordFlag()">Submit Flag</button>
    </div>
  </div>

  <!-- Transport & Measure Map -->
  <div class="card">
    <div class="transport">
      <button class="primary" id="btnPlay" onclick="togglePlay()">▶ Play</button>
      <button onclick="jumpBars(-4)">« -4</button>
      <button onclick="jumpBars(-1)">‹ -1</button>
      <button onclick="jumpBars(1)">+1 ›</button>
      <button onclick="jumpBars(4)">+4 »</button>
      <button onclick="jumpToBar(1)">⏮ Bar 1</button>
      <div class="readout">
        <span class="chord-badge" id="curChord">—</span>
        <span class="sec-badge" id="curSection">Intro</span>
        <span class="bar-badge" id="curBarBeat">Bar 1.1</span>
      </div>
    </div>

    <div class="sub-bar">
      <span class="sel-pill empty" id="selStatus">No selection (playing full song)</span>
      <button class="sm" id="btnClearSel" onclick="clearSelection()" style="display:none;">Clear Selection</button>
      <span style="margin-left:auto; display:flex; align-items:center; gap:7px;">
        Speed (pitch-preserved):
        <input type="range" id="speedSlider" min="50" max="125" step="5" value="100" oninput="onSpeedChange()" />
        <b id="speedVal" style="color:var(--text); min-width:38px;">100%</b>
        <button class="sm" onclick="resetSpeed()" title="Reset speed to 100%">100%</button>
      </span>
    </div>

    <div class="timeline" id="timeline"></div>
    <div class="hint">
      <b>Click</b> measure to jump · <b>⌘+Click / ⌘+Drag</b> to select &amp; auto-repeat · <b>⌘+Click</b> again (or <b>Esc</b>) to deselect.
      <span style="color:#34d399;">■ Selected</span> · <span style="color:#60a5fa;">■ Playhead</span> · <span style="color:#fbbf24;">▬ Open Flag</span> · <span style="color:#10b981;">▬ Fixed</span>
    </div>
  </div>

  <!-- Mixer (with Pan + Guitar Chords) + Flagging & Review Log -->
  <div class="grid-2">
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:7px;">
        <b>Track Isolation &amp; Stereo Pan Mixer (Vol + L/R Pan)</b>
      </div>
      <div class="preset-row">
        <button class="sm" onclick="presetMuteAll()">Mute All</button>
        <button class="sm" onclick="presetUnmuteAll()">Unmute All</button>
        <button class="sm" onclick="presetAllAudio()">All Audio</button>
        <button class="sm" onclick="presetMidiOnly()">MIDI + Click</button>
        <button class="sm" onclick="presetCompareVocal()">Vocal MIDI vs Audio</button>
        <button class="sm" onclick="presetComparePiano()">Piano MIDI vs Audio</button>
        <button class="sm" onclick="presetCompareGuitar()">🎸 Guitar Chords vs Audio</button>
        <button class="sm primary" onclick="presetPanSplit()" title="Pan all MIDI tracks Left and Original Audio Right">🎧 MIDI L / Audio R</button>
        <button class="sm" onclick="presetPanCenter()">Center Pan</button>
      </div>
      <div id="mixer"></div>
    </div>

    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; flex-wrap:wrap; gap:6px;">
        <b>Feedback &amp; Review Log</b>
        <div style="display:flex; gap:4px; align-items:center;">
          <button class="tab active" id="tab-open" onclick="setFilter('open')">Open (<span id="cntOpen">0</span>)</button>
          <button class="tab" id="tab-fixed" onclick="setFilter('fixed')">Fixed (<span id="cntFixed">0</span>)</button>
          <button class="tab" id="tab-all" onclick="setFilter('all')">All (<span id="cntAll">0</span>)</button>
          <button class="sm" onclick="copyNotesSummary()">Copy</button>
        </div>
      </div>

      <div class="flag-box">
        <div class="flag-meta">
          <b id="flagTargetLabel" style="color:#34d399;">Bar 1</b>
          <span style="color:var(--muted);">·</span>
          <span id="flagActiveTracks"></span>
        </div>
        <div style="display:flex; flex-wrap:wrap; gap:5px;" id="quickCats">
          <button class="chip" onclick="toggleCat('Off Beat')">⏱ Off Beat</button>
          <button class="chip" onclick="toggleCat('Off Pitch')">🎵 Off Pitch</button>
          <button class="chip" onclick="toggleCat('Pitch & Beat')">⏱+🎵 Both</button>
          <button class="chip" onclick="toggleCat('Words Off')">📝 Words Off</button>
          <button class="chip" onclick="toggleCat('Chord Wrong')">🎸 Chord Wrong</button>
          <button class="chip" onclick="toggleCat('Piano Off')">🎹 Piano Off</button>
        </div>
        <input type="text" id="flagComment" placeholder="Optional note (press Enter or click Needs Improvement)..." onkeydown="if(event.key==='Enter') submitFlag();" />
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <button class="warn" onclick="submitFlag()">👎 Needs Improvement</button>
          <span class="status" id="saveStatus"></span>
        </div>
      </div>

      <div class="notes-list" id="notesList"></div>
    </div>
  </div>
</div>

<script>
let CURRENT_SLUG = null;
let SONGS_LIST = [];
let SCORE = null;
let AUDIO_FILES = [];
let NOTES = [];
let trackState = {}; // id -> { muted, solo, vol, pan, label, isAudio }
let selectedCats = new Set();
let noteFilter = 'open';

let audioCtx = null;
let isPlaying = false;
let currentAudioSec = 0;
let currentBeat = 0;
let speed = 1.0;
let lastFrameTime = 0;
let rafId = null;
let scheduledUpToBeat = -1;

let selStart = null;
let selEnd = null;
let isDragging = false;
let dragAnchor = null;
let dragMoved = false;
let wasAlreadySelectedSingle = false;

// Audio elements + WebAudio gain/pan routing for pitch-preserved stereo-panned stems
let audioElements = {};
let audioNodes = {}; // id -> { src, gain, panner }

function getSlugFromUrl() {
  const m = window.location.pathname.match(/^\/song\/([^/?#]+)/);
  if (m) return decodeURIComponent(m[1]);
  const q = new URLSearchParams(window.location.search).get('song');
  return q ? q.trim() : null;
}

function stopAndCleanupAudio() {
  stopAllSynthVoices(0.01);
  if (isPlaying) {
    isPlaying = false;
    if (rafId) cancelAnimationFrame(rafId);
    const btn = document.getElementById('btnPlay');
    if (btn) btn.textContent = '▶ Play';
  }
  for (const el of Object.values(audioElements)) {
    try { el.pause(); el.src = ''; el.load(); } catch (e) {}
  }
  for (const nd of Object.values(audioNodes)) {
    try { nd.src.disconnect(); } catch (e) {}
    try { nd.gain.disconnect(); } catch (e) {}
    try { nd.panner.disconnect(); } catch (e) {}
  }
  audioElements = {};
  audioNodes = {};
}

async function refreshSongsList() {
  try {
    const res = await fetch('/api/songs?t=' + Date.now(), { cache: 'no-store' });
    const data = await res.json();
    SONGS_LIST = data.songs || [];
    renderSongNav();
  } catch (e) {}
}

function renderSongNav() {
  const sel = document.getElementById('songSelect');
  const pills = document.getElementById('songPills');
  if (!sel || !pills) return;
  sel.innerHTML = '';
  pills.innerHTML = '';
  if (!SONGS_LIST.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = 'No songs registered yet';
    sel.appendChild(opt);
    return;
  }
  for (const s of SONGS_LIST) {
    const opt = document.createElement('option');
    opt.value = s.slug;
    opt.textContent = `${s.title} (${s.open_flags} open)`;
    if (s.slug === CURRENT_SLUG) opt.selected = true;
    sel.appendChild(opt);

    const a = document.createElement('a');
    a.className = 'song-pill' + (s.slug === CURRENT_SLUG ? ' active' : '');
    a.href = `/song/${encodeURIComponent(s.slug)}`;
    a.onclick = (ev) => {
      if (ev.metaKey || ev.ctrlKey || ev.shiftKey) return; // allow opening in new tab!
      ev.preventDefault();
      if (s.slug !== CURRENT_SLUG) loadSong(s.slug, { pushUrl: true });
    };
    const cntCls = s.open_flags === 0 ? 'pill-cnt zero' : 'pill-cnt';
    a.innerHTML = `<span>${s.title}</span><span class="${cntCls}">${s.open_flags}</span>`;
    pills.appendChild(a);
  }
}

function onSongSelectChange(slug) {
  if (slug && slug !== CURRENT_SLUG) {
    loadSong(slug, { pushUrl: true });
  }
}

function copySongUrl() {
  const url = CURRENT_SLUG
    ? `${window.location.origin}/song/${encodeURIComponent(CURRENT_SLUG)}`
    : window.location.href;
  navigator.clipboard.writeText(url);
  flashStatus('Copied song URL ✓');
}

async function reloadCurrentScore() {
  if (!CURRENT_SLUG) return;
  await loadSong(CURRENT_SLUG, { pushUrl: false, preserveState: true });
  flashStatus('Reloaded fresh MIDI & lyrics ✓');
}

async function loadSong(slug, opts = {}) {
  const { pushUrl = false, preserveState = false } = opts;
  const prevTrackState = preserveState ? JSON.parse(JSON.stringify(trackState)) : null;
  const prevBeat = preserveState ? currentBeat : 0;
  const prevSelStart = preserveState ? selStart : null;
  const prevSelEnd = preserveState ? selEnd : null;

  stopAndCleanupAudio();
  closeWordPopover();

  const res = await fetch(`/api/song/${encodeURIComponent(slug)}/score?t=${Date.now()}`, { cache: 'no-store' });
  if (!res.ok) {
    document.getElementById('songTitle').textContent = `Song not found: ${slug}`;
    document.getElementById('songMeta').textContent = `Register this song via CLI (--register) or POST /api/register, or pick a song above.`;
    await refreshSongsList();
    return;
  }
  const data = await res.json();
  CURRENT_SLUG = data.slug || slug;
  SCORE = data.score;
  AUDIO_FILES = data.audio_files || [];
  NOTES = (data.notes || []).map(n => ({ status: 'open', history: [], categories: [], ...n }));

  try {
    if (pushUrl) {
      const targetUrl = `/song/${encodeURIComponent(CURRENT_SLUG)}`;
      if (window.location.pathname !== targetUrl) {
        window.history.pushState({ slug: CURRENT_SLUG }, '', targetUrl);
      }
    } else if (window.location.pathname === '/' || window.location.pathname === '/index.html') {
      window.history.replaceState({ slug: CURRENT_SLUG }, '', `/song/${encodeURIComponent(CURRENT_SLUG)}`);
    }
  } catch (e) {}

  document.title = `${data.title} — MIDI QC Studio`;
  document.getElementById('songTitle').textContent = `${data.title} — MIDI QC Studio`;
  const bgLabel = SCORE.beat_times ? 'Beat-grid locked' : 'Constant BPM';
  document.getElementById('songMeta').textContent = `${SCORE.total_bars} bars · ~${SCORE.bpm} BPM · ${bgLabel} · MIDI updated ${data.midi_mtime || ''}`;

  initDefaultTrackState();
  if (prevTrackState) {
    for (const [id, st] of Object.entries(prevTrackState)) {
      if (trackState[id]) {
        trackState[id].muted = st.muted;
        trackState[id].solo = st.solo;
        trackState[id].vol = st.vol;
        trackState[id].pan = st.pan;
      }
    }
  }
  initAudioElements();

  selStart = prevSelStart !== null ? Math.min(prevSelStart, SCORE.total_bars) : null;
  selEnd = prevSelEnd !== null ? Math.min(prevSelEnd, SCORE.total_bars) : null;
  currentBeat = Math.min(prevBeat, Math.max(0, SCORE.total_beats - 0.1));
  currentAudioSec = beatToAudioSec(currentBeat);
  lastKaraokeWindowKey = '';

  renderTimeline();
  renderMixer();
  renderNotes();
  updateSelectionUI();
  updateReadout();
  await refreshSongsList();
}

async function init() {
  await refreshSongsList();
  let slug = getSlugFromUrl();
  if (!slug && SONGS_LIST.length > 0) {
    slug = SONGS_LIST[0].slug;
  }
  if (!slug) {
    document.getElementById('songTitle').textContent = 'Sheet Music MIDI QC Studio';
    document.getElementById('songMeta').textContent = 'No songs registered yet. Run scripts/qc_midi_player.py --register or POST /api/register.';
    return;
  }
  await loadSong(slug, { pushUrl: false });
}

window.addEventListener('popstate', () => {
  const slug = getSlugFromUrl();
  if (slug && slug !== CURRENT_SLUG) {
    loadSong(slug, { pushUrl: false });
  }
});

function initDefaultTrackState() {
  trackState = {};
  for (const tr of SCORE.tracks) {
    trackState[tr.id] = {
      muted: !!tr.default_muted,
      solo: false,
      vol: tr.id === 'click' ? 0.55 : 0.85,
      pan: 0.0,
      label: tr.label,
      isAudio: false,
    };
  }
  for (const af of AUDIO_FILES) {
    trackState[af.id] = {
      muted: true,
      solo: false,
      vol: 0.72,
      pan: 0.0,
      label: af.label,
      isAudio: true,
    };
  }
}

function initAudioElements() {
  for (const af of AUDIO_FILES) {
    const el = new Audio(af.url + '?t=' + Date.now());
    el.preload = 'auto';
    el.crossOrigin = 'anonymous';
    el.preservesPitch = true;
    el.mozPreservesPitch = true;
    el.webkitPreservesPitch = true;
    audioElements[af.id] = el;
  }
}

function ensureAudioCtx() {
  if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (audioCtx.state === 'suspended') audioCtx.resume();
  // Wire each HTMLAudioElement through GainNode + StereoPannerNode once
  for (const af of AUDIO_FILES) {
    if (!audioNodes[af.id] && audioElements[af.id]) {
      try {
        const src = audioCtx.createMediaElementSource(audioElements[af.id]);
        const gain = audioCtx.createGain();
        const panner = audioCtx.createStereoPanner();
        src.connect(gain).connect(panner).connect(audioCtx.destination);
        audioNodes[af.id] = { src, gain, panner };
      } catch (e) {}
    }
  }
}

function resetSpeed() {
  speed = 1.0;
  document.getElementById('speedSlider').value = 100;
  document.getElementById('speedVal').textContent = '100%';
  syncAudioElements(false);
}

function resetAllControls() {
  resetSpeed();
  selStart = null;
  selEnd = null;
  initDefaultTrackState();
  renderMixer();
  renderTimeline();
  updateSelectionUI();
  syncAudioElements(true);
  flashStatus('Controls reset (saved flags kept)');
}

function beatToAudioSec(beat) {
  const bt = SCORE.beat_times;
  if (!bt || bt.length < 2) return beat * (60 / SCORE.bpm);
  if (beat <= 0) return bt[0];
  const i = Math.floor(beat);
  if (i >= bt.length - 1) return bt[bt.length - 1] + (beat - (bt.length - 1)) * (60 / SCORE.bpm);
  return bt[i] + (beat - i) * (bt[i + 1] - bt[i]);
}

function audioSecToBeat(sec) {
  const bt = SCORE.beat_times;
  if (!bt || bt.length < 2) return sec * (SCORE.bpm / 60);
  if (sec <= bt[0]) return 0;
  if (sec >= bt[bt.length - 1]) return (bt.length - 1) + (sec - bt[bt.length - 1]) * (SCORE.bpm / 60);
  let lo = 0, hi = bt.length - 2;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (bt[mid] <= sec && sec <= bt[mid + 1]) {
      const span = Math.max(0.001, bt[mid + 1] - bt[mid]);
      return mid + (sec - bt[mid]) / span;
    }
    if (bt[mid] > sec) hi = mid - 1;
    else lo = mid + 1;
  }
  return lo;
}

function getCurrentBar() {
  return Math.max(1, Math.min(SCORE.total_bars, Math.floor(currentBeat / 4) + 1));
}

function isTrackAudible(id) {
  const anySolo = Object.values(trackState).some(s => s.solo);
  const st = trackState[id];
  if (!st) return false;
  if (anySolo) return st.solo && !st.muted;
  return !st.muted;
}

function getAudibleTrackSnapshot() {
  const arr = Object.keys(trackState)
    .filter(id => isTrackAudible(id))
    .map(id => ({ id, label: trackState[id].label, vol_pct: Math.round(trackState[id].vol * 100), pan: trackState[id].pan }));
  if (document.getElementById('chkKaraokeTrack') && document.getElementById('chkKaraokeTrack').checked) {
    // Only tag Lyrics if user explicitly selected "Words Off" or has Lyrics checked alongside vocals
  }
  return arr;
}

function midiToFreq(m) { return 440 * Math.pow(2, (m - 69) / 12); }

let activeSynthVoices = []; // { gain, oscs, endTime }

function stopAllSynthVoices(fadeSec = 0.015) {
  if (!audioCtx) { activeSynthVoices = []; return; }
  const now = audioCtx.currentTime;
  const stopAt = now + fadeSec;
  for (const v of activeSynthVoices) {
    try {
      v.gain.gain.cancelScheduledValues(now);
      v.gain.gain.setValueAtTime(Math.max(0.0001, v.gain.gain.value || 0.0001), now);
      v.gain.gain.exponentialRampToValueAtTime(0.0001, stopAt);
    } catch (e) {}
    for (const osc of v.oscs) {
      try { osc.stop(stopAt + 0.005); } catch (e) {}
    }
  }
  activeSynthVoices = [];
}

function registerSynthVoice(gainNode, oscs, endTime) {
  if (!audioCtx) return;
  const now = audioCtx.currentTime;
  if (activeSynthVoices.length > 96) {
    activeSynthVoices = activeSynthVoices.filter(v => v.endTime > now);
  }
  activeSynthVoices.push({ gain: gainNode, oscs, endTime });
}

function playSynthNote(kind, midi, when, durSec, vel, gainLevel, panVal, strumOffsetSec = 0, hardStopAt = null) {
  if (!audioCtx || gainLevel <= 0.001) return;
  const now = audioCtx.currentTime;
  const t0 = Math.max(now, when + strumOffsetSec);
  if (hardStopAt !== null && t0 >= hardStopAt - 0.01) return;
  const maxDur = hardStopAt !== null ? Math.max(0.02, hardStopAt - t0) : durSec;
  const d = Math.max(0.03, Math.min(durSec, maxDur));
  const v = (vel / 127) * gainLevel;

  const panner = audioCtx.createStereoPanner();
  panner.pan.setValueAtTime(Math.max(-1, Math.min(1, panVal || 0)), t0);
  panner.connect(audioCtx.destination);

  if (kind === 'click') {
    const osc = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    osc.type = 'triangle';
    osc.frequency.setValueAtTime(midi === 76 ? 1320 : 880, t0);
    g.gain.setValueAtTime(v * 0.45, t0);
    g.gain.exponentialRampToValueAtTime(0.0008, t0 + 0.04);
    osc.connect(g).connect(panner);
    osc.start(t0); osc.stop(t0 + 0.045);
    registerSynthVoice(g, [osc], t0 + 0.045);
    return;
  }

  const freq = midiToFreq(midi);
  const master = audioCtx.createGain();
  master.connect(panner);
  const tailCap = (tail) => hardStopAt !== null ? Math.min(t0 + d + tail, hardStopAt) : (t0 + d + tail);

  if (kind === 'guitar') {
    // Warm plucked acoustic guitar string (bright sawtooth+triangle through fast-decaying lowpass)
    const osc1 = audioCtx.createOscillator();
    const osc2 = audioCtx.createOscillator();
    const flt = audioCtx.createBiquadFilter();
    osc1.type = 'sawtooth'; osc2.type = 'triangle';
    osc1.frequency.setValueAtTime(freq, t0);
    osc2.frequency.setValueAtTime(freq * 2, t0);
    const tEnd = tailCap(0.25);
    flt.type = 'lowpass';
    flt.frequency.setValueAtTime(Math.min(5200, freq * 8), t0);
    flt.frequency.exponentialRampToValueAtTime(Math.max(420, freq * 1.8), Math.max(t0 + 0.03, Math.min(t0 + 1.4, tEnd)));
    const g1 = audioCtx.createGain(); g1.gain.value = 0.65;
    const g2 = audioCtx.createGain(); g2.gain.value = 0.18;
    osc1.connect(g1).connect(flt); osc2.connect(g2).connect(flt);
    flt.connect(master);
    const peak = v * 0.16;
    master.gain.setValueAtTime(0.0001, t0);
    master.gain.linearRampToValueAtTime(peak, t0 + 0.006);
    master.gain.exponentialRampToValueAtTime(Math.max(0.001, peak * 0.22), Math.max(t0 + 0.02, Math.min(t0 + d, t0 + 1.3, tEnd)));
    master.gain.exponentialRampToValueAtTime(0.0006, Math.max(t0 + 0.025, tEnd));
    osc1.start(t0); osc2.start(t0);
    osc1.stop(tEnd + 0.02); osc2.stop(tEnd + 0.02);
    registerSynthVoice(master, [osc1, osc2], tEnd + 0.02);
  } else if (kind === 'vocal') {
    const osc1 = audioCtx.createOscillator();
    const osc2 = audioCtx.createOscillator();
    const vib = audioCtx.createOscillator();
    const vibGain = audioCtx.createGain();
    const flt = audioCtx.createBiquadFilter();
    osc1.type = 'triangle'; osc2.type = 'sawtooth';
    osc1.frequency.setValueAtTime(freq, t0);
    osc2.frequency.setValueAtTime(freq, t0);
    vib.frequency.setValueAtTime(5.4, t0);
    vibGain.gain.setValueAtTime(freq * 0.007, t0);
    vib.connect(vibGain);
    vibGain.connect(osc1.frequency); vibGain.connect(osc2.frequency);
    flt.type = 'lowpass';
    flt.frequency.setValueAtTime(Math.min(2600, freq * 4.5), t0);
    flt.Q.setValueAtTime(1.8, t0);
    const g1 = audioCtx.createGain(); g1.gain.value = 0.72;
    const g2 = audioCtx.createGain(); g2.gain.value = 0.22;
    osc1.connect(g1).connect(flt); osc2.connect(g2).connect(flt);
    flt.connect(master);
    const tEnd = tailCap(0.06);
    master.gain.setValueAtTime(0.0001, t0);
    master.gain.linearRampToValueAtTime(v * 0.34, Math.min(t0 + 0.035, tEnd));
    master.gain.setValueAtTime(v * 0.30, Math.max(t0 + 0.02, Math.min(t0 + d - 0.05, tEnd - 0.015)));
    master.gain.exponentialRampToValueAtTime(0.0008, Math.max(t0 + 0.025, tEnd));
    osc1.start(t0); osc2.start(t0); vib.start(t0);
    osc1.stop(tEnd + 0.02); osc2.stop(tEnd + 0.02); vib.stop(tEnd + 0.02);
    registerSynthVoice(master, [osc1, osc2, vib], tEnd + 0.02);
  } else if (kind === 'choir' || kind === 'pad') {
    const osc1 = audioCtx.createOscillator();
    const osc2 = audioCtx.createOscillator();
    const flt = audioCtx.createBiquadFilter();
    osc1.type = 'triangle'; osc2.type = 'triangle';
    osc1.frequency.setValueAtTime(freq * 0.997, t0);
    osc2.frequency.setValueAtTime(freq * 1.003, t0);
    flt.type = 'lowpass'; flt.frequency.setValueAtTime(1400, t0);
    osc1.connect(flt); osc2.connect(flt); flt.connect(master);
    const tEnd = tailCap(0.12);
    master.gain.setValueAtTime(0.0001, t0);
    master.gain.linearRampToValueAtTime(v * 0.16, Math.min(t0 + 0.07, tEnd));
    master.gain.exponentialRampToValueAtTime(0.0008, Math.max(t0 + 0.025, tEnd));
    osc1.start(t0); osc2.start(t0);
    osc1.stop(tEnd + 0.02); osc2.stop(tEnd + 0.02);
    registerSynthVoice(master, [osc1, osc2], tEnd + 0.02);
  } else {
    const flt = audioCtx.createBiquadFilter();
    const tEnd = tailCap(0.30);
    flt.type = 'lowpass';
    flt.frequency.setValueAtTime(Math.min(4800, freq * 7), t0);
    flt.frequency.exponentialRampToValueAtTime(Math.max(450, freq * 2.1), Math.max(t0 + 0.03, Math.min(t0 + 1.6, tEnd)));
    flt.connect(master);
    const harmonics = [[1, 0.70, 'triangle'], [2, 0.22, 'sine'], [3, 0.08, 'sine']];
    const oscs = [];
    for (const [mult, amp, type] of harmonics) {
      const osc = audioCtx.createOscillator();
      const hg = audioCtx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq * mult, t0);
      hg.gain.value = amp;
      osc.connect(hg).connect(flt);
      osc.start(t0); osc.stop(tEnd + 0.02);
      oscs.push(osc);
    }
    const peak = v * (kind === 'piano_bass' ? 0.32 : 0.24);
    master.gain.setValueAtTime(0.0001, t0);
    master.gain.linearRampToValueAtTime(peak, t0 + 0.01);
    master.gain.exponentialRampToValueAtTime(Math.max(0.002, peak * 0.28), Math.max(t0 + 0.02, Math.min(t0 + d, t0 + 1.2, tEnd)));
    master.gain.exponentialRampToValueAtTime(0.0008, Math.max(t0 + 0.025, tEnd));
    registerSynthVoice(master, oscs, tEnd + 0.02);
  }
}

function syncAudioElements(forceSeek = false) {
  for (const af of AUDIO_FILES) {
    const el = audioElements[af.id];
    if (!el) continue;
    const audible = isTrackAudible(af.id);
    const st = trackState[af.id];
    el.preservesPitch = true;
    el.mozPreservesPitch = true;
    el.webkitPreservesPitch = true;
    el.playbackRate = speed;

    if (audioNodes[af.id]) {
      el.volume = 1.0;
      audioNodes[af.id].gain.gain.value = audible ? st.vol : 0;
      audioNodes[af.id].panner.pan.value = Math.max(-1, Math.min(1, st.pan || 0));
    } else {
      el.volume = audible ? st.vol : 0;
    }

    if (isPlaying && audible) {
      if (forceSeek || el.paused || Math.abs(el.currentTime - currentAudioSec) > 0.08) {
        try { el.currentTime = Math.max(0, currentAudioSec); } catch (e) {}
      }
      if (el.paused) el.play().catch(() => {});
    } else {
      if (!el.paused) el.pause();
    }
  }
}

function togglePlay() {
  ensureAudioCtx();
  if (isPlaying) {
    isPlaying = false;
    stopAllSynthVoices(0.015);
    syncAudioElements(false);
    if (rafId) cancelAnimationFrame(rafId);
    document.getElementById('btnPlay').textContent = '▶ Play';
  } else {
    if (selStart !== null && selEnd !== null) {
      const curBar = getCurrentBar();
      if (curBar < selStart || curBar > selEnd) {
        currentBeat = (selStart - 1) * 4;
        currentAudioSec = beatToAudioSec(currentBeat);
      }
    }
    isPlaying = true;
    document.getElementById('btnPlay').textContent = '⏸ Pause';
    lastFrameTime = performance.now();
    scheduledUpToBeat = currentBeat - 0.001;
    syncAudioElements(true);
    rafId = requestAnimationFrame(tick);
  }
}

function tick(nowMs) {
  if (!isPlaying) return;
  const dtReal = Math.min(0.1, (nowMs - lastFrameTime) / 1000);
  lastFrameTime = nowMs;

  currentAudioSec += dtReal * speed;
  currentBeat = audioSecToBeat(currentAudioSec);

  const hasLoop = (selStart !== null && selEnd !== null);
  let lStartBeat = 0;
  let lEndBeat = SCORE.total_beats;
  if (hasLoop) {
    lStartBeat = (selStart - 1) * 4;
    lEndBeat = selEnd * 4;
    if (currentBeat >= lEndBeat || currentBeat < lStartBeat - 0.5) {
      stopAllSynthVoices(0.012);
      currentBeat = lStartBeat;
      currentAudioSec = beatToAudioSec(currentBeat);
      scheduledUpToBeat = currentBeat - 0.001;
      syncAudioElements(true);
    }
  } else if (currentBeat >= SCORE.total_beats) {
    togglePlay();
    currentBeat = 0;
    currentAudioSec = beatToAudioSec(0);
    updateReadout();
    return;
  }

  const lookaheadAudioSec = 0.16 * speed;
  let windowEndBeat = audioSecToBeat(currentAudioSec + lookaheadAudioSec);
  let loopHardStopAt = null;
  const audioNow = audioCtx.currentTime;
  if (hasLoop) {
    // Never schedule notes from the bar after the loop, and cut off ringing tails at the loop boundary
    windowEndBeat = Math.min(windowEndBeat, lEndBeat - 0.001);
    const loopEndSec = beatToAudioSec(lEndBeat);
    loopHardStopAt = audioNow + Math.max(0.015, (loopEndSec - currentAudioSec) / speed);
  }

  for (const tr of SCORE.tracks) {
    if (!isTrackAudible(tr.id)) continue;
    const st = trackState[tr.id];
    let lastGuitarStart = -999;
    let strumIdx = 0;
    for (const n of tr.notes) {
      if (n.start > scheduledUpToBeat && n.start <= windowEndBeat) {
        const noteStartSec = beatToAudioSec(n.start);
        const rawEndSec = beatToAudioSec(n.end);
        const noteEndSec = hasLoop ? Math.min(rawEndSec, beatToAudioSec(lEndBeat)) : rawEndSec;
        const delayReal = Math.max(0, (noteStartSec - currentAudioSec) / speed);
        const durReal = Math.max(0.04, (noteEndSec - noteStartSec) / speed);
        let strumOff = 0;
        if (tr.kind === 'guitar') {
          if (Math.abs(n.start - lastGuitarStart) < 0.01) strumIdx++;
          else { lastGuitarStart = n.start; strumIdx = 0; }
          strumOff = strumIdx * 0.022;
        }
        playSynthNote(tr.kind, n.midi, audioNow + delayReal, durReal, n.vel, st.vol, st.pan, strumOff, loopHardStopAt);
      }
    }
  }
  scheduledUpToBeat = Math.max(scheduledUpToBeat, windowEndBeat);

  updateReadout();
  rafId = requestAnimationFrame(tick);
}

function jumpToBar(barNum) {
  stopAllSynthVoices(0.012);
  const b = Math.max(1, Math.min(SCORE.total_bars, barNum));
  currentBeat = (b - 1) * 4;
  currentAudioSec = beatToAudioSec(currentBeat);
  scheduledUpToBeat = currentBeat - 0.001;
  if (isPlaying) syncAudioElements(true);
  updateReadout();
}

function jumpBars(delta) { jumpToBar(getCurrentBar() + delta); }

// Click = jump; Cmd+Click / Cmd+Drag = loop & flag selection
function onBarMouseDown(barNum, ev) {
  ev.preventDefault();
  if (ev.metaKey || ev.ctrlKey) {
    isDragging = true;
    dragAnchor = barNum;
    dragMoved = false;
    wasAlreadySelectedSingle = (selStart === barNum && selEnd === barNum);
    selStart = barNum;
    selEnd = barNum;
    renderTimelineSelectionOnly();
    updateSelectionUI();
  } else {
    jumpToBar(barNum);
  }
}

function onBarMouseEnter(barNum) {
  if (!isDragging) return;
  if (barNum !== dragAnchor) dragMoved = true;
  selStart = Math.min(dragAnchor, barNum);
  selEnd = Math.max(dragAnchor, barNum);
  renderTimelineSelectionOnly();
  updateSelectionUI();
}

window.addEventListener('mouseup', () => {
  if (!isDragging) return;
  isDragging = false;
  if (!dragMoved && wasAlreadySelectedSingle) {
    selStart = null;
    selEnd = null;
    renderTimelineSelectionOnly();
    updateSelectionUI();
  } else if (selStart !== null) {
    jumpToBar(selStart);
  }
});

function clearSelection() {
  selStart = null;
  selEnd = null;
  renderTimelineSelectionOnly();
  updateSelectionUI();
}

function reviewFlag(noteId) {
  const n = NOTES.find(x => x.id === noteId);
  if (!n) return;
  selStart = Math.max(1, Math.min(SCORE.total_bars, n.start_bar));
  selEnd = Math.max(selStart, Math.min(SCORE.total_bars, n.end_bar));
  renderTimelineSelectionOnly();
  updateSelectionUI();

  clearSolos();
  if (n.track_snapshot && Array.isArray(n.track_snapshot) && n.track_snapshot.length) {
    for (const st of Object.values(trackState)) st.muted = true;
    for (const item of n.track_snapshot) {
      if (trackState[item.id]) {
        trackState[item.id].muted = false;
        if (typeof item.vol_pct === 'number') trackState[item.id].vol = item.vol_pct / 100;
        if (typeof item.pan === 'number') trackState[item.id].pan = item.pan;
      }
    }
  } else if (n.active_tracks && Array.isArray(n.active_tracks) && n.active_tracks.length) {
    for (const st of Object.values(trackState)) st.muted = true;
    for (const entryStr of n.active_tracks) {
      const m = entryStr.match(/^(.*?)\s*\((\d+)%\)$/);
      const lbl = m ? m[1].trim() : entryStr.trim();
      const pct = m ? parseInt(m[2]) : null;
      for (const st of Object.values(trackState)) {
        if (st.label === lbl) {
          st.muted = false;
          if (pct !== null) st.vol = pct / 100;
        }
      }
    }
  }
  renderMixer();
  jumpToBar(selStart);
  syncAudioElements(true);
  flashStatus(`Reviewing Bars ${selStart}${selEnd > selStart ? '–' + selEnd : ''}`);
}

function onSpeedChange() {
  const pct = parseInt(document.getElementById('speedSlider').value);
  speed = pct / 100;
  document.getElementById('speedVal').textContent = `${pct}%`;
  syncAudioElements(false);
}

// Karaoke renderer: shows 4-bar phrase window around current bar with live chord + clickable syllable highlight
let lastKaraokeWindowKey = '';
let selectedWordObjs = [];
let selectedWordIssues = new Set();

function sylKey(s) { return `${s.bar}:${s.start}:${s.text}`; }

function openWordPopover(sylObj, anchorEl, ev) {
  ev.stopPropagation();
  const k = sylKey(sylObj);
  if (ev.metaKey || ev.ctrlKey) {
    const idx = selectedWordObjs.findIndex(x => sylKey(x) === k);
    if (idx >= 0) selectedWordObjs.splice(idx, 1);
    else selectedWordObjs.push(sylObj);
    if (!selectedWordObjs.length) { closeWordPopover(); return; }
  } else {
    selectedWordObjs = [sylObj];
    selectedWordIssues.clear();
    updateWordChipUI();
    document.getElementById('wpNote').value = '';
  }
  selectedWordObjs.sort((a, b) => a.start - b.start);
  updateWordSelectionHighlight();

  const pop = document.getElementById('wordPopover');
  const wordsStr = selectedWordObjs.map(w => `"${w.text}"`).join(' + ');
  const first = selectedWordObjs[0];
  const last = selectedWordObjs[selectedWordObjs.length - 1];
  const b1 = ((first.start % 4) + 1).toFixed(2);
  const loc = first.bar === last.bar ? `Bar ${first.bar} b${b1}` : `Bars ${first.bar}–${last.bar}`;
  document.getElementById('wpLabel').textContent = `${wordsStr} (${loc})`;

  const rect = anchorEl.getBoundingClientRect();
  pop.style.left = Math.min(window.innerWidth - 325, Math.max(10, rect.left)) + 'px';
  pop.style.top = (rect.bottom + 6) + 'px';
  pop.style.display = 'flex';
}

function toggleWordIssue(name) {
  if (selectedWordIssues.has(name)) selectedWordIssues.delete(name);
  else selectedWordIssues.add(name);
  updateWordChipUI();
}

function updateWordChipUI() {
  document.querySelectorAll('#wpChips .chip').forEach(btn => {
    const label = btn.getAttribute('onclick').match(/'([^']+)'/)[1];
    btn.classList.toggle('active', selectedWordIssues.has(label));
  });
}

function updateWordSelectionHighlight() {
  const selKeys = new Set(selectedWordObjs.map(sylKey));
  document.querySelectorAll('#karaokeLine .k-syl').forEach(el => {
    el.classList.toggle('word-selected', selKeys.has(el.dataset.key));
  });
}

function closeWordPopover() {
  document.getElementById('wordPopover').style.display = 'none';
  selectedWordObjs = [];
  selectedWordIssues.clear();
  updateWordChipUI();
  updateWordSelectionHighlight();
}

function submitWordFlag() {
  if (!selectedWordObjs.length) return;
  const issues = Array.from(selectedWordIssues);
  const comment = document.getElementById('wpNote').value.trim();
  const sBar = Math.min(...selectedWordObjs.map(w => w.bar));
  const eBar = Math.max(...selectedWordObjs.map(w => w.bar));
  const wordsList = selectedWordObjs.map(w => ({
    text: w.text,
    bar: w.bar,
    beat: parseFloat(((w.start % 4) + 1).toFixed(2)),
  }));
  const wordsSummary = wordsList.map(w => `"${w.text}" (m${w.bar} b${w.beat})`).join(', ');
  const issueSummary = issues.length ? issues.join(' + ') : 'Needs improvement';
  const snap = getAudibleTrackSnapshot();
  const ts = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

  NOTES.push({
    id: Date.now(),
    start_bar: sBar,
    end_bar: eBar,
    status: 'open',
    categories: ['Words Off', ...issues],
    word_refs: wordsList,
    word_ref: wordsList[0],
    active_tracks: snap.map(t => `${t.label} (${t.vol_pct}%)`),
    track_snapshot: snap,
    note: `${wordsSummary}: ${issueSummary}${comment ? ' — ' + comment : ''}`,
    history: [{ time: ts, action: 'word flagged', detail: `${wordsSummary} [${issueSummary}]` }],
  });
  NOTES.sort((a, b) => a.start_bar - b.start_bar || a.id - b.id);
  closeWordPopover();
  lastKaraokeWindowKey = '';
  renderNotes();
  renderTimeline();
  updateKaraoke();
  saveNotesToDisk();
}

window.addEventListener('click', (e) => {
  const pop = document.getElementById('wordPopover');
  if (pop && pop.style.display === 'flex' && !pop.contains(e.target) && !e.target.classList.contains('k-syl')) {
    closeWordPopover();
  }
});

function updateKaraoke() {
  const curBar = getCurrentBar();
  const winStart = Math.max(1, Math.floor((curBar - 1) / 4) * 4 + 1);
  const winEnd = Math.min(SCORE.total_bars, winStart + 3);
  const key = `${winStart}-${winEnd}`;
  const container = document.getElementById('karaokeLine');

  if (key !== lastKaraokeWindowKey) {
    lastKaraokeWindowKey = key;
    container.innerHTML = '';
    const kList = SCORE.karaoke || [];
    const flaggedWords = new Set();
    for (const n of NOTES) {
      if (n.status === 'fixed') continue;
      if (n.word_refs) n.word_refs.forEach(w => flaggedWords.add(`${w.bar}:${w.text}`));
      else if (n.word_ref) flaggedWords.add(`${n.word_ref.bar}:${n.word_ref.text}`);
    }
    for (let b = winStart; b <= winEnd; b++) {
      const grp = document.createElement('div');
      grp.className = 'k-bar-grp';
      grp.id = `kbar-${b}`;
      const ch = (SCORE.chords_by_bar || {})[b] || '';
      const chDiv = document.createElement('div');
      chDiv.className = 'k-chord';
      chDiv.textContent = `m${b}: ${ch || '—'}`;
      grp.appendChild(chDiv);

      const wDiv = document.createElement('div');
      wDiv.className = 'k-words';
      const syls = kList.filter(s => s.bar === b);
      if (!syls.length) {
        wDiv.innerHTML = `<span style="color:#475569; font-style:italic; font-size:13px;">(instrumental)</span>`;
      } else {
        for (const s of syls) {
          const sp = document.createElement('span');
          sp.className = 'k-syl' + (flaggedWords.has(`${b}:${s.text}`) ? ' word-flagged' : '');
          sp.dataset.start = s.start;
          sp.dataset.end = s.end;
          sp.dataset.key = sylKey(s);
          sp.title = `Click (or ⌘+click multiple) to flag "${s.text}"`;
          sp.textContent = s.text;
          sp.onclick = (ev) => openWordPopover(s, sp, ev);
          wDiv.appendChild(sp);
          if (!s.join_next) wDiv.appendChild(document.createTextNode(' '));
        }
      }
      grp.appendChild(wDiv);
      container.appendChild(grp);
    }
    updateWordSelectionHighlight();
  }

  for (let b = winStart; b <= winEnd; b++) {
    const grp = document.getElementById(`kbar-${b}`);
    if (grp) grp.classList.toggle('k-cur-bar', b === curBar);
  }
  container.querySelectorAll('.k-syl').forEach(el => {
    const s = parseFloat(el.dataset.start);
    const e = parseFloat(el.dataset.end);
    const isNow = currentBeat >= s - 0.05 && currentBeat < e + 0.05;
    const isPast = currentBeat >= e + 0.05;
    el.classList.toggle('now', isNow);
    el.classList.toggle('past', isPast);
  });
}

function updateReadout() {
  const bar = getCurrentBar();
  const beat = Math.floor(currentBeat % 4) + 1;
  document.getElementById('curBarBeat').textContent = `Bar ${bar}.${beat}`;
  document.getElementById('curChord').textContent = (SCORE.chords_by_bar || {})[bar] || '—';
  let sec = 'Intro';
  for (const [bStr, name] of Object.entries(SCORE.sections || {})) {
    if (parseInt(bStr) <= bar) sec = name;
  }
  document.getElementById('curSection').textContent = sec;

  document.querySelectorAll('.bar-cell.current').forEach(el => el.classList.remove('current'));
  const cell = document.getElementById(`bar-${bar}`);
  if (cell) cell.classList.add('current');

  updateKaraoke();
  if (selStart === null) updateFlagTargetUI();
}

function updateSelectionUI() {
  const pill = document.getElementById('selStatus');
  const btnClear = document.getElementById('btnClearSel');
  if (selStart !== null && selEnd !== null) {
    const count = selEnd - selStart + 1;
    const lbl = selStart === selEnd ? `Bar ${selStart}` : `Bars ${selStart}–${selEnd} (${count} bars)`;
    pill.textContent = `Repeating Selection: ${lbl}`;
    pill.classList.remove('empty');
    btnClear.style.display = 'inline-block';
  } else {
    pill.textContent = 'No selection (playing full song)';
    pill.classList.add('empty');
    btnClear.style.display = 'none';
  }
  updateFlagTargetUI();
}

function updateFlagTargetUI() {
  const tgt = document.getElementById('flagTargetLabel');
  if (selStart !== null && selEnd !== null) {
    tgt.textContent = selStart === selEnd ? `Selected: Bar ${selStart}` : `Selected: Bars ${selStart}–${selEnd}`;
    tgt.style.color = '#34d399';
  } else {
    tgt.textContent = `Playhead: Bar ${getCurrentBar()}`;
    tgt.style.color = '#60a5fa';
  }
  const snap = getAudibleTrackSnapshot();
  const trEl = document.getElementById('flagActiveTracks');
  if (!snap.length) {
    trEl.innerHTML = '<span style="color:#fca5a5;">(All tracks muted)</span>';
  } else {
    trEl.innerHTML = snap.map(t => `<span class="track-chip">${t.label}</span>`).join(' ');
  }
}

function renderTimeline() {
  const el = document.getElementById('timeline');
  el.innerHTML = '';
  const openBars = new Set();
  const fixedBars = new Set();
  for (const n of NOTES) {
    for (let b = n.start_bar; b <= n.end_bar; b++) {
      if (n.status === 'fixed') fixedBars.add(b);
      else openBars.add(b);
    }
  }
  for (let b = 1; b <= SCORE.total_bars; b++) {
    let cls = 'bar-cell';
    if (openBars.has(b)) cls += ' flagged';
    else if (fixedBars.has(b)) cls += ' flagged-fixed';
    const div = document.createElement('div');
    div.className = cls;
    div.id = `bar-${b}`;
    const sec = (SCORE.sections || {})[b] || '';
    div.innerHTML = `<span class="sec-tag">${sec}</span><div class="bar-num">${b}</div>`;
    div.onmousedown = (ev) => onBarMouseDown(b, ev);
    div.onmouseenter = () => onBarMouseEnter(b);
    el.appendChild(div);
  }
  renderTimelineSelectionOnly();
  updateReadout();
}

function renderTimelineSelectionOnly() {
  for (let b = 1; b <= SCORE.total_bars; b++) {
    const cell = document.getElementById(`bar-${b}`);
    if (!cell) continue;
    const isSel = (selStart !== null && selEnd !== null && b >= selStart && b <= selEnd);
    cell.classList.toggle('selected', isSel);
  }
}

function fmtPan(p) {
  if (Math.abs(p) < 0.05) return 'C';
  return p < 0 ? `L${Math.round(-p * 100)}` : `R${Math.round(p * 100)}`;
}

function renderMixer() {
  const el = document.getElementById('mixer');
  el.innerHTML = '';
  const all = [
    ...SCORE.tracks.map(t => ({ id: t.id, label: t.label, sub: `${t.notes.length} notes` })),
    ...AUDIO_FILES.map(a => ({ id: a.id, label: a.label, sub: 'WAV/Audio' })),
  ];
  for (const item of all) {
    const st = trackState[item.id];
    const row = document.createElement('div');
    row.className = 'track-row';
    row.innerHTML = `
      <div class="track-name">${item.label}<br/><small>${item.sub}</small></div>
      <button class="${st.solo ? 'active-solo' : ''}" onclick="toggleSolo('${item.id}')" title="Solo">S</button>
      <button class="${st.muted ? 'active-mute' : ''}" onclick="toggleMute('${item.id}')" title="Mute">M</button>
      <input type="range" min="0" max="100" value="${Math.round(st.vol*100)}" oninput="setVol('${item.id}', this.value)" title="Volume" />
      <span class="vol-pct" id="vol-${item.id}">${Math.round(st.vol*100)}%</span>
      <input class="pan-slider" type="range" min="-100" max="100" step="5" value="${Math.round((st.pan||0)*100)}" oninput="setPan('${item.id}', this.value)" title="Stereo Pan (L / C / R)" />
      <span class="pan-lbl" id="pan-${item.id}">${fmtPan(st.pan||0)}</span>
    `;
    el.appendChild(row);
  }
  updateFlagTargetUI();
}

function toggleSolo(id) {
  trackState[id].solo = !trackState[id].solo;
  if (trackState[id].solo) trackState[id].muted = false;
  renderMixer(); syncAudioElements(false);
}

function toggleMute(id) {
  trackState[id].muted = !trackState[id].muted;
  renderMixer(); syncAudioElements(false);
}

function setVol(id, pct) {
  trackState[id].vol = pct / 100;
  document.getElementById(`vol-${id}`).textContent = `${pct}%`;
  syncAudioElements(false);
}

function setPan(id, val) {
  const p = val / 100;
  trackState[id].pan = p;
  document.getElementById(`pan-${id}`).textContent = fmtPan(p);
  syncAudioElements(false);
}

function clearSolos() { for (const st of Object.values(trackState)) st.solo = false; }

function presetMuteAll() { clearSolos(); for (const st of Object.values(trackState)) st.muted = true; renderMixer(); syncAudioElements(false); }
function presetUnmuteAll() { clearSolos(); for (const st of Object.values(trackState)) st.muted = false; renderMixer(); syncAudioElements(false); }
function presetAllAudio() { clearSolos(); for (const st of Object.values(trackState)) st.muted = !st.isAudio; renderMixer(); syncAudioElements(false); }
function presetMidiOnly() {
  clearSolos();
  for (const tr of SCORE.tracks) trackState[tr.id].muted = (tr.id === 'guitar_chords');
  for (const af of AUDIO_FILES) trackState[af.id].muted = true;
  renderMixer(); syncAudioElements(false);
}
function presetCompareVocal() {
  clearSolos();
  for (const st of Object.values(trackState)) st.muted = true;
  if (trackState['click']) trackState['click'].muted = false;
  if (trackState['lead_vocal']) trackState['lead_vocal'].muted = false;
  if (trackState['audio_vocals']) trackState['audio_vocals'].muted = false;
  renderMixer(); syncAudioElements(false);
}
function presetComparePiano() {
  clearSolos();
  for (const st of Object.values(trackState)) st.muted = true;
  if (trackState['click']) trackState['click'].muted = false;
  if (trackState['piano_rh']) trackState['piano_rh'].muted = false;
  if (trackState['piano_lh']) trackState['piano_lh'].muted = false;
  if (trackState['audio_piano']) trackState['audio_piano'].muted = false;
  renderMixer(); syncAudioElements(false);
}
function presetCompareGuitar() {
  clearSolos();
  for (const st of Object.values(trackState)) st.muted = true;
  if (trackState['click']) trackState['click'].muted = false;
  if (trackState['guitar_chords']) trackState['guitar_chords'].muted = false;
  if (trackState['audio_mix']) trackState['audio_mix'].muted = false;
  renderMixer(); syncAudioElements(false);
}
function presetPanSplit() {
  for (const [id, st] of Object.entries(trackState)) {
    if (id === 'click') st.pan = 0.0;
    else st.pan = st.isAudio ? 0.85 : -0.85;
  }
  renderMixer(); syncAudioElements(false);
  flashStatus('Panned: MIDI Left / Audio Right');
}
function presetPanCenter() {
  for (const st of Object.values(trackState)) st.pan = 0.0;
  renderMixer(); syncAudioElements(false);
  flashStatus('Centered all pan');
}

// Quick feedback category chips
function toggleCat(name) {
  if (selectedCats.has(name)) selectedCats.delete(name);
  else selectedCats.add(name);
  document.querySelectorAll('#quickCats .chip').forEach(btn => {
    const label = btn.getAttribute('onclick').match(/'([^']+)'/)[1];
    btn.classList.toggle('active', selectedCats.has(label));
  });
}

function submitFlag() {
  const s = selStart !== null ? selStart : getCurrentBar();
  const e = selEnd !== null ? selEnd : s;
  const snap = getAudibleTrackSnapshot();
  const comment = document.getElementById('flagComment').value.trim();
  const cats = Array.from(selectedCats);
  const ts = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  NOTES.push({
    id: Date.now(),
    start_bar: s,
    end_bar: e,
    status: 'open',
    categories: cats,
    active_tracks: snap.map(t => `${t.label} (${t.vol_pct}%)`),
    track_snapshot: snap,
    note: comment,
    history: [{ time: ts, action: 'flagged', detail: cats.join(', ') || comment || 'Needs improvement' }],
  });
  NOTES.sort((a, b) => a.start_bar - b.start_bar || a.id - b.id);
  document.getElementById('flagComment').value = '';
  selectedCats.clear();
  document.querySelectorAll('#quickCats .chip').forEach(btn => btn.classList.remove('active'));
  renderNotes();
  renderTimeline();
  saveNotesToDisk();
}

function setFlagStatus(id, newStatus) {
  const n = NOTES.find(x => x.id === id);
  if (!n) return;
  n.status = newStatus;
  if (!n.history) n.history = [];
  const ts = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  n.history.push({ time: ts, action: newStatus === 'fixed' ? 'marked fixed ✓' : 'still off ⚠' });
  renderNotes();
  renderTimeline();
  saveNotesToDisk();
}

function removeNote(id) {
  NOTES = NOTES.filter(n => n.id !== id);
  renderNotes();
  renderTimeline();
  saveNotesToDisk();
}

function setFilter(f) {
  noteFilter = f;
  ['open', 'fixed', 'all'].forEach(k => document.getElementById(`tab-${k}`).classList.toggle('active', k === f));
  renderNotes();
}

function renderNotes() {
  const openList = NOTES.filter(n => n.status !== 'fixed');
  const fixedList = NOTES.filter(n => n.status === 'fixed');
  document.getElementById('cntOpen').textContent = openList.length;
  document.getElementById('cntFixed').textContent = fixedList.length;
  document.getElementById('cntAll').textContent = NOTES.length;

  const shown = noteFilter === 'open' ? openList : (noteFilter === 'fixed' ? fixedList : NOTES);
  const el = document.getElementById('notesList');
  if (!shown.length) {
    el.innerHTML = `<div class="hint">No ${noteFilter} flags. ⌘+Click/Drag measures above, pick quick tags, and click <b>👎 Needs Improvement</b>.</div>`;
    return;
  }
  el.innerHTML = '';
  for (const n of shown) {
    const label = n.start_bar === n.end_bar ? `Bar ${n.start_bar}` : `Bars ${n.start_bar}–${n.end_bar}`;
    const st = n.status || 'open';
    const badgeCls = st === 'fixed' ? 'badge-fixed' : (st === 'still_off' ? 'badge-still_off' : 'badge-open');
    const badgeTxt = st === 'fixed' ? 'Fixed ✓' : (st === 'still_off' ? 'Still Off' : 'Open');
    const catsHtml = (n.categories || []).map(c => `<span class="cat-chip">${c}</span>`).join(' ');
    const trHtml = (n.active_tracks || []).map(t => `<span class="track-chip">${t}</span>`).join(' ');
    const logHtml = (n.history && n.history.length)
      ? `<div class="note-log">${n.history.map(h => `${h.time} ${h.action}`).join(' → ')}</div>`
      : '';
    const div = document.createElement('div');
    div.className = `note-item status-${st}`;
    div.innerHTML = `
      <div class="note-top">
        <div style="display:flex; align-items:center; gap:6px;">
          <span class="note-bars" onclick="reviewFlag(${n.id})" title="Click to loop these bars & restore saved track isolation">👎 ${label}</span>
          <span class="badge ${badgeCls}">${badgeTxt}</span>
        </div>
        <div style="display:flex; gap:4px;">
          ${st !== 'fixed' ? `<button class="ok sm" onclick="setFlagStatus(${n.id}, 'fixed')" title="Mark as fixed">✓ Fixed</button>` : ''}
          ${st !== 'still_off' ? `<button class="danger sm" onclick="setFlagStatus(${n.id}, 'still_off')" title="Assert still needs work">⚠ Still Off</button>` : ''}
          <button class="sm" style="color:var(--muted);" onclick="removeNote(${n.id})" title="Delete">✕</button>
        </div>
      </div>
      <div style="display:flex; flex-wrap:wrap; gap:4px;">${catsHtml} ${trHtml}</div>
      ${n.note ? `<div class="note-txt">${n.note}</div>` : ''}
      ${logHtml}
    `;
    el.appendChild(div);
  }
}

function flashStatus(msg) {
  const st = document.getElementById('saveStatus');
  st.textContent = msg;
  setTimeout(() => { if (st.textContent === msg) st.textContent = ''; }, 2200);
}

async function saveNotesToDisk() {
  if (!CURRENT_SLUG) return;
  const res = await fetch(`/api/song/${encodeURIComponent(CURRENT_SLUG)}/notes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(NOTES),
  });
  if (res.ok) {
    flashStatus('Saved ✓');
    refreshSongsList();
  }
}

function copyNotesSummary() {
  const openOnly = NOTES.filter(n => n.status !== 'fixed');
  const lines = openOnly.map(n => {
    const b = n.start_bar === n.end_bar ? `Bar ${n.start_bar}` : `Bars ${n.start_bar}-${n.end_bar}`;
    const c = (n.categories && n.categories.length) ? ` {${n.categories.join(', ')}}` : '';
    const tr = (n.active_tracks && n.active_tracks.length) ? ` [${n.active_tracks.join(' + ')}]` : '';
    return `- ${b}${c}${tr}: ${n.note || 'Needs improvement'}`;
  });
  navigator.clipboard.writeText(lines.join('\n') || 'No open issues.');
  flashStatus('Copied open flags ✓');
}

window.addEventListener('keydown', (e) => {
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) {
    if (e.code === 'Escape') { closeWordPopover(); document.activeElement.blur(); }
    return;
  }
  if (e.code === 'Space') {
    e.preventDefault();
    togglePlay();
  } else if (e.code === 'Escape') {
    e.preventDefault();
    closeWordPopover();
    clearSelection();
  } else if (e.code === 'ArrowRight' || e.code === 'ArrowLeft') {
    e.preventDefault();
    const dir = (e.code === 'ArrowRight') ? 1 : -1;
    if (e.metaKey || e.ctrlKey) {
      // Cmd + Right/Left: if nothing selected, start 1-bar selection at current playhead; otherwise shift selection window by 1 bar
      if (selStart === null || selEnd === null) {
        const cur = getCurrentBar();
        selStart = cur;
        selEnd = cur;
      } else {
        const len = selEnd - selStart;
        let ns = Math.max(1, Math.min(SCORE.total_bars - len, selStart + dir));
        selStart = ns;
        selEnd = ns + len;
      }
      renderTimelineSelectionOnly();
      updateSelectionUI();
      jumpToBar(selStart);
    } else if (e.shiftKey) {
      // Shift + Right/Left: expand or contract selection end by 1 measure
      if (selStart === null || selEnd === null) {
        const cur = getCurrentBar();
        selStart = cur;
        selEnd = Math.max(cur, Math.min(SCORE.total_bars, cur + (dir > 0 ? 1 : 0)));
      } else {
        selEnd = Math.max(selStart, Math.min(SCORE.total_bars, selEnd + dir));
      }
      renderTimelineSelectionOnly();
      updateSelectionUI();
    } else {
      jumpBars(dir);
    }
  }
});

init();
</script>
</body>
</html>
"""


def run_server(port: int, registry_path: str):
    def send_json(handler, status: int, obj: dict):
        payload = json.dumps(obj).encode("utf-8")
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            handler.send_header("Access-Control-Allow-Origin", "*")
            handler.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, HEAD, OPTIONS")
            handler.send_header("Access-Control-Allow-Headers", "Content-Type")
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def serve_audio_file(handler, fpath: str, head_only: bool = False):
        if not fpath or not os.path.exists(fpath):
            handler.send_error(404)
            return
        ctype = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
        file_size = os.path.getsize(fpath)
        range_hdr = handler.headers.get("Range")
        try:
            if range_hdr and range_hdr.startswith("bytes="):
                start_s, end_s = range_hdr.replace("bytes=", "").split("-", 1)
                start = int(start_s) if start_s else 0
                end = int(end_s) if end_s else file_size - 1
                end = min(end, file_size - 1)
                length = max(0, end - start + 1)
                handler.send_response(206)
                handler.send_header("Content-Type", ctype)
                handler.send_header("Accept-Ranges", "bytes")
                handler.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                handler.send_header("Access-Control-Allow-Origin", "*")
                handler.send_header("Content-Length", str(length))
                handler.end_headers()
                if not head_only:
                    with open(fpath, "rb") as f:
                        f.seek(start)
                        handler.wfile.write(f.read(length))
            else:
                handler.send_response(200)
                handler.send_header("Content-Type", ctype)
                handler.send_header("Accept-Ranges", "bytes")
                handler.send_header("Access-Control-Allow-Origin", "*")
                handler.send_header("Content-Length", str(file_size))
                handler.end_headers()
                if not head_only:
                    with open(fpath, "rb") as f:
                        handler.wfile.write(f.read())
        except (BrokenPipeError, ConnectionResetError):
            pass

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_HEAD(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html") or re.match(r"^/song/[^/]+/?$", path):
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Security-Policy", "frame-ancestors *")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                return
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            m_aud = re.match(r"^/api/song/([^/]+)/audio/([^/]+)$", path)
            if m_aud:
                slug = urllib.parse.unquote(m_aud.group(1))
                key = urllib.parse.unquote(m_aud.group(2))
                reg = load_registry(registry_path)
                entry = reg["songs"].get(slug)
                if not entry:
                    self.send_error(404)
                    return
                audio_map, _ = discover_audio_for_song(entry)
                serve_audio_file(self, audio_map.get(key), head_only=True)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return

            # HTML UI entry points: /, /index.html, /song/<slug>
            if path in ("/", "/index.html") or re.match(r"^/song/[^/]+/?$", path):
                body = HTML_PAGE.encode("utf-8")
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Content-Security-Policy", "frame-ancestors *")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return

            # List all registered songs with live flag counts
            if path == "/api/songs":
                reg = load_registry(registry_path)
                items = []
                for slug, entry in reg["songs"].items():
                    notes = load_song_notes(entry)
                    open_cnt = sum(1 for n in notes if n.get("status") != "fixed")
                    fixed_cnt = sum(1 for n in notes if n.get("status") == "fixed")
                    midi_p = entry.get("midi")
                    midi_ok = bool(midi_p and os.path.exists(midi_p))
                    mtime = datetime.datetime.fromtimestamp(os.path.getmtime(midi_p)).strftime("%H:%M:%S") if midi_ok else ""
                    items.append({
                        "slug": slug,
                        "title": entry.get("title") or slug,
                        "url": f"http://127.0.0.1:{port}/song/{urllib.parse.quote(slug, safe='')}",
                        "midi_exists": midi_ok,
                        "midi_mtime": mtime,
                        "open_flags": open_cnt,
                        "fixed_flags": fixed_cnt,
                        "total_flags": len(notes),
                        "notes_out": entry.get("notes_out"),
                        "updated_at": entry.get("updated_at", ""),
                    })
                items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
                send_json(self, 200, {"songs": items})
                return

            # Song score: /api/song/<slug>/score
            m_score = re.match(r"^/api/song/([^/]+)/score$", path)
            if m_score:
                slug = urllib.parse.unquote(m_score.group(1))
                reg = load_registry(registry_path)
                entry = reg["songs"].get(slug)
                if not entry:
                    send_json(self, 404, {"error": f"Unknown song slug: {slug}"})
                    return
                midi_p = entry.get("midi")
                if not midi_p or not os.path.exists(midi_p):
                    send_json(self, 404, {"error": f"MIDI file not found: {midi_p}"})
                    return
                fresh_score = parse_midi_and_add_click(
                    midi_p,
                    entry.get("click_midi_out"),
                    entry.get("beat_grid"),
                    entry.get("ly"),
                )
                mtime = datetime.datetime.fromtimestamp(os.path.getmtime(midi_p)).strftime("%H:%M:%S")
                _, audio_files = discover_audio_for_song(entry)
                saved_notes = load_song_notes(entry)
                send_json(self, 200, {
                    "slug": slug,
                    "title": entry.get("title") or slug,
                    "midi_mtime": mtime,
                    "score": fresh_score,
                    "audio_files": audio_files,
                    "notes": saved_notes,
                    "notes_out": entry.get("notes_out"),
                })
                return

            # Song audio stem: /api/song/<slug>/audio/<key>
            m_aud = re.match(r"^/api/song/([^/]+)/audio/([^/]+)$", path)
            if m_aud:
                slug = urllib.parse.unquote(m_aud.group(1))
                key = urllib.parse.unquote(m_aud.group(2))
                reg = load_registry(registry_path)
                entry = reg["songs"].get(slug)
                if not entry:
                    self.send_error(404)
                    return
                audio_map, _ = discover_audio_for_song(entry)
                serve_audio_file(self, audio_map.get(key))
                return

            self.send_error(404)

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length > 0 else b"{}"

            # Save notes for a song: POST /api/song/<slug>/notes
            m_notes = re.match(r"^/api/song/([^/]+)/notes$", path)
            if m_notes:
                slug = urllib.parse.unquote(m_notes.group(1))
                reg = load_registry(registry_path)
                entry = reg["songs"].get(slug)
                if not entry:
                    send_json(self, 404, {"error": f"Unknown song slug: {slug}"})
                    return
                notes = json.loads(raw.decode("utf-8"))
                notes_path = entry["notes_out"]
                os.makedirs(os.path.dirname(os.path.abspath(notes_path)), exist_ok=True)
                with open(notes_path, "w", encoding="utf-8") as f:
                    json.dump(notes, f, indent=2)
                send_json(self, 200, {"ok": True, "notes_out": notes_path})
                return

            # Dynamically register/update a song: POST /api/register
            if path == "/api/register":
                try:
                    body = json.loads(raw.decode("utf-8"))
                    entry = register_song_entry(
                        midi=body.get("midi"),
                        slug=body.get("slug"),
                        title=body.get("title"),
                        beat_grid=body.get("beat_grid"),
                        ly=body.get("ly"),
                        stems_dir=body.get("stems_dir"),
                        mix=body.get("mix"),
                        notes_out=body.get("notes_out"),
                        click_midi_out=body.get("click_midi_out"),
                        registry_path=registry_path,
                    )
                    url = f"http://127.0.0.1:{port}/song/{urllib.parse.quote(entry['slug'], safe='')}"
                    send_json(self, 200, {"ok": True, "slug": entry["slug"], "url": url, "entry": entry})
                except Exception as exc:
                    send_json(self, 400, {"ok": False, "error": str(exc)})
                return

            self.send_error(404)

        def do_DELETE(self):
            path = urllib.parse.urlparse(self.path).path
            m_song = re.match(r"^/api/song/([^/]+)$", path)
            if m_song:
                slug = urllib.parse.unquote(m_song.group(1))
                removed = unregister_song_entry(slug, registry_path)
                send_json(self, 200 if removed else 404, {"ok": removed, "slug": slug})
                return
            self.send_error(404)

    class ThreadingHTTPServerV6(ThreadingHTTPServer):
        address_family = socket.AF_INET6

    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServerV6.allow_reuse_address = True
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    try:
        server_v6 = ThreadingHTTPServerV6(("::1", port), Handler)
        threading.Thread(target=server_v6.serve_forever, daemon=True).start()
    except OSError:
        pass
    reg = load_registry(registry_path)
    print(f"MIDI QC Studio (Multi-Song) running at http://127.0.0.1:{port}/ (and http://localhost:{port}/)", flush=True)
    print(f"Registry: {registry_path} ({len(reg['songs'])} song(s) loaded)", flush=True)
    for slug, entry in reg["songs"].items():
        print(f"  - {entry.get('title')}: http://127.0.0.1:{port}/song/{slug}", flush=True)
    server.serve_forever()


def main():
    ap = argparse.ArgumentParser(description="Interactive Multi-Song MIDI + Audio + Karaoke QC Studio")
    ap.add_argument("midi_pos", nargs="?", help="Optional positional path to score .midi file")
    ap.add_argument("--midi", dest="midi_opt", help="Path to score .midi file")
    ap.add_argument("--slug", help="URL slug for this song (e.g., suddenly_i_knew)")
    ap.add_argument("--title", help="Display title for the song")
    ap.add_argument("--beat-grid", help="Path to beat_grid.json")
    ap.add_argument("--ly", help="Path to .ly file (for sections, chords, and karaoke lyrics)")
    ap.add_argument("--stems-dir", help="Directory with extracted stems (prefer uncompressed .wav)")
    ap.add_argument("--mix", help="Path to full mix audio (.mp3/.wav)")
    ap.add_argument("--click-midi-out", help="Output path for click-augmented MIDI")
    ap.add_argument("--notes-out", help="JSON path to persist user QC flags (default: _work/<slug>/user_qc_notes.json)")
    ap.add_argument("--registry", default=DEFAULT_REGISTRY_PATH, help="Shared registry JSON path")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--serve", action="store_true", help="Start the shared multi-song server")
    ap.add_argument("--register", action="store_true", help="Register/update song in registry and exit (no server start)")
    ap.add_argument("--list", action="store_true", help="List all registered songs and their URLs")
    ap.add_argument("--unregister", metavar="SLUG", help="Remove a song slug from the registry (keeps files on disk)")
    args = ap.parse_args()

    midi_path = args.midi_opt or args.midi_pos

    if args.list:
        reg = load_registry(args.registry)
        if not reg["songs"]:
            print("No songs registered in", args.registry)
            return
        for slug, entry in reg["songs"].items():
            notes = load_song_notes(entry)
            open_cnt = sum(1 for n in notes if n.get("status") != "fixed")
            print(f"{slug:32s} | {entry.get('title', ''):32s} | {open_cnt} open | http://127.0.0.1:{args.port}/song/{slug}")
        return

    if args.unregister:
        ok = unregister_song_entry(args.unregister, args.registry)
        print(f"Unregistered '{args.unregister}'" if ok else f"Slug '{args.unregister}' not found")
        return

    registered_entry = None
    if midi_path:
        registered_entry = register_song_entry(
            midi=midi_path,
            slug=args.slug,
            title=args.title,
            beat_grid=args.beat_grid,
            ly=args.ly,
            stems_dir=args.stems_dir,
            mix=args.mix,
            notes_out=args.notes_out,
            click_midi_out=args.click_midi_out,
            registry_path=args.registry,
        )
        # Pre-export click MIDI immediately
        if os.path.exists(registered_entry["midi"]):
            parse_midi_and_add_click(
                registered_entry["midi"],
                registered_entry["click_midi_out"],
                registered_entry["beat_grid"],
                registered_entry["ly"],
            )
        url = f"http://127.0.0.1:{args.port}/song/{urllib.parse.quote(registered_entry['slug'], safe='')}"
        print(f"Registered: {registered_entry['title']} ({registered_entry['slug']})")
        print(f"Direct URL: {url}")
        print(f"QC Notes:   {registered_entry['notes_out']}")

        if args.register:
            if not is_server_running(args.port):
                print(f"Note: QC Studio server is not running on port {args.port}. Start it with:")
                print(f"  uv run --with mido python3 scripts/qc_midi_player.py --serve --port {args.port}")
            return

        if not args.serve and is_server_running(args.port):
            print(f"QC Studio server is already running on port {args.port} — open the Direct URL above!")
            return

    if args.serve or midi_path or not (args.register or args.list or args.unregister):
        run_server(args.port, args.registry)


if __name__ == "__main__":
    main()
