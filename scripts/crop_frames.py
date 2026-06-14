#!/usr/bin/env python3
"""Crop per-move PNG frames to the character's union bounding box.

Frames are saved at full render resolution, so the character occupies only a
few percent of the canvas. This crops every frame in a move to a single
rectangle: the union of the (alpha>0) bounding boxes across ALL frames in that
move, plus padding. Using one box per move (not per frame) keeps the animation
aligned — the character's motion within the move is preserved and the GIF still
plays smoothly.

The bbox is computed on the ALPHA channel only. Transparent pixels can retain
leftover RGB from despill, so a whole-image bbox would be too large.

Usage:
    python crop_frames.py output/captures --dry-run -j 20   # report savings
    python crop_frames.py output/captures -j 20             # crop in place
    python crop_frames.py output/captures/FOX               # one character
"""

import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import cpu_count

from PIL import Image


def _numbered_pngs(move_dir):
    return sorted(
        [f for f in os.listdir(move_dir)
         if f.endswith(".png") and f[0].isdigit()],
        key=lambda f: int(os.path.splitext(f)[0].lstrip("0") or "0"),
    )


def union_bbox(move_dir, files):
    """Union of alpha>0 bounding boxes across all frames. Returns (l,t,r,b) or None."""
    box = None
    for f in files:
        with Image.open(os.path.join(move_dir, f)) as im:
            bb = im.getchannel("A").getbbox()  # (l, t, r, b) of alpha>0, or None
        if bb is None:
            continue
        if box is None:
            box = list(bb)
        else:
            box[0] = min(box[0], bb[0])
            box[1] = min(box[1], bb[1])
            box[2] = max(box[2], bb[2])
            box[3] = max(box[3], bb[3])
    return tuple(box) if box else None


def _pad_box(box, W, H, pad_frac, pad_min):
    l, t, r, b = box
    pad = max(pad_min, round(pad_frac * max(r - l, b - t)))
    return (max(0, l - pad), max(0, t - pad),
            min(W, r + pad), min(H, b + pad))


def crop_move_dir(args):
    """Crop all frames in one move dir to the padded union bbox.

    If out_dir is given, cropped frames are written there (non-destructive,
    originals untouched); otherwise frames are overwritten in place.

    Returns (move_dir, status, old_px, new_px) where px is per-frame canvas area.
    """
    move_dir, pad_frac, pad_min, dry_run, out_dir = args
    files = _numbered_pngs(move_dir)
    if not files:
        return move_dir, "no-frames", 0, 0

    with Image.open(os.path.join(move_dir, files[0])) as im0:
        W, H = im0.size
    old_px = W * H

    box = union_bbox(move_dir, files)
    if box is None:
        return move_dir, "all-empty", old_px, old_px

    l, t, r, b = _pad_box(box, W, H, pad_frac, pad_min)
    new_px = (r - l) * (b - t)

    # When writing in place, skip dirs already tight (<1% to gain). When writing
    # to a separate tree we still emit the (already-tight) frames so the output
    # tree is complete.
    if out_dir is None and new_px >= old_px * 0.99:
        return move_dir, "already-tight", old_px, new_px

    if not dry_run:
        if out_dir is not None:
            os.makedirs(out_dir, exist_ok=True)
        for f in files:
            with Image.open(os.path.join(move_dir, f)) as im:
                im.load()
                cropped = im.crop((l, t, r, b))
            cropped.save(os.path.join(out_dir or move_dir, f))

    return move_dir, "ok", old_px, new_px


def find_move_dirs(root):
    dirs = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if not d.startswith("_")]
        if any(f.endswith(".png") and f[0].isdigit() for f in fn):
            dirs.append(dp)
    return sorted(dirs)


def main():
    ap = argparse.ArgumentParser(description="Crop move frames to character union bbox")
    ap.add_argument("path", help="captures root, character dir, or a single move dir")
    ap.add_argument("--pad-frac", type=float, default=0.02,
                    help="Padding as fraction of bbox max dimension (default 0.02)")
    ap.add_argument("--pad-min", type=int, default=8,
                    help="Minimum padding in pixels (default 8)")
    ap.add_argument("--out", default=None,
                    help="Write cropped frames to this root (mirrors input tree). "
                         "Non-destructive: originals untouched. Omit to crop in place.")
    ap.add_argument("--workers", "-j", type=int, default=1,
                    help=f"Parallel workers (default 1, cores={cpu_count()})")
    ap.add_argument("--dry-run", action="store_true", help="Report savings, change nothing")
    args = ap.parse_args()

    root = os.path.abspath(args.path)
    if not os.path.isdir(root):
        print(f"Error: {root} is not a directory"); sys.exit(1)

    out_root = os.path.abspath(args.out) if args.out else None
    move_dirs = find_move_dirs(root)
    if not move_dirs and any(f.endswith(".png") and f[0].isdigit() for f in os.listdir(root)):
        move_dirs = [root]

    mode = "DRY RUN" if args.dry_run else ("CROP->" + args.out if out_root else "CROP in place")
    print(f"[{mode}] {len(move_dirs)} move dirs (workers={args.workers})", flush=True)

    def out_for(d):
        return None if out_root is None else os.path.join(out_root, os.path.relpath(d, root))

    work = [(d, args.pad_frac, args.pad_min, args.dry_run, out_for(d)) for d in move_dirs]
    total_old = total_new = 0
    cropped = skipped = problems = 0

    def handle(res, i):
        nonlocal total_old, total_new, cropped, skipped, problems
        md, status, old, new = res
        if status == "ok":
            cropped += 1; total_old += old; total_new += new
        elif status in ("already-tight", "all-empty"):
            skipped += 1; total_old += old; total_new += old
        else:
            problems += 1
            print(f"  [{status}] {os.path.relpath(md, root)}")
        if (i + 1) % 250 == 0:
            print(f"  ...{i+1}/{len(work)}", flush=True)

    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(crop_move_dir, w): i for i, w in enumerate(work)}
            for done, fut in enumerate(as_completed(futs)):
                handle(fut.result(), done)
    else:
        for i, w in enumerate(work):
            handle(crop_move_dir(w), i)

    print(f"\nDone. {cropped} cropped, {skipped} already-tight/empty, {problems} problems.")
    if total_old:
        pct = (1 - total_new / total_old) * 100
        print(f"Avg canvas area: {total_old//max(1,cropped+skipped):,} -> "
              f"{total_new//max(1,cropped+skipped):,} px/frame "
              f"({pct:.1f}% pixels dropped overall)")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    main()
