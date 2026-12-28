#!/usr/bin/env python3
"""Local piano-roll editor for the shared MIDI QC song registry."""
import argparse
import colorsys
from array import array
from collections import defaultdict, deque
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import html
import mimetypes
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from urllib.parse import quote, unquote, urlsplit

import mido

from lyric_timing_qc import score_words
from qc_midi_player import load_registry, discover_audio_for_song, parse_ly_metadata, _fmt_ly_chord, WORKSPACE_ROOT

ASSETS = Path(__file__).with_name("piano_roll")
WORK = Path(WORKSPACE_ROOT, "_work")
LOCK = threading.Lock()
COLORS = ["#e7b16d", "#5de1ca", "#f492b5", "#a69bff", "#79b9ff", "#b7d884",
          "#ff977f", "#dec4ff", "#7bd4f4", "#f4d96a", "#8fddac", "#fbada6"]


def track_role(name, channel):
    if channel == 9 or re.search(r"drum|percussion|spoken|rhythm|click", name, re.I):
        return "rhythm"
    if re.search(r"vocal|lead|choir|backing", name, re.I):
        return "vocal"
    return "instrument"


def track_color(index):
    if index < len(COLORS):
        return COLORS[index]
    rgb = colorsys.hls_to_rgb((index * 0.61803398875) % 1, 0.69, 0.75)
    return "#" + "".join(f"{round(channel * 255):02x}" for channel in rgb)


def read_midi(source):
    midi = mido.MidiFile(file=BytesIO(source))
    tracks = []
    bindings = {}
    signatures = {}
    tempos = {0: 500000}
    length = 0
    for index, track in enumerate(midi.tracks):
        tick = 0
        active = defaultdict(deque)
        groups = defaultdict(list)
        performance = defaultdict(list)
        rpn = defaultdict(lambda: [127, 127])
        bend_range = defaultdict(lambda: [2, 0])
        for position, msg in enumerate(track):
            tick += msg.time
            if msg.type == "time_signature":
                signatures[tick] = msg.numerator * 4 / msg.denominator
            if msg.type == "set_tempo":
                tempos[tick] = msg.tempo
            if msg.type == "pitchwheel":
                semitones, cents = bend_range[msg.channel]
                performance[msg.channel].append(dict(tick=tick, kind="bend", value=msg.pitch,
                                                       semitones=round(msg.pitch / 8192 * (semitones + cents / 100), 4)))
            elif msg.type == "control_change":
                if msg.control in (7, 10, 11):
                    names = {7: "volume", 10: "pan", 11: "expression"}
                    performance[msg.channel].append(dict(tick=tick, kind=names[msg.control], value=msg.value))
                elif msg.control in (101, 100):
                    rpn[msg.channel][101-msg.control] = msg.value
                elif msg.control in (6, 38) and rpn[msg.channel] == [0, 0]:
                    bend_range[msg.channel][int(msg.control == 38)] = msg.value
            if msg.type == "note_on" and msg.velocity:
                active[msg.channel, msg.note].append((tick, position, msg.velocity))
            elif msg.type in ("note_on", "note_off") and active[msg.channel, msg.note]:
                start, onset, velocity = active[msg.channel, msg.note].popleft()
                if tick <= start:
                    continue
                note_id = f"{index}:{onset}"
                role = track_role(track.name, msg.channel)
                groups[role, msg.channel].append(dict(id=note_id, start=start, end=tick,
                                                     pitch=msg.note, velocity=velocity))
                bindings[note_id] = (index, onset, position)
                length = max(length, tick)
        for (role, channel), notes in groups.items():
            raw_name = track.name
            short = raw_name.split(":", 1)[0].lower()
            name = {"vocal": "Lead vocal", "leadvocal": "Lead vocal", "lead": "Lead vocal",
                    "backing": "Backing vocals", "right": "Piano right hand",
                    "left": "Piano left hand"}.get(short, raw_name.rstrip(":"))
            if not name:
                name = "Guitar chords" if index == 1 else f"Track {index + 1}"
            if len(groups) > 1:
                name += f" · Ch {channel + 1}"
            tracks.append(dict(id=f"{index}:{channel}", label=name, role=role, channel=channel,
                               color=track_color(len(tracks) + 1), performance=performance[channel],
                               notes=sorted(notes, key=lambda n: (n["start"], n["pitch"]))))
    return midi, tracks, bindings, signatures, tempos, length


