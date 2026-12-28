"""tools/build_fcc_radio.py: which FCC rows go in the radio's station pack, the pack's bytes, its check, the fetch."""
import contextlib
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import build_fcc_radio as b  # noqa: E402

BUILT = '2026-12-27'
UNL, NIG, CRI = 'UNL |Unlimited', 'NIG |Nighttime', 'CRI |Critical Hours'
REPO = Path(__file__).resolve().parents[1]


def fm(call='WELH', mhz='88.1', service='FM', cls='A', status='LIC', city='PROVIDENCE', state='RI', country='US',
       kw='4.', haat='41.0', facility='66656', lat='N |41 |51 |27.0  ', lon='W |71  |19 |3.7   ', app='201010150', number='BLED-20101015ACD'):
    """A row as the FM Query prints it (list=4), padding and all."""
    return (f'|{call:<12}|{mhz:<5} MHz |{service} |201 |DA  |                    |{cls:<3}|-  |{status:<7}|{city:<25}|{state} |{country} '
            f'|{number:<20}|{kw:<6} kW |{kw:<6} kW |{haat:<8}|{haat:<8}|{facility:<11}|{lat}|{lon}|THE WHEELER SCHOOL      '
            f'|   0.00 km |   0.00 mi |  0.00 deg |71.6   m|71.6   m|-         |0.      |1209688 |       m|{app:<10}'
            '|3bf869ca03384f759c0ac1b6063ebeb7   |17ddfbfb5d7a47028158c1b6063ebeb7   |\n')


def am(call='WPRO', khz='630', hours='DAY |Daytime  ', cls='B', status='LIC', state='RI', facility='64843', kw='5.0',
       lat='N |41 |46 |28.4  ', lon='W |71  |19 |21.2  ', app='25929', number='BL-19801215AH'):
    return (f'|{call:<12}|{khz:<5} kHz |AM |    |{hours}|{cls}  |B  |{status:<7}|PROVIDENCE               |{state} |US '
            f'|{number:<23}|{kw:<6} kW |Directional|H       |-       |{facility:<11}|{lat}|{lon}|RADIO LICENSE HOLDING     '
            f'|   0.00 km |   0.00 mi |  0.00 deg |{app:<10}|47ee7e411465476cac10c1b6063ebeb7   |c081f35c2c7246e8a19dc1b6063ebeb7   |\n')


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.raw, self.out = os.path.join(self.tmp, 'raw'), os.path.join(self.tmp, 'out')
        self.counts = {'fm_RI': 1, 'am_RI': 1, 'fm_GU': 0, 'am_GU': 0}
        for p in (mock.patch.object(b, 'STATES', ['RI']), mock.patch.object(b, 'TERRITORIES', ['GU']),
                  mock.patch.object(b, 'expected', lambda: self.counts)):
            p.start()
            self.addCleanup(p.stop)

    def answers(self, fm_ri, am_ri, fm_gu='', am_gu=''):
        os.makedirs(self.raw, exist_ok=True)
        for name, text in (('fm_RI', fm_ri), ('am_RI', am_ri), ('fm_GU', fm_gu), ('am_GU', am_gu)):
            Path(self.raw, name + '.txt').write_bytes(text.encode())

    def build(self, out=None):
        return b.build(self.raw, out or self.out, BUILT, least={})

    def rows(self, tile):
        return [line.split('|') for line in Path(self.out, BUILT, tile + '.txt').read_text().splitlines()]


