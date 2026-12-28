#!/usr/bin/env python3
"""Pure-Python WAV slicing, waveform extraction, Standard MIDI I/O, and MIR note scoring.

Runs on Python 3 standard library with zero external dependencies so the MIDI Dojo
web server launches instantaneously from any Python 3 installation.
"""
from __future__ import annotations

from collections import defaultdict, deque
from functools import lru_cache
import hashlib
from io import BytesIO
import math
from pathlib import Path
import struct
import wave

PITCH_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
ONSET_TOLERANCE_MS = 50.0
OFFSET_RATIO = 0.20
OFFSET_MIN_TOLERANCE_MS = 50.0


def pitch_name(pitch: int) -> str:
    return f"{PITCH_NAMES[pitch % 12]}{pitch // 12 - 1}"


@lru_cache(maxsize=64)
def file_sha256(path_str: str) -> str:
    h = hashlib.sha256()
    with open(path_str, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _parse_wav_header(path: Path) -> dict:
    """Parse WAV RIFF header supporting PCM (16/24/32-bit) and IEEE Float (32-bit)."""
    with path.open("rb") as f:
        riff = f.read(12)
        if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
            raise ValueError(f"Not a valid WAV file: {path}")
        fmt_info = None
        data_offset = None
        data_size = None
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            chunk_id, chunk_size = struct.unpack("<4sI", hdr)
            if chunk_id == b"fmt ":
                fmt_data = f.read(chunk_size)
                audio_fmt, channels, sample_rate, _byte_rate, block_align, bits = struct.unpack(
                    "<HHIIHH", fmt_data[:16]
                )
                # Handle WAVE_FORMAT_EXTENSIBLE (0xFFFE)
                if audio_fmt == 0xFFFE and len(fmt_data) >= 40:
                    subformat = struct.unpack("<H", fmt_data[24:26])[0]
                    audio_fmt = subformat
                fmt_info = dict(
                    audio_fmt=audio_fmt,
                    channels=channels,
                    sample_rate=sample_rate,
                    block_align=block_align,
                    bits=bits,
                )
            elif chunk_id == b"data":
                data_offset = f.tell()
                data_size = chunk_size
                break
            else:
                f.seek(chunk_size, 1)
            if chunk_size % 2 == 1:
                f.seek(1, 1)
    if fmt_info is None or data_offset is None or data_size is None:
        raise ValueError(f"Incomplete WAV chunks in {path}")
    total_frames = data_size // fmt_info["block_align"]
    fmt_info.update(data_offset=data_offset, data_size=data_size, total_frames=total_frames)
    return fmt_info


def get_wav_info(path: Path) -> dict:
    info = _parse_wav_header(path)
    return {
        "sample_rate": info["sample_rate"],
        "channels": info["channels"],
        "bits": info["bits"],
        "total_frames": info["total_frames"],
        "duration_s": round(info["total_frames"] / info["sample_rate"], 3),
    }


def _decode_frames_to_int16_mono_and_orig(raw: bytes, info: dict) -> tuple[bytes, list[int]]:
    """Return (16-bit mono PCM bytes, list of mono int16 samples)."""
    audio_fmt = info["audio_fmt"]
    ch = info["channels"]
    bits = info["bits"]
    n_frames = len(raw) // info["block_align"]
    mono: list[int] = [0] * n_frames

    if audio_fmt == 1 and bits == 16:
        samples = struct.unpack(f"<{n_frames * ch}h", raw)
        if ch == 1:
            mono = list(samples)
        elif ch == 2:
            for i in range(n_frames):
                mono[i] = (samples[2 * i] + samples[2 * i + 1]) >> 1
        else:
            for i in range(n_frames):
                mono[i] = sum(samples[i * ch : (i + 1) * ch]) // ch
    elif audio_fmt == 1 and bits == 24:
        step = 3 * ch
        for i in range(n_frames):
            acc = 0
            base = i * step
            for c in range(ch):
                o = base + c * 3
                val = raw[o] | (raw[o + 1] << 8) | (raw[o + 2] << 16)
                if val & 0x800000:
                    val -= 0x1000000
                acc += val >> 8
            mono[i] = max(-32768, min(32767, acc // ch))
    elif audio_fmt == 1 and bits == 32:
        samples = struct.unpack(f"<{n_frames * ch}i", raw)
        for i in range(n_frames):
            acc = sum(samples[i * ch : (i + 1) * ch]) // ch
            mono[i] = max(-32768, min(32767, acc >> 16))
    elif audio_fmt == 3 and bits == 32:
        samples = struct.unpack(f"<{n_frames * ch}f", raw)
        for i in range(n_frames):
            acc = sum(samples[i * ch : (i + 1) * ch]) / ch
            mono[i] = max(-32768, min(32767, int(round(acc * 32767.0))))
    else:
        raise ValueError(f"Unsupported WAV format={audio_fmt}, bits={bits}")

    mono_bytes = struct.pack(f"<{n_frames}h", *mono)
    return mono_bytes, mono


def _wrap_wav(pcm_bytes: bytes, channels: int, sampwidth: int, sample_rate: int) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sampwidth)
        w.setframerate(sample_rate)
        w.writeframes(pcm_bytes)
    return buf.getvalue()


def slice_wav(path: Path, start_s: float, end_s: float, waveform_bins: int = 640) -> dict:
    """Slice a WAV file and return metadata, mono WAV bytes, original WAV bytes, and waveform peaks."""
    info = _parse_wav_header(path)
    rate = info["sample_rate"]
    start_sample = max(0, round(start_s * rate))
    end_sample = min(info["total_frames"], round(end_s * rate))
    if end_sample <= start_sample:
        raise ValueError(f"Invalid slice range {start_s:.3f}–{end_s:.3f} s for {path.name}")

    n_frames = end_sample - start_sample
    block_align = info["block_align"]
    with path.open("rb") as f:
        f.seek(info["data_offset"] + start_sample * block_align)
        raw = f.read(n_frames * block_align)

    mono_pcm, mono_samples = _decode_frames_to_int16_mono_and_orig(raw, info)
    mono_wav = _wrap_wav(mono_pcm, 1, 2, rate)

    # Preserve original channels/sample rate as 16-bit PCM WAV for reference export
    if info["audio_fmt"] == 1 and info["bits"] == 16:
        orig_wav = _wrap_wav(raw, info["channels"], 2, rate)
    else:
        orig_wav = mono_wav

    # Downsample waveform to peak & RMS bins for crisp canvas visualization
    bins = min(waveform_bins, max(64, n_frames))
    peaks = []
    rms_vals = []
    step = n_frames / bins
    global_peak = 1.0
    for i in range(bins):
        a = int(i * step)
        b = max(a + 1, int((i + 1) * step))
        seg = mono_samples[a:b]
        pk = max((abs(s) for s in seg), default=0) / 32768.0
        rms = math.sqrt(sum(s * s for s in seg) / max(1, len(seg))) / 32768.0
        peaks.append(pk)
        rms_vals.append(rms)
        if pk > global_peak:
            global_peak = pk
    # Normalize softly so quiet stems remain clearly visible
    scale = 1.0 / max(0.08, max(peaks, default=0.08))
    norm_peaks = [round(min(1.0, p * scale), 3) for p in peaks]
    norm_rms = [round(min(1.0, r * scale), 3) for r in rms_vals]

    duration_ms = round((end_sample - start_sample) * 1000 / rate)
    return {
        "source_sha256": file_sha256(str(path.resolve())),
        "sample_rate": rate,
        "channels": info["channels"],
        "start_sample": start_sample,
        "end_sample": end_sample,
        "duration_ms": duration_ms,
        "mono_wav": mono_wav,
        "orig_wav": orig_wav,
        "waveform_peaks": norm_peaks,
        "waveform_rms": norm_rms,
    }


# ---------------------------------------------------------------------------
# Pure-Python Standard MIDI File (SMF) reader & writer
# ---------------------------------------------------------------------------

def _read_vlq(data: bytes, pos: int) -> tuple[int, int]:
    val = 0
    while True:
        b = data[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            return val, pos


def _write_vlq(val: int) -> bytes:
    if val < 0:
        val = 0
    out = [val & 0x7F]
    val >>= 7
    while val:
        out.append((val & 0x7F) | 0x80)
        val >>= 7
    return bytes(reversed(out))


def read_midi_notes(path: Path, start_s: float | None = None, end_s: float | None = None) -> list[dict]:
    """Read non-drum notes from a Standard MIDI File, optionally sliced to [start_s, end_s]."""
    raw = path.read_bytes()
    if len(raw) < 14 or raw[:4] != b"MThd":
        raise ValueError(f"Not a Standard MIDI file: {path}")
    _hdr_len, _fmt, num_tracks, division = struct.unpack(">IHHH", raw[4:14])
    if division & 0x8000:
        raise ValueError("SMPTE time division MIDI files are not supported.")
    ticks_per_beat = division

    pos = 8 + _hdr_len
    tempo_events: list[tuple[int, int]] = [(0, 500000)]  # (tick, us_per_beat)
    raw_notes: list[tuple[int, int, int, int]] = []  # (start_tick, end_tick, pitch, velocity)

    for _ in range(num_tracks):
        if pos + 8 > len(raw) or raw[pos : pos + 4] != b"MTrk":
            break
        trk_len = struct.unpack(">I", raw[pos + 4 : pos + 8])[0]
        trk_start = pos + 8
        trk_end = min(len(raw), trk_start + trk_len)
        pos = trk_end

        p = trk_start
        tick = 0
        running_status = 0
        active: dict[tuple[int, int], deque[tuple[int, int]]] = defaultdict(deque)

        while p < trk_end:
            delta, p = _read_vlq(raw, p)
            tick += delta
            if p >= trk_end:
                break
            status = raw[p]
            if status & 0x80:
                p += 1
                if status < 0xF0:
                    running_status = status
            else:
                status = running_status

            if status == 0xFF:  # Meta event
                if p >= trk_end:
                    break
                meta_type = raw[p]
                p += 1
                meta_len, p = _read_vlq(raw, p)
                meta_data = raw[p : p + meta_len]
                p += meta_len
                if meta_type == 0x51 and len(meta_data) == 3:
                    us_per_beat = (meta_data[0] << 16) | (meta_data[1] << 8) | meta_data[2]
                    tempo_events.append((tick, us_per_beat))
            elif status in (0xF0, 0xF7):  # SysEx
                syx_len, p = _read_vlq(raw, p)
                p += syx_len
            else:
                msg_type = status & 0xF0
                ch = status & 0x0F
                if msg_type in (0xC0, 0xD0):
                    p += 1
                elif msg_type in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
                    if p + 2 > trk_end:
                        break
                    d1, d2 = raw[p], raw[p + 1]
                    p += 2
                    if ch == 9:  # Skip GM drum channel
                        continue
                    if msg_type == 0x90 and d2 > 0:
                        active[(ch, d1)].append((tick, d2))
                    elif msg_type == 0x80 or (msg_type == 0x90 and d2 == 0):
                        if active[(ch, d1)]:
                            s_tick, vel = active[(ch, d1)].popleft()
                            if tick > s_tick:
                                raw_notes.append((s_tick, tick, d1, vel))
                else:
                    break

    # Build tempo map lookup
    tempo_events.sort(key=lambda x: x[0])
    dedup_tempos: list[tuple[int, int]] = []
    for t_tick, tempo in tempo_events:
        if dedup_tempos and dedup_tempos[-1][0] == t_tick:
            dedup_tempos[-1] = (t_tick, tempo)
        else:
            dedup_tempos.append((t_tick, tempo))

    # Precompute cumulative seconds at each tempo change
    tempo_seg: list[tuple[int, float, int]] = []
    cur_sec = 0.0
    for i, (t_tick, tempo) in enumerate(dedup_tempos):
        if i > 0:
            prev_tick, prev_tempo = dedup_tempos[i - 1]
            cur_sec += (t_tick - prev_tick) * prev_tempo / 1_000_000.0 / ticks_per_beat
        tempo_seg.append((t_tick, cur_sec, tempo))

    def tick_to_sec(tk: int) -> float:
        # Linear scan (usually 1-10 tempo changes)
        base_tick, base_sec, base_tempo = tempo_seg[0]
        for seg_tick, seg_sec, seg_tempo in tempo_seg:
            if seg_tick <= tk:
                base_tick, base_sec, base_tempo = seg_tick, seg_sec, seg_tempo
            else:
                break
        return base_sec + (tk - base_tick) * base_tempo / 1_000_000.0 / ticks_per_beat

    events = []
    duration_ms = round((end_s - start_s) * 1000) if (start_s is not None and end_s is not None) else None
    for s_tick, e_tick, pitch, vel in raw_notes:
        s_sec = tick_to_sec(s_tick)
        e_sec = tick_to_sec(e_tick)
        if start_s is not None and end_s is not None:
            if not (start_s <= s_sec < end_s):
                continue
            a_ms = round((s_sec - start_s) * 1000)
            b_ms = min(duration_ms, round((e_sec - start_s) * 1000))
            if a_ms < b_ms:
                events.append((a_ms, b_ms, pitch, vel, e_sec < end_s))
        else:
            a_ms = round(s_sec * 1000)
            b_ms = round(e_sec * 1000)
            if a_ms < b_ms:
                events.append((a_ms, b_ms, pitch, vel, True))

    events.sort(key=lambda n: (n[0], n[2], n[1]))
    return [
        {
            "id": f"seed-{i}",
            "start_ms": a,
            "end_ms": b,
            "pitch": p,
            "velocity": v,
            "complete": comp,
        }
        for i, (a, b, p, v, comp) in enumerate(events)
    ]


def write_midi_notes(notes: list[dict], path: Path) -> None:
    """Write notes (start_ms, end_ms, pitch) to a Format 0 MIDI file at 1 tick = 1 ms (60 BPM, PPQ=1000)."""
    events: list[tuple[int, int, int, int]] = []
    for n in notes:
        a = max(0, int(n["start_ms"]))
        b = max(a + 1, int(n["end_ms"]))
        p = max(0, min(127, int(n["pitch"])))
        vel = max(1, min(127, int(n.get("velocity", 80))))
        events.append((a, 1, p, vel))  # note_on
        events.append((b, 0, p, 0))    # note_off
    # Sort so note_off precedes note_on at identical timestamps
    events.sort(key=lambda e: (e[0], e[1], e[2]))

    trk = bytearray()
    # Set tempo = 1,000,000 us/beat (60 BPM) -> with PPQ=1000, 1 tick = 1 ms
    trk.extend(b"\x00\xFF\x51\x03\x0F\x42\x40")
    last_tick = 0
    for tick, is_on, pitch, vel in events:
        trk.extend(_write_vlq(tick - last_tick))
        last_tick = tick
        if is_on:
            trk.extend(bytes((0x90, pitch, vel)))
        else:
            trk.extend(bytes((0x80, pitch, 0)))
    trk.extend(b"\x00\xFF\x2F\x00")

    header = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 1000)
    track_chunk = b"MTrk" + struct.pack(">I", len(trk)) + bytes(trk)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + track_chunk)


# ---------------------------------------------------------------------------
# Pure-Python MIR Note-Level Evaluator (matches mir_eval 50ms / exact pitch)
# ---------------------------------------------------------------------------

def _bipartite_match(adj: list[list[int]], n_right: int) -> list[tuple[int, int]]:
    """Maximum cardinality bipartite matching (Kuhn's algorithm)."""
    match_r = [-1] * n_right

    def dfs(u: int, seen: list[bool]) -> bool:
        for v in adj[u]:
            if seen[v]:
                continue
            seen[v] = True
            if match_r[v] == -1 or dfs(match_r[v], seen):
                match_r[v] = u
                return True
        return False

    for u in range(len(adj)):
        seen = [False] * n_right
        dfs(u, seen)

    pairs = [(u, v) for v, u in enumerate(match_r) if u != -1]
    pairs.sort()
    return pairs


def _f1_stats(tp: int, fp: int, fn: int) -> dict:
    prec = tp / (tp + fp) if (tp + fp) else (1.0 if fn == 0 else 0.0)
    rec = tp / (tp + fn) if (tp + fn) else (1.0 if fp == 0 else 0.0)
    f1 = 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else 1.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
    }


