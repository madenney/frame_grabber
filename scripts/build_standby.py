#!/usr/bin/env python3
"""Build a long, loopable standby/waiting-screen video for the Melee stream.

Concatenates every captured move into one silent 1920x1080 H.264 MP4, in
randomized order, with each move played back-to-back N times (default 3).

Source is the per-frame PNGs in output/captures (not the sibling GIFs): the
GIFs are 256-color with 1-bit alpha, and the PNGs sit right next to them with
full RGBA. Transparent pixels are composited onto a solid background -- they
must NOT be flattened by simply dropping alpha, because despill leaves junk
RGB behind in fully-transparent pixels (see crop_to_union_bbox in
frame_grabber.py).

Framing: every capture shares the same camera (P1-locked, +10 Y offset) and the
same render scale, so a single fixed crop window gives every clip an identical
character scale -- the whole thing reads as one continuous piece. Scale-to-fit
per clip would NOT: it would blow small moves up and shrink big ones.

Two-stage render:
  A. each move -> a normalized MPEG-TS segment (parallel, the slow part)
  B. concat those segments (each listed N times) with stream copy -> final MP4

Usage:
    venv/bin/python scripts/build_standby.py --preview        # ~10 clips
    venv/bin/python scripts/build_standby.py --full           # everything
"""
import argparse
import json
import os
import random
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAPTURES = os.path.join(ROOT, "output", "captures")
STANDBY = os.path.join(ROOT, "output", "standby")
SEGMENTS = os.path.join(STANDBY, "segments")

# --- Framing -----------------------------------------------------------------
# All captures are 2112px tall (widths are 3755 or 2570 -- different horizontal
# FOV, same vertical scale, so character pixel size is consistent across both).
# The crop window is exactly 16:9 so the downscale to 1920x1080 never distorts.
OUT_W, OUT_H = 1920, 1080
# Crop height sets the zoom. Measured over 400 moves, per-frame character height
# lands at roughly (620/CROP_H) of the output frame, and the share of moves whose
# travel takes some part of the character briefly out of frame is:
#   1404 -> ~44% tall, 31% ever clip | 1240 -> ~50%, 38% | 1080 -> ~57%, 49%
# 1240 is the default: characters read large without chopping many travelling moves.
CROP_H = 1240
CROP_Y_CENTER = 0.55   # measured: puts per-frame character center at 0.494 of output


def crop_w(crop_h):
    """16:9 window so the downscale to 1920x1080 never distorts. The narrower
    (2570px) captures cap how wide the window can be."""
    return min(round(crop_h * 16 / 9), 2570)

# Near-black rather than pure black: black costumes (Ganondorf, Falcon, Link)
# disappear into #000 at stream bitrates. Reads as black on a stream.
BG_COLOR = "0x0d0d12"

FPS = 30
# Captures are 60fps game frames. At SPEED="half" each captured frame becomes one
# 30fps output frame -- every frame is shown, motion plays at half real speed.
# At SPEED="real" every other frame is dropped to hit real-time at 30fps.
DEFAULT_SPEED = "half"

REPEATS = 3
PREVIEW_CLIPS = 10

