# Build a transforming loop

Use this path when the artwork should visibly transform and return. The morph script creates a silent 15-second loop at 30 fps. It eases from the first image into the second, holds the transformed subject, and returns to the first image. The full-song renderer adds the title, logo, and song mix afterward.

1. Generate matching landscape keyframes. Fit them to 16:9 before marking landmarks if their framing differs.
2. Create a JSON file like [the Folded Spacetime recipe](folded-spacetime-embrace.json). Each pair lists `[[source_x, source_y], [target_x, target_y]]`, with coordinates from 0 to 1 measured from the top left of the fitted frame. Keep some pairs fixed around the corners and edges. Match distinctive curves, highlights, or contours near the transformation with distinct points. Use `focus` to choose where the subject begins to emerge. The script warps both images toward the same intermediate geometry before blending them.
3. Inspect a contact sheet before encoding the loop. Look for distorted features, doubled edges, clipped artwork, and a clear held pose. Adjust the landmark pairs or art if the transformation is hard to read.
4. Render the silent loop, then use `render.py --clip` to brand and repeat it. The loop should have 450 frames. In the full export, compare decoded frames 0 and 450 (the first frame of each cycle) and review the cut from frame 449 to 450. Verify the expected image at frame 225 and check its title and logo. Keep the original song mix as the only audio. For a visual-only revision of an existing export, copy its verified audio stream if remuxing to avoid another audio encode.

Run from the project root with Python 3, NumPy, Pillow, and FFmpeg. Pick fresh output paths.

```sh
python3 skills/suno-to-youtube/scripts/morph_loop.py opening.png transformed.png landmarks.json \
  --contact-sheet /tmp/song-morph-contact.jpg
python3 skills/suno-to-youtube/scripts/morph_loop.py opening.png transformed.png landmarks.json \
  --output /tmp/song-morph-loop.mp4
python3 skills/suno-to-youtube/scripts/render.py "Song.m4a" --clip /tmp/song-morph-loop.mp4 \
  --title "Song Title" --output exports/youtube/song-morph.mp4
```

For the Folded Spacetime example, the opening keyframe is `generated_images/exec-20255a02-978c-4875-8560-f613c381c5cc.png`, and the embrace keyframe is `generated_images/exec-a34cf96e-921e-4927-9406-195432d60b21.png`. Use `folded-spacetime-embrace.json` alongside them. The published result and visibility are recorded in `sources/folded_spacetime_jazz.md`.