class SelectTest(Case):
    def test_only_stations_on_the_air(self):
        self.answers(
            fm() + fm(call='WBAK', service='FS', facility='1') + fm(call='WALL', service='FA', status='USE', facility='2')
            + fm(call='WNEWCP', status='CP', facility='3') + fm(call='WMODIF', status='MOD', facility='4')
            + fm(call='-', facility='5') + fm(call='CKLNFM', country='CA', facility='6')
            + fm(call='WNOPWR', kw='-', facility='7') + fm(call='WBADLT', lat='N |41 |75 |27.0  ', facility='8')
            + fm(call='W224DG', service='FX', cls='D', facility='9') + fm(call='WAST-LP', service='FL', cls='LP1', facility='10')
            + fm(call='WXXX-FM1', service='FB', cls='D', facility='11') + fm(call='DWAIV', facility='12')
            + fm(call='DDW261AI', service='FX', facility='13'),
            am())
        report = self.build()
        self.assertEqual([r[1] for r in self.rows('fm_13_10')], ['W224DG', 'WAST-LP', 'WXXX-FM1', 'WELH'])
        self.assertEqual(report['dropped']['fm'], {'auxiliary': 1, 'deleted': 2, 'foreign': 1, 'no call sign': 1, 'no power': 1, 'no site': 1,
                                                   'status CP': 1, 'status MOD': 1, 'status USE': 1})
        self.assertEqual(report['rows_read']['fm'], report['rows']['fm'] + sum(report['dropped']['fm'].values()))

    def test_the_licence_before_an_sta_and_the_latest_of_two(self):
        self.answers(fm(kw='1.0', number='0000269661', app='269661') + fm(kw='2.0', number='BLED-20190401AAC', app='201904010')
                     + fm(kw='3.0', number='BLH-6044', app='999999999') + fm(kw='9.0', status='STA', app='400')
                     + fm(call='WSTA', status='STA', facility='7', kw='3.0', number='0000280850')
                     + fm(call='WSTA', status='STA', facility='7', kw='4.0', number='0000304580'), am())
        report = self.build()
        self.assertEqual([(r[1], r[14]) for r in self.rows('fm_13_10')], [('WSTA', '4.0 kW'), ('WELH', '1.0 kW')])
        self.assertEqual(report['dropped']['fm'], {'STA beside a licence': 1, 'another row of the facility': 3})

    def test_am_keeps_each_hours_of_operation(self):
        night = 'NIG |Nighttime'
        self.answers(fm(), am(hours=night, kw='1.0') + am() + am(number='BL-19700101AA', kw='2.0') + am(number='BXL-20110321ADL', kw='3.0') + am(app='7', kw='2.5') + am(hours=night, status='STA', kw='0.2'))
        self.build()
        self.assertEqual([(r[6], r[14]) for r in self.rows('am_13_10')], [('Daytime', '5.0 kW'), ('Nighttime', '1.0 kW')])

    def am_rows(self, *rows):
        shutil.rmtree(self.out, True)
        self.answers(fm(), ''.join(rows))
        self.build()
        return [(r[6], r[14], r[13]) for r in self.rows('am_13_10')]

    def test_an_experimental_synchronous_transmitter_is_not_the_station(self):
        # (KKOB 770: 50 kW in Albuquerque, 0.23 kW in Santa Fe; KCOH 1230 Houston: 1 kW, and 0.41 kW elsewhere)
        def kkob(**k):
            return am(call='KKOB', khz='770', facility='11251', **k)

        def kcoh(**k):
            return am(call='KCOH', khz='1230', facility='65309', hours=UNL, **k)

        self.answers(fm(), kkob(hours=UNL, kw='0.23', number='BLEX-19871005AH', lat='N |35 |40 |56.0  ')
                     + kkob(kw='50.0', number='BL-19851220AI') + kkob(hours=NIG, kw='50.0', number='BL-19851220AI')
                     + kcoh(kw='0.41', number='BLEX-19870609AM') + kcoh(kw='1.0', number='BL-19840427AH'))
        report = self.build()
        self.assertEqual([(r[1], r[6], r[14], r[20]) for r in self.rows('am_13_10')],
                         [('KKOB', 'Daytime', '50.0 kW', '41'), ('KKOB', 'Nighttime', '50.0 kW', '41'),
                          ('KCOH', 'Unlimited', '1.0 kW', '41')])
        self.assertEqual(report['dropped']['am'], {'auxiliary': 2})

    def test_am_unlimited_never_beside_day_or_night(self):
        old, new = 'BL-19940421AA', 'BL-20221223AAA'
        # KIXR: a day and night filing after the unlimited one
        self.assertEqual(self.am_rows(am(hours=UNL, kw='1.0', number=old), am(kw='2.0', number=new), am(hours=NIG, kw='3.0', number=new)),
                         [('Daytime', '2.0 kW', new), ('Nighttime', '3.0 kW', new)])
        # the other way round
        self.assertEqual(self.am_rows(am(hours=UNL, kw='1.0', number=new), am(kw='2.0', number=old), am(hours=NIG, kw='3.0', number=old),
                                      am(hours=CRI, kw='4.0', number=old)), [('Unlimited', '1.0 kW', new)])

    def test_am_a_later_filing_of_one_of_the_hours_keeps_the_other(self):
        old, new = 'BL-19940421AA', 'BL-20221223AAA'
        self.assertEqual(self.am_rows(am(kw='1.0', number=old), am(hours=NIG, kw='0.5', number=old), am(kw='2.0', number=new)),
                         [('Daytime', '2.0 kW', new), ('Nighttime', '0.5 kW', old)])
        # the unlimited licence's other half stays, as a row of those hours
        for number in (new, old):       # (WMCA: both in one filing)
            self.assertEqual(self.am_rows(am(hours=UNL, kw='1.0', number=old), am(kw='2.0', number=number)),
                             [('Daytime', '2.0 kW', number), ('Nighttime', '1.0 kW', old)])
        self.assertEqual(self.rows('am_13_10')[1][5:7], ['NIG', 'Nighttime'])
        self.assertEqual(self.am_rows(am(hours=UNL, kw='1.0', number=old), am(hours=NIG, kw='2.0', number=new)),
                         [('Daytime', '1.0 kW', old), ('Nighttime', '2.0 kW', new)])

    def test_fm_a_height_of_zero_is_not_given(self):
        self.answers(fm(haat='0.0') + fm(call='W224DG', service='FX', facility='9', haat='0') + fm(call='WNEG', facility='10', haat='-12.0')
                     + fm(call='WONE', facility='11').replace('|41.0    |41.0    |', '|0.0     |41.0    |'), am())
        self.build()
        self.assertEqual({r[1]: (r[16], r[17]) for r in self.rows('fm_13_10')},
                         {'WELH': ('', ''), 'W224DG': ('', ''), 'WNEG': ('-12.0', '-12.0'), 'WONE': ('0.0', '41.0')})


