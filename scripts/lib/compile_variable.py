"""Run fontc to compile the variable fonts (main build, Phlex and Flex), then hand the result to
the post-compile fix-ups in postprocess.py (GEOM band merge, default shift, STAT/instance names).
fontmake still writes the master UFOs that the true-HOI Flex designspace is built from."""
import os
import re
import sys
import shutil
import signal
import subprocess
from pathlib import Path

from fontTools.designspaceLib import DesignSpaceDocument
from glyphsLib.filters.eraseOpenCorners import EraseOpenCornersFilter

from scripts import config

# Always invoke the fontc installed beside the interpreter running this pipeline (the venv),
# NOT a bare "fontc" off PATH, so the compiler version is the one requirements.txt pins.
FONTC = [str(Path(sys.executable).parent / "fontc")]
# Likewise the venv's fontmake — a stale system install (older glyphsLib) keys
# brace-layer sources by raw name, silently dropping empty-named intermediate
# (SHRP etc.) layers. See the positional-figures SHRP regression.
FONTMAKE = [sys.executable, "-m", "fontmake"]

from scripts.lib.postprocess import (merge_gsub_feature_variations, shift_axis_defaults,
                                      build_stat_and_instance_names, stamp_distribution_sha,
                                      ensure_gasp, ensure_smart_dropout)


def _clamp_conditionsets(text):
    """Clamp conditionset bounds to the axis ranges. The source writes open ends as 0 / 32767;
    feaLib clamps those itself, fontc's FEA compiler rejects a bound outside the axis."""
    def clamp(m):
        lo, hi = config.FEA_AXIS_RANGES[m.group(1)]
        return "{} {:g} {:g};".format(m.group(1), *(min(max(float(v), lo), hi) for v in m.groups()[1:]))
    axes = "|".join(config.FEA_AXIS_RANGES)
    return re.sub(r"conditionset\s+\w+\s*\{.*?\}",
                  lambda cs: re.sub(rf"\b({axes})\s+(-?[\d.]+)\s+(-?[\d.]+)\s*;", clamp, cs.group(0)),
                  text, flags=re.DOTALL)


def _fontc_glyphs_source(glyphs_path, work_dir):
    """The copy of a saved source that fontc compiles: glyphsLib saves a single .glyphs file
    whatever the name says, and fontc goes by the extension; conditionsets clamped."""
    os.makedirs(work_dir, exist_ok=True)
    out = f"{work_dir}/{Path(glyphs_path).stem}.glyphs"
    with open(glyphs_path) as src, open(out, "w") as dst:
        dst.write(_clamp_conditionsets(src.read()))
    return out


def _run_fontc(source, out_ttf, work_dir, log_path):
    """Run fontc with its output streamed to `log_path` rather than held in this process.
    --emit-debug leaves the compiled feature file in {work_dir}/debug/features.fea."""
    args = [*FONTC, source, "-o", out_ttf, "-b", work_dir,
            "--flatten-components=true", "--emit-debug"]
    with open(log_path, "w") as log:
        code = subprocess.run(args, stdout=log, stderr=subprocess.STDOUT).returncode
    if code != 0:
        with open(log_path) as log:
            print(log.read())
        why = f"killed by {signal.Signals(-code).name}" if code < 0 else f"exit status {code}"
        print(f"   ❌ fontc {why} — full log: {log_path}")
        raise subprocess.CalledProcessError(code, args)


def _run_fontmake(args, log_path):
    """Run fontmake with its output streamed to `log_path` rather than held in this process:
    a full run's log is large, and a file survives when the child is killed mid-compile."""
    with open(log_path, "w") as log:
        code = subprocess.run([*FONTMAKE, *args], stdout=log, stderr=subprocess.STDOUT).returncode
    if code != 0:
        with open(log_path) as log:
            print(log.read())
        why = f"killed by {signal.Signals(-code).name}" if code < 0 else f"exit status {code}"
        print(f"   ❌ fontmake {why} — full log: {log_path}")
        raise subprocess.CalledProcessError(code, [*FONTMAKE, *args])


def _keep_premerge(ttf, build_dir, prefix=""):
    """Keep fontc's raw output (before the GSUB merge) so the merge can be tested on it."""
    os.makedirs(f"{build_dir}/premerge", exist_ok=True)
    shutil.copy(ttf, f"{build_dir}/premerge/{prefix}{Path(ttf).name}")


