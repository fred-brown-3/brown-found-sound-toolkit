#!/usr/bin/env python3
"""Render one song as a 1080p music video using a reusable visual loop."""

import argparse
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

FPS = 30
LOOP_SECONDS = 15
WIDTH, HEIGHT = 1920, 1080
LOGO = Path(__file__).resolve().parents[1] / "assets" / "brown-found-sound-logo.png"


def ffmpeg(*args):
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *map(str, args)],
        check=True,
    )


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def audio_duration(media):
    audio = next((stream for stream in media["streams"] if stream["codec_type"] == "audio"), None)
    if audio is None:
        raise ValueError("The song file has no audio stream.")
    for value in (audio.get("duration"), media.get("format", {}).get("duration")):
        if value not in (None, "N/A") and math.isfinite(float(value)) and float(value) > 0:
            return float(value)
    raise ValueError("Could not determine the song duration.")


def cover_filter(foreground_size, video_stream="0:v:0"):
    return (
        f"[{video_stream}]split[bg][fg];"
        "[bg]scale=480:270:force_original_aspect_ratio=increase:reset_sar=1,"
        "crop=480:270,gblur=sigma=10,eq=brightness=-0.08,scale=1920:1080[back];"
        f"[fg]scale={foreground_size}:force_original_aspect_ratio=decrease:"
        "force_divisible_by=2:reset_sar=1[front];"
        "[back][front]overlay=(W-w)/2:(H-h)/2:shortest=1"
    )


def make_branding(path, title, logo, font_path):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as error:
        raise ValueError("The branded render requires Pillow in the selected Python environment.") from error

    layer = Image.new("RGBA", (WIDTH, HEIGHT))
    # Darken the bottom of the frame gradually so the title reads on bright art.
    fade_height = 380
    ramp = Image.new("L", (1, fade_height))
    ramp.putdata([round(190 * (row / (fade_height - 1)) ** 1.4) for row in range(fade_height)])
    layer.paste((0, 0, 0, 255), (0, HEIGHT - fade_height, WIDTH, HEIGHT), ramp.resize((WIDTH, fade_height)))

    draw = ImageDraw.Draw(layer)
    max_width = 1440
    spacing = 8
    for size in range(94, 23, -2):
        font = ImageFont.truetype(str(font_path) if font_path else "DejaVuSans-Bold.ttf", size)
        lines = [""]
        for word in title.split():
            candidate = " ".join(filter(None, (lines[-1], word)))
            if lines[-1] and draw.textlength(candidate, font=font) > max_width:
                lines.append(word)
            else:
                lines[-1] = candidate
        wrapped = "\n".join(lines)
        left, top, right, bottom = draw.multiline_textbbox((0, 0), wrapped, font=font, spacing=spacing)
        if right - left <= max_width and bottom - top <= 245:
            break
    else:
        raise ValueError("The title is too long to fit the video. Supply a shorter display title.")
    draw.multiline_text(
        (96 - left, HEIGHT - 88 - bottom), wrapped, font=font, spacing=spacing,
        fill=(255, 249, 238, 255),
    )

    with Image.open(logo) as source:
        badge = source.convert("RGBA")
    badge = badge.crop(badge.getbbox())
    badge.thumbnail((164, 164), Image.Resampling.LANCZOS)
    layer.alpha_composite(badge, (WIDTH - 96 - badge.width, HEIGHT - 76 - badge.height))
    layer.save(path)


def make_loop(path, art, clip, duration, branding):
    frames = FPS * LOOP_SECONDS
    if clip:
        # Preserve the clip's aspect ratio and use a blurred fill for narrow footage.
        source = ["-i", clip]
        motion = cover_filter("1920:1080", "0:V:0") + f",fps={FPS}"
        limit = ["-t", duration]
    else:
        if art:
            source = ["-i", art]
            if branding:
                source += [
                    "-vf", "scale=1920:1080:force_original_aspect_ratio=increase:reset_sar=1,crop=1920:1080",
                ]
            else:
                source += [
                    "-filter_complex_threads", 2, "-filter_complex",
                    cover_filter("1560:860") + "[v]", "-map", "[v]",
                ]
        else:
            gradient = (
                "gradients=s=1920x1080:c0=0x0a1021:c1=0x535384:c2=0x141b37:n=3:"
                "x0=200:y0=200:x1=1800:y1=920:type=radial:speed=0"
            )
            source = ["-f", "lavfi", "-i", gradient, "-frames:v", 1]
        still = path.with_name("still.png")
        if art:
            source += ["-frames:v", 1]
        ffmpeg(*source, "-update", 1, still)
        # The crop completes one smooth cycle with matching position and velocity at the seam.
        phase = f"2*PI*on/{frames}"
        zoom = f"1.035+0.035*(1-cos({phase}))"
        x = f"(iw-iw/zoom)*(0.5+0.32*sin({phase}))"
        y = f"(ih-ih/zoom)*(0.5+0.22*cos({phase}))"
        source = ["-i", still]
        motion = (
            "[0:v]scale=3840:2160,"
            f"zoompan=z='{zoom}':x='{x}':y='{y}':"
            f"d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS},setsar=1"
        )
        limit = ["-frames:v", min(frames, math.ceil(duration * FPS))]
    if branding:
        source += ["-i", branding]
        motion += "[motion];[motion][1:v]overlay=0:0"
    ffmpeg(
        *source, "-filter_complex_threads", 2, "-filter_complex", motion + "[v]", "-map", "[v]",
        *limit, "-an", "-sn", "-dn", "-c:v", "libx264", "-preset", "veryfast",
        "-crf", 19, "-bf", 0, "-pix_fmt", "yuv420p", path,
    )