# Threads per ffmpeg. Default workers is chosen so workers * FFMPEG_THREADS
# leaves cores free for the rest of the machine -- see render_segment().
FFMPEG_THREADS = 2
DEFAULT_WORKERS = max(1, (os.cpu_count() or 4) // 4)   # 24 cores -> 6 workers


def move_dirs():
    """Every captured move dir, identified by having rendered PNG frames.

    Do NOT key off "{dirname}.gif": the GFX double-suffix bug means dir
    side_b_gfx_gfx/ holds files named side_b_gfx.*, so a dirname match silently
    drops all 437 GFX moves. PNG frames are always 000.png.
    """
    out = []
    for dirpath, _dirnames, filenames in os.walk(CAPTURES):
        if "000.png" in filenames:
            out.append(dirpath)
    return sorted(out)


def small_gif(move_dir):
    """The {move}_small.gif in a dir, found by glob -- see move_dirs()."""
    import glob as _glob
    hits = _glob.glob(os.path.join(move_dir, "*_small.gif"))
    return hits[0] if hits else None


def label(d):
    """FOX/green/right/fsmash -> readable id, also used as the segment filename."""
    return "__".join(os.path.relpath(d, CAPTURES).split(os.sep))


def measure_center(move_dir):
    """Median per-frame content center of a move, as (x, y) fractions of the frame.

    Read off the 320px {move}_small.gif rather than the full-res PNGs -- 76KB vs
    3.5MB, and fractional coordinates survive the downscale unchanged. The MEDIAN
    across frames (not the union bbox) is what we want: it ignores the few frames
    at the extremes of a travelling move, and resists a connecting opponent who
    only enters frame for part of the clip.
    """
    from PIL import Image, ImageSequence
    gif = small_gif(move_dir)
    if not gif:
        return None
    xs, ys = [], []
    try:
        im = Image.open(gif)
        for fr in ImageSequence.Iterator(im):
            a = fr.convert("RGBA").getchannel("A")
            bb = a.point(lambda v: 255 if v > 8 else 0).getbbox()
            if not bb:
                continue
            w, h = fr.size
            xs.append((bb[0] + bb[2]) / 2 / w)
            ys.append((bb[1] + bb[3]) / 2 / h)
    except Exception:
        return None
    if not xs:
        return None
    xs.sort(); ys.sort()
    return (xs[len(xs) // 2], ys[len(ys) // 2])


def load_centers(dirs, workers):
    """Per-move centers, cached to disk (measuring all 4559 takes ~1 min)."""
    cache_path = os.path.join(STANDBY, "centers.json")
    cache = {}
    if os.path.exists(cache_path):
        try:
            cache = json.load(open(cache_path))
        except Exception:
            cache = {}
    todo = [d for d in dirs if label(d) not in cache]
    if todo:
        print(f"[standby] measuring centers for {len(todo)} moves ...", flush=True)
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for d, c in zip(todo, ex.map(measure_center, todo, chunksize=16)):
                cache[label(d)] = c
        os.makedirs(STANDBY, exist_ok=True)
        with open(cache_path, "w") as f:
            json.dump(cache, f)
    return cache


def build_filter(crop_h, center=None):
    """Uniform crop SIZE (so every character is at the same scale) with a per-clip
    OFFSET (so every character is centered). clip() keeps the window on-canvas."""
    cw = crop_w(crop_h)
    if center:
        cx, cy = center
        x = f"clip(iw*{cx:.4f}-{cw // 2}\\,0\\,iw-{cw})"
        y = f"clip(ih*{cy:.4f}-{crop_h // 2}\\,0\\,ih-{crop_h})"
    else:
        x = f"(iw-{cw})/2"
        y = f"ih*{CROP_Y_CENTER}-{crop_h // 2}"
    return (
        f"[0:v]crop={cw}:{crop_h}:{x}:{y},"
        f"scale={OUT_W}:{OUT_H}:flags=lanczos,format=rgba[fg];"
        f"[1:v][fg]overlay=0:0:shortest=1,format=yuv420p[v]"
    )


def render_segment(task):
    """Render one move dir to a normalized .ts segment. Runs in a worker process."""
    move_dir, seg_path, speed, crf, crop_h, center = task
    if os.path.exists(seg_path) and os.path.getsize(seg_path) > 0:
        return (move_dir, seg_path, True, "cached")

    in_rate = FPS if speed == "half" else 60
    # Thread caps are load-bearing, not tuning. Each ffmpeg sizes its own decode,
    # filter and x264 thread pools from the core count, so N workers oversubscribe
    # by ~N*cores unless pinned: -j 20 unpinned drove load average to 121 on a
    # 24-core box and starved the machine. Keep workers * THREADS <= cores, and
    # nice the whole thing so it can never outrank an interactive shell.
    cmd = [
        "nice", "-n", "15",
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-threads", str(FFMPEG_THREADS),
        "-filter_threads", "1", "-filter_complex_threads", "1",
        "-framerate", str(in_rate), "-start_number", "0",
        "-i", os.path.join(move_dir, "%03d.png"),
        "-f", "lavfi", "-i", f"color=c={BG_COLOR}:s={OUT_W}x{OUT_H}:r={FPS}",
        "-filter_complex", build_filter(crop_h, center),
        "-map", "[v]", "-an",
        "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
        "-x264-params", f"threads={FFMPEG_THREADS}:lookahead_threads=1",
        "-profile:v", "high", "-level", "4.0", "-pix_fmt", "yuv420p",
        # Fixed GOP + IDR at frame 0 so segments concat with stream copy cleanly.
        "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0",
        "-bf", "2",
        "-f", "mpegts", seg_path,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(seg_path):
        return (move_dir, seg_path, False, r.stderr.strip()[:300])
    return (move_dir, seg_path, True, "ok")


def concat(segments, repeats, out_path):
    """Concat segments (each repeated N times) into one MP4 via stream copy."""
    list_path = out_path + ".concat.txt"
    with open(list_path, "w") as f:
        for seg in segments:
            for _ in range(repeats):
                f.write(f"file '{seg}'\n")
    cmd = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", list_path,
        "-c", "copy", "-movflags", "+faststart",
        "-fflags", "+genpts",
        out_path,
    ]
    subprocess.run(cmd, check=True)
    os.remove(list_path)


def probe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip()
    return float(out) if out else 0.0


def hms(secs):
    h, rem = divmod(int(secs), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s"


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true",
                      help=f"Render a ~{PREVIEW_CLIPS}-clip sample for approval")
    mode.add_argument("--full", action="store_true", help="Render everything")
    ap.add_argument("--repeats", type=int, default=REPEATS,
                    help=f"Times each move plays back-to-back (default {REPEATS})")
    ap.add_argument("--speed", choices=["half", "real"], default=DEFAULT_SPEED,
                    help="half = every captured frame shown at 30fps (default); "
                         "real = real-time, drops every other frame")
    ap.add_argument("--clips", type=int, default=PREVIEW_CLIPS,
                    help="Number of clips in --preview mode")
    ap.add_argument("--seed", type=int, default=None, help="Shuffle seed")
    ap.add_argument("--exclude-opponent", action="store_true",
                    help="Drop moves flagged by detect_opponent.py (reads "
                         "output/standby/opponent.json)")
    ap.add_argument("--fixed-center", action="store_true",
                    help="Center every clip on the frame center instead of on its "
                         "own measured content center")
    ap.add_argument("--crop-h", type=int, default=CROP_H,
                    help=f"Zoom: source crop height (default {CROP_H}; "
                         "smaller = character larger, more travel clipping)")
    ap.add_argument("--crf", type=int, default=20, help="x264 CRF (default 20)")
    ap.add_argument("-j", "--workers", type=int, default=DEFAULT_WORKERS,
                    help=f"Parallel ffmpeg processes (default {DEFAULT_WORKERS}). "
                         f"Each uses {FFMPEG_THREADS} threads -- keep "
                         f"workers*{FFMPEG_THREADS} well under {os.cpu_count()} cores.")
    ap.add_argument("--out", default=None, help="Output .mp4 path")
    ap.add_argument("--keep-segments", action="store_true",
                    help="Keep intermediate .ts segments for reuse")
    args = ap.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not on PATH")

    dirs = move_dirs()
    if not dirs:
        sys.exit(f"no captured moves found under {CAPTURES}")

    if args.exclude_opponent:
        opp_path = os.path.join(STANDBY, "opponent.json")
        if not os.path.exists(opp_path):
            sys.exit(f"{opp_path} not found -- run scripts/detect_opponent.py --all")
        opp = json.load(open(opp_path))
        drop = {k for k, v in opp.items() if v.get("flag")}
        before = len(dirs)
        dirs = [d for d in dirs if os.path.relpath(d, CAPTURES) not in drop]
        print(f"[standby] excluded {before - len(dirs)} moves with the CPU "
              f"opponent in frame")

    rng = random.Random(args.seed)
    rng.shuffle(dirs)

    if args.preview:
        # Force in a black costume (worst case against a near-black background) and
        # a GFX move (widest framing), then fill out with distinct characters.
        picked = []
        for probe in (lambda d: os.sep + "black" + os.sep in d,
                      lambda d: "_gfx" in os.path.basename(d)):
            hit = next((d for d in dirs if probe(d) and d not in picked), None)
            if hit:
                picked.append(hit)
        seen = {os.path.relpath(d, CAPTURES).split(os.sep)[0] for d in picked}
        for d in dirs:
            if len(picked) >= args.clips:
                break
            ch = os.path.relpath(d, CAPTURES).split(os.sep)[0]
            if ch not in seen:
                seen.add(ch)
                picked.append(d)
        dirs = picked
        rng.shuffle(dirs)

    tag = "preview" if args.preview else "full"
    out_path = args.out or os.path.join(
        STANDBY, f"melee_standby_{tag}_x{args.repeats}_{args.speed}_z{args.crop_h}.mp4")
    os.makedirs(STANDBY, exist_ok=True)
    # Segments are keyed by every setting that changes their pixels, so reruns
    # with the same framing reuse them and a zoom change never silently mixes.
    seg_dir = os.path.join(SEGMENTS, f"{args.speed}_crf{args.crf}_z{args.crop_h}"
                                     f"{'_fc' if args.fixed_center else ''}")
    os.makedirs(seg_dir, exist_ok=True)

    print(f"[standby] {len(dirs)} moves x{args.repeats} | speed={args.speed} "
          f"| {OUT_W}x{OUT_H}@{FPS} crf={args.crf} | workers={args.workers}")
    centers = {} if args.fixed_center else load_centers(dirs, args.workers)
    print(f"[standby] crop {crop_w(args.crop_h)}x{args.crop_h} -> {OUT_W}x{OUT_H}, "
          f"bg {BG_COLOR}, centering="
          f"{'fixed' if args.fixed_center else 'per-clip'}")

    tasks = [(d, os.path.join(seg_dir, label(d) + ".ts"), args.speed, args.crf,
              args.crop_h, centers.get(label(d))) for d in dirs]

    done, failed = 0, []
    segments = []
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(render_segment, t): t for t in tasks}
        for fut in as_completed(futs):
            move_dir, seg_path, ok, msg = fut.result()
            done += 1
            if ok:
                segments.append((move_dir, seg_path))
            else:
                failed.append((move_dir, msg))
                print(f"  FAILED {label(move_dir)}: {msg}", flush=True)
            if done % 100 == 0 or done == len(tasks):
                print(f"  [{done}/{len(tasks)}] segments", flush=True)

    if not segments:
        sys.exit("no segments rendered")

    # Restore the shuffled order (as_completed returns out of order).
    order = {d: i for i, d in enumerate(dirs)}
    segments.sort(key=lambda s: order[s[0]])
    seg_paths = [s for _, s in segments]

    print(f"[standby] concatenating {len(seg_paths)} segments x{args.repeats} ...")
    concat(seg_paths, args.repeats, out_path)

    dur = probe_duration(out_path)
    size = os.path.getsize(out_path)
    print(f"\n[standby] {out_path}")
    print(f"[standby] {hms(dur)} | {size/1e9:.2f} GB | {len(seg_paths)} moves "
          f"x{args.repeats} = {len(seg_paths)*args.repeats} clips")
    if failed:
        print(f"[standby] {len(failed)} moves failed to render")

    manifest = out_path + ".order.json"
    with open(manifest, "w") as f:
        json.dump({"speed": args.speed, "repeats": args.repeats, "fps": FPS,
                   "resolution": [OUT_W, OUT_H], "bg": BG_COLOR,
                   "crop": [crop_w(args.crop_h), args.crop_h, CROP_Y_CENTER],
                   "duration_sec": dur, "seed": args.seed,
                   "order": [label(d) for d, _ in segments]}, f, indent=1)
    print(f"[standby] play order -> {manifest}")

    if not args.keep_segments and args.full:
        print("[standby] (segments kept for reuse; delete "
              f"{seg_dir} to reclaim disk)")


if __name__ == "__main__":
    main()
