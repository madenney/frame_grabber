# Melee Sprite Library

This directory contains frame-by-frame captures of Super Smash Bros. Melee character animations, extracted from actual gameplay via Slippi replays. The images are transparent PNGs suitable for use in other projects (web apps, sprite sheets, animations, overlays, etc.).

## Directory structure

```
output/captures/
├── manifest.json              # Index of all captured content
├── FOX/
│   ├── white/                 # Costume color
│   │   ├── right/             # Facing direction
│   │   │   ├── jab/
│   │   │   │   ├── 000.png    # Frame 0 (first frame of the move)
│   │   │   │   ├── 001.png
│   │   │   │   ├── ...
│   │   │   │   ├── jab.mp4        # h264 video of the move
│   │   │   │   ├── jab.gif        # Full-res GIF
│   │   │   │   └── jab_small.gif  # 320px wide preview GIF
│   │   │   ├── fsmash/
│   │   │   ├── nair/
│   │   │   └── ...
│   │   └── left/
│   └── green/
├── MARTH/
└── ...
```

## manifest.json

The manifest is the primary way to discover what's available. Structure:

```json
{
  "characters": {
    "FOX": {
      "costumes": {
        "white": {
          "right": {
            "jab": {
              "frame_count": 17,
              "path": "FOX/white/right/jab/"
            },
            "fsmash": {
              "frame_count": 39,
              "path": "FOX/white/right/fsmash/"
            }
          },
          "left": { ... }
        },
        "green": { ... }
      }
    }
  }
}
```

**Traversal:** `characters → {CHARACTER} → costumes → {COLOR} → {FACING} → {MOVE} → {frame_count, path}`

- `path` is relative to `output/captures/`. Join it with the base directory to get the absolute path.
- `frame_count` is the total number of PNG frames in that directory.
- Frames are zero-padded 3-digit filenames: `000.png`, `001.png`, ..., up to `{frame_count - 1}`.

## Image format

- **Format:** RGBA PNG with transparent background
- **Resolution:** Varies by capture quality. Most are ~3755x2112 (captured at high internal resolution, then cropped). The character is centered in frame.
- **Frame rate:** 60 FPS (native Melee frame rate). Each PNG is one game frame.

## Available moves

Each character can have these moves captured per facing direction:

| Move | Type | Notes |
|------|------|-------|
| `jab` | Grounded | Neutral A |
| `ftilt` | Grounded | Forward tilt |
| `utilt` | Grounded | Up tilt |
| `dtilt` | Grounded | Down tilt |
| `fsmash` | Grounded | Forward smash |
| `usmash` | Grounded | Up smash |
| `dsmash` | Grounded | Down smash |
| `nair` | Aerial | Neutral air |
| `fair` | Aerial | Forward air |
| `bair` | Aerial | Back air |
| `uair` | Aerial | Up air |
| `dair` | Aerial | Down air |
| `neutral_b` | Special | Neutral special |
| `side_b` | Special | Side special |
| `up_b` | Special | Up special |
| `down_b` | Special | Down special |
| `dash_attack` | Grounded | Dash attack |
| `taunt` | Grounded | Taunt |

Some moves also have a `_gfx` variant (e.g. `down_b_gfx`, `up_b_gfx`, `side_b_gfx`) which includes particle effects and attack visuals. The non-gfx version has a clean character model only.

## Costumes

Each character has multiple costume colors. The first listed is the default. Examples:

- **FOX:** white, blue, red, green
- **MARTH:** navy, white, black, green, red
- **FALCO:** tan, blue, red, green

Check the manifest for the full list of available costumes per character.

## Facings

Moves are captured facing both `right` and `left`. These are true mirrored captures from the game, not image flips — some moves have asymmetric animations.

## Using the manifest programmatically

```python
import json, os

BASE = "/path/to/frame_grabber/output/captures"

with open(os.path.join(BASE, "manifest.json")) as f:
    manifest = json.load(f)

# Get all Fox jab frames (green costume, facing right)
jab = manifest["characters"]["FOX"]["costumes"]["green"]["right"]["jab"]
frames = [os.path.join(BASE, jab["path"], f"{i:03d}.png") for i in range(jab["frame_count"])]

# List all characters
characters = list(manifest["characters"].keys())

# List all costumes for a character
costumes = list(manifest["characters"]["MARTH"]["costumes"].keys())

# List all moves captured for a character/costume/facing
moves = list(manifest["characters"]["FOX"]["costumes"]["white"]["right"].keys())

# Check if a specific move exists
has_fsmash = "fsmash" in manifest["characters"]["FOX"]["costumes"]["white"]["right"]
```

## What's captured (as of this writing)

16 characters with varying completeness. Some have all costumes and moves, others are in progress. Always check the manifest — it's the source of truth for what's available.
