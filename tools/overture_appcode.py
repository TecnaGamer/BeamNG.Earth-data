#!/usr/bin/env python3
"""The overture workflow's steps that run BeamNG.Earth's own code (.github/workflows/overture.yml). This script runs
ONLY in jobs WITHOUT secrets and with a read-only token (validate, products, gate): it imports the app tree given by
--tree (a checkout of BeamNG.Earth at a pinned commit) and asks the app's own functions. The jobs that can write to
this repo run tools/overture_ci.py (standard library only) instead.

    overture_appcode.py schema --tree CODE --release R
        overturepick.check_stac (the check every player's app makes before it takes cdn.json's release): Overture's
        STAC lists R and its catalogue states a schema this build reads. Exit 0 when taken, 1 otherwise.
    overture_appcode.py counts --tree CODE --cache C --plans OUT --out counts.json
        per corpus place (tools/portcheck/build.py's OUT/plans/<place>/index.json), the features per layer the app's
        MapData gives for the place's cells and their eight neighbours (the cell's own features only), with every
        error. The release is the process's (BNGE_OVERTURE_RELEASE, as the corpus build had it).
    overture_appcode.py gate-info --tree CODE --release R --cache C
        what the flip gate needs from the app (printed as key=value lines for $GITHUB_OUTPUT): schema_ok (check_stac
        again), vkey (decisions.vkey of the map data's versions in a decision builder's environment with
        BNGE_OVERTURE_RELEASE=R: tools/build_decisions.py's player_env, the switch's DEM release, a block worker set up
        as its _worker sets one up), dec_format (decisions.FORMAT), bnwt_format and bnwt_names (bnwt.FORMAT, the
        archives' index names, as bnwt.yml computes them), cip_format (server/cip.py's FORMAT, read as text).
    overture_appcode.py tile-info --tree CODE
        bnwt_format, bnwt_names and cip_format only (the daily bnwt / cip key check needs no release).
"""
import argparse
import json
import os
import re
import sys
import time

RELEASE_RE = re.compile(r"20[2-9]\d-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\.\d{1,2}")
LAYERS = ("roads", "connectors", "buildings", "building_parts", "places", "water", "land_use", "infrastructure")
# BeamNG.Earth's natural features (its natural.py, BNE_NATURAL_*: Overture base/land and base/bathymetry; CIP sections
# m:land / m:bathymetry): counted too where the pinned app tree has them (an older tree does not: counted as before)
NATURAL_LAYERS = ("land", "bathymetry")


def _layers():
    import mapdata
    return LAYERS + tuple(ly for ly in NATURAL_LAYERS if ly in getattr(mapdata, "ALL_LAYERS", ()))
# blockworker.init's parameters as tools/build_decisions.py's _worker passes them (gate-info): a tree whose init takes
# others stops the gate (the vkey would not be the builder's) until this script follows it
INIT_PARAMS = ("cache_dir", "offline", "roads", "grading", "road_widths", "surface", "warm_q", "log_level", "airports",
               "sea", "nice", "roads_in_ground", "gas_stations", "regional_poles")


def _tree(tree):
    tree = os.path.abspath(tree)
    for sub in ("tools", "server"):         # (server first on the path: the app's own modules win)
        sys.path.insert(0, os.path.join(tree, sub))
    import npyguard         # (as earthd and the builders: numpy's AVX-512 kernels held back before numpy is imported)
    npyguard.apply()
    return tree


def _release(r):
    if not RELEASE_RE.fullmatch(r or ""):
        raise SystemExit(f"not a release id: {r!r}")
    return r


def check_schema(release, tries=3):
    """(ok, why) of the app's overturepick.check_stac; no answer after tries: (False, why)."""
    import netfetch
    import overturepick
    fetcher = netfetch.Fetcher()
    why = ""
    for i in range(tries):
        try:
            return overturepick.check_stac(release, lambda url: fetcher.get(url, kind="demand").body)
        except overturepick.Unreachable as e:
            why = f"no answer: {e}"
            time.sleep(10 * (i + 1))
    return False, why


def cmd_schema(a):
    _tree(a.tree)
    ok, why = check_schema(_release(a.release))
    print(f"{a.release}: {'taken' if ok else 'not taken'} ({why})")
    return 0 if ok else 1


