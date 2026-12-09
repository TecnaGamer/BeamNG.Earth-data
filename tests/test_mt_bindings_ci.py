import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
import mt_bindings_ci as ci

SC, MT = 'data.source.coop', 'download.mapterhorn.com'
GB = 10 ** 9
LIST = {'version': '0.0.13', 'items': [
    {'name': 'planet.pmtiles', 'md5sum': 'f' * 32, 'size': 10 ** 12, 'min_zoom': 0, 'max_zoom': 12},
    {'name': '6-18-24.pmtiles', 'md5sum': 'a' * 32, 'size': 67 * GB, 'min_zoom': 13, 'max_zoom': 16},
    {'name': '6-10-25.pmtiles', 'md5sum': 'b' * 32, 'size': 40 * GB, 'min_zoom': 13, 'max_zoom': 16},
    {'name': '6-12-24.pmtiles', 'md5sum': 'c' * 32, 'size': 138 * GB, 'min_zoom': 13, 'max_zoom': 16},
    {'name': '6-0-20.pmtiles', 'md5sum': 'd' * 32, 'size': 299, 'min_zoom': 13, 'max_zoom': 13},
]}
SIZE = {'6-18-24.pmtiles': 67 * GB, '6-10-25.pmtiles': 40 * GB, '6-12-24.pmtiles': 138 * GB, '6-0-20.pmtiles': 299}
MD5 = {'6-18-24.pmtiles': 'a' * 32, '6-10-25.pmtiles': 'b' * 32, '6-12-24.pmtiles': 'c' * 32, '6-0-20.pmtiles': 'd' * 32}
WORKFLOW = (REPO / '.github' / 'workflows' / 'mt-bindings.yml').read_text(encoding='utf-8')
PIN_SHA = '1e5af76867fb1a3d4a582fc4e0fa4df337561598'


def entry(md5, size, **mirrors):
    return {'md5': md5, 'size': size, 'mirrors': mirrors}


def good_entry(name, **mirrors):
    return entry(MD5[name], SIZE[name], **(mirrors or {SC: f'"{name[:7]}-1"'}))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.list = self.write('urls.json', LIST)
        self.md5 = hashlib.md5(Path(self.list).read_bytes()).hexdigest()

    def tearDown(self):
        self.tmp.cleanup()

    def L(self):
        return ['--list', self.list, '--list-md5', self.md5]

    def write(self, rel, doc):
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding='utf-8')
        return str(p)

    def run_ci(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        old = sys.argv
        sys.argv = ['mt_bindings_ci.py', *argv]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    status = ci.main() or 0
                except SystemExit as e:
                    status = e.code if isinstance(e.code, int) else 1
                    err.write(str(e.code))
        finally:
            sys.argv = old
        return status, out.getvalue(), err.getvalue()


# --- the pinned inputs ----------------------------------------------------------------------------------------------
class PinTest(Base):
    def test_vendored_list_is_the_pinned_bytes(self):
        self.assertEqual(ci.LIST_MD5, '7ff7e651cedb321df843074a37d3eafa')
        self.assertEqual(hashlib.md5(Path(ci.LIST_PATH).read_bytes()).hexdigest(), ci.LIST_MD5)
        version, arcs = ci.read_list(ci.LIST_PATH, ci.LIST_MD5)
        self.assertEqual((version, len(arcs)), ('0.0.13', 458))

    def test_list_with_other_bytes_refused(self):
        st, _, err = self.run_ci('check', self.write('a.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-0-20.pmtiles': good_entry('6-0-20.pmtiles')}}), '--list', self.list, '--list-md5', '0' * 32)
        self.assertNotEqual(st, 0)
        self.assertIn('MD5', err)

    def test_workflow_pins_and_no_publish_path(self):
        self.assertNotIn('secrets.', WORKFLOW)
        self.assertNotRegex(WORKFLOW, r'\baws\b')
        self.assertNotIn('R2_', WORKFLOW)
        self.assertNotIn('download_urls.json', WORKFLOW.replace('mt/download_urls-0.0.13.json', ''))
        self.assertNotIn('code_ref', WORKFLOW)
        self.assertNotIn('merge-multiple: true', WORKFLOW)
        self.assertNotIn('overwrite: true', WORKFLOW)
        self.assertNotRegex(WORKFLOW, r'\btail\b')
        self.assertIn(f'CODE_SHA: {PIN_SHA}', WORKFLOW)
        self.assertIn('LIST_MD5: 7ff7e651cedb321df843074a37d3eafa', WORKFLOW)
        self.assertIn('LIST: mt/download_urls-0.0.13.json', WORKFLOW)
        # (every artifact name carries the attempt: a rerun never collides with, or overwrites, an earlier one)
        names = re.findall(r'^[ ]+name: (.+)$', WORKFLOW, re.M)
        self.assertTrue(any(n.startswith('mtb-') for n in names))
        for name in names:
            if name.startswith(('mt-', 'mtb-')):
                self.assertIn('${{ github.run_attempt }}', name, name)

    def test_workflow_merge_only_after_every_build(self):
        self.assertIn("needs.build.result == 'success'", WORKFLOW)
        self.assertIn('"pillow==', WORKFLOW)
        self.assertIn('--ahead 4', WORKFLOW)
        self.assertIn('--heads prev parts', WORKFLOW)

    def test_workflow_defaults_for_the_full_run(self):
        m = re.search(r'jobs:\n\s+description: [^\n]*\n\s+default: "(\d+)"', WORKFLOW)
        self.assertEqual(m.group(1), '12')
        m = re.search(r'max_gb:\n\s+description: [^\n]*\n\s+default: "(\d+)"', WORKFLOW)
        self.assertEqual(m.group(1), '0')
        m = re.search(r'names:\n\s+description: [^\n]*\n\s+required: true', WORKFLOW)
        self.assertIsNotNone(m)

    def test_vendored_builder_names_its_origin(self):
        src = (REPO / 'tools' / 'build_mt_bindings.py').read_text(encoding='utf-8')
        self.assertIn(PIN_SHA, src)


