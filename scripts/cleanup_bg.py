#!/usr/bin/env python3
"""Post-processing cleanup for frame_grabber output.

Re-processes existing RGBA PNGs to remove residual green/magenta background
fringe that the original remove_background() missed. Uses HSV-based detection
with wider thresholds, morphological cleanup, and proper edge alpha + despill
for both green and magenta backgrounds.

Usage:
    # Dry run on a single move folder (shows stats, no changes)
    python cleanup_bg.py output/captures/FOX/green/right/jab --bg magenta --dry-run

    # Clean a single move folder
    python cleanup_bg.py output/captures/FOX/green/right/jab --bg magenta

    # Clean an entire character (auto-detects bg per costume)
    python cleanup_bg.py output/captures/FOX --auto

    # Clean everything
    python cleanup_bg.py output/captures --auto

    # Preview: save before/after comparison images instead of overwriting
    python cleanup_bg.py output/captures/FOX/green/right/jab --bg magenta --preview
"""

import argparse
import os
import sys
import json
import glob
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import cpu_count

import cv2
import numpy as np
from PIL import Image


# Same override table as frame_grabber.py — green costumes use magenta bg
BG_COSTUME_OVERRIDES = {
    "FOX": {"green": "magenta"}, "FALCO": {"green": "magenta"},
    "LINK": {"green": "magenta"}, "YLINK": {"green": "magenta"},
    "LUIGI": {"green": "magenta"}, "SAMUS": {"green": "magenta"},
    "YOSHI": {"green": "magenta"}, "KIRBY": {"green": "magenta"},
    "PICHU": {"green": "magenta"}, "PIKACHU": {"green": "magenta"},
    "JIGGLYPUFF": {"green": "magenta"}, "GANONDORF": {"green": "magenta"},
    "DK": {"green": "magenta"}, "BOWSER": {"green": "magenta"},
    "MARTH": {"green": "magenta"}, "ROY": {"green": "magenta"},
    "PEACH": {"green": "magenta"}, "MEWTWO": {"green": "magenta"},
    "ZELDA": {"green": "magenta"}, "SHEIK": {"green": "magenta"},
    "POPO": {"green": "magenta"}, "NESS": {"green": "magenta"},
    "GAMEANDWATCH": {"green": "magenta"}, "CPTFALCON": {"green": "magenta"},
    "DOC": {"green": "magenta"},
}

# GFX sessions always use black bg
DEFAULT_BG = "green"


def detect_bg_color(path):
    """Infer bg_color from the directory path.

    Expected structure: captures/{CHARACTER}/{COSTUME}/{facing}/{move}/
    GFX folders (ending in _gfx) used black bg.
    """
    parts = path.rstrip("/").split("/")

    # Find the captures root to orient ourselves
    try:
        cap_idx = parts.index("captures")
    except ValueError:
        return DEFAULT_BG

    remaining = parts[cap_idx + 1:]  # [CHARACTER, COSTUME, facing, move]

    if len(remaining) < 2:
        return None  # directory level too high to determine

    character = remaining[0]
    costume = remaining[1]

    # Check if this is a GFX move folder
    if len(remaining) >= 4 and remaining[3].endswith("_gfx"):
        return "black"

    if character in BG_COSTUME_OVERRIDES and costume in BG_COSTUME_OVERRIDES[character]:
        return BG_COSTUME_OVERRIDES[character][costume]
    return DEFAULT_BG


