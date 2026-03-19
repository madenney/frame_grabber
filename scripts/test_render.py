"""
Minimal test: open Fox's .blend file from Melee-CSProject and render one frame
with a transparent background.

Usage:
    blender --background --python scripts/test_render.py
"""

import bpy
import os

BLEND_FILE = os.path.join(
    os.path.dirname(__file__), "..",
    "vendor", "Melee-CSProject",
    "Scenes, Models, and Textures", "Fox", "Melee pose", "Fox Standard",
    "Fox_Standard.blend"
)
OUTPUT_PATH = os.path.join(os.path.dirname(__file__), "..", "output", "test_fox.png")

# Open the blend file
bpy.ops.wm.open_mainfile(filepath=BLEND_FILE)

# Set up transparent background
bpy.context.scene.render.film_transparent = True

# Set render engine to EEVEE for speed
bpy.context.scene.render.engine = 'BLENDER_EEVEE'

# Set resolution
bpy.context.scene.render.resolution_x = 1920
bpy.context.scene.render.resolution_y = 1080
bpy.context.scene.render.resolution_percentage = 100

# Set output format to PNG with RGBA
bpy.context.scene.render.image_settings.file_format = 'PNG'
bpy.context.scene.render.image_settings.color_mode = 'RGBA'

# Set output path
os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
bpy.context.scene.render.filepath = OUTPUT_PATH

# Render
bpy.ops.render.render(write_still=True)

print(f"Rendered to {OUTPUT_PATH}")
