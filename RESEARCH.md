# Research: Existing Melee Frame/Render Resources

## Existing Image Resources

### assets.melee.tv (Melee HD Asset Library)
- HD character renders with transparent backgrounds
- Blender .blend scene files via Melee-CSProject
- Stage renders, b-roll video, looping animations
- No attribution required
- https://assets.melee.tv/
- https://smashboards.com/threads/melee-hd-asset-library-high-quality-assets-for-super-smash-bros-melee-content-creators.506597/

### FightCore (fightcore.gg)
- Frame-by-frame hitbox visualizations for every character and every move
- GIF, WebM, and PNG formats with a frame scrubber
- Images at i.fightcore.gg with predictable URL patterns (e.g. https://i.fightcore.gg/beta/fox/dair.gif)
- These are in-game captures with hitbox overlays, not clean renders
- https://www.fightcore.gg/
- https://github.com/fightcore

### SmashWiki
- ~1,091 animated GIFs for SSBM, varying resolution (320x230 to 700x576)
- Game-capture GIFs, not clean renders
- https://www.ssbwiki.com/Category:Animated_images_(SSBM)

### meleeframedata.com
- Frame-by-frame seeker, click a GIF and scrub through individual frames
- GIFs sourced from Stratocaster's SmashBoards work, some missing
- https://meleeframedata.com/

## Tools & Building Blocks

### FightCore move-recorder
- C# tool that semi-automatically records character move animations and produces GIFs
- Closest existing "automated screenshot" tool
- https://github.com/fightcore/move-recorder

### HSDLib / HSDRaw
- C# library for reading/writing Melee's .dat files
- Can export character models (.dae, .smd) and has built-in render capability
- How people extract 3D models from game files for Blender
- https://github.com/Ploaj/HSDLib

### Melee-CSProject
- Blender scenes, models, textures, alt costume poses
- The underlying project behind assets.melee.tv renders
- https://github.com/AeonSSB/Melee-CSProject

### External-Melee-Camera (Blender addon)
- Controls Melee's camera via Dolphin in real time from Blender
- Can load states, toggle play/pause, generate image sequences
- https://github.com/sadkellz/External-Melee-Camera

### libmelee
- Python API for programmatically controlling Dolphin/Melee via Slippi
- Can advance frames, read game state, press controller inputs
- Does not capture screenshots itself, but could be combined with Dolphin frame dumping
- https://github.com/altf4/libmelee

### Green Screen Gecko Codes
- Dolphin Gecko codes that replace stage backgrounds with solid colors for chroma keying
- https://pastebin.com/PWmzCagb

### DRGN's Hitbox System
- App + PNG images for hitbox/frame data display
- Has a "Frame Creation" folder with a framework for auto-capturing screenshots
- Uses AutoHotkey/Python for capture automation
- https://github.com/DRGN-DRC/Durgans-Hitbox-System

## Data-Only Resources (No Images)

### meleeFrameDataExtractor
- Extracts frame data from .dat files to JSON (frame counts, hitbox positions, damage)
- https://github.com/pfirsich/meleeFrameDataExtractor

### meleeDat2Json
- Dumps character .dat files to JSON
- https://github.com/pfirsich/meleeDat2Json

### py-slippi
- Python parser for Slippi .slp replay files
- https://github.com/hohav/py-slippi

## The Gap

Nobody has built a pipeline that renders every character doing every move at every frame as clean, high-quality, transparent PNGs with controllable camera angles. The models and animations exist in the game files; the rendering automation does not.

## Possible Architecture Paths

### Blender-native pipeline
HSDLib to extract models/animations → Melee-CSProject Blender scenes as rendering base → Blender Python scripting to automate rendering → meleeFrameDataExtractor JSON to map animation names to moves and frame counts.

### Dolphin-based pipeline
libmelee for game control → green screen Gecko codes → Dolphin frame dumping → post-processing. Lower quality than Blender but more "authentic" game look.

### Hybrid
Dolphin for game state + External-Melee-Camera Blender addon for camera control + frame capture.