class EscTest(unittest.TestCase):
    def test_remote_text_cannot_issue_workflow_commands(self):
        for s in ('::error::x', 'a\n::add-mask::b', '\x1b[31m', '‮', 'x' * 1000):
            e = ci.esc(s)
            self.assertNotIn('::', e)
            self.assertNotIn('\n', e)
            self.assertTrue(e.isascii() and e.isprintable(), e)
            self.assertLessEqual(len(e), 260)


# --- check ----------------------------------------------------------------------------------------------------------
class CheckTest(Base):
    def good(self):
        return {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-18-24.pmtiles': entry('a' * 32, 67 * GB, **{SC: '"7d95-8049"', MT: '"0d3a-504"'}),
            '6-0-20.pmtiles': entry('d' * 32, 299, **{SC: '"' + 'd' * 32 + '"'})}}

    def check(self, doc, *extra):
        return self.run_ci('check', self.write('a.json', doc), *self.L(), *extra)[0]

    def test_good(self):
        self.assertEqual(self.check(self.good()), 0)

    def test_bad(self):
        cases = {
            'md5': lambda d: d['archives']['6-18-24.pmtiles'].update(md5='e' * 32),
            'size': lambda d: d['archives']['6-18-24.pmtiles'].update(size=1),
            'size as text': lambda d: d['archives']['6-18-24.pmtiles'].update(size=str(67 * GB)),
            'weak etag': lambda d: d['archives']['6-18-24.pmtiles']['mirrors'].update({SC: 'W/"x"'}),
            'unquoted etag': lambda d: d['archives']['6-18-24.pmtiles']['mirrors'].update({SC: 'abc'}),
            'long etag': lambda d: d['archives']['6-18-24.pmtiles']['mirrors'].update({SC: '"' + 'x' * 127 + '"'}),
            'unknown host': lambda d: d['archives']['6-18-24.pmtiles']['mirrors'].update({'evil.example': '"x"'}),
            'no mirrors': lambda d: d['archives']['6-18-24.pmtiles'].update(mirrors={}),
            'extra entry key': lambda d: d['archives']['6-18-24.pmtiles'].update(url='x'),
            'not listed': lambda d: d['archives'].update({'6-1-1.pmtiles': entry('a' * 32, 1, **{SC: '"y"'})}),
            'planet': lambda d: d['archives'].update({'planet.pmtiles': entry('f' * 32, 10 ** 12, **{SC: '"y"'})}),
            'same etag twice': lambda d: d['archives']['6-0-20.pmtiles']['mirrors'].update({SC: '"7d95-8049"'}),
            'extra top key': lambda d: d.update(note='x'),
            'other list': lambda d: d.update(list_version='0.0.12'),
            'format': lambda d: d.update(format=2),
            'empty (a withdrawal)': lambda d: d.update(archives={}),
        }
        for what, fn in cases.items():
            d = self.good()
            fn(d)
            self.assertNotEqual(self.check(d), 0, what)

    def test_duplicate_key(self):
        s = json.dumps(self.good())
        s = s.replace('"archives": {', '"archives": {"6-0-20.pmtiles": {"md5": "%s", "size": 299, "mirrors": {"%s": '
                      '"\\"x\\""}}, ' % ('d' * 32, SC), 1)
        self.assertNotEqual(self.check(s), 0)

    def test_client_cap_1_mib(self):
        self.assertEqual(ci.MAX_FILE, 1 << 20)
        s = json.dumps(self.good())
        self.assertNotEqual(self.check(s[:-1] + ' ' * (1 << 20) + '}'), 0)

    def test_additive_against_base(self):
        base = self.write('base.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-0-20.pmtiles': entry('d' * 32, 299, **{SC: '"' + 'd' * 32 + '"'})}})
        self.assertEqual(self.check(self.good(), '--base', base), 0)
        d = self.good()
        del d['archives']['6-0-20.pmtiles']
        self.assertNotEqual(self.check(d, '--base', base), 0)               # (removed)
        d = self.good()
        d['archives']['6-0-20.pmtiles']['mirrors'][MT] = '"zz"'
        self.assertNotEqual(self.check(d, '--base', base), 0)               # (changed)


