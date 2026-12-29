import sys
import os
import gc
import time
import faulthandler
from pathlib import Path
from contextlib import contextmanager
import glyphsLib

from scripts import config
from scripts.config import (
    SOURCE_PATH, OUTPUT_PATH, OUTPUT_PATH_STATIC, OUTPUT_PATH_FLEX,
    BUILD_DIR, RELEASE_DIR, BUILD_ITALIC,
)
from scripts.lib.metrics import export_metrics
from scripts.lib.validate import validate_font_setup
from scripts.lib.prepare import (patch_smart_components, prepare_for_fontmake, inject_ytas_ascend_braces,
                                  propagate_anchors_for_fontmake, flatten_smart_components)
from scripts.lib.compile_variable import (compile_variable, compile_flex,
                                          run_fontmake_masters, compile_flex_hoi,
                                          prepare_ufos_for_fontc)
from scripts.lib.piecewise_phlex import inject_hoi, add_follower_swaps
from scripts.lib.utils import axis_index
from scripts.lib.instance_statics import run_instancer_statics
from scripts.lib.release import compress_build_outputs, build_release_folders
from scripts.lib import charalts, docsheets


# ── Build step progress ───────────────────────────────────────────────────────
_STEP = {"n": 0, "total": 0}

@contextmanager
def step(label):
    """Print a numbered, timed step header around a build phase."""
    _STEP["n"] += 1
    print(f"\n▶ [{_STEP['n']}/{_STEP['total']}] {label}")
    t0 = time.time()
    yield
    print(f"   ⏱  {time.time() - t0:.1f}s")


class _Ctx:
    """Carries state (the in-memory font, compiled paths, run options) between stages."""
    def __init__(self, build_italic=BUILD_ITALIC, verbose=False, flex=True, docs=True,
                 flex_hoi=True, flex_geom=False):
        self.font = None
        self.var_ttf = None
        self.flex_var_ttf = None
        self.build_italic = build_italic
        self.verbose = verbose
        self.flex = flex
        self.flex_hoi = flex_hoi
        self.flex_hoi_var_ttf = None
        self.flex_hoi_ds = None
        self.flex_geom = flex_geom
        self.docs = docs
        self.docs_proc = None
        self.docs_log = None


def stage_metrics(ctx):
    export_metrics(SOURCE_PATH)


def stage_load(ctx):
    ctx.font = glyphsLib.load(SOURCE_PATH)
    ctx.font.filepath = SOURCE_PATH


def stage_validate(ctx):
    validate_font_setup(ctx.font)


def stage_prepare(ctx):
    patch_smart_components(ctx.font)
    prepare_for_fontmake(ctx.font, verbose=ctx.verbose)
    inject_ytas_ascend_braces(ctx.font, verbose=ctx.verbose)
    propagate_anchors_for_fontmake(ctx.font)


def stage_save_ready_sources(ctx):
    font = ctx.font
    flatten_smart_components(font)
    print(f"💾 Saving to {OUTPUT_PATH}...")
    font.save(OUTPUT_PATH)
    os.makedirs(BUILD_DIR, exist_ok=True)
    fea_path = os.path.join(BUILD_DIR, "compiled_features_debug.fea")
    with open(fea_path, "w") as f:
        for prefix in getattr(font, "featurePrefixes", []):
            if not prefix.disabled:
                f.write(f"# PREFIX: {prefix.name}\n{prefix.code}\n\n")
        for feat in getattr(font, "features", []):
            if not feat.disabled:
                f.write(f"# FEATURE: {feat.name}\n{feat.code}\n\n")
    print(f"   📄 Feature code dumped to {fea_path}")

    for p in getattr(font, "featurePrefixes", []):
        if p.name == config.VARIATIONS_PREFIX_NAME:
            p.disabled = True
    font.save(OUTPUT_PATH_STATIC)
    for p in getattr(font, "featurePrefixes", []):
        if p.name == config.VARIATIONS_PREFIX_NAME:
            p.disabled = False
    # Nothing after this stage reads the in-memory font (the compiles work from the saved
    # sources), and glyphsLib objects hold parent back-references, so only the cyclic GC
    # frees them. Drop it before fontmake and the Flex stage's own load stack on top.
    ctx.font = font = None
    gc.collect()


