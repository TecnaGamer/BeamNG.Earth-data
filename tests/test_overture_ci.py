import datetime
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import overture_ci as ci

ROOT = Path(__file__).resolve().parents[1]
APP = 'a' * 40
DEV = 'b' * 40


class FlipTest(unittest.TestCase):
    CDN = ('{"imagery": {"bngs2": {"enabled": true, "max_zoom": 13}}, "dem": {"bngmt": {"enabled": true, '
           '"release": "0.0.13"}}, "decisions": {"enabled": true, "request": false}}')

    def test_adds_the_key_and_keeps_the_rest_byte_identical(self):
        new = ci.flip_text(self.CDN + '\n', '2026-12-16.0')
        self.assertTrue(new.startswith(self.CDN[:-1]))
        self.assertTrue(new.endswith(', "overture": {"release": "2026-12-16.0"}}\n'))
        self.assertEqual(json.loads(new)['overture'], {'release': '2026-12-16.0'})

    def test_replaces_only_the_overture_value(self):
        text = '{"a": 1,\n "overture": {"release": "2026-11-18.0", "x": [1]},\n "b": {"c": "d"}}'
        new = ci.flip_text(text, '2026-12-16.0')
        self.assertEqual(new, '{"a": 1,\n "overture": {"release": "2026-12-16.0", "x": [1]},\n "b": {"c": "d"}}')
        self.assertIs(ci.flip_text(new, '2026-12-16.0'), new)

    def test_never_backwards_and_never_a_bad_id(self):
        text = '{"overture": {"release": "2026-12-16.0"}}'
        with self.assertRaises(SystemExit):
            ci.flip_text(text, '2026-11-18.0')
        with self.assertRaises(SystemExit):
            ci.flip_text(text, '2026-12-16.0; rm -rf /')
        with self.assertRaises(SystemExit):
            ci.flip_text('{"overture": "2026-11-18.0"}', '2026-12-16.0')
        self.assertIn('2026-12-16.10', ci.flip_text('{"overture": {"release": "2026-12-16.9"}}', '2026-12-16.10'))

    def test_empty_object(self):
        self.assertEqual(json.loads(ci.flip_text('{}', '2026-12-16.0')), {'overture': {'release': '2026-12-16.0'}})


class DetectTest(unittest.TestCase):
    def run_detect(self, cdn, app_rel='2026-11-18.0', dev=True, cand=None, want='', listed=None, latest='2026-12-16.0',
                   floor=None):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'cdn.json').write_text(json.dumps(cdn))
            (t / 'app.py').write_text(f'x = 1\nRELEASE = "{app_rel}"\nSUPPORTED_SCHEMAS = ("2.0.0", "2.1.0")\n')
            if floor:
                (t / 'floor.py').write_text(f'RELEASE = "{floor}"\n')
            if dev:
                (t / 'dev.py').write_text('RELEASE = "2026-11-18.0"\n')
            if cand is not None:
                (t / 'cand.json').write_text(json.dumps(cand))
            listed = listed if listed is not None else {'2026-10-21.0', '2026-11-18.0', '2026-12-16.0'}
            return ci.detect(t / 'cdn.json', t / 'app.py', t / 'dev.py', APP, DEV, t / 'cand.json', want,
                             listing=(latest, listed), floor_pick=t / 'floor.py' if floor else None)

    def test_new_release_over_the_apps_own(self):
        out = self.run_detect({})
        self.assertEqual((out['state'], out['release'], out['served'], out['served_listed']),
                         ('new', '2026-12-16.0', '2026-11-18.0', 'true'))
        self.assertEqual(json.loads(out['codes']), ['app', 'dev'])
        self.assertEqual(out['schemas'], '2.0.0,2.1.0')

    def test_never_below_the_latest_published_release(self):
        out = self.run_detect({}, app_rel='2026-10-21.0', floor='2026-12-16.0')     # (an older app_ref)
        self.assertEqual((out['state'], out['served']), ('none', '2026-12-16.0'))
        out = self.run_detect({}, app_rel='2026-10-21.0', floor='2026-11-18.0')
        self.assertEqual((out['state'], out['served']), ('new', '2026-11-18.0'))

    def test_nothing_when_served_is_latest_or_newer(self):
        self.assertEqual(self.run_detect({'overture': {'release': '2026-12-16.0'}})['state'], 'none')
        self.assertEqual(self.run_detect({}, app_rel='2026-12-16.0')['state'], 'none')
        out = self.run_detect({'overture': {'release': '2026-12-16.0'}}, want='2026-11-18.0')
        self.assertEqual(out['state'], 'none')

    def test_published_candidate_goes_to_the_gate(self):
        cand = {'release': '2026-12-16.0', 'app_sha': APP, 'published_at': '2026-12-17T07:00:00Z'}
        out = self.run_detect({}, cand=cand)
        self.assertEqual((out['state'], out['published_at']), ('published', '2026-12-17T07:00:00Z'))
        out = self.run_detect({}, cand=dict(cand, app_sha=DEV))      # (another app release since: again)
        self.assertEqual(out['state'], 'new')

    def test_refusals(self):
        with self.assertRaises(SystemExit):          # (not listed)
            self.run_detect({}, want='2026-12-23.0')
        with self.assertRaises(SystemExit):          # (not a strict id)
            self.run_detect({}, latest='2026-12-16')
        with self.assertRaises(SystemExit):          # (cdn.json's key broken)
            self.run_detect({'overture': {'release': 'latest'}})
        with self.assertRaises(SystemExit):          # (dev cannot run another release)
            self.run_detect({}, dev=False)

    def test_an_app_without_the_key_does_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'cdn.json').write_text('{}')
            out = ci.detect(t / 'cdn.json', t / 'none.py', t / 'none.py', APP, DEV, listing=('2026-12-16.0', set()))
            self.assertEqual(out['state'], 'none')


