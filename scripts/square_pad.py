#!/usr/bin/env python3
"""Pad already-cropped move frames to per-move squares (character centered).

Input is a tree of tight-cropped frames (see crop_frames.py) where every frame
in a move dir shares the same dimensions. This pads each move to N x N, where
N = the move's larger dimension, pasting every frame at the same centered offset
so the animation stays aligned. Non-destructive: writes to a separate --out tree.

Square frames give a uniform aspect ratio (handy for atlases / grids) at the
cost of transparent letterboxing on non-square moves. PNG compresses the added
transparency to near-nothing, so file size barely changes.

Usage:
    python square_pad.py output/captures_cropped --out output/captures_square -j 20
"""

import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import cpu_count

from PIL import Image


def _numbered_pngs(d):
    return sorted(
        [f for f in os.listdir(d) if f.endswith(".png") and f[0].isdigit()],
        key=lambda f: int(os.path.splitext(f)[0].lstrip("0") or "0"),
    )


def find_move_dirs(root):
    dirs = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if not d.startswith("_")]
        if any(f.endswith(".png") and f[0].isdigit() for f in fn):
            dirs.append(dp)
    return sorted(dirs)


def square_move_dir(args):
    """Pad every frame in one move dir to N x N centered. Returns (dir, status, N)."""
    move_dir, out_dir = args
    files = _numbered_pngs(move_dir)
    if not files:
        return move_dir, "no-frames", 0

    with Image.open(os.path.join(move_dir, files[0])) as im0:
        w, h = im0.size
    N = max(w, h)
    ox, oy = (N - w) // 2, (N - h) // 2

    os.makedirs(out_dir, exist_ok=True)
    for f in files:
        with Image.open(os.path.join(move_dir, f)) as im:
            im = im.convert("RGBA")
            canvas = Image.new("RGBA", (N, N), (0, 0, 0, 0))
            canvas.paste(im, (ox, oy))
            canvas.save(os.path.join(out_dir, f))
    return move_dir, "ok", N


def main():
    ap = argparse.ArgumentParser(description="Pad cropped frames to per-move squares")
    ap.add_argument("path", help="root of the cropped tree (or a single move dir)")
    ap.add_argument("--out", required=True, help="output root for the square tree")
    ap.add_argument("--workers", "-j", type=int, default=1,
                    help=f"Parallel workers (default 1, cores={cpu_count()})")
    args = ap.parse_args()

    root = os.path.abspath(args.path)
    out_root = os.path.abspath(args.out)
    if not os.path.isdir(root):
        print(f"Error: {root} is not a directory"); sys.exit(1)

    move_dirs = find_move_dirs(root)
    if not move_dirs and any(f.endswith(".png") and f[0].isdigit() for f in os.listdir(root)):
        move_dirs = [root]

    print(f"[square] {len(move_dirs)} move dirs -> {args.out} (workers={args.workers})",
          flush=True)
    work = [(d, os.path.join(out_root, os.path.relpath(d, root))) for d in move_dirs]

    ok = problems = 0
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(square_move_dir, w): w for w in work}
        for i, fut in enumerate(as_completed(futs)):
            d, status, N = fut.result()
            if status == "ok":
                ok += 1
            else:
                problems += 1
                print(f"  [{status}] {os.path.relpath(d, root)}")
            if (i + 1) % 250 == 0:
                print(f"  ...{i+1}/{len(work)}", flush=True)

    print(f"\nDone. {ok} squared, {problems} problems, {len(work)} total.")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    main()
