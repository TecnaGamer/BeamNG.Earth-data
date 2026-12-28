"""tools/build_fcc_radio.py: which FCC rows go in the radio's station pack, the pack's bytes, its check, the fetch."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import build_fcc_radio as b  # noqa: E402

BUILT = '2026-12-27'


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
        for p in (mock.patch.object(b, 'STATES', ['RI']), mock.patch.object(b, 'TERRITORIES', ['GU'])):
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


class FetchTest(Case):
    def run_fetch(self, get):
        waits, urls = [], []

        class Opener:
            def open(self, req, timeout):
                urls.append(req.full_url)
                return contextlib.closing(io.BytesIO(get(req.full_url).encode()))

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

    def test_no_other_host(self):
        with self.assertRaises(b.Refused):
            b.SameHost().redirect_request(None, None, 302, '', {}, 'https://example.invalid/x')


if __name__ == '__main__':
    unittest.main()
