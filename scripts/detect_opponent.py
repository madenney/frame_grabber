#!/usr/bin/env python3
"""Flag captured moves where the CPU opponent wandered into frame.

Phase 1 records P1 against a live P2 CPU, so travelling moves that connect drag
the opponent into the shot (Falcon's dash_attack knocks Mario across frame). For
a standby reel that reads as a stray second character.

Two stages, because the cheap signal alone is not good enough:

  1. SCREEN (fast, on the 320px {move}_small.gif): label connected components of
     the alpha mask and keep any move where a detached blob is a non-trivial
     fraction of the main body. Deliberately loose -- it only has to not miss.

  2. CONFIRM (on full-res PNGs, candidates only): check the detached blob's
     COLOUR against the known opponent. choose_opponent() in frame_grabber.py
     always fields MARIO (or FOX when the captured character is Mario), so a
     red+blue co-occurrence test identifies Mario's hat/shirt and overalls.

Size alone does not work: a knocked-back opponent tumbles into a compact shape
that overlaps the size range of a move's own effects. Measured on a hand-labelled
set, colour separates cleanly -- real opponents score red 0.30-0.38 / blue
0.14-0.21, while Luigi's fireball, Link's smoke, Roy's up_b flame and Ganondorf's
utilt smoke score <=0.02 (most do not even survive the alpha floor). Alpha
opacity was also tested as a discriminator and does NOT separate them.

ICE CLIMBERS ARE WHITELISTED: Nana is a second body that belongs to the character.

    venv/bin/python scripts/detect_opponent.py --sample 400    # inspect
    venv/bin/python scripts/detect_opponent.py --all -j 20     # write cache
"""
import argparse
import glob
import json
import os

import numpy as np
from PIL import Image, ImageSequence

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAPTURES = os.path.join(ROOT, "output", "captures")
CACHE = os.path.join(ROOT, "output", "standby", "opponent.json")

WHITELIST_CHARS = {"POPO"}      # Ice Climbers: Nana is part of the character

# --- stage 1: loose screen on the small GIF ---
S1_ALPHA_T = 8
S1_AREA_FRAC = 0.10
S1_H_FRAC = 0.25
S1_MIN_FRAME_FRAC = 0.10
S1_MAX_FRAMES = 24

# --- stage 2: colour confirm on full-res PNGs ---
S2_WIDTH = 400          # box-downscale width; keeps colour, kills stray specks
S2_ALPHA_T = 40         # semi-transparent GFX falls below this
S2_MIN_BLOB = 25        # px, at S2_WIDTH
S2_AREA_FRAC = 0.15
S2_MIN_SIG = 0.08       # min(red_frac, blue_frac) on the detached blob
# Colour alone is not sufficient: Dr. Mario's Megavitamin pill is a red-and-blue
# capsule and scores HIGHER than a real Mario (0.45 vs 0.14-0.28). Require the
# blob to be body-shaped too. Confirmed opponents measured ar 0.56-0.97 /
# hr 0.74-1.60; the pill sits at ar 0.17 / hr 0.40.
S2_MIN_AREA_RATIO = 0.35
S2_MIN_H_RATIO = 0.60
S2_FRAMES = 8
# Size-only fallback for MARIO captures, whose opponent is Fox (no colour test).
S2_FALLBACK_AREA = 0.60
S2_FALLBACK_H = 0.75


def label_components(mask):
    """Run-based connected-component labeling (8-connected). scipy is not
    installed in this venv. Returns (labels, [(area, height, label_id), ...])."""
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    parent = {}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    rows, nxt = [], 1
    for y in range(h):
        row = mask[y]
        if not row.any():
            rows.append([])
            continue
        d = np.diff(np.concatenate(([0], row.view(np.int8), [0])))
        runs = []
        for s, e in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            parent[nxt] = nxt
            runs.append((s, e, nxt))
            nxt += 1
        rows.append(runs)

    for y in range(1, h):
        for (s, e, lid) in rows[y]:
            for (ps, pe, plid) in rows[y - 1]:
                if ps <= e and s <= pe:
                    union(lid, plid)

    agg = {}
    for y, runs in enumerate(rows):
        for (s, e, lid) in runs:
            r = find(lid)
            labels[y, s:e] = r
            a = agg.setdefault(r, [0, y, y])
            a[0] += e - s
            a[1] = min(a[1], y)
            a[2] = max(a[2], y)
    comps = [(area, y1 - y0 + 1, lid) for lid, (area, y0, y1) in agg.items()]
    comps.sort(key=lambda c: -c[0])
    return labels, comps


def small_gif(move_dir):
    # Glob, don't build "{dirname}_small.gif": the GFX double-suffix bug puts
    # side_b_gfx_small.gif inside side_b_gfx_gfx/.
    hits = glob.glob(os.path.join(move_dir, "*_small.gif"))
    return hits[0] if hits else None


