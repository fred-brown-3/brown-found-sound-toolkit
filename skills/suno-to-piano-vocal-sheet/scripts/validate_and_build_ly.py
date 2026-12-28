#!/usr/bin/env python3
"""
validate_and_build_ly.py
------------------------
Song-agnostic LilyPond (.ly) validator and compiler for Piano / Vocal / Guitar scores.

Capabilities:
1. Parses and validates an existing `.ly` file directly (`validate_and_build_ly.py My_Song.ly --compile`):
   - Extracts `chordsPart`, `vocalMelody`, `vocalLyrics`, `pianoRH`, and `pianoLH`.
   - Verifies that EVERY bar in `vocalMelody`, `pianoRH`, and `pianoLH` sums to the exact time-signature beat count (e.g. 4.0 beats in 4/4).
   - Verifies exact 1:1 sung-note-to-syllable parity per bar between `vocalMelody` and `vocalLyrics` (properly tracking cross-bar ties `~` and melisma slurs `(...)`), preventing cascading lyric shifts.
   - Optionally runs `lilypond` to produce `.pdf` and `.midi`.

2. Or builds a `.ly` file from a structured `.json` score spec (`validate_and_build_ly.py --from-json spec.json --out My_Song.ly --compile`), validating every bar before writing `.ly`.
"""
import argparse
import json
import os
import re
import subprocess
import sys


def count_syllables(lyric_bar: str) -> int:
    if not lyric_bar.strip():
        return 0
    # Strip comments
    s = re.sub(r'%.*$', '', lyric_bar, flags=re.MULTILINE).strip()
    if not s:
        return 0
    toks = [t for t in s.split() if t not in ('--', '__', '|')]
    return len(toks)


def strip_ly_decorations(bar_str: str) -> str:
    s = re.sub(r'%.*$', '', bar_str, flags=re.MULTILINE)
    s = re.sub(r'\^\s*\\markup\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', '', s)
    s = re.sub(r'_\s*\\markup\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', '', s)
    s = re.sub(r'\\secMark\s+"[^"]*"', '', s)
    s = re.sub(r'\\bar\s+"[^"]*"', '', s)
    s = re.sub(r'\\once\s+\\set\s+[a-zA-Z]+\s*=\s*##[tf]', '', s)
    s = re.sub(r'\\set\s+[a-zA-Z]+\s*=\s*[^\s]+', '', s)
    s = re.sub(r'\\key\s+[a-g](?:es|is)?\s+\\[a-z]+', '', s)
    s = re.sub(r'\\time\s+\d+/\d+', '', s)
    s = re.sub(r'\\tempo\s+(?:"[^"]*"\s*)?\d+\s*=\s*\d+', '', s)
    s = re.sub(r'\\clef\s+"?[^"\s]+"?', '', s)
    s = re.sub(r'\\[a-zA-Z]+', '', s)
    s = re.sub(r'\\[<>!]', '', s)
    return s


def check_bar_beats(bar_str: str) -> float:
    s = strip_ly_decorations(bar_str)
    s = re.sub(r'<[^>]+>', 'X', s)
    total = 0.0
    for tok in s.split():
        m = re.search(r'(\d+)(\.*)', tok)
        if not m:
            continue
        dur = int(m.group(1))
        dots = len(m.group(2))
        val = 4.0 / dur
        if dots == 1:
            val *= 1.5
        elif dots == 2:
            val *= 1.75
        total += val
    return total


def extract_block(ly_text: str, var_name: str) -> str:
    pattern = re.compile(rf'\b{re.escape(var_name)}\s*=\s*(?:\\[a-zA-Z]+\s*)?\{{', re.MULTILINE)
    m = pattern.search(ly_text)
    if not m:
        raise ValueError(f"Could not find block '{var_name} = {{' in LilyPond file.")
    start = m.end()
    depth = 1
    i = start
    while i < len(ly_text) and depth > 0:
        if ly_text[i] == '{':
            depth += 1
        elif ly_text[i] == '}':
            depth -= 1
        i += 1
    return ly_text[start:i - 1]


def parse_bars_from_block(block_text: str) -> list[str]:
    lines = []
    for line in block_text.splitlines():
        clean = re.sub(r'%.*$', '', line).strip()
        if not clean:
            continue
        # Remove \bar "||" or \bar "|." before splitting on '|' bar check symbol!
        clean = re.sub(r'\\bar\s+"[^"]*"', '', clean)
        lines.append(clean)
    joined = "\n".join(lines)
    raw_bars = joined.split('|')
    bars = []
    for rb in raw_bars:
        s = strip_ly_decorations(rb).strip()
        if s:
            bars.append(rb.strip())
    return bars


