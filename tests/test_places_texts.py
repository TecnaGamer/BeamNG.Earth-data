"""The licence texts and Foursquare's notice that go with Overture's places: bnwt_ci.py and cip_ci.py let them through to
the publish step (and no other file), and the bnwt and cip workflows copy and upload every one of them."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
import bnwt_ci  # noqa: E402
import cip_ci  # noqa: E402

R, B = '2026-12-16.0', '0123456789abcdef'


class PublishedTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = t.name
        self.pub = os.path.join(self.tmp, 'pub')
        os.mkdir(self.pub)

    def put(self, name, data):
        with open(os.path.join(self.pub, name), 'w', encoding='utf-8') as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def published(self, ci, prefix, part, *extra):
        lst = os.path.join(self.tmp, 'listing.txt')
        with open(lst, 'w') as f:
            f.write(f'2026-12-20 10:00:00        100 {prefix}{part}\n')
        argv = ['x', 'published', self.pub, '--release', R, '--format', '1', '--listing', lst, *extra]
        out = io.StringIO()
        with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stdout(out):
            ci.main()
        return out.getvalue()

    def bnwt(self, archive='places', files=()):
        part = {'file': f'{archive}.c1.s1-0000.p000.pmtiles', 'first': 0, 'last': 5, 'bytes': 100}
        idx = {'archive': archive, 'content': 1, 'release': R, 'version': 1, 'parts': [part]}
        att = 'ATTRIBUTION-overture-places.txt'
        self.put(att, 'x')
        self.put(f'{archive}.c1.index.json', idx)
        self.put(f'{archive}.c1.manifest.json', dict(idx, tiles=1, bytes=100, files=[att, *files]))
        return lambda: self.published(bnwt_ci, f'bnwt1/{R}/', part['file'])

    def cip(self, layers=('places', 'roads')):
        part = {'file': 'cells.s1-0000.p000.pmtiles', 'first': 0, 'last': 5, 'bytes': 100}
        for n in ('airports.csv.gz', 'runways.csv.gz', 'ATTRIBUTION.txt'):
            self.put(n, 'x')
        self.put('latest.json', {'build': B})
        self.put('cells.index.json', {'format': 'cip', 'version': 1, 'release': R, 'build': B, 'cells': 1, 'parts': [part],
                                      'layers': list(layers),
                                      'airports': {'airports.csv.gz': hashlib.sha256(b'x').hexdigest()}})
        return lambda: self.published(cip_ci, f'cip1/{R}/{B}/', part['file'], '--build', B)

    def test_the_texts_go_through_and_nothing_else(self):
        for made in (self.bnwt, self.cip):
            with self.subTest(made.__name__):
                go = made()
                self.assertIn('::warning::', go())          # (a code_ref from before the texts still publishes)
                for n in bnwt_ci.TEXTS:
                    self.put(n, 'text')
                self.assertNotIn('::warning::', go())
                self.put('MIT.txt', 'x')
                with self.assertRaisesRegex(SystemExit, 'MIT.txt'):
                    go()
                for n in os.listdir(self.pub):
                    os.unlink(os.path.join(self.pub, n))

    def test_no_link_in_a_texts_place(self):
        for made in (self.bnwt, self.cip):
            with self.subTest(made.__name__):
                go = made()
                os.symlink('/etc/hostname', os.path.join(self.pub, bnwt_ci.TEXTS[0]))
                with self.assertRaisesRegex(SystemExit, bnwt_ci.TEXTS[0]):
                    go()
                for n in os.listdir(self.pub):
                    os.unlink(os.path.join(self.pub, n))

    def test_no_places_no_warning(self):
        self.assertNotIn('::warning::', self.bnwt('base')())
        for n in os.listdir(self.pub):
            os.unlink(os.path.join(self.pub, n))
        self.assertNotIn('::warning::', self.cip(('roads',))())

    def test_a_text_the_manifest_names_is_there(self):
        go = self.bnwt(files=bnwt_ci.TEXTS)
        with self.assertRaisesRegex(SystemExit, bnwt_ci.TEXTS[0]):
            go()
        for n in bnwt_ci.TEXTS:
            self.put(n, 'text')
        go()


class WorkflowTest(unittest.TestCase):
    def run_loop(self, job, src, there):
        """The job's own shell loop over the texts, run with the files `there` in folder src (aws: a function that
        copies): the names that arrive."""
        loops = [m.group(0) for m in re.finditer(r'(?ms)^( +)for f in [^\n]*; do.*?^\1done$', job)
                 if bnwt_ci.TEXTS[0] in m.group(0).split('\n')[0]]
        self.assertEqual(len(loops), 1)
        with tempfile.TemporaryDirectory() as tmp:
            for d in (src, 'pub', 'up'):
                os.makedirs(os.path.join(tmp, d))
            for n in there:
                Path(tmp, src, n).write_text(n)
            script = ('set -euo pipefail\naws() { [ "$1 $2" = "s3 cp" ]; cp "$3" "$4"; }\n'
                      'D=D P=up BUILD=. CP=(--only-show-errors)\n' + loops[0])
            subprocess.run(['bash', '-c', script], cwd=tmp, check=True)
            out = Path(tmp, 'pub' if src == 'D' else 'up')
            return sorted(p.name for p in out.iterdir() if p.read_text() == p.name)

    def test_both_workflows_copy_and_upload_every_text(self):
        self.assertEqual(bnwt_ci.TEXTS, cip_ci.TEXTS)
        for w in ('bnwt', 'cip'):
            text = (REPO / '.github' / 'workflows' / f'{w}.yml').read_text(encoding='utf-8')
            assemble, publish = text.split('\n  assemble:\n')[1].split('\n  publish:\n')
            for kind, job, src in (('copied', assemble, 'D'), ('uploaded', publish, 'in/pub')):
                for there in (bnwt_ci.TEXTS, ()):           # (none: a code_ref from before them)
                    with self.subTest(w, kind=kind, there=there):
                        self.assertEqual(self.run_loop(job, src, there), sorted(there))
            index = {'bnwt': 'for f in in/pub/*.manifest.json in/pub/*.index.json', 'cip': 'aws s3 cp in/pub/cells.index.json'}[w]
            self.assertLess(publish.index(bnwt_ci.TEXTS[-1]), publish.index(index), 'the texts are up before the index')


if __name__ == '__main__':
    unittest.main()
