#!/usr/bin/env python3
"""Convert a local Guitar Chord Sheet (.md) + optional sources/<slug>.md into a UG-rubric-compliant submission payload."""

import argparse
import json
import os
import re
import sys


def clean_ascii(text: str) -> str:
    return (
        text.replace("♭", "b")
        .replace("♯", "#")
        .replace("—", "-")
        .replace("–", "-")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("×", "x")
        .replace("…", "...")
        .replace("→", "->")
    )


def strip_md(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    return clean_ascii(text).strip()


def is_chord_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    if s.startswith("|") and "|" in s[1:]:
        return True
    tokens = s.split()
    if not tokens:
        return False
    chord_like = 0
    for tok in tokens:
        clean = tok.strip("(),*")
        if clean == "N.C." or re.match(
            r"^[A-G][b#]?(?:m|maj|min|dim|aug|sus|add)?[0-9]?(?:sus[24]|add9|b5|#5)?(?:/[A-G][b#]?)?$",
            clean,
        ):
            chord_like += 1
    return chord_like > 0 and (chord_like / len(tokens)) >= 0.6


def normalize_ug_key(raw_key: str) -> str:
    k = clean_ascii(raw_key).split("(")[0].strip()
    m = re.match(r"^([A-G][b#]?)\s*(Major|Maj|Minor|Min|m)?\b", k, re.IGNORECASE)
    if not m:
        return ""
    root = m.group(1)
    qual = (m.group(2) or "").lower()
    is_minor = qual in ("minor", "min", "m")
    # UG's Key dropdown includes G#m, F#m, C#m, D#m, Bbm, Ebm, Abm, Ab, Db, Eb, Bb, Gb
    enharmonic_minor = {"A#": "Bb"}
    enharmonic_major = {"G#": "Ab", "D#": "Eb", "A#": "Bb"}
    if is_minor:
        root = enharmonic_minor.get(root, root)
        return f"{root}m"
    root = enharmonic_major.get(root, root)
    return root


def normalize_ug_section(heading: str) -> str:
    h = re.sub(r"\s*\([^)]*\)", "", heading).strip()
    low = h.lower()
    if "intro" in low or "opening refrain" in low or "refrain" in low:
        return "[Intro]"
    if "pre-chorus" in low or "pre chorus" in low:
        return "[Pre-Chorus]"
    if "final chorus" in low or "chorus" in low:
        return "[Chorus]"
    if "verse" in low:
        m = re.search(r"(\d+)", h)
        return f"[Verse {m.group(1)}]" if m else "[Verse]"
    if "solo" in low:
        return "[Solo]"
    if "interlude" in low or "instrumental" in low:
        return "[Interlude]"
    if "bridge" in low:
        return "[Bridge]"
    if "outro" in low or "coda" in low:
        return "[Outro]"
    return f"[{h}]"


def parse_source_frontmatter(source_path: str) -> dict:
    if not source_path or not os.path.exists(source_path):
        return {}
    with open(source_path, "r", encoding="utf-8") as f:
        text = f.read()
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not m:
        return {}
    data = {}
    for line in m.group(1).splitlines():
        kv = re.match(r'^([a-zA-Z0-9_]+):\s*"?([^"\n]+?)"?\s*$', line)
        if kv:
            data[kv.group(1)] = kv.group(2).strip()
    return data


def clean_chord_line_rubric(line: str) -> str:
    """Enforce UG Rubric 3.3.B: no extra text/parentheticals on chord lines."""
    cleaned = clean_ascii(line.rstrip())
    # Strip parenthetical performance notes from chord lines (e.g., (hold & fade), (x2))
    cleaned = re.sub(r"\s*\([^)]*\)", "", cleaned)
    if cleaned.strip().startswith("|") and "|" in cleaned.strip()[1:]:
        bars = [b.strip() for b in cleaned.strip().strip("|").split("|") if b.strip()]
        cleaned = "  ".join(bars)
    return cleaned.rstrip()


def convert_md_to_ug(
    md_path: str,
    source_path: str = "",
    default_artist: str = "<Your Artist Name>",
    misc_originals: bool = False,
    include_chords_block: bool = True,
):
    with open(md_path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    src = parse_source_frontmatter(source_path)
    title = src.get("title", "")
    artist = src.get("artist", default_artist)
    suno_url = src.get("suno_url", "")
    youtube_url = src.get("youtube_url", "")
    published_flag = src.get("published", "").lower()
    is_published = published_flag == "true"
    meta = {}

    i = 0
    while i < len(lines) and not lines[i].startswith("## "):
        s = lines[i].strip()
        if s.startswith("# ") and not title:
            title = strip_md(s[2:]).split("-")[0].strip()
        elif s.startswith("**"):
            for part in s.split("|"):
                m = re.match(r"^\*\*([^*]+?):\*\*\s*(.+)$", part.strip())
                if m:
                    k = m.group(1).strip().lower()
                    v = strip_md(m.group(2))
                    meta[k] = v
                    if "suno" in k and not suno_url:
                        u = re.search(r"https?://\S+", m.group(2))
                        if u:
                            suno_url = u.group(0)
                    if "youtube" in k and not youtube_url:
                        u = re.search(r"https?://\S+", m.group(2))
                        if u:
                            youtube_url = u.group(0)
        i += 1

    if not title:
        title = os.path.splitext(os.path.basename(md_path))[0].replace("_Guitar_Chords", "").replace("_", " ")

    # UG Rubric 1.3.C: If song is not publicly available online, Misc Originals + "Band - Song"
    warnings = []
    ug_artist = artist
    ug_song = title
    if misc_originals:
        ug_artist = "Misc Originals"
        ug_song = f"{artist} - {title}"
    elif source_path and not is_published:
        warnings.append(
            "UG Rubric 1.3.C: This song is currently marked `published: false` on Suno. "
            "For UG public approval, either publish it on Suno first (so reviewers can hear it via the link), "
            "use `--misc-originals` (`Misc Originals` / `<Your Artist Name> - <Song>`), or click `Save as personal`."
        )

    ug_key = normalize_ug_key(meta.get("key", ""))
    capo_note = meta.get("guitar-friendly option", "")
    style_note = meta.get("style", src.get("style_summary", ""))

    # Parse custom voicings (for UG Rubric 3.3.D Chords: block) & sections
    voicings = []
    ug_blocks = []
    in_code = False
    in_voicing = False
    in_tips = False
    cur_sec_header = None
    cur_lines = []
    last_header = None

    def flush_section():
        nonlocal cur_sec_header, cur_lines, last_header
        if cur_sec_header and cur_lines:
            if cur_sec_header == last_header and ug_blocks:
                ug_blocks[-1] += "\n\n" + "\n".join(cur_lines)
            else:
                ug_blocks.append(cur_sec_header + "\n" + "\n".join(cur_lines))
                last_header = cur_sec_header
        cur_sec_header = None
        cur_lines = []

    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        i += 1

        if s.startswith("```"):
            in_code = not in_code
            continue

        if in_code:
            if cur_sec_header is not None:
                # UG Rubric 3.3.C: Convert standalone (stop)/(break)/(rest)/(silence) lines into N.C.
                stop_m = re.match(r"^(\s*)\((?:stop|break|rest|silence|mute|no\s*chord)\)\s*$", raw, re.IGNORECASE)
                if stop_m:
                    line_clean = f"{stop_m.group(1)}N.C."
                # UG Rubric: Omit standalone parenthetical performance/instrumental cues placed under chords (not sung lyrics)
                elif re.match(
                    r"^\s*\([^)]*(?:instrumental|turnaround|hold|melisma|fade|riff|solo|outro|intro|drums|bass|guitar|piano|synth|pause|swell)[^)]*\)\s*$",
                    raw,
                    re.IGNORECASE,
                ):
                    continue
                elif is_chord_line(raw):
                    line_clean = clean_chord_line_rubric(raw)
                else:
                    # UG Rubric 3.3.E: no leading spaces on lyric lines
                    line_clean = clean_ascii(raw.strip())
                    # UG Rubric 3.2.A: flag repeat shorthand (x2, x3, (x2), etc.) on lyric lines
                    if re.search(r"(?:\(\s*x\d+\b[^)]*\)|\bx[2-9]\b)", line_clean, re.IGNORECASE):
                        warnings.append(
                            f"UG Rubric 3.2.A (No x2/x3 shorthand on lyric lines — type out full lyrics): {line_clean[:65]}"
                        )
                    # UG Rubric 3.1.B: flag multi-space gaps inside lyrics (stretching lyrics to fit chords)
                    if re.search(r"\S  +\S", line_clean):
                        warnings.append(
                            f"UG Rubric 3.1.B (Extra spaces inside lyric line — align chords to lyrics, not lyrics to chords): {line_clean[:65]}"
                        )
                if len(line_clean) > 78:
                    warnings.append(f"UG Rubric 1.6 (Red Line >78 chars): {line_clean[:60]}...")
                cur_lines.append(line_clean)
            continue

        if s.startswith("## ") or s.startswith("### "):
            heading = strip_md(s.lstrip("#").strip())
            low = heading.lower()
            if "chord voicing" in low:
                flush_section()
                in_voicing, in_tips = True, False
                continue
            if "playing" in low or "picking" in low or "tip" in low:
                flush_section()
                in_tips, in_voicing = True, False
                continue
            if in_voicing and s.startswith("### "):
                continue
            in_voicing = False
            in_tips = False
            flush_section()
            cur_sec_header = normalize_ug_section(heading)
            continue

        if in_voicing and s.startswith("- "):
            for chunk in s[2:].split("|"):
                m = re.match(r"^\*\*([^*:]+):?\*\*:?\s*`([^`]+)`", chunk.strip())
                if m:
                    ch = clean_ascii(m.group(1).strip())
                    fing = clean_ascii(m.group(2).strip())
                    if len(fing) == 6 and all(c in "0123456789xX" for c in fing):
                        voicings.append((ch, fing.lower()))
            continue

    flush_section()

    # Optional UG Rubric 3.3.D [Chords] block at top of tab (Automagic 3.2.B prefers bracketed [Chords])
    tab_parts = []
    if include_chords_block and voicings:
        pad = max(len(ch) for ch, _ in voicings) + 2
        ch_lines = ["[Chords]"] + [f"{ch.ljust(pad)}{fing}" for ch, fing in voicings]
        tab_parts.append("\n".join(ch_lines))
    tab_parts.extend(ug_blocks)

    # UG Rubric 1.8 & server validator:
    # - Allowed chars: A-z, 0-9, ([]()- , . % / : ' " & + ^ # ~) — NO pipe '|'
    # - Allowed link domains: YouTube, Spotify, Apple Music, SoundCloud, Deezer, Tidal, Amazon (NO suno.com URLs!)
    note_parts = []
    if capo_note:
        clean_capo = re.sub(r"\s*\([^)]*transpose table[^)]*\)", "", capo_note, flags=re.IGNORECASE).strip()
        note_parts.append(f"Capo option: {clean_capo}")
    if style_note:
        note_parts.append(f"Style: {style_note.split('(')[0].strip()}")
    if youtube_url:
        note_parts.append(f"Listen: {youtube_url}")
    else:
        warnings.append(
            "Missing YouTube URL: Suno now requires login to hear full tracks. "
            "Upload the song to YouTube first (via suno-to-youtube) and add `youtube_url` to sources/<slug>.md so UG reviewers can listen."
        )
        if suno_url:
            note_parts.append("Original recording by <Your Artist Name>")

    # Join with ' - ' (never '|') and strip any disallowed characters
    version_desc = " - ".join(note_parts).replace("|", "-")
    version_desc = re.sub(r"[^A-Za-z0-9 \(\)\[\]\-,\.%/:&+'\"^#~]", "", version_desc).strip()

    return {
        "artist": ug_artist,
        "song": ug_song,
        "type": "Chords",
        "part": "Whole song",
        "tuning": "Standard",
        "capo": "No capo",
        "key": ug_key,
        "tab_content": "\n\n".join(tab_parts),
        "version_description": version_desc,
        "youtube_url": youtube_url,
        "suno_url": suno_url,
        "rubric_warnings": warnings,
    }


def main():
    ap = argparse.ArgumentParser(description="Convert Guitar Chord Sheet .md to UG-rubric-compliant JSON.")
    ap.add_argument("markdown_file", help="Path to <Song>_Guitar_Chords.md")
    ap.add_argument("--source", default="", help="Optional path to sources/<slug>.md")
    ap.add_argument("--artist", default="<Your Artist Name>", help="Artist name (default: <Your Artist Name>)")
    ap.add_argument("--misc-originals", action="store_true", help="Use UG Rubric 1.3.C format: Misc Originals / 'Artist - Song'")
    ap.add_argument("--no-chords-block", action="store_true", help="Omit top Chords: voicing block")
    ap.add_argument("--out", default="", help="Optional output JSON path (e.g. _work/<slug>_ug.json)")
    ap.add_argument("--txt", default="", help="Optional output UG-compliant plain-text chord sheet path (e.g. <Song>_Ultimate_Guitar.txt)")
    args = ap.parse_args()

    payload = convert_md_to_ug(
        args.markdown_file,
        args.source,
        args.artist,
        misc_originals=args.misc_originals,
        include_chords_block=not args.no_chords_block,
    )
    if args.txt:
        txt_dir = os.path.dirname(os.path.abspath(args.txt))
        if txt_dir:
            os.makedirs(txt_dir, exist_ok=True)
        with open(args.txt, "w", encoding="utf-8") as f:
            f.write(payload["tab_content"].rstrip() + "\n")
        print(f"Wrote UG chord sheet: {args.txt}")
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        print(f"Wrote UG payload: {args.out}")
    if args.out or args.txt:
        for w in payload["rubric_warnings"]:
            print(f"WARNING: {w}")
    else:
        print(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
