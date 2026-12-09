#!/usr/bin/env python3
"""The mt-bindings workflow's own steps (.github/workflows/mt-bindings.yml) around tools/build_mt_bindings.py (this
repo's copy of BeamNG.Earth's builder, run on BeamNG.Earth's server/ at one pinned commit). Standard library only.
The workflow publishes NOTHING and holds no secret: its product is a candidate file (an artifact) that is checked
again and uploaded by hand (handsteps).

The binding file (<CDN>/dem/mapterhorn/archives.json, BeamNG.Earth server/mtarchive.py bindings_of) ties each mirror's
copy of a Mapterhorn regional archive to the release Mapterhorn's file list (download_urls.json) names: {"format": 1,
"list_version": V, "archives": {"6-<x>-<y>.pmtiles": {"md5", "size", "mirrors": {host: ETag}}}}. The client reads an
archive from a mirror only If-Match the ETag recorded there. The file list is the copy in this repo
(mt/download_urls-0.0.13.json), its MD5 checked before every use (--list-md5): nothing reads Mapterhorn's live list.

    plan --names "6-18-24 ..." | --names-file F  [--published base.json] [--mirrors source.coop] [--jobs 12] [--max-gb 0]
        the regions to hash: in the given order, those without an entry in the published file (whatever its mirrors:
        a run only adds entries, it never changes one); up to --max-gb in total; spread over at most --jobs build jobs
        of about equal bytes. One mirror a run. The published file must be wholly valid for the pinned list (else the
        additive gate could not keep it). Prints {"entries": [{"id", "names", "gb"}], "hosts", "base_md5", ...}.
    carry --plan plan.json --shard NN PREV PARTS
        a rerun's build job: the validated parts of this shard's archives in PREV (earlier attempts' artifacts) copied
        to PARTS; prints the shard's archives still to hash.
    shard-check --plan plan.json --shard NN PARTS
        status 1 unless every archive of the shard has a part binding it for the run's mirror.
    merge --plan plan.json [--base base.json] [--heads] --out archives.json IN
        IN/mtb-NN-aK/ (one directory per build job and attempt; a shard's latest attempt counts) checked against the
        plan: every planned archive bound, for the run's mirror, exactly once, in its own shard; nothing else. Laid
        over the base, every base entry kept unchanged (additive). --heads: each new (mirror, ETag) asked by HEAD
        If-Match it; any failure fails the run. Any problem: status 1 and NO file written.
    check [--base base.json] archives.json
        schema, every entry the list's, strong ETags, no (mirror, ETag) twice, not empty (an empty file withdraws every
        archive), the client's 1 MiB cap; --base: every base entry still there, unchanged.
    roundtrip --server DIR archives.json
        the client's own parser (DIR/mtarchive.py bindings_of and BINDINGS_MAX_BYTES) reads the file whole as written.
    handsteps --base base.json --candidate archives.json --run-id N --attempt K
        the job summary's hand publication steps (a conditional PUT against the base's ETag).
    logtail FILE...
        the last lines of build logs, escaped (remote text never reaches the Actions log raw).
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
LIST_PATH = os.path.join(HERE, "..", "mt", "download_urls-0.0.13.json")
LIST_MD5 = "7ff7e651cedb321df843074a37d3eafa"      # (the CDN's dem/mapterhorn/0.0.13/download_urls.json, 161,912 B)
NAME_RE = re.compile(r"6-(\d{1,2})-(\d{1,2})\.pmtiles")
MD5_RE = re.compile(r"[0-9a-f]{32}")
# (RFC 9110 entity-tag, strong only: If-Match compares strongly, a weak one never matches; at most 128 characters as
# mtarchive.bindings_of keeps)
ETAG_RE = re.compile(r'"[\x21\x23-\x7e]{1,126}"')
SHARD_RE = re.compile(r"mtb-(\d{2})-a(\d{1,4})")
MIRRORS = {"data.source.coop": "https://data.source.coop/mapterhorn/mapterhorn/{name}",
           "download.mapterhorn.com": "https://download.mapterhorn.com/{name}"}
ALIASES = {"source.coop": "data.source.coop", "data.source.coop": "data.source.coop",
           "mapterhorn": "download.mapterhorn.com", "download.mapterhorn.com": "download.mapterhorn.com"}
MAX_FILE = 1 << 20              # bytes of a binding file: the client's cap (mtarchive.BINDINGS_MAX_BYTES)
MAX_PART = 64 << 10             # bytes of one build job's file for one archive
UA = "BeamNG.Earth binding check (https://github.com/TecnaGamer/BeamNG.Earth)"
MBPS_EST = 30                   # MB/s one stream hashes (a guess; the calibration run measures it)
HASH_STEP_S = 345 * 60          # the hash step's timeout


class Bad(ValueError):
    pass


def esc(s, n=240):
    """Remote or untrusted text made safe for the Actions log: printable ASCII only (escapes), no workflow command
    (no "::"), at most about n characters."""
    s = ascii(str(s))[1:-1]
    if len(s) > n:
        s = s[:n] + "..."
    while "::" in s:
        s = s.replace("::", ": :")
    return s


def _no_dups(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise Bad(f"duplicate key {esc(k, 80)}")
        d[k] = v
    return d


def load_json(path, limit):
    if os.path.islink(path) or not os.path.isfile(path):
        raise Bad(f"{path}: not a regular file")
    if os.path.getsize(path) > limit:
        raise Bad(f"{path}: larger than {limit} bytes")
    with open(path, "rb") as f:
        try:
            return json.loads(f.read().decode("utf-8"), object_pairs_hook=_no_dups)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as e:
            raise Bad(f"{path}: not JSON: {esc(e, 120)}") from None


def md5_of(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


def read_list(path, md5):
    """(version, {name: {"md5", "size"}}) of Mapterhorn's download_urls.json, only when its bytes have MD5 md5 (the
    pinned copy): the regional archives (the rules of mtarchive.archives_of: a z6 name, an MD5, a size, zooms from
    13)."""
    got = md5_of(path)
    if got != md5:
        raise Bad(f"{path}: MD5 {got}, not the pinned list's {md5}")
    doc = load_json(path, 16 << 20)
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        raise Bad(f"{path}: not Mapterhorn's file list")
    out = {}
    for it in doc["items"]:
        try:
            name, md5s, size = str(it["name"]), str(it["md5sum"]).lower(), int(it["size"])
            minz, maxz = int(it.get("min_zoom", 13)), int(it["max_zoom"])
        except (KeyError, TypeError, ValueError):
            continue
        if NAME_RE.fullmatch(name) and MD5_RE.fullmatch(md5s) and size > 0 and minz == 13 and maxz >= 13:
            if name in out:
                raise Bad(f"{path}: {name} listed twice")
            out[name] = {"md5": md5s, "size": size}
    if not out:
        raise Bad(f"{path}: no regional archives")
    return str(doc.get("version")), out


def hosts_of(spec):
    hosts = []
    for v in spec.split():
        h = ALIASES.get(v.strip().lower())
        if h is None:
            raise Bad(f"unknown mirror {esc(v, 40)} (known: {', '.join(sorted(ALIASES))})")
        if h not in hosts:
            hosts.append(h)
    if len(hosts) != 1:
        raise Bad(f"one mirror a run, not {len(hosts)}")
    return hosts


def norm_name(v):
    v = v.strip()
    if not v.endswith(".pmtiles"):
        v += ".pmtiles"
    return v


def entry_problems(name, e, arcs):
    """What is wrong with one binding entry, against the list ([] when nothing)."""
    if not NAME_RE.fullmatch(name):
        return [f"{esc(name, 40)}: not a regional archive name"]
    it = arcs.get(name)
    if it is None:
        return [f"{name}: not in the list"]
    if not isinstance(e, dict) or set(e) != {"md5", "size", "mirrors"}:
        return [f"{name}: keys {esc(sorted(e) if isinstance(e, dict) else type(e).__name__, 80)}, "
                "not md5 / size / mirrors"]
    out = []
    if e["md5"] != it["md5"]:
        out.append(f"{name}: MD5 {esc(e['md5'], 40)}, the list's {it['md5']}")
    if type(e["size"]) is not int or e["size"] != it["size"]:
        out.append(f"{name}: size {esc(e['size'], 40)}, the list's {it['size']}")
    m = e["mirrors"]
    if not isinstance(m, dict) or not m:
        out.append(f"{name}: no mirrors")
    else:
        for h, t in m.items():
            if h not in MIRRORS:
                out.append(f"{name}: mirror {esc(h, 60)} unknown")
            elif not isinstance(t, str) or not ETAG_RE.fullmatch(t):
                out.append(f"{name} {h}: ETag {esc(t, 60)} is not a strong quoted ETag of at most 128 characters")
    return out


def read_binding(path, version, arcs, what):
    """{name: entry} of a binding file, every entry valid for the pinned list: else Bad (a base the run could not keep
    whole, or a file not to publish)."""
    doc = load_json(path, MAX_FILE)
    if not isinstance(doc, dict) or set(doc) - {"format", "list_version", "archives"} or doc.get("format") != 1 \
            or not isinstance(doc.get("archives"), dict):
        raise Bad(f"{what}: not a binding file (format 1)")
    if "list_version" in doc and str(doc["list_version"]) != version:
        raise Bad(f"{what}: list_version {esc(doc['list_version'], 20)}, the pinned list is {version}")
    probs = []
    for name, e in doc["archives"].items():
        probs += entry_problems(name, e, arcs)
    if probs:
        for p in probs[:20]:
            print(f"::error::{what}: {p}", file=sys.stderr)
        raise Bad(f"{what}: {len(probs)} entries not valid for the pinned list {version}")
    return doc["archives"]


def _tags(entries):
    tags = {}
    for name, e in entries.items():
        for h, t in e["mirrors"].items():
            if (h, t) in tags:
                raise Bad(f"{name} and {tags[(h, t)]}: the same ETag {esc(t, 60)} at {h}")
            tags[(h, t)] = name
    return tags


def additive_problems(base, out):
    """Base entries missing from out or changed in it."""
    return [f"{n}: {'removed' if n not in out else 'changed'} (the live file's entry must survive unchanged)"
            for n in sorted(base) if out.get(n) != base[n]]


def serialize(version, entries):
    doc = {"format": 1, "list_version": version,
           "archives": {n: {"md5": entries[n]["md5"], "mirrors": dict(sorted(entries[n]["mirrors"].items())),
                            "size": entries[n]["size"]} for n in sorted(entries)}}
    return (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode()


# --- plan -----------------------------------------------------------------------------------------------------------
def load_plan(path):
    p = load_json(path, 1 << 20)
    shards = {}
    for e in p["entries"]:
        if not re.fullmatch(r"\d{2}", e["id"]) or e["id"] in shards:
            raise Bad(f"plan: shard id {esc(e['id'], 10)}")
        shards[e["id"]] = e["names"].split()
    hosts = p["hosts"].split()
    if len(hosts) != 1 or hosts[0] not in MIRRORS:
        raise Bad("plan: hosts")
    return shards, hosts


def plan(a):
    version, arcs = read_list(a.list, a.list_md5)
    hosts = hosts_of(a.mirrors)
    if a.names.strip():
        want = [norm_name(v) for v in a.names.split()]
        unknown = [n for n in want if n not in arcs]
        if unknown:
            raise Bad(f"not in Mapterhorn's list {version}: {esc(' '.join(unknown), 200)}")
    elif a.names_file:
        want = []
        with open(a.names_file, encoding="utf-8") as f:
            for ln in f:
                ln = ln.split("#", 1)[0].strip()
                if not ln:
                    continue
                n = norm_name(ln)
                if not NAME_RE.fullmatch(n):
                    raise Bad(f"{a.names_file}: {esc(ln, 40)} is not a region name")
                if n not in arcs:
                    print(f"::warning::{a.names_file}: {n} is not in Mapterhorn's list {version} (skipped)",
                          file=sys.stderr)
                    continue
                want.append(n)
    else:
        raise Bad("no --names: name the regions")
    seen, order = set(), []
    for n in want:
        if n not in seen:
            seen.add(n)
            order.append(n)
    bound, base_md5 = {}, None
    if a.published:
        bound = read_binding(a.published, version, arcs, "published")
        base_md5 = md5_of(a.published)
    done = [n for n in order if n in bound]
    todo = [n for n in order if n not in bound]
    cap = a.max_gb * 1e9 if a.max_gb > 0 else float("inf")
    take, total = [], 0
    for n in todo:
        s = arcs[n]["size"]
        if take and total + s > cap:
            break
        take.append(n)
        total += s
    later = todo[len(take):]
    jobs = max(1, min(a.jobs, 64, len(take) or 1))
    bins = [[0, []] for _ in range(jobs)]
    for n in sorted(take, key=lambda n: (-arcs[n]["size"], n)):     # (largest first, each to the lightest job)
        b = min(bins, key=lambda b: b[0])
        b[0] += arcs[n]["size"]
        b[1].append(n)
    entries = [{"id": f"{i:02d}", "names": " ".join(b[1]), "gb": round(b[0] / 1e9, 1)}
               for i, b in enumerate(bins) if b[1]]
    big = max((arcs[n]["size"] for n in take), default=0)
    out = {"entries": entries, "hosts": " ".join(hosts), "list_version": version, "list_md5": a.list_md5,
           "regions": len(take), "gb": round(total / 1e9, 1), "bound_before": done, "later": later,
           "base_md5": base_md5, "base_entries": len(bound)}
    print(json.dumps(out, separators=(",", ":")))
    print(f"Mapterhorn {version} (list MD5 {a.list_md5}), mirror {hosts[0]}: {len(order)} regions asked, "
          f"{len(done)} bound before (skipped), {len(take)} in this run ({total / 1e9:.1f} GB, {len(entries)} jobs), "
          f"{len(later)} left for later runs" + (f" (max {a.max_gb:g} GB a run)" if later else ""), file=sys.stderr)
    print(f"base: {'none (a creation)' if base_md5 is None else f'{len(bound)} entries, MD5 {base_md5}'}",
          file=sys.stderr)
    for e in entries:
        print(f"  job {e['id']}: {e['gb']} GB: {e['names']}", file=sys.stderr)
    if take:
        h = big / (MBPS_EST * 1e6) / 3600
        print(f"  largest archive {big / 1e9:.1f} GB: ~{h:.1f} h at {MBPS_EST} MB/s; it needs "
              f"{big / 1e6 / HASH_STEP_S:.1f} MB/s to finish within the hash step's {HASH_STEP_S // 60} min",
              file=sys.stderr)


# --- parts ----------------------------------------------------------------------------------------------------------
def part_entry(path, name, version, arcs, hosts):
    """The entry of the part at path for archive name when it is build_mt_bindings.py's output binding exactly the
    run's hosts; None when it bound nothing; Bad when it is not a well-formed part of that archive."""
    doc = load_json(path, MAX_PART)
    if not isinstance(doc, dict) or set(doc) != {"format", "list_version", "archives"} or \
            doc["format"] != 1 or not isinstance(doc["archives"], dict):
        raise Bad("not build_mt_bindings.py's output (format 1)")
    if str(doc["list_version"]) != version:
        raise Bad(f"made for list {esc(doc['list_version'], 20)}, this list is {version}")
    if set(doc["archives"]) - {name}:
        raise Bad(f"binds other archives: {esc(sorted(set(doc['archives']) - {name}), 120)}")
    if name not in doc["archives"]:
        return None
    e = doc["archives"][name]
    p = entry_problems(name, e, arcs)
    if p:
        raise Bad("; ".join(p))
    if sorted(e["mirrors"]) != sorted(hosts):
        raise Bad(f"binds {esc(sorted(e['mirrors']), 80)}, the run asked {hosts}")
    return e