def _build_edge_zone(a, edge_radius=5):
    """Build a mask of visible pixels within edge_radius of transparent areas.

    Uses 4x downscale for the dilate operation then upscales back — much faster
    on large images with no meaningful accuracy loss for edge detection.
    """
    visible = a > 0
    transparent = a == 0
    if not np.any(transparent) or not np.any(visible):
        return visible

    h, w = a.shape
    scale = 4
    small_h, small_w = h // scale, w // scale
    # Downscale transparent mask
    small_trans = cv2.resize(transparent.astype(np.uint8), (small_w, small_h),
                             interpolation=cv2.INTER_NEAREST)
    # Dilate at reduced resolution (radius also scales down, min 2)
    small_radius = max(edge_radius // scale, 2)
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (small_radius * 2 + 1, small_radius * 2 + 1))
    small_dilated = cv2.dilate(small_trans, kernel, iterations=1)
    # Upscale back
    near_edge = cv2.resize(small_dilated, (w, h),
                           interpolation=cv2.INTER_NEAREST).astype(bool)
    return visible & near_edge


def _detect_bg_pixels(r, g, b, hue, sat, val, bg_color):
    """Detect background and fringe pixels. Returns (is_bg, is_fringe, excess, extras).

    extras is a dict with despill values depending on bg_color.
    """
    if bg_color == "green":
        is_bg = (hue >= 35) & (hue <= 85) & (sat > 100) & (val > 100) & \
                (g > r * 1.5) & (g > b * 1.5)
        is_fringe = (hue >= 30) & (hue <= 90) & (sat > 50) & \
                    (g > r * 1.2) & (g > b * 1.2) & ~is_bg
        max_rb = np.maximum(r, b)
        excess = np.clip(g - max_rb, 0, 255)
        extras = {"despilled_g": np.clip(g - excess, 0, 255)}
        fringe_alpha = np.clip(255 - excess * 3, 0, 255)

    elif bg_color == "magenta":
        is_bg = ((hue >= 140) | (hue <= 10)) & (sat > 80) & (val > 100) & \
                (r > 120) & (b > 120) & (g < r * 0.6) & (g < b * 0.6)
        is_fringe = ((hue >= 130) | (hue <= 15)) & (sat > 40) & \
                    (r > 80) & (b > 80) & (g < r * 0.8) & (g < b * 0.8) & ~is_bg
        avg_rb = (r + b) / 2
        excess = np.clip(avg_rb - g, 0, 255)
        extras = {
            "despilled_r": np.clip(r - excess * 0.5, 0, 255),
            "despilled_b": np.clip(b - excess * 0.5, 0, 255),
        }
        fringe_alpha = np.clip(255 - excess * 2, 0, 255)

    elif bg_color == "yellow":
        is_bg = (hue >= 20) & (hue <= 35) & (sat > 100) & (val > 150)
        is_fringe = (hue >= 15) & (hue <= 40) & (sat > 50) & ~is_bg
        excess = np.clip((r + g) / 2 - b, 0, 255)
        extras = {}
        fringe_alpha = np.clip(255 - excess * 2, 0, 255)

    elif bg_color == "black":
        is_bg = (val < 20) & (sat < 50)
        is_fringe = (val < 50) & (sat < 80) & ~is_bg
        excess = val.astype(np.float32)
        extras = {}
        fringe_alpha = np.clip(val.astype(np.float32) * 5, 0, 255)

    else:
        h, w = r.shape
        z = np.zeros((h, w), dtype=bool)
        return z, z, np.zeros_like(r), {}, np.full_like(r, 255)

    return is_bg, is_fringe, excess, extras, fringe_alpha