def verify(path, duration):
    media = probe(path)
    streams = media["streams"]
    if [stream["codec_name"] for stream in streams] != ["h264", "aac"]:
        raise ValueError("Expected H.264 video and one AAC audio stream.")
    video = streams[0]
    if (video["width"], video["height"], video["avg_frame_rate"]) != (WIDTH, HEIGHT, f"{FPS}/1"):
        raise ValueError("Expected 1920 × 1080 video at 30 fps.")
    audio_seconds = audio_duration(media)
    video_seconds = float(video["duration"])
    if max(abs(audio_seconds - duration), abs(video_seconds - duration)) > 0.12:
        raise ValueError(
            f"Expected {duration:.3f}s, got {audio_seconds:.3f}s of audio "
            f"and {video_seconds:.3f}s of video."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, help="Song mix (MP3, M4A, WAV, or another FFmpeg input)")
    visuals = parser.add_mutually_exclusive_group()
    visuals.add_argument("--art", type=Path, help="Cover image for a slow zoom loop")
    visuals.add_argument("--clip", type=Path, help="Short video to repeat as-is, with its audio muted")
    parser.add_argument("--title", help="Exact song title to overlay with the <Your Artist Name> logo")
    parser.add_argument("--logo", type=Path, default=LOGO, help="Override the bundled logo for a branded render")
    parser.add_argument("--font", type=Path, help="Override the title font with a TTF or OTF file")
    parser.add_argument("--output", required=True, type=Path, help="Destination .mp4")
    args = parser.parse_args()

    try:
        if not all(shutil.which(program) for program in ("ffmpeg", "ffprobe")):
            raise ValueError("Install FFmpeg with ffprobe, libx264, and the scale reset_sar option.")
        audio, output = args.audio.expanduser().resolve(), args.output.expanduser().resolve()
        art = args.art.expanduser().resolve() if args.art else None
        clip = args.clip.expanduser().resolve() if args.clip else None
        logo = args.logo.expanduser().resolve() if args.title else None
        font = args.font.expanduser().resolve() if args.font else None
        if args.title is not None and not args.title.strip():
            raise ValueError("The song title cannot be blank.")
        if args.title and font is None:
            mac_font = Path("/System/Library/Fonts/Supplemental/Georgia Bold.ttf")
            font = mac_font if mac_font.is_file() else None
        if output.suffix.lower() != ".mp4":
            raise ValueError("The output filename must end in .mp4.")
        if output.exists():
            raise FileExistsError(f"Output already exists: {output}")
        for path in (audio, art, clip, logo, font):
            if path is not None and not path.is_file():
                raise FileNotFoundError(f"Input file not found: {path}")
        duration = audio_duration(probe(audio))
        video_end = math.ceil(duration * FPS) / FPS
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".music-video-", dir=output.parent) as folder:
            loop = Path(folder) / "loop.mp4"
            result = Path(folder) / "song.mp4"
            branding = None
            if args.title:
                branding = Path(folder) / "branding.png"
                make_branding(branding, args.title, logo, font)
            make_loop(loop, art, clip, duration, branding)
            ffmpeg(
                "-stream_loop", "-1", "-i", loop, "-i", audio,
                "-map", "0:v:0", "-map", "1:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "320k", "-ar", "48000",
                "-t", f"{video_end:.9f}", "-movflags", "+faststart", result,
            )
            verify(result, duration)
            # Publish the verified file atomically, without replacing a concurrent export.
            output.hardlink_to(result)
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Render failed: {error}\n")

    print(output)


if __name__ == "__main__":
    main()