def cmd_counts(a):
    _tree(a.tree)
    import numpy as np
    import mapcells
    import mapdata
    md = mapdata.MapData(os.path.abspath(a.cache))
    res = {"release": md.release, "places": {}}
    root = os.path.join(a.plans, "plans")
    for place in sorted(os.listdir(root)):
        try:
            with open(os.path.join(root, place, "index.json"), encoding="utf-8") as f:
                idx = json.load(f)
        except (OSError, ValueError) as e:
            res["places"][place] = {"cells": [], "layers": {}, "errors": [f"index.json: {type(e).__name__}: {e}"]}
            continue
        cells = set()
        for c in idx.get("cells", ()):
            z, x, y = (int(v) for v in str(c).split("/"))
            cells |= {(z, x + dx, y + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
        layers = _layers()
        r = {"cells": [f"{z}/{x}/{y}" for z, x, y in sorted(cells)], "layers": {k: 0 for k in layers}, "errors": []}
        t0 = time.time()
        for z, x, y in sorted(cells):
            try:
                cd = md.cell(mapcells.CellKey(z, x, y), layers=layers, kind="demand")
            except Exception as e:      # (reported: the check fails on any)
                r["errors"].append(f"{z}/{x}/{y}: {type(e).__name__}: {e}")
                continue
            for name in layers:
                f = cd.layers.get(name)
                if f is None or not len(f):
                    continue
                own = np.asarray(f.own, bool) if getattr(f, "own", None) is not None else np.ones(len(f), bool)
                r["layers"][name] += int(own.sum())
        r["seconds"] = round(time.time() - t0, 1)
        res["places"][place] = r
        print(place, r["seconds"], r["layers"], len(r["errors"]), "errors", flush=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1, sort_keys=True)
    return 0


def _dem_release_step(cache):
    """The DEM packs' release the switch file names, as a decision builder's bootstrap step (a) gets it: in a process of
    its own (tools/build_decisions.py cmd_probe; the builder's config then carries it as dem_release): this process has
    imported no module that reads BNGE_DEM_CDN at import."""
    import subprocess
    code = ("import json, sys; sys.path[:0] = json.loads(sys.argv[2]); import cdn, netfetch; "
            "print(json.dumps({'dem_release': cdn.dem_release(netfetch.Fetcher(), sys.argv[1]) or 'off'}))")
    got = subprocess.run([sys.executable, "-I", "-c", code, cache, json.dumps([p for p in sys.path if p])],
                         capture_output=True, text=True, timeout=300)
    if got.returncode:
        raise SystemExit("the DEM release step failed: " + got.stderr.strip()[-300:])
    return json.loads(got.stdout.strip().splitlines()[-1])["dem_release"]


def vkey_info(release, cache):
    """(vkey hex, decisions.FORMAT, the map data's versions) a decision builder of this tree has for release."""
    os.environ["BNGE_OVERTURE_RELEASE"] = release
    os.makedirs(cache, exist_ok=True)
    if "BNGE_DEM_CDN" not in os.environ:    # (before any server module is imported: mtrelease freezes it at its import)
        os.environ["BNGE_DEM_CDN"] = _dem_release_step(cache)
    import build_decisions
    build_decisions.player_env()            # (the build switches as every player's server has them)
    import overturepick
    got = overturepick.choose_for_process(cache)
    if got != release:
        raise SystemExit(f"the tree picks {got}, not {release}")
    import inspect
    import logging
    import blockworker as bw
    params = tuple(inspect.signature(bw.init).parameters)
    if params != INIT_PARAMS:
        raise SystemExit(f"blockworker.init takes {params}: follow build_decisions._worker in overture_appcode.py")
    # (as build_decisions._worker: roads, grading, measured widths, surface, airports, sea, gas stations)
    bw.init(cache, False, True, True, True, True, None, logging.WARNING, bw.AIRPORTS_POINTER, True, 0, None, True)
    import decisions
    v = bw._s.md.versions()
    vv = decisions.vkey(v)
    doc = decisions.vkey_doc(v)
    if vv is None or not doc or doc.get("versions", {}).get("overture") != release:
        raise SystemExit(f"the version key's document does not hold {release}: {doc}")
    return vv[0], decisions.FORMAT, v


def cip_format(tree):
    """cip.FORMAT of the tree, read as text (the module needs the native build)."""
    with open(os.path.join(tree, "server", "cip.py"), encoding="utf-8") as f:
        m = re.search(r"^FORMAT = (\d{1,3})\b", f.read(1 << 20), re.M)
    if not m:
        raise SystemExit("server/cip.py: no FORMAT = <n> line")
    return m[1]


def cmd_tile_info(a):
    tree = _tree(a.tree)
    import bnwt
    names = {k: f"{k}.c{bnwt.CONTENT[k]}" for k in bnwt.ARCHIVES}
    out = {"bnwt_format": str(int(bnwt.FORMAT)), "bnwt_names": json.dumps(names, separators=(",", ":"), sort_keys=True),
           "cip_format": cip_format(tree)}
    for k, v in out.items():
        print(f"{k}={v}")
    return 0


def cmd_gate_info(a):
    _tree(a.tree)
    rel = _release(a.release)
    ok, why = check_schema(rel)
    print(f"schema: {rel} {'taken' if ok else 'not taken'} ({why})", file=sys.stderr)
    vk, fmt, versions = vkey_info(rel, os.path.abspath(a.cache))
    print(f"versions: {json.dumps(versions, sort_keys=True)}", file=sys.stderr)
    import bnwt
    names = {k: f"{k}.c{bnwt.CONTENT[k]}" for k in bnwt.ARCHIVES}
    out = {"schema_ok": "true" if ok else "false", "vkey": vk, "dec_format": str(int(fmt)),
           "bnwt_format": str(int(bnwt.FORMAT)), "bnwt_names": json.dumps(names, separators=(",", ":"), sort_keys=True),
           "cip_format": cip_format(os.path.abspath(a.tree))}
    for k, v in out.items():
        print(f"{k}={v}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("schema")
    p.add_argument("--tree", required=True)
    p.add_argument("--release", required=True)
    p = sub.add_parser("counts")
    p.add_argument("--tree", required=True)
    p.add_argument("--cache", required=True)
    p.add_argument("--plans", required=True, help="tools/portcheck/build.py's --out")
    p.add_argument("--out", required=True)
    p = sub.add_parser("gate-info")
    p.add_argument("--tree", required=True)
    p.add_argument("--release", required=True)
    p.add_argument("--cache", required=True)
    p = sub.add_parser("tile-info")
    p.add_argument("--tree", required=True)
    a = ap.parse_args()
    return {"tile-info": cmd_tile_info, "schema": cmd_schema, "counts": cmd_counts, "gate-info": cmd_gate_info}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
