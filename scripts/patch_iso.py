#!/usr/bin/env python3
"""
patch_iso.py — Bake gecko codes directly into a Melee DOL, then rebuild the ISO.

This bypasses the Dolphin gecko code handler entirely by patching the game
executable (Start.dol / main.dol) at the exact offsets that correspond to the
gecko 04-type RAM write addresses.

04-type gecko codes have the format:  04AAAAAA DDDDDDDD
  - This writes the 32-bit value DDDDDDDD to RAM address 0x80AAAAAA
  - We convert that RAM address to a DOL file offset using the section table
    in the DOL header, then overwrite the bytes in-place.

Usage:
    python3 patch_iso.py                    # uses defaults
    python3 patch_iso.py --iso INPUT.iso --output OUTPUT.iso
    python3 patch_iso.py --dol-only DOL     # patch a standalone DOL file
    python3 patch_iso.py --list             # show codes without patching
"""

import argparse
import shutil
import struct
import sys
import os
from pathlib import Path

# ---------------------------------------------------------------------------
# Gecko codes to bake in (04-type only: 32-bit RAM writes)
# ---------------------------------------------------------------------------
GECKO_CODES = [
    # (name, gecko_line_1, gecko_line_2)
    # gecko_line_1 = 0x04AAAAAA -> write to RAM 0x80AAAAAA
    # gecko_line_2 = 0xDDDDDDDD -> the 32-bit value
    ("Enable Develop Mode",          0x041A4D80, 0x60000000),
    ("No Character Shadows",         0x040872F8, 0x38600000),
    ("Disable Screen Shake",         0x04030E44, 0x4E800020),
    ("Invisible Stage pt1",          0x04028D64, 0x60000010),
    ("Invisible Stage pt2",          0x0405A2E8, 0x60000000),
    ("No GFX/Textures",              0x0405FDDC, 0x4E800020),
]

# ---------------------------------------------------------------------------
# DOL format helpers
# ---------------------------------------------------------------------------

class DolFile:
    """Minimal parser for the GameCube/Wii DOL executable format."""

    # Header layout: 7 text sections + 11 data sections = 18 sections
    NUM_TEXT = 7
    NUM_DATA = 11
    NUM_SECTIONS = NUM_TEXT + NUM_DATA

    def __init__(self, path: str):
        self.path = path
        with open(path, "rb") as f:
            self.data = bytearray(f.read())
        self._parse_header()

    def _parse_header(self):
        """Parse the 0x100-byte DOL header into section descriptors."""
        self.sections = []  # list of (file_offset, ram_address, size, name)

        for i in range(self.NUM_TEXT):
            file_off  = struct.unpack_from(">I", self.data, i * 4)[0]
            load_addr = struct.unpack_from(">I", self.data, 0x48 + i * 4)[0]
            size      = struct.unpack_from(">I", self.data, 0x90 + i * 4)[0]
            if size > 0:
                self.sections.append((file_off, load_addr, size, f"Text{i}"))

        for i in range(self.NUM_DATA):
            file_off  = struct.unpack_from(">I", self.data, 0x1C + i * 4)[0]
            load_addr = struct.unpack_from(">I", self.data, 0x48 + self.NUM_TEXT * 4 + i * 4)[0]
            size      = struct.unpack_from(">I", self.data, 0x90 + self.NUM_TEXT * 4 + i * 4)[0]
            if size > 0:
                self.sections.append((file_off, load_addr, size, f"Data{i}"))

        self.bss_addr = struct.unpack_from(">I", self.data, 0xD8)[0]
        self.bss_size = struct.unpack_from(">I", self.data, 0xDC)[0]
        self.entry    = struct.unpack_from(">I", self.data, 0xE0)[0]

    def ram_to_dol_offset(self, ram_addr: int):
        """Convert a RAM address to a DOL file offset, or None if not mapped."""
        for file_off, load_addr, size, name in self.sections:
            if load_addr <= ram_addr < load_addr + size:
                return file_off + (ram_addr - load_addr), name
        return None, None

    def read32(self, dol_offset: int) -> int:
        return struct.unpack_from(">I", self.data, dol_offset)[0]

    def write32(self, dol_offset: int, value: int):
        struct.pack_into(">I", self.data, dol_offset, value)

    def save(self, path: str = None):
        path = path or self.path
        with open(path, "wb") as f:
            f.write(self.data)


