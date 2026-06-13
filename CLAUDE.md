# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Frame Grabber automates capture of clean, transparent-background PNGs of every Melee character/costume/move/frame, plus per-move MP4/GIF videos. It drives Slippi Dolphin via libmelee to record gameplay, then re-renders the recorded `.slp` files through Slippi Playback with frame dump, and post-processes the output with green-screen removal.

Goal: every character × every costume × every move × every frame, both facings.

Output lives under `output/captures/{CHARACTER}/{costume}/{facing}/{move}/{NNN}.png`, indexed by `output/captures/manifest.json`. See `SPRITE_LIBRARY.md` for the consumer-facing description of that output.

## Running it

The project uses a venv at `./venv`. Always invoke through it.

```bash
# One character, one move (record + extract)
venv/bin/python scripts/frame_grabber.py --character FOX --move fsmash

# Phase 1 only (record .slp, no rendering)
venv/bin/python scripts/frame_grabber.py --record-only --character FOX

# Phase 2 only (re-extract from existing .slp + metadata)
venv/bin/python scripts/frame_grabber.py --extract-only --character FOX

# Full batch capture (default = all 26 characters in tier-list order)
venv/bin/python scripts/frame_grabber.py --capture-all
venv/bin/python scripts/frame_grabber.py --capture-all --characters MARIO,FOX

# Discovery
venv/bin/python scripts/frame_grabber.py --list-moves
venv/bin/python scripts/frame_grabber.py --list-characters

# Post-process residual background fringe on already-captured frames
venv/bin/python scripts/cleanup_bg.py output/captures/FOX --auto
venv/bin/python scripts/cleanup_bg.py output/captures/FOX/green/right/jab --bg magenta --dry-run
```

By default the manifest is checked and already-captured moves are skipped — pass `--force` to recapture. Render quality is `--quality 1..6` (controls `EFBScale`, default 4).

There is no automated test suite. `scripts/test_costumes.py` and `scripts/test_render.py` are interactive manual harnesses (drive Dolphin, advance with Enter); `scripts/poc_dolphin.py` is the original proof-of-concept and is not part of the live pipeline.

## Required external setup

Hardcoded paths (in `scripts/frame_grabber.py`, top of file):

- Slippi Dolphin (recording): `~/.config/Slippi Launcher/netplay/Slippi_Online-x86_64.AppImage`
- Slippi Playback (extraction): `~/.config/Slippi Launcher/playback/Slippi_Playback-x86_64.AppImage`
- Vanilla NTSC v1.02 ISO: `~/Files/melee/melee(vanilla).iso`
- `ffmpeg` on `$PATH` (used to split AVIs into PNGs and to make MP4/GIF outputs)

