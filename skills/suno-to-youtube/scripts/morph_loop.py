#!/usr/bin/env python3
"""Morph two landscape keyframes into a silent 15-second video loop."""

import argparse
import json
from pathlib import Path
import subprocess

import numpy as np
from PIL import Image, ImageOps

FPS = 30
SIZE = (1280, 720)
FRAME_COUNT = 15 * FPS


def smooth(value):
    value = np.clip(value, 0, 1)
    return value * value * (3 - 2 * value)


def basis(samples, landmarks):
    squared_distances = np.sum((samples[:, None] - landmarks[None, :]) ** 2, axis=2)
    return squared_distances * np.log(np.maximum(squared_distances, 1e-16))


def load_landmarks(path):
    data = json.loads(path.read_text())
    pairs = np.asarray(data["pairs"], dtype=float)
    focus = np.asarray(data.get("focus", [0.5, 0.5]), dtype=float)
    if pairs.ndim != 3 or pairs.shape[1:] != (2, 2) or len(pairs) < 3:
        raise ValueError("Specify at least three pairs of source and destination landmarks.")
    if focus.shape != (2,) or not np.isfinite(focus).all() or np.any((focus < 0) | (focus > 1)):
        raise ValueError("The focus must be a normalized x, y pair.")
    if not np.isfinite(pairs).all() or np.any((pairs < 0) | (pairs > 1)):
        raise ValueError("Landmarks must use normalized coordinates between 0 and 1.")
    return pairs[:, 0], pairs[:, 1], focus


class Morph:
    def __init__(self, source, target, landmarks):
        self.before, self.after = [
            self.prepare_image(path) for path in (source, target)
        ]
        self.start, self.end, focus = load_landmarks(landmarks)
        self.offsets = self.end - self.start
        width, height = SIZE
        columns = np.r_[np.arange(0, width, 20), width]
        rows = np.r_[np.arange(0, height, 20), height]
        self.grid_shape = (len(rows), len(columns), 2)
        xs, ys = np.meshgrid(columns / width, rows / height)
        self.grid = np.column_stack((xs.ravel(), ys.ravel()))
        self.grid_affine = np.column_stack((np.ones(len(self.grid)), self.grid))
        self.rectangles = [
            (int(left), int(top), int(right), int(bottom))
            for top, bottom in zip(rows, rows[1:])
            for left, right in zip(columns, columns[1:])
        ]
        px, py = np.meshgrid(np.arange(width, dtype=np.float32) / width,
                             np.arange(height, dtype=np.float32) / height)
        distance = np.hypot((px - focus[0]) / 0.47, (py - focus[1]) / 0.57)
        self.reveal_delay = 0.025 + 0.22 * np.minimum(distance, 1.0)

    @staticmethod
    def prepare_image(path):
        with Image.open(path) as image:
            return ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), SIZE,
                                Image.Resampling.LANCZOS)

    def warp(self, image, positions):
        coords = np.clip((positions * SIZE).reshape(self.grid_shape), (0, 0), SIZE)
        quads = np.concatenate(
            (coords[:-1, :-1], coords[1:, :-1], coords[1:, 1:], coords[:-1, 1:]), axis=2,
        ).reshape(-1, 8)
        return image.transform(SIZE, Image.Transform.MESH,
                               list(zip(self.rectangles, quads.tolist())), Image.Resampling.BICUBIC)

    def frame(self, index):
        seconds = index / FPS
        amount = float(smooth((seconds - 0.30) / 5.45) * smooth((14.65 - seconds) / 5.45))
        if amount == 0:
            return self.before
        if amount == 1:
            return self.after

        # The two keyframes are warped toward the same intermediate landmarks.
        points = self.start + amount * self.offsets
        affine = np.column_stack((np.ones(len(points)), points))
        system = np.block([[basis(points, points), affine], [affine.T, np.zeros((3, 3))]])
        coefficients = np.linalg.solve(system, np.vstack((self.offsets, np.zeros((3, 2)))))
        displacement = np.column_stack((basis(self.grid, points), self.grid_affine)) @ coefficients
        before = self.warp(self.before, self.grid - amount * displacement)
        after = self.warp(self.after, self.grid + (1 - amount) * displacement)

        # Reveal the focal subject before the rest of the artwork changes.
        opacity = Image.fromarray(np.uint8(255 * smooth((amount - self.reveal_delay) / 0.73)))
        return Image.composite(after, before, opacity)


def render(morph, output):
    command = [
        "ffmpeg", "-v", "error", "-nostdin", "-n", "-f", "rawvideo",
        "-pix_fmt", "rgb24", "-s", f"{SIZE[0]}x{SIZE[1]}", "-r", str(FPS), "-i", "pipe:0",
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
        "-pix_fmt", "yuv420p", str(output),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        for index in range(FRAME_COUNT):
            encoder.stdin.write(morph.frame(index).tobytes())
        encoder.stdin.close()
        if encoder.wait():
            raise ValueError("FFmpeg could not encode the morph loop.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("landmarks", type=Path, help="JSON file with paired, normalized landmarks")
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--output", type=Path, help="Path to the silent MP4 loop")
    output.add_argument("--contact-sheet", type=Path, help="Path to a JPEG of the key moments")
    args = parser.parse_args()
    try:
        morph = Morph(args.source, args.target, args.landmarks)
        if args.contact_sheet:
            seconds = (0, 2, 3, 3.5, 4, 5, 7.5, 12, 14.7)
            sheet = Image.new("RGB", (1440, 810))
            for index, second in enumerate(seconds):
                frame = morph.frame(round(second * FPS)).resize((480, 270), Image.Resampling.LANCZOS)
                sheet.paste(frame, (480 * (index % 3), 270 * (index // 3)))
            sheet.save(args.contact_sheet, quality=94)
        else:
            render(morph, args.output)
    except np.linalg.LinAlgError:
        parser.exit(1, "Morph failed: check for duplicate or collinear landmarks.\n")
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"Morph failed: {error}\n")


if __name__ == "__main__":
    main()
