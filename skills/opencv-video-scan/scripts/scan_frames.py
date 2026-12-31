#!/usr/bin/env python3
"""Fast CPU video frame scanner for reaction/meme extraction using OpenCV."""

import argparse
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np


CASCADE_SEARCH_DIRS = [
    Path("/usr/share/opencv4/haarcascades"),
    Path(getattr(getattr(cv2, "data", None), "haarcascades", "")),
]


def load_cascade(filename: str) -> cv2.CascadeClassifier:
    for base in CASCADE_SEARCH_DIRS:
        candidate = base / filename
        if candidate.is_file():
            clf = cv2.CascadeClassifier(str(candidate))
            if not clf.empty():
                return clf
    return cv2.CascadeClassifier()


def compute_histogram(bgr_frame: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
    cv2.normalize(hist, hist)
    return hist


def build_contact_sheet(
    items: list[dict], out_path: Path, thumb_width: int = 480, cols: int = 3
) -> None:
    if not items:
        return
    thumbs = []
    for item in items:
        img = cv2.imread(item["file"])
        if img is None:
            continue
        h, w = img.shape[:2]
        scale = thumb_width / float(w)
        resized = cv2.resize(img, (thumb_width, int(h * scale)), interpolation=cv2.INTER_AREA)
        label = (
            f"#{item['rank']} | {item['timestamp_sec']:.2f}s | "
            f"faces:{item['faces']} smile:{item['smiles']} score:{item['score']:.1f}"
        )
        cv2.rectangle(resized, (0, 0), (thumb_width, 28), (0, 0, 0), -1)
        cv2.putText(
            resized,
            label,
            (8, 20),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        thumbs.append(resized)

    if not thumbs:
        return

    rows = math.ceil(len(thumbs) / cols)
    max_h = max(t.shape[0] for t in thumbs)
    canvas = np.zeros((rows * max_h, cols * thumb_width, 3), dtype=np.uint8)

    for idx, thumb in enumerate(thumbs):
        r, c = divmod(idx, cols)
        y0, x0 = r * max_h, c * thumb_width
        canvas[y0 : y0 + thumb.shape[0], x0 : x0 + thumb_width] = thumb

    cv2.imwrite(str(out_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88])


def scan_video(args: argparse.Namespace) -> dict:
    video_path = Path(args.video)
    if not video_path.is_file():
        raise FileNotFoundError(f"Video not found: {video_path}")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    face_clf = load_cascade("haarcascade_frontalface_default.xml")
    profile_clf = load_cascade("haarcascade_profileface.xml")
    smile_clf = load_cascade("haarcascade_smile.xml")

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Failed to open video: {video_path}")

    native_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, int(round(native_fps / args.sample_fps)))

    candidates = []
    prev_hist = None
    frame_idx = 0

    while True:
        if not cap.grab():
            break

        if frame_idx % step == 0:
            ok, frame = cap.retrieve()
            if not ok or frame is None:
                break

            ts = frame_idx / native_fps
            h, w = frame.shape[:2]

            # Downscale for fast CPU analysis
            analysis_w = 480
            scale = analysis_w / float(w) if w > analysis_w else 1.0
            small = (
                cv2.resize(frame, (analysis_w, int(h * scale)), interpolation=cv2.INTER_AREA)
                if scale < 1.0
                else frame
            )
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

            sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            if sharpness < args.min_sharpness:
                frame_idx += 1
                continue

            hist = compute_histogram(small)
            scene_delta = (
                float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA))
                if prev_hist is not None
                else 1.0
            )
            prev_hist = hist

            # Skip near-identical static frames unless a face is required
            if scene_delta < 0.04 and not args.require_face:
                frame_idx += 1
                continue

            faces = []
            if not face_clf.empty():
                detected = face_clf.detectMultiScale(
                    gray, scaleFactor=1.15, minNeighbors=5, minSize=(36, 36)
                )
                if len(detected) > 0:
                    faces = list(detected)
            if not faces and not profile_clf.empty():
                detected_p = profile_clf.detectMultiScale(
                    gray, scaleFactor=1.15, minNeighbors=5, minSize=(36, 36)
                )
                if len(detected_p) > 0:
                    faces = list(detected_p)

            if args.require_face and not faces:
                frame_idx += 1
                continue

            smiles = 0
            max_face_ratio = 0.0
            small_area = float(small.shape[0] * small.shape[1])

            for (fx, fy, fw, fh) in faces:
                max_face_ratio = max(max_face_ratio, (fw * fh) / small_area)
                if not smile_clf.empty():
                    roi_gray = gray[fy + fh // 2 : fy + fh, fx : fx + fw]
                    if roi_gray.size > 0:
                        s = smile_clf.detectMultiScale(
                            roi_gray, scaleFactor=1.7, minNeighbors=18, minSize=(18, 18)
                        )
                        smiles += len(s)

            # Composite score: favors clear faces, expressions, scene cuts, and sharpness
            score = (
                (len(faces) * 35.0)
                + (max_face_ratio * 250.0)
                + (smiles * 25.0)
                + (scene_delta * 40.0)
                + min(sharpness / 15.0, 25.0)
            )

            candidates.append(
                {
                    "frame_index": frame_idx,
                    "timestamp_sec": round(ts, 3),
                    "sharpness": round(sharpness, 2),
                    "scene_delta": round(scene_delta, 4),
                    "faces": len(faces),
                    "smiles": smiles,
                    "score": round(score, 2),
                }
            )

        frame_idx += 1

    cap.release()

    # Non-maximum suppression over time so exported frames aren't adjacent duplicates
    candidates.sort(key=lambda x: x["score"], reverse=True)
    selected = []
    for cand in candidates:
        if all(abs(cand["timestamp_sec"] - s["timestamp_sec"]) >= args.min_gap for s in selected):
            selected.append(cand)
        if len(selected) >= args.top:
            break

    selected.sort(key=lambda x: x["timestamp_sec"])

    # Second pass: extract full-resolution frames only for the shortlisted winners
    cap = cv2.VideoCapture(str(video_path))
    exported = []
    for rank, item in enumerate(selected, start=1):
        cap.set(cv2.CAP_PROP_POS_FRAMES, item["frame_index"])
        ok, full_frame = cap.read()
        if not ok or full_frame is None:
            continue
        out_file = out_dir / f"frame_{rank:02d}_{item['timestamp_sec']:.2f}s.jpg"
        cv2.imwrite(str(out_file), full_frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        item["rank"] = rank
        item["file"] = str(out_file)
        exported.append(item)
    cap.release()

    contact_sheet_path = None
    if args.contact_sheet and exported:
        contact_sheet_path = out_dir / "contact_sheet.jpg"
        build_contact_sheet(exported, contact_sheet_path)

    result = {
        "video": str(video_path),
        "native_fps": round(native_fps, 3),
        "total_frames": total_frames,
        "candidates_evaluated": len(candidates),
        "contact_sheet": str(contact_sheet_path) if contact_sheet_path else None,
        "frames": exported,
    }

    manifest_path = out_dir / "candidates.json"
    manifest_path.write_text(json.dumps(result, indent=2))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Fast OpenCV video frame scanner.")
    parser.add_argument("video", help="Path to input video file")
    parser.add_argument("--out-dir", default="/tmp/opencv_scan", help="Output directory")
    parser.add_argument("--sample-fps", type=float, default=2.0, help="Sampling rate in FPS")
    parser.add_argument("--top", type=int, default=10, help="Number of top frames to export")
    parser.add_argument("--min-sharpness", type=float, default=60.0, help="Blur filter threshold")
    parser.add_argument("--min-gap", type=float, default=1.5, help="Min seconds between picks")
    parser.add_argument("--require-face", action="store_true", help="Only keep frames with faces")
    parser.add_argument("--contact-sheet", action="store_true", help="Build labeled grid image")
    args = parser.parse_args()

    try:
        summary = scan_video(args)
        print(json.dumps(summary, indent=2))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
