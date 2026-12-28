#!/usr/bin/env python3
"""The FCC station pack (radio-fcc/) of BeamNG.Earth's radio: the licensed AM and FM stations of the US and its
territories, from the FCC's public AM Query and FM Query (public domain, a work of the US government), one text file per
10 degree tile. Read by the main repo's server/radio.py (fcc_tiles) and native/radio/src/sources/fcc.rs; the format is
described in its native/radio/README.md, "Weekly FCC pack".

    build_fcc_radio.py fetch RAW                       RAW/fm_<state>.txt and RAW/am_<state>.txt, one request at a time
                                                       (GAP seconds apart); an answer already in RAW is not asked again
    build_fcc_radio.py build RAW OUT --built DATE      OUT/manifest.json and OUT/<DATE>/<fm|am>_YY_XX.txt
                              [--report FILE]          (the counts, as JSON)
    build_fcc_radio.py check OUT                       a finished pack held against the reader's rules
    build_fcc_radio.py live OUT [--url URL]            the pack on the Pages site now, copied to OUT and checked
    build_fcc_radio.py pick OUT PACK...                OUT: the PACK built last among those that pass the check
    build_fcc_radio.py counts RAW                      the rows of each answer, for tools/fcc_radio_counts.json

The rows are the queries' own list=4 rows with every field at its place (the reader goes by position), but:
  * the padding inside the fields is taken out;
  * the fields that say nothing about the station's signal are empty: the licensee's name, the distance and bearing
    from the query's centre (there is none) and the FCC's internal record ids;
  * FM: a height over average terrain of 0 in both its fields means not given (most translators): both are empty.
Kept: the rows of a station on the air. The reader keeps one signal per facility and cannot tell a backup transmitter
from the main one, so the choice is made here:
  * country US, status LIC (licensed) or STA (special temporary authority). Permits, applications, modifications and
    channel allotments are not stations on the air;
  * no auxiliary antennas (service FS, or a BX... file number), used while the main one is off, and no experimental
    synchronous transmitters (BLEX-...), a weak second site on the station's frequency (KKOB 770: 50 kW in
    Albuquerque, 0.23 kW in Santa Fe);
  * no deleted stations (the FCC puts a D before their call sign);
  * STA rows only for a facility without a LIC row (the list does not say when an STA ends);
  * FM: one row per facility, the one filed last (its file number). AM: one row per facility and hours of operation
    (day, night, critical hours, unlimited), likewise. Unlimited is day and night in one row and the reader prefers it,
    so it never stands beside a Daytime or Nighttime row: the one filed last stays. When a later filing covers only the
    day or only the night, the Unlimited row stays for the other half, as a row of those hours.

A set of answers is refused when one has under LEAST_PART % of the rows it had when tools/fcc_radio_counts.json was
taken: a list cut short between two rows looks whole. When the FCC's lists really shrink that much, look at why, then
take the file anew (counts).

Deterministic: the same RAW and DATE give the same bytes. Standard library only.
"""
import argparse
import collections
import datetime
import functools
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOST = "transition.fcc.gov"
URL = "https://transition.fcc.gov/fcc-bin/{band}q?state={state}&list=4"
# (2026-12-27: a request with a longer User-Agent and no Accept header was answered 403, this one is answered)
HEADERS = {"User-Agent": "BeamNG.Earth-data/1.0", "Accept": "*/*"}
GAP = 5.0                       # s between two requests
TRIES = 4
MAX_ANSWER = 16 << 20           # bytes of one answer (California's FM, the largest of 2026-12: 1.2 MB)
STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH "
          "OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()
TERRITORIES = "AS GU MP PR VI".split()      # (may hold no station of a band)
BANDS = ("am", "fm")