# --- merge ----------------------------------------------------------------------------------------------------------
def part(name, md5=None, size=None, version='0.0.13', **mirrors):
    md5 = MD5.get(name, 'a' * 32) if md5 is None else md5
    size = SIZE.get(name, 1) if size is None else size
    return {'format': 1, 'list_version': version, 'archives': {name: entry(md5, size, **mirrors)} if mirrors else {}}


class MergeTest(Base):
    PLAN = {'entries': [{'id': '00', 'names': '6-18-24.pmtiles', 'gb': 67.0},
                        {'id': '01', 'names': '6-10-25.pmtiles', 'gb': 40.0}],
            'hosts': SC, 'list_version': '0.0.13'}

    def setUp(self):
        super().setUp()
        self.plan = self.write('plan.json', self.PLAN)
        self.base = self.write('base.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-0-20.pmtiles': entry('d' * 32, 299, **{SC: '"' + 'd' * 32 + '"', MT: '"m-1"'})}})

    def put(self, shard, name, doc, attempt=1):
        return self.write(f'in/mtb-{shard}-a{attempt}/{name}', doc)

    def good_parts(self):
        self.put('00', '6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"n-1"'}))
        self.put('00', '6-18-24.pmtiles.log', 'hashed')
        self.put('01', '6-10-25.pmtiles.json', part('6-10-25.pmtiles', **{SC: '"n-2"'}))

    def merge(self, *extra, base=True, heads=None):
        out = str(self.d / 'out' / 'archives.json')
        argv = ['merge', str(self.d / 'in'), *self.L(), '--plan', self.plan, '--out', out, *extra]
        if base:
            argv += ['--base', self.base]
        if heads is not None:
            argv.append('--heads')
        with mock.patch.object(ci, '_head_ok', heads or (lambda *c: None)):
            st, so, se = self.run_ci(*argv)
        return st, (json.loads(Path(out).read_text()) if os.path.exists(out) else None), se

    def test_merge_adds_and_keeps_base(self):
        self.good_parts()
        st, doc, se = self.merge(heads=lambda *c: None)
        self.assertEqual(st, 0, se)
        self.assertEqual(sorted(doc['archives']), ['6-0-20.pmtiles', '6-10-25.pmtiles', '6-18-24.pmtiles'])
        self.assertEqual(doc['archives']['6-0-20.pmtiles']['mirrors'], {SC: '"' + 'd' * 32 + '"', MT: '"m-1"'})
        self.assertEqual(doc['archives']['6-18-24.pmtiles']['mirrors'], {SC: '"n-1"'})
        out = str(self.d / 'out' / 'archives.json')
        self.assertEqual(self.run_ci('check', out, *self.L(), '--base', self.base)[0], 0)

    def test_latest_attempt_of_a_shard_wins(self):
        self.good_parts()
        self.put('01', '6-10-25.pmtiles.json', part('6-10-25.pmtiles', **{SC: '"n-3"'}), attempt=2)
        st, doc, se = self.merge()
        self.assertEqual(st, 0, se)
        self.assertEqual(doc['archives']['6-10-25.pmtiles']['mirrors'], {SC: '"n-3"'})

    def test_failed_head_fails_the_run(self):
        self.good_parts()
        st, doc, se = self.merge(heads=lambda n, h, t, s: f'{n} {h}: HEAD failed' if n == '6-18-24.pmtiles' else None)
        self.assertNotEqual(st, 0)
        self.assertIsNone(doc)

    def test_every_head_failed_fails_the_run(self):
        self.good_parts()
        st, doc, _ = self.merge(heads=lambda *c: 'HEAD failed')
        self.assertNotEqual(st, 0)
        self.assertIsNone(doc)

    def test_incomplete_against_the_plan_fails(self):
        cases = {
            'shard missing': lambda: self.put('00', '6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"n-1"'})),
            'archive not bound': lambda: (self.good_parts(), self.put(
                '01', '6-10-25.pmtiles.json', part('6-10-25.pmtiles'), attempt=2)),
            'part missing in its shard': lambda: (self.good_parts(), os.remove(self.d / 'in/mtb-01-a1/6-10-25.pmtiles.json'),
                                                  self.put('01', '6-10-25.pmtiles.log', 'Changed')),
            'archive in the wrong shard': lambda: (self.good_parts(), self.put(
                '00', '6-10-25.pmtiles.json', part('6-10-25.pmtiles', **{SC: '"n-2"'}))),
            'not in the plan': lambda: (self.good_parts(), self.put(
                '01', '6-12-24.pmtiles.json', part('6-12-24.pmtiles', **{SC: '"n-4"'}))),
            'shard not in the plan': lambda: (self.good_parts(), self.put(
                '07', '6-12-24.pmtiles.json', part('6-12-24.pmtiles', **{SC: '"n-4"'}))),
            'stray artifact': lambda: (self.good_parts(), self.write('in/archives/x.json', '{}')),
            'mirror not asked': lambda: (self.put('00', '6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{
                SC: '"n-1"', MT: '"n-9"'})), self.put('01', '6-10-25.pmtiles.json',
                                                     part('6-10-25.pmtiles', **{SC: '"n-2"'}))),
            'nothing at all': lambda: (self.d / 'in').mkdir(),
        }
        for what, fn in cases.items():
            with self.subTest(what):
                self.reset()
                fn()
                st, doc, _ = self.merge()
                self.assertNotEqual(st, 0, what)
                self.assertIsNone(doc, what)

    def reset(self):
        import shutil
        shutil.rmtree(self.d / 'in', ignore_errors=True)
        shutil.rmtree(self.d / 'out', ignore_errors=True)

    def test_rejected_parts(self):
        cases = {
            'another archive': ('6-18-24.pmtiles.json', part('6-10-25.pmtiles', **{SC: '"x-1"'})),
            'wrong md5': ('6-18-24.pmtiles.json', part('6-18-24.pmtiles', 'e' * 32, **{SC: '"x"'})),
            'other list': ('6-18-24.pmtiles.json', part('6-18-24.pmtiles', version='0.0.12', **{SC: '"x"'})),
            'weak etag': ('6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: 'W/"x"'})),
            'stray file': ('run1.py', 'print(1)'),
            'tmp file': ('6-18-24.pmtiles.json.tmp', '{}'),
            'nested': ('sub/6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"x"'})),
        }
        for what, (rel, doc) in cases.items():
            with self.subTest(what):
                self.reset()
                self.put('01', '6-10-25.pmtiles.json', part('6-10-25.pmtiles', **{SC: '"n-2"'}))
                self.put('00', '6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"n-1"'}))
                self.put('00', rel, doc)
                st, out, _ = self.merge()
                self.assertNotEqual(st, 0, what)
                self.assertIsNone(out, what)

    def test_link_rejected(self):
        self.good_parts()
        real = self.write('elsewhere.json', part('6-18-24.pmtiles', **{SC: '"x"'}))
        os.remove(self.d / 'in/mtb-00-a1/6-18-24.pmtiles.json')
        os.symlink(real, self.d / 'in/mtb-00-a1/6-18-24.pmtiles.json')
        st, out, _ = self.merge()
        self.assertNotEqual(st, 0)
        self.assertIsNone(out)

    def test_additive_gate(self):
        # (a base entry the pinned list does not hold: the output could not keep it, so the run stops)
        self.good_parts()
        stale = self.write('stale.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-0-20.pmtiles': entry('d' * 32, 299, **{SC: '"d-1"'}),
            '6-12-24.pmtiles': entry('0' * 32, 138 * GB, **{SC: '"stale-1"'})}})
        self.base = stale
        st, doc, _ = self.merge()
        self.assertNotEqual(st, 0)
        self.assertIsNone(doc)
        # (a part for an archive the base binds: its entry would change)
        self.base = self.write('b2.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-18-24.pmtiles': entry('a' * 32, 67 * GB, **{MT: '"m-1"'})}})
        st, doc, _ = self.merge()
        self.assertNotEqual(st, 0)
        self.assertIsNone(doc)

    def test_same_etag_as_a_base_entry_refused(self):
        self.put('00', '6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"' + 'd' * 32 + '"'}))
        self.put('01', '6-10-25.pmtiles.json', part('6-10-25.pmtiles', **{SC: '"n-2"'}))
        st, doc, _ = self.merge()
        self.assertNotEqual(st, 0)
        self.assertIsNone(doc)

    def test_no_base_is_a_creation(self):
        self.good_parts()
        st, doc, se = self.merge(base=False)
        self.assertEqual(st, 0, se)
        self.assertEqual(len(doc['archives']), 2)

    def test_over_the_cap_refused(self):
        self.good_parts()
        with mock.patch.object(ci, 'MAX_FILE', 300):
            st, doc, _ = self.merge(base=False)
        self.assertNotEqual(st, 0)
        self.assertIsNone(doc)