@lru_cache(maxsize=16)
def lyric_events(filename, modified, part):
    try:
        return [(text, beat, i < len(word.syllables) - 1)
                for word in score_words(Path(filename), part)
                for i, (text, beat) in enumerate(zip(word.syllables, word.beats))]
    except (OSError, ValueError):
        return None


def lily_measures(block, bar_count):
    if not block:
        return ()
    music = re.sub(r'\\bar\s*"[^"]*"', "", block[1])
    parts = music.split("|")
    if len(parts) == bar_count + 1 and not parts[-1].strip():
        return enumerate(parts[:-1], 1)
    return ()


def score_navigation(ly_path, bar_count):
    if not ly_path.is_file():
        return {}, {}, {}
    sections, chords, _, _ = parse_ly_metadata(str(ly_path))
    source = re.sub(r"%[^\n]*", "", ly_path.read_text())
    melody = re.search(r"\bvocalMelody\s*=\s*\{(.*?)\n\}", source, re.S)
    chord_block = re.search(r"\b(?:chordNames|chordsPart)\s*=\s*\\chordmode\s*\{(.*?)\n\}", source, re.S)

    for bar, measure in lily_measures(melody, bar_count):
        mark = re.search(r'\\(?:secMark\s*|mark\s+\\markup[^"\n]*)"([^"]+)"', measure)
        if mark:
            sections[bar] = mark[1]
    for bar, measure in lily_measures(chord_block, bar_count):
        names = "  ".join(name for token in measure.split() if (name := _fmt_ly_chord(token)))
        if names:
            chords[bar] = names
    patterns = {
        "Lead vocal": "vocalMelody|vocalNotes",
        "Backing vocals": "backingMelody|backingVoice",
        "Piano right hand": "pianoRH|pianoRight",
        "Piano left hand": "pianoLH|pianoLeft",
    }
    cues = {}
    notation = re.compile(r"\\(p{1,5}|f{1,5}|mp|mf|sfz|sfp|fp|rfz|sf|cresc|decresc|dim|glissando)(?![A-Za-z])|\\([<>!])")
    for label, variables in patterns.items():
        block = re.search(rf"\b(?:{variables})\s*=\s*\{{(.*?)\n\}}", source, re.S)
        events = []
        for bar, measure in lily_measures(block, bar_count):
            for match in notation.finditer(re.sub(r'"[^"]*"', '', measure)):
                events.append(dict(bar=bar, mark=match[1] or match[2]))
        if events:
            cues[label] = events
    return sections, chords, cues