def cleanup_frame(arr, bg_color, erode_px=1, edge_radius=5):
    """Clean residual background from a single RGBA numpy array.

    Returns cleaned array. Edge-aware: only cleans bg-colored pixels near
    the transparency boundary, preserving interior pixels.
    """
    r = arr[:, :, 0].astype(np.float32)
    g = arr[:, :, 1].astype(np.float32)
    b = arr[:, :, 2].astype(np.float32)
    a = arr[:, :, 3].copy()

    edge_zone = _build_edge_zone(a, edge_radius)

    # Convert to HSV for color detection
    bgr = cv2.cvtColor(arr[:, :, :3], cv2.COLOR_RGB2BGR)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

    is_bg, is_fringe, excess, extras, fringe_alpha = _detect_bg_pixels(
        r, g, b, hue, sat, val, bg_color)

    # Restrict to edge zone
    is_bg = is_bg & edge_zone
    is_fringe = is_fringe & edge_zone

    # Apply alpha changes
    new_alpha = a.astype(np.float32)
    new_alpha[is_bg] = 0
    new_alpha[is_fringe] = np.minimum(new_alpha[is_fringe], fringe_alpha[is_fringe])

    # Despill
    despill_mask = is_fringe | is_bg
    if bg_color == "green":
        arr[:, :, 1] = np.where(despill_mask, extras["despilled_g"].astype(np.uint8), arr[:, :, 1])
    elif bg_color == "magenta":
        arr[:, :, 0] = np.where(despill_mask, extras["despilled_r"].astype(np.uint8), arr[:, :, 0])
        arr[:, :, 2] = np.where(despill_mask, extras["despilled_b"].astype(np.uint8), arr[:, :, 2])

    # Morphological cleanup: erode alpha to eat fringe
    if erode_px > 0:
        alpha_binary = (new_alpha > 0).astype(np.uint8)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (erode_px * 2 + 1, erode_px * 2 + 1))
        eroded = cv2.erode(alpha_binary, kernel, iterations=1)
        new_alpha[(alpha_binary > 0) & (eroded == 0)] = 0

    # Smooth alpha edges
    alpha_u8 = np.clip(new_alpha, 0, 255).astype(np.uint8)
    blurred = cv2.GaussianBlur(alpha_u8, (3, 3), 0.5)
    edge_detect = cv2.Laplacian(alpha_u8, cv2.CV_8U)
    alpha_u8 = np.where(edge_detect > 0, blurred, alpha_u8)

    arr[:, :, 3] = alpha_u8
    return arr


def _has_edge_residual(arr, bg_color):
    """Quick check: does this frame have any bg-colored pixels near the alpha edge?

    Uses cheap RGB-only check (no HSV) to skip frames that are already clean.
    """
    r, g, b = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int)
    a = arr[:, :, 3]
    visible = a > 0

    if bg_color == "green":
        candidates = visible & (g > 150) & (g > r * 1.5) & (g > b * 1.5)
    elif bg_color == "magenta":
        candidates = visible & (r > 120) & (b > 120) & (g < 80)
    elif bg_color == "yellow":
        candidates = visible & (r > 150) & (g > 150) & (b < 80)
    elif bg_color == "black":
        candidates = visible & ((r + g + b) < 30)
    else:
        return False

    return np.any(candidates)


def analyze_frame(arr, bg_color, edge_radius=5):
    """Return stats about residual background pixels near the alpha edge."""
    a = arr[:, :, 3]

    stats = {
        "transparent": int(np.sum(a == 0)),
        "opaque": int(np.sum(a == 255)),
        "partial": int(np.sum((a > 0) & (a < 255))),
    }

    # Quick check before expensive edge zone computation
    if not _has_edge_residual(arr, bg_color):
        stats["residual"] = 0
        return stats

    r, g, b = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int)
    edge_zone = _build_edge_zone(a, edge_radius)

    if bg_color == "green":
        residual = edge_zone & (g > 150) & (g > r * 1.5) & (g > b * 1.5)
    elif bg_color == "magenta":
        residual = edge_zone & (r > 120) & (b > 120) & (g < 80)
    elif bg_color == "yellow":
        residual = edge_zone & (r > 150) & (g > 150) & (b < 80)
    elif bg_color == "black":
        residual = edge_zone & ((r + g + b) < 30)
    else:
        residual = np.zeros_like(a, dtype=bool)

    stats["residual"] = int(np.sum(residual))
    return stats