def score_notes(reference: list[dict], candidate: list[dict], duration_ms: int) -> dict:
    """Compare candidate MIDI notes against reference (ground-truth) notes.

    Uses standard MIR note-level evaluation:
      - Onset-only: exact pitch match & |onset_diff| <= 50 ms
      - Onset+Offset: also |offset_diff| <= max(50 ms, 0.2 * ref_duration) (skipping edge-clipped notes)
    Also classifies unmatched pairs into probable pitch errors vs pure missed/extra notes.
    """
    ref = sorted(reference, key=lambda n: (n["start_ms"], n["pitch"], n["end_ms"]))
    cand = sorted(candidate, key=lambda n: (n["start_ms"], n["pitch"], n["end_ms"]))

    # Onset-only bipartite matching (preferring closest onset on ties)
    adj_onset: list[list[int]] = []
    for r in ref:
        edges = []
        for j, c in enumerate(cand):
            if r["pitch"] == c["pitch"] and abs(c["start_ms"] - r["start_ms"]) <= ONSET_TOLERANCE_MS:
                edges.append((abs(c["start_ms"] - r["start_ms"]), j))
        edges.sort()
        adj_onset.append([j for _, j in edges])
    onset_matches = _bipartite_match(adj_onset, len(cand))

    # Onset+Offset matching (exclude notes clipped at the excerpt edge)
    adj_off: list[list[int]] = []
    for r in ref:
        r_dur = r["end_ms"] - r["start_ms"]
        r_clipped = r["end_ms"] >= duration_ms - 5
        off_tol = max(OFFSET_MIN_TOLERANCE_MS, OFFSET_RATIO * r_dur)
        edges = []
        for j, c in enumerate(cand):
            if r["pitch"] != c["pitch"]:
                continue
            if abs(c["start_ms"] - r["start_ms"]) > ONSET_TOLERANCE_MS:
                continue
            c_clipped = c["end_ms"] >= duration_ms - 5
            if r_clipped and c_clipped:
                edges.append((abs(c["start_ms"] - r["start_ms"]), j))
            elif not r_clipped and abs(c["end_ms"] - r["end_ms"]) <= off_tol:
                edges.append((abs(c["start_ms"] - r["start_ms"]) + abs(c["end_ms"] - r["end_ms"]), j))
        edges.sort()
        adj_off.append([j for _, j in edges])
    offset_matches = _bipartite_match(adj_off, len(cand))

    ref_matched = {i for i, _ in onset_matches}
    cand_matched = {j for _, j in onset_matches}

    onset_errors = [cand[j]["start_ms"] - ref[i]["start_ms"] for i, j in onset_matches]
    dur_errors = [
        (cand[j]["end_ms"] - cand[j]["start_ms"]) - (ref[i]["end_ms"] - ref[i]["start_ms"])
        for i, j in onset_matches
        if ref[i]["end_ms"] < duration_ms - 5
    ]

    def median(vals: list[float]) -> float | None:
        if not vals:
            return None
        s = sorted(vals)
        m = len(s) // 2
        return round((s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2), 1)

    unmatched_ref = [i for i in range(len(ref)) if i not in ref_matched]
    unmatched_cand = [j for j in range(len(cand)) if j not in cand_matched]

    # Pair up probable pitch errors (wrong pitch at nearly the same time)
    pitch_errors = []
    used_ref = set()
    used_cand = set()
    for i in unmatched_ref:
        r = ref[i]
        best = None
        for j in unmatched_cand:
            if j in used_cand:
                continue
            c = cand[j]
            dt = abs(c["start_ms"] - r["start_ms"])
            dp = abs(c["pitch"] - r["pitch"])
            if dt <= 90 and 1 <= dp <= 12:
                score = dt + dp * 8
                if best is None or score < best[0]:
                    best = (score, j)
        if best is not None:
            j = best[1]
            c = cand[j]
            used_ref.add(i)
            used_cand.add(j)
            pitch_errors.append({
                "kind": "pitch_error",
                "time_ms": r["start_ms"],
                "ref_pitch": r["pitch"],
                "cand_pitch": c["pitch"],
                "semitone_diff": c["pitch"] - r["pitch"],
                "onset_diff_ms": c["start_ms"] - r["start_ms"],
                "message": (
                    f"Pitch error at {r['start_ms']/1000:.2f}s: predicted {pitch_name(c['pitch'])} "
                    f"instead of {pitch_name(r['pitch'])} ({c['pitch']-r['pitch']:+d} st)"
                ),
            })

    missed_notes = []
    for i in unmatched_ref:
        if i in used_ref:
            continue
        r = ref[i]
        missed_notes.append({
            "kind": "missed",
            "time_ms": r["start_ms"],
            "end_ms": r["end_ms"],
            "pitch": r["pitch"],
            "message": f"Missed {pitch_name(r['pitch'])} at {r['start_ms']/1000:.2f}s ({r['end_ms']-r['start_ms']} ms)",
        })

    extra_notes = []
    for j in unmatched_cand:
        if j in used_cand:
            continue
        c = cand[j]
        extra_notes.append({
            "kind": "extra",
            "time_ms": c["start_ms"],
            "end_ms": c["end_ms"],
            "pitch": c["pitch"],
            "message": f"Extra {pitch_name(c['pitch'])} at {c['start_ms']/1000:.2f}s ({c['end_ms']-c['start_ms']} ms)",
        })

    timing_warnings = []
    for i, j in onset_matches:
        dt = cand[j]["start_ms"] - ref[i]["start_ms"]
        if abs(dt) >= 25:
            direction = "late" if dt > 0 else "early"
            timing_warnings.append({
                "kind": "timing",
                "time_ms": ref[i]["start_ms"],
                "pitch": ref[i]["pitch"],
                "onset_diff_ms": dt,
                "message": f"{pitch_name(ref[i]['pitch'])} onset {abs(dt)}ms {direction} at {ref[i]['start_ms']/1000:.2f}s",
            })

    diagnostics = sorted(
        pitch_errors + missed_notes + extra_notes + timing_warnings,
        key=lambda d: d["time_ms"],
    )

    onset_stats = _f1_stats(len(onset_matches), len(cand) - len(onset_matches), len(ref) - len(onset_matches))
    offset_stats = _f1_stats(len(offset_matches), len(cand) - len(offset_matches), len(ref) - len(offset_matches))

    return {
        "ref_count": len(ref),
        "cand_count": len(cand),
        "onset": onset_stats,
        "offset": offset_stats,
        "median_onset_error_ms": median(onset_errors),
        "mean_abs_onset_error_ms": round(sum(abs(e) for e in onset_errors) / len(onset_errors), 1) if onset_errors else None,
        "median_duration_error_ms": median(dur_errors),
        "pitch_error_count": len(pitch_errors),
        "missed_count": len(missed_notes),
        "extra_count": len(extra_notes),
        "diagnostics": diagnostics,
    }
