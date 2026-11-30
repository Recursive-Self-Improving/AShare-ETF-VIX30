import csv
import json
import re
import gzip
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fetch_sse_etf import RECORD, adjustment_cutoffs, chain
from update_vix30 import merge_slice
from vix_reports import write_etf_charts, write_reports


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

    def test_comparison_uses_only_independent_etf_estimates_and_dates(self):
        first, empty, last, ho_day = '2016-01-04', '2023-01-05', '2023-01-06', '2023-01-09'
        old_only = '2023-01-04'
        fifty = {first: {'trade_date': first, 'qvix_estimate_pct': '18.9', 'legacy_vix30_pct': '18.4'},
                 old_only: {'trade_date': old_only, 'legacy_vix30_pct': '20.1'},
                 empty: {'trade_date': empty, 'status': 'insufficient_chain'}}
        etf = {last: {'trade_date': last, 'qvix_estimate_pct': '19.2', 'status': 'front_gt_30d'}}
        ho = {ho_day: {'trade_date': ho_day, 'vix30_pct': '33'}}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_reports(root, {'ho': ho, '510050': fifty, '159915': etf, '588000': {}})
            with (root / 'three_markets_vix30.csv').open(encoding='utf-8-sig', newline='') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r['trade_date'] for r in rows], [first, old_only, last])
            self.assertEqual([(r['510050_legacy_vix30_pct'], r['510050_qvix_estimate_pct'],
                               r['159915_qvix_estimate_pct']) for r in rows],
                             [('18.4', '18.9', ''), ('20.1', '', ''), ('', '', '19.2')])
            page = (root / 'three_markets_vix30.html').read_text(encoding='utf-8')
            panels = re.findall(r'<section class="chart".*?</section>', page, re.S)
            self.assertEqual([re.search(r'<span class="code">(\d+)', p)[1] for p in panels],
                             ['510050', '588000', '159915'])
            payloads = [json.loads(re.search(r'class="chart-data">(.*?)</script>', p)[1]) for p in panels]
            # Each panel holds legacy then new as separate series; neither fills the other's gaps.
            self.assertEqual(payloads[0]['rows'], [[first, 18.4, 18.9], [old_only, 20.1, None], [empty, None, None]])
            self.assertEqual(payloads[2]['rows'], [[last, None, 19.2]])
            self.assertEqual(payloads[1]['rows'], [])

    def test_local_comparison_overlays_forum_close_in_each_of_three_panels(self):
        rows = {m: [{'trade_date': '2024-01-02', 'legacy_vix30_pct': 20, 'qvix_estimate_pct': 21,
                     'forum_close_pct': 22}] for m in ('510050', '159915', '588000')}
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / 'chart.html'
            write_etf_charts(out, rows, 'mirror')
            panels = re.findall(r'<section class="chart".*?</section>', out.read_text(encoding='utf-8'), re.S)
        self.assertEqual(len(panels), 3)
        for panel in panels:
            self.assertEqual(panel.count('data-series='), 3)
            self.assertIn('[["2024-01-02",20.0,21.0,22.0]]', panel)

    def test_sse_chain_keeps_standard_settlements_and_closes_across_an_adjustment(self):
        from fetch_sse_etf import write_chain

        eve, ex = date(2023, 11, 24), date(2023, 11, 27)
        sessions = [20231124, 20231127]
        calendar = sessions + [20231227, 20240124, 20240327, 20240626]
        metadata = {eve: {}, ex: {}}
        members = {}
        archive_bytes = BytesIO()
        with ZipFile(archive_bytes, 'w') as archive:
            for i, month in enumerate(('2312', '2401', '2403', '2406')):
                old, new = str(10000000 + i), str(10000010 + i)
                standard = ('C', month, 'M', '02500')
                metadata[eve][old] = standard
                metadata[ex][old] = ('C', month, 'A', '02500')
                metadata[ex][new] = standard
                members[old], members[new] = old, new
                missing_close = (0, float('nan'), -1, float('inf'))[i]
                archive.writestr(old, RECORD.pack(sessions[0], 0, 0, 0, .08, 1, 0, .1) +
                                 RECORD.pack(sessions[1], 0, 0, 0, .98, 1, 0, .99))
                archive.writestr(new, RECORD.pack(sessions[1], 0, 0, 0, missing_close, 0, 0, .12))
        with ZipFile(archive_bytes) as archive:
            cutoffs = adjustment_cutoffs(metadata, [(eve, ex)])
            rows, _, accepted = chain('510050', archive, calendar, members, sessions, metadata, {}, cutoffs)
        self.assertEqual(accepted, sessions)
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / 'chain.csv.gz'
            write_chain(out, rows)
            with gzip.open(out, 'rt', newline='') as stream:
                quotes = [(r['trade_date'], r['settle'], r['contract_code'], r['close'])
                          for r in csv.DictReader(stream)]
        self.assertEqual(quotes,
                         [(eve.isoformat(), '0.1000', str(10000000 + i), '0.0800') for i in range(4)] +
                         [(ex.isoformat(), '0.1200', str(10000010 + i), '') for i in range(4)])


if __name__ == '__main__':
    unittest.main()
