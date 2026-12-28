#!/usr/bin/env python3
"""Convert a Guitar Chord Sheet markdown file into a single-page two-column Google Doc."""

import argparse
import json
import os
import re
import subprocess
import sys

FONT_SANS = "Roboto"
FONT_MONO = "Roboto Mono"
COLOR_TITLE = "#1B365D"
COLOR_SUBTITLE = "#475569"
COLOR_SECTION = "#1D4ED8"
COLOR_TIME = "#64748B"
COLOR_CHORD = "#1E40AF"
COLOR_LYRIC = "#111827"
COLOR_NOTE = "#475569"
COLOR_CAPO = "#0F766E"

CHORD_TOKEN_RE = re.compile(
    r"^(?:\||[A-G][b#♭♯]?(?:m|maj|min|dim|aug|sus|add)?[0-9]?(?:sus[24]|add9|b5|#5|b9|#9)?(?:/[A-G][b#♭♯]?)?|\(x?\d+.*|\(×\d+.*|\(hold.*|\(fermata.*|\(high.*|\(fading.*)$"
)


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
        clean = tok.strip("(),")
        if re.match(
            r"^[A-G][b#♭♯]?(?:m|maj|min|dim|aug|sus|add)?[0-9]?(?:sus[24]|add9|b5|#5)?(?:/[A-G][b#♭♯]?)?$",
            clean,
        ):
            chord_like += 1
    return chord_like > 0 and (chord_like / len(tokens)) >= 0.6