class HeadTest(unittest.TestCase):
    def test_head_errors_escaped(self):
        class R:
            headers = {'ETag': '"x"\n::error::pwn', 'Content-Length': '1'}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.object(ci.urllib.request, 'urlopen', lambda *a, **k: R()):
            r = ci._head_ok('6-0-20.pmtiles', SC, '"y"', 1)
        self.assertIsNotNone(r)
        self.assertNotIn('::', r)
        self.assertNotIn('\n', r)


# --- the build job's carry and shard check -------------------------------------------------------------------------
class ShardTest(MergeTest):
    def test_carry_keeps_validated_parts(self):
        self.write('prev/mtb-00-a1/6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"n-1"'}))
        self.write('prev/mtb-01-a1/6-10-25.pmtiles.json', part('6-10-25.pmtiles', **{SC: '"n-2"'}))   # (other shard)
        parts = self.d / 'parts'
        st, so, se = self.run_ci('carry', *self.L(), '--plan', self.plan, '--shard', '00', str(self.d / 'prev'),
                                 str(parts))
        self.assertEqual(st, 0, se)
        self.assertEqual(so.split(), [])                                   # (nothing left to hash)
        self.assertTrue((parts / '6-18-24.pmtiles.json').exists())
        self.assertFalse((parts / '6-10-25.pmtiles.json').exists())

    def test_carry_newest_attempt_and_head_recheck(self):
        self.write('prev/mtb-00-a2/6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"new"'}))
        self.write('prev/mtb-00-a10/6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"newest"'}))
        argv = ['carry', *self.L(), '--plan', self.plan, '--shard', '00', '--heads', str(self.d / 'prev')]
        with mock.patch.object(ci, '_head_ok', lambda *c: None):
            st, so, _ = self.run_ci(*argv, str(self.d / 'p1'))
        self.assertEqual((st, so.split()), (0, []))
        self.assertIn('newest', (self.d / 'p1' / '6-18-24.pmtiles.json').read_text())
        with mock.patch.object(ci, '_head_ok', lambda *c: 'HEAD gives another ETag'):
            st, so, _ = self.run_ci(*argv, str(self.d / 'p2'))
        self.assertEqual((st, so.split()), (0, ['6-18-24.pmtiles']))         # (stale: hashed again)
        self.assertFalse((self.d / 'p2' / '6-18-24.pmtiles.json').exists())

    def test_carry_drops_bad_parts(self):
        self.write('prev/mtb-00-a1/6-18-24.pmtiles.json', part('6-18-24.pmtiles'))     # (bound nothing)
        st, so, se = self.run_ci('carry', *self.L(), '--plan', self.plan, '--shard', '00', str(self.d / 'prev'),
                                 str(self.d / 'parts'))
        self.assertEqual(st, 0, se)
        self.assertEqual(so.split(), ['6-18-24.pmtiles'])
        st, so, _ = self.run_ci('carry', *self.L(), '--plan', self.plan, '--shard', '00', str(self.d / 'none'),
                                str(self.d / 'parts2'))
        self.assertEqual((st, so.split()), (0, ['6-18-24.pmtiles']))

    def test_shard_check(self):
        parts = self.d / 'parts'
        self.write('parts/6-18-24.pmtiles.json', part('6-18-24.pmtiles'))
        argv = ['shard-check', *self.L(), '--plan', self.plan, '--shard', '00', str(parts)]
        self.assertNotEqual(self.run_ci(*argv)[0], 0)                        # (bound nothing)
        self.write('parts/6-18-24.pmtiles.json', part('6-18-24.pmtiles', **{SC: '"n-1"'}))
        self.assertEqual(self.run_ci(*argv)[0], 0)
        os.remove(parts / '6-18-24.pmtiles.json')
        self.assertNotEqual(self.run_ci(*argv)[0], 0)                        # (no part)