def stage_compile_variable(ctx):
    compile_variable(OUTPUT_PATH, BUILD_DIR)
    ctx.var_ttf = sorted(Path(f"{BUILD_DIR}/variable").glob("*.ttf"))[0]


def stage_docs(ctx):
    """Regenerate documentation/character-alternatives.md + its ~900 SVG cells from the freshly
    compiled VF — in a SEPARATE python process that we do not wait on. The font
    build owns the terminal; the docs just have to be finished by the time anyone
    reads them. Skipped by --no-docs, which leaves the committed doc untouched."""
    if not (ctx.docs and config.BUILD_CHARALTS):
        print("   (skipped \u2014 --no-docs)")
        return
    ctx.docs_proc, ctx.docs_log = charalts.spawn(ctx.var_ttf)
    print(f"   \U0001f9ec character alternatives regenerating in pid {ctx.docs_proc.pid} "
          f"\u2192 {config.CHARALTS_MD}")
    print(f"   \U0001f4c4 log: {ctx.docs_log}")


def stage_compile_flex(ctx):
    """Cal Sans Phlex = the piecewise HOI morphing build (morphs on GEOM braces). Re-prep a fresh font (so the
    base build's ctx.font stays untouched), inject the HOI braces + strip morphed conditionset
    swaps, save the disposable _FLEX source, and compile → the morphing variable TTF. build_flex
    (defaults/avar2/hide-YTAS/rename) runs later in packaging on this VF."""
    if not ctx.flex:
        print("   (skipped — --no-flex)")
        return
    font = glyphsLib.load(SOURCE_PATH)
    font.filepath = SOURCE_PATH
    patch_smart_components(font)
    prepare_for_fontmake(font, verbose=ctx.verbose)
    inject_ytas_ascend_braces(font, verbose=ctx.verbose)
    add_follower_swaps(font)                     # λ swaps with y (Flex only)
    geom_i = axis_index(font.axes, "GEOM")
    inject_hoi(font, geom_i, verbose=ctx.verbose)
    # the HOI rename (handle_I) + sub-strip can orphan class refs → filter classes to live glyphs
    existing = {g.name for g in font.glyphs}
    for cls in list(getattr(font, "classes", [])):
        cls.code = " ".join(n for n in cls.code.split() if n in existing)
    propagate_anchors_for_fontmake(font)
    flatten_smart_components(font)
    print(f"💾 Saving HOI source to {OUTPUT_PATH_FLEX}...")
    font.save(OUTPUT_PATH_FLEX)
    del font
    gc.collect()                      # as in save_ready_sources: free it before fontmake
    ctx.flex_var_ttf = compile_flex(OUTPUT_PATH_FLEX, BUILD_DIR)


# Disposable true-HOI source: the prepared font with the stock swaps intact and no braces.
OUTPUT_PATH_FLEXHOI = "sources/CalSans_FLEXHOI.glyphspackage"