class PackTest(Case):
    def test_fields_keep_their_place(self):
        self.answers(fm(), am())
        self.build()
        r, = self.rows('fm_13_10')
        self.assertEqual(len(r), 41)
        self.assertEqual({i: r[i] for i in (1, 2, 3, 5, 7, 9, 10, 11, 12, 14, 16, 18, 19, 20, 21, 22, 23, 24, 31, 35, 37)},
                         {1: 'WELH', 2: '88.1 MHz', 3: 'FM', 5: 'DA', 7: 'A', 9: 'LIC', 10: 'PROVIDENCE', 11: 'RI', 12: 'US',
                          14: '4. kW', 16: '41.0', 18: '66656', 19: 'N', 20: '41', 21: '51', 22: '27.0', 23: 'W', 24: '71',
                          31: '71.6 m', 35: '1209688', 37: '201010150'})
        self.assertEqual([r[i] for i in b.EMPTY['fm']], [''] * 6)
        r, = self.rows('am_13_10')
        self.assertEqual((len(r), r[2], r[6], r[14], r[18], r[31]), (35, '630 kHz', 'Daytime', '5.0 kW', '64843', '25929'))

    def test_tiles_and_manifest(self):
        self.answers(fm(), am(), fm_gu=fm(call='KGUM-FM', state='GU', facility='70', lat='N |13 |29 |17.0  ',
                                          lon='E |144 |49 |30.0  '))
        self.build()
        raw = Path(self.out, 'manifest.json').read_bytes()
        m = json.loads(raw)
        self.assertEqual((m['format'], m['built'], [e['tile'] for e in m['tiles']]),
                         (2, BUILT, ['am_13_10', 'fm_10_32', 'fm_13_10']))
        for e in m['tiles']:
            body = Path(self.out, BUILT, e['tile'] + '.txt').read_bytes()
            self.assertEqual((e['bytes'], e['sha256']), (len(body), hashlib.sha256(body).hexdigest()))
        self.assertEqual(b.tile('fm', 90, 180), 'fm_17_00')
        self.assertEqual(b.tile('am', -90, -180), 'am_00_00')

    def test_same_input_same_bytes_whatever_the_order(self):
        rows = [fm(call=f'WAA{c}', facility=str(i + 1)) for i, c in enumerate('ABCDEF')] + [fm(kw='1.0'), fm(kw='2.0')]
        packs = []
        for i, order in enumerate((rows, rows[::-1])):
            self.answers(''.join(order), am())
            out = os.path.join(self.tmp, f'out{i}')
            self.build(out)
            packs.append({str(p.relative_to(out)): p.read_bytes() for p in Path(out).rglob('*') if p.is_file()})
        self.assertEqual(*packs)

    def test_refused(self):
        for text in (fm()[:-1], fm() + '<html>Server busy</html>\n', fm(state='CT'), '',
                     fm().replace('PROVIDENCE', 'PROVI\x1bDENCE')):
            with self.subTest(text=text[-40:]):
                self.answers(text, am())
                with self.assertRaises(b.Refused):
                    self.build()
                self.assertFalse(os.path.exists(self.out))
        self.answers(fm(), am())
        with self.assertRaises(b.Refused):      # too few stations
            b.build(self.raw, self.out, BUILT)
        for built in ('20261227', '2026-13-01', '../x'):
            with self.assertRaises((b.Refused, ValueError)):
                b.build(self.raw, self.out, built, least={})
        self.build()
        with self.assertRaises(b.Refused):      # never over an older build
            self.build()

    def test_check_finds_a_changed_pack(self):
        self.answers(fm(), am())
        self.build()
        shard = Path(self.out, BUILT, 'fm_13_10.txt')
        good = shard.read_bytes()
        self.assertEqual(b.check(self.out)[1], 2)
        for bad in (good[:-1], good.replace(b'88.1', b'88.3'), good * 2):
            shard.write_bytes(bad)
            with self.assertRaises(b.Refused):
                b.check(self.out)
        shard.write_bytes(good)
        Path(self.out, 'other.txt').write_text('x')
        with self.assertRaises(b.Refused):
            b.check(self.out)

    def test_check_refuses_unlimited_beside_day_or_night(self):
        for lat in ('N |41 |46 |28.4  ', 'N |39 |46 |28.4  '):      # (in one tile, in two)
            for hours in ('DAY |Daytime', NIG):
                with self.subTest(lat=lat, hours=hours):
                    shutil.rmtree(self.out, True)
                    self.answers(fm(), am(hours=UNL) + am(facility='7', hours=hours, lat=lat))
                    self.build()
                    b.check(self.out)
                    self.edit_am(lambda t: t.replace('|7|', '|64843|'))
                    with self.assertRaisesRegex(b.Refused, 'Unlimited'):
                        b.check(self.out)

    def edit_am(self, change):
        path = Path(self.out, 'manifest.json')
        m = json.loads(path.read_text())
        for e in m['tiles']:
            if e['tile'].startswith('am'):
                p = Path(self.out, BUILT, e['tile'] + '.txt')
                body = change(p.read_text()).encode()
                p.write_bytes(body)
                e.update(bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
        path.write_text(json.dumps(m))

    def test_a_set_of_answers_with_a_short_one_is_refused(self):
        row = ''.join(fm(call=f'WAA{c}', facility=str(i + 1)) for i, c in enumerate('ABCDEFGHIJKLMNOPQRST'))
        self.counts.update(fm_RI=23, am_GU=2)
        guam = am(state='GU')
        self.answers(row, am(), am_gu=guam)
        self.build()                                    # (20 of 23: 87 %; 1 of 2: one station less)
        for answers, name in (((''.join(row.splitlines(True)[:18]), am(), '', guam), 'fm_RI'), ((row, am(), '', ''), 'am_GU')):
            shutil.rmtree(self.out, True)
            self.answers(*answers)
            with self.assertRaisesRegex(b.Refused, name):
                self.build()
            self.assertFalse(os.path.exists(self.out))
        del self.counts['am_GU']                        # (a query without a count)
        with self.assertRaisesRegex(b.Refused, 'am_GU'):
            self.build()


class CountsTest(unittest.TestCase):
    def test_every_query_has_its_count(self):
        n = b.expected()
        self.assertEqual(sorted(n), sorted(f'{band}_{state}' for band, state, _ in b.answers('')))
        self.assertTrue(all(type(v) is int and v > 0 for v in n.values()))
        self.assertEqual((sum(v for k, v in n.items() if k[0] == 'a'), sum(v for k, v in n.items() if k[0] == 'f')), (8134, 36038))


class SiteTest(Case):
    """tools/radio_fcc_site.sh, the site job's step, with a stand-in for gh and a folder for the live site."""
    def setUp(self):
        super().setUp()
        self.answers(fm(), am())
        self.arts, self.live, self.cwd = (Path(self.tmp, n) for n in ('arts', 'live', 'cwd'))
        for p in (self.arts, self.live, self.cwd, Path(self.tmp, 'bin')):
            p.mkdir()
        gh = Path(self.tmp, 'bin', 'gh')
        gh.write_text('''#!/usr/bin/env bash
if [ "$1" = api ]; then cat "$ARTS/ids" || exit 1; exit 0; fi
while [ $# -gt 0 ]; do case "$1" in download) id=$2; shift;; -D) to=$2; shift;; esac; shift; done
[ -d "$ARTS/$id" ] || exit 1
mkdir -p "$to" && cp -r "$ARTS/$id/." "$to/"
''')
        gh.chmod(gh.stat().st_mode | stat.S_IXUSR)

    def pack(self, path, built, bad=False):
        b.build(self.raw, str(path), built, least={})
        if bad:
            next(Path(path, built).glob('fm_*')).write_text('x')

    def run_step(self, ids=None):
        if ids is not None:
            Path(self.arts, 'ids').write_text(''.join(f'{i}\n' for i in ids))
        env = dict(os.environ, PATH=f"{self.tmp}/bin:{os.environ['PATH']}", ARTS=str(self.arts), GITHUB_REPOSITORY='o/r',
                   RADIO_FCC_LIVE=self.live.as_uri() + '/radio-fcc')
        p = subprocess.run(['bash', '-e', '-c', f'mkdir -p site; bash {REPO}/tools/radio_fcc_site.sh; echo the rest'], cwd=self.cwd, env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.splitlines()[-1]), (0, 'the rest'), p.stderr)
        site = self.cwd / 'site' / 'radio-fcc'
        got = json.loads((site / 'manifest.json').read_text())['built'] if site.exists() else None
        if got:
            b.check(str(site))
        shutil.rmtree(self.cwd / 'site')
        return got

    def test_the_newest_good_pack(self):
        self.pack(self.arts / '3', '2026-12-25')
        self.pack(self.arts / '2', '2026-12-18')
        self.pack(self.live / 'radio-fcc', '2026-12-18')
        self.assertEqual(self.run_step([3, 2]), '2026-12-25')

    def test_the_live_pack_when_no_newer_one_passes(self):
        self.pack(self.arts / '3', '2026-12-25', bad=True)
        self.pack(self.arts / '2', '2026-12-11')
        self.pack(self.live / 'radio-fcc', '2026-12-18')
        for ids in ([3, 2], [3], [9], [], None):
            with self.subTest(ids=ids):
                if ids is None:
                    Path(self.arts, 'ids').unlink()         # (the API does not answer)
                self.assertEqual(self.run_step(ids), '2026-12-18')

    def test_an_older_artifact_when_the_live_pack_fails(self):
        self.pack(self.arts / '3', '2026-12-25', bad=True)
        self.pack(self.arts / '2', '2026-12-11')
        self.assertEqual(self.run_step([3, 2]), '2026-12-11')       # (nothing live)
        self.pack(self.live / 'radio-fcc', '2026-12-18', bad=True)
        self.assertEqual(self.run_step([3, 2]), '2026-12-11')

    def test_nothing_rather_than_a_bad_pack(self):
        self.pack(self.arts / '3', '2026-12-25', bad=True)
        self.assertIsNone(self.run_step([3]))
        self.pack(self.live / 'radio-fcc', '2026-12-18', bad=True)
        self.assertIsNone(self.run_step([3]))

    def test_the_live_manifest_names_no_other_file(self):
        self.pack(self.live / 'radio-fcc', '2026-12-18')
        path = self.live / 'radio-fcc' / 'manifest.json'
        good = json.loads(path.read_text())
        path.write_text(json.dumps(dict(good, data='https://tiles.example/x')))
        b.live(self.out, self.live.as_uri() + '/radio-fcc')
        self.assertNotIn('data', json.loads(Path(self.out, 'manifest.json').read_text()))   # (mirror_data.py names it again)
        for m in (dict(good, built='../../x'), dict(good, tiles=[dict(good['tiles'][0], tile='../x')]), [], {}):
            path.write_text(json.dumps(m))
            with self.assertRaises(b.Refused):
                b.live(os.path.join(self.tmp, 'bad'), self.live.as_uri() + '/radio-fcc')

    def test_rail_yml_runs_the_step(self):
        text = (REPO / '.github/workflows/rail.yml').read_text()
        self.assertIn('bash tools/radio_fcc_site.sh ||', text)