def make_score(entry):
    midi_path = Path(entry["midi"])
    source = midi_path.read_bytes()
    midi, tracks, bindings, signatures, tempos, length = read_midi(source)
    tpb = midi.ticks_per_beat
    grid_path = Path(entry.get("beat_grid") or "")
    grid_data = json.loads(grid_path.read_text()) if grid_path.is_file() else {}
    bar_starts = [0]
    signatures.setdefault(0, 4)
    pickup = float(grid_data.get("pickup_beats") or 0)
    while bar_starts[-1] < length or len(bar_starts) == 1:
        start = bar_starts[-1]
        beats = signatures[max(tick for tick in signatures if tick <= start)]
        end = start + round(tpb * (pickup if start == 0 and 0 < pickup < beats else beats))
        bar_starts.append(min((tick for tick in signatures if start < tick < end), default=end))
    length = bar_starts[-1]
    clicks = [tick for start, end in zip(bar_starts, bar_starts[1:]) for tick in range(start, end, tpb)]
    tracks.insert(0, dict(id="click", label="Metronome", role="click", color=COLORS[0],
                          notes=[dict(id=f"click:{tick}", start=tick, end=tick + max(1, tpb // 10),
                                      pitch=76 if tick in bar_starts else 77, velocity=90)
                                 for tick in clicks]))
    lyrics = []
    warning = ""
    ly_path = Path(entry.get("ly") or "")
    if ly_path.is_file():
        vocals = [t for t in tracks if t["role"] == "vocal"]
        for part, backing in (("vocalLyrics", False), ("backingLyrics", True)):
            track = next((t for t in vocals if ("backing" in t["label"].lower() or
                                               "choir" in t["label"].lower()) == backing), None)
            if not track:
                continue
            events = lyric_events(str(ly_path), ly_path.stat().st_mtime_ns, part)
            if events is None and not backing:
                warning = "Lead syllables use the QC Studio’s score mapping."
                _, _, tokens, syllable_starts = parse_ly_metadata(str(ly_path))
                starts = [n["start"] / tpb for i, n in enumerate(track["notes"])
                          if i >= len(syllable_starts) or syllable_starts[i]]
                events = [(token["text"], beat, token["join_next"]) for token, beat in zip(tokens, starts)]
            if events is None:
                warning += " Backing syllables could not be mapped."
                continue
            by_tick = {n["start"]: n["id"] for n in track["notes"]}
            for i, (word, beat, hyphen) in enumerate(events):
                tick = round(beat * tpb)
                match = next((by_tick.get(tick + delta) for delta in (0, -1, 1)
                              if tick + delta in by_tick), None)
                lyrics.append(dict(id=f"{part}:{i}", track=track["id"], note=match,
                                   tick=tick, text=word, hyphen=hyphen))
    _, stems = audio_for(entry)
    sections, chords, cues = score_navigation(ly_path, len(bar_starts) - 1)
    for track in tracks:
        track["notation"] = cues.get(track["label"].split(" · ")[0], [])
    fingerprint = sha256(source + (ly_path.read_bytes() if ly_path.is_file() else b"") +
                         (grid_path.read_bytes() if grid_path.is_file() else b"")).hexdigest()
    score = dict(title=entry["title"], fingerprint=fingerprint, tpb=tpb, length=length,
                 bars=bar_starts, tempos=sorted(tempos.items()), tracks=tracks, lyrics=lyrics,
                 beat_times=grid_data.get("beat_times_seconds") or [], audio=stems,
                 lyric_warning=warning.strip(), sections=sections, chords=chords)
    return score, midi, bindings


def audio_for(entry):
    paths, files = discover_audio_for_song(entry)
    stem_dir = Path(entry.get("stems_dir") or "")
    if stem_dir.is_dir() and entry.get("stems_dir"):
        parent_mix = stem_dir.parent / "mix.wav"
        if parent_mix.is_file() and "mix" in paths:
            paths["mix"] = str(parent_mix)
        represented = {Path(p).stem.casefold() for p in paths.values()}
        for path in sorted(stem_dir.iterdir(), key=lambda path: (path.suffix != ".wav", path.name)):
            if path.suffix.lower() not in (".wav", ".mp3", ".m4a", ".flac"):
                continue
            stem = re.sub(r"^\d+\s+", "", path.stem)
            if (stem.casefold() in represented or path.stem.casefold() in represented
                    or re.match(r"^0 lead vocals$", path.stem, re.I) and "vocals" in paths):
                continue
            represented.update((stem.casefold(), path.stem.casefold()))
            key = f"stem-{len(paths)}"
            paths[key] = str(path)
            files.append(dict(id=f"audio_{key}", label=stem))
    labels = {"vocals": "Lead vocals", "backing": "Backing vocals", "piano": "Piano / keyboard"}
    stems = []
    for item in files:
        key = item["id"].removeprefix("audio_")
        stems.append(dict(key=key, label=labels.get(key, item["label"].replace("Original ", "").split(" (")[0])))
    return paths, stems


@lru_cache(maxsize=48)
def waveform(path, modified):
    # Keep the envelope at 200 frames/sec so attacks stay visible at high zoom.
    run = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-ac", "1",
                          "-ar", "8000", "-f", "s16le", "-"], capture_output=True,
                         timeout=90, check=True)
    samples = array("h", run.stdout)
    peaks = [[round(min(group) / 32768, 3), round(max(group) / 32768, 3)]
             for start in range(0, len(samples), 40) if (group := samples[start:start + 40])]
    return dict(rate=200, peaks=peaks)