class GateTest(unittest.TestCase):
    NAMES = json.dumps({'base': 'base.c1', 'places': 'places.c1', 'buildings': 'buildings.c1',
                        'transportation': 'transportation.c1'})
    ARCH = ('base.c1', 'places.c1', 'buildings.c1', 'transportation.c1')

    def fetch_with(self, answers):
        def fetch(url, max_bytes):
            return answers.get(url, (404, b''))
        return fetch

    def answers(self, tall='2026-12-16.0', dec=True, bnwt_old=False, bnwt_new=False, schema='2.0.0'):
        a = {f'{ci.PAGES}/tallbld/manifest.json': (200, json.dumps({'release': tall, 'parts': [{}]}).encode()),
             f'{ci.STAC}/catalog.json': (200, json.dumps({'links': [
                 {'rel': 'child', 'href': f'{ci.STAC}/2026-12-16.0/catalog.json'}]}).encode()),
             f'{ci.STAC}/2026-12-16.0/catalog.json': (200, json.dumps({
                 'release:version': '2026-12-16.0', 'schema:version': schema}).encode())}
        if dec:
            a[f'{ci.CDN}/dec/d2/{"c" * 32}/manifest.bngm'] = (200, b'BNGM....')
        for rel, on in (('2026-11-18.0', bnwt_old), ('2026-12-16.0', bnwt_new)):
            if on:
                for n in self.ARCH:
                    a[f'{ci.CDN}/bnwt2/{rel}/{n}.index.json'] = (200, b'{}')
        return a

    def gate(self, answers, schema='true', at='', now=None):
        return ci.gate('2026-12-16.0', '2026-11-18.0', 'c' * 32, '2', '2', self.NAMES, schema, at, 10.0,
                       now=now, fetch=self.fetch_with(answers), schemas=['2.0.0'])

    def test_ready_only_with_every_gate(self):
        self.assertEqual(self.gate(self.answers())[:2], (True, []))
        self.assertEqual(self.gate(self.answers(tall='2026-11-18.0'))[:2], (False, ['tallbld']))
        self.assertEqual(self.gate(self.answers(dec=False))[:2], (False, ['decisions']))
        self.assertEqual(self.gate(self.answers(), schema='false')[:2], (False, ['schema']))
        self.assertEqual(self.gate(self.answers(bnwt_old=True))[:2], (False, ['bnwt']))
        self.assertEqual(self.gate(self.answers(bnwt_old=True, bnwt_new=True))[:2], (True, []))
        self.assertEqual(self.gate(self.answers(schema='3.0.0'))[:2], (False, ['stac']))

    def test_no_answer_is_not_ready(self):
        a = self.answers()
        a[f'{ci.CDN}/bnwt2/2026-11-18.0/base.c1.index.json'] = (0, 'timeout')
        self.assertEqual(self.gate(a)[:2], (False, ['bnwt']))
        a = self.answers()
        a[f'{ci.CDN}/bnwt2/2026-11-18.0/base.c1.index.json'] = (403, b'')     # (a denial is not "not built")
        self.assertEqual(self.gate(a)[:2], (False, ['bnwt']))
        a = self.answers()
        a[f'{ci.CDN}/dec/d2/{"c" * 32}/manifest.bngm'] = (200, b'<html>')
        self.assertEqual(self.gate(a)[:2], (False, ['decisions']))

    def test_stuck_after_ten_days(self):
        now = datetime.datetime(2026, 12, 30, tzinfo=datetime.timezone.utc)
        self.assertTrue(self.gate(self.answers(dec=False), at='2026-12-17T07:00:00Z', now=now)[2])
        self.assertFalse(self.gate(self.answers(dec=False), at='2026-12-25T07:00:00Z', now=now)[2])
        self.assertFalse(self.gate(self.answers(), at='2026-12-17T07:00:00Z', now=now)[2])

    def test_bad_inputs(self):
        with self.assertRaises(SystemExit):
            ci.gate('2026-12-16.0', '2026-11-18.0', '../x', '2', '2', self.NAMES, 'true', schemas=['2.0.0'])
        with self.assertRaises(SystemExit):
            ci.gate('2026-12-16.0', '2026-11-18.0', 'c' * 32, '2', '2', '{"base": "../x"}', 'true', schemas=['2.0.0'])
        with self.assertRaises(SystemExit):     # (an incomplete BNWT set would skip the missing archives)
            ci.gate('2026-12-16.0', '2026-11-18.0', 'c' * 32, '2', '2', '{"base": "base.c1"}', 'true',
                    schemas=['2.0.0'])


