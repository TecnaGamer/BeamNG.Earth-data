"""tools/lod2_r3.py, tools/site_same.py and their place in the workflows: the new German roof shards get a folder of their
own on the tile host, whole and read back before their manifest; lod2/ keeps its address."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
import lod2_r3 as t  # noqa: E402
import mirror_data  # noqa: E402
import r2prune  # noqa: E402
import site_same  # noqa: E402


class Bucket:
    """The aws CLI's calls this tool makes, on a dict."""

    def __init__(self):
        self.o, self.put, self.spoil, self.down = {}, [], None, False

    def _write(self, key, path):
        self.put.append(key)
        body = Path(path).read_bytes()
        self.o[key] = body[:-1] + b'?' if key.endswith(self.spoil or '\0') else body

    def __call__(self, *a):
        if a[1] == 'list-objects-v2':
            pre = a[a.index('--prefix') + 1]
            got = [{'Key': k, 'Size': len(v)} for k, v in sorted(self.o.items()) if k.startswith(pre)]
            return json.dumps({'Contents': got}) if got else ''
        root = f's3://{t.BUCKET}/'
        src, dst = a[2], a[3]
        if a[1] == 'sync':
            assert '--delete' not in a and '--size-only' in a
            for p in sorted(Path(src).rglob('*.npz')):
                key = dst[len(root):] + '/' + p.relative_to(src).as_posix()
                if key not in self.o:
                    self._write(key, p)
        elif dst.startswith(root):
            self._write(dst[len(root):], src)
        else:
            pre = src[len(root):] + '/'
            for k, v in self.o.items():
                if k.startswith(pre) and not k.endswith('/manifest.json'):
                    p = Path(dst, k[len(pre):])
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(v)
        return ''

    def public(self, rel):
        if self.down:
            return None, b''
        return (200, self.o[rel]) if rel in self.o else (404, b'')


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.here, self.tree, self.bucket = self.tmp / 'static', self.tmp / 'tree', Bucket()
        self.here.mkdir()
        sums = []
        for i in range(30):
            p = self.tree / str(530 + i % 4) / f'{330 + i}.npz'
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'shard %d' % i)
            sums.append(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(self.tree).as_posix()}')
        (self.here / 'SHA256SUMS').write_text('\n'.join(sums) + '\n')
        (self.here / t.NOTE).write_text('licences\n')
        for n, v in (('HERE', str(self.here)), ('aws', self.bucket), ('public', self.bucket.public)):
            p = mock.patch.object(t, n, v)
            p.start()
            self.addCleanup(p.stop)
        self.manifest = {'built': '2027-01-01', 'rev': 3, 'shards': 30}
        self.write()
        with self.assertRaises(t.Refused) as e:
            t.prefix(t.build())
        self.manifest['data'] = str(e.exception).split('the files say ')[1]
        self.write()
        self.p = t.prefix(t.build())

    def write(self):
        (self.here / 'manifest.json').write_text(json.dumps(self.manifest))

    def run_(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = t.main([str(a) for a in argv])
        return code, out.getvalue()


class PublishTest(Base):
    def test_everything_then_the_manifest_last(self):
        code, out = self.run_('publish', self.tree)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.bucket.put), 32)
        self.assertEqual(self.bucket.put[-1], self.p + '/manifest.json')
        self.assertTrue(all(k.startswith('data/lod2/r3/2027_01_01-') for k in self.bucket.put))

    def test_again_uploads_nothing(self):
        self.run_('publish', self.tree)
        n = len(self.bucket.put)
        self.assertEqual(self.run_('publish', self.tree)[0], 0)
        self.assertEqual(len(self.bucket.put), n)

    def test_a_cut_off_upload_goes_on(self):
        self.run_('publish', self.tree)
        for k in (self.p + '/manifest.json', self.p + '/530/330.npz'):
            del self.bucket.o[k]
        self.bucket.put.clear()
        self.assertEqual(self.run_('publish', self.tree)[0], 0)
        self.assertEqual(self.bucket.put, [self.p + '/530/330.npz', self.p + '/manifest.json'])

    def test_a_file_that_comes_back_different_leaves_no_manifest(self):
        self.bucket.spoil = '/531/331.npz'
        code, out = self.run_('publish', self.tree)
        self.assertEqual(code, 1)
        self.assertIn('read back', out)
        self.assertNotIn(self.p + '/manifest.json', self.bucket.o)

    def test_another_builds_file_there_is_never_overwritten(self):
        self.bucket.o[self.p + '/530/330.npz'] = b'something else'
        self.assertEqual(self.run_('publish', self.tree)[0], 1)
        self.assertEqual(self.bucket.put, [])

    def test_a_tree_that_is_not_the_build(self):
        shard = self.tree / '530' / '330.npz'
        body = shard.read_bytes()
        for spoil in (lambda: shard.write_bytes(b'shard X'), shard.unlink,
                      lambda: (self.tree / 'x.txt').write_text('x'),
                      lambda: (shard.unlink(), shard.symlink_to(self.tree / '531' / '331.npz'))):
            spoil()
            self.assertEqual(self.run_('publish', self.tree)[0], 1)
            self.assertEqual(self.bucket.put, [])
            shard.unlink(missing_ok=True)
            shard.write_bytes(body)
            (self.tree / 'x.txt').unlink(missing_ok=True)
        self.assertEqual(self.run_('check', self.tree)[0], 0)


