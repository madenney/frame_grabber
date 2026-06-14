"""
Frame Grabber: Capture every frame of a character's move in Melee.

Two-phase architecture:
  Phase 1 (Record): Play moves via libmelee, save .slp replay + frame metadata.
  Phase 2 (Extract): Replay .slp in Slippi Playback with frame dump, extract move frames.

Gecko codes: no HUD, no shadows, no screen shake, no stage/background.
C2 injection: camera tracks P1 only (zoomed in close-up).
Post-processing: background → transparent PNG.

Usage:
    cd /home/matt/Projects/frame_grabber
    venv/bin/python scripts/frame_grabber.py --character FOX --move fsmash
    venv/bin/python scripts/frame_grabber.py --record-only --character FOX --move fsmash
    venv/bin/python scripts/frame_grabber.py --extract-only --character FOX
    venv/bin/python scripts/frame_grabber.py --capture-all --characters MARIO,FOX
    venv/bin/python scripts/frame_grabber.py --list-moves
    venv/bin/python scripts/frame_grabber.py --list-characters
"""

import argparse
import configparser
import json
import melee
import numpy as np
import os
from PIL import Image
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid


# --- External camera control via Dolphin process memory ---
class DolphinMemory:
    """Read/write emulated GC memory directly in Dolphin's process.

    Used for instant camera control (no smoothing) by setting camera
    mode 8 and writing origin/eye/FOV each frame from outside the game.
    """

    # Game addresses (without 0x80 prefix for offset calculation)
    CAMERA_MODE = 0x80452C6F      # byte: camera type (8 = debug free)
    CAMERA_BG = 0x80452C70        # 3 bytes: RGB background color
    CAM_ORIGIN = 0x80453040       # 3 floats: look-at XYZ
    CAM_EYE = 0x8045304C          # 3 floats: camera position XYZ
    CAM_FOV = 0x80453058          # float: field of view

    def __init__(self, pid):
        self.pid = pid
        self.mem1_base = self._find_mem1()
        self._mem_file = None
        if self.mem1_base:
            try:
                self._mem_file = open(f"/proc/{pid}/mem", "rb+", buffering=0)
            except PermissionError:
                print("WARNING: Cannot access Dolphin memory (ptrace restricted).")
                print("  Fix: sudo sysctl kernel.yama.ptrace_scope=0")
                self._mem_file = None

    def _find_mem1(self):
        """Find MEM1 (GC RAM) in Dolphin's virtual address space.

        Dolphin maps 32MB (0x2000000) for MEM1 even though GC has 24MB.
        We verify by reading the game ID at offset 0 ("GALE" for Melee).
        """
        candidates = []
        try:
            with open(f"/proc/{self.pid}/maps") as f:
                for line in f:
                    parts = line.split()
                    start, end = [int(x, 16) for x in parts[0].split('-')]
                    size = end - start
                    # Dolphin maps 32MB for MEM1
                    if size == 0x2000000:
                        candidates.append(start)
        except (FileNotFoundError, PermissionError):
            return None

        # Verify by reading game ID at offset 0 — "GALE" for Melee NTSC
        for base in candidates:
            try:
                with open(f"/proc/{self.pid}/mem", "rb") as f:
                    f.seek(base)
                    data = f.read(4)
                    if data == b'GALE':
                        return base
            except (OSError, PermissionError):
                continue
        return None

    @property
    def available(self):
        return self._mem_file is not None

    def _game_to_real(self, game_addr):
        return self.mem1_base + (game_addr - 0x80000000)

    def write(self, game_addr, data):
        if not self._mem_file:
            return
        self._mem_file.seek(self._game_to_real(game_addr))
        self._mem_file.write(data)

    def set_camera(self, x, y, eye_z=100.0, fov=30.0, y_offset=10.0):
        """Set camera to look at (x, y+offset) with given eye distance and FOV."""
        look_y = y + y_offset
        # Camera mode 8 (debug free — reads position directly)
        self.write(self.CAMERA_MODE, bytes([0x08]))
        # Origin (look-at point): big-endian floats
        self.write(self.CAM_ORIGIN, struct.pack('>fff', x, look_y, 0.0))
        # Eye (camera position): same XY, offset along Z
        self.write(self.CAM_EYE, struct.pack('>fff', x, look_y, eye_z))
        # Field of view
        self.write(self.CAM_FOV, struct.pack('>f', fov))

    def set_bg_color(self, r, g, b):
        """Set camera background color."""
        self.write(self.CAMERA_BG, bytes([r, g, b]))

    def close(self):
        if self._mem_file:
            self._mem_file.close()


def find_dolphin_pid(console_pid):
    """Find the actual Dolphin process PID (may be a child of the AppImage wrapper)."""
    import glob
    # Try the direct PID first
    candidates = [console_pid]
    # Also check children (AppImage wraps the real process)
    try:
        children_path = f"/proc/{console_pid}/task/{console_pid}/children"
        with open(children_path) as f:
            child_pids = f.read().strip().split()
            candidates.extend(int(p) for p in child_pids if p)
    except (FileNotFoundError, ValueError):
        pass
    # Also search by name
    for pid_dir in glob.glob("/proc/[0-9]*"):
        try:
            with open(f"{pid_dir}/comm") as f:
                comm = f.read().strip()
            if "dolphin" in comm.lower() or "slippi" in comm.lower():
                candidates.append(int(pid_dir.split("/")[-1]))
        except (FileNotFoundError, PermissionError):
            pass
    # Try each candidate — the one with a 24MB mapping is the real Dolphin
    for pid in set(candidates):
        try:
            with open(f"/proc/{pid}/maps") as f:
                for line in f:
                    parts = line.split()
                    start, end = [int(x, 16) for x in parts[0].split('-')]
                    if end - start == 0x1800000:
                        return pid
        except (FileNotFoundError, PermissionError):
            continue
    return console_pid  # fallback


# --- Paths ---
DOLPHIN_PATH = os.path.expanduser(
    "~/.config/Slippi Launcher/netplay/Slippi_Online-x86_64.AppImage"
)
PLAYBACK_PATH = os.path.expanduser(
    "~/.config/Slippi Launcher/playback/Slippi_Playback-x86_64.AppImage"
)
ISO_PATH = os.path.expanduser("~/Files/melee/melee(vanilla).iso")
BASE_OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "output", "captures")
REPLAY_OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "output", "replays")

# --- Playback / extraction paths ---
SLIPPI_PLAYBACK_CONFIG = os.path.expanduser("~/.config/SlippiPlayback")
FFMPEG_PATH = shutil.which("ffmpeg") or "ffmpeg"
EXTRACT_BUFFER_BEFORE = 60  # frames before move start in AVI
EXTRACT_BUFFER_AFTER = 30   # frames after move end in AVI
CROP_PAD_FRAC = 0.04  # crop buffer as fraction of union-bbox max dimension
CROP_PAD_MIN = 12     # minimum crop buffer in pixels

# How long to wait after match starts for "GO!" to clear
# Extra wait at higher quality gives Dolphin's renderer time to catch up
GO_WAIT_FRAMES = 180  # base wait (~3 seconds)
GO_WAIT_EXTRA_PER_QUALITY = 60  # extra frames per quality level above 1

# Frames to hold at STANDING to confirm neutral between moves.
NEUTRAL_WAIT_FRAMES = 10
# Marth's and Roy's capes are low-damping physics joints: any motion (turn-around,
# walk into position) keeps them swinging for dozens of frames afterward. At true
# rest the cape is calm (only a gentle idle sway), so holding neutral longer after
# a turn lets the cape damp to rest before the move is triggered — otherwise the
# residual flapping bleeds into the captured frames. NOTE: Final Destination has no
# wind; this is purely the cape simulation reacting to the character's own motion.
# (Aerials still throw the cape via the jump and can't be fixed this way.)
CAPE_CHARACTERS = {"MARTH", "ROY"}
CAPE_SETTLE_FRAMES = 45

# --- Move definitions ---
# Each move maps to: action enum(s) to detect, and controller inputs to trigger it.
# stick: (x, y) where 0.5 is center, 0/1 are extremes
# button: which button to press
# For aerials: "jump" phase happens first, then attack input
MOVES = {
    # Grounded normals
    "jab":          {"actions": ["NEUTRAL_ATTACK_1"], "stick": (0.5, 0.5), "button": "A"},
    "ftilt":        {"actions": ["FTILT_HIGH", "FTILT_HIGH_MID", "FTILT_MID", "FTILT_LOW_MID", "FTILT_LOW"],
                     "stick": (0.65, 0.5), "button": "A"},
    "utilt":        {"actions": ["UPTILT"], "stick": (0.5, 0.65), "button": "A"},
    "dtilt":        {"actions": ["DOWNTILT"], "stick": (0.5, 0.35), "button": "A"},
    "fsmash":       {"actions": ["FSMASH_HIGH", "FSMASH_MID_HIGH", "FSMASH_MID", "FSMASH_MID_LOW", "FSMASH_LOW"],
                     "stick": (1.0, 0.5), "button": "A"},
    "usmash":       {"actions": ["UPSMASH"], "stick": (0.5, 1.0), "button": "A"},
    "dsmash":       {"actions": ["DOWNSMASH"], "stick": (0.5, 0.0), "button": "A"},
    # Aerials
    "nair":         {"actions": ["NAIR"], "stick": (0.5, 0.5), "button": "A", "aerial": True},
    "fair":         {"actions": ["FAIR"], "stick": (0.65, 0.5), "button": "A", "aerial": True},
    "bair":         {"actions": ["BAIR"], "stick": (0.35, 0.5), "button": "A", "aerial": True, "late": True},
    "uair":         {"actions": ["UAIR"], "stick": (0.5, 0.65), "button": "A", "aerial": True},
    "dair":         {"actions": ["DAIR"], "stick": (0.5, 0.35), "button": "A", "aerial": True},
    # Specials
    "neutral_b":    {"actions": [], "stick": (0.5, 0.5), "button": "B", "special": True},
    "down_b":       {"actions": [], "stick": (0.5, 0.0), "button": "B", "special": True},
    "taunt":        {"actions": ["TAUNT_RIGHT", "TAUNT_LEFT"], "stick": (0.5, 0.5), "button": "D_UP"},
    # Late moves — these wreck position, captured last (after both facings' normal moves)
    "up_b":         {"actions": [], "stick": (0.5, 1.0), "button": "B", "special": True, "late": True},
    "dash_attack":  {"actions": ["DASH_ATTACK"], "stick": (1.0, 0.5), "button": "A", "needs_dash": True, "late": True},
    "side_b":       {"actions": [], "stick": (1.0, 0.5), "button": "B", "special": True, "late": True},
}

