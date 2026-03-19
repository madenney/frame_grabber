# Frame Grabber — Plan

## Goal
Generate a high-quality transparent-background PNG of every frame of every character (all costumes) doing every move in Super Smash Bros. Melee.

## Scale
- 26 characters × ~5 costumes × ~40-50 moves × ~10-30 frames per move
- Estimated ~500K–2M images total

## Pipeline

### 1. Extract
Use HSDLib to pull character models and animations from Melee's .dat files.

### 2. Map
Use meleeFrameDataExtractor to get move names → action state IDs → frame counts so we know what to render and how many frames each move has.

### 3. Render
Blender Python script that for each (character, costume, move, frame):
- Loads the character model
- Applies the costume texture
- Sets the animation to the correct frame
- Renders with transparent background
- Saves the output PNG

### 4. Organize
Output directory structure:
```
output/{character}/{costume}/{move}/frame_{N}.png
```

## Open Questions
- Do HSDLib's exported models + animations import cleanly into Blender? Or should we lean on Melee-CSProject which already has Blender-ready scenes?
- Camera positioning — one fixed angle to start, or something smarter?
- Render resolution and quality settings
- How to handle characters with transformations (Zelda/Sheik, Ice Climbers Nana/Popo)

## First Steps
1. Get a Melee ISO and try extracting character .dat files with HSDLib
2. Try importing an exported model into Blender — see what works
3. Check out Melee-CSProject's existing Blender scenes as a potential shortcut
4. Build a proof-of-concept: render one character doing one move, all frames, transparent background
