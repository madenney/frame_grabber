# Melee Camera Gecko Codes & Memory Addresses Research

Research compiled 2026-03-18 for NTSC v1.02 (GALE01).

---

## 1. Camera Memory Structure (NTSC v1.02)

### Primary Camera Struct: `0x80452C68`

This is the base address of the main in-game camera struct (924 bytes / 0x39C).
From Achilles1515's 20XX scratchpad and the doldecomp/melee decompilation project.

| Address | Offset | Type | Description |
|---------|--------|------|-------------|
| `80452C68` | +0x00 | — | Camera struct base |
| `80452C6C` | +0x04 | u32 | **Camera mode** (0-8, see mode table below) |
| `80452C70` | +0x08 | u8[3] | Background color (RGB) |
| `80452C9C` | +0x34 | float | Camera depth (zoom distance) |
| `80452CE0` | +0x78 | float | Depth max (comparison value) |

### Camera Position (Actual Camera Eye)

From DRGN's correction on Smashboards:

| Address | Description |
|---------|-------------|
| `80453040` | X coordinate camera is tracking (target) |
| `80453044` | Y coordinate camera is tracking (target) |
| `80453048` | Z coordinate camera is tracking (target) |
| `8045304C` | X coordinate of camera eye (actual position) |
| `80453050` | Y coordinate of camera eye (actual position) |
| `80453054` | Z coordinate of camera eye (actual position) |

### Pause Camera Addresses

| Address | Description |
|---------|-------------|
| `80452F2C` | Player camera is focused on (8-bit) |
| `80452F2D` | Player who paused the game (8-bit) |
| `80452F7C` | X pause camera translation |
| `80452F80` | Y pause camera translation |
| `80452F84` | Z pause camera translation |

### Debug Camera State: `0x80453004`

From doldecomp: `CameraDebugMode cm_80453004`

Contains follow mode and free camera parameters:
- `follow_fov`, `follow_eye_pos`, `follow_int_pos` — follow mode parameters
- `free_fov`, `free_eye_pos`, `free_int_pos` — free camera parameters
- Player slot selection for follow mode

### Stage Camera Parameters (per-stage, loaded from stage data)

From Achilles1515's scratchpad, base at `0x8049E6C8`:

| Offset | Type | Description |
|--------|------|-------------|
| +0x04 | u32 | Camera type |
| +0x0C | float | View distance |
| +0x10 | float | Distance to background |
| +0x14 | float | Pan angle |
| +0x18 | float | Tilt angle |
| +0x34 | float | Character zoom depth |
| +0x40 | float | Depth (repeated) |
| +0x44 | float | Field of View (FOV) |
| +0x5C | float | Fixed camera X-axis offset |
| +0x60 | float | Fixed camera Y-axis offset |
| +0x64 | float | Fixed camera depth max |
| +0x68 | float | Fixed camera zoom/depth setting |
| +0x6C | float | Fixed camera tilt about X-axis |
| +0x70 | float | Fixed camera focus point X-axis |
| +0x84 | float | X translation |
| +0x88 | float | Y translation |

### UI Camera FOV

| Address | Description |
|---------|-------------|
| `804DE328` | UI Camera FOV (float) — changes HUD/menu camera angle |

### Player Position Addresses (for camera tracking reference)

| Address | Description |
|---------|-------------|
| `80453080` (+0x10) | Player 1 position data |
| `80453F10` (+0x10) | Player 2 position data |
| `80454DA0` (+0x10) | Player 3 position data |
| `80455C30` (+0x10) | Player 4 position data |

---

## 2. Camera Mode Values (`0x80452C6C`)

The game has 9 camera modes (values 0-8). From doldecomp decompilation:

| Value | Mode | Description |
|-------|------|-------------|
| 0 | CAMERA_STANDARD | Default auto-zoom gameplay camera (follows both players) |
| 1 | CAMERA_FIXED | Fixed position camera (used on some stages) |
| 2 | CAMERA_FREE | Free movement camera |
| 3 | CAMERA_PAUSE | Pause menu camera |
| 4 | CAMERA_TRAINING_MENU | Training mode menu camera |
| 5 | CAMERA_CLEAR | Stage clear camera |
| 6 | CAMERA_BOSS_INTRO | Boss introduction camera |
| 7 | CAMERA_DEBUG_FOLLOW | Developer debug follow mode (follows a player) |
| 8 | CAMERA_DEBUG_FREE | Developer debug free camera (manual control, no auto-update) |

**Key insight:** Only mode 8 (DEBUG_FREE) allows direct RAM writes to camera position without the game overwriting them each frame. In all other modes, the camera system recalculates position automatically.