# --- Costume colors (index = Y presses on CSS) ---
# Y button cycles costumes BACKWARDS in Melee. Index 0 = default (0 Y presses).
# SSBWiki order reversed (after default) to match Y-press cycling direction.
# Source: https://www.ssbwiki.com/Alternate_costume_(SSBM)
COSTUMES = {
    "BOWSER":       ["green", "black", "blue", "red"],
    "CPTFALCON":    ["gray-blue", "blue", "green", "white", "red", "black"],
    "DK":           ["brown", "green", "blue", "red", "black"],
    "DOC":          ["white", "black", "green", "blue", "red"],
    "FALCO":        ["tan", "green", "blue", "red"],
    "FOX":          ["white", "green", "blue", "red"],
    "GANONDORF":    ["brown", "purple", "green", "blue", "red"],
    "POPO":         ["blue", "red", "orange", "green"],
    "JIGGLYPUFF":   ["pink", "yellow", "green", "blue", "red"],
    "KIRBY":        ["pink", "white", "green", "red", "blue", "yellow"],
    "LINK":         ["green", "white", "black", "blue", "red"],
    "LUIGI":        ["green", "pink", "blue", "white"],
    "MARIO":        ["red", "green", "blue", "black", "yellow"],
    "MARTH":        ["navy", "white", "black", "green", "red"],
    "MEWTWO":       ["purple", "green", "blue", "red"],
    "GAMEANDWATCH": ["black", "green", "blue", "red"],
    "NESS":         ["red", "green", "blue", "yellow"],
    "PEACH":        ["pink", "green", "blue", "white", "yellow"],
    "PICHU":        ["yellow", "green", "blue", "red"],
    "PIKACHU":      ["yellow", "green", "blue", "red"],
    "ROY":          ["purple", "yellow", "green", "blue", "red"],
    "SAMUS":        ["orange", "purple", "green", "black", "pink"],
    "YOSHI":        ["green", "cyan", "pink", "yellow", "blue", "red"],
    "YLINK":        ["green", "black", "white", "blue", "red"],
    "ZELDA":        ["pink", "white", "green", "blue", "red"],
    "SHEIK":        ["pink", "white", "green", "blue", "red"],
}

# --- Jump squat frames per character (Melee NTSC) ---
# Full hop = hold jump through the last frame of jump squat.
# Short hop = release before the last frame.
JUMP_SQUAT_FRAMES = {
    "FOX": 3, "POPO": 3, "KIRBY": 3, "PICHU": 3,
    "PIKACHU": 3, "SAMUS": 3, "SHEIK": 3,
    "CPTFALCON": 4, "DOC": 4, "LUIGI": 4, "MARIO": 4,
    "MARTH": 4, "GAMEANDWATCH": 4, "NESS": 4, "YLINK": 4,
    "DK": 5, "FALCO": 5, "JIGGLYPUFF": 5, "MEWTWO": 5,
    "PEACH": 5, "ROY": 5, "YOSHI": 5,
    "GANONDORF": 6, "LINK": 6, "ZELDA": 6,
    "BOWSER": 8,
}

# --- Per-character special move action states (decimal IDs from the spreadsheet) ---
# Character-specific action states start at 341 (0x155).
# These are looked up by character name and move name to get action IDs.
# Source: https://docs.google.com/spreadsheets/d/1Nu3hSc1U6apOhU4JIJaWRC4Lj0S1inN8BFsq3Y8cFjI
SPECIAL_ACTIONS = {
    "FOX": {
        "neutral_b": [341, 342, 343],  # Blaster Pull/Charge/Attack
        "side_b":    [349, 350, 351, 352, 353, 354, 358, 359],  # Fox Illusion Ground/Air
        "up_b":      [353, 356, 358],  # Fire Fox: charge (SWORD_DANCE_3_MID), launch (4_MID), air (1_AIR)
        "down_b":    [360, 361],       # Reflector (Shine) Ground
    },
    "MARIO": {
        "neutral_b": [343, 344],       # Fireball Ground/Air
        "side_b":    [345, 346],       # Cape Ground/Air
        "up_b":      [347, 348],       # Super Jump Punch Ground/Air
        "down_b":    [349, 350],       # Tornado Ground/Air
    },
    "YOSHI": {
        "neutral_b": [346, 347, 349, 351, 352, 354],  # Egg Lay Ground/Air + captures
        "side_b":    [356, 357, 358, 360, 361, 362],   # Egg Roll Ground/Air
        "up_b":      [364, 365],       # Egg Throw Ground/Air
        "down_b":    [366, 367, 368],  # Bomb Ground/Land/Air
    },
    # TODO: Add more characters as needed from the spreadsheet
}

# --- Characters that need extended double jump hold for aerials ---
# These characters have unique double jumps that require holding the button.
# Value = number of frames to hold Y during double jump.
# Default for other characters is 1 frame (instant double jump).
DOUBLE_JUMP_HOLD = {
    "YOSHI": 15,   # Armor double jump — hold for full height
    "NESS": 12,    # Directional arc double jump
    "PEACH": 10,   # Float mechanic — hold to get height before aerial
}

# --- Background color overrides ---
# Default is "green". Characters/costumes with green coloring need a different BG.
# Per-costume overrides: {character: {costume_color: bg_color}}
# Per-character overrides: {character: bg_color} (applies to all costumes)
BG_COLOR_OVERRIDES = {}
BG_COSTUME_OVERRIDES = {
    "FOX":    {"green": "magenta"},
    "FALCO":  {"green": "magenta"},
    "LINK":   {"green": "magenta"},
    "YLINK":  {"green": "magenta"},
    "LUIGI":  {"green": "magenta"},
    "SAMUS":  {"green": "magenta"},
    "YOSHI":  {"green": "magenta"},
    "KIRBY":  {"green": "magenta"},
    "PICHU":  {"green": "magenta"},
    "PIKACHU": {"green": "magenta"},
    "JIGGLYPUFF": {"green": "magenta"},
    "GANONDORF": {"green": "magenta"},
    "DK":     {"green": "magenta"},
    "BOWSER": {"green": "magenta"},
    "MARTH":  {"green": "magenta"},
    "ROY":    {"green": "magenta"},
    "PEACH":  {"green": "magenta"},
    "MEWTWO": {"green": "magenta"},
    "ZELDA":  {"green": "magenta"},
    "SHEIK":  {"green": "magenta"},
    "POPO":   {"green": "magenta"},
    "NESS":   {"green": "magenta"},
    "GAMEANDWATCH": {"green": "magenta"},
    "CPTFALCON": {"green": "magenta"},
    "DOC":    {"green": "magenta"},
}

# --- Moves to skip for specific characters ---
# These moves would break the session (e.g. transform moves)
SKIP_MOVES = {
    "SHEIK": ["down_b"],   # Transforms to Zelda
    "ZELDA": ["down_b"],   # Transforms to Sheik
    "PEACH": ["fsmash"],   # Bugged — TODO investigate
    "CPTFALCON": ["side_b:left"],  # Bugged left-facing — TODO investigate
}

# --- Moves to force into late group for specific characters ---
# These moves wreck position for specific characters but not globally
LATE_OVERRIDES = {
    "GANONDORF": ["down_b"],  # Wizard's Foot moves him forward
    "CPTFALCON": ["down_b"],  # Falcon Kick moves him forward
}

# --- Moves that need a second capture with GFX (visual effects) enabled ---
# "__all__" applies to every character. Per-character entries override/extend.
# These moves get captured twice: once clean (no GFX) and once with GFX.
# GFX captures are saved with a "_gfx" suffix on the move folder.
GFX_MOVES = {
    "__all__": [],
    "DOC":          ["up_b", "fsmash"],
    "MARIO":        ["fsmash"],
    "LUIGI":        ["side_b"],
    "BOWSER":       ["neutral_b"],
    "YOSHI":        ["down_b"],
    "DK":           ["down_b"],
    "CPTFALCON":    ["neutral_b", "down_b"],
    "GANONDORF":    ["neutral_b", "down_b", "utilt"],
    "FALCO":        ["down_b", "side_b", "up_b"],
    "FOX":          ["side_b", "up_b", "down_b"],
    "NESS":         ["neutral_b", "side_b", "up_b", "down_b"],
    "POPO":         ["down_b"],
    "SAMUS":        ["down_b"],
    "ZELDA":        ["neutral_b", "fsmash", "usmash", "up_b", "side_b"],
    "LINK":         ["neutral_b"],
    "YLINK":        ["neutral_b"],
    "PICHU":        ["up_b", "side_b", "neutral_b", "fsmash", "dsmash", "down_b"],
    "PIKACHU":      ["up_b", "side_b", "neutral_b", "fsmash", "dsmash", "down_b"],
    "JIGGLYPUFF":   ["down_b", "side_b"],
    "MEWTWO":       ["dsmash", "usmash", "fsmash", "neutral_b", "up_b", "down_b"],
    "ROY":          ["neutral_b", "up_b"],
}

# --- Gecko codes ---
# Universal codes that work on all stages
GECKO_UNIVERSAL = {
    "Disable Player HUD":            "042F6508 4E800020",
    "Disable Player Indicators":     "042FCCF0 60000000",  # NOP the nametag visibility restore call
    "Disable Timer HUD":             "042F446C 4E800020",
    "Disable Match Start/End Text":  "042F6FAC 60000000",
    "Disable Magnifier Bubbles":     "042FBDC0 4800059C",
    "No Character Shadows":          "040872F8 38600000",
    "Disable Screen Shake":          "04030E44 4E800020",
}

# Optional — only included when --gfx is NOT set
GECKO_NO_GFX = {
    "Disable In-Game GFX":           "0405FDDC 4E800020",
}