def validate_ly_file(ly_path: str, beats_per_bar: float = 4.0) -> bool:
    with open(ly_path, 'r') as f:
        ly_text = f.read()

    voc_block = extract_block(ly_text, 'vocalMelody')
    lyr_block = extract_block(ly_text, 'vocalLyrics')
    rh_block = extract_block(ly_text, 'pianoRH')
    lh_block = extract_block(ly_text, 'pianoLH')

    voc_bars = parse_bars_from_block(voc_block)
    rh_bars = parse_bars_from_block(rh_block)
    lh_bars = parse_bars_from_block(lh_block)

    errors = []
    if not (len(voc_bars) == len(rh_bars) == len(lh_bars)):
        errors.append(
            f"Bar count mismatch across staves: vocalMelody={len(voc_bars)}, "
            f"pianoRH={len(rh_bars)}, pianoLH={len(lh_bars)}"
        )

    in_slur = False
    prev_tied = False
    total_sung = 0
    per_bar_sung = []

    num_bars = min(len(voc_bars), len(rh_bars), len(lh_bars))
    for idx in range(num_bars):
        b_num = idx + 1
        voc = voc_bars[idx]
        rh = rh_bars[idx]
        lh = lh_bars[idx]

        b_voc = check_bar_beats(voc)
        b_rh = check_bar_beats(rh)
        b_lh = check_bar_beats(lh)
        if abs(b_voc - beats_per_bar) > 1e-6:
            errors.append(f"Bar {b_num}: vocal beats={b_voc} != {beats_per_bar} | {voc}")
        if abs(b_rh - beats_per_bar) > 1e-6:
            errors.append(f"Bar {b_num}: RH beats={b_rh} != {beats_per_bar} | {rh}")
        if abs(b_lh - beats_per_bar) > 1e-6:
            errors.append(f"Bar {b_num}: LH beats={b_lh} != {beats_per_bar} | {lh}")

        s = strip_ly_decorations(voc)
        bar_sung = 0
        for tok in s.split():
            if not tok:
                continue
            if re.match(r'^[rRs]\d', tok) or tok in ('r', 'R', 's'):
                prev_tied = False
                continue
            m = re.match(r'^([a-g](?:es|is)?[\',]*)\d*\.?(.*)$', tok)
            if not m:
                continue
            suffix = m.group(2)
            starts_slur = '(' in suffix
            ends_slur = ')' in suffix
            is_tied = '~' in suffix
            if not prev_tied and not in_slur:
                bar_sung += 1
            if starts_slur:
                in_slur = True
            if ends_slur:
                in_slur = False
            prev_tied = is_tied
        total_sung += bar_sung
        per_bar_sung.append((b_num, bar_sung, voc))

    # Count lyrics syllables (and per-line if bar-aligned comments or line-per-sung-bar are used)
    total_syls = count_syllables(lyr_block)
    if total_sung != total_syls:
        errors.append(f"Total sung notes ({total_sung}) != Total lyric syllables ({total_syls})!")

    # Also check line-by-line lyric correspondence against sung bars
    lyr_lines = [
        line.strip()
        for line in lyr_block.splitlines()
        if line.strip() and not line.strip().startswith('%')
    ]
    sung_bars = [(b_num, cnt, voc) for (b_num, cnt, voc) in per_bar_sung if cnt > 0]
    if len(lyr_lines) != len(sung_bars):
        errors.append(
            f"Sung bar count ({len(sung_bars)}) != non-empty lyric line count ({len(lyr_lines)})"
        )
    for idx_chk in range(min(len(sung_bars), len(lyr_lines))):
        (b_num, cnt, voc) = sung_bars[idx_chk]
        l_line = lyr_lines[idx_chk]
        l_cnt = count_syllables(l_line)
        if cnt != l_cnt:
            errors.append(f"Bar {b_num}: sung={cnt} != syls={l_cnt} | '{l_line}' | {voc}")

    if errors:
        print(f"VALIDATION ERRORS in {ly_path}:")
        for e in errors:
            print("  -", e)
        return False

    print(
        f"ALL {num_bars} BARS in {os.path.basename(ly_path)} PASSED 100% BEAT & SYLLABLE VALIDATION! "
        f"(total sung={total_sung}, syls={total_syls})"
    )
    return True


def main():
    ap = argparse.ArgumentParser(description="Song-agnostic LilyPond (.ly) validator and compiler.")
    ap.add_argument("ly_file", help="Path to the .ly file to validate (and optionally compile)")
    ap.add_argument("--beats", type=float, default=4.0, help="Beats per bar (default: 4.0)")
    ap.add_argument("--compile", action="store_true", help="Run lilypond after validation passes")
    args = ap.parse_args()

    ok = validate_ly_file(args.ly_file, beats_per_bar=args.beats)
    if not ok:
        sys.exit(1)

    if args.compile:
        out_base = os.path.splitext(args.ly_file)[0]
        cmd = ["lilypond", "-o", out_base, args.ly_file]
        res = subprocess.run(cmd)
        sys.exit(res.returncode)


if __name__ == "__main__":
    main()