def seekable_audio(path, slug, key):
    if Path(path).suffix.lower() not in (".mp3", ".m4a"):
        return path
    source = Path(path).stat()
    cache = WORK / slug / "piano_roll_audio"
    cache.mkdir(parents=True, exist_ok=True)
    output = cache / f"{key}-{source.st_mtime_ns}-{source.st_size}.wav"
    if output.is_file():
        return output
    with tempfile.NamedTemporaryFile(dir=cache, suffix=".wav", delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path,
                        "-c:a", "pcm_s16le", temporary], timeout=120, check=True)
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)
    return output


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        try:
            json.dump(value, tmp, ensure_ascii=False, indent=2, allow_nan=False)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def draft_path(entry):
    return WORK / entry["slug"] / "piano_roll_draft.json"


def load_draft(entry):
    path = draft_path(entry)
    return json.loads(path.read_text()) if path.is_file() else None


def validate_draft(data, score):
    if data.get("fingerprint") != score["fingerprint"]:
        raise ValueError("The source score changed. Reload before editing.")
    tracks = {t["id"]: t for t in score["tracks"] if t["role"] != "click"}
    originals = {n["id"]: (t, n) for t in tracks.values() for n in t["notes"]}
    changes, added, lyrics = (data.get(key, {}) for key in ("changes", "added", "lyrics"))
    if not all(isinstance(value, dict) for value in (changes, added, lyrics)):
        raise ValueError("Invalid draft format.")
    if not changes.keys() <= originals.keys() or added.keys() & originals.keys():
        raise ValueError("Invalid note identifier.")
    for note_id, note in (changes | added).items():
        if note is None and note_id in originals:
            continue
        track = originals[note_id][0] if note_id in originals else tracks.get(note.get("track"))
        if track is None or not all(type(note.get(k)) is int for k in ("start", "end", "pitch")):
            raise ValueError("Invalid note data.")
        if not 0 <= note["start"] < note["end"] <= score["length"] or not 0 <= note["pitch"] <= 127:
            raise ValueError("A note falls outside the score.")
    lyric_ids = {lyric["id"]: lyric for lyric in score["lyrics"]}
    if not lyrics.keys() <= lyric_ids.keys():
        raise ValueError("Invalid syllable identifier.")
    for lyric_id, note_id in lyrics.items():
        if note_id is None:
            continue
        lyric = lyric_ids[lyric_id]
        target = originals[note_id][0]["id"] if note_id in originals else added.get(note_id, {}).get("track")
        if target != lyric["track"] or (note_id in changes and changes[note_id] is None):
            raise ValueError("A syllable target must be a surviving note in the same voice.")
    return dict(fingerprint=score["fingerprint"], changes=changes, added=added, lyrics=lyrics)


def export_midi(draft, midi, bindings):
    edits = defaultdict(dict)
    inserts = defaultdict(list)
    for note_id, note in draft["changes"].items():
        track, onset, release = bindings[note_id]
        edits[track][onset] = (note, False)
        edits[track][release] = (note, True)
    for note in draft["added"].values():
        track, channel = map(int, note["track"].split(":"))
        inserts[track].append((note, channel))
    for index in edits.keys() | inserts.keys():
        events, tick = [], 0
        for position, msg in enumerate(midi.tracks[index]):
            tick += msg.time
            if msg.type == "end_of_track":
                continue
            edit = edits[index].get(position)
            if edit is None:
                priority = 1 if msg.type == "note_off" or (msg.type == "note_on" and not msg.velocity) else 2
                events.append((tick, priority, msg))
            elif edit[0] is not None:
                note, release = edit
                events.append((note["end" if release else "start"], 1 if release else 2,
                               msg.copy(note=note["pitch"])))
        for note, channel in inserts[index]:
            events.append((note["start"], 2, mido.Message("note_on", channel=channel, note=note["pitch"], velocity=80)))
            events.append((note["end"], 1, mido.Message("note_off", channel=channel, note=note["pitch"])))
        previous = 0
        output = mido.MidiTrack()
        for time, _, msg in sorted(events, key=lambda event: event[:2]):
            output.append(msg.copy(time=time - previous))
            previous = time
        output.append(mido.MetaMessage("end_of_track", time=max(0, tick - previous)))
        midi.tracks[index] = output
    result = BytesIO()
    midi.save(file=result)
    return result.getvalue()