The Slippi *Playback* binary stores config under `~/.config/SlippiPlayback/` (separate from netplay's tmp homedir). Phase 2 writes both `Config/Dolphin.ini`+`GFX.ini` (to enable AVI dump) and `GameSettings/GALE01.ini` (to inject gecko codes) into that directory. `GALE01.ini` (no `r2`) — the Playback binary uses a different filename than netplay's `GALE01r2.ini`. The original `GALE01.ini` is backed up to `GALE01.ini.framegrab_bak` and restored after extraction.

`DolphinMemory` reads `/proc/<pid>/mem` directly. If `kernel.yama.ptrace_scope` is non-zero this fails with a permission error; the code degrades gracefully (skips external camera writes) but the warning is printed once at startup.

## Two-phase architecture

The hardest problem this pipeline solves is **frame alignment**. Single-phase live frame dumping had a ~22-frame variable lag between the gamestate libmelee saw and the frames Dolphin emitted. The current architecture sidesteps this by recording first, then deterministically replaying with frame-exact bounds.

**Phase 1 — Record (`run_record_session`).** Boot Slippi netplay Dolphin via libmelee with `save_replays=True`. Navigate menus (`MenuHelper`) to get P1=human-bot vs P2=CPU on Final Destination. Run a state machine that walks a *move queue* — for each `(facing, move)` it: returns to neutral, turns around if needed, triggers the move via `trigger_move()`, and watches `p1.action`/`p1.action_frame` to record `(start_frame, end_frame, action_frames)` plus per-frame P1 positions. Outputs `.slp` + `session_metadata.json` to `output/replays/{CHARACTER}/{costume}/`.

**Phase 2 — Extract (`run_extract_session`).** For each recorded move, write a Slippi Playback JSON config (`{"mode":"normal","replay":...,"startFrame":N,"endFrame":M,"isRealTimeMode":false,"commandId":<uuid>}`) with a buffer of `EXTRACT_BUFFER_BEFORE=60` / `EXTRACT_BUFFER_AFTER=30` frames around the action range, then launch Playback with `-i config.json -o prefix --output-directory=dir -b --cout`. Monitor stdout: `[CURRENT_FRAME] N` is the completion signal, *not* `[PLAYBACK_END_FRAME]` (that's emitted at startup) or `[GAME_END_FRAME]` (game-length metadata). Kill the process when `CURRENT_FRAME ≥ endFrame`. FFmpeg splits the AVI into PNGs, the buffer frames are trimmed, green-screen removal makes alpha transparent, and finally `generate_video_outputs()` produces `{move}.mp4` + `{move}.gif` + `{move}_small.gif`.

**`isRealTimeMode: false` is mandatory** in the JSON — without it, Slippi Playback crashes with SIGABRT.

The CLI accepts `--record-only` / `--extract-only`. Default runs both back-to-back.

## Camera control: gecko codes + external memory writes

There is no "lock camera on P1" gecko code in Melee. Two mechanisms cooperate:

- **C2 injection at `Camera_8002958C`** (built dynamically in `build_camera_code()`). This hooks the camera bounds-calculation function and replaces the multi-player bounds with P1-only bounds (`0x80453090` = P1 X, `0x80453094` = P1 Y), plus a +10 Y offset to center the character. It also writes the background color at `0x80452C70`. C2 codes are the only way to write runtime RAM via gecko — Slippi's gecko handler silently drops 04-type writes to data addresses (`>= 0x80400000`-ish), only DOL code patches go through.
- **`DolphinMemory` class** writes to Dolphin's `/proc/PID/mem` directly each frame to set camera mode 8 (debug-free) and override origin/eye/FOV. This is what enables instant, smoothing-free camera tracking during Phase 2. MEM1 is found by scanning `/proc/PID/maps` for a 32MB-sized mapping whose first four bytes read `GALE`.

**Aerial moves are an unsolved camera problem.** Melee's camera lerp is ~10%/frame; during fast vertical movement the character drifts off-center. Grounded moves work cleanly with the current `+10` Y offset. See "next approaches" notes if you're working on this.

The other gecko codes (defined in `GECKO_UNIVERSAL`, `GECKO_NO_GFX`, `GECKO_STAGE`) NOP HUD draws, screen shake, shadows, and stage visuals — all are simple 04-type writes to DOL code addresses, which *do* go through the gecko handler. `--gfx` flag re-enables in-game visual effects (used for `_gfx` variant captures of moves like fireballs and lasers).

`scripts/patch_iso.py` is a separate alternative path: it bakes 04-type DOL patches directly into the ISO, bypassing the Dolphin/Slippi gecko handler entirely. Not currently part of the live pipeline but kept for the case where gecko injection isn't an option.

## Move queue, special cases, and the manifest

`build_move_queue()` produces an ordered list of `(facing, move)` tuples interleaved with a `TURN_SENTINEL`. Moves marked `"late"` (e.g. `up_b`, `dash_attack`, `side_b`, plus `LATE_OVERRIDES` per-character) wreck position and are scheduled last per facing.

Several look-up tables in `frame_grabber.py` encode character-specific quirks — modify these rather than special-casing in `trigger_move`:
- `MOVES`: the canonical move definitions (action enums, stick, button, flags like `aerial`, `late`, `needs_dash`).
- `COSTUMES`: per-character costume colors in **Y-press order** (Y cycles costumes *backwards* in Melee; index 0 = default = 0 Y presses).
- `JUMP_SQUAT_FRAMES`: per-character jump-squat lengths (needed to time aerial inputs correctly).
- `SPECIAL_ACTIONS`: action-state IDs for special moves (decimal IDs from the Melee character-action spreadsheet). Many characters still need entries here.
- `DOUBLE_JUMP_HOLD`: characters whose double jump needs a held button (Yoshi/Ness/Peach).
- `BG_COSTUME_OVERRIDES`: green costumes use **magenta** background instead of green for chroma-key separation. The default for everything else is green.
- `SKIP_MOVES`, `LATE_OVERRIDES`, `GFX_MOVES`: per-character move list overrides. See `TODO.md` for known special cases (`PEACH fsmash`, `CPTFALCON side_b:left`).

The pipeline is **resumable**: `output/captures/manifest.json` is the source of truth for what's already captured, and `is_move_captured()` filters the queue. Use `--force` to recapture.

## Vendor directory

`vendor/` contains reference tools — `HSDLib`, `Melee-CSProject`, `DAT-Texture-Wizard`, `Melee-Modding-Wizard`. These are not currently invoked by the runtime pipeline; they're around as a backstop in case the Dolphin/Playback approach becomes blocked and we need to switch to Blender-native rendering from extracted .dat models. `RESEARCH.md` lays out the alternative paths considered. `vendor/` is gitignored.

## When camera/gecko/timing things stop working

The memory addresses in `frame_grabber.py` and `CAMERA_CODES_RESEARCH.md` are all NTSC v1.02 (GALE01). They will not work against a different revision. If a non-vanilla ISO is supplied, the camera C2 injection silently does nothing useful and the frames will look wrong rather than failing loudly.

The Playback monitoring code distinguishes three stdout markers (`[PLAYBACK_END_FRAME]`, `[GAME_END_FRAME]`, `[CURRENT_FRAME]`) — only `[CURRENT_FRAME]` indicates actual progress. If extraction "completes" instantly with empty AVIs, suspect this distinction.