def build_camera_code(bg_color="black"):
    """Build C2 injection for camera tracking + background color.

    Hooks Camera_8002958C (bounds calc). Sets P1-only bounds with
    Y offset (+10) to center character, and sets background color.
    """
    # BG color as 32-bit value: RRGGBB00 (3 bytes RGB + padding at 0x80452C70)
    # lis loads upper 16 bits, ori sets lower 16 bits
    bg_words = {
        "black":   ("0000", "0000"),  # 0x00000000 → RGB(0,0,0)
        "green":   ("00FF", "0000"),  # 0x00FF0000 → RGB(0,255,0)
        "yellow":  ("FFFF", "0000"),  # 0xFFFF0000 → RGB(255,255,0)
        "magenta": ("FF00", "FF00"),  # 0xFF00FF00 → RGB(255,0,255)
    }
    bg_hi, bg_lo = bg_words[bg_color]

    if bg_lo == "0000":
        # Simple case: just lis (1 instruction)
        bg_asm = f"3C00{bg_hi} 9004FBE0"  # lis r0, bg_hi; stw r0→bg_color
    else:
        # Need lis + ori (2 instructions, increases code size)
        bg_asm = f"3C00{bg_hi} 6000{bg_lo}\n9004FBE0 60000000"  # lis r0; ori r0; stw; nop

    code = (
        "3C808045 60843090\n"  # lis r4, 0x8045; ori r4, r4, 0x3090 (P1 pos)
        "C0040000 C0240004\n"  # lfs f0, 0(r4)=P1.x; lfs f1, 4(r4)=P1.y
        "3C004120 90030000\n"  # lis r0, 0x4120 (10.0f); stw r0, 0(r3) (scratch)
        "C0430000 EC21102A\n"  # lfs f2, 0(r3)=10.0; fadds f1, f1, f2 (Y+10)
        "D0030000 D0230004\n"  # stfs f0→bounds_x_min; stfs f1→bounds_y_min
        "D0030008 D023000C\n"  # stfs f0→bounds_x_max; stfs f1→bounds_y_max
        "38000001 90030010\n"  # li r0, 1; stw→total_subjects
        f"{bg_asm}\n"          # set bg color
        "4E800020 00000000"    # blr; pad
    )

    # Line count changes based on bg color (magenta needs extra line)
    line_count = 10 if bg_lo != "0000" else 9
    return f"C202958C {line_count:08X}\n{code}"

# Per-stage codes for removing stage visuals
GECKO_STAGE = {
    "FINAL_DESTINATION": {
        "Disable FD Stage Visuals":        "0421A788 60000000\n0421A790 60000000\n0421A798 60000000",
        "Disable FD Background Transitions": "0421AAE4 60000000",
    },
    # TODO: Add codes for other stages
    # "BATTLEFIELD": { ... },
    # "DREAMLAND": { ... },
}


def build_gecko_codes(stage_name, bg_color="black", gfx=False):
    """Build gecko enabled list and definitions for the given stage."""
    enabled = []
    definitions = ""

    for name, code in GECKO_UNIVERSAL.items():
        enabled.append(f"${name}")
        definitions += f"\n${name} [FrameGrabber]\n{code}\n"

    if not gfx:
        for name, code in GECKO_NO_GFX.items():
            enabled.append(f"${name}")
            definitions += f"\n${name} [FrameGrabber]\n{code}\n"

    # Add dynamic camera code with background color
    camera_code = build_camera_code(bg_color)
    enabled.append("$Camera Track P1 Only")
    definitions += f"\n$Camera Track P1 Only [FrameGrabber]\n{camera_code}\n"

    stage_codes = GECKO_STAGE.get(stage_name, {})
    for name, code in stage_codes.items():
        enabled.append(f"${name}")
        definitions += f"\n${name} [FrameGrabber]\n{code}\n"

    return enabled, definitions


def setup_frame_dump(home_path, efb_scale=7):
    """Configure Dolphin to dump every rendered frame as PNG.

    Uses RawConfigParser to preserve key casing (Dolphin config is case-sensitive).
    """
    config_path = os.path.join(home_path, "Config")

    dolphin_ini = os.path.join(config_path, "Dolphin.ini")
    config = configparser.RawConfigParser()
    config.optionxform = str  # preserve case
    config.read(dolphin_ini)
    if not config.has_section("Movie"):
        config.add_section("Movie")
    config.set("Movie", "DumpFrames", "True")
    config.set("Movie", "DumpFramesSilent", "True")
    with open(dolphin_ini, "w") as f:
        config.write(f)

    gfx_ini = os.path.join(config_path, "GFX.ini")
    config = configparser.RawConfigParser()
    config.optionxform = str  # preserve case
    config.read(gfx_ini)
    if not config.has_section("Settings"):
        config.add_section("Settings")
    config.set("Settings", "DumpFramesAsImages", "True")
    config.set("Settings", "DumpFormat", "PNG")
    config.set("Settings", "InternalResolutionFrameDumps", "True")
    config.set("Settings", "ShowFPS", "False")
    config.set("Settings", "EFBScale", str(efb_scale))
    config.set("Settings", "MSAA", "0x00000008")  # 8x MSAA anti-aliasing
    config.set("Settings", "MaxAnisotropy", "4")  # 16x anisotropic filtering
    with open(gfx_ini, "w") as f:
        config.write(f)

    os.makedirs(os.path.join(home_path, "Dump", "Frames"), exist_ok=True)


def inject_gecko_codes(home_path, stage_name, bg_color="black", gfx=False):
    """Inject gecko codes into the user GALE01r2.ini."""
    enabled, definitions = build_gecko_codes(stage_name, bg_color, gfx)

    ini_path = os.path.join(home_path, "GameSettings", "GALE01r2.ini")
    with open(ini_path, "r") as f:
        content = f.read()

    enabled_lines = "\n".join(enabled)
    content = content.replace("[Gecko_Enabled]", "[Gecko_Enabled]\n" + enabled_lines)
    content = content.replace("[Gecko]", "[Gecko]\n" + definitions)

    with open(ini_path, "w") as f:
        f.write(content)

    print(f"  Gecko codes injected ({len(enabled)} codes)")


def setup_avi_dump(efb_scale=7):
    """Configure global SlippiPlayback config for lossless FFV1 AVI video dump."""
    config_dir = os.path.join(SLIPPI_PLAYBACK_CONFIG, "Config")
    os.makedirs(config_dir, exist_ok=True)

    # Dolphin.ini — enable frame + audio dump
    dolphin_ini = os.path.join(config_dir, "Dolphin.ini")
    config = configparser.RawConfigParser()
    config.optionxform = str
    config.read(dolphin_ini)
    if not config.has_section("Movie"):
        config.add_section("Movie")
    config.set("Movie", "DumpFrames", "True")
    config.set("Movie", "DumpFramesSilent", "True")
    config.set("Movie", "DumpAudio", "True")
    config.set("Movie", "DumpAudioSilent", "True")
    with open(dolphin_ini, "w") as f:
        config.write(f)

    # GFX.ini — AVI format, resolution, bitrate
    gfx_ini = os.path.join(config_dir, "GFX.ini")
    config = configparser.RawConfigParser()
    config.optionxform = str
    config.read(gfx_ini)
    if not config.has_section("Settings"):
        config.add_section("Settings")
    config.set("Settings", "DumpFramesAsImages", "False")
    config.set("Settings", "DumpFormat", "avi")
    config.set("Settings", "UseFFV1", "True")
    config.set("Settings", "InternalResolutionFrameDumps", "True")
    config.set("Settings", "EFBScale", str(efb_scale))
    config.set("Settings", "ShowFPS", "False")
    with open(gfx_ini, "w") as f:
        config.write(f)


def inject_playback_gecko_codes(stage_name, bg_color="black", gfx=False):
    """Inject gecko codes into the global SlippiPlayback GameSettings.

    Backs up the original file first. Call restore_playback_gecko_codes() after.
    """
    gs_dir = os.path.join(SLIPPI_PLAYBACK_CONFIG, "GameSettings")
    os.makedirs(gs_dir, exist_ok=True)

    ini_path = os.path.join(gs_dir, "GALE01.ini")
    bak_path = ini_path + ".framegrab_bak"

    # Back up original
    if os.path.exists(ini_path) and not os.path.exists(bak_path):
        shutil.copy2(ini_path, bak_path)

    # If no ini exists, create a minimal one
    if not os.path.exists(ini_path):
        with open(ini_path, "w") as f:
            f.write("[Gecko_Enabled]\n[Gecko]\n")

    enabled, definitions = build_gecko_codes(stage_name, bg_color, gfx)

    with open(ini_path, "r") as f:
        content = f.read()

    # Clear existing FrameGrabber codes if present, then inject fresh
    enabled_lines = "\n".join(enabled)
    if "[Gecko_Enabled]" in content:
        content = content.replace("[Gecko_Enabled]", "[Gecko_Enabled]\n" + enabled_lines)
    else:
        content += f"\n[Gecko_Enabled]\n{enabled_lines}\n"

    if "[Gecko]" in content:
        content = content.replace("[Gecko]", "[Gecko]\n" + definitions)
    else:
        content += f"\n[Gecko]\n{definitions}\n"

    with open(ini_path, "w") as f:
        f.write(content)

    print(f"  Playback gecko codes injected ({len(enabled)} codes)")


def restore_playback_gecko_codes():
    """Restore the original GALE01.ini from backup."""
    ini_path = os.path.join(SLIPPI_PLAYBACK_CONFIG, "GameSettings", "GALE01.ini")
    bak_path = ini_path + ".framegrab_bak"
    if os.path.exists(bak_path):
        shutil.move(bak_path, ini_path)


def write_dolphin_json_config(slp_path, start_frame, end_frame, output_path):
    """Write JSON config for Slippi Playback's -i flag."""
    config = {
        "mode": "normal",
        "replay": os.path.abspath(slp_path),
        "startFrame": max(start_frame, -123),
        "endFrame": end_frame,
        "isRealTimeMode": False,
        "commandId": str(uuid.uuid4()),
    }
    with open(output_path, "w") as f:
        json.dump(config, f)
    return config


def load_positions_from_metadata(metadata):
    """Load P1 positions from session metadata.

    Returns dict mapping frame number → (x, y).
    Positions are recorded during Phase 1 (run_record_session).
    """
    return {int(k): tuple(v) for k, v in metadata.get("positions", {}).items()}