def compile_variable(ready_path: str, build_dir: str):
    # Start clean so stale outputs from a prior run (e.g. an old output name)
    # don't get re-globbed and duplicated through post-processing/packaging.
    shutil.rmtree(f"{build_dir}/variable", ignore_errors=True)
    os.makedirs(f"{build_dir}/variable", exist_ok=True)

    print("🔨 Building variable font...")
    work = f"{build_dir}/fontc/variable"
    _run_fontc(_fontc_glyphs_source(ready_path, work), f"{build_dir}/variable/CalSansVF.ttf",
               work, f"{build_dir}/variable.fontc.log")
    print("   ✅ Variable font built")

    for ttf in Path(f"{build_dir}/variable").glob("*.ttf"):
        _keep_premerge(ttf, build_dir)
        merge_gsub_feature_variations(str(ttf))
        shift_axis_defaults(str(ttf))
        build_stat_and_instance_names(str(ttf))
        stamp_distribution_sha(str(ttf))   # statics/subsets inherit this nameID 5
        ensure_gasp(str(ttf))              # ditto — every downstream cut inherits gasp
        ensure_smart_dropout(str(ttf))     # ditto — the `prep` smart-dropout program


def compile_flex(flex_path: str, build_dir: str) -> str:
    """Compile the HOI brace-injected source → the morphing variable TTF and merge the overlapping
    GEOM conditionsets. Shipping defaults / avar2 / STAT are applied afterward by build_flex, so
    this stops after the GSUB merge. Returns the compiled TTF path."""
    out_dir = f"{build_dir}/flex_variable"
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)

    print("🪄 Compiling HOI (Flex) variable font...")
    work = f"{build_dir}/fontc/flex_variable"
    ttf = f"{out_dir}/CalSansVF.ttf"
    _run_fontc(_fontc_glyphs_source(flex_path, work), ttf, work,
               f"{build_dir}/flex_variable.fontc.log")

    _keep_premerge(ttf, build_dir, "flex-")
    merge_gsub_feature_variations(ttf)
    ensure_gasp(ttf)
    ensure_smart_dropout(ttf)
    print(f"   ✅ HOI (Flex) variable font built → {ttf}")
    return ttf


def run_fontmake_masters(glyphs_path: str, master_dir: str) -> str:
    """fontmake's own Glyphs → UFO step (the build_masters every `-g` compile runs), stopped
    there so sources can be added to the designspace before compiling. Returns its path."""
    shutil.rmtree(master_dir, ignore_errors=True)
    ds_path = f"{master_dir}/{Path(glyphs_path).stem}.designspace"
    print("🧱 Writing master UFOs...")
    _run_fontmake(["-g", glyphs_path, "-o", "ufo", "--master-dir", master_dir,
                   "--designspace-path", ds_path], f"{master_dir}.fontmake.log")
    return ds_path


def prepare_ufos_for_fontc(ds, ufos):
    """Ready the true-HOI designspace's open UFOs ({path: font}) for fontc, in memory.
    fontc runs the open-corner cleanup the UFOs ask for on every glyph, but it must skip each
    glyph with a helper source: the helpers' outlines cross themselves on purpose, and cleaning
    some of a glyph's sources leaves them incompatible ('six' has interpolation-incompatible
    paths). So the cleanup runs here and the request comes off the UFOs. The conditionset bounds
    are clamped as for the Glyphs sources."""
    helped = set()
    for src in ds.sources:
        if src.layerName and "truehoi" in src.layerName:
            helped |= set(ufos[src.path].layers[src.layerName].keys())
    erase = EraseOpenCornersFilter(pre=True, exclude=sorted(helped))
    for src in ds.sources:
        ufo = ufos[src.path]
        erase(ufo, ufo.layers[src.layerName] if src.layerName else ufo.layers.defaultLayer)
    for ufo in ufos.values():
        ufo.lib.pop("com.github.googlei18n.ufo2ft.filters", None)
        ufo.features.text = _clamp_conditionsets(ufo.features.text)


def compile_flex_hoi(ds_path: str, build_dir: str, name: str = "flexhoi",
                     label: str = "true-HOI (Flex)") -> str:
    """Compile the true-HOI designspace (stock sources + helper axes + helper sources) and run
    the same post-compile passes as the piecewise Flex. Returns the compiled TTF path. `name`/`label`
    keep another designspace's output apart (flexgeom: the GEOM-only one, hoi_geom)."""
    out_dir = f"{build_dir}/{name}_variable"
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)

    print(f"🪄 Compiling {label} variable font...")
    ds = DesignSpaceDocument.fromfile(ds_path)      # fontc wants a full location on every source
    default = {a.name: a.map_forward(a.default) for a in ds.axes}
    for src in ds.sources:
        src.location = {**default, **src.location}
    ds.write(ds_path)

    ttf = f"{out_dir}/CalSansVF.ttf"
    _run_fontc(ds_path, ttf, f"{build_dir}/fontc/{name}_variable",
               f"{build_dir}/{name}_variable.fontc.log")
    _keep_premerge(ttf, build_dir, f"{name}-")
    merge_gsub_feature_variations(ttf)
    ensure_gasp(ttf)
    ensure_smart_dropout(ttf)
    print(f"   ✅ {label} variable font built → {ttf}")
    return ttf
