"""Small public API and CLI round trips in a caller's own directory."""
import csv
import gzip
import io
import json
import lzma
import re
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from etf_vix30 import DAILY_FIELDS, chain_days, read_chain
from fetch_chinext import FIELDS
from qvix_snapshots import BAR_FIELDS, POINT_FIELDS

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2024, 3, 4)
NEXT = date(2024, 3, 5)
BOOK = [(90, 'P', 1), (100, 'C', 4), (100, 'P', 3), (110, 'C', 1)]


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.reference = self.root / 'rates.csv'
        self.reference.write_text(f'trade_date,shibor_1m_pct\n{DAY},1.6\n{NEXT},1.7\n')
        self.chain = self.root / 'chain.csv'

    def cli(self, name, *args, expected=0, stdin=None):
        result = subprocess.run([sys.executable, '-ES', str(ROOT / name), *args], cwd=self.root,
                                input=stdin, capture_output=True, check=False)
        self.assertEqual(result.returncode, expected, result.stderr.decode())
        return result.stdout.decode()

    def write_chain(self, days):
        with self.chain.open('w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS)
            for k, cp, close in BOOK:
                for day in days:
                    writer.writerow((day, '2024-04-03', k, cp, close + 1, f'{k}{cp}', close))

    def test_read_chain_with_interleaved_dates_keeps_both_prices_and_input_order(self):
        self.write_chain((NEXT, DAY))
        settlements = {}
        books, counts = read_chain(path=self.chain, start=DAY, end=NEXT, settlements=settlements)
        self.assertEqual(list(books), [NEXT, DAY])
        self.assertEqual(counts, {DAY: 4, NEXT: 4})
        expiry = date(2024, 4, 3)
        self.assertEqual(books[DAY][expiry][100], {'C': 4, 'P': 3})
        self.assertEqual(settlements[DAY][expiry][100], {'C': 5, 'P': 4})

    def test_interleaved_chain_reprices_earlier_days_and_keeps_one_shot_calendar(self):
        self.write_chain((DAY, NEXT))
        missing = date(2024, 3, 6)
        rates = {DAY: 1.6, NEXT: 1.7, missing: 1.8}
        rows = list(chain_days('510050', self.chain, DAY, missing, rates, iter(rates)))
        self.assertEqual([row['trade_date'] for row in rows], [DAY, NEXT, missing])
        self.assertEqual([row['standard_contracts'] for row in rows], [4, 4, 0])
        self.assertEqual(rows[0]['status'], 'exact_30d')
        self.assertEqual(rows[-1]['status'], 'missing_chain')

    @unittest.skipUnless(Path('/dev/stdin').exists(), 'requires /dev/stdin')
    def test_interleaved_pipe_matches_regular_chain(self):
        self.write_chain((DAY, NEXT))
        args = ('etf_vix30.py', '510050', '--reference', 'rates.csv', '--chain')
        self.cli(*args, self.chain.name, '--out', 'expected.csv')
        expected = (self.root / 'expected.csv').read_bytes()
        data = self.chain.read_bytes()
        for path, payload in (('/dev/stdin', data), ('pipe.gz', gzip.compress(data)), ('pipe.xz', lzma.compress(data))):
            with self.subTest(path=path):
                if path != '/dev/stdin':
                    (self.root / path).symlink_to('/dev/stdin')
                out = self.root / f'{Path(path).name}.csv'
                self.cli(*args, path, '--out', out, stdin=payload)
                self.assertEqual(out.read_bytes(), expected)

    def test_external_reference_lends_rates_but_never_supplies_extra_sessions(self):
        self.write_chain([DAY])
        self.cli('etf_vix30.py', '510050', '--chain', 'chain.csv', '--reference', 'rates.csv', '--out', 'day.csv')
        with (self.root / 'day.csv').open(encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            self.assertEqual(tuple(reader.fieldnames), DAILY_FIELDS)
            row, = reader
        self.assertEqual(row['trade_date'], str(DAY))
        self.assertEqual(row['shibor_1m_pct'], '1.6')
        self.assertNotEqual(row['legacy_vix30_pct'], row['qvix_estimate_pct'])
        self.assertFalse((self.root / '510050_vix30_daily.csv').exists())

    def test_old_chain_argument_reads_xz_with_coverage_but_honors_an_explicit_gzip(self):
        self.write_chain((DAY, NEXT))
        xz = self.root / '159915_chain.csv.xz'
        gz = xz.with_suffix('.gz')
        xz.write_bytes(lzma.compress(self.chain.read_bytes()))
        (self.root / '159915_chain_coverage.csv').write_text(
            f'trade_date,expiry,listed_standard_contracts\n{DAY},2024-04-03,6\n')

        def run(path):
            self.cli('etf_vix30.py', '159915', '--chain', path.name, '--reference', 'rates.csv', '--out', 'day.csv')
            with (self.root / 'day.csv').open(encoding='utf-8-sig', newline='') as stream:
                return list(csv.DictReader(stream))

        rows = run(xz)
        self.assertEqual(rows[0]['missing_in_used_terms'], '2')
        self.assertEqual([row['trade_date'] for row in rows], [str(DAY), str(NEXT)])
        self.assertEqual(run(gz), rows)
        self.assertFalse(gz.exists())
        self.write_chain((DAY,))
        gz.write_bytes(gzip.compress(self.chain.read_bytes()))
        self.assertEqual(run(gz), rows[:1])
        self.assertEqual(run(xz), rows)
        xz.unlink()
        self.assertEqual(run(xz), rows[:1])

    def test_snapshot_cli_writes_both_csv_formats_to_stdout(self):
        with (self.root / 'quotes.csv').open('w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(('timestamp', 'etf', 'expiry', 'strike', 'cp', 'volume', 'bid', 'ask', 'last', 'prev_settle'))
            for k, cp, value in BOOK:
                writer.writerow((f'{DAY}T15:00:00', '510050', '2024-04-03', k, cp, 1, '', '', value, ''))
        args = ('qvix_snapshots.py', '510050', 'quotes.csv', '--reference', 'rates.csv')
        point, = csv.DictReader(io.StringIO(self.cli(*args)))
        bar, = csv.DictReader(io.StringIO(self.cli(*args, '--ohlc')))
        self.assertEqual(tuple(point), POINT_FIELDS)
        self.assertEqual(tuple(bar), BAR_FIELDS)
        self.assertEqual(point['status'], 'exact_30d')
        self.assertEqual(bar['valid_snapshots'], '1')
        for field in ('sampled_open', 'sampled_high', 'sampled_low', 'sampled_close'):
            self.assertEqual(bar[field], point['qvix_estimate_pct'])

    def test_local_chart_preserves_gaps_and_cannot_overwrite_an_existing_file(self):
        columns = [f'{code}_{name}' for name in ('qvix_estimate_pct', 'legacy_vix30_pct')
                   for code in ('510050', '159915', '588000')]
        (self.root / 'data.csv').write_text(','.join(['trade_date', *columns]) + f'\n{DAY},12,,,11,,\n{NEXT},13,,,,,\n')
        (self.root / 'k.csv').write_text('2024/03/04,8,11,7,10\n2024/03/05,,,,\n')
        args = ('qvix_compare.py', '--offline', '--estimates', 'data.csv', '--reference', 'raw',
                '--raw-file', 'k.csv', '--chart', 'local.html')
        self.cli(*args)
        path = self.root / 'local.html'
        html = path.read_text(encoding='utf-8')
        panels = re.findall(r'class="chart-data">(.*?)</script>', html)
        self.assertEqual(len(panels), 3)
        self.assertEqual(json.loads(panels[0])['rows'], [[str(DAY), 11, 12, 10], [str(NEXT), None, 13, None]])
        self.cli(*args, expected=2)
        self.assertEqual(path.read_text(encoding='utf-8'), html)