class Answer(io.BytesIO):
    def __init__(self, body, headers=()):
        super().__init__(body)
        self.headers = dict(headers)


class FetchTest(Case):
    def run_fetch(self, get, length=lambda body: None):
        waits, urls = [], []

        class Opener:
            def open(self, req, timeout):
                urls.append(req.full_url)
                body = get(req.full_url)
                n = length(body)
                return Answer(body.encode(), {} if n is None else {'Content-Length': str(n)})

        with contextlib.redirect_stdout(io.StringIO()):
            b.fetch(self.raw, opener=Opener(), sleep=waits.append)
        return urls, waits

    def test_one_at_a_time_and_never_twice(self):
        def get(url):
            self.assertTrue(url.startswith(f'https://{b.HOST}/fcc-bin/'), url)
            return '' if 'state=GU' in url else am() if '/amq' in url else fm()

        urls, waits = self.run_fetch(get)
        self.assertEqual((len(urls), waits), (4, [b.GAP] * 3))
        self.assertEqual(self.run_fetch(get), ([], []))
        self.assertEqual(sorted(os.listdir(self.raw)), ['am_GU.txt', 'am_RI.txt', 'fm_GU.txt', 'fm_RI.txt'])

    def test_a_refusal_is_not_asked_again(self):
        asked = []

        def get(url):
            asked.append(url)
            raise urllib.error.HTTPError(url, 403, 'Forbidden', {}, io.BytesIO())

        with self.assertRaises(b.Refused):
            self.run_fetch(get)
        self.assertEqual(len(asked), 1)
        self.assertEqual(os.listdir(self.raw), [])

    def test_a_cut_off_answer_is_asked_again(self):
        first = [am()[:-30]]
        urls, waits = self.run_fetch(lambda url: first.pop() if first else
                                     '' if 'GU' in url else am() if '/amq' in url else fm())
        self.assertEqual((len(urls), waits[0]), (5, b.GAP * 4))

    def test_an_answer_shorter_than_its_length_is_asked_again(self):
        def get(url):
            return '' if 'GU' in url else am() if '/amq' in url else fm() + fm(call='WTWO', facility='7')

        short = [100]
        urls, _ = self.run_fetch(get, lambda body: len(body) + (short.pop() if short else 0))
        self.assertEqual(len(urls), 5)
        shutil.rmtree(self.raw)
        with self.assertRaises(b.Refused):
            self.run_fetch(get, lambda body: len(body) + 100)
        self.assertEqual(os.listdir(self.raw), [])

    def test_too_few_rows_or_a_broken_connection_are_asked_again(self):
        self.counts['fm_RI'] = 2
        cut = [1]

        def get(url):
            if '/amq' in url:
                return '' if 'GU' in url else am()
            if cut and 'GU' not in url:
                return fm() * cut.pop() if cut[0] == 0 else self.broken(cut)
            return '' if 'GU' in url else fm() + fm(call='WTWO', facility='7')

        self.assertEqual(len(self.run_fetch(get)[0]), 6)

    def broken(self, cut):
        cut[0] = 0
        raise http.client.IncompleteRead(b'')

    def test_no_other_host(self):
        with self.assertRaises(b.Refused):
            b.SameHost().redirect_request(None, None, 302, '', {}, 'https://example.invalid/x')


if __name__ == '__main__':
    unittest.main()