def launch_playback_and_wait(json_config_path, output_prefix, output_dir,
                             positions=None, timeout_sec=120):
    """Launch Slippi Playback, monitor stdout for frame markers, return on completion.

    If positions dict is provided, attaches DolphinMemory to the Playback process
    and writes camera position each frame for instant tracking (no smoothing).

    Returns True if AVI was produced successfully.
    """
    cmd = [
        PLAYBACK_PATH,
        "-i", json_config_path,
        "-o", output_prefix,
        f"--output-directory={output_dir}",
        "-b",
        "-e", ISO_PATH,
        "--cout",
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    end_frame = None
    start_time = time.time()
    dolphin_mem = None

    try:
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("[PLAYBACK_END_FRAME]"):
                end_frame = int(line.split()[-1])
            elif line.startswith("[CURRENT_FRAME]"):
                current = int(line.split()[-1])

                # Attach DolphinMemory on first game frame (lazy init)
                if positions is not None and dolphin_mem is None:
                    dolphin_pid = find_dolphin_pid(proc.pid)
                    dolphin_mem = DolphinMemory(dolphin_pid)
                    if dolphin_mem.available:
                        print("    Camera tracking: attached")
                    else:
                        print("    Camera tracking: unavailable")
                        dolphin_mem = None

                # Write camera position for this frame
                if dolphin_mem and dolphin_mem.available and current in positions:
                    x, y = positions[current]
                    dolphin_mem.set_camera(x, y)

                if end_frame is not None and current >= end_frame:
                    break
            # Note: [GAME_END_FRAME] is metadata emitted at startup, NOT a completion signal

            if time.time() - start_time > timeout_sec:
                print(f"    Timeout after {timeout_sec}s")
                break
    except Exception as e:
        print(f"    Error reading stdout: {e}")
    finally:
        if dolphin_mem:
            dolphin_mem.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    # Check if AVI was produced
    avi_path = os.path.join(output_dir, f"{output_prefix}.avi")
    return os.path.exists(avi_path)


def resolve_action_enums(action_names):
    """Convert action name strings to melee.Action enums."""
    actions = []
    for name in action_names:
        try:
            actions.append(melee.Action[name])
        except KeyError:
            pass  # Skip actions that don't exist in this version
    return actions


def resolve_special_actions(character_name, move_name):
    """Get action enums for a character's special move using decimal IDs."""
    char_specials = SPECIAL_ACTIONS.get(character_name, {})
    action_ids = char_specials.get(move_name, [])
    if not action_ids:
        return None  # No mapping for this character
    actions = []
    for aid in action_ids:
        try:
            actions.append(melee.Action(aid))
        except ValueError:
            pass
    return actions if actions else None


def trigger_move(controller, move_def, phase, frame_in_phase, character_name="MARIO",
                 facing_left=False):
    """Send controller inputs to trigger a move.

    Returns the current input phase name.
    facing_left: if True, mirror horizontal stick inputs for left-facing character.
    """
    def mirror_x(x):
        """Mirror stick X axis for left-facing: 0.65 → 0.35, 1.0 → 0.0, etc."""
        return 1.0 - x if facing_left else x

    if move_def.get("aerial"):
        jsq = JUMP_SQUAT_FRAMES.get(character_name, 4)
        if phase == "jump":
            # Full hop: hold Y through jump squat, wait for near-peak
            if frame_in_phase < jsq:
                controller.press_button(melee.Button.BUTTON_Y)
            else:
                controller.release_button(melee.Button.BUTTON_Y)
                if frame_in_phase >= jsq + 20:
                    return "double_jump"
            return "jump"
        if phase == "double_jump":
            # Hold Y for extended double jump (Yoshi/Ness/Peach) or 1 frame (others)
            dj_hold = DOUBLE_JUMP_HOLD.get(character_name, 1)
            if frame_in_phase < dj_hold:
                controller.press_button(melee.Button.BUTTON_Y)
            elif frame_in_phase == dj_hold:
                controller.release_button(melee.Button.BUTTON_Y)
            elif frame_in_phase >= dj_hold + 2:
                return "attack"
            return "double_jump"
        # Fall through to attack phase

    if move_def.get("needs_dash"):
        if phase == "dash":
            # Dash forward for a few frames first
            controller.tilt_analog(melee.Button.BUTTON_MAIN, mirror_x(1.0), 0.5)
            if frame_in_phase >= 8:
                return "attack"
            return "dash"

    # Attack phase: set stick + press button (skip if jump_only)
    if move_def.get("jump_only"):
        controller.release_all()
        return "attack"
    sx, sy = move_def["stick"]
    controller.tilt_analog(melee.Button.BUTTON_MAIN, mirror_x(sx), sy)
    btn_name = move_def["button"]
    if btn_name == "A":
        controller.press_button(melee.Button.BUTTON_A)
    elif btn_name == "B":
        controller.press_button(melee.Button.BUTTON_B)
    elif btn_name == "Z":
        controller.press_button(melee.Button.BUTTON_Z)
    elif btn_name == "D_UP":
        controller.press_button(melee.Button.BUTTON_D_UP)
    return "attack"


def remove_background(output_dir, bg_color="black"):
    """Convert background to transparent on all PNGs in directory."""
    files = sorted(
        [f for f in os.listdir(output_dir) if f.endswith((".png", ".ppm", ".bmp"))],
        key=lambda f: int(os.path.splitext(f)[0].lstrip("0") or "0"),
    )
    print(f"Removing {bg_color} background from {len(files)} frames...")
    good_files = []
    for f in files:
        path = os.path.join(output_dir, f)
        try:
            img = Image.open(path).convert("RGBA")
            arr = np.array(img)
            r, g, b = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int)

            if bg_color == "green":
                # Pure green background
                is_bg = (g > 200) & (r < 80) & (b < 80)
                # Semi-green edge pixels: green is dominant channel
                is_edge = (g > 100) & (g > r * 2) & (g > b * 2) & ~is_bg
                # Despill: remove green contamination from edge pixels
                max_rb = np.maximum(r, b)
                green_excess = np.clip(g - max_rb, 0, 255)
                arr[:, :, 1] = np.where(is_edge, np.clip(g - green_excess, 0, 255), arr[:, :, 1])
                # Alpha: bg=0, edge=partial based on how green it was, rest=255
                edge_alpha = np.clip(255 - green_excess * 3, 0, 255).astype(np.uint8)
                arr[:, :, 3] = np.where(is_bg, 0, np.where(is_edge, edge_alpha, 255))
            elif bg_color == "yellow":
                is_bg = (r > 200) & (g > 200) & (b < 80)
                arr[:, :, 3] = np.where(is_bg, 0, 255)
            elif bg_color == "magenta":
                is_bg = (r > 200) & (g < 80) & (b > 200)
                arr[:, :, 3] = np.where(is_bg, 0, 255)
            else:
                is_bg = (r + g + b) < 15
                arr[:, :, 3] = np.where(is_bg, 0, 255)
            Image.fromarray(arr).save(path)
            good_files.append(f)
        except Exception:
            os.remove(path)  # remove corrupt/partial file
    return good_files


def crop_to_union_bbox(output_dir, files, pad_frac=CROP_PAD_FRAC, pad_min=CROP_PAD_MIN):
    """Crop every frame in output_dir to the union of all frames' alpha bboxes.

    One box per move keeps the animation aligned (the character's motion within
    the move is preserved). The bbox is computed on the alpha channel only;
    transparent pixels can keep leftover RGB from despill. No-op if frames are
    already tight or fully empty. Returns the (l, t, r, b) box used, or None.
    """
    box = None
    W = H = None
    for f in files:
        with Image.open(os.path.join(output_dir, f)) as im:
            if W is None:
                W, H = im.size
            bb = im.getchannel("A").getbbox()
        if bb is None:
            continue
        box = list(bb) if box is None else [
            min(box[0], bb[0]), min(box[1], bb[1]),
            max(box[2], bb[2]), max(box[3], bb[3])]
    if box is None:
        return None

    pad = max(pad_min, round(pad_frac * max(box[2] - box[0], box[3] - box[1])))
    l, t = max(0, box[0] - pad), max(0, box[1] - pad)
    r, b = min(W, box[2] + pad), min(H, box[3] + pad)
    if (r - l) >= W * 0.99 and (b - t) >= H * 0.99:
        return (l, t, r, b)  # already full-frame, nothing to gain
    for f in files:
        p = os.path.join(output_dir, f)
        with Image.open(p) as im:
            im.load()
            im.crop((l, t, r, b)).save(p)
    return (l, t, r, b)


def generate_video_outputs(avi_path, output_dir, move_name, trim_start, action_frames):
    """Generate MP4 and GIF outputs from the raw AVI, trimmed to the move frames.

    Produces:
      - {move_name}.mp4        — h264, high quality
      - {move_name}.gif        — full resolution GIF
      - {move_name}_small.gif  — 320px wide, lower quality for previews
    """
    # Dolphin AVI is 60fps. Calculate trim points.
    trim_sec = trim_start / 60.0
    # Add a small epsilon to duration to avoid rounding down and losing the last frame
    duration_sec = (action_frames + 0.5) / 60.0

    png_pattern = os.path.join(output_dir, "%03d.png")
    png_input = ["-framerate", "60", "-start_number", "0", "-i", png_pattern]

    # MP4 — h264 from raw AVI (has actual game visuals, not transparent)
    mp4_path = os.path.join(output_dir, f"{move_name}.mp4")
    subprocess.run([
        FFMPEG_PATH, "-y",
        "-i", avi_path,
        "-ss", f"{trim_sec:.6f}",
        "-frames:v", str(action_frames),
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-crf", "28", "-preset", "slow", "-an",
        mp4_path,
    ], capture_output=True)

    # GIF — full resolution from transparent PNGs
    gif_path = os.path.join(output_dir, f"{move_name}.gif")
    palette_path = os.path.join(output_dir, ".palette.png")
    subprocess.run([
        FFMPEG_PATH, "-y", *png_input,
        "-vf", "palettegen=stats_mode=diff",
        palette_path,
    ], capture_output=True)
    subprocess.run([
        FFMPEG_PATH, "-y", *png_input,
        "-i", palette_path,
        "-lavfi", "[0:v][1:v] paletteuse=dither=bayer:bayer_scale=5",
        gif_path,
    ], capture_output=True)

    # Small GIF — 320px wide preview
    gif_small_path = os.path.join(output_dir, f"{move_name}_small.gif")
    subprocess.run([
        FFMPEG_PATH, "-y", *png_input,
        "-vf", "scale=320:-1:flags=lanczos,split[s0][s1];"
               "[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=5",
        gif_small_path,
    ], capture_output=True)

    # Clean up palette
    if os.path.exists(palette_path):
        os.remove(palette_path)

    sizes = []
    for p in [mp4_path, gif_path, gif_small_path]:
        if os.path.exists(p):
            sizes.append(f"{os.path.basename(p)} ({os.path.getsize(p) // 1024}KB)")
    if sizes:
        print(f"    Videos: {', '.join(sizes)}")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Frame Grabber: Capture every frame of a Melee character's move.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--character", "-c", default="FOX",
                        help="Character to capture (default: FOX)")
    parser.add_argument("--move", "-m", default=None,
                        help="Move(s) to capture, comma-separated. "
                             "Use --list-moves to see options.")
    parser.add_argument("--opponent", default="MARIO",
                        help="Opponent character (default: MARIO)")
    parser.add_argument("--stage", "-s", default="FINAL_DESTINATION",
                        help="Stage (default: FINAL_DESTINATION). Stage removal only works on FD currently.")
    parser.add_argument("--costume", type=int, default=0,
                        help="Costume index / Y presses (default: 0)")
    parser.add_argument("--color", default=None,
                        help="Costume by color name (e.g. 'green'). Overrides --costume. "
                             "Use --list-characters to see available colors.")
    parser.add_argument("--facing", default="right", choices=["left", "right"],
                        help="Direction character faces (default: right)")
    parser.add_argument("--gfx", action="store_true", default=False,
                        help="Keep in-game VFX (attack effects, particles). Off by default.")
    parser.add_argument("--quality", "-q", type=int, default=4, choices=[1, 2, 3, 4, 5, 6],
                        help="Resolution multiplier (default: 4). 1=640x528, 4=2560x2112, 6=3840x3168.")
    parser.add_argument("--bg-color", default=None, choices=["black", "green", "yellow", "magenta"],
                        help="Override background color. Default is auto-selected per character.")
    parser.add_argument("--capture-all", action="store_true",
                        help="Capture all characters x costumes x facings")
    parser.add_argument("--characters", default=None,
                        help="Comma-separated subset of characters for --capture-all")
    parser.add_argument("--force", action="store_true",
                        help="Re-capture moves even if they already exist in the manifest")
    parser.add_argument("--record-only", action="store_true",
                        help="Phase 1 only: record gameplay as .slp replays (no frame dump)")
    parser.add_argument("--extract-only", action="store_true",
                        help="Phase 2 only: play back .slp replays with frame dump and extract frames")
    parser.add_argument("--list-moves", action="store_true",
                        help="List available move names and exit")
    parser.add_argument("--list-characters", action="store_true",
                        help="List available character names and exit")
    return parser.parse_args()