**Mode 7 (DEBUG_FOLLOW)** follows a specific player — this is likely what you want for "lock on player 1" behavior.

---

## 3. Existing Gecko Codes

### Unrestricted Camera [Ralf] (v1.02)

Removes normal camera movement limits during pause:

```
$Unrestricted Camera [Ralf]
043BCD78 3F7FFFFF
043BCD7C 3B000000
02452F22 00000100
04452F28 44960000
```

Other versions:
- v1.00: `043BAEB8` / `043BAEBC` / `02450F62` / `04450F68`
- v1.01: `043BC098` / `043BC09C` / `02452242` / `04452248`

### Unrestricted Pause Camera [strikebowler585] (v1.02)

Allows free camera movement during pause with expanded limits:

```
$Unrestricted Pause Camera [strikebowler585]
04452F54 42000000
04452F58 42000000
04452F5C 42000000
04452F60 40200000
04452F64 47000000
```

### Fixed Camera Zoom [InternetExplorer] (v1.02)

D-pad left/right to zoom in/out in Fixed Camera Mode (useful for stages like Dreamland):

```
$Fixed Camera Zoom [InternetExplorer]
C236A4A8 00000007
C03F0034 2C0E0001
41820024 3C004080
90010030 3C004040
90010034 C0010030
EC210032 C0010034
EC210024 39C00000
281E0000 00000000
```

### Move Camera with DPad Down + CStick (v1.02)

From melee.tv "Stage Footage Capture Kit" (note: "not for Slippi"):

```
$Optional: Move Camera with DPad Down + CStick
c22274f0 00000007
3c80804c 60841fac
1c7e0044 7c632214
80630000 5463077b
40820014 3d808022
618c75f4 7d8903a6
4e800420 c002c35c
60000000 00000000
c2227b70 00000006
3c80804c 60841fac
7c842a14 80840000
5484077b 40820014
3d808022 618c7b98
7d8903a6 4e800420
c002c35c 00000000
```

---

## 4. DIY Approaches for Camera Lock on Player 1

Based on the memory map above, here are approaches to try:

### Approach A: Force Camera Mode 8 (Debug Free) + Write Position Each Frame

Write camera mode to debug free, then write camera XYZ to follow P1:

```
# Force debug free camera mode
04452C6C 00000008

# Then each frame via libmelee/Dolphin memory writes:
# Read P1 position from 80453080+0x10
# Write to camera eye position at 8045304C/80453050/80453054
# Write to camera target at 80453040/80453044/80453048
```