def gecko04_to_ram(code_word: int) -> int:
    """Extract the RAM address from a 04-type gecko code word.

    04AAAAAA -> RAM 0x80AAAAAA  (the top byte 04 means 32-bit write,
    and the address is the lower 25 bits OR'd with 0x80000000).
    """
    return 0x80000000 | (code_word & 0x01FFFFFF)


# ---------------------------------------------------------------------------
# ISO extraction / rebuild via pyisotools
# ---------------------------------------------------------------------------

def extract_iso(iso_path: str, extract_dir: str):
    """Extract a GameCube ISO to a root folder."""
    from pyisotools.iso import GamecubeISO
    iso = GamecubeISO.from_iso(Path(iso_path))
    iso.extract(Path(extract_dir))
    print(f"  Extracted to: {extract_dir}")


def rebuild_iso(root_dir: str, output_path: str):
    """Rebuild a GameCube ISO from an extracted root folder."""
    from pyisotools.iso import GamecubeISO
    iso = GamecubeISO.from_root(Path(root_dir))
    iso.build(Path(output_path))
    print(f"  Built ISO: {output_path}")


# ---------------------------------------------------------------------------
# Main patching logic
# ---------------------------------------------------------------------------

def apply_patches(dol: DolFile, codes=None, dry_run=False) -> int:
    """Apply gecko 04-type codes to a DOL. Returns number of patches applied."""
    if codes is None:
        codes = GECKO_CODES

    applied = 0
    for name, code_word, value in codes:
        ram_addr = gecko04_to_ram(code_word)
        dol_offset, section = dol.ram_to_dol_offset(ram_addr)

        if dol_offset is None:
            print(f"  WARNING: {name} — RAM 0x{ram_addr:08X} not found in any DOL section, skipping")
            continue

        current = dol.read32(dol_offset)
        status = "ALREADY PATCHED" if current == value else "PATCH"

        print(f"  {status}: {name}")
        print(f"    {code_word:08X} {value:08X}")
        print(f"    RAM 0x{ram_addr:08X} -> DOL 0x{dol_offset:08X} ({section})")
        print(f"    old=0x{current:08X}  new=0x{value:08X}")

        if not dry_run and current != value:
            dol.write32(dol_offset, value)
            applied += 1
        elif current == value:
            pass  # already patched
        else:
            applied += 1  # would patch in dry run

    return applied


def patch_dol_only(dol_path: str, output_path: str = None, dry_run=False):
    """Patch a standalone DOL file."""
    print(f"\nLoading DOL: {dol_path}")
    dol = DolFile(dol_path)
    print(f"  Entry point: 0x{dol.entry:08X}")
    print(f"  Sections: {len(dol.sections)}")
    print()

    applied = apply_patches(dol, dry_run=dry_run)

    if not dry_run and applied > 0:
        save_path = output_path or dol_path
        dol.save(save_path)
        print(f"\nSaved patched DOL to: {save_path}")
        print(f"  {applied} patches applied")
    elif applied == 0:
        print(f"\nNo patches needed (all codes already applied or not applicable)")
    else:
        print(f"\nDry run: {applied} patches would be applied")


def patch_iso(iso_path: str, output_path: str, tmp_dir: str = None, dry_run=False):
    """Full pipeline: extract ISO -> patch DOL -> rebuild ISO."""
    import tempfile

    if tmp_dir:
        work_dir = tmp_dir
        os.makedirs(work_dir, exist_ok=True)
        cleanup = False
    else:
        work_dir = tempfile.mkdtemp(prefix="melee_patch_")
        cleanup = True

    try:
        root_dir = os.path.join(work_dir, "root")

        # Step 1: Extract
        print(f"[1/3] Extracting ISO...")
        extract_iso(iso_path, root_dir)

        # Step 2: Patch DOL
        dol_path = os.path.join(root_dir, "sys", "main.dol")
        if not os.path.exists(dol_path):
            # Some extractions use Start.dol
            dol_path = os.path.join(root_dir, "sys", "Start.dol")
        if not os.path.exists(dol_path):
            print("ERROR: Could not find main.dol or Start.dol in extracted ISO")
            sys.exit(1)

        print(f"\n[2/3] Patching DOL: {dol_path}")
        dol = DolFile(dol_path)
        print(f"  Entry point: 0x{dol.entry:08X}")
        applied = apply_patches(dol, dry_run=dry_run)

        if not dry_run and applied > 0:
            dol.save()
            print(f"\n  {applied} patches applied to DOL")
        elif applied == 0:
            print(f"\n  All codes already applied!")

        # Step 3: Rebuild
        if not dry_run:
            print(f"\n[3/3] Rebuilding ISO...")
            rebuild_iso(root_dir, output_path)
            print(f"\nDone! Patched ISO: {output_path}")
        else:
            print(f"\nDry run complete. Would write to: {output_path}")

    finally:
        if cleanup and os.path.exists(work_dir):
            print(f"\nCleaning up temp dir: {work_dir}")
            shutil.rmtree(work_dir, ignore_errors=True)


