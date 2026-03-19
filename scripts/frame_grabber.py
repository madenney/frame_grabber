"""
Frame Grabber: Capture every frame of a character's move in Melee.

Uses Dolphin's built-in frame dump for pixel-perfect captures.
Gecko codes: no HUD, no shadows, no screen shake, no stage/background.
C2 injection: camera tracks P1 only (zoomed in close-up).
Post-processing: black background → transparent PNG.

Usage:
    cd /home/matt/Projects/frame_grabber
    venv/bin/python scripts/frame_grabber.py --character FOX --move dsmash
    venv/bin/python scripts/frame_grabber.py --character MARTH --move fsmash --opponent FALCO
    venv/bin/python scripts/frame_grabber.py --list-moves
    venv/bin/python scripts/frame_grabber.py --list-characters
"""

import argparse
import configparser
import melee
import numpy as np
import os
from PIL import Image
import shutil
import sys
import time

# --- Paths ---
DOLPHIN_PATH = os.path.expanduser(
    "~/.config/Slippi Launcher/netplay/Slippi_Online-x86_64.AppImage"
)
ISO_PATH = os.path.expanduser("~/Files/melee/melee(vanilla).iso")
BASE_OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "output", "captures")

# How long to wait after match starts for "GO!" to clear (~3 seconds = ~180 frames)
GO_WAIT_FRAMES = 180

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
    "dash_attack":  {"actions": ["DASH_ATTACK"], "stick": (1.0, 0.5), "button": "A", "needs_dash": True},
    # Specials
    "neutral_b":    {"actions": ["NEUTRAL_B_CHARGING", "NEUTRAL_B_ATTACKING", "NEUTRAL_B_FULL_CHARGE"],
                     "stick": (0.5, 0.5), "button": "B"},
    "side_b":       {"actions": ["SWORD_DANCE_1", "LASER_GUN_GROUND"],  # varies by character
                     "stick": (1.0, 0.5), "button": "B", "detect_any_b": True},
    "up_b":         {"actions": ["UP_B_GROUND"], "stick": (0.5, 1.0), "button": "B"},
    "down_b":       {"actions": ["DOWN_B_GROUND_START", "DOWN_B_GROUND"],
                     "stick": (0.5, 0.0), "button": "B"},
    # Aerials (need jump first)
    "nair":         {"actions": ["NAIR"], "stick": (0.5, 0.5), "button": "A", "aerial": True},
    "fair":         {"actions": ["FAIR"], "stick": (0.65, 0.5), "button": "A", "aerial": True},
    "bair":         {"actions": ["BAIR"], "stick": (0.35, 0.5), "button": "A", "aerial": True},
    "uair":         {"actions": ["UAIR"], "stick": (0.5, 0.65), "button": "A", "aerial": True},
    "dair":         {"actions": ["DAIR"], "stick": (0.5, 0.35), "button": "A", "aerial": True},
    # Grabs
    "grab":         {"actions": ["GRAB"], "stick": (0.5, 0.5), "button": "Z"},
}