This requires per-frame memory writes from the script (libmelee can do this via Dolphin's memory interface). The camera won't auto-update in mode 8, so you control it completely.

### Approach B: Force Camera Mode 7 (Debug Follow)

```
# Force debug follow camera mode — follows a player automatically
04452C6C 00000007
```

This should use the `cm_80453004` debug camera state which has player slot selection. You may also need to write the player index to the debug state struct.

### Approach C: Modify Camera Depth/Zoom via Static Write

To zoom in closer, reduce the camera depth value:

```
# Set camera depth to a smaller value (closer zoom)
# Default varies by stage; try reducing it
# Address 80452C9C holds current depth
04452C9C 42480000   # Example: 50.0 as float (experiment with values)
```

**Problem:** In modes 0-7, the game recalculates depth each frame, so a static write gets overwritten. You would need either:
- A C2 injection code that runs each frame to force the value
- Mode 8 where the game doesn't recalculate

### Approach D: Modify Stage Camera Parameters

Write to the stage camera parameter struct at `0x8049E6C8` to change how the standard camera behaves:

```
# Reduce character zoom depth (offset +0x34 from 8049E6C8 = 8049E6FC)
048049E6FC 41A00000   # Set zoom depth to 20.0 (closer)

# Change FOV (offset +0x44 from 8049E6C8 = 8049E70C)
048049E70C 41F00000   # Set FOV to 30.0 degrees (narrower = more zoom)
```

**Note:** These stage params are loaded at stage init. You may need to write them after the stage loads, not as static gecko codes.

### Approach E: C2 Injection — Force Camera to Track P1 Only

A custom injection code that runs each frame and overwrites the camera's tracked coordinates with P1's position, effectively making the standard camera ignore P2 and zoom in on P1. This would be a new ASM code to write.

Conceptual approach:
```asm
# Hook into camera update function
# Read P1 position from player entity struct
# Write P1 position as both bounds min and max in CameraBounds
# This tricks the camera into thinking both players are at P1's location
# Camera zooms in to frame just P1
```

---

## 5. External Tools for Camera Control

### CameraDX (by sadkellz)
- https://github.com/sadkellz/CameraDX
- In-game production camera package for Melee
- Provides real-time camera controls via an in-game menu
- Uses gecko code + USD file for HUD
- Controls only work from port 4
- Credits: walz (ASM), Slippi Team, Punkline (HSD Hide Module)
- **Limitation:** Designed for live production, may not work with automated pipeline

### External-Melee-Camera (by sadkellz)
- https://github.com/sadkellz/External-Melee-Camera
- Blender add-on that controls Melee's camera via Dolphin memory writes
- Uses pymem to write to Dolphin process memory
- Camera base: `0x453040` (relative to GALE01 base)
- Camera mode: `0x452C6F` (note: byte offset, not word-aligned — this is the low byte of the mode word at `0x452C6C`)
- Supports: camera position control, load states, play/pause, image sequence generation
- **This is the closest existing tool to what you need** — it writes camera position to Dolphin memory from an external script

### MeleeCameraUE5 (by walz0)
- https://github.com/walz0/MeleeCameraUE5
- UE5 reimplementation of Melee's camera system (reference only, not for actual Melee)

---

## 6. Training Mode Camera

Training Mode uses camera mode 4 (CAMERA_TRAINING_MENU) when the training menu is open, and mode 0 (CAMERA_STANDARD) during gameplay. The zoom-in effect in training mode when you approach the camera is the same standard camera behavior — it just appears more zoomed because there's only one real player to track (CPU stands still or is set to specific behavior).

The "close zoom on one character" effect is achievable by making the camera think only one player exists in the bounds calculation. This is exactly what happens when players are close together — the camera zooms in.

---

## 7. DEVELOP Mode Camera Controls (Debug ISO)

If using a debug ISO or enabling DEVELOP mode via gecko code:

- **C-Stick:** Rotate camera
- **Left + C-Stick:** Zoom in/out
- **Right + C-Stick:** Pan around
- **Pressing Start:** Pauses without overlay
- **Z while paused:** Frame advance

The camera toggles between normal (mode 0) and debug free (mode 8) when you input C-Stick in DEVELOP mode.

Enable DEVELOP mode via gecko code:
```
# Set DbLevel to DEVELOP (may need to write at boot)
# This enables debug controls including camera
```

---

## 8. Recommended Strategy for Frame Grabber Pipeline

For the frame grabber project (automated close-up captures of a specific player), the best approaches in order of feasibility:

1. **Use External-Melee-Camera approach:** From the libmelee script, use Dolphin's memory write interface to:
   - Set camera mode to 8 (debug free): write `0x00000008` to `0x80452C6C`
   - Each frame, read P1's position and write desired camera eye position to `0x8045304C`/`0x80453050`/`0x80453054`
   - Set camera interest (look-at) to P1 position at `0x80453040`/`0x80453044`/`0x80453048`
   - This gives complete programmatic camera control

2. **Write a C2 injection gecko code** that forces camera bounds to P1's position each frame, making the standard camera auto-zoom to frame just P1.

3. **Use CameraDX** if manual control per-capture is acceptable (not ideal for automation).

---

## Sources

- [Achilles1515 20XX Scratchpad](https://github.com/Achilles1515/20XX-Melee-Hack-Pack/blob/master/Scratchpad%20-%20Achilles.txt)
- [Smashboards Camera Memory Thread](https://smashboards.com/threads/does-anyone-know-much-about-the-memory-addresses-related-to-the-camera.423187/)
- [Smashboards Melee Gecko Codes Thread](https://smashboards.com/threads/melee-gecko-codes-guide-and-discussion.327311/)
- [doldecomp/melee (Melee Decompilation)](https://github.com/doldecomp/melee)
- [doldecomp CameraBounds Struct](https://doldecomp.github.io/melee/structCameraBounds.html)
- [gc-forever WIIRD Codes](https://www.gc-forever.com/forums/viewtopic.php?t=2413)
- [melee.tv Gecko Codes](https://melee.tv/codes)
- [CameraDX](https://github.com/sadkellz/CameraDX)
- [External-Melee-Camera](https://github.com/sadkellz/External-Melee-Camera)
- [MeleeCameraUE5](https://github.com/walz0/MeleeCameraUE5)
- [GameHacking.org Melee v1.02](https://gamehacking.org/game/54687)
- [SmashWiki DEVELOP Mode](https://www.ssbwiki.com/Debug_menu_(SSBM)/DEVELOP_mode)
- [TCRF Master Debug Menu](https://tcrf.net/Super_Smash_Bros._Melee/Developer_Functions/Master_Debug_Menu)
