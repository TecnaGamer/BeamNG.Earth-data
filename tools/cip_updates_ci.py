"""Validate a BCD1 artifact before publication. No project imports or extraction."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct


def require(ok, what):
    if not ok:
        raise ValueError(what)


def check(root, old_release, old, release, build, box):
    for r in (old_release, release):
        require(re.fullmatch(r"20[2-9]\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\.\d{1,2}", r), "release")
    for b in (old, build):
        require(re.fullmatch("[a-f0-9]{16}", b), "build")
    require(old != build, "same build")
    x0, y0, x1, y1 = box
    require(0 <= x0 <= x1 < 16384 and 0 <= y0 <= y1 < 16384 and (x1-x0+1)*(y1-y0+1) <= 16384, "box")
    require(not root.is_symlink() and all(p.is_file() and not p.is_symlink() for p in root.iterdir()), "non-file")
    index = root / "index.json"
    require(index.stat().st_size <= 2 << 20, "index size")
    data = index.read_bytes()
    doc = json.loads(data)
    require(set(doc) == {"identity", "cells"} and doc["identity"] == ["BCD1", old_release, old, release, build],
            "identity")
    rows = doc["cells"]
    require(isinstance(rows, list) and 0 < len(rows) <= 16384, "count")
    seen = set()
    part, pos, content = -1, 0, b""
    for x, y, p, at, n, digest in rows:
        require(all(type(i) is int for i in (x, y, p, at, n)), "types")
        require(x0 <= x <= x1 and y0 <= y <= y1 and (x, y) not in seen, "cell")
        seen.add((x, y))
        if p != part:
            require(p == part+1 and pos == len(content), "part order")
            path = root / f"p{p}.bin"
            require(path.stat().st_size <= 32 << 20, "part size")
            part, pos, content = p, 0, path.read_bytes()
        require(part >= 0 and pos == at and 88 < n <= 8 << 20 and pos+n <= len(content), "range")
        patch = content[pos:pos+n]
        require(hashlib.sha256(patch).hexdigest() == digest, "digest")
        require(patch[:24] == struct.pack("<4sHH8s8s", b"BCD1", x, y, bytes.fromhex(old), bytes.fromhex(build))
                and patch[88:94] == b"BCIP\x01\x00", "patch identity")
        pos += n
    require(pos == len(content) and len(list(root.iterdir())) == part+2, "unexpected bytes or files")
    return hashlib.sha256(data).hexdigest()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--old", nargs=2, required=True)
    p.add_argument("--new", nargs=2, required=True)
    p.add_argument("--box", nargs=4, type=int, required=True)
    args = p.parse_args()
    print(check(args.root, *args.old, *args.new, args.box))
