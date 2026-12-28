#!/usr/bin/env python3
"""Validate (and optionally auto-fix) Ultimate Guitar ASCII Tabs (.txt) and Guitar Pro 5 (.gp5) files.

Catches and fixes the two most common Ultimate Guitar moderation blockers:
  1. Guitar Pro Rule 4.8 (Missing GP song parts): ensures MeasureHeader.marker section labels
     are populated (e.g., Intro, Verse 1, Chorus 1, Bridge, Outro). With --ly <score.ly> --fix,
     automatically extracts \\mark \\markup { \\box "..." } ... % m<N> from the LilyPond score
     and injects them into the .gp5 file.
  2. ASCII Guitar Tab empty tab parts: detects completely empty 6-string tab blocks (all dashes,
     no frets) where the guitar rests, plus lines > 78 chars. With --fix, strips empty tab blocks
     and replaces guitar-tacet sections with "(Guitar tacet / rests)".
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys


TAB_LINE_RE = re.compile(r"^[eBGDAE]\|")
EMPTY_TAB_LINE_RE = re.compile(r"^[eBGDAE]\|[-\|\s]+$")
SECTION_HDR_RE = re.compile(r"^\[.+\]$")
LY_MARK_RE = re.compile(r'\\mark\s+\\markup\s*\{\s*\\box\s+"([^"]+)"\s*\}.*%\s*m(\d+)')


def check_or_fix_ascii_tab(path: pathlib.Path, fix: bool = False) -> list[str]:
    text = path.read_text(encoding="utf-8")
    warnings: list[str] = []

    blocks = re.split(r"\n\n+", text.strip())
    empty_indices: list[int] = []
    for idx, b in enumerate(blocks):
        lines = b.splitlines()
        tab_lines = [l for l in lines if TAB_LINE_RE.match(l)]
        if tab_lines and all(EMPTY_TAB_LINE_RE.fullmatch(l) for l in tab_lines):
            empty_indices.append(idx)

    if empty_indices and fix:
        new_blocks: list[str] = []
        for idx, b in enumerate(blocks):
            if idx in empty_indices:
                hdr_lines = [l for l in b.splitlines() if SECTION_HDR_RE.match(l.strip())]
                if hdr_lines:
                    new_blocks.append("\n".join(hdr_lines))
            else:
                new_blocks.append(b)

        final_blocks: list[str] = []
        i = 0
        while i < len(new_blocks):
            cur = new_blocks[i]
            if SECTION_HDR_RE.fullmatch(cur.strip()):
                if i + 1 < len(new_blocks) and not SECTION_HDR_RE.fullmatch(
                    new_blocks[i + 1].splitlines()[0].strip()
                ):
                    final_blocks.append(cur + "\n" + new_blocks[i + 1])
                    i += 2
                    continue
                final_blocks.append(cur + "\n(Guitar tacet / rests)")
                i += 1
                continue
            final_blocks.append(cur)
            i += 1

        text = "\n\n".join(final_blocks) + "\n"
        path.write_text(text, encoding="utf-8")
        print(f"FIXED {path}: removed {len(empty_indices)} empty tab block(s).")
        empty_indices = []

    if empty_indices:
        warnings.append(
            f"WARNING [{path.name}]: Found {len(empty_indices)} completely empty tab block(s) "
            "(UG moderators reject empty tab parts; re-run with --fix)."
        )

    long_lines = [
        (i, len(l)) for i, l in enumerate(text.splitlines(), 1) if len(l) > 78
    ]
    if long_lines:
        sample = ", ".join(f"L{ln}({n}ch)" for ln, n in long_lines[:5])
        warnings.append(
            f"WARNING [{path.name}]: {len(long_lines)} line(s) exceed 78 chars ({sample})."
        )

    if not warnings:
        print(f"OK [{path.name}]: 0 empty tab blocks, all lines <= 78 chars.")
    return warnings


def check_or_fix_gp5(
    path: pathlib.Path, ly_path: pathlib.Path | None = None, fix: bool = False
) -> list[str]:
    try:
        import guitarpro as gp  # type: ignore
    except ImportError:
        return [
            "WARNING: pyguitarpro is not installed. Run via: "
            "uv run --with pyguitarpro python3 .agents/skills/publish-to-ultimate-guitar/scripts/validate_ug_tab_gp5.py ..."
        ]

    song = gp.parse(str(path))
    markers = [(mh.number, mh.marker.title) for mh in song.measureHeaders if mh.marker]

    if len(markers) < 2 and fix:
        if not ly_path or not ly_path.exists():
            return [
                f"WARNING [{path.name}]: Only {len(markers)} GP5 section marker(s) found, "
                "and --ly <score.ly> was not provided for --fix."
            ]
        ly_text = ly_path.read_text(encoding="utf-8")
        ly_markers = {int(m.group(2)): m.group(1) for m in LY_MARK_RE.finditer(ly_text)}
        if not ly_markers:
            return [
                f"WARNING [{path.name}]: No \\mark \\markup {{ \\box \"...\" }} ... % m<N> "
                f"markers found in {ly_path.name}."
            ]
        for mh in song.measureHeaders:
            if mh.number in ly_markers:
                mh.marker = gp.Marker(title=ly_markers[mh.number])
        gp.write(song, str(path))
        # Round-trip verify
        check = gp.parse(str(path))
        markers = [(mh.number, mh.marker.title) for mh in check.measureHeaders if mh.marker]
        print(f"FIXED {path}: injected {len(markers)} GP5 section marker(s) from {ly_path.name}.")

    warnings: list[str] = []
    if len(markers) < 2:
        warnings.append(
            f"WARNING [{path.name}]: UG Rule 4.8 violation — only {len(markers)} GP5 section marker(s) "
            f"across {len(song.measureHeaders)} bars. Pass --ly <Song>_Piano_Vocal.ly --fix to populate."
        )
    else:
        print(
            f"OK [{path.name}]: {len(song.measureHeaders)} bars, {len(markers)} GP5 section markers "
            f"(first 3: {markers[:3]})."
        )
    return warnings


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate/fix UG ASCII Tabs and Guitar Pro 5 files.")
    ap.add_argument("files", nargs="+", help="One or more .txt (ASCII Tab) or .gp5 files.")
    ap.add_argument("--ly", help="Optional LilyPond score (.ly) to extract section markers for .gp5 --fix.")
    ap.add_argument("--fix", action="store_true", help="Automatically fix empty tab blocks and missing GP5 markers.")
    args = ap.parse_args()

    ly_path = pathlib.Path(args.ly) if args.ly else None
    all_warnings: list[str] = []

    for f in args.files:
        p = pathlib.Path(f)
        if not p.exists():
            all_warnings.append(f"WARNING: File not found: {p}")
            continue
        if p.suffix.lower() == ".gp5":
            all_warnings.extend(check_or_fix_gp5(p, ly_path=ly_path, fix=args.fix))
        else:
            all_warnings.extend(check_or_fix_ascii_tab(p, fix=args.fix))

    for w in all_warnings:
        print(w, file=sys.stderr)
    return 1 if all_warnings else 0


if __name__ == "__main__":
    raise SystemExit(main())
