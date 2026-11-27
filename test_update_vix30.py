import csv
import gzip
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from update_vix30 import merge_slice
from vix_reports import write_reports


class HistoryTests(unittest.TestCase):
    def test_corrected_session_replaces_strikes_without_losing_older_sessions(self):
        header = 'trade_date,expiry,strike,cp,settle,contract_code\n'
        kept = '2023-11-27,2023-12-27,2,C,0.1,1\n'
        removed = '2023-11-28,2023-12-27,2,C,0.2,1\n'
        corrected = '2023-11-28,2023-12-27,2,P,0.3,2\n'
        added = '2023-11-29,2023-12-27,2,C,0.4,1\n'
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, new, combined, repeated = [root / (x + '.gz') for x in ('old', 'new', 'combined', 'again')]
            old.write_bytes(gzip.compress((header + kept + removed).encode()))
            new.write_bytes(gzip.compress((header + corrected + added).encode()))
            dates = {'2023-11-28': 1, '2023-11-29': 1}
            merge_slice(old, new, combined, dates, check_counts=True)
            merge_slice(combined, new, repeated, dates, check_counts=True)
            self.assertEqual(gzip.decompress(repeated.read_bytes()).decode(), header + kept + corrected + added)
            self.assertEqual(repeated.read_bytes(), combined.read_bytes())

    def test_comparison_includes_etf_before_ho_and_iv_without_a_vix(self):
        first, empty, last = '2022-09-26', '2023-01-05', '2023-01-06'
        etf = {first: {'trade_date': first, 'vix30_pct': '18.9', 'near_atm_iv30_pct': '17.1'},
               empty: {'trade_date': empty, 'status': 'no_bracket'}}
        ho = {last: {'trade_date': last, 'near_atm_iv30_pct': '19.2', 'status': 'insufficient_chain'}}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_reports(root, {'ho': ho, '159915': etf, '588000': {}})
            with (root / 'three_markets_vix30.csv').open(encoding='utf-8-sig', newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r['trade_date'] for r in rows], [first, last])
            self.assertEqual((rows[0]['159915_vix30_pct'], rows[0]['ho_vix30_pct']), ('18.9', ''))
            self.assertEqual((rows[1]['ho_vix30_pct'], rows[1]['ho_near_atm_iv30_pct']), ('', '19.2'))


if __name__ == '__main__':
    unittest.main()