def scan_dir(d, names, version, arcs, hosts):
    """({name: entry} of the parts in d (a flat directory) for names, [problems]). Logs (<name>.log) allowed."""
    found, bad = {}, []
    if not os.path.isdir(d) or os.path.islink(d):
        return found, [f"{d}: not a directory"]
    for n in sorted(os.listdir(d)):
        p = os.path.join(d, n)
        if os.path.islink(p) or not os.path.isfile(p):
            bad.append(f"{esc(n, 80)}: {'a link' if os.path.islink(p) else 'not a file'}")
            continue
        m = re.fullmatch(r"(6-\d{1,2}-\d{1,2}\.pmtiles)\.(json|log)", n)
        if not m:
            bad.append(f"{esc(n, 80)}: not a part")
            continue
        name = m.group(1)
        if name not in names:
            bad.append(f"{name}: not planned in this shard")
            continue
        if m.group(2) == "log":
            continue
        try:
            e = part_entry(p, name, version, arcs, hosts)
        except Bad as ex:
            bad.append(f"{n}: {ex}")
            continue
        if e is None:
            bad.append(f"{name}: no mirror bound (its log says why)")
            continue
        found[name] = e
    return found, bad


def carry(a):
    version, arcs = read_list(a.list, a.list_md5)
    shards, hosts = load_plan(a.plan)
    names = shards.get(a.shard)
    if names is None:
        raise Bad(f"shard {esc(a.shard, 10)} not in the plan")
    os.makedirs(a.parts, exist_ok=True)
    kept = set()
    if os.path.isdir(a.prev):
        for d in sorted(os.listdir(a.prev)):
            m = SHARD_RE.fullmatch(d)
            if not m or m.group(1) != a.shard:
                continue
            found, _bad = scan_dir(os.path.join(a.prev, d), set(names), version, arcs, hosts)
            for name in sorted(found):
                if name not in kept:
                    shutil.copyfile(os.path.join(a.prev, d, name + ".json"), os.path.join(a.parts, name + ".json"))
                    kept.add(name)
    for n in sorted(kept):
        print(f"carried from an earlier attempt: {n}", file=sys.stderr)
    for n in names:
        if n not in kept:
            print(n)


