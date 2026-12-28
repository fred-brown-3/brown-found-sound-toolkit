#!/usr/bin/env python3
"""Check the lyric onsets LilyPond actually engraves against audio word timestamps."""

import argparse
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile


TRACE_LAYOUT = r'''\layout {
  \context {
    \Lyrics
    \consists #(lambda (context)
       (make-engraver
         (listeners
           ((lyric-event engraver event)
            (let ((moment (ly:context-current-moment context)))
              (format #t "LYRIC_QC\t~s\t~a\t~s\n"
                      (ly:context-id context)
                      (ly:moment-main moment)
                      (ly:event-property event 'text)))))))
  }
}'''


@dataclass
class ScoreWord:
    syllables: list[str]
    beats: list[float]

    @property
    def name(self):
        return normalize("".join(self.syllables))


def normalize(text):
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def score_words(path, lyrics_part="vocalLyrics"):
    source = path.read_text()
    definition = re.search(
        rf'\b{re.escape(lyrics_part)}\s*=\s*\\lyricmode\s*\{{([^{{}}]*)\}}', source, re.S
    )
    if not definition:
        raise ValueError(f"Expected one flat {lyrics_part} = \\lyricmode block.")
    body = re.sub(r'%[^\n]*', '', definition[1])
    groups = []
    joined = False
    for token in re.findall(r'"[^"]*"|\S+', body):
        if token in ("__", "_", "|"):
            continue
        if token == "--":
            joined = True
            continue
        if token.startswith("\\"):
            raise ValueError(f"Unsupported lyric command: {token}")
        text = token.strip('"')
        if joined and groups:
            groups[-1].append(text)
        else:
            groups.append([text])
        joined = False
    output, count = re.subn(r'\\layout\s*\{', lambda _: TRACE_LAYOUT[:-1], source)
    if count != 1:
        raise ValueError("Expected one \\layout block for lyric tracing.")
    with tempfile.TemporaryDirectory() as scratch:
        trace = Path(scratch, "trace.ly")
        trace.write_text(output)
        run = subprocess.run(
            ["lilypond", "-dno-print-pages", "-I", str(path.resolve().parent), str(trace)],
            cwd=scratch, capture_output=True, text=True,
        )
        if run.returncode:
            raise ValueError(run.stderr or run.stdout)
    events_by_context = defaultdict(list)
    for context, moment, text in re.findall(
        r'LYRIC_QC\t("[^\t\n]*")\t([^\t\n]+)\t("[^\n]*")', run.stdout
    ):
        events_by_context[json.loads(context)].append((json.loads(text), float(Fraction(moment) * 4)))
    events = events_by_context.get(lyrics_part)
    if events is None:
        if not groups and not events_by_context:
            return []
        if lyrics_part == "vocalLyrics" and len(events_by_context) == 1:
            events = next(iter(events_by_context.values()))
        else:
            raise ValueError(f'Expected engraved lyrics in a Lyrics context named "{lyrics_part}".')
    if [text for group in groups for text in group] != [text for text, _ in events]:
        raise ValueError("Engraved lyric syllables differ from the declared lyric sequence.")
    words = []
    index = 0
    for group in groups:
        words.append(ScoreWord(group, [beat for _, beat in events[index:index + len(group)]]))
        index += len(group)
    return words


def word_candidates(rows):
    candidates = []
    for text, start, end, *rest in rows:
        name = normalize(text)
        if not name or end <= start:
            continue
        if text.lstrip().startswith("-") and candidates:
            last, previous, _ = candidates[-1]
            candidates[-1] = (last + name, previous, end)
        else:
            candidates.append((name, start, end))
    return candidates


def transcribe_windows(path, stop, model_name, language):
    """Collect overlapping word estimates without using the score's words as a prompt."""
    import librosa
    from faster_whisper import WhisperModel

    sample_rate = 16000
    audio, _ = librosa.load(path, sr=sample_rate, mono=True, duration=stop + 1)
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    for start in range(0, int(stop) + 1, 10):
        window = audio[start * sample_rate:(start + 20) * sample_rate]
        if not len(window):
            break
        segments, _ = model.transcribe(
            window, word_timestamps=True, language=language, condition_on_previous_text=False,
        )
        yield [[word.word, word.start + start, word.end + start] for segment in segments
               for word in (segment.words or [])]


def beat_at(times, seconds):
    index = max(0, min(bisect_right(times, seconds) - 1, len(times) - 2))
    return index + (seconds - times[index]) / (times[index + 1] - times[index])


