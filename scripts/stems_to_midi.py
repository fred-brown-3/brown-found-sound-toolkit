#!/usr/bin/env python3
"""Unified Self-Contained Stems-to-MIDI Pipeline (Zero Human Intervention).

Point this script at ANY single WAV stem OR a directory of extracted stems
(e.g. `stems/<slug>/extracted/`). For every stem, it automatically:
  1. Classifies the instrument (`vocal`, `piano`, `guitar`, `bass`, `strings`, `drums`, `other`)
  2. Runs the best free SOTA open-source transcriber for that stem:
       - Vocal   : Tailored-Input 3-Model Ensemble (Hard-AutoTuned Basic Pitch + 5th-UP Male SOME + ROSVOT)
       - Piano   : Transkun 2.0 (Semi-CRF + Transformer)
       - Guitar / Bass / Strings / Other : Instrument-tuned Basic Pitch
       - Drums   : Multi-Band Spectral Transient Engine
  3. Runs Closed-Loop Timbre-Matched Analysis-by-Synthesis Iterative Refinement
     (comparing synthesized MIDI audio/CQT against original WAV stem until convergence)
  4. Writes per-stem `.mid`, a combined multi-track `.mid`, a JSON fidelity report,
     and (with `--export-synth`) before/after resynthesized WAVs for optional auditioning.

Usage:
  uv run --python 3.11 --with "setuptools<81" --with-requirements requirements.txt \\
    python scripts/stems_to_midi.py path/to/stems -o out/auto_midi
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import mido

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
COMPAT_DIR = SCRIPTS_DIR / "auto_midi" / "compat"
for p in (SCRIPTS_DIR, COMPAT_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from audio_midi import write_midi_notes
from auto_midi.instrument_engines import classify_stem_mode, transcribe_instrument_auto
from auto_midi.vocal_engine import CachedVocalModels, transcribe_vocal_auto


GM_PROGRAMS = {
    "vocal": (0, 52),    # Choir Aahs / Voice
    "piano": (1, 0),     # Acoustic Grand Piano
    "guitar": (2, 25),   # Acoustic Guitar (steel)
    "bass": (3, 33),     # Electric Bass (finger)
    "strings": (4, 48),  # String Ensemble 1
    "other": (5, 0),     # Piano fallback
    "drums": (9, 0),     # Channel 10 (0-indexed 9) GM Drums
}


def write_multitrack_midi(stem_tracks: list[tuple[str, str, list[dict]]], out_path: Path) -> None:
    """Combine multiple refined stem note lists into one synchronized Type-1 MIDI (1 tick = 1 ms at 120 BPM / 500 tpq)."""
    mid = mido.MidiFile(ticks_per_beat=500)
    # Tempo track: 120 BPM = 500,000 us/beat -> 1 tick = 1 ms!
    meta_tr = mido.MidiTrack()
    meta_tr.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    mid.tracks.append(meta_tr)

    for stem_name, mode, notes in stem_tracks:
        ch, prog = GM_PROGRAMS.get(mode, (5, 0))
        tr = mido.MidiTrack()
        tr.append(mido.MetaMessage("track_name", name=f"{stem_name} ({mode})", time=0))
        if ch != 9:
            tr.append(mido.Message("program_change", program=prog, channel=ch, time=0))
        events = []
        for n in notes:
            s = max(0, int(n["start_ms"]))
            e = max(s + 1, int(n["end_ms"]))
            p = max(0, min(127, int(n["pitch"])))
            events.append((s, 1, p, 92))
            events.append((e, 0, p, 0))
        events.sort(key=lambda x: (x[0], x[1], x[2]))
        cur = 0
        for t_ms, is_on, p, vel in events:
            dt = max(0, t_ms - cur)
            tr.append(mido.Message("note_on" if is_on else "note_off", note=p, velocity=vel, channel=ch, time=dt))
            cur = t_ms
        mid.tracks.append(tr)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mid.save(str(out_path))


def main() -> None:
    ap = argparse.ArgumentParser(description="Self-contained automated WAV-stems to MIDI refiner.")
    ap.add_argument("input", type=Path, help="Single WAV stem or directory containing WAV stems.")
    ap.add_argument("-o", "--out-dir", type=Path, required=True, help="Output directory for MIDIs and report.")
    ap.add_argument("--mode", choices=["auto", "vocal", "piano", "guitar", "bass", "strings", "drums", "other"], default="auto")
    ap.add_argument("--lyrics-file", type=Path, default=None, help="Optional lyrics file for vocal stems.")
    ap.add_argument("--max-iters", type=int, default=4, help="Max Analysis-by-Synthesis iterations per stem.")
    ap.add_argument("--no-refine", action="store_true", help="Skip Stage 2 Analysis-by-Synthesis (Stage 1 only).")
    ap.add_argument("--export-synth", action="store_true", help="Export iter0 & final resynthesized WAVs.")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    inp = args.input.resolve()
    if inp.is_dir():
        wavs = sorted(p for p in inp.glob("*.wav") if not p.name.startswith("."))
        # Skip full mix if individual stems are present
        if len(wavs) > 1:
            wavs = [w for w in wavs if w.stem.lower() not in ("full_mix", "mix", "master")]
    else:
        wavs = [inp]

    if not wavs:
        print(f"No .wav files found at {inp}", file=sys.stderr)
        sys.exit(1)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    synth_dir = (args.out_dir / "synth_compare") if args.export_synth else None
    vocal_models = CachedVocalModels()

    stem_tracks: list[tuple[str, str, list[dict]]] = []
    report_all: dict[str, dict] = {}

    for wav in wavs:
        mode = classify_stem_mode(wav) if args.mode == "auto" else args.mode
        if not args.quiet:
            print(f"\n==> Processing [{mode.upper()}] {wav.name}")
        if mode == "vocal":
            notes, meta = transcribe_vocal_auto(
                wav,
                models=vocal_models,
                lyrics_file=args.lyrics_file,
                use_tailored_inputs=True,
                use_autorefine=not args.no_refine,
                max_iters=args.max_iters,
                export_synth_dir=synth_dir,
                verbose=not args.quiet,
            )
        else:
            notes, meta = transcribe_instrument_auto(
                wav,
                mode=mode,
                use_autorefine=not args.no_refine,
                max_iters=args.max_iters,
                export_synth_dir=synth_dir,
                verbose=not args.quiet,
            )

        out_mid = args.out_dir / f"{wav.stem}.mid"
        write_midi_notes(notes, out_mid)
        stem_tracks.append((wav.stem, mode, notes))
        report_all[wav.name] = meta
        if not args.quiet:
            rr = meta.get("refine_report", {})
            if isinstance(rr, dict) and "initial" in rr:
                l0 = rr["initial"]["audio_loss"]
                lf = rr["final"]["audio_loss"]
                c0 = rr["initial"]["cqt_cosine_sim"]
                cf = rr["final"]["cqt_cosine_sim"]
                print(
                    f"    Saved {out_mid.name} ({len(notes)} notes) | "
                    f"Audio Loss: {l0:.4f} -> {lf:.4f} | CQT Sim: {c0:.3f} -> {cf:.3f}"
                )
            else:
                print(f"    Saved {out_mid.name} ({len(notes)} notes)")

    if len(stem_tracks) > 1:
        combined = args.out_dir / "combined_multitrack.mid"
        write_multitrack_midi(stem_tracks, combined)
        if not args.quiet:
            print(f"\n==> Wrote combined multi-track MIDI: {combined}")

    rep_path = args.out_dir / "autorefine_report.json"
    rep_path.write_text(json.dumps(report_all, indent=2), encoding="utf-8")
    if not args.quiet:
        print(f"==> Wrote fidelity report: {rep_path}")


if __name__ == "__main__":
    main()