def shard_check(a):
    version, arcs = read_list(a.list, a.list_md5)
    shards, hosts = load_plan(a.plan)
    names = shards.get(a.shard)
    if names is None:
        raise Bad(f"shard {esc(a.shard, 10)} not in the plan")
    found, bad = scan_dir(a.parts, set(names), version, arcs, hosts)
    missing = [n for n in names if n not in found]
    print(f"job {a.shard}: {len(found)} of {len(names)} archives bound on {hosts[0]}")
    for b in bad[:50]:
        print(f"::error::job {a.shard}: {b}", file=sys.stderr)
    for n in missing:
        print(f"::error::job {a.shard}: {n} not bound", file=sys.stderr)
    return 1 if bad or missing else 0


# --- merge --------------------------------------------------------------------------------------------------------
def _head_ok(name, host, etag, size):
    url = MIRRORS[host].format(name=name)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA, "If-Match": etag})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            got_tag = (r.headers.get("ETag") or "").strip()
            got_size = int(r.headers.get("Content-Length") or -1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        return f"{name} {host}: HEAD failed: {esc(e, 160)}"
    if got_tag != etag or got_size != size:
        return (f"{name} {host}: HEAD gives ETag {esc(got_tag, 80)} and {got_size} bytes, the part {esc(etag, 80)} "
                f"and {size}")
    return None


def merge(a):
    version, arcs = read_list(a.list, a.list_md5)
    shards, hosts = load_plan(a.plan)
    base = read_binding(a.base, version, arcs, "base") if a.base else {}
    bad = []
    latest = {}
    src = a.parts
    for d in sorted(os.listdir(src)) if os.path.isdir(src) else ():
        m = SHARD_RE.fullmatch(d)
        if not m or os.path.islink(os.path.join(src, d)):
            bad.append(f"{esc(d, 80)}: not a build job's artifact")
            continue
        sid, att = m.group(1), int(m.group(2))
        if sid not in shards:
            bad.append(f"{d}: shard {sid} is not in the plan")
            continue
        if sid not in latest or att > latest[sid][0]:
            latest[sid] = (att, d)
    new, owner = {}, {}
    for sid, names in sorted(shards.items()):
        if sid not in latest:
            bad.append(f"job {sid}: no artifact ({len(names)} archives not bound)")
            continue
        found, b = scan_dir(os.path.join(src, latest[sid][1]), set(names), version, arcs, hosts)
        bad += [f"{latest[sid][1]}: {x}" for x in b]
        for n in names:
            if n not in found:
                bad.append(f"{latest[sid][1]}: {n} not bound")
        for n, e in found.items():
            if n in owner:
                bad.append(f"{n}: bound by jobs {owner[n]} and {sid}")
            owner[n] = sid
            new[n] = e
    for n in sorted(set(new) & set(base)):
        bad.append(f"{n}: already in the base (an entry is never changed by this workflow)")
    headless = 0
    if a.heads and new and not bad:
        checks = [(n, h, t, e["size"]) for n, e in sorted(new.items()) for h, t in sorted(e["mirrors"].items())]
        with ThreadPoolExecutor(8) as ex:
            res = list(ex.map(lambda c: _head_ok(*c), checks))
        for r in res:
            if r:
                headless += 1
                bad.append(f"HEAD: {r}")
    out = dict(base)
    out.update({n: {"md5": e["md5"], "size": e["size"], "mirrors": dict(e["mirrors"])} for n, e in new.items()})
    try:
        _tags(out)
    except Bad as e:
        bad.append(str(e))
    bad += additive_problems(base, out)
    if not new:
        bad.append("no new binding: nothing to publish")
    data = serialize(version, out)
    if len(data) > MAX_FILE:
        bad.append(f"{len(data)} bytes, past the client's cap of {MAX_FILE}")
    summary = {"archives": len(out), "from_base": len(base), "new": len(new),
               "new_gb": round(sum(e["size"] for e in new.values()) / 1e9, 1), "planned": sum(map(len, shards.values())),
               "head_failed": headless, "problems": len(bad), "list_version": version, "bytes": len(data)}
    print(json.dumps(summary))
    for b in bad[:100]:
        print(f"::error::{b}", file=sys.stderr)
    if bad:
        print(f"{len(bad)} problems: no candidate written", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    tmp = a.out + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, a.out)
    return 0


# --- check --------------------------------------------------------------------------------------------------------
def check(a):
    version, arcs = read_list(a.list, a.list_md5)
    doc = load_json(a.file, MAX_FILE)
    if not isinstance(doc, dict) or set(doc) != {"format", "list_version", "archives"}:
        raise Bad(f"{a.file}: keys {esc(sorted(doc) if isinstance(doc, dict) else type(doc).__name__, 80)}")
    if doc["format"] != 1 or not isinstance(doc["archives"], dict):
        raise Bad(f"{a.file}: not format 1")
    if str(doc["list_version"]) != version:
        raise Bad(f"{a.file}: list_version {esc(doc['list_version'], 20)}, the pinned list is {version}")
    if not doc["archives"]:
        raise Bad(f"{a.file}: no entry (an empty binding withdraws every archive: never this workflow's product)")
    probs, tags = [], {}
    for name, e in doc["archives"].items():
        probs += entry_problems(name, e, arcs)
        if isinstance(e, dict) and isinstance(e.get("mirrors"), dict):
            for h, t in e["mirrors"].items():
                if (h, t) in tags:
                    probs.append(f"{name} and {tags[(h, t)]}: the same ETag {esc(t, 60)} at {h}")
                tags[(h, t)] = name
    if a.base:
        probs += additive_problems(read_binding(a.base, version, arcs, "base"), doc["archives"])
    for p in probs[:50]:
        print(f"::error::{p}", file=sys.stderr)
    if probs:
        raise Bad(f"{a.file}: {len(probs)} problems")
    per = {h: sum(1 for (hh, _t) in tags if hh == h) for h in MIRRORS}
    gb = sum(e["size"] for e in doc["archives"].values()) / 1e9
    print(f"{a.file}: {len(doc['archives'])} archives ({gb:.1f} GB) bound for Mapterhorn {version}, "
          f"{os.path.getsize(a.file)} bytes, MD5 {md5_of(a.file)}: " + ", ".join(f"{h} {n}" for h, n in per.items())
          + (" (every base entry kept unchanged)" if a.base else ""))


def roundtrip(a):
    """The client's own parser at the pinned commit reads the file whole as written."""
    sys.path.insert(0, os.path.abspath(a.server))
    import mtarchive
    with open(a.file, "rb") as f:
        data = f.read(mtarchive.BINDINGS_MAX_BYTES + 1)
    if len(data) > mtarchive.BINDINGS_MAX_BYTES:
        raise Bad(f"{a.file}: past the client's cap of {mtarchive.BINDINGS_MAX_BYTES} bytes")
    want = json.loads(data)["archives"]
    try:
        got = mtarchive.bindings_of(data)
    except ValueError as e:
        raise Bad(f"{a.file}: the client's parser refuses it: {esc(e, 160)}") from None
    if got != want:
        lost = sorted(n for n in want if got.get(n) != want[n])
        raise Bad(f"{a.file}: the client reads {len(got)} of {len(want)} entries as written; differs: "
                  f"{esc(' '.join(lost[:20]), 200)}")
    print(f"{a.file}: the client's parser (mtarchive.bindings_of) reads all {len(got)} entries as written, "
          f"{len(data)} of {mtarchive.BINDINGS_MAX_BYTES} bytes")


def handsteps(a):
    base = md5_of(a.base) if os.path.isfile(a.base) else None
    cand = md5_of(a.candidate)
    cond = f"--if-match '\"{base}\"'" if base else "--if-none-match '*'"
    art = f"mt-candidate-a{a.attempt}"
    print(f"""
## Nothing was published. Next step by hand

Candidate: artifact `{art}` of run {a.run_id}, `archives.json` MD5 `{cand}`.
Base it was merged over (the live file as this run read it): {f'MD5 `{base}`' if base else 'none (a creation)'}.

1. Download: `gh run download {a.run_id} -R TecnaGamer/BeamNG.Earth-data -n {art} -D ~/bnge-tests/tq388/run-{a.run_id}`
   and check the MD5 above.
2. Gate, just before the upload (publish-gate.md): `python3 -B ~/bnge-tests/tq388/verify.py` pointed at the candidate:
   both public lists (tiles.tgforever.net/dem/mapterhorn/0.0.13/download_urls.json and Mapterhorn's live one) still
   MD5 `7ff7e651cedb321df843074a37d3eafa`; the live archives.json still MD5 `{base or '(none)'}`; every live entry kept
   unchanged; md5/size = list; `mtarchive.bindings_of` round trip under 1 MiB; HEAD of every new entry.
   Or, with this repo: `python3 tools/mt_bindings_ci.py check CANDIDATE --base LIVE` and `roundtrip --server SERVER`.
3. Upload by the coordinator's route (upload-package.md: the mini PC, its aws CLI, credentials from its env file),
   with a CONDITIONAL PUT against the base, never `aws s3 cp`:

       aws s3api head-object --bucket bnge-tiles --key dem/mapterhorn/archives.json --endpoint-url "$R2"
         (its ETag must be "{base or '(no object: 404)'}"; else stop: the live file changed after this run read it)
       aws s3api put-object --bucket bnge-tiles --key dem/mapterhorn/archives.json --body /tmp/mt-archives.json \\
         --content-type application/json --cache-control "public, max-age=86400" \\
         {cond} --endpoint-url "$R2"

   (R2 = https://<account>.r2.cloudflarestorage.com, built from the env file there. First check that this aws CLI
   knows the flag: `aws s3api put-object help | grep -e --if-match`.) A 412 PreconditionFailed: do not force it; merge
   again over the new live file.
4. After: GET the live file (curl -s, not -I) and compare its MD5 with `{cand}`. No purge (.json is not edge-cached).
""")


def logtail(a):
    for p in a.files:
        try:
            with open(p, "rb") as f:
                f.seek(max(0, os.path.getsize(p) - 4096))
                lines = f.read().decode("utf-8", "replace").splitlines()[-a.lines:]
        except OSError as e:
            lines = [f"(unreadable: {e})"]
        for ln in lines:
            print(f"{esc(os.path.basename(p), 60)}: {esc(ln, 300)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def with_list(p):
        p.add_argument("--list", default=LIST_PATH)
        p.add_argument("--list-md5", default=LIST_MD5)
        return p
    p = with_list(sub.add_parser("plan"))
    p.add_argument("--published")
    p.add_argument("--names", default="")
    p.add_argument("--names-file")
    p.add_argument("--mirrors", default="source.coop")
    p.add_argument("--jobs", type=int, default=12)
    p.add_argument("--max-gb", type=float, default=0)
    for cmd in ("carry", "shard-check"):
        c = with_list(sub.add_parser(cmd))
        c.add_argument("--plan", required=True)
        c.add_argument("--shard", required=True)
        if cmd == "carry":
            c.add_argument("prev")
        c.add_argument("parts")
    m = with_list(sub.add_parser("merge"))
    m.add_argument("parts")
    m.add_argument("--plan", required=True)
    m.add_argument("--out", required=True)
    m.add_argument("--base")
    m.add_argument("--heads", action="store_true")
    c = with_list(sub.add_parser("check"))
    c.add_argument("file")
    c.add_argument("--base")
    r = sub.add_parser("roundtrip")
    r.add_argument("file")
    r.add_argument("--server", required=True)
    h = sub.add_parser("handsteps")
    h.add_argument("--base", required=True)
    h.add_argument("--candidate", required=True)
    h.add_argument("--run-id", required=True)
    h.add_argument("--attempt", required=True)
    t = sub.add_parser("logtail")
    t.add_argument("files", nargs="*")
    t.add_argument("--lines", type=int, default=4)
    a = ap.parse_args()
    fn = {"plan": plan, "carry": carry, "shard-check": shard_check, "merge": merge, "check": check,
          "roundtrip": roundtrip, "handsteps": handsteps, "logtail": logtail}[a.cmd]
    try:
        return fn(a)
    except Bad as e:
        raise SystemExit(str(e)) from None
    except (KeyError, TypeError, AttributeError) as e:      # (a malformed plan or file)
        raise SystemExit(f"{a.cmd}: malformed input: {esc(repr(e), 160)}") from None


if __name__ == "__main__":
    sys.exit(main() or 0)