class StacTest(unittest.TestCase):
    def write(self, tmp, release, doc):
        p = Path(tmp) / f'overture_stac_{release}.json.gz'
        with gzip.open(p, 'wt') as f:
            json.dump(doc, f)
        return str(p)

    def test_the_committed_files_pass(self):
        files = ci.stac_files(str(ROOT / 'tools'))
        self.assertTrue(files)
        for rel, path in files.items():
            ci.check_stac(path, rel)

    def test_foreign_urls_and_empty_collections_fail(self):
        rel = '2026-12-16.0'
        name = 'part-00000-972f15b4-c2b5-59d2-b8c1-4d3eda61bff1-c000.zstd.parquet'
        good = f'https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/release/{rel}/theme=base/type=water/{name}'
        row = [name, [-1.0, -1.0, 1.0, 1.0], [good], 10]
        with tempfile.TemporaryDirectory() as tmp:
            ok = self.write(tmp, rel, {'release': rel, 'collections': {'base/water': {'files': [row]}}})
            ci.check_stac(ok, rel, upstream={'base/water': 1})
            with self.assertRaises(SystemExit):
                ci.check_stac(ok, rel, upstream={'base/water': 2})
            with self.assertRaises(SystemExit):
                ci.check_stac(self.write(tmp, rel, {'release': rel, 'collections': {'base/water': {'files': [row, row]}}}),
                              rel)
            for bad in ({'release': rel, 'collections': {'base/water': {'files': []}}},
                        {'release': '2026-11-18.0', 'collections': {'base/water': {'files': [row]}}},
                        {'release': rel, 'collections': {'base/water': {'files': [
                            [name, row[1], ['https://evil.example/release/x/' + name], 10]]}}},
                        {'release': rel, 'collections': {'base/water': {'files': [
                            [name, row[1], [good.replace('type=water', 'type=land')], 10]]}}}):
                with self.assertRaises(SystemExit):
                    ci.check_stac(self.write(tmp, rel, bad), rel)

    def test_bbox_float32_rounding_past_the_world_edge_passes(self):
        """Overture 2026-12-16.0's base/bathymetry lists a file with bbox xmax 180.00001525878906 (float32 rounding): the
        run 50488927849 products job refused it. A real error (a bbox well outside the world) still fails."""
        rel = '2026-12-16.0'
        name = 'part-00000-972f15b4-c2b5-59d2-b8c1-4d3eda61bff1-c000.zstd.parquet'
        url = f'https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com/release/{rel}/theme=base/type=bathymetry/{name}'
        key = 'base/bathymetry'
        with tempfile.TemporaryDirectory() as tmp:
            edge = [name, [-180.0, -90.0, 180.00001525878906, 90.0], [url], 10]
            ci.check_stac(self.write(tmp, rel, {'release': rel, 'collections': {key: {'files': [edge]}}}), rel)
            for box in ([-180.0, -90.0, 181.0, 90.0], [-180.01, -90.0, 180.0, 90.0], [-180.0, -90.0, 180.0, 90.5]):
                bad = [name, box, [url], 10]
                with self.assertRaises(SystemExit):
                    ci.check_stac(self.write(tmp, rel, {'release': rel, 'collections': {key: {'files': [bad]}}}), rel)