FORMAT = 2
FIELDS = {"fm": 41, "am": 35}               # of a list=4 row split at "|", the empty first and last ones included
# (by position: 1 call, 2 frequency, 3 service, 4 channel, 5 pattern, 6 hours, 7 class, 9 status, 10 city, 11 state,
# 12 country, 13 file number, 14 / 15 power, 16 / 17 HAAT, 18 facility id, 19-22 latitude, 23-26 longitude; FM: 31 / 32
# the antenna's height above sea level, 33 / 34 the pattern's id and rotation, 35 the tower's registration number,
# 36 the antenna's height above ground, 37 application id; AM: 31 application id)
EMPTY = {"fm": (27, 28, 29, 30, 38, 39), "am": (27, 28, 29, 30, 32, 33)}
APPLICATION = {"fm": 37, "am": 31}
SERVICES = {"fm": ("FM", "FL", "FX", "FB"), "am": ("AM",)}     # full service, low power, translator, booster
FREQUENCY = {"fm": ("MHz", 87.5, 108.0), "am": ("kHz", 530, 1710)}
# the reader's limits (server/radio.py fcc_tiles, native/radio/src/sources)
MAX_SHARD = {"fm": 4 << 20, "am": 8 << 20}
MAX_ROWS = 16384
MAX_LINE = 2048
MAX_MANIFEST = 128 << 10
LIVE = "https://tecnagamer.github.io/BeamNG.Earth-data/radio-fcc"
COUNTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fcc_radio_counts.json")
LEAST_PART = 85                 # % of a query's rows in COUNTS
# a pack with fewer facilities than this is not written (2026-12-27's counts are in README.md; a cut-off answer or a
# changed query makes a small pack)
LEAST = {"FM": 9000, "FX": 7000, "FL": 1500, "AM": 3800}


class Refused(Exception):
    pass


def refuse(msg):
    raise Refused(msg)


# ---- fetch

class SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.hostname != HOST:
            refuse(f"redirected to {u.scheme}://{u.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def split(body, band, what):
    """The rows of an answer, each a list of its fields. Anything but whole list=4 rows is refused: an error page, a
    changed layout or an answer cut off in a row."""
    if body and not body.endswith(b"\n"):
        refuse(f"{what}: cut off")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        text = body.decode("latin-1")
    out = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        f = [" ".join(v.split()) for v in line.split("|")]
        if len(f) != FIELDS[band] or f[0] or f[-1] or not line.isprintable():
            refuse(f"{what}: not a list=4 row: {line[:80]!r}")
        out.append(f)
    return out


def answers(raw):
    """(band, state, path) of every query's answer."""
    return [(band, state, os.path.join(raw, f"{band}_{state}.txt")) for band in BANDS for state in STATES + TERRITORIES]


@functools.lru_cache(None)
def expected():
    """{"fm_AL": rows of that answer when the file was taken}."""
    with open(COUNTS, encoding="utf-8") as f:
        return json.load(f)["rows"]


def load(path, band, state):
    with open(path, "rb") as f:
        body = f.read(MAX_ANSWER + 1)
    return vet(body, band, state)


def vet(body, band, state):
    what = f"{band}_{state}"
    if len(body) > MAX_ANSWER:
        refuse(f"{what}: over {MAX_ANSWER} bytes")
    rows = split(body, band, what)
    n = expected().get(what)
    if n is None:
        refuse(f"{what}: not in {os.path.basename(COUNTS)}")
    if len(rows) < max(min(n, 1), n * LEAST_PART // 100):       # (the two AM stations of a territory: one is enough)
        refuse(f"{what}: {len(rows)} rows, {n} before: under {LEAST_PART} %")
    for f in rows:
        if f[11] != state:
            refuse(f"{what}: a row of {f[11]!r}")
    return rows


def fetch(raw, gap=GAP, opener=None, sleep=time.sleep):
    opener = opener or urllib.request.build_opener(SameHost)
    os.makedirs(raw, exist_ok=True)
    asked = 0
    for band, state, path in answers(raw):
        if os.path.exists(path):
            load(path, band, state)
            continue
        for i in range(TRIES):
            if asked:
                sleep(gap * 4 ** i)
            asked += 1
            try:
                req = urllib.request.Request(URL.format(band=band, state=state), headers=HEADERS)
                with opener.open(req, timeout=180) as r:
                    body = r.read(MAX_ANSWER + 1)
                    length = r.headers.get("Content-Length")
                # (read(n) does not raise when the connection closes early)
                if length is not None and length.strip() != str(len(body)):
                    refuse(f"{len(body)} bytes of {length}")
                rows = vet(body, band, state)
                break
            except (OSError, http.client.HTTPException, Refused) as e:      # (URLError and timeouts are OSErrors)
                print(f"  {band}_{state}: {type(e).__name__}: {e}", flush=True)
                if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404):
                    refuse(f"{band}_{state}: the FCC refuses the query")
                if i == TRIES - 1:
                    refuse(f"{band}_{state}: no answer after {TRIES} tries")
        with open(path + ".part", "wb") as f:
            f.write(body)
        os.replace(path + ".part", path)
        print(f"{band}_{state}: {len(rows)} rows, {len(body)} bytes", flush=True)


# ---- build

def quantity(text, unit):
    m = re.fullmatch(r"([+-]?(?:\d+\.?\d*|\.\d+)) ?" + unit, text, re.I)
    return float(m.group(1)) if m else None


def axis(f, negative, positive):
    d, m, s = f[1:]
    if f[0] not in (negative, positive) or not re.fullmatch(r"\d{1,3}", d) or not re.fullmatch(r"\d{1,2}", m) \
            or not re.fullmatch(r"\d{1,2}(\.\d*)?", s) or int(m) >= 60 or float(s) > 60:
        return None
    v = int(d) + int(m) / 60 + float(s) / 3600
    return v if f[0] == positive else -v


def site(f):
    """(latitude, longitude) as the reader takes them, or None."""
    lat, lon = axis(f[19:23], "S", "N"), axis(f[23:27], "W", "E")
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    return lat, lon


def tile(band, lat, lon):
    y = min(17, max(0, math.floor((lat + 90) / 10)))
    x = math.floor((lon + 180) / 10) % 36
    return f"{band}_{y:02d}_{x:02d}"


def unfit(f, band):
    """Why a row is not a station on the air the reader can use, or None."""
    if f[12] != "US":
        return "foreign"
    if f[9] not in ("LIC", "STA"):
        return f"status {f[9] or 'none'}"
    if f[3] == "FS" or f[13].startswith(("BX", "BLEX")):
        return "auxiliary"
    if f[3] not in SERVICES[band]:
        return f"service {f[3] or 'none'}"
    if re.match(r"D+[KW]", f[1]):
        return "deleted"
    if not re.fullmatch(r"[KW][A-Z0-9-]{2,11}", f[1]):
        return "no call sign"
    if not re.fullmatch(r"[1-9]\d{0,8}", f[18]):
        return "no facility id"
    unit, low, high = FREQUENCY[band]
    v = quantity(f[2], unit)
    if v is None or not low <= v <= high:
        return "no frequency"
    if site(f) is None:
        return "no site"
    if not (quantity(f[14], "kW") or (band == "fm" and quantity(f[15], "kW"))):
        return "no power"
    return None


def filed(f, band):
    """When a row's application was filed, to compare: LMS numbers (0000123456, in use since 2019) after the older
    system's (BLH-20151109FNK, by date), those after the oldest (BL-6044); then by the application's id."""
    app = f[APPLICATION[band]]
    app = int(app) if re.fullmatch(r"\d{1,18}", app) else 0
    if re.fullmatch(r"\d{10}", f[13]):
        return 2, int(f[13]), app
    g = re.search(r"-(\d{8})", f[13])
    return (1, int(g.group(1)), app) if g else (0, 0, app)


HALVES = (("DAY", "Daytime"), ("NIG", "Nighttime"))


def settle(best):
    """AM: no Unlimited row beside a Daytime or Nighttime one of its facility (docstring). best: {(facility, hours):
    (rank, row)}, the rank beginning with filed()'s value; changed in place."""
    for facility in [k[0] for k in best if k[1] == "Unlimited"]:
        rank, u = best[facility, "Unlimited"]
        later = {h for h in ("Daytime", "Nighttime", "Critical Hours")
                 if (facility, h) in best and best[facility, h][0][0] >= rank[0]}
        if later & {"Daytime", "Nighttime"}:
            del best[facility, "Unlimited"]
            for code, h in HALVES:
                if h not in later:
                    best[facility, h] = rank, u[:5] + [code, h] + u[7:]
        else:
            for h in {"Daytime", "Nighttime", "Critical Hours"} - later:
                best.pop((facility, h), None)


def select(rows, band, dropped):
    """The rows that go in the pack (docstring), sorted; dropped counts the others by reason."""
    fit = []
    for f in rows:
        why = unfit(f, band)
        if why:
            dropped[why] += 1
        else:
            fit.append(f)
    licensed = {f[18] for f in fit if f[9] == "LIC"}
    best = {}
    for f in fit:
        if f[9] == "STA" and f[18] in licensed:
            dropped["STA beside a licence"] += 1
            continue
        g = list(f)
        for i in EMPTY[band]:
            g[i] = ""
        if band == "fm" and quantity(g[16], "") == 0 and quantity(g[17], "") == 0:
            g[16] = g[17] = ""
        rank = (filed(g, band), g)
        key = (int(g[18]), g[6] if band == "am" else "")
        if key in best:
            dropped["another row of the facility"] += 1
        if key not in best or rank > best[key][0]:
            best[key] = rank, g
    if band == "am":
        n = len(best)
        settle(best)
        if len(best) < n:
            dropped["another row of the facility"] += n - len(best)
    return [g for _, g in sorted(best.values(), key=lambda v: (int(v[1][18]), v[1][1], v[1][6] if band == "am" else ""))]


def build(raw, out, built, least=LEAST):
    """The pack of raw's answers written to out; returns the counts."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", built) or datetime.date.fromisoformat(built).isoformat() != built:
        refuse(f"built {built!r}: not a date")
    if os.path.exists(out) and os.listdir(out):
        refuse(f"{out}: not empty")
    report = {"built": built, "rows_read": {}, "rows": {}, "dropped": {}, "facilities": {}, "class": {}}
    tiles = {}
    for band in BANDS:
        rows = [f for b, state, path in answers(raw) if b == band for f in load(path, band, state)]
        dropped = collections.Counter()
        keep = select(rows, band, dropped)
        for f in keep:
            tiles.setdefault(tile(band, *site(f)), []).append("|".join(f) + "\n")
        report["rows_read"][band], report["rows"][band] = len(rows), len(keep)
        report["dropped"][band] = dict(sorted(dropped.items()))
        for name, col in (("facilities", 3), ("class", 7)):
            seen = {(f[18], f[3], f[col]) for f in keep}
            n = collections.Counter(s if name == "facilities" else f"{s} {c}" for _, s, c in seen)
            report[name].update(sorted(n.items()))
    for service, n in least.items():
        if report["facilities"].get(service, 0) < n:
            refuse(f"{report['facilities'].get(service, 0)} {service} stations: under {n}")
    entries = []
    os.makedirs(os.path.join(out, built))
    for name in sorted(tiles):
        body = "".join(tiles[name]).encode("utf-8")
        with open(os.path.join(out, built, name + ".txt"), "wb") as f:
            f.write(body)
        entries.append({"tile": name, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()})
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"format": FORMAT, "built": built, "tiles": entries}, f, separators=(",", ":"))
        f.write("\n")
    check(out)
    report["tiles"], report["bytes"] = len(entries), sum(e["bytes"] for e in entries)
    return report


# ---- check

def manifest(body):
    """A manifest.json, its date and the names and sizes of its tiles tested (they become paths)."""
    if len(body) > MAX_MANIFEST:
        refuse("manifest.json: too big")
    m = json.loads(body)
    if not isinstance(m, dict) or m.get("format") != FORMAT or not isinstance(m.get("tiles"), list) or not m["tiles"] \
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(m.get("built"))):
        refuse("manifest.json: not a pack of this format")
    for e in m["tiles"]:
        g = re.fullmatch(r"(fm|am)_(\d{2})_(\d{2})", str(e.get("tile"))) if isinstance(e, dict) else None
        if not g or int(g.group(2)) >= 18 or int(g.group(3)) >= 36:
            refuse(f"tile {str(e)[:80]}")
        if type(e.get("bytes")) is not int or not 0 < e["bytes"] <= MAX_SHARD[g.group(1)]:
            refuse(f"{e['tile']}: its size")
    return m


def check(out):
    """The pack held against the reader's rules: exactly the manifest's files, their sizes, digests and rows."""
    with open(os.path.join(out, "manifest.json"), "rb") as f:
        m = manifest(f.read(MAX_MANIFEST + 1))
    want, total, hours = {"manifest.json"}, 0, collections.defaultdict(set)
    for e in m["tiles"]:
        name = e["tile"]
        band, rel = name[:2], f"{m['built']}/{name}.txt"
        if rel in want:
            refuse(f"{name}: twice")
        want.add(rel)
        p = os.path.join(out, m["built"], name + ".txt")
        if os.path.islink(p) or not 0 < os.path.getsize(p) <= MAX_SHARD[band]:
            refuse(f"{name}: its size")
        with open(p, "rb") as f:
            body = f.read()
        if len(body) != e.get("bytes") or hashlib.sha256(body).hexdigest() != e.get("sha256"):
            refuse(f"{name}: not the manifest's file")
        rows = split(body, band, name)
        if len(rows) > MAX_ROWS or max(map(len, body.split(b"\n"))) > MAX_LINE:
            refuse(f"{name}: over the reader's limits")
        for f in rows:
            if unfit(f, band) or tile(band, *site(f)) != name:
                refuse(f"{name}: {'|'.join(f)[:80]}: {unfit(f, band) or 'another tile'}")
            if band == "am":
                hours[f[18]].add(f[6])
                if "Unlimited" in hours[f[18]] and hours[f[18]] & {"Daytime", "Nighttime"}:
                    refuse(f"{name}: {f[1]}, facility {f[18]}: Unlimited beside {' and '.join(sorted(hours[f[18]] - {'Unlimited'}))}")
        total += len(rows)
    have = {os.path.relpath(os.path.join(d, f), out).replace(os.sep, "/") for d, _, files in os.walk(out) for f in files}
    if have != want:
        refuse(f"other files than the manifest's: {sorted(have ^ want)[:5]}")
    return m, total


# ---- the site job (tools/radio_fcc_site.sh)

def live(out, url=LIVE):
    """The pack the Pages site serves now, copied to out and checked."""
    if os.path.exists(out) and os.listdir(out):
        refuse(f"{out}: not empty")

    def get(rel, limit):
        with urllib.request.urlopen(urllib.request.Request(f"{url}/{rel}", headers=HEADERS), timeout=60) as r:
            return r.read(limit + 1)

    m = manifest(get("manifest.json", MAX_MANIFEST))
    m.pop("data", None)         # (tools/mirror_data.py names the tile host's copy again)
    os.makedirs(os.path.join(out, m["built"]))
    for e in m["tiles"]:
        rel = f"{m['built']}/{e['tile']}.txt"
        with open(os.path.join(out, rel), "wb") as f:
            f.write(get(rel, e["bytes"]))
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(m, f, separators=(",", ":"))
        f.write("\n")
    return check(out)


def pick(out, packs):
    """out: a copy of the pack built last among those that pass the check, the first named of equals. Returns its path."""
    if os.path.exists(out):
        refuse(f"{out}: there already")
    best = None
    for p in packs:
        try:
            built = check(p)[0]["built"]
        except (Refused, OSError, ValueError) as e:
            print(f"{p}: not this one: {type(e).__name__}: {e}", flush=True)
            continue
        if best is None or built > best[0]:
            best = built, p
    if best is None:
        refuse("no pack passes the check")
    shutil.copytree(best[1], out)
    try:
        check(out)
    except BaseException:
        shutil.rmtree(out)
        raise
    return best[1]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("fetch")
    p.add_argument("raw")
    p = sub.add_parser("build")
    p.add_argument("raw")
    p.add_argument("out")
    p.add_argument("--built", required=True)
    p.add_argument("--report")
    p = sub.add_parser("check")
    p.add_argument("out")
    p = sub.add_parser("live")
    p.add_argument("out")
    p.add_argument("--url", default=LIVE)
    p = sub.add_parser("pick")
    p.add_argument("out")
    p.add_argument("packs", nargs="+")
    p = sub.add_parser("counts")
    p.add_argument("raw")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "fetch":
            fetch(a.raw)
        elif a.cmd == "build":
            text = json.dumps(build(a.raw, a.out, a.built), indent=1)
            print(text)
            if a.report:
                with open(a.report, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
        elif a.cmd == "counts":
            n = {}
            for band, state, path in answers(a.raw):
                with open(path, "rb") as f:
                    n[f"{band}_{state}"] = len(split(f.read(), band, path))
            print(json.dumps({"rows": n}, indent=0))
        elif a.cmd == "pick":
            print(f"radio-fcc: {pick(a.out, a.packs)}")
        else:
            m, n = live(a.out, a.url) if a.cmd == "live" else check(a.out)
            print(f"radio-fcc: built {m['built']}, {len(m['tiles'])} tiles, {n} rows: checked")
    except (Refused, OSError, ValueError, http.client.HTTPException) as e:
        print(f"REFUSED: {type(e).__name__ + ': ' if not isinstance(e, Refused) else ''}{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
