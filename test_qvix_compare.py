import csv
import io
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from qvix_compare import load_raw


SCRIPT = Path(__file__).with_name('qvix_compare.py')
ESTIMATE_COLUMNS = 'trade_date,510050_qvix_estimate_pct,159915_qvix_estimate_pct,588000_qvix_estimate_pct\n'
MIRROR_COLUMNS = 'date,open,high,low,close,quality\n'


def raw_text(*rows):
    stream = io.StringIO(newline='')
    csv.writer(stream).writerows(rows)
    return stream.getvalue()


def raw_row(day, fifty=(), cyb=(), kcb=()):
    row = [day, *[''] * 86]
    for start, values in ((1, fifty), (71, cyb), (83, kcb)):
        row[start:start + len(values)] = values
    return row


class RawFeedTests(unittest.TestCase):
    def test_market_offsets_blanks_ragged_dates_and_partial_ohlc(self):
        raw = load_raw(raw_text(
            ['', '2', '3', '4', '5'],
            raw_row('2026/1/2', ('20', '21', '19', '20.5'), ('31', '35', '28', '32'),
                    ('45', '#NUM!', '#NUM!', '48')),
            raw_row('2026/1/5', ('20', '21', '19', '20.5'), ('31', '35', '28', '32'),
                    ('45', '49', '42', '48'))[:86],
            raw_row('2026/1/6', ('20', '21', '19', '0'), ('31', '35', '28', 'NaN'),
                    ('45', '49', '42', 'inf')),
            raw_row('2026/2/30', ('20', '21', '19', '20.5')),
        ))
        self.assertEqual([raw[m].close('2026-01-02') for m in ('510050', '159915', '588000')], [20.5, 32, 48])
        self.assertEqual(raw['588000'].quotes['2026-01-02'], (45, None, None, 48))
        self.assertEqual(raw['159915'].close('2026-01-05'), 32)
        self.assertEqual(raw['588000'].status['2026-01-05'], 'missing')
        for series in raw.values():
            self.assertEqual(series.status['2026-01-06'], 'invalid')
            self.assertIsNone(series.close('2026-01-06'))
            self.assertEqual(series.invalid_dates, 1)

    def test_duplicates_are_deduplicated_and_conflicts_cannot_be_restored(self):
        a = raw_row('2026/1/2', ('20', '21', '19', '20.5'), ('31', '35', '28', '32'))
        b = raw_row('2026/1/2', ('20.0', '22', '19', '20.5'), ('31.0', '35', '28', '32.0'))
        raw = load_raw(raw_text(a, b, a))
        self.assertEqual(raw['510050'].status['2026-01-02'], 'conflict')
        self.assertIsNone(raw['510050'].close('2026-01-02'))
        self.assertEqual(raw['159915'].quotes, {'2026-01-02': (31, 35, 28, 32)})
        self.assertEqual(raw['159915'].duplicate_rows, 2)


class OfflineComparisonTests(unittest.TestCase):
    def compare(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), '--offline', *map(str, args)],
                              capture_output=True, text=True, check=False)

    def write_mirror(self, root, rows):
        for market in ('qvix_50etf', 'qvix_cyb', 'qvix_kcb'):
            mirror = root / market / 'observations.csv'
            mirror.parent.mkdir()
            mirror.write_text(MIRROR_COLUMNS + rows, encoding='utf-8')

    def test_reports_both_sources_signed_errors_and_blanks_by_date(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            estimates, raw, details = (root / name for name in ('estimates.csv', 'k.csv', 'details.csv'))
            estimates.write_text(ESTIMATE_COLUMNS + '2026-01-02,22,30,\n2026-01-05,17,31,\n'
                                 '2026-01-06,,32,\n2026-01-08,24,,\n', encoding='utf-8-sig')
            raw.write_text(raw_text(raw_row('2026/1/2', ('20', '21', '19', '20'), ('29', '33', '27', '29')),
                                    raw_row('2026/1/5', ('20', '21', '19', '20')),
                                    raw_row('2026/1/6', ('20', '21', '19', '20')),
                                    raw_row('2026/1/7', ('20', '21', '19', '20'))), encoding='gbk')
            self.write_mirror(root, '2026-01-02,20,21,19,20,ok\n2026-01-05,20,21,19,19,ok\n'
                                    '2026-01-06,,,,,conflict\n2026-01-09,21,22,20,21,ok\n')
            result = self.compare('--estimates', estimates, '--raw-file', raw, '--mirror-dir', root,
                                  '--details', details)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('estimates vs raw 510050: overlap=2 (2026-01-02..2026-01-05), '
                          'estimates-only valid=1, raw-only valid=2', result.stdout)
            self.assertIn('bias=-0.500000, MAE=2.500000, RMSE=2.549510 vol points; '
                          'worst=2026-01-05 (-3.000000)', result.stdout)
            self.assertIn('estimates vs mirror 510050: overlap=2', result.stdout)
            self.assertIn('raw vs mirror 510050: overlap=2', result.stdout)
            self.assertIn('complete OHLC overlap=2, exact OHLC matches=1, OHLC nonmatches=1', result.stdout)
            self.assertIn('not independent market truth', result.stdout)
            with details.open(newline='') as stream:
                by_key = {(row['comparison'], row['market'], row['trade_date']): row for row in csv.DictReader(stream)}
            missing = by_key['estimates vs raw', '510050', '2026-01-06']
            self.assertEqual((missing['left_status'], missing['left_pct'], missing['delta_vol_points']),
                             ('missing', '', ''))
            self.assertEqual(by_key['estimates vs raw', '510050', '2026-01-07']['left_status'], 'absent')
            self.assertEqual(by_key['estimates vs raw', '159915', '2026-01-02']['delta_vol_points'], '1.0')
            self.assertEqual(by_key['raw vs mirror', '510050', '2026-01-06']['right_status'], 'conflict')

    def test_one_unavailable_feed_does_not_block_the_other(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            estimates = root / 'estimates.csv'
            estimates.write_text(ESTIMATE_COLUMNS + '2026-01-02,21,22,23\n', encoding='utf-8')
            self.write_mirror(root, '2026-01-02,20,21,19,20,ok\n')
            result = self.compare('--estimates', estimates, '--raw-file', root / 'missing.csv', '--mirror-dir', root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('raw unavailable', result.stderr)
            self.assertIn('estimates vs mirror 588000: overlap=1', result.stdout)
            self.assertNotIn('estimates vs raw', result.stdout)


if __name__ == '__main__':
    unittest.main()
