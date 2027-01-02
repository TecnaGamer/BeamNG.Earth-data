#!/usr/bin/env python3
"""tools/lod2_r3.py: Germany's measured roofs, revision 3 (lod2/r3/), to the tile host, and its manifest onto Pages.

static/lod2/r3/ of this repo is the build: SHA256SUMS (every shard <x>/<y>.npz), ATTRIBUTION.md (each state's licence) and
manifest.json, whose "data" names the folder on the tile host, data/lod2/r3/<key>/ (<key> as tools/mirror_data.py makes
it: "built" and a hash of the files). The shards come from this repo's release "lod2-r3-data" (asset lod2-r3.tar,
holding lod2/r3/<x>/<y>.npz). They are never on Pages (the site is over its 1 GB limit already), and lod2/, the shards
released versions of BeamNG.Earth read, is not touched: another folder, its own manifest and key.

  key                 the folder the repo's files say ("data/lod2/r3/<key>"); refused when the manifest names another
  check TREE          TREE holds exactly the shards of SHA256SUMS, each with its SHA-256; no links, nothing else
  publish TREE        (.github/workflows/lod2-r3.yml, with the R2 token) check; the folder listed: a file there that is not
                      the build's, or has another size, refuses the upload (a published folder is never overwritten);
                      the files not there yet uploaded; every file read back from the bucket and held against its
                      SHA-256, some through the public host too; manifest.json, the mark of a whole copy, last
  site SITE           (rail.yml's site job, every deploy: a deploy replaces the whole site) SITE/lod2/r3/manifest.json and
                      ATTRIBUTION.md, when the tile host has the build's mark. A 404 or another manifest there: left
                      out with a warning. The host not answering at all: put there all the same (a Friday's outage
                      must not take the manifest off Pages for a week).

Standard library and the aws CLI only; run with python3 -I. Needs for publish: AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, R2
(the bucket's endpoint); never printed. Exit 1 (REFUSED: ...) on anything unexpected.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

BUCKET = "bnge-tiles"
PUBLIC = "https://tiles.tgforever.net"
DATASET = "lod2/r3"
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "lod2", "r3")
CACHE = "public, max-age=31536000, immutable"
NOTE = "ATTRIBUTION.md"
SUM_RE = re.compile(r"([0-9a-f]{64})  (\d{1,4}/\d{1,4}\.npz)")
PUBLIC_SAMPLE = 12
TRIES, WAIT_S = 5, 5.0


class Refused(Exception):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def manifest():
    with open(os.path.join(HERE, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def build():
    """{file: its SHA-256} of the build: the shards of SHA256SUMS and ATTRIBUTION.md."""
    out = {}
    with open(os.path.join(HERE, "SHA256SUMS"), encoding="utf-8") as f:
        for line in f.read().splitlines():
            m = SUM_RE.fullmatch(line)
            if not m or m[2] in out:
                raise Refused(f"SHA256SUMS: {line[:120]!r}")
            out[m[2]] = m[1]
    if not out or len(out) != manifest().get("shards"):
        raise Refused(f"SHA256SUMS has {len(out)} shards, the manifest says {manifest().get('shards')}")
    out[NOTE] = sha256(os.path.join(HERE, NOTE))
    return out


def prefix(files):
    """data/lod2/r3/<key> of the build's files, the one the manifest's "data" names."""
    m = manifest()
    h = hashlib.sha256()
    for rel in sorted(files, key=lambda r: (r.count("/"), r.split("/"))):   # (tools/mirror_data.py's order)
        h.update(rel.encode() + b"\0" + bytes.fromhex(files[rel]))
    p = f"data/{DATASET}/{re.sub(r'[^0-9A-Za-z]+', '_', str(m['built']))[:40]}-{h.hexdigest()[:12]}"
    if m.get("data") != f"{PUBLIC}/{p}":
        raise Refused(f"the manifest's data is {m.get('data')}, the files say {PUBLIC}/{p}")
    return p


def check(tree, files):
    """{file: size} of the build's files, the shards in tree."""
    got = {}
    for d, subs, names in os.walk(tree):
        for n in subs + names:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, tree).replace(os.sep, "/")
            if os.path.islink(p) or (n in names and not os.path.isfile(p)):
                raise Refused(f"{rel}: not a plain file or folder")
            if n in names:
                got[rel] = p
    want = set(files) - {NOTE}
    if set(got) != want:
        raise Refused(f"missing {sorted(want - set(got))[:5]}, not the build's {sorted(set(got) - want)[:5]}")
    for rel, p in got.items():
        if sha256(p) != files[rel]:
            raise Refused(f"{rel}: another SHA-256")
    sizes = {rel: os.path.getsize(p) for rel, p in got.items()}
    sizes[NOTE] = os.path.getsize(os.path.join(HERE, NOTE))
    return sizes


def aws(*args):
    r = subprocess.run(["aws", *args, "--endpoint-url", os.environ["R2"]], capture_output=True, text=True)
    if r.returncode:
        raise Refused(f"aws {args[0]} {args[1]}: exit {r.returncode}: {r.stderr.strip()[-500:]}")
    return r.stdout


