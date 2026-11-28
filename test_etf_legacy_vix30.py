import csv
import math
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from etf_vix30 import chain_days
from fetch_chinext import coverage_path
from update_vix30 import merge_market


DAY = date(2024, 2, 1)
SETTLEMENTS = ((90, 'P', 1), (100, 'C', 2), (100, 'P', 2), (110, 'C', 1))
PARITY_SUM = 10 / 90**2 + 20 / 100**2 + 10 / 110**2


def write_chain(path, maturities, *, with_close):
    with path.open('w', newline='') as f:
        writer = csv.writer(f)
        fields = ('trade_date', 'expiry', 'strike', 'cp', 'settle', 'contract_code')
        writer.writerow((*fields, 'close') if with_close else fields)
        for dte in maturities:
            expiry = DAY + timedelta(days=dte)
            for k, cp, mark in SETTLEMENTS:
                row = (DAY, expiry, k, cp, mark, f'{expiry}/{k}{cp}')
                writer.writerow((*row, '') if with_close else row)


class LegacySettlementTests(unittest.TestCase):
    def test_uses_seven_day_settlement_and_inclusive_forward_floor_without_close(self):
        # F=K0=100. Strict floor would discard this strip; SSE also rolls at seven days.
        rate = 3.6
        with TemporaryDirectory() as tmp:
            chain = Path(tmp) / 'chain.csv'
            for with_close in (True, False):
                with self.subTest(with_close=with_close):
                    write_chain(chain, (7, 53), with_close=with_close)
                    row, = chain_days('588000', chain, DAY, DAY, {DAY: rate})
                    self.assertNotIn('qvix_estimate_pct', row)
                    self.assertEqual(row['status'], 'insufficient_chain')
                    expected = 100 * math.sqrt(365 / 30 * 2 * (1 + rate * 30 / 36000) * PARITY_SUM)
                    self.assertEqual(row['legacy_vix30_pct'], round(expected, 5))

    def test_exact_tenor_needs_same_day_rate_but_no_other_maturity(self):
        with TemporaryDirectory() as tmp:
            chain = Path(tmp) / 'chain.csv'
            write_chain(chain, (30,), with_close=True)
            row, = chain_days('588000', chain, DAY, DAY, {DAY: 0})
            self.assertEqual(row['legacy_vix30_pct'], round(100 * math.sqrt(365 / 30 * 2 * PARITY_SUM), 5))
            row, = chain_days('588000', chain, DAY, DAY, {DAY - timedelta(days=1): 0})
            self.assertNotIn('legacy_vix30_pct', row)

    def test_no_nearest_fallback_or_jump_over_unpriced_listed_tenor(self):
        with TemporaryDirectory() as tmp:
            chain = Path(tmp) / 'chain.csv'
            write_chain(chain, (0, 53), with_close=True)
            row, = chain_days('159915', chain, DAY, DAY, {DAY: 0})
            self.assertNotIn('legacy_vix30_pct', row)
            write_chain(chain, (7, 53), with_close=True)
            expiry = DAY + timedelta(days=20)
            coverage_path(chain).write_text(f'trade_date,expiry,listed_standard_contracts\n{DAY},{expiry},4\n')
            row, = chain_days('159915', chain, DAY, DAY, {DAY: 0})
            self.assertNotIn('legacy_vix30_pct', row)

    def test_incremental_slice_cannot_replace_a_published_legacy_value_with_missing(self):
        day = DAY.isoformat()
        original = {'qvix_estimate_pct': '24', 'legacy_vix30_pct': '23'}
        table = {day: dict(original)}
        incoming = {'trade_date': DAY, 'qvix_estimate_pct': 26.0, 'status': 'front_gt_30d'}
        with TemporaryDirectory() as tmp, patch('etf_vix30.fetch_sessions', return_value=[DAY]), \
                patch('etf_vix30.chain_days', return_value=[incoming]):
            root = Path(tmp)
            self.assertFalse(merge_market('588000', DAY, DAY, table, {}, root, root, root))
        self.assertEqual(table[day], original)