# --- the client's parser round trip ----------------------------------------------------------------------------------
class RoundTripTest(Base):
    def server(self, body):
        d = self.d / 'server'
        d.mkdir(exist_ok=True)
        (d / 'mtarchive.py').write_text('import json\nBINDINGS_MAX_BYTES = 1 << 20\n' + body, encoding='utf-8')
        sys.modules.pop('mtarchive', None)
        return str(d)

    def tearDown(self):
        sys.modules.pop('mtarchive', None)
        super().tearDown()

    def test_round_trip(self):
        f = self.write('a.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-0-20.pmtiles': good_entry('6-0-20.pmtiles')}})
        ok = self.server('def bindings_of(b):\n    return json.loads(b)["archives"]\n')
        self.assertEqual(self.run_ci('roundtrip', '--server', ok, f)[0], 0)
        drops = self.server('def bindings_of(b):\n    return {}\n')
        self.assertNotEqual(self.run_ci('roundtrip', '--server', drops, f)[0], 0)
        raises = self.server('def bindings_of(b):\n    raise ValueError("no")\n')
        self.assertNotEqual(self.run_ci('roundtrip', '--server', raises, f)[0], 0)


# --- plan -----------------------------------------------------------------------------------------------------------
class PlanTest(Base):
    def plan(self, *argv):
        st, so, se = self.run_ci('plan', *self.L(), *argv)
        self.assertEqual(st, 0, se)
        return json.loads(so)

    def test_defaults_for_the_full_run(self):
        p = self.plan('--names', '6-18-24 6-10-25 6-12-24 6-0-20')
        self.assertEqual(len(p['entries']), 4)                              # (jobs 12 by default, one per archive)
        self.assertEqual(p['later'], [])                                    # (max_gb 0 by default)

    def test_balanced_capped_in_order(self):
        f = self.write('busy.txt', '# c\n6-18-24   # 67 GB\n6-10-25\n\n6-12-24.pmtiles\n6-0-20\n6-9-9 # unlisted\n')
        p = self.plan('--names-file', f, '--jobs', '2', '--max-gb', '120')
        self.assertEqual(p['regions'], 2)
        self.assertEqual(sorted(e['names'] for e in p['entries']), ['6-10-25.pmtiles', '6-18-24.pmtiles'])
        self.assertEqual(p['later'], ['6-12-24.pmtiles', '6-0-20.pmtiles'])
        p = self.plan('--names-file', f, '--jobs', '2')
        self.assertEqual([e['names'] for e in p['entries']], ['6-12-24.pmtiles', '6-18-24.pmtiles 6-10-25.pmtiles '
                                                             '6-0-20.pmtiles'])

    def test_bound_skipped_whatever_its_mirrors(self):
        pub = self.write('pub.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-18-24.pmtiles': entry('a' * 32, 67 * GB, **{SC: '"x-1"'})}})
        p = self.plan('--names', '6-18-24 6-10-25', '--published', pub)
        self.assertEqual(p['bound_before'], ['6-18-24.pmtiles'])
        self.assertEqual([e['names'] for e in p['entries']], ['6-10-25.pmtiles'])
        self.assertEqual(p['base_md5'], hashlib.md5(Path(pub).read_bytes()).hexdigest())
        p = self.plan('--names', '6-18-24 6-10-25', '--published', pub, '--mirrors', 'mapterhorn')
        self.assertEqual(p['bound_before'], ['6-18-24.pmtiles'])            # (adding a mirror changes the entry)
        self.assertEqual(p['hosts'], MT)

    def test_invalid_base_refused(self):
        pub = self.write('pub.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-10-25.pmtiles': entry('0' * 32, 40 * GB, **{SC: '"y-1"'})}})     # (not the pinned list's MD5)
        st, _, _ = self.run_ci('plan', *self.L(), '--names', '6-10-25', '--published', pub)
        self.assertNotEqual(st, 0)

    def test_one_mirror_only(self):
        st, _, _ = self.run_ci('plan', *self.L(), '--names', '6-10-25', '--mirrors', 'source.coop mapterhorn')
        self.assertNotEqual(st, 0)

    def test_cap_strict_even_for_the_first(self):
        st, _, _ = self.run_ci('plan', *self.L(), '--names', '6-12-24 6-0-20', '--max-gb', '10')
        self.assertNotEqual(st, 0)
        p = self.plan('--names', '6-0-20 6-12-24', '--max-gb', '10')
        self.assertEqual([e['names'] for e in p['entries']], ['6-0-20.pmtiles'])

    def test_unknown_name_refused(self):
        st, _, _ = self.run_ci('plan', *self.L(), '--names', '6-9-9')
        self.assertNotEqual(st, 0)