def screen(move_dir):
    """Stage 1. Returns (is_candidate, frame_fraction)."""
    gif = small_gif(move_dir)
    if not gif:
        return False, 0.0
    try:
        frames = list(ImageSequence.Iterator(Image.open(gif)))
    except Exception:
        return False, 0.0
    step = max(1, len(frames) // S1_MAX_FRAMES)
    hits = tot = 0
    for fr in frames[::step]:
        a = np.array(fr.convert("RGBA").getchannel("A"))
        mask = a > S1_ALPHA_T
        if not mask.any():
            continue
        tot += 1
        _lab, comps = label_components(mask)
        if len(comps) < 2:
            continue
        (m_area, m_h, _), (s_area, s_h, _) = comps[0], comps[1]
        if s_area >= S1_AREA_FRAC * m_area and s_h >= S1_H_FRAC * m_h:
            hits += 1
    if not tot:
        return False, 0.0
    frac = hits / tot
    return frac >= S1_MIN_FRAME_FRAC, frac


def mario_signature(rgb, mask):
    """Fractions of blob pixels reading as Mario red (hat/shirt) and blue (overalls)."""
    px = rgb[mask].astype(np.int16)
    if len(px) == 0:
        return 0.0, 0.0
    r, g, b = px[:, 0], px[:, 1], px[:, 2]
    red = (r > 110) & (r - g > 55) & (r - b > 55)
    blue = (b > 85) & (b - r > 35) & (g < b)
    return float(red.mean()), float(blue.mean())


def confirm(move_dir):
    """Stage 2. Returns (is_opponent, score, area_ratio, h_ratio)."""
    char = os.path.relpath(move_dir, CAPTURES).split(os.sep)[0]
    fallback_only = (char == "MARIO")     # opponent is Fox; no colour test for it
    fs = sorted(glob.glob(os.path.join(move_dir, "*.png")))
    if not fs:
        return False, 0.0, 0.0, 0.0
    step = max(1, len(fs) // S2_FRAMES)
    best = (False, 0.0, 0.0, 0.0)
    for p in fs[len(fs) // 4::step]:
        try:
            im = Image.open(p)
        except Exception:
            continue
        w = S2_WIDTH
        h = max(1, int(w * im.size[1] / im.size[0]))
        sm = im.resize((w, h), Image.BOX)
        A = np.array(sm.getchannel("A"))
        mask = A > S2_ALPHA_T
        if not mask.any():
            continue
        labels, comps = label_components(mask)
        comps = [c for c in comps if c[0] >= S2_MIN_BLOB]
        if len(comps) < 2:
            continue
        (m_area, m_h, _), (s_area, s_h, s_id) = comps[0], comps[1]
        if s_area < S2_AREA_FRAC * m_area:
            continue
        ar, hr = s_area / m_area, s_h / m_h
        if fallback_only:
            if ar >= S2_FALLBACK_AREA and hr >= S2_FALLBACK_H:
                return True, 1.0, ar, hr
            continue
        rgb = np.array(sm.convert("RGB"))
        rf, bf = mario_signature(rgb, labels == s_id)
        score = min(rf, bf)
        body_like = ar >= S2_MIN_AREA_RATIO and hr >= S2_MIN_H_RATIO
        if score > best[1]:
            best = (score >= S2_MIN_SIG and body_like, score, ar, hr)
    return best


def analyse(move_dir):
    char = os.path.relpath(move_dir, CAPTURES).split(os.sep)[0]
    if char in WHITELIST_CHARS:
        return dict(dir=move_dir, flag=False, stage="whitelisted", s1=0.0, score=0.0)
    cand, s1 = screen(move_dir)
    if not cand:
        return dict(dir=move_dir, flag=False, stage="clean", s1=s1, score=0.0)
    ok, score, ar, hr = confirm(move_dir)
    return dict(dir=move_dir, flag=bool(ok), stage="confirmed" if ok else "rejected",
                s1=s1, score=score, area_ratio=ar, h_ratio=hr)


def move_dirs():
    out = []
    for dirpath, _d, filenames in os.walk(CAPTURES):
        if "000.png" in filenames:
            out.append(dirpath)
    return sorted(out)


def main():
    from concurrent.futures import ProcessPoolExecutor
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--all", action="store_true")
    g.add_argument("--sample", type=int)
    g.add_argument("--paths", nargs="+")
    ap.add_argument("-j", "--workers", type=int, default=max(1, os.cpu_count() - 4))
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--show", type=int, default=20)
    args = ap.parse_args()

    dirs = move_dirs()
    if args.paths:
        dirs = [os.path.abspath(p.rstrip("/")) for p in args.paths]
    elif args.sample:
        import random
        random.Random(args.seed).shuffle(dirs)
        dirs = sorted(dirs[:args.sample])

    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        res = list(ex.map(analyse, dirs, chunksize=4))

    flagged = [r for r in res if r["flag"]]
    cands = [r for r in res if r["stage"] in ("confirmed", "rejected")]
    print(f"analysed {len(res)} | screened-in {len(cands)} "
          f"| confirmed opponent {len(flagged)} ({len(flagged)/max(1,len(res)):.1%})")
    for r in sorted(cands, key=lambda r: -r["score"])[:args.show]:
        print(f"  {'FLAG' if r['flag'] else '  --'} score={r['score']:.2f} "
              f"ar={r.get('area_ratio',0):.2f} hr={r.get('h_ratio',0):.2f}  "
              f"{os.path.relpath(r['dir'], CAPTURES)}")

    if args.all:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        with open(CACHE, "w") as f:
            json.dump({os.path.relpath(r["dir"], CAPTURES):
                       {"flag": r["flag"], "stage": r["stage"], "score": r["score"]}
                       for r in res}, f)
        print(f"\nwrote {CACHE}  ({len(flagged)} moves will be excluded)")


if __name__ == "__main__":
    main()