def _get_visible_bbox(a, pad=10):
    """Get bounding box of visible pixels with padding. Returns (r1, r2, c1, c2) or None."""
    rows = np.any(a > 0, axis=1)
    cols = np.any(a > 0, axis=0)
    if not np.any(rows):
        return None
    rmin, rmax = np.where(rows)[0][[0, -1]]
    cmin, cmax = np.where(cols)[0][[0, -1]]
    h, w = a.shape
    # Pad the bbox to include edge zone
    return (max(0, rmin - pad), min(h, rmax + pad + 1),
            max(0, cmin - pad), min(w, cmax + pad + 1))


def _process_one_frame(args):
    """Worker: process a single frame. Returns (filename, residual_before, residual_after, touched)."""
    path, bg_color, erode_px, dry_run, preview, preview_dir = args
    f = os.path.basename(path)

    img = Image.open(path).convert("RGBA")
    arr = np.array(img)

    # Quick check — skip if no bg-colored pixels visible at all
    if not _has_edge_residual(arr, bg_color):
        return f, 0, 0, False

    # Crop to bounding box of visible pixels for speed
    bbox = _get_visible_bbox(arr[:, :, 3])
    if bbox is None:
        return f, 0, 0, False

    r1, r2, c1, c2 = bbox
    crop = arr[r1:r2, c1:c2].copy()

    before = analyze_frame(crop, bg_color)
    if before["residual"] == 0:
        return f, 0, 0, False

    cleaned_crop = cleanup_frame(crop.copy(), bg_color, erode_px=erode_px)
    after = analyze_frame(cleaned_crop, bg_color)

    if not dry_run:
        if preview:
            os.makedirs(preview_dir, exist_ok=True)
            comparison = np.hstack([crop, cleaned_crop])
            Image.fromarray(comparison).save(os.path.join(preview_dir, f))
        else:
            arr[r1:r2, c1:c2] = cleaned_crop
            Image.fromarray(arr).save(path)

    return f, before["residual"], after["residual"], True


def process_directory(move_dir, bg_color, dry_run=False, preview=False, erode_px=1, verbose=True):
    """Process all PNGs in a single move directory.

    Returns (num_processed, total_residual_before, total_residual_after).
    """
    files = sorted(
        [f for f in os.listdir(move_dir) if f.endswith(".png") and not f.startswith("_")
         and f[0].isdigit()],
        key=lambda f: int(os.path.splitext(f)[0].lstrip("0") or "0"),
    )

    if not files:
        return 0, 0, 0

    preview_dir = os.path.join(move_dir, "_preview") if preview else None
    total_before = 0
    total_after = 0
    processed = 0

    for f in files:
        path = os.path.join(move_dir, f)
        fname, bef, aft, touched = _process_one_frame(
            (path, bg_color, erode_px, dry_run, preview, preview_dir))
        total_before += bef
        total_after += aft
        if touched:
            processed += 1
            if verbose and dry_run and bef > 0:
                print(f"  {fname}: {bef} residual -> {aft}")

    return processed, total_before, total_after


def find_move_dirs(root_dir):
    """Find all move directories (contain numbered PNGs) under root."""
    move_dirs = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        # Skip preview directories
        dirnames[:] = [d for d in dirnames if d != "_preview"]
        # A move dir has numbered PNGs like 000.png, 001.png
        has_frames = any(f.endswith(".png") and f[0].isdigit() for f in filenames)
        if has_frames:
            move_dirs.append(dirpath)
    return sorted(move_dirs)


def _process_dir_worker(i, move_dir, bg_color, root_path, dry_run, preview, erode_px):
    """Top-level worker for ProcessPoolExecutor (must be picklable)."""
    rel = os.path.relpath(move_dir, root_path)
    n_files = len([f for f in os.listdir(move_dir) if f.endswith(".png") and f[0].isdigit()])
    processed, before, after = process_directory(
        move_dir, bg_color,
        dry_run=dry_run, preview=preview,
        erode_px=erode_px, verbose=False)
    return i, rel, n_files, bg_color, processed, before, after