class PublishGateTest(Base):
    def setUp(self):
        super().setUp()
        self.base = self.write('base.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-0-20.pmtiles': good_entry('6-0-20.pmtiles')}})
        self.bm = hashlib.md5(Path(self.base).read_bytes()).hexdigest()
        self.cand = self.write('cand.json', {'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-0-20.pmtiles': good_entry('6-0-20.pmtiles'), '6-10-25.pmtiles': good_entry('6-10-25.pmtiles')}})
        self.heads = []
        self.expect = None

    def gate(self, lists=None, live=None, head=None):
        pinned = Path(self.list).read_bytes()
        live = (200, Path(self.base).read_bytes()) if live is None else live

        def fetch(url, cap):
            return live if url == ci.LIVE_URL else (lists or (lambda u: (200, pinned)))(url)

        def h(*c):
            self.heads.append(c)
            return head(*c) if head else None
        with mock.patch.object(ci, '_fetch', fetch), mock.patch.object(ci, '_head_ok', h):
            return self.run_ci('publishgate', self.cand, *self.L(), '--base-md5', self.bm, '--expect-md5',
                               self.expect or hashlib.md5(Path(self.cand).read_bytes()).hexdigest())

    def test_pass(self):
        st, so, se = self.gate()
        self.assertEqual(st, 0, se)
        self.assertIn('GATE PASS', so)
        self.assertEqual([c[0] for c in self.heads], ['6-10-25.pmtiles'])    # (new entries only)
        import base64
        self.assertIn(base64.b64encode(hashlib.md5(Path(self.cand).read_bytes()).digest()).decode(), so)

    def test_snapshot_not_the_path(self):
        self.expect = '0' * 32                                              # (not the artifact's bytes)
        self.assertNotEqual(self.gate()[0], 0)
        self.expect = hashlib.md5(Path(self.cand).read_bytes()).hexdigest()
        good = Path(self.cand).read_bytes()

        def swap(*c):                   # (the file replaced while the gate runs: the snapshot is what passes)
            Path(self.cand).write_text('{"format": 1, "archives": {}}')
            return None
        st, so, se = self.gate(head=swap)
        self.assertEqual(st, 0, se)
        self.assertIn(hashlib.md5(good).hexdigest(), so)

    def test_fail_closed(self):
        cases = {
            'mapterhorn list changed': dict(lists=lambda u: (200, b'{}') if 'mapterhorn.com' in u else
                                            (200, Path(self.list).read_bytes())),
            'cdn list unreachable': dict(lists=lambda u: (0, b'')),
            'live changed': dict(live=(200, b'{"format": 1, "archives": {}}')),
            'live gone': dict(live=(404, b'')),
            'head failed': dict(head=lambda *c: 'HEAD failed'),
        }
        for what, kw in cases.items():
            st, so, _ = self.gate(**kw)
            self.assertNotEqual(st, 0, what)
            self.assertNotIn('GATE PASS', so, what)
        Path(self.cand).write_text(json.dumps({'format': 1, 'list_version': '0.0.13', 'archives': {
            '6-10-25.pmtiles': good_entry('6-10-25.pmtiles')}}))
        self.assertNotEqual(self.gate()[0], 0)                               # (a live entry removed)


