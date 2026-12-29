"""Instance the static styles from the compiled variable font: skeravar (Rust) pins each style's
axis coordinates (from manifest.py), and fontTools bakes in the matching GEOM FeatureVariations,
which skeravar leaves in the tables. See VISION.md §7."""
import os
import shutil
import subprocess
from multiprocessing import Pool

from tqdm import tqdm
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import AxisLimits
from fontTools.varLib.instancer.featureVars import instantiateFeatureVariations

from scripts import config
from scripts.lib.manifest import all_styles, style_name_records
from scripts.lib.postprocess import fold_tracking_into_advances, prune_unused_names, set_unique_id


def _apply_static_names(font, style_name):
    """Give a static its own name records (instancer pins with updateFontNames=False,
    so every style would otherwise keep the variable font's single 'Cal Sans Regular'
    default). Sets 1/2/4/6/16/17 + the Italic fsSelection/macStyle bits per style."""
    r = style_name_records(style_name)
    name = font["name"]
    for nid, val in r["records"].items():
        name.setName(val, nid, 3, 1, 0x0409)  # Windows, English (US)
        name.setName(val, nid, 1, 0, 0)        # Mac, Roman
    set_unique_id(font)
    if "OS/2" in font:
        os2 = font["OS/2"]
        fs = os2.fsSelection & ~(0x0001 | 0x0020 | 0x0040)   # clear ITALIC, BOLD, REGULAR
        if r["italic"]:
            fs |= 0x0001
        if r["bold"]:
            fs |= 0x0020
        # REGULAR is the "neither" flag: it may only be set when the font is in the plain
        # RIBBI slot. Setting it alongside BOLD or ITALIC is what fontbakery reports as
        # bad-REGULAR, and it made every Bold announce itself as the Regular.
        if not (r["italic"] or r["bold"]):
            fs |= 0x0040
        os2.fsSelection = fs
    if "head" in font:
        mac = font["head"].macStyle & ~(0x0001 | 0x0002)     # bit 0 bold, bit 1 italic
        if r["bold"]:
            mac |= 0x0001
        if r["italic"]:
            mac |= 0x0002
        font["head"].macStyle = mac
    if "post" in font:
        font["post"].italicAngle = config.ITALIC_ANGLE if r["italic"] else 0.0

# `cargo install skeravar` puts the binary in ~/.cargo/bin, which may not be on PATH.
SKERAVAR = shutil.which("skeravar") or os.path.expanduser("~/.cargo/bin/skeravar")

# Each worker process opens the variable font once, for its axes; skeravar reads the file itself.
_VAR_TTF = None
_VAR_FONT = None


def _init_worker(var_ttf):
    global _VAR_TTF, _VAR_FONT
    _VAR_TTF = var_ttf
    _VAR_FONT = TTFont(var_ttf)


def _pin_axes(axes, out_path):
    """The static at `axes`, as fontTools' instancer made it. skeravar pins the axes: outlines,
    widths, metrics, kerning and anchors. Two things are finished here: the feature variations
    it leaves in are resolved at the pinned location, and each left side bearing becomes the
    glyph's xMin, where skeravar is one unit off on some composites."""
    subprocess.run([SKERAVAR, "-p", _VAR_TTF, "-o", out_path, "--keep-everything", "--retain-gids",
                    "--glyph-names", "--notdef-outline", "--name-legacy", "--no-prune-unicode-ranges",
                    "--set-overlaps-flag",
                    "--variations", ",".join(f"{tag}={value}" for tag, value in axes.items())],
                   check=True)
    font = TTFont(out_path)
    font["fvar"] = _VAR_FONT["fvar"]          # only for the axis order the conditions refer to
    instantiateFeatureVariations(font, AxisLimits(**axes).normalize(_VAR_FONT))
    del font["fvar"]
    glyf, hmtx = font["glyf"], font["hmtx"]
    for name in font.getGlyphOrder():
        glyph = glyf[name]
        if glyph.numberOfContours:
            glyph.recalcBounds(glyf)
            hmtx[name] = (hmtx[name][0], glyph.xMin)
    return font


def _widen_advances(font, delta):
    """Add `delta` to every spacing glyph's advance width, leaving LSB untouched so
    outlines and anchors don't move (no accent/component drift). Zero-advance combining
    marks are skipped. hhea's derived metrics (advanceWidthMax etc.) are recomputed."""
    hmtx = font["hmtx"]
    for name in font.getGlyphOrder():
        adv, lsb = hmtx[name]
        if adv > 0:
            hmtx[name] = (adv + delta, lsb)
    font["hhea"].recalc(font)


def _instance_one(task):
    axes, out_path, widen, style_name = task
    font = _pin_axes(axes, out_path)
    fold_tracking_into_advances(font)   # baked opsz band: kern → advance widths
    _apply_static_names(font, style_name)
    prune_unused_names(font)   # fvar is gone; its instance name strings are orphans
    font["name"].removeNames(nameID=25)   # the variations PS-name prefix means nothing without fvar
    if widen:
        _widen_advances(font, config.MICRO_TRACKING_ADVANCE)
    font.save(out_path)


def run_instancer_statics(var_ttf: str, build_dir: str, build_italic: bool = False):
    """Generate static instances by pinning the variable font at each style's coordinates.
    instancer bakes the GEOM FeatureVariations per instance, so each family (A11y/UI/Text/Geo)
    gets the correct substituted glyphs — which a plain fontmake static build (VARIATIONS
    disabled) cannot do. Source of truth for coordinates + filenames: scripts/lib/manifest.py.

    Instances are independent, so they're farmed out across processes."""
    static_dir = os.path.join(build_dir, "static")
    os.makedirs(static_dir, exist_ok=True)
    styles = all_styles(build_italic)

    tasks = [(dict(s["axes"]), os.path.join(static_dir, s["filename"]), s["opsz"] == "micro", s["style_name"])
             for s in styles]
    workers = os.cpu_count() or 4

    print(f"🔨 Instancing {len(styles)} static styles from {os.path.basename(var_ttf)} "
          f"across {workers} workers...")
    with Pool(processes=workers, initializer=_init_worker, initargs=(var_ttf,)) as pool:
        for _ in tqdm(pool.imap_unordered(_instance_one, tasks), total=len(tasks),
                      desc="   ↳ Instancing", leave=False):
            pass
    print(f"   ✅ {len(styles)} static instances written to {static_dir}/")