def load_flags(entry):
    path = Path(entry["notes_out"])
    notes = json.loads(path.read_text()) if path.is_file() else []
    if not isinstance(notes, list):
        raise ValueError("The QC flags file must contain a list.")
    return notes


def add_flag(entry, score, body):
    from bisect import bisect_right
    import datetime
    import time

    start, end = body["start"], body["end"]
    if not 0 <= start <= end < score["length"]:
        raise ValueError("Select a region inside the score.")
    categories = [c for c in ("Off Beat", "Off Pitch", "Pitch & Timing", "Words Off", "Chord Wrong", "Piano Off", "Dynamics", "Pitch slide")
                  if c in body["categories"]]
    note = body["note"].strip()
    if not note and not categories:
        raise ValueError("Choose an issue or enter a comment.")
    active = set(body["active"])
    levels = {key: max(0, min(100, value)) for key, value in body.get("levels", {}).items()
              if type(value) is int}
    labels = {track["id"]: track["label"] for track in score["tracks"]}
    labels.update({f"audio:{stem['key']}": stem["label"] for stem in score["audio"]})
    now = datetime.datetime.now(datetime.timezone.utc)
    flags = load_flags(entry)
    flag = dict(id=max(time.time_ns() // 1_000_000, max((f["id"] for f in flags
                 if type(f.get("id")) is int), default=0) + 1),
                start_bar=bisect_right(score["bars"], start), end_bar=bisect_right(score["bars"], end),
                start_beat=start / score["tpb"], end_beat=end / score["tpb"],
                start_tick=start, end_tick=end, categories=categories, note=html.escape(note[:4000]), comment=note[:4000],
                active_tracks=[f"{html.escape(label)} ({levels.get(key,100)}%)" for key, label in labels.items() if key in active],
                focus_track=labels.get(body.get("focus")) or ("Guitar chords" if body.get("focus") == "chords" else None), review_requested=bool(body.get("review")),
                source="piano_roll", status="open", timestamp=now.isoformat(), history=[],
                score_fingerprint=score["fingerprint"])
    flags.append(flag)
    atomic_json(Path(entry["notes_out"]), flags)
    return flag