# --- Costume colors (index = Y presses on CSS) ---
# Costume colors — shifted by 1 from SSBWiki because the menu helper
# cycles once during character selection. Index 0 = what you get with
# 0 extra Y presses from our tool (which is SSBWiki's costume 1).
COSTUMES = {
    "BOWSER":       ["red", "blue", "black", "green"],
    "CPTFALCON":    ["black", "red", "white", "green", "blue", "gray-blue"],
    "DK":           ["black", "red", "blue", "green", "brown"],
    "DOC":          ["red", "blue", "green", "black", "white"],
    "FALCO":        ["red", "blue", "green", "tan"],
    "FOX":          ["red", "blue", "green", "white"],
    "GANONDORF":    ["red", "blue", "green", "purple", "brown"],
    "POPO":         ["green", "orange", "red", "blue"],
    "JIGGLYPUFF":   ["red-flower", "blue-bow", "green-band", "yellow-crown", "pink"],
    "KIRBY":        ["yellow", "blue", "red", "green", "white", "pink"],
    "LINK":         ["red", "blue", "black", "white", "green"],
    "LUIGI":        ["white", "blue", "pink", "green"],
    "MARIO":        ["yellow", "green", "blue", "black", "red"],  # confirmed by user
    "MARTH":        ["red", "green", "black", "white", "navy"],
    "MEWTWO":       ["red", "blue", "green", "purple"],
    "GAMEANDWATCH": ["red", "blue", "green", "black"],
    "NESS":         ["yellow", "blue", "green", "red"],
    "PEACH":        ["yellow", "white", "blue", "green", "pink"],
    "PICHU":        ["red", "blue", "green", "yellow"],
    "PIKACHU":      ["red-hat", "blue-hat", "green-band", "yellow"],
    "ROY":          ["red", "blue", "green", "yellow", "purple"],
    "SAMUS":        ["pink", "black", "green", "purple", "orange"],
    "YOSHI":        ["red", "blue", "yellow", "pink", "cyan", "green"],
    "YLINK":        ["red", "blue", "white", "black", "green"],
    "ZELDA":        ["red", "blue", "green", "white", "pink"],
    "SHEIK":        ["red", "blue", "green", "white", "indigo"],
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

    Hooks Camera_8002958C (bounds calc). Replaces with P1-only bounds,
    adds Y offset to center character, and sets background color.
    """
    # Background color written to camera struct RGB at 0x80452C70
    # lis r0 sets RG channels; magenta needs ori for blue channel
    base = (
        "3C808045 60843090\n"  # lis r4, 0x8045; ori r4, r4, 0x3090 (P1 pos)
        "C0040000 C0240004\n"  # lfs f0, 0(r4)=P1.x; lfs f1, 4(r4)=P1.y
        "3C004120 90030000\n"  # lis r0, 0x4120 (10.0f); stw r0, 0(r3) (scratch)
        "C0430000 EC21102A\n"  # lfs f2, 0(r3)=10.0; fadds f1, f1, f2
        "D0030000 D0230004\n"  # stfs f0→x_min; stfs f1→y_min
        "D0030008 D023000C\n"  # stfs f0→x_max; stfs f1→y_max
        "38000001 90030010\n"  # li r0, 1; stw→total_subjects
    )

    # 2 instructions: lis+stw (17 total = 9 lines, 1 NOP pad)
    # Only colors with B=0 work (lis sets R,G only)
    bg_values = {"black": "0000", "green": "00FF", "yellow": "FFFF"}
    bg_hex = bg_values[bg_color]
    bg_code = (
        f"3C00{bg_hex} 9004FBE0\n"  # lis r0, bg_color; stw r0, -0x420(r4)
        "4E800020 00000000"    # blr; nop
    )

    return f"C202958C 00000009\n{base}{bg_code}"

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
    """Configure Dolphin to dump every rendered frame as PNG."""
    config_path = os.path.join(home_path, "Config")

    dolphin_ini = os.path.join(config_path, "Dolphin.ini")
    config = configparser.ConfigParser()
    config.read(dolphin_ini)
    if not config.has_section("Movie"):
        config.add_section("Movie")
    config.set("Movie", "DumpFrames", "True")
    config.set("Movie", "DumpFramesSilent", "True")
    with open(dolphin_ini, "w") as f:
        config.write(f)

    gfx_ini = os.path.join(config_path, "GFX.ini")
    config = configparser.ConfigParser()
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


def resolve_action_enums(action_names):
    """Convert action name strings to melee.Action enums."""
    actions = []
    for name in action_names:
        try:
            actions.append(melee.Action[name])
        except KeyError:
            pass  # Skip actions that don't exist in this version
    return actions


def trigger_move(controller, move_def, phase, frame_in_phase):
    """Send controller inputs to trigger a move.

    Returns the current input phase name.
    """
    if move_def.get("aerial"):
        if phase == "jump":
            # Jump: press Y for a few frames, then release
            if frame_in_phase == 0:
                controller.press_button(melee.Button.BUTTON_Y)
            elif frame_in_phase >= 2:
                controller.release_button(melee.Button.BUTTON_Y)
                # Wait for character to be airborne
                if frame_in_phase >= 6:
                    return "attack"
            return "jump"
        # Fall through to attack phase

    if move_def.get("needs_dash"):
        if phase == "dash":
            # Dash forward for a few frames first
            controller.tilt_analog(melee.Button.BUTTON_MAIN, 1.0, 0.5)
            if frame_in_phase >= 8:
                return "attack"
            return "dash"

    # Attack phase: set stick + press button
    sx, sy = move_def["stick"]
    controller.tilt_analog(melee.Button.BUTTON_MAIN, sx, sy)
    btn_name = move_def["button"]
    if btn_name == "A":
        controller.press_button(melee.Button.BUTTON_A)
    elif btn_name == "B":
        controller.press_button(melee.Button.BUTTON_B)
    elif btn_name == "Z":
        controller.press_button(melee.Button.BUTTON_Z)
    return "attack"


def remove_background(output_dir, bg_color="black"):
    """Convert background to transparent on all PNGs in directory."""
    files = sorted(
        [f for f in os.listdir(output_dir) if f.endswith((".png", ".ppm", ".bmp"))],
        key=lambda f: int(f.split("_")[1].split(".")[0]),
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
                is_bg = (g > 200) & (r < 80) & (b < 80)
            elif bg_color == "yellow":
                is_bg = (r > 200) & (g > 200) & (b < 80)
            else:
                is_bg = (r + g + b) < 15

            arr[:, :, 3] = np.where(is_bg, 0, 255)
            Image.fromarray(arr).save(path)
            good_files.append(f)
        except Exception:
            os.remove(path)  # remove corrupt/partial file
    return good_files


def parse_args():
    parser = argparse.ArgumentParser(
        description="Frame Grabber: Capture every frame of a Melee character's move.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--character", "-c", default="FOX",
                        help="Character to capture (default: FOX)")
    parser.add_argument("--move", "-m", default="dsmash",
                        help="Move to capture (default: dsmash). Use --list-moves to see options.")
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
    parser.add_argument("--bg-color", default="black", choices=["black", "green", "yellow"],
                        help="Background color for chroma key (default: black). "
                             "Use green or yellow for characters with dark VFX.")
    parser.add_argument("--list-moves", action="store_true",
                        help="List available move names and exit")
    parser.add_argument("--list-characters", action="store_true",
                        help="List available character names and exit")
    return parser.parse_args()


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

    # Resolve opponent
    try:
        opponent = melee.Character[args.opponent.upper()]
    except KeyError:
        print(f"Unknown opponent: {args.opponent}")
        sys.exit(1)

    # Resolve stage
    try:
        stage = melee.Stage[args.stage.upper()]
    except KeyError:
        print(f"Unknown stage: {args.stage}")
        sys.exit(1)

    # Resolve move
    move_name = args.move.lower()
    if move_name not in MOVES:
        print(f"Unknown move: {args.move}")
        print("Use --list-moves to see options.")
        sys.exit(1)

    move_def = MOVES[move_name]
    target_actions = resolve_action_enums(move_def["actions"])
    if not target_actions:
        print(f"Warning: No matching Action enums found for {move_name}")
        print(f"  Tried: {move_def['actions']}")
        sys.exit(1)

    # Output directory: output/captures/CHARACTER/MOVE/
    output_dir = os.path.join(BASE_OUTPUT_DIR, character.name, move_name)
    os.makedirs(output_dir, exist_ok=True)

    stage_name = stage.name
    if stage_name not in GECKO_STAGE:
        print(f"Note: No stage removal codes for {stage_name} — stage will be visible.")

    print(f"Character: {character.name}  Move: {move_name}  Stage: {stage_name}")
    print(f"Opponent:  {opponent.name}   Detecting: {[a.name for a in target_actions]}")
    print(f"Output:    {output_dir}/")

    # --- Setup ---
    print("\nCreating console...")
    console = melee.Console(
        path=DOLPHIN_PATH,
        is_dolphin=True,
        tmp_home_directory=True,
        fullscreen=False,
        gfx_backend="",
        disable_audio=True,
        setup_gecko_codes=True,
        infinite_time=True,
        save_replays=False,
        allow_old_version=True,
    )

    home_path = console._get_dolphin_home_path()
    # Quality multiplier → EFBScale: 1→2, 2→4, 3→6, 4→7, 5→8, 6→9
    efb_map = {1: 2, 2: 4, 3: 6, 4: 7, 5: 8, 6: 9}
    setup_frame_dump(home_path, efb_scale=efb_map[args.quality])
    inject_gecko_codes(home_path, stage_name, args.bg_color, args.gfx)
    print("Gecko codes + frame dump configured")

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
        print("ERROR: Failed to connect"); sys.exit(1)
    if not controller.connect():
        print("ERROR: Failed to connect P1"); sys.exit(1)
    if not controller_cpu.connect():
        print("ERROR: Failed to connect P2"); sys.exit(1)

    print("Connected!")
    sys.stdout.flush()

    # --- State machine ---
    dump_dir = os.path.join(home_path, "Dump", "Frames")
    in_game = False
    move_triggered = False
    capturing = False
    move_ended = False
    frames_captured = 0
    wait_frames = 0
    step_count = 0
    capture_start_dump_index = None
    capture_end_dump_index = None
    input_phase = "jump" if move_def.get("aerial") else ("dash" if move_def.get("needs_dash") else "attack")
    phase_frame = 0
    costume_presses_remaining = args.costume
    costume_done = args.costume == 0
    costume_frame = 0  # own frame counter for costume cycling
    need_turn = args.facing == "left"  # P1 starts facing right; need to turn if left
    turn_done = not need_turn

    try:
        while True:
            gamestate = console.step()
            step_count += 1
            if gamestate is None:
                continue

            # Status
            if step_count % 120 == 0:
                p1 = gamestate.players.get(1)
                if gamestate.menu_state == melee.Menu.IN_GAME and p1:
                    print(f"  [{step_count}] frame={gamestate.frame} action={p1.action.name}")
                else:
                    print(f"  [{step_count}] {gamestate.menu_state}")
                sys.stdout.flush()

            # --- Menus ---
            if gamestate.menu_state in (
                melee.Menu.CHARACTER_SELECT, melee.Menu.STAGE_SELECT,
                melee.Menu.MAIN_MENU, melee.Menu.POSTGAME_SCORES,
            ):
                # Costume cycling: after character selected, press Y before autostarting
                p1_state = gamestate.players.get(controller.port)
                if (not costume_done
                        and gamestate.menu_state == melee.Menu.CHARACTER_SELECT
                        and p1_state and p1_state.character == character
                        and p1_state.coin_down):
                    # Y cycling: 8 frame release gap, then 2 held / 8 released per press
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
                                print(f"  Costume set ({args.costume} Y presses)")
                        costume_frame += 1
                    else:
                        controller.release_all()
                        costume_done = True
                    controller_cpu.release_all()
                    # Still let P2 select while we cycle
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
                move_triggered = False
                capturing = False
                continue

            # --- In game ---
            if not in_game:
                print(f"In game! Waiting {GO_WAIT_FRAMES} frames for GO! to clear...")
                sys.stdout.flush()
                in_game = True
                wait_frames = 0

            p1 = gamestate.players.get(1)
            if p1 is None:
                controller.release_all()
                continue

            # Wait for match to stabilize
            wait_frames += 1
            if wait_frames < GO_WAIT_FRAMES:
                controller.release_all()
                controller_cpu.release_all()
                continue

            action = p1.action

            # --- Turn around if needed ---
            if not turn_done:
                if p1.facing == (args.facing == "right"):
                    # Facing the right way — wait until standing still
                    if action in (melee.Action.STANDING, melee.Action.LANDING):
                        turn_done = True
                    controller.release_all()
                else:
                    # Gentle tilt left to turn in place (not a dash)
                    controller.tilt_analog(melee.Button.BUTTON_MAIN, 0.35, 0.5)
                controller_cpu.release_all()
                continue

            # --- Trigger move ---
            if not capturing:
                if action in target_actions:
                    # Count existing dump files to know where our move frames start
                    capture_start_dump_index = len(os.listdir(dump_dir))
                    print(f"Capturing {action.name} (game frame {gamestate.frame}, "
                          f"dump index {capture_start_dump_index})...")
                    sys.stdout.flush()
                    capturing = True
                    controller.release_all()
                elif not move_triggered or action in (melee.Action.STANDING, melee.Action.LANDING,
                                                       melee.Action.KNEE_BEND):
                    new_phase = trigger_move(controller, move_def, input_phase, phase_frame)
                    if new_phase != input_phase:
                        input_phase = new_phase
                        phase_frame = 0
                    else:
                        phase_frame += 1
                    if not move_triggered:
                        print(f"Triggering {move_name}...")
                        sys.stdout.flush()
                        move_triggered = True
                else:
                    controller.release_all()
                controller_cpu.release_all()
                continue

            # --- Capturing ---
            controller.release_all()
            controller_cpu.release_all()
            frames_captured += 1

            if move_ended:
                # We already got 1 extra frame after the move, now stop
                capture_end_dump_index = len(os.listdir(dump_dir))
                print(f"Move complete! {frames_captured} frames "
                      f"(dump indices {capture_start_dump_index}-{capture_end_dump_index})")
                break

            if action not in target_actions or frames_captured > 120:
                move_ended = True  # capture 1 more frame then stop

    except KeyboardInterrupt:
        print("\nInterrupted")
    finally:
        # Collect only move frames (±1 buffer) before stopping
        if os.path.exists(dump_dir):
            all_dumps = sorted(
                [f for f in os.listdir(dump_dir) if f.endswith((".png", ".ppm", ".bmp"))],
                key=lambda f: int(f.split("_")[1].split(".")[0]),
            )
            total = len(all_dumps)
            if capture_start_dump_index is not None:
                start = max(0, capture_start_dump_index - 1)
                end = min(total, (capture_end_dump_index or total) + 1)
                move_dumps = all_dumps[start:end]
                print(f"\nDolphin dumped {total} total frames. "
                      f"Saving {len(move_dumps)} move frames (indices {start}-{end-1})...")
            else:
                move_dumps = []
                print(f"\nDolphin dumped {total} total frames. "
                      f"No move captured — nothing to save.")
            for i, f in enumerate(move_dumps):
                # Rename to sequential: frame_000.png, frame_001.png, ...
                ext = os.path.splitext(f)[1]
                dst = os.path.join(output_dir, f"frame_{i:03d}{ext}")
                shutil.copy2(os.path.join(dump_dir, f), dst)

        console.stop()
        print("Dolphin stopped.")

    # --- Post-processing ---
    files = remove_background(output_dir, args.bg_color)
    if files:
        total_size = sum(os.path.getsize(os.path.join(output_dir, f)) for f in files)
        print(f"Done! {len(files)} transparent PNGs in {output_dir}/")
        print(f"Total: {total_size // (1024*1024)}MB")


if __name__ == "__main__":
    main()