def listed(p, sizes):
    """The build's files in the folder (and manifest.json); refused with a file that is not the build's."""
    out = aws("s3api", "list-objects-v2", "--bucket", BUCKET, "--prefix", p + "/", "--output", "json")
    there = set()
    for o in (json.loads(out) if out.strip() else {}).get("Contents") or []:
        rel = o["Key"][len(p) + 1:]
        if rel != "manifest.json" and sizes.get(rel) != o["Size"]:
            raise Refused(f"{o['Key']} ({o['Size']} bytes) is there and is not this build's: nothing overwritten")
        there.add(rel)
    return there


def public(rel_url):
    """(status, body) of a file of the public host; (None, b"") when it does not answer."""
    for i in range(TRIES):
        try:
            req = urllib.request.Request(f"{PUBLIC}/{rel_url}", headers={"User-Agent": "BeamNG.Earth-data"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return 404, b""
            err = e
        except Exception as e:
            err = e
        print(f"  {rel_url}: {type(err).__name__}: {err}", flush=True)
        if i + 1 < TRIES:
            time.sleep(WAIT_S * (i + 1))
    return None, b""


def publish(tree):
    files = build()
    p = prefix(files)
    sizes = check(tree, files)
    print(f"{len(files)} files, {sum(sizes.values()) / 1e6:.1f} MB, as the repo's SHA256SUMS; to {p}", flush=True)
    there = listed(p, sizes)
    marked = "manifest.json" in there
    todo = set(files) - there
    if marked and todo:
        raise Refused(f"{p}: marked whole, but {len(todo)} files are not there")
    print(f"there already: {len(there)}; to upload: {len(todo)}", flush=True)
    opts = ("--only-show-errors", "--content-type", "application/octet-stream", "--cache-control", CACHE)
    if NOTE in todo:
        aws("s3", "cp", os.path.join(HERE, NOTE), f"s3://{BUCKET}/{p}/{NOTE}", *opts)
    if todo - {NOTE}:
        # (--size-only: the files there have their sizes, so only those not there are sent; never --delete)
        aws("s3", "sync", tree, f"s3://{BUCKET}/{p}", "--size-only", *opts)
    if set(files) - listed(p, sizes):
        raise Refused(f"{p}: not every file is there after the upload")
    with tempfile.TemporaryDirectory() as back:
        aws("s3", "cp", f"s3://{BUCKET}/{p}", back, "--recursive", "--exclude", "manifest.json", "--only-show-errors")
        bad = [rel for rel in files
               if not os.path.isfile(os.path.join(back, rel)) or sha256(os.path.join(back, rel)) != files[rel]]
    if bad:
        raise Refused(f"read back from the bucket with another SHA-256: {sorted(bad)[:5]} ({len(bad)})")
    print(f"read back from the bucket: {len(files)} of {len(files)} files with their SHA-256", flush=True)
    order = sorted(files)
    sample = [NOTE] + order[::max(1, len(order) // PUBLIC_SAMPLE)]
    for rel in sample:
        status, body = public(f"{p}/{rel}")
        if status != 200 or hashlib.sha256(body).hexdigest() != files[rel]:
            raise Refused(f"{PUBLIC}/{p}/{rel}: {status}, not the build's file")
    print(f"read through {PUBLIC}: {len(sample)} files as they should be", flush=True)
    if not marked:
        aws("s3", "cp", os.path.join(HERE, "manifest.json"), f"s3://{BUCKET}/{p}/manifest.json", "--only-show-errors",
            "--content-type", "application/json", "--cache-control", "public, max-age=3600")
    if not mark(p)[0]:
        raise Refused(f"{PUBLIC}/{p}/manifest.json is not the repo's")
    print(f"whole: {PUBLIC}/{p}/manifest.json", flush=True)


def mark(p):
    """(is the build's mark on the tile host, the answer's status)."""
    status, body = public(f"{p}/manifest.json")
    try:
        return status == 200 and json.loads(body) == manifest(), status
    except ValueError:
        return False, status


def site(out):
    ok, status = mark(prefix(build()))
    if not ok and status is not None:
        print(f"::warning::{DATASET}: not on the tile host ({status}), left off Pages")
        return False
    if not ok:
        print(f"::warning::{DATASET}: the tile host does not answer; its manifest stays on Pages")
    d = os.path.join(out, *DATASET.split("/"))
    os.makedirs(d, exist_ok=True)
    for n in (NOTE, "manifest.json"):
        shutil.copyfile(os.path.join(HERE, n), os.path.join(d, n))
    print(f"{DATASET}: manifest.json and {NOTE} on Pages, the shards at {manifest()['data']}")
    return True


def main(argv):
    try:
        if argv == ["key"]:
            print(prefix(build()))
        elif len(argv) == 2 and argv[0] == "check":
            files = build()
            print(f"{len(check(argv[1], files))} files as they should be: {prefix(files)}")
        elif len(argv) == 2 and argv[0] == "publish":
            publish(argv[1])
        elif len(argv) == 2 and argv[0] == "site":
            site(argv[1])
        else:
            print(__doc__)
            return 2
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
