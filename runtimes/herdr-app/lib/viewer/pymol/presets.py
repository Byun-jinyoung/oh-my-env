"""The only script headless PyMOL ever runs. Arguments come after `--`, so PyMOL treats them as data, never as files to run.

pymol -ckq presets.py -- <structure.pdb|cif|mmcif> <preset> <angle> <width> <height> <out.png>
"""
import sys

from pymol import cmd, util

src, preset, angle, width, height, out = sys.argv[1:7]


def fail(why):  # quiet mode drops prints, so the reason goes in a file beside the picture
    with open(out + ".err", "w") as f:
        f.write(why)
    cmd.quit(1)


fmt = {"pdb": "pdb", "cif": "cif", "mmcif": "cif"}.get(src.rsplit(".", 1)[-1].lower())
if not fmt:
    fail("not a structure file")
cmd.load(src, "m", format=fmt)  # an explicit format: the content is parsed as coordinates and nothing else
if cmd.count_atoms("m") == 0:
    fail("no atoms in this file")

cmd.hide("everything")
cmd.bg_color("white")
cmd.set("ray_opaque_background", 1)
cmd.orient("m")
if preset == "surface":
    cmd.show("surface", "polymer")
    util.cbc("m")
elif preset == "plddt":  # AlphaFold confidence colours from the B-factor column
    cmd.show("cartoon")
    for colour, sel in (("0xFF7D45", "b < 50"), ("0xFFDB13", "not b < 50 and b < 70"), ("0x65CBF3", "not b < 70 and b < 90"), ("0x0053D6", "not b < 90")):
        cmd.color(colour, sel)
elif preset == "pocket":
    if cmd.count_atoms("organic") == 0:
        fail("no ligand in this structure, so there is no pocket to show")
    cmd.show("cartoon")
    cmd.set("cartoon_transparency", 0.6)
    cmd.show("sticks", "organic or byres (polymer within 5 of organic)")
    util.cbag("m")
    util.cbac("organic")
    cmd.orient("organic")
    cmd.zoom("organic", 8)
else:  # cartoon, orbit90
    cmd.show("cartoon")
    cmd.show("sticks", "organic")
    util.cbc("m")
    if preset == "orbit90":
        cmd.turn("y", float(angle))
cmd.png(out, width=int(width), height=int(height), dpi=150, ray=1)
