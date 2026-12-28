"""Exercise the isolated publishing check without credentials."""
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cip_updates_ci as ci


class Publication(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        old, new = "1"*16, "2"*16
        ids = ["2026-11-18.0", old, "2026-12-16.0", new]
        self.args = (self.root, *ids, (10, 20, 11, 20))
        patch = struct.pack("<4sHH8s8s", b"BCD1", 10, 20, bytes.fromhex(old), bytes.fromhex(new))
        patch += bytes(64) + b"BCIP\x01\x00" + bytes(16)
        self.part = self.root / "p0.bin"
        self.part.write_bytes(patch)
        self.row = [10, 20, 0, 0, len(patch), hashlib.sha256(patch).hexdigest()]
        self.doc = dict(identity=["BCD1", *ids], cells=[self.row])
        self.index = self.root / "index.json"

    def check(self):
        self.index.write_text(json.dumps(self.doc))
        return ci.check(*self.args)

    def test_pin(self):
        self.assertEqual(self.check(), hashlib.sha256(self.index.read_bytes()).hexdigest())

    def test_extra_file(self):
        (self.root / "p1.bin").touch()
        with self.assertRaises(ValueError):
            self.check()

    def test_trailing_bytes(self):
        self.part.write_bytes(self.part.read_bytes() + b"x")
        with self.assertRaises(ValueError):
            self.check()

    def test_row_and_header(self):
        for i, invalid in enumerate((11, 21, -1, 1, True, "0"*64)):
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.doc["cells"] = [self.row[:i] + [invalid] + self.row[i+1:]]
                self.check()

    def test_identity(self):
        self.doc["identity"][1] = "2026-11-18.1"
        with self.assertRaises(ValueError):
            self.check()