class SiteTest(Base):
    def site(self):
        out = self.tmp / 'site'
        shutil.rmtree(out, True)
        (out / 'lod2').mkdir(parents=True)
        code, said = self.run_('site', out)
        self.assertEqual(code, 0, said)
        return sorted(p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file())

    def test_on_pages_only_once_the_copy_is_whole(self):
        self.assertEqual(self.site(), [])
        self.run_('publish', self.tree)
        self.assertEqual(self.site(), ['lod2/r3/ATTRIBUTION.md', 'lod2/r3/manifest.json'])
        self.bucket.o[self.p + '/manifest.json'] = b'{}'
        self.assertEqual(self.site(), [])

    def test_the_tile_host_down_does_not_take_it_off_pages(self):
        self.bucket.down = True
        self.assertEqual(self.site(), ['lod2/r3/ATTRIBUTION.md', 'lod2/r3/manifest.json'])

    def test_lod2_keeps_its_address_even_with_r3_inside_it(self):
        site = self.tmp / 'site'
        shutil.copytree(self.tree, site / 'lod2')
        (site / 'lod2' / 'manifest.json').write_text('{"built":"2026-11-09"}')

        def key():
            ds = mirror_data.datasets(site)
            return mirror_data.key_of(site, 'lod2', mirror_data.files_of(site, 'lod2', ds)[0], '2026-11-09')
        before = key()
        shutil.copytree(self.tree, site / 'lod2' / 'r3')
        for n in (t.NOTE, 'manifest.json'):
            shutil.copy(self.here / n, site / 'lod2' / 'r3' / n)
        self.assertEqual(key(), before)
        # (and this tool's key is the mirror's)
        ds = mirror_data.datasets(site)
        files = mirror_data.files_of(site, 'lod2/r3', ds)[0]
        self.assertEqual('data/lod2/r3/' + mirror_data.key_of(site, 'lod2/r3', files, '2027-01-01'), self.p)


class RepoTest(unittest.TestCase):
    def test_the_builds_files(self):
        files = t.build()
        self.assertEqual(len(files), 678)
        self.assertEqual(t.manifest()['rev'], 3)
        self.assertEqual(len(t.manifest()['states']), 15)
        p = t.prefix(files)
        self.assertRegex(p.split('/')[-1], t.re.compile(r'^2027_01_01-[0-9a-f]{12}$'))
        # the weekly pruning never deletes it
        self.assertFalse(r2prune.safe_key(p + '/530/330.npz'))

    def test_every_state_has_a_dataset_and_a_licence_link(self):
        rows = [r for r in (REPO / 'static/lod2/r3/ATTRIBUTION.md').read_text(encoding='utf-8').splitlines()
                if r.startswith('| ') and not r.startswith('| State')]
        self.assertEqual(len(rows), 15)
        for r in rows:
            self.assertEqual(r.count('](https://'), 2, r)

    def test_the_tools_run_alone(self):
        r = subprocess.run([sys.executable, '-I', str(REPO / 'tools/lod2_r3.py'), 'key'], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, t.prefix(t.build())), r.stderr)

    def test_the_workflows_are_yaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest('no PyYAML')
        for n, jobs in (('rail', 20), ('lod2-r3', 1)):
            d = yaml.safe_load((REPO / f'.github/workflows/{n}.yml').read_text(encoding='utf-8'))
            self.assertGreaterEqual(len(d['jobs']), jobs)
            for name, j in d['jobs'].items():
                # (a job of rail.yml without needs and without the site_only condition would build in a site_only run)
                if n == 'rail' and not j.get('needs'):
                    self.assertEqual(j.get('if'), '${{ !inputs.site_only }}', name)

    def test_the_site_job(self):
        y = (REPO / '.github/workflows/rail.yml').read_text(encoding='utf-8')
        mirror, r3, same, pages = (y.index(x) for x in ('tools/mirror_data.py site\n', 'tools/lod2_r3.py site site',
                                                        'tools/site_same.py site\n', 'actions/upload-pages-artifact'))
        self.assertTrue(mirror < r3 < same < pages)
        # (site_only: every job that needs no other is left out, and with them all but site and deploy)
        for job in ('planet', 'osmtags', 'osmyears', 'tallbld'):
            body = y.split(f'\n  {job}:\n')[1].split('    runs-on:')[0]
            self.assertIn('    if: ${{ !inputs.site_only }}\n', body, job)


class SameTest(unittest.TestCase):
    def test_only_an_unchanged_site_passes(self):
        with tempfile.TemporaryDirectory() as d:
            live = {}
            for rel in site_same.SAME + site_same.THERE:
                p = Path(d, rel)
                p.parent.mkdir(parents=True, exist_ok=True)
                live[rel] = json.dumps({'built': rel}).encode()
                p.write_bytes(live[rel])
            with mock.patch.object(site_same, 'live', live.__getitem__):
                self.assertEqual(site_same.differences(d), [])
                Path(d, 'radio-fcc/manifest.json').write_text('{"built": "newer"}')
                self.assertEqual(site_same.differences(d), [])
                Path(d, 'lod2/manifest.json').write_text('{"built": "other"}')
                os.remove(Path(d, 'rail/manifest.json'))
                self.assertEqual([b.split(':')[0] for b in site_same.differences(d)],
                                 ['rail/manifest.json', 'lod2/manifest.json'])


if __name__ == '__main__':
    unittest.main()