def stage_compile_flex_hoi(ctx):
    """Cal Sans Flex, true HOI (on by default; --no-flex-hoi or --no-flex leave it out of the run).
    The morph rides hidden helper axes as sparse sources instead of GEOM braces
    (scripts/lib/hoi_flex.py). The prepared font is saved
    untouched (stock swaps kept), then the piecewise injector runs on the same in-memory font only to
    read back the designed path. fontmake writes the master UFOs, the helper axes and sources go into
    that designspace, and fontmake compiles it. stage_package build_flex'es the compiled TTF
    (flexhoi_variable/) into fonts/calsans-var-flex; a build_flex'd copy also lands in flexhoi/."""
    from fontTools.designspaceLib import DesignSpaceDocument
    import ufoLib2
    from scripts.lib import hoi_flex
    from scripts.lib.build_flex import build_flex
    font = glyphsLib.load(SOURCE_PATH)
    font.filepath = SOURCE_PATH
    patch_smart_components(font)
    prepare_for_fontmake(font, verbose=ctx.verbose)
    inject_ytas_ascend_braces(font, verbose=ctx.verbose)
    add_follower_swaps(font)                     # λ swaps with y (Flex only)
    hoi_flex.a11y_drop_swaps(font)               # IJ morphs through I (Flex only)
    hoi_flex.digit_add_swaps(font)              # six family: Flex-only rclt swaps (no stock swap)
    propagate_anchors_for_fontmake(font)
    print(f"💾 Saving true-HOI source to {OUTPUT_PATH_FLEXHOI}...")
    font.save(OUTPUT_PATH_FLEXHOI)
    prefix = next(p.code for p in font.featurePrefixes if p.name == config.VARIATIONS_PREFIX_NAME)
    snap = hoi_flex.digit_snapshot(font)
    snap_a11y = hoi_flex.a11y_snapshot(font)
    paths, followers, locations = hoi_flex.designed_paths(font)   # mutates the font: throwaway now
    digits = hoi_flex.digit_read_back(font, snap)
    legs = hoi_flex.a11y_read_back(font, snap_a11y, prefix, taken=set(followers) | set(digits[1]))
    del font
    gc.collect()

    ds_path = run_fontmake_masters(OUTPUT_PATH_FLEXHOI, f"{BUILD_DIR}/flexhoi_ufo")
    ds = DesignSpaceDocument.fromfile(ds_path)
    fonts = {path: ufoLib2.Font.open(path) for path in {s.path for s in ds.sources}}
    hoi_flex.add_true_hoi(ds, fonts, paths, followers, locations, prefix)
    hoi_flex.add_digit_hoi(ds, fonts, *digits)
    hoi_flex.add_a11y_hoi(ds, fonts, *legs)
    prepare_ufos_for_fontc(ds, fonts)
    for ufo in fonts.values():
        ufo.save()
    ds.write(ds_path)
    del fonts
    gc.collect()
    ctx.flex_hoi_ds = ds_path
    ctx.flex_hoi_var_ttf = compile_flex_hoi(ds_path, BUILD_DIR)
    os.makedirs(f"{BUILD_DIR}/flexhoi", exist_ok=True)
    build_flex(ctx.flex_hoi_var_ttf, f"{BUILD_DIR}/flexhoi")


def stage_compile_flex_geom(ctx):
    """Cal Sans Flex Geom (off by default; --flex-geom): Flex's morphs as GEOM-only sparse sources,
    no helper axes and no HOI avar2 (scripts/lib/hoi_geom.py). Reads the true-HOI designspace
    compile_flex_hoi just wrote, so it runs after it in the same build; writes flexgeom_ufo/,
    flexgeom_variable/ and the build_flex'd CalSansFlexGeomVF in flexgeom/. Nothing is packaged."""
    from scripts.lib import hoi_geom
    from scripts.lib.build_flex import build_flex
    assert ctx.flex_hoi_ds, "--flex-geom needs compile_flex_hoi in the same run"
    ds_path, _ = hoi_geom.geom_only(ctx.flex_hoi_ds, f"{BUILD_DIR}/flexgeom_ufo")
    gc.collect()
    ttf = compile_flex_hoi(ds_path, BUILD_DIR, name="flexgeom", label="GEOM-only (Flex Geom)")
    os.makedirs(f"{BUILD_DIR}/flexgeom", exist_ok=True)
    build_flex(ttf, f"{BUILD_DIR}/flexgeom", family=config.FLEXGEOM_FAMILY_NAME)


def stage_instance_statics(ctx):
    run_instancer_statics(str(ctx.var_ttf), BUILD_DIR, build_italic=ctx.build_italic)


def stage_compress(ctx):
    compress_build_outputs(BUILD_DIR)