class CorpusTest(unittest.TestCase):
    def test_counts_bounds(self):
        old = {'places': {'p': {'cells': ['14/1/1'], 'layers': {'roads': 1000, 'building_parts': 3}}}}
        ok = {'places': {'p': {'cells': ['14/1/1'], 'layers': {'roads': 1080, 'building_parts': 0}}}}
        self.assertEqual(ci.compare_counts(['p'], old, ok)[1], [])
        drop = {'places': {'p': {'cells': ['14/1/1'], 'layers': {'roads': 960, 'building_parts': 3}}}}
        self.assertEqual(len(ci.compare_counts(['p'], old, drop)[1]), 1)
        grow = {'places': {'p': {'cells': ['14/1/1'], 'layers': {'roads': 1200, 'building_parts': 3}}}}
        self.assertEqual(len(ci.compare_counts(['p'], old, grow)[1]), 1)

    @staticmethod
    def counts(place='p', **layers):
        return {'places': {place: {'cells': ['14/1/1'], 'layers': layers}}}

    def test_places_alone_may_grow_30_pct(self):
        def bad(layer, a, b):
            return ci.compare_counts(['p'], self.counts(**{layer: a}), self.counts(**{layer: b}))[1]
        self.assertEqual(ci.MAX_GROW_PCT, 10.0)
        self.assertEqual(bad('places', 17539, 21568), [])       # (fells_point, 2026-11-18.0 -> 2026-12-16.0)
        self.assertEqual(bad('places', 3488, 3892), [])         # (phoenix_i10)
        self.assertEqual(bad('places', 1000, 1300), [])
        self.assertEqual(bad('places', 1000, 1301), ['p places: 1000 -> 1301 (+30.1 %; bounds -3 % / +30 %, '
                                                     'at least 25 features)'])
        self.assertEqual(len(bad('places', 1000, 960)), 1)      # (a drop: every layer's limit)
        for layer in ('roads', 'connectors', 'buildings', 'building_parts', 'water', 'land_use', 'infrastructure',
                      'land', 'bathymetry'):
            self.assertEqual(bad(layer, 1000, 1100), [], layer)
            self.assertEqual(bad(layer, 1000, 1101), [f'p {layer}: 1000 -> 1101 (+10.1 %; bounds -3 % / +10 %, '
                                                      'at least 25 features)'])

    def test_the_accepted_growth_is_one_release_place_layer_and_count(self):
        vienna, rel = 'vienna_s1_rautenweg', '2026-12-16.0'
        self.assertEqual(ci.ACCEPT_GROWTH, {(rel, vienna, 'water'): 253})

        def run(release, place=vienna, layer='water', b=253, a=201):
            return ci.compare_counts([place], self.counts(place, **{layer: a}), self.counts(place, **{layer: b}),
                                     release=release)
        lines, problems = run(rel)
        self.assertEqual(problems, [])
        self.assertIn('accepted for 2026-12-16.0 only', lines[0])       # (said in the summary, never silent)
        for other in (None, '', '2026-12-16.1', '2026-11-18.0', '2027-01-20.0'):
            self.assertEqual(len(run(other)[1]), 1, other)
        self.assertEqual(len(run(rel, b=254)[1]), 1)
        self.assertEqual(len(run(rel, a=253, b=201)[1]), 1)             # (a drop)
        self.assertEqual(len(run(rel, place='zermatt')[1]), 1)
        self.assertEqual(len(run(rel, layer='land')[1]), 1)

    def test_the_corpus_command_passes_its_release_to_the_accept(self):
        vienna = 'vienna_s1_rautenweg'
        for rel, want in (('2026-12-16.0', 0), ('2027-01-20.0', 1)):
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                (t / 'corpus.json').write_text(json.dumps({'places': {vienna: {}}}))
                line = f'{vienna}: 2 cells asked, 12 cells planned (12 complete), 156 facts, 33 s\n'
                for r, water in (('2026-11-18.0', 201), (rel, 253)):
                    out = t / f'out-{r}'
                    (out / 'plans' / vienna).mkdir(parents=True)
                    (out / 'plans' / vienna / 'index.json').write_text(json.dumps({'versions': {'overture': r}}))
                    (out / f'build-{vienna}.log').write_text(line)
                    (t / f'build-{r}.txt').write_text(line)
                    (t / f'counts-{r}.json').write_text(json.dumps(
                        {'release': r, 'places': {vienna: {'cells': ['14/1/1'], 'layers': {'water': water},
                                                           'errors': []}}}))
                got = subprocess.run([sys.executable, str(ROOT / 'tools' / 'overture_ci.py'), 'corpus', '--corpus',
                                      'corpus.json', '--release', rel, '--out', f'out-{rel}', '--log',
                                      f'build-{rel}.txt', '--counts', f'counts-{rel}.json', '--old-release',
                                      '2026-11-18.0', '--old-out', 'out-2026-11-18.0', '--old-log',
                                      'build-2026-11-18.0.txt', '--old-counts', 'counts-2026-11-18.0.json'],
                                     cwd=tmp, capture_output=True, text=True, timeout=60)
                self.assertEqual(got.returncode, want, got.stdout + got.stderr)

    def test_corpus_run_needs_every_place_on_the_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'plans' / 'a').mkdir(parents=True)
            (t / 'plans' / 'a' / 'index.json').write_text(json.dumps({'versions': {'overture': '2026-12-16.0'}}))
            (t / 'build-a.log').write_text('a: 4 cells asked, 16 cells planned (13 complete), 100 facts, 50 s\n')
            (t / 'build-b.log').write_text('b: cell 14/1/2: ValueError: x\n')
            (t / 'log.txt').write_text('a: 4 cells asked, 16 cells planned (13 complete), 100 facts, 50 s\n'
                                       'b: no result (exit 1, see build-b.log)\n')
            (t / 'c.json').write_text(json.dumps({'release': '2026-12-16.0', 'places': {
                'a': {'layers': {}, 'errors': []}, 'b': {'layers': {}, 'errors': ['14/1/2: OSError: gone']}}}))
            runs, counts, problems = ci.corpus_run(['a', 'b'], '2026-12-16.0', str(t), str(t / 'log.txt'),
                                                   str(t / 'c.json'))
            self.assertEqual(list(runs), ['a'])
            self.assertEqual(len(problems), 2)       # (b: no result line; b: a count error)
            runs, counts, problems = ci.corpus_run(['a'], '2026-11-18.0', str(t), str(t / 'log.txt'),
                                                   str(t / 'c.json'))
            self.assertTrue(any('planned on Overture 2026-12-16.0' in p for p in problems))



