"""tools/cip_ci.py's guard of BNE_ROADZ_HK=off (the one shard of build 201352aeb0de6437 whose Hong Kong measurement
stalls the CI runner), the marker of the omitted section and its note in ATTRIBUTION.txt."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import cip_ci  # noqa: E402

B, R, SHA = '201352aeb0de6437', '2026-12-16.0', '6c6f60b4c2736de4df848bb7e0ec31532964ef70'
PRE = f'cip1/{R}/{B}/'


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = _main(argv) or 0
        except SystemExit as e:
            code = e.code if isinstance(e.code, str) else (e.code or 0)
    return code, out.getvalue(), err.getvalue()


def _main(argv):
    old = sys.argv
    sys.argv = ['cip_ci.py'] + [str(a) for a in argv]
    try:
        return cip_ci.main()
    finally:
        sys.argv = old


def listing(tmp, keys):
    p = os.path.join(tmp, 'listing.txt')
    with open(p, 'w') as f:
        for k in keys:
            f.write(f'2026-12-20 10:00:00        100 {PRE}{k}\n')
    return p


def hkoff(tmp, keys=('pins.json', '_build/cells/4096/0.json'), static=False, **kw):
    a = dict(roadz_hk='off', code_ref_input=SHA, release=R, release_input=R, build=B, build_input=B, format=1, shards=4096, only='3293',
             scope='content', lidar='measure', sha=SHA, dry_run=0)
    a.update(kw)
    argv = ['hkoff'] + (['--static'] if static else [])
    for k, v in a.items():
        argv += ['--' + k.replace('_', '-'), v]
    if not static:
        argv += ['--listing', listing(tmp, keys)]
    return run(*argv)


class GuardTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = self._t.name

    def tearDown(self):
        self._t.cleanup()

    def test_accepts_the_one_shard(self):
        code, _o, err = hkoff(self.tmp)
        self.assertEqual(code, 0, err)
        self.assertIn('accepted', err)

    def test_on_is_a_no_op(self):
        for v in ('on', ''):
            self.assertEqual(hkoff(self.tmp, roadz_hk=v, only='', build_input='', sha='x' * 40, scope='all')[0], 0)

    def test_refuses_anything_else(self):
        for bad, why in ((dict(only='3292'), 'only'), (dict(only='3293 3294'), 'only'), (dict(only=' 3293 '), 'only'),
                         (dict(only=''), 'only'), (dict(build_input=''), 'build input'), (dict(build_input='new'), 'build input'),
                         (dict(build='0123456789abcdef', build_input='0123456789abcdef'), 'build input'),
                         (dict(build='0123456789abcdef'), 'build'),
                         (dict(release='2026-12-17.0'), 'release'), (dict(release_input='latest'), 'release input'),
                         (dict(release_input='pinned'), 'release input'), (dict(shards=2048), 'shards'),
                         (dict(scope='all'), 'scope'), (dict(scope='roads'), 'scope'), (dict(lidar='skip'), 'lidar'),
                         (dict(sha='a' * 40), 'code commit'), (dict(code_ref_input='v1.11.5-beta'), 'code_ref input'),
                         (dict(code_ref_input=''), 'code_ref input'), (dict(dry_run=1), 'dry run'),
                         (dict(roadz_hk='OFF'), 'on or off'), (dict(roadz_hk='yes'), 'on or off'), (dict(format=2), 'format')):
            code, _o, _e = hkoff(self.tmp, **bad)
            self.assertIsInstance(code, str, bad)
            self.assertIn(why, code, bad)
            code, _o, _e = hkoff(self.tmp, static=True, **bad)       # (the same inputs refused before anything is written)
            self.assertIsInstance(code, str, bad)

    def test_static_accepts_the_tuple_without_a_listing(self):
        self.assertEqual(hkoff(self.tmp, static=True)[0], 0)

    def test_refuses_a_filled_in_place_shard(self):
        for keys, why in ((('pins.json', '_build/cells/4096/3293.json'), 'record'),
                          (('pins.json', 'cells.index.json'), 'index')):
            code = hkoff(self.tmp, keys=keys)[0]
            self.assertIsInstance(code, str, keys)
            self.assertIn(why, code)

    def test_a_marker_without_a_record_is_the_retry_path(self):
        self.assertEqual(hkoff(self.tmp, keys=('pins.json', '_build/omitted/4096/3293.json'))[0], 0)

    def test_other_shards_records_are_fine(self):
        self.assertEqual(hkoff(self.tmp, keys=('pins.json', '_build/cells/4096/3292.json', '_build/cells/2048/3293.json'))[0], 0)

    def test_an_empty_or_unread_listing_is_refused(self):
        for keys in ((), ('_build/cells/4096/0.json',)):
            code = hkoff(self.tmp, keys=keys)[0]
            self.assertIsInstance(code, str)
            self.assertIn('pins.json', code)


def record(of=4096, shard=3293):
    return {'shard': shard, 'of': of, 'plan': {'build': B}, 'parts': []}


class MarkerTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = self._t.name
        self.rec = os.path.join(self.tmp, 'stage', 'records', '_build', 'cells', '4096')
        os.makedirs(self.rec)

    def tearDown(self):
        self._t.cleanup()

    def marker(self):
        return run('hkmarker', os.path.join(self.tmp, 'stage'), '--release', R, '--format', 1, '--build', B, '--sha', SHA,
                   '--run', '123')

    def test_marker_for_the_record(self):
        Path(self.rec, '3293.json').write_text(json.dumps(record()))
        code, out, err = self.marker()
        self.assertEqual(code, 0, err)
        m = json.loads(Path(self.tmp, 'stage', 'records', '_build', 'omitted', '4096', '3293.json').read_text())
        self.assertEqual((m['build'], m['section'], m['roadz_hk'], m['shard'], m['of']), (B, 'z:hk3', 'off', 3293, 4096))

    def test_marker_refuses_another_shard_or_nothing(self):
        Path(self.rec, '3294.json').write_text(json.dumps(record(shard=3294)))
        self.assertIsInstance(self.marker()[0], str)
        os.remove(os.path.join(self.rec, '3294.json'))
        self.assertIsInstance(self.marker()[0], str)

    def test_the_artifact_cannot_carry_a_marker(self):
        d = os.path.join(self.tmp, 'in', '_build', 'omitted', '4096')
        os.makedirs(d)
        Path(d, '3293.json').write_text('{}')
        code, _o, err = run('check', os.path.join(self.tmp, 'in'), os.path.join(self.tmp, 'st'), '--release', R,
                            '--format', 1, '--build', B)
        self.assertEqual(code, 1)
        self.assertIn('not a part or record', err)

    def test_note_in_attribution(self):
        Path(self.rec, '3293.json').write_text(json.dumps(record()))
        self.marker()
        pub = os.path.join(self.tmp, 'pub')
        os.makedirs(pub)
        Path(pub, 'ATTRIBUTION.txt').write_text('Overture etc.\n')
        summ = os.path.join(self.tmp, 'sum.md')
        mk = os.path.join(self.tmp, 'stage', 'records', '_build', 'omitted')
        rr = os.path.join(self.tmp, 'stage', 'records')
        code, out, err = run('omitted', pub, mk, '--release', R, '--format', 1, '--build', B, '--summary', summ, '--records', rr)
        self.assertEqual(code, 0, err)
        txt = Path(pub, 'ATTRIBUTION.txt').read_text()
        self.assertTrue(txt.startswith('Overture etc.\n'))
        self.assertIn('shard 3293 of 4096: z:hk3', txt)
        self.assertIn('OMITTED: shard 3293 of 4096', Path(summ).read_text())

    def test_no_markers_no_change(self):
        pub = os.path.join(self.tmp, 'pub')
        os.makedirs(pub)
        Path(pub, 'ATTRIBUTION.txt').write_text('x\n')
        empty = os.path.join(self.tmp, 'none')
        os.makedirs(empty)
        self.assertEqual(run('omitted', pub, empty, '--release', R, '--format', 1, '--build', B)[0], 0)
        self.assertEqual(Path(pub, 'ATTRIBUTION.txt').read_text(), 'x\n')

    def test_marker_names_its_record(self):
        Path(self.rec, '3293.json').write_text(json.dumps(record()))
        self.marker()
        pub = os.path.join(self.tmp, 'pub')
        os.makedirs(pub)
        Path(pub, 'ATTRIBUTION.txt').write_text('x\n')
        mk = os.path.join(self.tmp, 'stage', 'records', '_build', 'omitted')
        other = os.path.join(self.tmp, 'bucket', '_build', 'cells', '4096')      # (the bucket's record: another build of the shard)
        os.makedirs(other)
        Path(other, '3293.json').write_text(json.dumps(dict(record(), parts=[{'file': 'other'}])))
        for recs in (os.path.join(self.tmp, 'bucket'), os.path.join(self.tmp, 'nothing')):
            code, out, err = run('omitted', pub, mk, '--release', R, '--format', 1, '--build', B, '--records', recs)
            self.assertEqual(code, 0, err)
            self.assertIn('ignored', out)
        self.assertEqual(Path(pub, 'ATTRIBUTION.txt').read_text(), 'x\n')

    def test_check_then_marker_then_note(self):
        # the whole path on a record that `check` accepts (no parts): check -> stage -> hkmarker -> omitted
        inp = os.path.join(self.tmp, 'in', '_build', 'cells', '4096')
        os.makedirs(inp)
        rec = dict(record(), plan={'build': B, 'inputs': {'code': {'overture': R, 'cip': [1]}}})
        Path(inp, '3293.json').write_text(json.dumps(rec))
        st = os.path.join(self.tmp, 'st')
        self.assertEqual(run('check', os.path.join(self.tmp, 'in'), st, '--release', R, '--format', 1, '--build', B)[0], 0)
        self.assertEqual(run('hkmarker', st, '--release', R, '--format', 1, '--build', B, '--sha', SHA, '--run', '9')[0], 0)
        pub = os.path.join(self.tmp, 'pub')
        os.makedirs(pub)
        Path(pub, 'ATTRIBUTION.txt').write_text('a\n')
        code, out, err = run('omitted', pub, os.path.join(st, 'records', '_build', 'omitted'), '--release', R, '--format', 1,
                             '--build', B, '--records', os.path.join(st, 'records'))
        self.assertEqual(code, 0, err)
        self.assertIn('shard 3293 of 4096: z:hk3', Path(pub, 'ATTRIBUTION.txt').read_text())

    def test_marker_of_another_build_is_refused(self):
        d = os.path.join(self.tmp, 'mk', '4096')
        os.makedirs(d)
        Path(d, '3293.json').write_text(json.dumps({'format': 1, 'build': '0' * 16, 'release': R, 'shard': 3293, 'of': 4096,
                                                    'section': 'z:hk3', 'roadz_hk': 'off'}))
        pub = os.path.join(self.tmp, 'pub')
        os.makedirs(pub)
        Path(pub, 'ATTRIBUTION.txt').write_text('x\n')
        code = run('omitted', pub, os.path.join(self.tmp, 'mk'), '--release', R, '--format', 1, '--build', B)[0]
        self.assertIsInstance(code, str)
        self.assertIn('another build', code)

    def test_plan_ignores_markers(self):
        lst = listing(self.tmp, ['pins.json', '_build/omitted/4096/3293.json'])
        code, out, _e = run('plan', '--release', R, '--format', 1, '--build', B, '--shards', 4096, '--jobs', 5, '--only', '3293',
                            '--listing', lst)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['entries'], [{'id': 'cells-000', 'shards': '3293'}])


if __name__ == '__main__':
    unittest.main()