class HandStepsTest(Base):
    def test_conditional_put_against_the_base(self):
        base = self.write('base.json', {'format': 1, 'archives': {}})
        cand = self.write('cand.json', '{}')
        bm = hashlib.md5(Path(base).read_bytes()).hexdigest()
        st, so, _ = self.run_ci('handsteps', '--base', base, '--candidate', cand, '--run-id', '123', '--attempt', '2')
        self.assertEqual(st, 0)
        self.assertIn(f"--if-match '\"{bm}\"'", so)
        self.assertIn('publishgate "$CAND" --expect-md5 ', so)
        self.assertIn('--content-md5 ', so)
        self.assertIn('run-123-a2', so)
        self.assertIn('mt-candidate-a2', so)
        self.assertIn('Nothing was published', so)
        self.assertNotIn('SECRET_ACCESS_KEY=', so.replace('AWS_SECRET_ACCESS_KEY=$R2_SECRET_ACCESS_KEY', ''))
        st, so, _ = self.run_ci('handsteps', '--base', str(self.d / 'none.json'), '--candidate', cand, '--run-id', '1',
                                '--attempt', '1')
        self.assertIn("--if-none-match '*'", so)


# --- the vendored builder's ranged GET -------------------------------------------------------------------------------
def load_builder():
    stub = types.ModuleType('mtarchive')
    stub.HOSTS = (SC, MT)
    stub.MIRRORS = ('https://data.source.coop/mapterhorn/mapterhorn/{name}', 'https://download.mapterhorn.com/{name}')
    stub.strong_etag = lambda t: isinstance(t, str) and re.fullmatch(r'"[!#-~]{0,126}"', t) is not None
    with mock.patch.dict(sys.modules, {'mtarchive': stub}):
        spec = importlib.util.spec_from_file_location('bmb_vendored', REPO / 'tools' / 'build_mt_bindings.py')
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    return m