class CorpusStepTest(unittest.TestCase):
    """overture.yml's corpus step under GitHub's bash (-e): a failing build or count never ends it before every release
    is built and counted (the next step judges); a bad release, or none, fails it."""
    NAME = 'name: "The corpus on the served release and on the new one (fresh caches)"'

    def script(self):
        lines = (ROOT / '.github' / 'workflows' / 'overture.yml').read_text(encoding='utf-8').splitlines()
        i = next(n for n, ln in enumerate(lines) if ln.strip().removeprefix('- ') == self.NAME)
        j = next(n for n in range(i + 1, len(lines)) if lines[n].strip() == 'run: |')
        body = []
        for ln in lines[j + 1:]:
            if ln.strip() and len(ln) - len(ln.lstrip()) <= len(lines[j]) - len(lines[j].lstrip()):
                break
            body.append(ln)
        indent = min(len(ln) - len(ln.lstrip()) for ln in body if ln.strip())
        return '\n'.join(ln[indent:] for ln in body) + '\n'

    def run_step(self, new, old='', listed='false', build_rc=1, counts_rc=1):
        import shutil
        import subprocess
        bash = shutil.which('bash')
        if not bash:
            self.skipTest('no bash')
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'bin').mkdir()
            calls = t / 'calls.txt'
            fake = t / 'bin' / 'python'
            fake.write_text('#!/bin/sh\necho "$BNGE_OVERTURE_RELEASE $2 $3" >> "$CALLS"\n'
                            'echo "$BNGE_OVERTURE_RELEASE ${1##*/} ${BNE_LIDAR_GAPS_WAIT-unset}" >> "$CALLS.waits"\n'
                            f'case "$1" in *portcheck/build.py) exit {build_rc};; *) exit {counts_rc};; esac\n')
            fake.chmod(0o755)
            env = {'PATH': f"{t / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}", 'CALLS': str(calls),
                   'RUNNER_TEMP': str(t), 'NEW': new, 'OLD': old, 'OLD_LISTED': listed}
            got = subprocess.run([bash, '--noprofile', '--norc', '-e', '-c', self.script()], cwd=tmp, env=env,
                                 capture_output=True, text=True, timeout=60)
            done = calls.read_text().splitlines() if calls.exists() else []
            waits = t / 'calls.txt.waits'
            self.waits = waits.read_text().splitlines() if waits.exists() else []
            self.failures = (t / 'cmd-failures.txt').read_text().splitlines() if (t / 'cmd-failures.txt').exists() else []
            return got.returncode, done, got.stdout

    def test_a_failing_build_and_count_do_not_end_the_step(self):
        rc, done, out = self.run_step('2026-12-16.0', '2026-11-18.0', 'true')
        self.assertEqual(rc, 0, out)
        self.assertEqual(done, ['2026-11-18.0 --online --cache', '2026-11-18.0 counts --tree',
                                '2026-12-16.0 --online --cache', '2026-12-16.0 counts --tree'])
        self.assertIn('::warning::the corpus build on 2026-12-16.0 exited 1', out)
        self.assertEqual(self.failures, ['corpus build on 2026-11-18.0 exited 1', 'counts on 2026-11-18.0 exited 1',
                                         'corpus build on 2026-12-16.0 exited 1', 'counts on 2026-12-16.0 exited 1'])
        self.run_step('2026-12-16.0', build_rc=0, counts_rc=0)
        self.assertEqual(self.failures, [])

    def test_a_clean_run_calls_each_command_once_and_exits_0(self):
        rc, done, out = self.run_step('2026-12-16.0', build_rc=0, counts_rc=0)
        self.assertEqual((rc, done), (0, ['2026-12-16.0 --online --cache', '2026-12-16.0 counts --tree']))
        self.assertEqual(self.failures, [])
        rc, done, out = self.run_step('2026-12-16.0', '2026-11-18.0', 'true', build_rc=0, counts_rc=0)
        self.assertEqual((rc, len(done)), (0, 4))
        self.assertEqual(self.failures, [])

    def test_the_build_waits_for_the_lidar_on_both_releases(self):
        self.run_step('2026-12-16.0', '2026-11-18.0', 'true', build_rc=0, counts_rc=0)
        self.assertEqual([w for w in self.waits if ' build.py ' in w],
                         ['2026-11-18.0 build.py 900', '2026-12-16.0 build.py 900'])

    def test_the_judge_fails_on_a_recorded_command_failure(self):
        import shutil
        import subprocess
        bash = shutil.which('bash')
        if not bash:
            self.skipTest('no bash')
        lines = (ROOT / '.github' / 'workflows' / 'overture.yml').read_text(encoding='utf-8').splitlines()
        i = next(n for n, ln in enumerate(lines) if ln.strip().removeprefix('- ') == 'name: "Every place planned, no errors, counts within bounds"')
        j = next(n for n in range(i + 1, len(lines)) if lines[n].strip() == 'run: |')
        body = []
        for ln in lines[j + 1:]:
            if ln.strip() and len(ln) - len(ln.lstrip()) <= len(lines[j]) - len(lines[j].lstrip()):
                break
            body.append(ln)
        ind = min(len(ln) - len(ln.lstrip()) for ln in body if ln.strip())
        script = '\n'.join(ln[ind:] for ln in body) + '\n'
        for failed, want in ((True, 1), (False, 0)):
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                (t / 'bin').mkdir()
                fake = t / 'bin' / 'python3'
                fake.write_text('#!/bin/sh\necho "judge ok"\nexit 0\n')      # (the python judge itself passes)
                fake.chmod(0o755)
                if failed:
                    (t / 'cmd-failures.txt').write_text('corpus build on 2026-12-16.0 exited 1\n')
                env = {'PATH': f"{t / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}", 'NEW': '2026-12-16.0',
                       'OLD': '', 'OLD_LISTED': 'false', 'GITHUB_STEP_SUMMARY': str(t / 'sum.md')}
                got = subprocess.run([bash, '--noprofile', '--norc', '-eo', 'pipefail', '-c', script], cwd=tmp, env=env,
                                     capture_output=True, text=True, timeout=60)
                self.assertEqual(got.returncode, want, got.stdout + got.stderr)
                self.assertEqual('### Commands that failed' in got.stdout, failed)

    def test_the_schema_step_runs_under_pipefail(self):
        text = (ROOT / '.github' / 'workflows' / 'overture.yml').read_text(encoding='utf-8')
        k = text.index('name: "Schema and listing')
        step = text[k:text.index('      - name:', k + 10)]
        self.assertIn('shell: bash', step)

    def test_the_loop_itself_fails_loudly(self):
        rc, done, out = self.run_step('2026-12-16.0; rm -rf /', build_rc=0, counts_rc=0)
        self.assertEqual((rc, done), (1, []))
        self.assertIn('::error::bad or empty release', out)
        rc, done, out = self.run_step('2026-12-16.0', '', 'true', build_rc=0, counts_rc=0)       # (the served release empty)
        self.assertEqual((rc, done), (1, []))
        rc, done, out = self.run_step('', build_rc=0, counts_rc=0)
        self.assertEqual((rc, done), (1, []))


