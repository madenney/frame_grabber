"""Quick test: cycle through characters/costumes on CSS to verify color labels.
Press Enter to advance to the next test. Ctrl+C to quit."""
import sys, time, melee, os, threading

sys.path.insert(0, os.path.dirname(__file__))
from frame_grabber import DOLPHIN_PATH, ISO_PATH, COSTUMES

import random
# Generate random test cases — different character each time, random costume
all_chars = list(COSTUMES.keys())
TESTS = []
for _ in range(20):
    char = random.choice(all_chars)
    idx = random.randint(0, len(COSTUMES[char]) - 1)
    TESTS.append((char, idx))

# Non-blocking input check
advance = threading.Event()
def input_thread():
    while True:
        try:
            input()
            advance.set()
        except EOFError:
            break

t = threading.Thread(target=input_thread, daemon=True)
t.start()

console = melee.Console(
    path=DOLPHIN_PATH, is_dolphin=True, tmp_home_directory=True,
    fullscreen=False, gfx_backend="", disable_audio=True,
    setup_gecko_codes=True, save_replays=False, allow_old_version=True,
)

controller = melee.Controller(console=console, port=1, type=melee.ControllerType.STANDARD)
menu_helper = melee.MenuHelper()

print("Starting Dolphin...")
console.run(iso_path=ISO_PATH)
time.sleep(3)
if not console.connect():
    print("Failed to connect"); sys.exit(1)
if not controller.connect():
    print("Failed to connect controller"); sys.exit(1)

test_idx = 0
char_name, costume_idx = TESTS[test_idx]
costume_color = COSTUMES.get(char_name, ["?"])[costume_idx]
character = melee.Character[char_name]

# Costume selection state
costume_presses_remaining = costume_idx
costume_done = costume_idx == 0
costume_frame = 0
coin_placed = False
printed = False

print(f"\n>>> TEST {test_idx+1}/{len(TESTS)}: {char_name} costume {costume_idx} = \"{costume_color}\"")
print(f"    Press ENTER when you've verified (or Ctrl+C to quit)")

try:
    while True:
        gamestate = console.step()
        if gamestate is None:
            continue

        # Check if user pressed Enter
        if advance.is_set():
            advance.clear()
            test_idx += 1
            if test_idx >= len(TESTS):
                print("\nAll tests done!")
                break
            char_name, costume_idx = TESTS[test_idx]
            costume_color = COSTUMES.get(char_name, ["?"])[costume_idx]
            character = melee.Character[char_name]
            costume_presses_remaining = costume_idx
            costume_done = costume_idx == 0
            costume_frame = 0
            coin_placed = False
            printed = False
            menu_helper = melee.MenuHelper()
            print(f"\n>>> TEST {test_idx+1}/{len(TESTS)}: {char_name} costume {costume_idx} = \"{costume_color}\"")
            print(f"    Press ENTER when you've verified (or Ctrl+C to quit)")

        if gamestate.menu_state in (melee.Menu.MAIN_MENU,):
            menu_helper.menu_helper_simple(
                gamestate=gamestate, controller=controller,
                character_selected=character,
                stage_selected=melee.Stage.FINAL_DESTINATION,
                cpu_level=0, costume=0, autostart=False,
            )
            continue

        if gamestate.menu_state == melee.Menu.CHARACTER_SELECT:
            p1 = gamestate.players.get(1)

            # Costume cycling (same logic as run_record_session)
            if (not costume_done and p1 and p1.character == character and p1.coin_down):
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
                            pass  # done
                    costume_frame += 1
                else:
                    controller.release_all()
                    costume_done = True
                continue

            # Select character (don't autostart)
            menu_helper.menu_helper_simple(
                gamestate=gamestate, controller=controller,
                character_selected=character,
                stage_selected=melee.Stage.FINAL_DESTINATION,
                cpu_level=0, costume=0, autostart=False,
            )

        elif gamestate.menu_state == melee.Menu.STAGE_SELECT:
            controller.release_all()

except KeyboardInterrupt:
    print("\nStopped")
finally:
    console.stop()
    print("Dolphin stopped.")