def update_flag(entry, body):
    action = body["action"]
    labels = {"close": "closed", "delete": "moved to Deleted",
              "reopen": "reopened", "restore": "restored"}
    if action not in labels:
        raise ValueError("Unknown flag action.")
    flags = load_flags(entry)
    flag = next((flag for flag in flags if flag.get("id") == body["id"]), None)
    if flag is None:
        raise ValueError("The flag no longer exists. Reload the recording.")
    deleted = flag.get("piano_roll_disposition") == "deleted"
    if action == "restore":
        if not deleted:
            return flags
        flag["status"] = flag.pop("piano_roll_previous_status", "open")
        del flag["piano_roll_disposition"]
    elif action == "delete":
        if deleted:
            return flags
        flag["piano_roll_previous_status"] = flag.get("status", "open")
        flag["piano_roll_disposition"] = "deleted"
        flag["status"] = "fixed"
    elif deleted:
        raise ValueError("Restore this flag before changing its status.")
    else:
        status = "fixed" if action == "close" else "open"
        if flag.get("status", "open") == status:
            return flags
        flag["status"] = status
    flag.setdefault("history", []).append({
        "time": datetime.now().astimezone().isoformat(timespec="minutes"),
        "action": labels[action],
    })
    atomic_json(Path(entry["notes_out"]), flags)
    return flags


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime="application/json", status=200, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def json(self, body, status=200):
        self.reply(json.dumps(body, ensure_ascii=False).encode(), status=status)

    def audio(self, path):
        size = os.path.getsize(path)
        start, end = 0, size - 1
        header = self.headers.get("Range")
        if header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
            if not match or not any(match.groups()):
                self.send_error(416)
                return
            first, last = match.groups()
            start = int(first) if first else max(0, size - int(last))
            end = min(end, int(last)) if first and last else end
            if not 0 <= start <= end < size:
                self.send_error(416)
                return
        self.send_response(206 if header else 200)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if header:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as audio:
            audio.seek(start)
            left = end - start + 1
            while left:
                chunk = audio.read(min(left, 128 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def route(self, writing=False):
        path = urlsplit(self.path).path
        registry = load_registry(self.server.registry)["songs"]
        if not writing:
            asset = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}.get(path)
            if asset:
                self.reply((ASSETS / asset).read_bytes(), mimetypes.guess_type(asset)[0])
                return
            if re.fullmatch(r"/song/[^/]+/?", path):
                self.reply((ASSETS / "index.html").read_bytes(), "text/html")
                return
            if path == "/api/songs":
                self.json([dict(slug=slug, title=entry["title"]) for slug, entry in registry.items()])
                return
        match = re.fullmatch(r"/api/song/([^/]+)/(score|draft|flags(?:/state)?|export|wave/[^/]+|audio/[^/]+)", path)
        if not match or not (entry := registry.get(unquote(match[1]))):
            self.json(dict(error="Song or endpoint could not be found."), 404)
            return
        action = match[2]
        if not writing and action.startswith(("wave/", "audio/")):
            kind, key = action.split("/")
            source = audio_for(entry)[0].get(key)
            if not source:
                self.json(dict(error="Audio lane could not be found."), 404)
            elif kind == "audio":
                self.audio(seekable_audio(source, entry["slug"], key))
            else:
                self.json(waveform(source, os.stat(source).st_mtime_ns))
            return
        if writing:
            length = int(self.headers.get("Content-Length", 0))
            origin = self.headers.get("Origin")
            if not 0 < length <= 3_000_000 or self.headers.get_content_type() != "application/json":
                self.json(dict(error="Expected a JSON request."), 400)
                return
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                self.json(dict(error="Open the editor directly to save."), 403)
                return
            body = json.loads(self.rfile.read(length))
            if action == "flags/state":
                with LOCK:
                    self.json(update_flag(entry, body))
                return
        score, midi, bindings = make_score(entry)
        if not writing and action == "score":
            saved = load_draft(entry)
            self.json(dict(**score, draft=saved if saved and saved["fingerprint"] == score["fingerprint"] else None,
                           stale_draft=bool(saved and saved["fingerprint"] != score["fingerprint"]),
                           flags=load_flags(entry)))
        elif writing and action == "flags":
            with LOCK:
                self.json(add_flag(entry, score, body))
        elif writing and action == "export":
            draft = validate_draft(body, score)
            self.reply(export_midi(draft, midi, bindings), "audio/midi",
                       filename=f"{quote(entry['slug'], safe='')}_piano_roll.mid")
        elif writing and action == "draft":
            draft = validate_draft(body, score)
            with LOCK:
                previous = load_draft(entry)
                current = previous["revision"] if previous and previous["fingerprint"] == score["fingerprint"] else 0
                if body.get("revision") != current:
                    self.json(dict(error="Another tab saved this draft. Export your edits before reloading."), 409)
                    return
                draft["revision"] = current + 1
                if previous and not current:
                    atomic_json(draft_path(entry).with_name(f"piano_roll_draft_{previous['fingerprint'][:12]}.json"),
                                previous)
                atomic_json(draft_path(entry), draft)
                self.json(dict(revision=draft["revision"]))
        else:
            self.json(dict(error="Unsupported action."), 405)

    def dispatch(self, writing=False):
        try:
            self.route(writing)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self.json(dict(error=str(exc)), 400)
        except (OSError, subprocess.SubprocessError) as exc:
            self.json(dict(error=str(exc)), 500)

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(writing=True)


def main():
    from qc_midi_player import DEFAULT_REGISTRY_PATH

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--registry", default=DEFAULT_REGISTRY_PATH)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.registry = args.registry
        print(f"Piano Roll QC · http://127.0.0.1:{args.port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