MANIFEST_PATH = os.path.join(BASE_OUTPUT_DIR, "manifest.json")

# Sentinel value in move queue that signals a facing change
TURN_SENTINEL = "__TURN__"


def load_manifest():
    """Load existing manifest or return empty structure."""
    if os.path.exists(MANIFEST_PATH):
        with open(MANIFEST_PATH) as f:
            return json.load(f)
    return {"characters": {}}


def save_manifest(manifest):
    """Write manifest to disk."""
    os.makedirs(os.path.dirname(MANIFEST_PATH), exist_ok=True)
    with open(MANIFEST_PATH, "w") as f:
        json.dump(manifest, f, indent=2)


def is_move_captured(manifest, char_name, costume_color, facing, move_name):
    """Check if a move already exists in the manifest."""
    try:
        return move_name in manifest["characters"][char_name]["costumes"][costume_color][facing]
    except KeyError:
        return False


def update_manifest(manifest, char_name, costume_color, facing, move_name, frame_count):
    """Add a move entry to the manifest and save."""
    chars = manifest.setdefault("characters", {})
    char = chars.setdefault(char_name, {"costumes": {}})
    costumes = char["costumes"]
    costume = costumes.setdefault(costume_color, {})
    facing_dict = costume.setdefault(facing, {})
    facing_dict[move_name] = {
        "frame_count": frame_count,
        "path": f"{char_name}/{costume_color}/{facing}/{move_name}/",
    }
    save_manifest(manifest)


def _resolve_move(character_name, mn, md, facing=None):
    """Resolve a move's target actions. Returns list or None to skip."""
    skip_list = SKIP_MOVES.get(character_name, [])
    if mn in skip_list or (facing and f"{mn}:{facing}" in skip_list):
        return None
    if md.get("special"):
        ta = resolve_special_actions(character_name, mn)
        if not ta:
            ta = []  # Generic detection for unmapped specials
    else:
        ta = resolve_action_enums(md["actions"])
        if not ta:
            return None
    return ta


def get_gfx_moves(character_name):
    """Get the list of moves that need GFX-enabled captures for a character."""
    moves = list(GFX_MOVES.get("__all__", []))
    moves.extend(GFX_MOVES.get(character_name, []))
    return moves


def build_move_queue(character_name, facings, only_moves=None):
    """Build ordered move queue with turn sentinels between facing groups.

    Order: normal moves right → turn → normal moves left → turn →
           late moves right → turn → late moves left.
    Late moves (up_b, side_b, dash_attack) wreck position so they go last.

    only_moves: if set, only include these move names (for GFX re-capture sessions).

    Returns list of (move_name, move_def, target_actions, facing) tuples,
    with TURN_SENTINEL entries between facing groups.
    """
    all_move_names = list(MOVES.keys())
    if only_moves:
        all_move_names = [mn for mn in all_move_names if mn in only_moves]
    char_late = LATE_OVERRIDES.get(character_name, [])
    def is_late(mn):
        return MOVES[mn].get("late") or mn in char_late
    normal_moves = [(mn, MOVES[mn]) for mn in all_move_names if not is_late(mn)]
    late_moves = [(mn, MOVES[mn]) for mn in all_move_names if is_late(mn)]

    queue = []

    # Pass 1+2: normal moves for each facing
    for i, facing in enumerate(facings):
        if queue:
            queue.append(TURN_SENTINEL)
        for mn, md in normal_moves:
            ta = _resolve_move(character_name, mn, md, facing)
            if ta is None:
                continue
            queue.append((mn, md, ta, facing))

    # Pass 3+4: late moves for each facing
    for facing in facings:
        if queue:
            queue.append(TURN_SENTINEL)
        for mn, md in late_moves:
            ta = _resolve_move(character_name, mn, md, facing)
            if ta is None:
                continue
            queue.append((mn, md, ta, facing))

    return queue


def get_output_dir(char_name, costume_color, facing, move_name, gfx=False):
    """Get the output directory for a specific move capture."""
    folder = f"{move_name}_gfx" if gfx else move_name
    return os.path.join(BASE_OUTPUT_DIR, char_name, costume_color, facing, folder)


def get_replay_dir(char_name, costume_color):
    """Get the output directory for a session's replay + metadata."""
    return os.path.join(REPLAY_OUTPUT_DIR, char_name, costume_color)


def get_session_id(gfx_session=False):
    """Generate a unique session ID based on timestamp."""
    ts = time.strftime("%Y%m%d_%H%M%S")
    return f"session_{ts}_gfx" if gfx_session else f"session_{ts}"


def choose_opponent(character):
    """Choose opponent — FOX for Mario, MARIO for everyone else.
    If character == opponent, switch to FOX."""
    if character == melee.Character.MARIO:
        return melee.Character.FOX
    return melee.Character.MARIO


def cleanup_dolphin_processes():
    """Kill any lingering Dolphin/Slippi processes between sessions."""
    import signal
    for name in ["Slippi_Online", "Slippi_Playback", "AppRun.wrapped"]:
        subprocess.run(["pkill", "-9", "-f", name],
                       capture_output=True)
    time.sleep(1)


