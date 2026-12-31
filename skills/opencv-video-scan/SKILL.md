---
name: opencv-video-scan
description: Fast CPU-based video scanning and frame filtering using OpenCV (`python3-opencv`). Use when extracting reaction frames, faces, smiles, sharp keyframes, or scene changes from videos before running vision models or generating memes.
---

# OpenCV Video Frame Scanner

Use the bundled `scripts/scan_frames.py` tool to rapidly scan a video on CPU without touching `llama-server` VRAM. Run scripts relative to this skill directory.

## Workflow
1. **Scan the video** using `scripts/scan_frames.py` to filter out blurry or duplicate frames and score candidate moments (faces, expressions, scene cuts).
2. **Inspect the output JSON and saved frames** (or generated contact sheet) to pick the best timestamp(s).

## Command Usage

Scan a video at 2 FPS, detect faces/smiles, reject blurry frames, and save the top 8 candidates plus a contact sheet:

```bash
python3 scripts/scan_frames.py /path/to/video.mp4 \
  --out-dir /tmp/meme_candidates \
  --sample-fps 2.0 \
  --top 8 \
  --contact-sheet
```

### Flags
* `--out-dir <dir>` — Output directory for extracted `.jpg` frames, `candidates.json`, and optional `contact_sheet.jpg` (default: `/tmp/opencv_scan`).
* `--sample-fps <float>` — Frames per second to analyze (default: `2.0`). Use `1.0` for long videos (>10 min) and `4.0` for short clips.
* `--top <int>` — Number of highest-scoring distinct frames to export (default: `10`).
* `--min-sharpness <float>` — Laplacian variance threshold to reject motion blur (default: `60.0`). Lower to `20.0` for dark or soft footage.
* `--min-gap <float>` — Minimum seconds between exported frames to prevent duplicate reactions (default: `1.5`).
* `--require-face` — Only keep frames where at least one frontal or profile face is detected.
* `--contact-sheet` — Generate a labeled grid image (`contact_sheet.jpg`) of all exported candidates for single-pass visual review.

## Decision Rules
* **If searching for human reactions or meme templates:** Pass `--require-face --contact-sheet`.
* **If scanning screencasts, gameplay, or scenery:** Omit `--require-face` so the scorer ranks by scene-change delta and visual sharpness instead.
* **Never write custom inline OpenCV loops** in bash when `scripts/scan_frames.py` covers the filtering criteria.

## Delegating Scanning Work

Frame scans produce bulky output (many frames, `candidates.json`, contact sheets) — delegating them keeps that output out of the main session's context, which reduces compactions and keeps the session focused on the actual task. The child cannot see this conversation, so pass absolute video paths, `--out-dir` values, and exact flags in each task text.

* **Offload scans:** delegate a full `scan_frames.py` run (e.g. `--sample-fps 1.0` for >10 min videos) and ask the child to report only the top candidate timestamps from `candidates.json` — the frame dump and JSON stay entirely in the child.
* **Batch multiple videos in one call:** `delegate` accepts an array of tasks that return together — one task per video (each with its own `--out-dir` like `/tmp/scan_<video>/`), with the child returning a short candidate summary per video instead of every scan's full output.
* **Compare scan parameters with `read_only: true`:** run the same video through `scan_frames.py` with different `--min-sharpness`, `--sample-fps`, or `--require-face` values in the sandbox and have the child summarize which settings yielded the best candidates; keep all `--out-dir` paths under `/tmp` (the sandbox only allows `~/.pi` and `/tmp` writes).
* **Keep inspection lean:** when reviewing several contact sheets or `candidates.json` files to pick meme moments, delegate the file inspection and ask for a short ranking rather than reading every image into the main session.
