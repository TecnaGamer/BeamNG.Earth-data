#!/usr/bin/env python3
"""build_s2c_packs.py's memory: a tile's looks taken in pieces and a few scenes at a time give the same composite;
and scenes whose files are gone from the bucket.
Needs numpy and Pillow (tools/s2c_pins.json); no network. python3 tests/test_s2c_build.py"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import build_s2c_packs as b  # noqa: E402


class Cog:
    """A made-up COG: finish() gives its array's window."""

    def __init__(self, a):
        self.a = a

    def finish(self, h):
        return self.a[h[0]:h[1], h[2]:h[3]]


class S2cMemoryTest(unittest.TestCase):
    def looks(self, count, n):
        rng = np.random.default_rng(7)
        return (rng.integers(0, 6000, size=(count, n, 3)).astype(np.uint16),
                rng.choice(np.array([0, 0, 1, 2, 2, 3], np.uint8), size=(count, n)))

    def test_the_composite_in_pieces(self):
        for count in (3, 40):
            refl, flags = self.looks(count, 70000)
            v, ok = b.composite(refl, flags)
            chunk, b.COMPOSITE_CHUNK = b.COMPOSITE_CHUNK, 1 << 14
            try:
                v1, ok1 = b.composite_tile(refl, flags)
            finally:
                b.COMPOSITE_CHUNK = chunk
            self.assertTrue(np.array_equal(v, v1) and np.array_equal(ok, ok1))

    def test_scenes_a_few_at_a_time_and_resampled_in_pieces(self):
        x, y = b.pack_grid(14, 1090, 705)
        x, y = x[:300], y[:300]
        E, N = b._nodes_utm(x, y, 32, False)
        unit = 10 * b.NODE_PX * b.NODE_PX * 1000
        cols, rows = (E - E.min()) * 64 // unit + 6400, (N.max() - N) * 64 // unit + 6400
        geo = b.TileGeo(rows, cols, np.ones(cols.shape, bool), None)
        rng = np.random.default_rng(3)
        bands = [[Cog(rng.integers(0, 9000, size=(700, 700)).astype(np.uint16)) for _ in range(3)]
                 + [Cog(rng.integers(0, 12, size=(500, 500)).astype(np.uint8))] for _ in range(40)]
        w, s = (geo.R0, geo.R1, geo.C0, geo.C1), (geo.S0, geo.S1, geo.T0, geo.T1)
        under, most = [0], [0]

        def start(i, g):
            under[0] += 1
            most[0] = max(most[0], under[0])
            return bands[i], [w, w, w, s]
        real, finish, chunk = b.start_scene, b.finish_scene, b.SCENE_CHUNK

        def done(*a):
            under[0] -= 1
            return finish(*a)
        want = [finish(start(i, geo), geo) for i in range(40)]
        under[0] = most[0] = 0
        try:
            b.start_scene, b.finish_scene, b.SCENE_CHUNK = start, done, 7000
            refl, flags = b.tile_stack(list(range(40)), geo)
        finally:
            b.start_scene, b.finish_scene, b.SCENE_CHUNK = real, finish, chunk
        for i in range(40):
            self.assertTrue(np.array_equal(refl[i], want[i][0]) and np.array_equal(flags[i], want[i][1]), i)
        self.assertLessEqual(most[0], b.SCENES_AHEAD)

    def test_a_pack_asks_for_its_largest_tile(self):
        x, y = b.pack_grid(14, 1090, 705, b.SHARP_MARGIN)
        few = {"MGRS-32UPU": {"scenes": [{"id": "a"}] * 14}}
        many = {"MGRS-32UPU": {"scenes": [{"id": "a"}] * 120}}
        self.assertEqual(b.pack_mb(x, y, {}), 0)
        self.assertLess(b.pack_mb(x, y, few), b.pack_mb(x, y, many))
        self.assertLess(b.pack_mb(x, y, many), b.PACK_MB + 120 * 2100 * 2100 * 7 / 1e6)


class S2cMissingFilesTest(unittest.TestCase):
    def setUp(self):
        self.real = {k: getattr(b, k) for k in ("stac_all", "get_range", "build_shard", "tiles_for_shard")}

    def tearDown(self):
        for k, v in self.real.items():
            setattr(b, k, v)

    def item(self, day, cloud):
        return {"id": f"S2B_T58UFF_202508{day:02d}T235614_L2A", "properties": {
            "datetime": f"2025-08-{day:02d}T23:56:14Z", "eo:cloud_cover": cloud, "s2:nodata_pixel_percentage": 0,
            "s2:product_uri": f"S2B_MSIL2A_202508{day:02d}T235614_N0511_R116_T58UFF.SAFE",
            "s2:processing_baseline": "05.11", "proj:epsg": 32658}}

    def scenes(self, gone):
        """The scenes chosen of 30 items (the clearer the earlier in August) when the files in gone are missing."""
        b.stac_all = lambda body: [self.item(d, d) for d in range(1, 31)]
        b.get_range = lambda host, path, a, z: None if any(g in path for g in gone) else b"I"
        return [s["id"] for s in b.tile_scenes("MGRS-58UFF")["scenes"]]

    def test_a_scene_without_files_gives_its_place_to_the_next(self):
        every = self.scenes(())
        self.assertGreater(len(every), 2)
        self.assertEqual(every[1], self.item(2, 2)["id"])
        for gone in ("20250802T235614_L2A/", "20250802T235614_L2A/B02.tif", "20250802T235614_L2A/SCL.tif"):
            got = self.scenes((gone,))
            self.assertEqual(got[:len(every) - 1], every[:1] + every[2:], gone)
            self.assertEqual(len(got), len(every), gone)

    def test_a_shard_with_a_missing_file_does_not_stop_the_others(self):
        asked = []

        def build(out, x, y, *a, **k):
            asked.append((x, y))
            if (x, y) == (246, 82):
                raise FileNotFoundError("/a/B04.tif")
        b.build_shard = build
        argv, sys.argv = sys.argv, ["x", "/nowhere", "--shards", "221,81 246,82 34,84", "--workers", "1"]
        try:
            self.assertEqual(b.main(), 1)
        finally:
            sys.argv = argv
        self.assertEqual(asked, [(221, 81), (246, 82), (34, 84)])


if __name__ == "__main__":
    unittest.main()