def run_record_session(character, opponent, costume_idx, costume_color, move_queue,
                       stage, bg_color, gfx, manifest, gfx_session=False):
    """Phase 1: Record gameplay as .slp replay with move frame metadata.

    Runs the state machine (menu nav, move triggering, action detection) at full speed
    with no frame dump. Saves the Slippi replay and a session_metadata.json with
    frame ranges for each captured move.

    Returns (session_metadata_path, completed_moves) or (None, []) on failure.
    """
    stage_name = stage.name

    print(f"\n{'='*60}")
    print(f"RECORD: {character.name} / {costume_color} (costume {costume_idx})")
    move_count = sum(1 for m in move_queue if m != TURN_SENTINEL)
    print(f"  {move_count} moves to record")
    print(f"{'='*60}")

    # Output dir for this session's replay + metadata
    replay_dir = get_replay_dir(character.name, costume_color)
    os.makedirs(replay_dir, exist_ok=True)
    session_id = get_session_id(gfx_session)

    # --- Setup ---
    console = melee.Console(
        path=DOLPHIN_PATH,
        is_dolphin=True,
        tmp_home_directory=True,
        fullscreen=False,
        gfx_backend="",
        disable_audio=True,
        setup_gecko_codes=True,
        infinite_time=True,
        save_replays=True,
        replay_dir=replay_dir,
        allow_old_version=True,
    )

    home_path = console._get_dolphin_home_path()
    # No frame dump in record phase — inject gecko codes only
    inject_gecko_codes(home_path, stage_name, bg_color, gfx)
    print("Gecko codes configured (no frame dump)")

    controller = melee.Controller(console=console, port=1, type=melee.ControllerType.STANDARD)
    controller_cpu = melee.Controller(console=console, port=2, type=melee.ControllerType.STANDARD)
    menu_helper_p1 = melee.MenuHelper()
    menu_helper_p2 = melee.MenuHelper()

    # --- Boot ---
    print("Starting Dolphin...")
    sys.stdout.flush()
    console.run(iso_path=ISO_PATH)

    time.sleep(3)
    print("Connecting...")
    sys.stdout.flush()

    if not console.connect():
        print("ERROR: Failed to connect"); return None, []
    if not controller.connect():
        print("ERROR: Failed to connect P1"); return None, []
    if not controller_cpu.connect():
        print("ERROR: Failed to connect P2"); return None, []

    print("Connected!")
    sys.stdout.flush()

    # --- External camera control ---
    dolphin_pid = find_dolphin_pid(console._process.pid)
    dolphin_mem = DolphinMemory(dolphin_pid)
    if dolphin_mem.available:
        print(f"External camera control: active (PID {dolphin_pid})")
        bg_rgb = {"black": (0, 0, 0), "green": (0, 255, 0), "yellow": (255, 255, 0), "magenta": (255, 0, 255)}
        dolphin_mem.set_bg_color(*bg_rgb[bg_color])
    else:
        print("External camera control: unavailable (using gecko code camera)")

    # --- State machine ---
    session_start_time = time.time()
    SESSION_TIMEOUT_SEC = 120  # bail if not in-game within 2 minutes
    in_game = False
    wait_frames = 0
    step_count = 0
    costume_presses_remaining = costume_idx
    costume_done = costume_idx == 0
    costume_frame = 0

    current_queue_idx = 0

    # Skip leading sentinels
    while current_queue_idx < len(move_queue) and move_queue[current_queue_idx] == TURN_SENTINEL:
        current_queue_idx += 1

    if current_queue_idx >= len(move_queue):
        print("No moves to record!")
        console.stop()
        return None, []

    move_name, move_def, target_actions, current_facing = move_queue[current_queue_idx]

    # Cape characters need a longer neutral hold so their cape physics damp to rest
    # before each move (see CAPE_SETTLE_FRAMES). settle_frames is the threshold used
    # by the return-to-neutral state below.
    is_cape_char = character.name in CAPE_CHARACTERS
    settle_frames = CAPE_SETTLE_FRAMES if is_cape_char else NEUTRAL_WAIT_FRAMES
    if is_cape_char:
        print(f"  Cape character {character.name}: settling {settle_frames}f at "
              f"neutral (incl. after each turn) to damp cape physics")

    # Per-move state
    move_triggered = False
    capturing = False
    frames_captured = 0
    capture_start_frame = None
    capture_end_frame = None
    input_phase = "jump" if move_def.get("aerial") else ("dash" if move_def.get("needs_dash") else "attack")
    phase_frame = 0
    trigger_retry_cooldown = 0
    need_turn = current_facing == "left"
    turn_done = not need_turn
    turn_frame = 0
    returning_to_neutral = False
    neutral_wait = 0
    move_start_time = time.time()
    MOVE_TIMEOUT_SEC = 30  # skip move if it takes longer than this

    # Results: list of dicts with move metadata
    completed_moves = []
    # P1 positions per frame for camera tracking during extraction
    recorded_positions = {}

    try:
        while True:
            gamestate = console.step()
            step_count += 1
            if gamestate is None:
                continue

            # Status logging
            if step_count % 30 == 0:
                p1_log = gamestate.players.get(1)
                if gamestate.menu_state == melee.Menu.IN_GAME and p1_log and wait_frames >= GO_WAIT_FRAMES:
                    pos_str = ""
                    if p1_log.position:
                        pos_str = f" pos=({p1_log.position.x:.1f},{p1_log.position.y:.1f})"
                    state_str = "neutral" if returning_to_neutral else ("turn" if not turn_done else (
                        "capturing" if capturing else f"trigger(cd={trigger_retry_cooldown})"))
                    print(f"  [f{gamestate.frame}] {p1_log.action.name:30s} facing={'R' if p1_log.facing else 'L'}"
                          f"{pos_str} | {state_str} move={move_name}({current_facing})")
                    sys.stdout.flush()
                elif step_count % 120 == 0:
                    if gamestate.menu_state == melee.Menu.IN_GAME and p1_log:
                        print(f"  [{step_count}] frame={gamestate.frame} action={p1_log.action.name}")
                    else:
                        print(f"  [{step_count}] {gamestate.menu_state}")
                    sys.stdout.flush()

            # --- Session timeout: bail if stuck in menus ---
            if not in_game and time.time() - session_start_time > SESSION_TIMEOUT_SEC:
                print(f"  SESSION TIMEOUT: stuck in menus for {SESSION_TIMEOUT_SEC}s, aborting session")
                sys.stdout.flush()
                break

            # --- Menus ---
            if gamestate.menu_state in (
                melee.Menu.CHARACTER_SELECT, melee.Menu.STAGE_SELECT,
                melee.Menu.MAIN_MENU, melee.Menu.POSTGAME_SCORES,
            ):
                p1_state = gamestate.players.get(controller.port)
                if (not costume_done
                        and gamestate.menu_state == melee.Menu.CHARACTER_SELECT
                        and p1_state and p1_state.character == character
                        and p1_state.coin_down):
                    if costume_frame < 8:
                        controller.release_all()
                        costume_frame += 1
                    elif costume_presses_remaining > 0:
                        phase = (costume_frame - 8) % 10
                        if phase < 2:
                            controller.press_button(melee.Button.BUTTON_Y)
                        else:
                            controller.release_all()
                        if phase == 9:
                            costume_presses_remaining -= 1
                            if costume_presses_remaining == 0:
                                print(f"  Costume set ({costume_idx} Y presses)")
                        costume_frame += 1
                    else:
                        controller.release_all()
                        costume_done = True
                    controller_cpu.release_all()
                    menu_helper_p2.menu_helper_simple(
                        gamestate=gamestate, controller=controller_cpu,
                        character_selected=opponent, stage_selected=stage,
                        cpu_level=0, costume=0, autostart=False,
                    )
                    continue

                menu_helper_p1.menu_helper_simple(
                    gamestate=gamestate, controller=controller,
                    character_selected=character, stage_selected=stage,
                    cpu_level=0, costume=0, autostart=True,
                )
                menu_helper_p2.menu_helper_simple(
                    gamestate=gamestate, controller=controller_cpu,
                    character_selected=opponent, stage_selected=stage,
                    cpu_level=0, costume=0, autostart=False,
                )
                in_game = False
                continue

            # --- In game ---
            if not in_game:
                total_wait = GO_WAIT_FRAMES
                print(f"In game! Waiting {total_wait} frames for GO! to clear...")
                sys.stdout.flush()
                in_game = True
                wait_frames = 0

            p1 = gamestate.players.get(1)
            if p1 is None:
                controller.release_all()
                continue

            wait_frames += 1
            if wait_frames < total_wait:
                controller.release_all()
                if wait_frames < 120:
                    controller_cpu.tilt_analog(melee.Button.BUTTON_MAIN, 0.65, 0.5)
                else:
                    controller_cpu.release_all()
                continue

            action = p1.action

            # Record position for camera tracking during extraction
            if p1.position:
                recorded_positions[int(gamestate.frame)] = (
                    float(p1.position.x), float(p1.position.y))

            # --- Per-move timeout: skip if stuck ---
            if time.time() - move_start_time > MOVE_TIMEOUT_SEC:
                print(f"  TIMEOUT: {move_name} ({current_facing}) took too long, skipping")
                sys.stdout.flush()
                controller.release_all()
                controller_cpu.release_all()
                # Advance to next move
                current_queue_idx += 1
                if (current_queue_idx < len(move_queue)
                        and move_queue[current_queue_idx] == TURN_SENTINEL):
                    current_queue_idx += 1
                    if current_queue_idx < len(move_queue):
                        _, _, _, new_facing = move_queue[current_queue_idx]
                        if new_facing != current_facing:
                            need_turn = True
                            turn_done = False
                            turn_frame = 0
                if current_queue_idx >= len(move_queue):
                    print(f"\nAll moves done for {character.name}/{costume_color}!")
                    break
                move_name, move_def, target_actions, current_facing = move_queue[current_queue_idx]
                move_triggered = False
                capturing = False
                frames_captured = 0
                capture_start_frame = None
                capture_end_frame = None
                input_phase = ("jump" if move_def.get("aerial")
                               else ("dash" if move_def.get("needs_dash") else "attack"))
                phase_frame = 0
                trigger_retry_cooldown = 0
                returning_to_neutral = True
                neutral_wait = 0
                move_start_time = time.time()
                continue

            if dolphin_mem.available and p1.position:
                dolphin_mem.set_camera(p1.position.x, p1.position.y)

            # --- Death/respawn recovery ---
            DEAD_ACTIONS = {
                melee.Action.DEAD_DOWN, melee.Action.DEAD_LEFT,
                melee.Action.DEAD_RIGHT, melee.Action.DEAD_UP,
                melee.Action.DEAD_FLY, melee.Action.DEAD_FLY_STAR,
                melee.Action.DEAD_FLY_SPLATTER, melee.Action.DEAD_FALL,
                melee.Action.ON_HALO_WAIT,
                melee.Action.ENTRY, melee.Action.ENTRY_START, melee.Action.ENTRY_END,
            }
            if action in DEAD_ACTIONS:
                controller.release_all()
                controller_cpu.release_all()
                continue
            if (action == melee.Action.STANDING
                    and (move_triggered or capturing)
                    and p1.position and abs(p1.position.y) > 10):
                print(f"  Respawn detected during {move_name}, resetting move state...")
                sys.stdout.flush()
                move_triggered = False
                capturing = False
                frames_captured = 0
                capture_start_frame = None
                input_phase = ("jump" if move_def.get("aerial")
                               else ("dash" if move_def.get("needs_dash") else "attack"))
                phase_frame = 0
                trigger_retry_cooldown = 0
                returning_to_neutral = True
                neutral_wait = 0
                need_turn = (p1.facing != (current_facing == "right"))
                turn_done = not need_turn
                turn_frame = 0
                continue

            # --- Return to neutral between moves ---
            if returning_to_neutral:
                controller.release_all()
                controller_cpu.release_all()
                if action == melee.Action.STANDING:
                    neutral_wait += 1
                    if neutral_wait >= settle_frames:
                        returning_to_neutral = False
                        print(f"  Neutral confirmed. Ready for next move.")
                        sys.stdout.flush()
                else:
                    neutral_wait = 0
                continue

            # --- Turn around if needed ---
            if not turn_done:
                if p1.facing == (current_facing == "right"):
                    if action == melee.Action.STANDING:
                        turn_done = True
                        if is_cape_char:
                            # The turn just whipped the cape; re-enter neutral so it
                            # damps to rest (settle_frames) before the move triggers.
                            returning_to_neutral = True
                            neutral_wait = 0
                    controller.release_all()
                else:
                    turn_stick_x = 0.35 if current_facing == "left" else 0.65
                    if turn_frame % 4 == 0:
                        controller.tilt_analog(melee.Button.BUTTON_MAIN, turn_stick_x, 0.5)
                    else:
                        controller.release_all()
                    turn_frame += 1
                controller_cpu.release_all()
                continue

            # --- Trigger move ---
            IDLE_ACTIONS = {melee.Action.STANDING, melee.Action.LANDING,
                            melee.Action.KNEE_BEND, melee.Action.CROUCH_END}
            generic_detect = (not target_actions and move_def.get("special"))

            if not capturing:
                if (target_actions and action in target_actions) or (
                        generic_detect and move_triggered and action not in IDLE_ACTIONS):
                    capture_start_frame = gamestate.frame
                    print(f"Capturing {move_name} ({current_facing}) / {action.name} "
                          f"(game frame {capture_start_frame})...")
                    sys.stdout.flush()
                    capturing = True
                    frames_captured = 0
                    controller.release_all()
                elif trigger_retry_cooldown > 0:
                    controller.release_all()
                    trigger_retry_cooldown -= 1
                elif move_def.get("aerial") or move_def.get("needs_dash"):
                    can_trigger = (not move_triggered
                                   or action in (melee.Action.STANDING, melee.Action.LANDING,
                                                 melee.Action.KNEE_BEND)
                                   or (move_def.get("aerial") and input_phase in ("jump", "double_jump", "attack"))
                                   or move_def.get("needs_dash"))
                    if can_trigger:
                        new_phase = trigger_move(controller, move_def, input_phase, phase_frame, character.name,
                                                facing_left=(current_facing == "left"))
                        if new_phase != input_phase:
                            input_phase = new_phase
                            phase_frame = 0
                        else:
                            phase_frame += 1
                        if not move_triggered:
                            print(f"Triggering {move_name} ({current_facing})...")
                            sys.stdout.flush()
                            move_triggered = True
                    else:
                        controller.release_all()
                else:
                    if action in (melee.Action.STANDING, melee.Action.LANDING,
                                  melee.Action.KNEE_BEND):
                        trigger_move(controller, move_def, "attack", 0, character.name,
                                     facing_left=(current_facing == "left"))
                        if not move_triggered:
                            print(f"Triggering {move_name} ({current_facing})...")
                            sys.stdout.flush()
                            move_triggered = True
                        trigger_retry_cooldown = 8
                    else:
                        controller.release_all()
                controller_cpu.release_all()
                continue

            # --- Capturing (counting frames) ---
            controller.release_all()
            controller_cpu.release_all()

            still_in_move = (
                (target_actions and action in target_actions) or
                (generic_detect and action not in IDLE_ACTIONS)
            )
            if still_in_move and frames_captured < 120:
                frames_captured += 1
            else:
                capture_end_frame = gamestate.frame
                print(f"  {move_name} ({current_facing}) complete! {frames_captured} action frames "
                      f"(game frames {capture_start_frame}-{capture_end_frame})")
                sys.stdout.flush()

                manifest_move = f"{move_name}_gfx" if gfx_session else move_name
                completed_moves.append({
                    "name": manifest_move,
                    "facing": current_facing,
                    "start_frame": int(capture_start_frame),
                    "end_frame": int(capture_end_frame),
                    "action_frames": int(frames_captured),
                })

                # Advance to next move
                current_queue_idx += 1

                if (current_queue_idx < len(move_queue)
                        and move_queue[current_queue_idx] == TURN_SENTINEL):
                    current_queue_idx += 1
                    if current_queue_idx < len(move_queue):
                        _, _, _, new_facing = move_queue[current_queue_idx]
                        if new_facing != current_facing:
                            need_turn = True
                            turn_done = False
                            turn_frame = 0

                if current_queue_idx >= len(move_queue):
                    print(f"\nAll moves recorded for {character.name}/{costume_color}!")
                    # Let the replay file finish writing
                    for _ in range(60):
                        gs = console.step()
                        if gs is None:
                            break
                        controller.release_all()
                        controller_cpu.release_all()
                    break

                # Reset per-move state
                move_name, move_def, target_actions, current_facing = move_queue[current_queue_idx]
                move_triggered = False
                capturing = False
                frames_captured = 0
                capture_start_frame = None
                capture_end_frame = None
                input_phase = ("jump" if move_def.get("aerial")
                               else ("dash" if move_def.get("needs_dash") else "attack"))
                phase_frame = 0
                trigger_retry_cooldown = 0
                returning_to_neutral = True
                neutral_wait = 0
                move_start_time = time.time()

    except KeyboardInterrupt:
        print("\nInterrupted")
    except Exception as e:
        print(f"\nDolphin disconnected or crashed: {e}")
    finally:
        dolphin_mem.close()

        # Find and copy the .slp replay file BEFORE stopping (console.stop deletes temp dir)
        slp_path = None
        if completed_moves:
            slp_files = sorted(
                [f for f in os.listdir(replay_dir) if f.endswith(".slp")],
                key=lambda f: os.path.getmtime(os.path.join(replay_dir, f)),
            )
            if slp_files:
                # Use the most recently modified .slp file
                slp_path = os.path.join(replay_dir, slp_files[-1])
                print(f"  Replay saved: {slp_path}")

        console.stop()
        print("Dolphin stopped.")

    if not completed_moves or not slp_path:
        print("No moves were recorded.")
        return None, []

    # Save session metadata
    metadata = {
        "session_id": session_id,
        "character": character.name,
        "costume_idx": costume_idx,
        "costume_color": costume_color,
        "opponent": opponent.name,
        "stage": stage.name,
        "bg_color": bg_color,
        "gfx": gfx,
        "gfx_session": gfx_session,
        "slp_path": slp_path,
        "moves": completed_moves,
        "positions": {str(k): v for k, v in recorded_positions.items()},
    }
    metadata_path = os.path.join(replay_dir, f"{session_id}_metadata.json")
    with open(metadata_path, "w") as f:
        json.dump(metadata, f, indent=2)

    print(f"  Metadata saved: {metadata_path}")
    print(f"  {len(completed_moves)} moves recorded")
    return metadata_path, completed_moves