def main():
    parser = argparse.ArgumentParser(description="Clean residual background from frame_grabber output")
    parser.add_argument("path", help="Move directory, character directory, or captures root")
    parser.add_argument("--bg", choices=["green", "magenta", "yellow", "black"],
                        help="Background color to remove (required unless --auto)")
    parser.add_argument("--auto", action="store_true",
                        help="Auto-detect bg color per directory from path structure")
    parser.add_argument("--dry-run", action="store_true",
                        help="Analyze without modifying files")
    parser.add_argument("--preview", action="store_true",
                        help="Save before/after comparisons to _preview/ subdirs")
    parser.add_argument("--erode", type=int, default=1,
                        help="Erosion radius in pixels (default: 1, 0 to disable)")
    parser.add_argument("--skip-gfx", action="store_true",
                        help="Skip _gfx directories (black bg, slow, low improvement)")
    parser.add_argument("--workers", "-j", type=int, default=1,
                        help=f"Parallel directory workers (default: 1, max: {cpu_count()})")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Print per-frame details")
    args = parser.parse_args()

    if not args.auto and not args.bg:
        parser.error("Either --bg or --auto is required")

    path = os.path.abspath(args.path)
    if not os.path.isdir(path):
        print(f"Error: {path} is not a directory")
        sys.exit(1)

    # Find all move directories
    move_dirs = find_move_dirs(path)
    if not move_dirs:
        # Maybe the path itself is a move dir
        has_frames = any(f.endswith(".png") and f[0].isdigit() for f in os.listdir(path))
        if has_frames:
            move_dirs = [path]
        else:
            print("No frame directories found")
            sys.exit(1)

    total_processed = 0
    total_before = 0
    total_after = 0
    skipped = 0

    mode = "DRY RUN" if args.dry_run else ("PREVIEW" if args.preview else "CLEANUP")
    print(f"[{mode}] Found {len(move_dirs)} move directories (workers={args.workers})",
          flush=True)

    # Build work list with bg colors resolved
    work = []
    for move_dir in move_dirs:
        if args.auto:
            bg_color = detect_bg_color(move_dir)
            if bg_color is None:
                skipped += 1
                continue
        else:
            bg_color = args.bg
        if args.skip_gfx and bg_color == "black":
            skipped += 1
            continue
        work.append((move_dir, bg_color))

    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = {
                pool.submit(_process_dir_worker, i, md, bg, path,
                            args.dry_run, args.preview, args.erode): i
                for i, (md, bg) in enumerate(work)
            }
            for future in as_completed(futures):
                i, rel, n_files, bg_color, processed, before, after = future.result()
                total_processed += processed
                total_before += before
                total_after += after
                status = f"[{i+1}/{len(work)}] {rel} ({n_files} frames, bg={bg_color})"
                if before > 0:
                    pct = (1 - after / before) * 100 if before > 0 else 0
                    print(f"{status} -> {processed} touched, {before}->{after} ({pct:.0f}%)")
                else:
                    print(f"{status} clean")
    else:
        for i, (move_dir, bg_color) in enumerate(work):
            _, rel, n_files, bg_color, processed, before, after = _process_dir_worker(
                i, move_dir, bg_color, path,
                args.dry_run, args.preview, args.erode)
            total_processed += processed
            total_before += before
            total_after += after

            print(f"[{i+1}/{len(work)}] {rel} ({n_files} frames, bg={bg_color})", end="")
            if before > 0:
                pct = (1 - after / before) * 100 if before > 0 else 0
                print(f" -> {processed} touched, {before}->{after} ({pct:.0f}%)")
            else:
                print(" clean")

    print(f"\nDone. {total_processed} frames processed across {len(work)} directories.")
    print(f"Total residual pixels: {total_before} -> {total_after}")
    if skipped:
        print(f"Skipped {skipped} directories (couldn't detect bg)")


if __name__ == "__main__":
    # Unbuffer stdout for real-time progress
    sys.stdout.reconfigure(line_buffering=True)
    main()
