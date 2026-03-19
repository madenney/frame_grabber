"""
Proof-of-concept: Boot Melee via libmelee, navigate menus, get into a match,
trigger a move, and capture screenshots of each frame.

Usage:
    cd /home/matt/Projects/frame_grabber
    venv/bin/python scripts/poc_dolphin.py
"""

import melee
import os
import subprocess
import sys
import time

# Paths
DOLPHIN_PATH = os.path.expanduser(
    "~/.config/Slippi Launcher/netplay/Slippi_Online-x86_64.AppImage"
)
ISO_PATH = os.path.expanduser("~/Files/melee/melee(vanilla).iso")
OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "output", "poc_frames")

os.makedirs(OUTPUT_DIR, exist_ok=True)


def find_dolphin_window():
    """Find the Dolphin emulator window ID using xdotool."""
    try:
        result = subprocess.run(
            ["xdotool", "search", "--name", "Slippi Dolphin"],
            capture_output=True, text=True, timeout=5,
        )
        wids = result.stdout.strip().split("\n")
        if wids and wids[0]:
            return wids[-1]  # take last (usually the render window)
    except Exception:
        pass
    # Fallback: search for any dolphin window
    try:
        result = subprocess.run(
            ["xdotool", "search", "--name", "Dolphin"],
            capture_output=True, text=True, timeout=5,
        )
        wids = result.stdout.strip().split("\n")
        if wids and wids[0]:
            return wids[-1]
    except Exception:
        pass
    return None


def screenshot_window(window_id, output_path):
    """Take a screenshot of a specific window using ImageMagick import."""
    subprocess.run(
        ["import", "-window", window_id, output_path],
        capture_output=True, timeout=5,
    )


# --- Setup console ---
print("Creating console...")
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

# --- Setup controllers ---
controller = melee.Controller(console=console, port=1, type=melee.ControllerType.STANDARD)
controller_cpu = melee.Controller(console=console, port=2, type=melee.ControllerType.STANDARD)

# --- Menu helpers ---
menu_helper_p1 = melee.MenuHelper()
menu_helper_p2 = melee.MenuHelper()

# --- Boot ---
print("Starting Dolphin...")
sys.stdout.flush()
console.run(iso_path=ISO_PATH)

print("Waiting for Dolphin to initialize...")
sys.stdout.flush()
time.sleep(3)

print("Connecting to console (enet)...")
sys.stdout.flush()
if not console.connect():
    print("ERROR: Failed to connect to console")
    sys.exit(1)

print("Connecting controllers...")
sys.stdout.flush()
if not controller.connect():
    print("ERROR: Failed to connect controller P1")
    sys.exit(1)
if not controller_cpu.connect():
    print("ERROR: Failed to connect controller P2")
    sys.exit(1)

print("Connected! Navigating menus...")
sys.stdout.flush()

# --- Find Dolphin window for screenshots ---
dolphin_wid = None

# --- Main loop ---
CHARACTER = melee.Character.FOX
STAGE = melee.Stage.FINAL_DESTINATION
TARGET_ACTION = melee.Action.DOWNSMASH

in_game = False
move_triggered = False
capturing = False
frames_captured = 0
wait_frames = 0
step_count = 0

try:
    while True:
        gamestate = console.step()
        step_count += 1

        if step_count % 60 == 0:
            if gamestate:
                p1 = gamestate.players.get(1)
                if gamestate.menu_state == melee.Menu.IN_GAME and p1:
                    print(f"[step {step_count}] frame={gamestate.frame} action={p1.action.name} action_frame={p1.action_frame}")
                else:
                    print(f"[step {step_count}] menu_state={gamestate.menu_state}")
            else:
                print(f"[step {step_count}] gamestate=None")
            sys.stdout.flush()

        if gamestate is None:
            continue

        # --- In menus ---
        if gamestate.menu_state in (
            melee.Menu.CHARACTER_SELECT,
            melee.Menu.STAGE_SELECT,
            melee.Menu.MAIN_MENU,
            melee.Menu.POSTGAME_SCORES,
            melee.Menu.SLIPPI_ONLINE_CSS,
        ):
            menu_helper_p1.menu_helper_simple(
                gamestate=gamestate, controller=controller,
                character_selected=CHARACTER, stage_selected=STAGE,
                cpu_level=0, costume=0, autostart=True,
            )
            menu_helper_p2.menu_helper_simple(
                gamestate=gamestate, controller=controller_cpu,
                character_selected=melee.Character.MARIO, stage_selected=STAGE,
                cpu_level=1, costume=0, autostart=False,
            )
            in_game = False
            move_triggered = False
            capturing = False
            continue

        # --- In game ---
        if not in_game:
            print(f"In game! frame={gamestate.frame}")
            sys.stdout.flush()
            in_game = True
            wait_frames = 0

        p1 = gamestate.players.get(1)
        if p1 is None:
            controller.release_all()
            continue

        # Wait for match to settle + find dolphin window
        wait_frames += 1
        if wait_frames < 90:
            controller.release_all()
            controller_cpu.release_all()
            if wait_frames == 60 and dolphin_wid is None:
                dolphin_wid = find_dolphin_window()
                if dolphin_wid:
                    print(f"Found Dolphin window: {dolphin_wid}")
                else:
                    print("WARNING: Could not find Dolphin window for screenshots")
                sys.stdout.flush()
            continue

        action = p1.action
        action_frame = p1.action_frame

        # Trigger the move
        if not capturing:
            if action == TARGET_ACTION:
                print(f"Capture started! action_frame={action_frame}")
                sys.stdout.flush()
                capturing = True
                controller.release_all()
            elif not move_triggered or action in (melee.Action.STANDING, melee.Action.LANDING):
                controller.tilt_analog(melee.Button.BUTTON_MAIN, 0.5, 0.0)
                controller.press_button(melee.Button.BUTTON_A)
                if not move_triggered:
                    print(f"Triggering {TARGET_ACTION.name}... current={action.name}")
                    sys.stdout.flush()
                    move_triggered = True
            else:
                controller.release_all()
            controller_cpu.release_all()
            continue

        # --- Capturing frames ---
        controller.release_all()
        controller_cpu.release_all()
        frames_captured += 1

        # Take screenshot
        if dolphin_wid:
            fname = f"fox_downsmash_frame{action_frame:03d}.png"
            fpath = os.path.join(OUTPUT_DIR, fname)
            screenshot_window(dolphin_wid, fpath)

        print(f"  Frame {frames_captured}: action_frame={action_frame}")
        sys.stdout.flush()

        if frames_captured >= 49 or action != TARGET_ACTION:
            print(f"\nCapture complete! Got {frames_captured} frames.")
            break

except KeyboardInterrupt:
    print("\nInterrupted by user")
finally:
    console.stop()
    print("Dolphin stopped.")

# List what was captured
captured = sorted(os.listdir(OUTPUT_DIR))
print(f"\n{len(captured)} files in {OUTPUT_DIR}:")
for f in captured:
    size = os.path.getsize(os.path.join(OUTPUT_DIR, f))
    print(f"  {f} ({size // 1024}KB)")