class NewLayerTest(unittest.TestCase):
    def test_a_layer_without_a_baseline_is_listed_not_bounded(self):
        old = {"places": {"p": {"cells": ["14/1/1"], "layers": {"roads": 100}}}}
        new = {"places": {"p": {"cells": ["14/1/1"], "layers": {"roads": 100, "land": 5000}}}}
        lines, problems = ci.compare_counts(["p"], old, new)
        self.assertEqual(problems, [])
        self.assertTrue(any("land" in ln and "new" in ln for ln in lines))

    def test_a_layer_counted_before_and_missing_now_fails(self):
        old = {"places": {"p": {"cells": ["14/1/1"], "layers": {"roads": 100, "land": 5000}}}}
        new = {"places": {"p": {"cells": ["14/1/1"], "layers": {"roads": 100}}}}
        lines, problems = ci.compare_counts(["p"], old, new)
        self.assertEqual(problems, ["p: land counted before, missing now"])

if __name__ == '__main__':
    unittest.main()


class SyncKeysTest(unittest.TestCase):
    """cdn.json's bnwt / cip keys follow the overture key once the build of the new release is on the tile host."""
    NAMES = json.dumps({a: f'{a}.c1' for a in sorted(ci.BNWT_ARCHIVES)}, separators=(',', ':'))
    OLD, NEW = '2026-11-18.0', '2026-12-16.0'
    BUILD = '0123456789abcdef'
    CDN = ('{"imagery": {"bngs2": {"enabled": true, "max_zoom": 13}},\n "overture": {"release": "2026-11-18.0"},\n'
           ' "bnwt": {"enabled": true, "release": "2026-11-18.0"}, "cip": {"enabled": true, "release": "2026-11-18.0"},\n'
           ' "decisions": {"enabled": true, "request": false}}\n')

    def fetcher(self, bnwt=True, cip=True, latest=None, index=None, missing=()):
        base = ci.CDN
        files = {}
        if bnwt:
            for n in json.loads(self.NAMES).values():
                files[f'{base}/bnwt2/{self.NEW}/{n}.index.json'] = b'{}'
        if cip:
            files[f'{base}/cip1/{self.NEW}/latest.json'] = latest if latest is not None else \
                json.dumps({'build': self.BUILD}).encode()
            files[f'{base}/cip1/{self.NEW}/{self.BUILD}/cells.index.json'] = index if index is not None else \
                json.dumps({'release': self.NEW, 'build': self.BUILD, 'format': 'cip'}).encode()
        for m in missing:
            files.pop(m, None)
        calls = []

        def fetch(url, max_bytes, tries=3):
            calls.append(url)
            return (200, files[url]) if url in files else (404, b'')
        fetch.calls = calls
        return fetch

    def sync(self, text, fetch):
        return ci.sync_keys(text, self.NEW, '2', self.NAMES, '1', fetch=fetch)

    def test_both_published(self):
        new, rep = self.sync(self.CDN, self.fetcher())
        self.assertEqual(new, self.CDN.replace(self.OLD, self.NEW).replace(
            '"overture": {"release": "2026-12-16.0"}', '"overture": {"release": "2026-11-18.0"}'))
        d = json.loads(new)
        self.assertEqual((d['bnwt']['release'], d['cip']['release'], d['overture']['release']),
                         (self.NEW, self.NEW, self.OLD))
        self.assertTrue(d['bnwt']['enabled'] and d['cip']['enabled'])

    def test_one_published_one_missing(self):
        new, rep = self.sync(self.CDN, self.fetcher(cip=False))
        d = json.loads(new)
        self.assertEqual((d['bnwt']['release'], d['cip']['release']), (self.NEW, self.OLD))
        self.assertTrue(any('WAITING: cip' in r for r in rep))
        new, rep = self.sync(self.CDN, self.fetcher(bnwt=False))
        d = json.loads(new)
        self.assertEqual((d['bnwt']['release'], d['cip']['release']), (self.OLD, self.NEW))
        self.assertTrue(any('WAITING: bnwt' in r for r in rep))

    def test_one_bnwt_archive_missing_is_not_published(self):
        gone = f'{ci.CDN}/bnwt2/{self.NEW}/places.c1.index.json'
        new, rep = self.sync(self.CDN, self.fetcher(missing=(gone,)))
        self.assertEqual(json.loads(new)['bnwt']['release'], self.OLD)

    def test_cip_without_its_cells_index_is_not_published(self):
        gone = f'{ci.CDN}/cip1/{self.NEW}/{self.BUILD}/cells.index.json'
        new, rep = self.sync(self.CDN, self.fetcher(missing=(gone,)))
        self.assertEqual(json.loads(new)['cip']['release'], self.OLD)

    def test_neither_published_leaves_the_text_identical(self):
        new, rep = self.sync(self.CDN, self.fetcher(bnwt=False, cip=False))
        self.assertEqual(new, self.CDN)

    def test_absent_or_disabled_keys_are_never_enabled_or_added(self):
        text = '{"overture": {"release": "2026-11-18.0"}, "bnwt": {"enabled": false, "release": "2026-11-18.0"}}'
        f = self.fetcher()
        new, rep = self.sync(text, f)
        self.assertEqual(new, text)
        self.assertEqual(f.calls, [])           # (nothing to move: the host is not even asked)
        self.assertTrue(any('not enabled' in r for r in rep) and any('no such key' in r for r in rep))
        text = '{"bnwt": {"release": "2026-11-18.0"}, "cip": {"enabled": "yes", "release": "2026-11-18.0"}}'
        self.assertEqual(self.sync(text, self.fetcher())[0], text)

    def test_never_backwards_and_same_release_left(self):
        text = '{"bnwt": {"enabled": true, "release": "2027-01-20.0"}, "cip": {"enabled": true, "release": "2026-12-16.0"}}'
        self.assertEqual(self.sync(text, self.fetcher())[0], text)

    def test_malformed_responses_count_as_not_published(self):
        for latest, index in ((b'not json', None), (b'[]', None), (b'{"build": "../../x"}', None),
                              (b'{"build": 5}', None), (None, b'not json'), (None, b'[]'),
                              (None, json.dumps({'release': self.OLD, 'build': self.BUILD}).encode()),
                              (None, json.dumps({'release': self.NEW, 'build': 'f' * 16}).encode())):
            new, rep = self.sync(self.CDN, self.fetcher(bnwt=False, latest=latest, index=index))
            self.assertEqual(new, self.CDN, (latest, index))

    def test_no_answer_is_not_published(self):
        def dead(url, max_bytes, tries=3):
            return 0, 'timed out'
        self.assertEqual(self.sync(self.CDN, dead)[0], self.CDN)

    def test_bad_inputs_stop(self):
        for args in (('2026-12-16.0; x', '2', self.NAMES, '1'), (self.NEW, '2/../x', self.NAMES, '1'),
                     (self.NEW, '2', self.NAMES, '1/x'), (self.NEW, '2', '{"base":"base.c1"}', '1'),
                     (self.NEW, '2', '{"base":"../x","transportation":"transportation.c1","buildings":"buildings.c1",'
                      '"places":"places.c1"}', '1')):
            with self.assertRaises(SystemExit):
                ci.sync_keys(self.CDN, *args, fetch=self.fetcher())

    def test_other_keys_byte_identical_odd_spacing(self):
        text = ('{ "a":[1,  2],\n"bnwt" :{"enabled":true,"release":"2026-11-18.0","x":1} ,"z":  {"q" :  null}  ,'
                '"cip":{"enabled":true,"release":"2026-11-18.0"}\n}\n')
        new, _ = self.sync(text, self.fetcher())
        self.assertIn('{ "a":[1,  2],\n"bnwt" :', new)
        self.assertIn(',"z":  {"q" :  null}  ,', new)
        self.assertTrue(new.endswith('\n}\n'))
        d = json.loads(new)
        self.assertEqual(d['bnwt'], {'enabled': True, 'release': self.NEW, 'x': 1})
        self.assertEqual(d['cip'], {'enabled': True, 'release': self.NEW})

    def test_flip_command_moves_all_in_one_edit(self):
        import argparse
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'cdn.json'
            p.write_text(self.CDN)
            real = ci.get
            f = self.fetcher()
            ci.get = f
            try:
                # (sync_keys' default fetch was bound at definition: call it through the command with the host faked)
                orig = ci.sync_keys
                ci.sync_keys = lambda *a, **k: orig(*a, fetch=f, **k)
                a = argparse.Namespace(file=str(p), release=self.NEW, expect_served=self.OLD, bnwt_format='2',
                                       bnwt_names=self.NAMES, cip_format='1')
                self.assertEqual(ci.cmd_flip_cdn(a), 0)
            finally:
                ci.get = real
                ci.sync_keys = orig
            d = json.loads(p.read_text())
            self.assertEqual((d['overture']['release'], d['bnwt']['release'], d['cip']['release']), (self.NEW,) * 3)
            self.assertEqual(d['imagery'], {'bngs2': {'enabled': True, 'max_zoom': 13}})
            # (a second run changes nothing)
            before = p.read_text()
            ci.sync_keys = lambda *a, **k: orig(*a, fetch=f, **k)
            try:
                self.assertEqual(ci.cmd_flip_cdn(a), 0)
            finally:
                ci.sync_keys = orig
            self.assertEqual(p.read_text(), before)

    def test_sync_command_follows_the_served_release(self):
        import argparse
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'cdn.json'
            p.write_text(self.CDN.replace('"overture": {"release": "2026-11-18.0"}', '"overture": {"release": "2026-12-16.0"}'))
            f = self.fetcher()
            orig = ci.sync_keys
            ci.sync_keys = lambda *a, **k: orig(*a, fetch=f, **k)
            try:
                a = argparse.Namespace(file=str(p), release='', bnwt_format='2', bnwt_names=self.NAMES, cip_format='1')
                self.assertEqual(ci.cmd_sync_cdn(a), 0)
            finally:
                ci.sync_keys = orig
            d = json.loads(p.read_text())
            self.assertEqual((d['bnwt']['release'], d['cip']['release']), (self.NEW, self.NEW))
            # no overture key: nothing to follow
            p.write_text('{"bnwt": {"enabled": true, "release": "2026-11-18.0"}}')
            self.assertEqual(ci.cmd_sync_cdn(a), 0)
            self.assertEqual(p.read_text(), '{"bnwt": {"enabled": true, "release": "2026-11-18.0"}}')