EXTRACT_WORKERS = 2  # parallel Dolphin playback instances for extraction


def _extract_one_move(args):
    """Worker function: extract a single move from replay. Runs in thread pool."""
    (i, total, move, slp_path, character_name, costume_color, bg_color,
     gfx_session, positions, tmp_dir, manifest, manifest_lock) = args

    move_name = move["name"]
    facing = move["facing"]
    start_frame = move["start_frame"]
    end_frame = move["end_frame"]
    action_frames = move["action_frames"]

    # Add buffer frames
    buffered_start = max(start_frame - EXTRACT_BUFFER_BEFORE, -123)
    buffered_end = end_frame + EXTRACT_BUFFER_AFTER
    actual_buffer_before = start_frame - buffered_start - 1

    # Write JSON config
    move_tmp = os.path.join(tmp_dir, f"move_{i}")
    os.makedirs(move_tmp, exist_ok=True)
    json_path = os.path.join(move_tmp, "config.json")
    write_dolphin_json_config(slp_path, buffered_start, buffered_end, json_path)

    output_prefix = f"move_{i}"
    print(f"  [{i+1}/{total}] {move_name} ({facing}): "
          f"frames {start_frame}-{end_frame} ({action_frames}f)...")
    sys.stdout.flush()

    # Launch Playback → AVI
    success = launch_playback_and_wait(json_path, output_prefix, move_tmp,
                                        positions=positions)
    if not success:
        print(f"    [{move_name}] FAILED: no AVI output")
        return None

    avi_path = os.path.join(move_tmp, f"{output_prefix}.avi")

    # AVI → PNGs via FFmpeg
    png_tmp = os.path.join(move_tmp, "pngs")
    os.makedirs(png_tmp, exist_ok=True)
    ffmpeg_result = subprocess.run(
        [FFMPEG_PATH, "-y", "-i", avi_path,
         os.path.join(png_tmp, "%04d.png")],
        capture_output=True, text=True,
    )
    if ffmpeg_result.returncode != 0:
        print(f"    [{move_name}] FFmpeg failed: {ffmpeg_result.stderr[:200]}")
        return None

    # Trim buffer frames
    all_pngs = sorted(f for f in os.listdir(png_tmp) if f.endswith(".png"))
    trim_start = max(0, actual_buffer_before)
    trim_end = trim_start + action_frames + 1
    trim_start = min(trim_start, len(all_pngs))
    trim_end = min(trim_end, len(all_pngs))
    move_pngs = all_pngs[trim_start:trim_end]

    if not move_pngs:
        print(f"    [{move_name}] No frames after trimming (total={len(all_pngs)}, "
              f"trim=[{trim_start}:{trim_end}])")
        return None

    # Copy to final output dir
    output_dir = get_output_dir(character_name, costume_color, facing,
                                 move_name, gfx=gfx_session)
    if os.path.exists(output_dir):
        shutil.rmtree(output_dir)
    os.makedirs(output_dir, exist_ok=True)

    for j, fname in enumerate(move_pngs):
        shutil.copy2(os.path.join(png_tmp, fname),
                     os.path.join(output_dir, f"{j:03d}.png"))

    # Remove background
    files = remove_background(output_dir, bg_color)
    if files:
        # Crop frames to the character's union bounding box (per-move, so the
        # animation stays aligned) before measuring size or building GIFs.
        crop_to_union_bbox(output_dir, files)

        total_size = sum(os.path.getsize(os.path.join(output_dir, f)) for f in files)
        print(f"    [{move_name}] {len(files)} frames, {total_size // 1024}KB")
        with manifest_lock:
            update_manifest(manifest, character_name, costume_color,
                            facing, move_name, len(files))

        # Generate MP4 + GIFs (MP4 from raw AVI; GIFs from the cropped PNGs)
        generate_video_outputs(avi_path, output_dir, move_name,
                               trim_start, action_frames)

    # Clean up temp files
    shutil.rmtree(move_tmp, ignore_errors=True)
    return (move_name, facing, output_dir)


def run_extract_session(metadata_path, quality, manifest):
    """Phase 2: Extract move frames from .slp replay via AVI video dump.

    Runs up to EXTRACT_WORKERS parallel Dolphin playback instances.
    """
    import concurrent.futures
    import threading

    with open(metadata_path) as f:
        metadata = json.load(f)

    character_name = metadata["character"]
    costume_color = metadata["costume_color"]
    bg_color = metadata["bg_color"]
    stage_name = metadata["stage"]
    gfx = metadata.get("gfx", False)
    gfx_session = metadata.get("gfx_session", False)
    slp_path = metadata["slp_path"]
    moves = metadata["moves"]

    if not os.path.exists(slp_path):
        print(f"ERROR: Replay file not found: {slp_path}")
        return []

    print(f"\n{'='*60}")
    print(f"EXTRACT: {character_name} / {costume_color} ({EXTRACT_WORKERS} workers)")
    print(f"  Replay: {slp_path}")
    print(f"  {len(moves)} moves to extract")
    print(f"{'='*60}")

    # Configure global SlippiPlayback for AVI dump
    efb_map = {1: 2, 2: 4, 3: 6, 4: 7, 5: 8, 6: 9}
    setup_avi_dump(efb_scale=efb_map[quality])
    inject_playback_gecko_codes(stage_name, bg_color, gfx)

    # Load P1 positions for camera tracking
    positions = load_positions_from_metadata(metadata)
    if positions:
        print(f"  Camera tracking: {len(positions)} frames of position data")
    else:
        print("  Camera tracking: no position data (old metadata format)")

    tmp_dir = tempfile.mkdtemp(prefix='framegrab_extract_')
    manifest_lock = threading.Lock()

    # Build worker args
    worker_args = [
        (i, len(moves), move, slp_path, character_name, costume_color,
         bg_color, gfx_session, positions, tmp_dir, manifest, manifest_lock)
        for i, move in enumerate(moves)
    ]

    completed = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=EXTRACT_WORKERS) as pool:
            futures = pool.map(_extract_one_move, worker_args)
            for result in futures:
                if result is not None:
                    completed.append(result)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        restore_playback_gecko_codes()

    print(f"  Extraction complete: {len(completed)}/{len(moves)} moves")
    return completed


def find_session_metadata(character_name, costume_color, gfx_session=False):
    """Find all session metadata files for a character/costume."""
    replay_dir = get_replay_dir(character_name, costume_color)
    if not os.path.isdir(replay_dir):
        return []
    files = sorted([
        os.path.join(replay_dir, f)
        for f in os.listdir(replay_dir)
        if f.endswith("_metadata.json")
        and (gfx_session == ("_gfx_metadata" in f))
    ])
    return files