def patch_existing_root(root_dir: str, output_iso: str = None, dry_run=False):
    """Patch a DOL in an already-extracted ISO root directory."""
    dol_path = os.path.join(root_dir, "sys", "main.dol")
    if not os.path.exists(dol_path):
        dol_path = os.path.join(root_dir, "sys", "Start.dol")
    if not os.path.exists(dol_path):
        print(f"ERROR: No DOL found in {root_dir}/sys/")
        sys.exit(1)

    print(f"Patching DOL in existing root: {dol_path}")
    dol = DolFile(dol_path)
    print(f"  Entry point: 0x{dol.entry:08X}")
    applied = apply_patches(dol, dry_run=dry_run)

    if not dry_run and applied > 0:
        dol.save()
        print(f"\n  {applied} patches applied to DOL")

    if output_iso and not dry_run:
        print(f"\nRebuilding ISO from {root_dir}...")
        rebuild_iso(root_dir, output_iso)
        print(f"Done! Patched ISO: {output_iso}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Bake gecko codes into a Melee DOL/ISO by patching the executable directly."
    )
    parser.add_argument("--iso", type=str,
        help="Input ISO to patch (will extract, patch DOL, rebuild)")
    parser.add_argument("--output", "-o", type=str,
        help="Output ISO path (default: input with '_patched' suffix)")
    parser.add_argument("--root", type=str,
        help="Path to an already-extracted ISO root dir (skip extraction)")
    parser.add_argument("--dol-only", type=str, dest="dol_only",
        help="Patch a standalone DOL file (no ISO extract/rebuild)")
    parser.add_argument("--dol-output", type=str, dest="dol_output",
        help="Output path for patched DOL (with --dol-only; default: overwrite)")
    parser.add_argument("--tmp-dir", type=str, dest="tmp_dir",
        help="Temp directory for extraction (default: system temp)")
    parser.add_argument("--list", "-l", action="store_true",
        help="List codes and their DOL mappings without patching")
    parser.add_argument("--dry-run", "-n", action="store_true", dest="dry_run",
        help="Show what would be patched without writing anything")

    args = parser.parse_args()

    # Default paths
    default_iso = os.path.expanduser("~/Files/melee/melee(vanilla).iso")
    default_root = "/home/matt/Projects/frame_grabber/iso_extract/root"
    default_output_dir = os.path.expanduser("~/Files/melee")

    if args.list:
        # Just show the code table
        print("Gecko codes to bake into DOL:\n")
        # Try to load a DOL for offset display
        dol_path = None
        if args.dol_only:
            dol_path = args.dol_only
        elif args.root:
            for name in ("main.dol", "Start.dol"):
                p = os.path.join(args.root, "sys", name)
                if os.path.exists(p):
                    dol_path = p
                    break
        elif os.path.exists(os.path.join(default_root, "sys", "main.dol")):
            dol_path = os.path.join(default_root, "sys", "main.dol")

        if dol_path:
            dol = DolFile(dol_path)
            apply_patches(dol, dry_run=True)
        else:
            for name, code, value in GECKO_CODES:
                ram = gecko04_to_ram(code)
                print(f"  {name}: {code:08X} {value:08X}  (RAM 0x{ram:08X})")
        return

    if args.dol_only:
        patch_dol_only(args.dol_only, args.dol_output, dry_run=args.dry_run)
        return

    if args.root:
        output = args.output
        if not output:
            output = os.path.join(default_output_dir, "melee(patched).iso")
        patch_existing_root(args.root, output, dry_run=args.dry_run)
        return

    # Full ISO pipeline
    iso_path = args.iso or default_iso
    if not os.path.exists(iso_path):
        print(f"ERROR: ISO not found: {iso_path}")
        sys.exit(1)

    output = args.output
    if not output:
        base, ext = os.path.splitext(iso_path)
        output = f"{base}_patched{ext}"

    patch_iso(iso_path, output, tmp_dir=args.tmp_dir, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