class FakeResp:
    def __init__(self, status, headers, body_len, fill=b'x'):
        self.status, self.h, self.left, self.fill, self.taken = status, headers, body_len, fill, 0

    def getheader(self, k, default=None):
        return self.h.get(k, default)

    def read(self, n=None):
        if n is None:
            n = self.left            # (an unbounded read: the whole body)
        n = min(n, self.left)
        self.left -= n
        self.taken += n
        return self.fill * n


class FakeConn:
    def __init__(self, resp):
        self.resp, self.closed, self.sent = resp, False, []

    def request(self, method, path, headers=None):
        self.sent.append(headers)

    def getresponse(self):
        return self.resp

    def close(self):
        self.closed = True


class RangedGetTest(unittest.TestCase):
    URL = 'https://data.source.coop/mapterhorn/mapterhorn/6-0-20.pmtiles'

    def setUp(self):
        self.b = load_builder()

    def get(self, resp, start=0, end=100, etag='"e-1"', size=1000):
        conn = FakeConn(resp)
        with mock.patch.object(self.b, '_conn', lambda host, fresh=False: conn), \
                mock.patch.object(self.b, '_drop', lambda host: conn.close()), \
                mock.patch.object(self.b.time, 'sleep', lambda s: None):
            try:
                return self.b._get(self.URL, start, end, etag, size=size, tries=2), conn
            except Exception as e:      # noqa: BLE001
                return e, conn

    def ok_headers(self, start=0, end=100, size=1000, etag='"e-1"'):
        return {'Content-Range': f'bytes {start}-{end - 1}/{size}', 'ETag': etag, 'Content-Length': str(end - start)}

    def test_good_range(self):
        (body, tag, total), conn = self.get(FakeResp(206, self.ok_headers(), 100))
        self.assertEqual((len(body), tag, total), (100, '"e-1"', 1000))
        self.assertEqual(conn.sent[0]['Range'], 'bytes=0-99')
        self.assertEqual(conn.sent[0]['If-Match'], '"e-1"')

    def test_200_ignoring_range_never_read_whole(self):
        r = FakeResp(200, {'Content-Length': str(10 ** 12), 'ETag': '"e-1"'}, 10 ** 12)
        e, conn = self.get(r)
        self.assertIsInstance(e, ValueError)
        self.assertLessEqual(r.taken, 1 << 16)
        self.assertTrue(conn.closed)

    def test_wrong_range_refused(self):
        h = self.ok_headers()
        h['Content-Range'] = 'bytes 100-199/1000'
        e, conn = self.get(FakeResp(206, h, 100))
        self.assertIsInstance(e, ValueError)
        self.assertTrue(conn.closed)

    def test_other_etag_refused(self):
        e, _ = self.get(FakeResp(206, self.ok_headers(etag='"e-2"'), 100))
        self.assertIsInstance(e, self.b.Changed)

    def test_other_total_refused(self):
        e, _ = self.get(FakeResp(206, self.ok_headers(size=999), 100))
        self.assertIsInstance(e, self.b.Changed)

    def test_longer_body_refused_bounded(self):
        h = self.ok_headers()
        del h['Content-Length']
        r = FakeResp(206, h, 10 ** 12)
        e, conn = self.get(r)
        self.assertIsInstance(e, ValueError)
        self.assertLessEqual(r.taken, 101)
        self.assertTrue(conn.closed)

    def test_wrong_content_length_refused(self):
        h = self.ok_headers()
        h['Content-Length'] = str(10 ** 12)
        r = FakeResp(206, h, 10 ** 12)
        e, _ = self.get(r)
        self.assertIsInstance(e, ValueError)
        self.assertEqual(r.taken, 0)

    def test_conflicting_framing_refused(self):
        h = self.ok_headers()
        h['Transfer-Encoding'] = 'chunked'
        r = FakeResp(206, h, 10 ** 6)
        e, conn = self.get(r)
        self.assertIsInstance(e, ValueError)
        self.assertEqual(r.taken, 0)
        self.assertTrue(conn.closed)

    def test_412_is_changed(self):
        e, conn = self.get(FakeResp(412, {}, 10 ** 9))
        self.assertIsInstance(e, self.b.Changed)
        self.assertTrue(conn.closed)

    def test_503_retried_then_error(self):
        e, _ = self.get(FakeResp(503, {}, 10 ** 9))
        self.assertIsInstance(e, IOError)

    def test_remote_text_escaped(self):
        e, _ = self.get(FakeResp(206, self.ok_headers(etag='"x"\n::error::pwn'), 100))
        self.assertNotIn('::', str(e))
        self.assertNotIn('\n', str(e))


if __name__ == '__main__':
    unittest.main()