def stage_package(ctx):
    build_release_folders(BUILD_DIR, RELEASE_DIR, build_italic=ctx.build_italic,
                          flex_var_ttf=ctx.flex_hoi_var_ttf,      # Cal Sans Flex (true HOI)
                          phlex_var_ttf=ctx.flex_var_ttf)         # Cal Sans Phlex (piecewise)
    # The fonts/README.md specimen sheets draw from the statics just packaged, so they
    # can only start now. Background, like the character alternatives; --no-docs skips both.
    if ctx.docs:
        proc, log = docsheets.spawn()
        print(f"   \U0001f5bc  README sheets redrawing in pid {proc.pid} \u2192 {docsheets.OUT}/")
        print(f"   \U0001f4c4 log: {log}")


# Ordered (name, function, step-header) — the subset a runner can select from.
STAGES = [
    ("metrics",          stage_metrics,          "Extracting metrics"),
    ("load",             stage_load,             "Loading source (glyphsLib)"),
    ("validate",         stage_validate,         "Validating font setup"),
    ("prepare",          stage_prepare,          "Pre-processing for fontmake"),
    ("save_ready_sources", stage_save_ready_sources, "Saving variable/static-ready sources"),
    ("compile_variable", stage_compile_variable, "Compiling variable font (fontc)"),
    ("docs",             stage_docs,             "Documenting character alternatives (background)"),
    ("compile_flex",     stage_compile_flex,     "Compiling Phlex (piecewise HOI) variable font"),
    ("compile_flex_hoi", stage_compile_flex_hoi, "Compiling Flex (true HOI) variable font"),
    ("compile_flex_geom", stage_compile_flex_geom, "Compiling Flex Geom (GEOM-only HOI) variable font"),
    ("instance_statics", stage_instance_statics, "Instancing static styles"),
    ("compress",         stage_compress,         "Compressing to WOFF2"),
    ("package",          stage_package,          "Packaging release folders"),
]

# A run that stops here produces just the variable font — no statics/packaging.
VARIABLE_ONLY_STAGES = ("metrics", "load", "validate", "prepare", "save_ready_sources",
                        "compile_variable", "docs")


def run(only=None, build_italic=None, verbose=False, flex=True, docs=True,
        extra_steps=0, flex_hoi=True, flex_geom=False):
    """Run the named subset of STAGES in order (default: all of them).

    build_italic, if given, overrides config.BUILD_ITALIC for this run.
    verbose enables full glyph/instance name listings in the prepare stage.
    flex=False skips both morphing builds (Cal Sans Phlex and Cal Sans Flex).
    flex_hoi=False skips only the true-HOI one (Cal Sans Flex); it is then not in the run at all.
    flex_geom=True adds Cal Sans Flex Geom (needs flex and flex_hoi); off, it is not in the run.
    docs=False skips regenerating the character-alternative doc.
    extra_steps counts phases main() runs AFTER this function — --bump is one — so
    the step headers read [n/12] throughout instead of counting past the end.
    """
    stages = [s for s in STAGES if (only is None or s[0] in only)
              and ((flex and flex_hoi) or s[0] != "compile_flex_hoi")
              and ((flex and flex_hoi and flex_geom) or s[0] != "compile_flex_geom")]

    print("🚀 Starting build")
    print(f"   Source: {SOURCE_PATH}")

    if not os.path.exists(SOURCE_PATH):
        print(f"❌ File not found: {SOURCE_PATH}")
        sys.exit(1)

    _STEP["n"] = 0
    _STEP["total"] = len(stages) + extra_steps
    ctx = _Ctx(build_italic=BUILD_ITALIC if build_italic is None else build_italic,
               verbose=verbose, flex=flex, docs=docs, flex_hoi=flex_hoi, flex_geom=flex_geom)
    for _, fn, label in stages:
        with step(label):
            fn(ctx)

    # The fonts are done and reported. Only now is it worth mentioning the docs,
    # and only if they somehow outlived the whole rest of the build.
    if ctx.docs_proc and ctx.docs_proc.poll() is None:
        print(f"\n   \U0001f9ec character-alternative doc still writing (pid "
              f"{ctx.docs_proc.pid}) \u2014 see {ctx.docs_log}")


