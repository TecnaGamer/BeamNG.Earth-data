#!/usr/bin/env python3
"""tools/site_same.py SITE: exit 0 when the site about to be deployed serves, for every dataset Pages serves now, the
very same manifest (so the same build at the same address); exit 1 otherwise, naming the differences.

For rail.yml's site_only runs: nothing is built there, the site is put together again from the last artifacts and the
releases, to add a static dataset. A release that did not download, an artifact that expired or a mirror that failed
would take a dataset off Pages or send its players to another address; this stops the deploy instead. radio-fcc may be
newer than Pages' (its own weekly workflow): it only has to be there. Standard library only.
"""
import json
import os
import sys
import time
import urllib.request

PAGES = "https://tecnagamer.github.io/BeamNG.Earth-data"
SAME = ("rail/manifest.json", "lanes/manifest.json", "signs/manifest.json", "stations/manifest.json",
        "drive/manifest.json", "fra/manifest.json", "routes/manifest.json", "osmtags/manifest.json",
        "osmyears/manifest.json", "osmcolours/manifest.json", "osmareas/manifest.json", "tallbld/manifest.json",
        "regional/manifest.json", "lod2/manifest.json", "lod2-ch/manifest.json", "lod2-ee/manifest.json",
        "lod2-wien/manifest.json", "nycmassing/v1/manifest.json", "dedecks/manifest.json", "deroads/ATTRIBUTION.md")
THERE = ("radio-fcc/manifest.json",)
TRIES, WAIT_S = 4, 5.0


def live(rel):
    for i in range(TRIES):
        try:
            req = urllib.request.Request(f"{PAGES}/{rel}", headers={"User-Agent": "BeamNG.Earth-data"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:
            err = e
            if i + 1 < TRIES:
                time.sleep(WAIT_S * (i + 1))
    raise OSError(f"Pages' {rel}: {type(err).__name__}: {err}")


def value(rel, body):
    return json.loads(body) if rel.endswith(".json") else body


def differences(site):
    bad = []
    for rel in SAME + THERE:
        try:
            with open(os.path.join(site, *rel.split("/")), "rb") as f:
                mine = value(rel, f.read())
            if rel in SAME and mine != value(rel, live(rel)):
                bad.append(f"{rel}: not what Pages serves now")
        except (OSError, ValueError) as e:
            bad.append(f"{rel}: {e}")
    return bad


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    got = differences(sys.argv[1])
    for b in got:
        print(f"::error::{b}")
    print("not deployed: run the whole workflow instead" if got else f"the {len(SAME)} datasets of Pages unchanged")
    sys.exit(1 if got else 0)
