#!/usr/bin/env python3
"""Regenerate per-move GIFs from the (cleaned) transparent PNG frames.

The MP4s are built from the raw AVI and keep the green/magenta background, so
they are unaffected by PNG edge cleanup. Both GIFs ({move}.gif and
{move}_small.gif) are built from the %03d.png frames, so after a cleanup_bg.py
pass they are stale and must be rebuilt. This needs only the PNGs + ffmpeg —
no AVI, no Dolphin re-render.

The ffmpeg commands mirror generate_video_outputs() in frame_grabber.py.

Usage:
    python regen_gifs.py output/captures            # all moves
    python regen_gifs.py output/captures/FOX        # one character
    python regen_gifs.py output/captures/FOX/green/right/jab   # one move
    python regen_gifs.py output/captures --skip-gfx -j 20
    python regen_gifs.py output/captures --dry-run
"""

import argparse
import os
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import cpu_count

FFMPEG_PATH = shutil.which("ffmpeg") or "ffmpeg"


def find_move_dirs(root_dir):
    """Find all directories containing numbered PNG frames (000.png, ...)."""
    move_dirs = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith("_")]
        if any(f.endswith(".png") and f[0].isdigit() for f in filenames):
            move_dirs.append(dirpath)
    return sorted(move_dirs)


def regen_one(move_dir):
    """Rebuild {move}.gif and {move}_small.gif from the PNG frames in move_dir.

    Returns (move_dir, status) where status is 'ok', 'no-frames', or 'error: ...'.
    """
    move_name = os.path.basename(move_dir.rstrip("/"))
    png_pattern = os.path.join(move_dir, "%03d.png")
    # Confirm at least one numbered frame exists
    if not any(f.endswith(".png") and f[0].isdigit() for f in os.listdir(move_dir)):
        return move_dir, "no-frames"

    png_input = ["-framerate", "60", "-start_number", "0", "-i", png_pattern]
    gif_path = os.path.join(move_dir, f"{move_name}.gif")
    gif_small_path = os.path.join(move_dir, f"{move_name}_small.gif")
    palette_path = os.path.join(move_dir, ".palette.png")

    try:
        # Full-resolution GIF via diff palette
        subprocess.run([FFMPEG_PATH, "-y", *png_input,
                        "-vf", "palettegen=stats_mode=diff", palette_path],
                       capture_output=True, check=True)
        subprocess.run([FFMPEG_PATH, "-y", *png_input, "-i", palette_path,
                        "-lavfi",
                        "[0:v][1:v] paletteuse=dither=bayer:bayer_scale=5",
                        gif_path], capture_output=True, check=True)
        # 320px-wide preview GIF
        subprocess.run([FFMPEG_PATH, "-y", *png_input, "-vf",
                        "scale=320:-1:flags=lanczos,split[s0][s1];"
                        "[s0]palettegen=stats_mode=diff[p];"
                        "[s1][p]paletteuse=dither=bayer:bayer_scale=5",
                        gif_small_path], capture_output=True, check=True)
    except subprocess.CalledProcessError as e:
        return move_dir, f"error: ffmpeg rc={e.returncode}"
    finally:
        if os.path.exists(palette_path):
            os.remove(palette_path)

    return move_dir, "ok"


def main():
    ap = argparse.ArgumentParser(description="Regenerate per-move GIFs from cleaned PNG frames")
    ap.add_argument("path", help="captures root, character dir, or a single move dir")
    ap.add_argument("--skip-gfx", action="store_true",
                    help="Skip _gfx move dirs (their PNGs were not cleaned)")
    ap.add_argument("--workers", "-j", type=int, default=1,
                    help=f"Parallel workers (default 1, cores={cpu_count()})")
    ap.add_argument("--dry-run", action="store_true", help="List dirs, do nothing")
    args = ap.parse_args()

    root = os.path.abspath(args.path)
    if not os.path.isdir(root):
        print(f"Error: {root} is not a directory")
        sys.exit(1)

    move_dirs = find_move_dirs(root)
    if not move_dirs and any(f.endswith(".png") and f[0].isdigit() for f in os.listdir(root)):
        move_dirs = [root]
    if args.skip_gfx:
        move_dirs = [d for d in move_dirs if not os.path.basename(d).endswith("_gfx")]

    print(f"[regen-gifs] {len(move_dirs)} move dirs (workers={args.workers})", flush=True)
    if args.dry_run:
        for d in move_dirs:
            print("  " + os.path.relpath(d, root))
        return

    ok = errs = 0
    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(regen_one, d): d for d in move_dirs}
            for i, fut in enumerate(as_completed(futs)):
                d, status = fut.result()
                if status == "ok":
                    ok += 1
                else:
                    errs += 1
                    print(f"  [{status}] {os.path.relpath(d, root)}")
                if (i + 1) % 250 == 0:
                    print(f"  ...{i + 1}/{len(move_dirs)}", flush=True)
    else:
        for i, d in enumerate(move_dirs):
            _, status = regen_one(d)
            if status == "ok":
                ok += 1
            else:
                errs += 1
                print(f"  [{status}] {os.path.relpath(d, root)}")

    print(f"\nDone. {ok} regenerated, {errs} problems, {len(move_dirs)} total.")


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    main()