def _parse_args(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Cal Sans build pipeline")
    parser.add_argument(
        "--varonly", "--variable-only", dest="variable_only", action="store_true",
        help="Compile only the variable font and stop, skipping instancing, compression, "
             "and packaging. The variable build still runs its post-compile passes "
             "(GEOM merge, YTAS accent-rise, axis-default shift, STAT + instance names).",
    )
    parser.add_argument(
        "--roman", action="store_true",
        help="Build roman styles only (192), skipping the italic statics. "
             "Italics are built by default (384 styles).",
    )
    parser.add_argument(
        "--verbose", action="store_true",
        help="Show full glyph/instance name lists in the pre-processing stage "
             "(default: just the counts and first few names)",
    )
    parser.add_argument(
        "--no-flex", dest="flex", action="store_false",
        help="Skip both morphing builds, Cal Sans Phlex (piecewise HOI) and Cal Sans Flex "
             "(true HOI). Both are built by default.",
    )
    parser.add_argument(
        "--no-flex-hoi", dest="flex_hoi", action="store_false",
        help="Skip only Cal Sans Flex (true HOI); Cal Sans Phlex is still built.",
    )
    parser.add_argument(
        "--flex-geom", dest="flex_geom", action="store_true",
        help="Also build Cal Sans Flex Geom, a test duplicate of Flex whose morphs are GEOM-only "
             "sources (no helper axes, no HOI avar2), into scripts/temp/flexgeom/. Off by default; "
             "needs the Flex build (not with --no-flex, --no-flex-hoi or --varonly).",
    )
    parser.add_argument(
        "--bump", dest="bump_primitives", nargs="?", const=config.PRIMITIVES_PATH,
        metavar="PATH",
        help="Mark Davis' own shortcut when he builds locally, and no use to anyone "
             "else: publish this build into WORDMARK's shared primitives instead of "
             "hand-copying it. Copies the four variable house faces (CalSansVF and "
             "CalSansFlexVF, .ttf and .woff2) "
             "into a wm-primitives checkout and pushes, which fires notify.yml and "
             "redeploys font-proofer, ReCal and opsz-proofer — though today only "
             "opsz-proofer actually renders from there, so the other two redeploy with "
             "their own bundled copy unchanged (calbuild#55). Needs that checkout, which "
             f"ships with none of this — defaults to {config.PRIMITIVES_PATH}, override with "
             "a PATH. Refuses if FeatureVariations did not survive the build, or if the "
             "checkout is dirty or off main.",
    )
    parser.add_argument(
        "--no-docs", dest="docs", action="store_false",
        help="Do NOT regenerate documentation/character-alternatives.md, its SVG cells, or the static fonts/README.md sheets. "
             "The doc is rebuilt on every build by default, in its own process.",
    )
    args = parser.parse_args(argv)
    if args.flex_geom and not (args.flex and args.flex_hoi and not args.variable_only):
        parser.error("--flex-geom needs the Flex build: drop --no-flex / --no-flex-hoi / --varonly")
    return args


def main(argv=None):
    faulthandler.enable()             # a Python stack on SIGSEGV/SIGABRT in a C extension
    args = _parse_args(argv)
    only = VARIABLE_ONLY_STAGES if args.variable_only else None
    # Italics are the default (config.BUILD_ITALIC=True); --roman opts out.
    build_italic = False if args.roman else None
    run(only=only, build_italic=build_italic, verbose=args.verbose, flex=args.flex,
        docs=args.docs, extra_steps=1 if args.bump_primitives else 0, flex_hoi=args.flex_hoi,
        flex_geom=args.flex_geom)

    if args.bump_primitives:
        from scripts.lib.bump_primitives import bump_primitives
        # --varonly stops before the statics, so CalSans-Bold.woff2 on disk is from an
        # earlier run. The gate catches a DAMAGED file, not a stale one, so say it here.
        if args.variable_only:
            print("\n   ! --varonly: CalSans-Bold.woff2 is from an earlier build and will "
                  "be published as-is")
        with step("Hidden track: publishing to WORDMARK"):
            bump_primitives(args.bump_primitives)

if __name__ == "__main__":
    main()
