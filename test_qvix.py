import csv
import io
import math
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from etf_vix30 import chain_days
from ho_vix30 import term
from qvix import estimate
from qvix_snapshots import sampled_bars, snapshot_points, sse_mark


ASOF = datetime(2024, 3, 4, 15)
DAY = ASOF.date()
# F=101 with r=0; K0=100. Irregular gaps and deliberately absent ITM legs.
BOOK = {80: {'P': .05}, 95: {'P': 1}, 100: {'C': 4, 'P': 3}, 115: {'C': .15}}
V = 2 * (15*.05/80**2 + 10/95**2 + 10*3.5/100**2 + 15*.15/115**2) - .01**2


class EstimateTests(unittest.TestCase):
    def test_two_tenors_interpolate_total_variance_with_one_sided_wings(self):
        rich = {**BOOK, 95: {'P': 2}}
        out = estimate(ASOF, {DAY + timedelta(days=15): BOOK, DAY + timedelta(days=45): rich}, 0)
        # Second tenor adds 2*deltaK/K² to total variance, half of which enters the index.
        expected = 100 * math.sqrt(365/30 * (V + 10/95**2))
        self.assertAlmostEqual(out['qvix_estimate_pct'], expected, places=4)
        self.assertEqual(out['status'], 'interpolated')

    def test_seven_day_roll_and_front_only_annualization(self):
        for days in (30, 35):
            front = DAY + timedelta(days=days)
            out = estimate(ASOF, {DAY + timedelta(days=7): {}, front: BOOK}, 0)
            self.assertEqual(out['short_expiry'], front)
            self.assertNotIn('long_expiry', out)
            self.assertEqual(out['status'], 'exact_30d' if days == 30 else 'front_gt_30d')
            self.assertAlmostEqual(out['qvix_estimate_pct'], 100 * math.sqrt(365 / days * V), places=4)
        # A missing eligible front is not permission to relabel the next good tenor.
        out = estimate(ASOF, {DAY + timedelta(days=8): {}, DAY + timedelta(days=35): BOOK}, 0)
        self.assertNotIn('qvix_estimate_pct', out)
        self.assertEqual(out['status'], 'insufficient_chain')

    def test_strict_forward_floor_differs_from_ho_at_exact_parity(self):
        book = {70: {'P': .1}, 90: {'C': 11, 'P': 1}, 100: {'C': 3, 'P': 3}, 110: {'C': .4}}
        base = 20*.1/70**2 + 10*3/100**2 + 10*.4/110**2
        strict = 2 * (base + 15*6/90**2) - (100/90-1)**2
        out = estimate(ASOF, {DAY + timedelta(days=30): book}, 0)
        self.assertAlmostEqual(out['qvix_estimate_pct'], 100 * math.sqrt(strict * 365/30), places=4)
        self.assertAlmostEqual(term(book, 30, 0)[0], 2 * (base + 15/90**2))

    def test_blank_closes_never_turn_positive_settlements_into_an_estimate(self):
        with TemporaryDirectory() as tmp:
            chain = Path(tmp) / 'chain.csv'
            with chain.open('w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(('trade_date', 'expiry', 'strike', 'cp', 'settle', 'contract_code', 'close'))
                for k, pair in BOOK.items():
                    for cp, q in pair.items():
                        writer.writerow((DAY, DAY + timedelta(days=30), k, cp, q, f'{k}{cp}', ''))
            row, = chain_days('588000', chain, DAY, DAY, {DAY: 2})
            self.assertEqual(row['status'], 'insufficient_chain')
            self.assertNotIn('qvix_estimate_pct', row)


class SnapshotTests(unittest.TestCase):
    def test_trades_one_sided_quotes_no_trade_and_halt(self):
        observed = dict(volume='5', bid='1', ask='3', last='1.5', prev_settle='4.5')
        cases = [({}, 1.5), ({'last': '4'}, 2), ({'ask': '', 'last': '.8'}, 1),
                 ({'bid': '', 'last': '4'}, 3), ({'bid': '', 'ask': ''}, 1.5),
                 ({'volume': '0'}, 2), ({'volume': '0', 'ask': ''}, 4.5),
                 ({'volume': '0', 'bid': '0'}, 3), ({'volume': '0', 'ask': '', 'bid': ''}, 4.5),
                 ({'halted': '1', 'virtual_price': '.8', 'pre_halt_price': '1'}, .8),
                 ({'halted': '1', 'virtual_price': '', 'pre_halt_price': '1'}, 1),
                 ({'halted': '1'}, None)]
        for changes, expected in cases:
            with self.subTest(changes=changes):
                self.assertEqual(sse_mark({**observed, **changes}), expected)

    def test_ohlc_uses_index_snapshots_not_option_extrema_or_previous_good_close(self):
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(('timestamp', 'etf', 'expiry', 'strike', 'cp', 'volume', 'bid', 'ask', 'last', 'prev_settle'))
        for hour, extra_put, extra_call in ((10, 1, 0), (11, 0, 4), (14, 0, 0), (15, 0, 0)):
            for k, pair in BOOK.items():
                for cp, value in pair.items():
                    mark = value + (extra_put if k == 95 else extra_call if k == 115 else 0)
                    writer.writerow((ASOF.replace(hour=hour).isoformat(), '510050', DAY + timedelta(days=35),
                                     k, cp, 1, '', '', '' if hour == 15 else mark, ''))
        stream.seek(0)
        bar, = sampled_bars(snapshot_points(stream, '510050', {DAY: 0}))
        expected = [round(100*math.sqrt(365 * v / days), 5) for v, days in
                    ((V + 20/95**2, 35 + 5/24), (V + 120/115**2, 35 + 4/24), (V, 35 + 1/24))]
        self.assertEqual((bar['sampled_open'], bar['sampled_high'], bar['sampled_low'], bar['sampled_close']),
                         (expected[0], max(expected), min(expected), None))
        self.assertEqual((bar['valid_snapshots'], bar['total_snapshots']), (3, 4))


if __name__ == '__main__':
    unittest.main()