def main():
    args = parse_args()

    if args.list_moves:
        print("Available moves:")
        for name, info in sorted(MOVES.items()):
            tags = []
            if info.get("aerial"):
                tags.append("aerial")
            if info.get("needs_dash"):
                tags.append("dash")
            tag_str = f" ({', '.join(tags)})" if tags else ""
            actions = ", ".join(info["actions"])
            print(f"  {name:15s}{tag_str:12s} → detects: {actions}")
        return

    if args.list_characters:
        print("Available characters (costume index = Y presses):")
        chars = [c.name for c in melee.Character if c.value < 30]
        for c in chars:
            costumes = COSTUMES.get(c, [])
            if costumes:
                colors = ", ".join(f"{i}={col}" for i, col in enumerate(costumes))
                print(f"  {c:15s} {colors}")
            else:
                print(f"  {c}")
        return

    manifest = load_manifest()

    do_record = not args.extract_only
    do_extract = not args.record_only

    # --- Batch mode: --capture-all ---
    # Default tier list order for full cast captures
    TIER_LIST_ORDER = [
        "FOX", "FALCO", "MARTH", "SHEIK", "JIGGLYPUFF",
        "PEACH", "CPTFALCON", "POPO",
        "PIKACHU", "YOSHI", "SAMUS", "LUIGI",
        "DOC", "MARIO", "LINK", "YLINK", "DK", "GANONDORF",
        "ROY", "MEWTWO", "GAMEANDWATCH", "NESS", "ZELDA", "KIRBY", "BOWSER", "PICHU",
    ]

    if args.capture_all:
        # Determine character list
        if args.characters:
            char_names = [c.strip().upper() for c in args.characters.split(",")]
        else:
            char_names = TIER_LIST_ORDER

        # Resolve stage
        try:
            stage = melee.Stage[args.stage.upper()]
        except KeyError:
            print(f"Unknown stage: {args.stage}"); sys.exit(1)

        total_sessions = sum(len(COSTUMES.get(cn, ["default"])) for cn in char_names)
        session_num = 0

        phase_str = "RECORD+EXTRACT" if (do_record and do_extract) else ("RECORD" if do_record else "EXTRACT")
        print(f"BATCH {phase_str}: {len(char_names)} characters, ~{total_sessions} sessions")
        print(f"Characters: {', '.join(char_names)}")
        print(f"Force re-capture: {args.force}")
        print()

        char_done = 0
        for char_idx, char_name in enumerate(char_names):
            try:
                character = melee.Character[char_name]
            except KeyError:
                print(f"Unknown character: {char_name}, skipping")
                continue

            costumes = COSTUMES.get(char_name, ["default"])
            opponent = choose_opponent(character)
            print(f"\n{'#'*60}")
            print(f"# CHARACTER {char_idx+1}/{len(char_names)}: {char_name} ({len(costumes)} costumes)")
            print(f"{'#'*60}")

            for costume_idx, costume_color in enumerate(costumes):
                session_num += 1
                # Per-costume BG color (green costumes need black BG)
                if args.bg_color:
                    bg_color = args.bg_color
                elif char_name in BG_COSTUME_OVERRIDES and costume_color in BG_COSTUME_OVERRIDES[char_name]:
                    bg_color = BG_COSTUME_OVERRIDES[char_name][costume_color]
                else:
                    bg_color = BG_COLOR_OVERRIDES.get(char_name, "green")

                # Build move queue for both facings
                facings = ["right", "left"]
                full_queue = build_move_queue(char_name, facings)

                # Filter out already-captured moves (unless --force)
                if not args.force:
                    filtered = []
                    for item in full_queue:
                        if item == TURN_SENTINEL:
                            filtered.append(item)
                        else:
                            mn, md, ta, facing = item
                            if not is_move_captured(manifest, char_name, costume_color, facing, mn):
                                filtered.append(item)
                    full_queue = _clean_queue(filtered)

                if not full_queue and do_record:
                    print(f"\n[{session_num}/{total_sessions}] {char_name}/{costume_color}: "
                          f"all moves already captured, skipping")
                    # Still try extract if --extract-only and metadata exists
                    if not do_extract or do_record:
                        continue

                # --- Phase 1: Record ---
                metadata_paths = []
                if do_record and full_queue:
                    cleanup_dolphin_processes()
                    move_count = sum(1 for m in full_queue if m != TURN_SENTINEL)
                    print(f"\n[{session_num}/{total_sessions}] {char_name}/{costume_color}: "
                          f"{move_count} moves to record")

                    meta_path, _ = run_record_session(
                        character=character,
                        opponent=opponent,
                        costume_idx=costume_idx,
                        costume_color=costume_color,
                        move_queue=full_queue,
                        stage=stage,
                        bg_color=bg_color,
                        gfx=args.gfx,
                        manifest=manifest,
                    )
                    if meta_path:
                        metadata_paths.append(meta_path)

                    # GFX re-capture session
                    gfx_move_names = get_gfx_moves(char_name)
                    if gfx_move_names:
                        gfx_queue = build_move_queue(char_name, facings, only_moves=set(gfx_move_names))

                        if not args.force:
                            filtered = []
                            for item in gfx_queue:
                                if item == TURN_SENTINEL:
                                    filtered.append(item)
                                else:
                                    mn, md, ta, facing = item
                                    if not is_move_captured(manifest, char_name, costume_color,
                                                            facing, f"{mn}_gfx"):
                                        filtered.append(item)
                            gfx_queue = _clean_queue(filtered)

                        if gfx_queue:
                            cleanup_dolphin_processes()
                            gfx_count = sum(1 for m in gfx_queue if m != TURN_SENTINEL)
                            print(f"\n  GFX session: {gfx_count} moves to re-record with effects")
                            gfx_meta, _ = run_record_session(
                                character=character,
                                opponent=opponent,
                                costume_idx=costume_idx,
                                costume_color=costume_color,
                                move_queue=gfx_queue,
                                stage=stage,
                                bg_color="black",
                                gfx=True,
                                manifest=manifest,
                                gfx_session=True,
                            )
                            if gfx_meta:
                                metadata_paths.append(gfx_meta)

                # --- Phase 2: Extract ---
                if do_extract:
                    # If we just recorded, use those metadata files.
                    # If extract-only, find existing metadata files.
                    if not metadata_paths:
                        metadata_paths = find_session_metadata(char_name, costume_color)
                        metadata_paths += find_session_metadata(char_name, costume_color, gfx_session=True)

                    for meta_path in metadata_paths:
                        run_extract_session(meta_path, args.quality, manifest)

            char_done += 1
            print(f"\n>>> {char_name} DONE ({char_done}/{len(char_names)} characters complete)")

        print(f"\n{'='*60}")
        print(f"BATCH COMPLETE: {char_done}/{len(char_names)} characters, {session_num} sessions")
        print(f"Manifest: {MANIFEST_PATH}")
        print(f"{'='*60}")
        return

    # --- Single mode ---
    # Resolve character
    try:
        character = melee.Character[args.character.upper()]
    except KeyError:
        print(f"Unknown character: {args.character}")
        print("Use --list-characters to see options.")
        sys.exit(1)

    # Resolve color → costume index
    if args.color:
        char_costumes = COSTUMES.get(character.name, [])
        color_lower = args.color.lower()
        matches = [i for i, c in enumerate(char_costumes) if color_lower in c.lower()]
        if not matches:
            print(f"Unknown color '{args.color}' for {character.name}")
            print(f"Available: {', '.join(char_costumes)}")
            sys.exit(1)
        args.costume = matches[0]

    # Resolve costume color name
    char_costumes = COSTUMES.get(character.name, [])
    if char_costumes and args.costume < len(char_costumes):
        costume_color = char_costumes[args.costume]
    else:
        costume_color = f"costume{args.costume}"

    # Resolve opponent
    opponent = choose_opponent(character)
    if args.opponent.upper() != "MARIO":
        try:
            opponent = melee.Character[args.opponent.upper()]
        except KeyError:
            print(f"Unknown opponent: {args.opponent}"); sys.exit(1)
    if character == opponent:
        opponent = melee.Character.FOX
        print("Note: Using FOX as opponent (same character causes costume collision)")

    # Resolve stage
    try:
        stage = melee.Stage[args.stage.upper()]
    except KeyError:
        print(f"Unknown stage: {args.stage}"); sys.exit(1)

    # Auto-select background color
    bg_color = args.bg_color if args.bg_color else BG_COLOR_OVERRIDES.get(character.name, "green")

    stage_name = stage.name
    if stage_name not in GECKO_STAGE:
        print(f"Note: No stage removal codes for {stage_name} — stage will be visible.")

    # Build move queue
    if args.move:
        move_names = [m.strip().lower() for m in args.move.split(",")]
        move_queue = []
        for mn in move_names:
            if mn not in MOVES:
                print(f"Unknown move: {mn}")
                print("Use --list-moves to see options.")
                sys.exit(1)
            md = MOVES[mn]
            if md.get("special"):
                ta = resolve_special_actions(character.name, mn)
                if not ta:
                    ta = []
            else:
                ta = resolve_action_enums(md["actions"])
                if not ta:
                    print(f"Warning: No matching Action enums found for {mn}")
                    sys.exit(1)
            move_queue.append((mn, md, ta, args.facing))
    else:
        move_queue = build_move_queue(character.name, [args.facing])

    if not move_queue and do_record:
        print("No moves to capture!")
        return

    print(f"Character: {character.name}  Costume: {costume_color}  Facing: {args.facing}")
    print(f"Opponent:  {opponent.name}  Stage: {stage_name}")
    move_names_display = [m[0] for m in move_queue if m != TURN_SENTINEL]
    print(f"Moves:     {', '.join(move_names_display)}")
    print(f"Output:    {BASE_OUTPUT_DIR}/{character.name}/{costume_color}/*/")

    # --- Phase 1: Record ---
    metadata_paths = []
    if do_record:
        meta_path, _ = run_record_session(
            character=character,
            opponent=opponent,
            costume_idx=args.costume,
            costume_color=costume_color,
            move_queue=move_queue,
            stage=stage,
            bg_color=bg_color,
            gfx=args.gfx,
            manifest=manifest,
        )
        if meta_path:
            metadata_paths.append(meta_path)

    # --- Phase 2: Extract ---
    if do_extract:
        if not metadata_paths:
            metadata_paths = find_session_metadata(character.name, costume_color)
        for meta_path in metadata_paths:
            run_extract_session(meta_path, args.quality, manifest)

    print("Done!")


def _clean_queue(queue):
    """Remove empty turn sentinels and trailing/leading sentinels."""
    # Remove consecutive sentinels and sentinels at start/end
    cleaned = []
    for item in queue:
        if item == TURN_SENTINEL:
            # Only add sentinel if there's a real move before it
            if cleaned and cleaned[-1] != TURN_SENTINEL:
                cleaned.append(item)
        else:
            cleaned.append(item)
    # Remove trailing sentinel
    while cleaned and cleaned[-1] == TURN_SENTINEL:
        cleaned.pop()
    # Remove leading sentinel
    while cleaned and cleaned[0] == TURN_SENTINEL:
        cleaned.pop(0)
    return cleaned


if __name__ == "__main__":
    main()