def clean_md(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    return text.replace("♭", "b").replace("♯", "#").replace("×", "x").strip()


def parse_markdown(path: str):
    with open(path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    title = os.path.splitext(os.path.basename(path))[0].replace("_", " ")
    meta = {}
    no_capo_voicings = []
    capo_rows = []
    capo_label = "Capo Option"
    sections = []
    tips = []

    i = 0
    # Parse header
    while i < len(lines) and not lines[i].startswith("## "):
        line = lines[i].strip()
        if line.startswith("# "):
            title = clean_md(line[2:]).split("—")[0].strip()
        elif line.startswith("**"):
            for part in line.split("|"):
                m = re.match(r"^\*\*([^*]+?):\*\*\s*(.+)$", part.strip())
                if m:
                    meta[m.group(1).strip().lower()] = clean_md(m.group(2))
        i += 1

    # Parse body sections
    current_sec = None
    in_code = False
    in_voicing = False
    in_tips = False
    voicing_sub = None

    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        i += 1

        if s.startswith("```"):
            in_code = not in_code
            continue

        if in_code:
            if current_sec is not None:
                current_sec["lines"].append(raw.rstrip())
            continue

        if s.startswith("## ") or s.startswith("### "):
            heading = clean_md(s.lstrip("#").strip())
            low = heading.lower()
            if "chord voicing" in low:
                in_voicing, in_tips, current_sec = True, False, None
                continue
            if "playing" in low or "picking" in low or "tip" in low:
                in_tips, in_voicing, current_sec = True, False, None
                continue
            if in_voicing and s.startswith("### "):
                voicing_sub = heading
                if "capo" in low:
                    capo_label = heading.replace("Easy Option — ", "")
                continue
            in_voicing = False
            in_tips = False
            # Extract optional timestamp/note in parentheses
            m = re.match(r"^(.+?)\s*\((.+)\)$", heading)
            if m:
                sec_name, sec_ts = m.group(1).strip(), m.group(2).strip()
            else:
                sec_name, sec_ts = heading, ""
            current_sec = {"name": sec_name.upper(), "ts": sec_ts, "notes": [], "lines": []}
            sections.append(current_sec)
            continue

        if in_voicing:
            if s.startswith("- "):
                # e.g. - **Ab:** `466544` | **Ab/G:** `366544`
                for chunk in s[2:].split("|"):
                    m = re.match(r"^\*\*([^*:]+):?\*\*:?\s*`([^`]+)`", chunk.strip())
                    if m:
                        no_capo_voicings.append((clean_md(m.group(1)), m.group(2).strip()))
            elif s.startswith("|") and "---" not in s and "Concert" not in s:
                cols = [clean_md(c) for c in s.strip("|").split("|")]
                if len(cols) >= 3:
                    orig = cols[0].split("/")[0].strip()
                    shape = cols[1].split("/")[0].strip()
                    fing = cols[2].split(" or ")[0].split("/")[0].strip()
                    capo_rows.append((f"{orig}→{shape}", fing))
            continue

        if in_tips:
            if s.startswith("- "):
                tips.append(clean_md(s[2:]))
            continue

        if current_sec is not None and s.startswith("*") and s.endswith("*") and len(s) > 2:
            current_sec["notes"].append(clean_md(s))

    return {
        "title": title,
        "meta": meta,
        "no_capo_voicings": no_capo_voicings,
        "capo_label": capo_label,
        "capo_rows": capo_rows,
        "sections": sections,
        "tips": tips,
    }


def build_section_runs(sec, fs_mono, fs_sec, fs_time, is_last=False):
    runs = [
        {"text": f"{sec['name']} ", "bold": True, "italic": False, "font_family": FONT_SANS, "font_size": fs_sec, "text_color": COLOR_SECTION},
    ]
    if sec["ts"]:
        runs.append({"text": f"({sec['ts']})\n", "bold": False, "italic": True, "font_family": FONT_SANS, "font_size": fs_time, "text_color": COLOR_TIME})
    else:
        runs[-1]["text"] += "\n"

    for note in sec["notes"][:1]:
        runs.append({"text": note + "\n", "bold": False, "italic": True, "font_family": FONT_SANS, "font_size": fs_time, "text_color": COLOR_NOTE})

    for idx, line in enumerate(sec["lines"]):
        suffix = "" if (is_last and idx == len(sec["lines"]) - 1) else "\n"
        if is_chord_line(line):
            runs.append({"text": line + suffix, "bold": True, "italic": False, "font_family": FONT_MONO, "font_size": fs_mono, "text_color": COLOR_CHORD})
        else:
            runs.append({"text": line + suffix, "bold": False, "italic": False, "font_family": FONT_MONO, "font_size": fs_mono, "text_color": COLOR_LYRIC})

    if not is_last:
        runs.append({"text": "\n", "bold": False, "italic": False, "font_family": FONT_MONO, "font_size": 3.0, "text_color": COLOR_LYRIC})
    return runs


def build_batch(parsed):
    sections = parsed["sections"]
    tips = parsed["tips"]

    # Estimate line heights to balance left and right columns automatically
    def sec_weight(sec):
        return 1.5 + len(sec["notes"][:1]) * 0.9 + len(sec["lines"]) + 0.6

    weights = [sec_weight(s) for s in sections]
    tips_weight = (1.5 + len(tips) * 1.5) if tips else 0.0
    total_w = sum(weights) + tips_weight
    target = total_w / 2.0

    best_split = max(1, len(sections) // 2)
    best_diff = 1e9
    acc = 0.0
    for idx in range(1, len(sections)):
        acc += weights[idx - 1]
        left_w = acc
        right_w = total_w - acc
        diff = abs(left_w - right_w)
        if diff < best_diff:
            best_diff = diff
            best_split = idx

    left_secs = sections[:best_split]
    right_secs = sections[best_split:]

    # Auto-pick font size based on max column lines & max line length (target 1 US Letter page)
    max_col_lines = max(sum(sec_weight(s) for s in left_secs), sum(sec_weight(s) for s in right_secs) + tips_weight)
    max_chars = max((len(l) for s in sections for l in s["lines"]), default=45)

    # Fit vertically (~610pt available for 2-col table) and horizontally (278pt col width)
    fs_vert = 600.0 / max(max_col_lines * 1.28, 1.0)
    fs_horiz = (264.0 / max(max_chars, 40)) / 0.60
    fs_mono = round(max(6.4, min(8.2, fs_vert, fs_horiz)), 1)
    fs_sec = round(min(8.5, fs_mono + 0.5), 1)
    fs_time = round(max(6.5, fs_mono - 0.3), 1)

    left_runs = []
    for idx, s in enumerate(left_secs):
        left_runs += build_section_runs(s, fs_mono, fs_sec, fs_time, is_last=(idx == len(left_secs) - 1))

    right_runs = []
    for idx, s in enumerate(right_secs):
        right_runs += build_section_runs(s, fs_mono, fs_sec, fs_time, is_last=(idx == len(right_secs) - 1 and not tips))

    if tips:
        right_runs.append({"text": "PLAYING TIPS\n", "bold": True, "italic": False, "font_family": FONT_SANS, "font_size": fs_sec, "text_color": COLOR_SECTION})
        for idx, tip in enumerate(tips[:3]):
            suffix = "" if idx == len(tips[:3]) - 1 else "\n"
            right_runs.append({"text": f"• {tip}{suffix}", "bold": False, "italic": False, "font_family": FONT_SANS, "font_size": fs_time, "text_color": COLOR_NOTE})

    # Metadata subtitle
    meta = parsed["meta"]
    sub_parts = []
    if "key" in meta:
        sub_parts.append(("Key: ", meta["key"].split("(")[0].strip()))
    if "time" in meta:
        sub_parts.append(("Time: ", meta["time"].split("(")[0].strip()))
    if "style" in meta:
        sub_parts.append(("Style: ", meta["style"].split("(")[0].strip()[:42]))
    if "artist" in meta:
        art = meta["artist"].split("(")[0].strip()
        dt = meta.get("created", meta.get("published", ""))
        sub_parts.append(("", f"{art} ({dt})" if dt else art))

    sub_runs = []
    for idx, (k, v) in enumerate(sub_parts):
        if idx > 0:
            sub_runs.append({"text": "  |  ", "bold": False, "italic": False, "font_family": FONT_SANS, "font_size": 7.8, "text_color": COLOR_SUBTITLE})
        if k:
            sub_runs.append({"text": k, "bold": True, "italic": False, "font_family": FONT_SANS, "font_size": 7.8, "text_color": COLOR_TITLE})
        sub_runs.append({"text": v, "bold": False, "italic": False, "font_family": FONT_SANS, "font_size": 7.8, "text_color": COLOR_SUBTITLE})

    # Voicing reference card
    v_rows = []
    v_colors = []
    if parsed["no_capo_voicings"]:
        row = [{"text": "No Capo:  ", "bold": True, "italic": False, "font_family": FONT_SANS, "font_size": 7.4, "text_color": COLOR_TITLE}]
        for idx, (ch, fing) in enumerate(parsed["no_capo_voicings"][:8]):
            sep = "  •  " if idx < len(parsed["no_capo_voicings"][:8]) - 1 else ""
            row.append({"text": f"{ch} ", "bold": True, "italic": False, "font_family": FONT_MONO, "font_size": 7.2, "text_color": COLOR_CHORD})
            row.append({"text": f"{fing}{sep}", "bold": False, "italic": False, "font_family": FONT_MONO, "font_size": 7.1, "text_color": COLOR_LYRIC})
        v_rows.append([row])
        v_colors.append(["#F1F5F9"])

    if parsed["capo_rows"]:
        row = [{"text": f"{parsed['capo_label']}:  ", "bold": True, "italic": False, "font_family": FONT_SANS, "font_size": 7.4, "text_color": COLOR_CAPO}]
        for idx, (ch, fing) in enumerate(parsed["capo_rows"][:8]):
            sep = "  •  " if idx < len(parsed["capo_rows"][:8]) - 1 else ""
            row.append({"text": f"{ch} ", "bold": True, "italic": False, "font_family": FONT_MONO, "font_size": 7.2, "text_color": COLOR_CAPO})
            row.append({"text": f"{fing}{sep}", "bold": False, "italic": False, "font_family": FONT_MONO, "font_size": 7.1, "text_color": COLOR_LYRIC})
        v_rows.append([row])
        v_colors.append(["#F0FDFA"])

    ops = [
        {
            "op": "raw",
            "raw_request": {
                "updateDocumentStyle": {
                    "documentStyle": {
                        "marginTop": {"magnitude": 24, "unit": "PT"},
                        "marginBottom": {"magnitude": 22, "unit": "PT"},
                        "marginLeft": {"magnitude": 28, "unit": "PT"},
                        "marginRight": {"magnitude": 28, "unit": "PT"},
                    },
                    "fields": "marginTop,marginBottom,marginLeft,marginRight",
                }
            },
        },
        {
            "op": "set-default-style",
            "font_family": FONT_SANS,
            "font_size": 7.5,
            "text_color": COLOR_LYRIC,
            "line_spacing": 100,
            "space_above": 0,
            "space_below": 0,
        },
        {
            "op": "rich-text",
            "space_above": 0,
            "space_below": 1,
            "runs": [
                {"text": f"{parsed['title']} ", "bold": True, "italic": False, "font_family": FONT_SANS, "font_size": 14.5, "text_color": COLOR_TITLE},
                {"text": "— Guitar Chord Sheet", "bold": False, "italic": False, "font_family": FONT_SANS, "font_size": 11.5, "text_color": COLOR_SUBTITLE},
            ],
        },
        {"op": "rich-text", "space_above": 0, "space_below": 4, "runs": sub_runs},
    ]

    if v_rows:
        ops.append({
            "op": "insert-table",
            "table_rich_data": v_rows,
            "table_cell_colors": v_colors,
            "table_col_widths": [556],
            "table_border_color": "#CBD5E1",
            "table_border_width": 0.5,
            "table_font_family": FONT_MONO,
            "table_font_size": 7.2,
        })

    ops.append({
        "op": "insert-table",
        "table_rich_data": [[left_runs, right_runs]],
        "table_col_widths": [278, 278],
        "table_border_color": "#FFFFFF",
        "table_border_width": 0,
        "table_font_family": FONT_MONO,
        "table_font_size": fs_mono,
    })

    return ops, fs_mono, len(left_secs), len(right_secs)


def main():
    ap = argparse.ArgumentParser(description="Publish a Guitar Chord Sheet markdown file as a single-page Google Doc.")
    ap.add_argument("markdown_file", help="Path to <Song>_Guitar_Chords.md")
    ap.add_argument("--doc-id", help="Update an existing Google Doc ID instead of creating a new one")
    ap.add_argument("--export-pdf", nargs="?", const="AUTO", help="Export PDF for 1-page visual verification (defaults to ./_work/<slug>.pdf inside workspace)")
    ap.add_argument("--dry-run", action="store_true", help="Print layout summary without calling gdocs")
    args = ap.parse_args()

    parsed = parse_markdown(args.markdown_file)
    ops, fs_mono, n_left, n_right = build_batch(parsed)
    print(f"Parsed '{parsed['title']}': {n_left} left sections, {n_right} right sections, auto font={fs_mono}pt")

    if args.dry_run:
        return

    # Keep all temporary files inside a local workspace _work/ subfolder (never /tmp or /var/folders)
    base_dir = os.path.dirname(os.path.abspath(args.markdown_file))
    work_dir = os.path.join(base_dir, "_work")
    os.makedirs(work_dir, exist_ok=True)
    slug = os.path.splitext(os.path.basename(args.markdown_file))[0]
    batch_path = os.path.join(work_dir, f"{slug}_batch.json")
    with open(batch_path, "w", encoding="utf-8") as tf:
        json.dump(ops, tf)

    try:
        doc_id = args.doc_id
        if not doc_id:
            res = subprocess.check_output(
                ["gdocs", "mutate", "create", "--title", f"{parsed['title']} — Guitar Chord Sheet", "--pageless=false"],
                text=True,
            )
            m = re.search(r"\(ID:\s*([^)]+)\)", res)
            if not m:
                print(res)
                sys.exit(1)
            doc_id = m.group(1).strip()

        cmd = ["gdocs", "mutate", "batch", doc_id, "-f", batch_path]
        if args.doc_id:
            cmd.insert(4, "--replace-all")
        out = subprocess.check_output(cmd, text=True)
        for line in out.splitlines():
            if line.startswith("Executed ") or line.startswith("Link:"):
                print(line)

        if args.export_pdf:
            pdf_path = os.path.join(work_dir, f"{slug}.pdf") if args.export_pdf == "AUTO" else args.export_pdf
            os.makedirs(os.path.dirname(os.path.abspath(pdf_path)), exist_ok=True)
            subprocess.check_call(["gdocs", "readonly", "export", doc_id, "--format", "pdf", "-o", pdf_path])
            print(f"Exported PDF: {pdf_path}")
    finally:
        if os.path.exists(batch_path):
            os.remove(batch_path)


if __name__ == "__main__":
    main()