def compare(words, times, passes, tolerance, beats_per_bar, pickup_beats=0):
    evidence = defaultdict(list)
    in_range = set()
    for rows in passes:
        candidates = word_candidates(rows)
        if not candidates:
            continue
        start = beat_at(times, min(c[1] for c in candidates))
        end = beat_at(times, max(c[2] for c in candidates))
        indices = [i for i, word in enumerate(words) if start - 4 <= word.beats[0] <= end + 4]
        in_range.update(i for i in indices if start <= words[i].beats[0] <= end)
        matches = SequenceMatcher(None, [words[i].name for i in indices],
                                  [c[0] for c in candidates], autojunk=False)
        for left, right, count in matches.get_matching_blocks():
            for shift in range(count):
                index = indices[left + shift]
                _, second, _ = candidates[right + shift]
                onset = beat_at(times, second)
                if abs(onset - words[index].beats[0]) <= 8:
                    evidence[index].append((onset, second))

    issues = []
    for index in sorted(in_range | evidence.keys()):
        word = words[index]
        beat = word.beats[0]
        if beat < pickup_beats:
            location = f"pickup b{beat + 1:.2f}"
        else:
            full_bar_beat = beat - pickup_beats
            measure = int(full_bar_beat // beats_per_bar) + 1
            location = f"m{measure} b{full_bar_beat % beats_per_bar + 1:.2f}"
        readings = sorted(evidence.get(index, ()))
        if not readings:
            issues.append(f"NO MATCH   {location} {'-'.join(word.syllables)}")
            continue
        first, last = readings[0][0], readings[-1][0]
        label = None
        if beat < first - tolerance:
            label = "EARLY"
        elif beat > last + tolerance:
            label = "LATE"
        elif last - first > tolerance:
            label = "UNCERTAIN"
        if label:
            audio = " / ".join(f"{sec:.2f}s" for _, sec in readings)
            issues.append(f"{label:10s} {location} {'-'.join(word.syllables)} | audio onsets: {audio}")
    return issues, len(evidence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("score", type=Path)
    parser.add_argument("beat_grid", type=Path)
    parser.add_argument("word_evidence", type=Path, nargs="*",
                        help="JSON files of [word, start seconds, end seconds] from independent audio passes")
    parser.add_argument("--vocal-stem", type=Path, help="Generate word timing from an isolated vocal stem")
    parser.add_argument("--lyrics-part", default="vocalLyrics",
                        help="LilyPond lyric variable and Lyrics context ID (default: vocalLyrics)")
    parser.add_argument("--model", default="base.en")
    parser.add_argument("--language", default="en")
    parser.add_argument("--tolerance", type=float, default=.30, help="Timing margin in quarter-note beats")
    parser.add_argument("--beats-per-bar", type=int, default=4)
    args = parser.parse_args()
    if not args.word_evidence and not args.vocal_stem:
        parser.error("Supply cached word timing, an isolated vocal stem, or both.")
    grid = json.loads(args.beat_grid.read_text())
    times = grid["beat_times_seconds"]
    pickup_beats = grid.get("pickup_beats", 0)
    if (len(times) < 2 or not all(math.isfinite(t) for t in times)
            or any(b <= a for a, b in zip(times, times[1:])) or args.beats_per_bar <= 0
            or not math.isfinite(args.tolerance) or args.tolerance < 0
            or not isinstance(pickup_beats, (int, float))
            or not 0 <= pickup_beats < args.beats_per_bar):
        parser.error("Use an increasing beat grid, positive meter, a valid pickup, and a nonnegative timing margin.")
    try:
        words = score_words(args.score, args.lyrics_part)
        passes = [json.loads(path.read_text()) for path in args.word_evidence]
        if args.vocal_stem and words:
            last_note = words[-1].beats[-1]
            stop = times[min(math.ceil(last_note) + 2, len(times) - 1)]
            passes.extend(transcribe_windows(args.vocal_stem, stop, args.model, args.language))
        issues, matched = compare(words, times, passes, args.tolerance, args.beats_per_bar, pickup_beats)
    except (ImportError, ValueError, OSError) as exc:
        parser.exit(2, f"Lyric timing QC could not run: {exc}\n")
    print(f"Matched audio timing for {matched}/{len(words)} engraved words.")
    for issue in issues:
        print(issue)
    return int(bool(issues) or matched != len(words))


if __name__ == "__main__":
    raise SystemExit(main())
