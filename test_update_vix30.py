import csv
import gzip
import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import etf_vix30
import ho_vix30
import update_vix30 as updater
from fetch_chinext import FIELDS, coverage_path
from fetch_sse_etf import RECORD, adjustment_cutoffs, chain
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
            rows, _, accepted, _ = chain('510050', archive, calendar, members, sessions, metadata, {}, cutoffs)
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

    def test_510050_diagnostics_require_a_bar_on_an_identified_etf_contract(self):
        first, last = date(2023, 11, 6), date(2023, 11, 9)
        rates = {first + timedelta(days=i): 1.39 for i in range(4)}
        disclosed = {'10000001': ('C', '2312', 'M', '02500'),
                     '10000002': ('P', '2312', 'A', '02500'),
                     '10000003': ('P', '2406', 'M', '03000')}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(root / 'shqqday.zip', 'w') as archive:
                for code, days in [('10000001', [20231106]), ('10000002', [20231107]), ('10000003', [20231108]),
                                   ('10009999', [20231109, 20231227])]:  # Another ETF; Dec 27 resolves the Dec expiry.
                    archive.writestr(f'8#{code}.day', b''.join(RECORD.pack(d, 0, 0, 0, .1, 1, 0, .1) for d in days))
            with patch('fetch_sse_etf.CACHE', root), patch('fetch_sse_etf.action_days', return_value=[]), \
                    patch('fetch_sse_etf.risk_snapshot', return_value=disclosed), \
                    patch('fetch_sse_etf.future_expiries', side_effect=ValueError('June expiry unavailable')):
                rows = etf_vix30.fetch_days('510050', first, last, rates, root / '510050_chain.csv.gz')
        self.assertEqual([(r['trade_date'], r['status'], r['standard_contracts']) for r in rows],
                         [(first + timedelta(days=i), 'missing_chain', 0) for i in range(3)])


def fixture_chain(path, market, sessions, *, contract_terms=None):
    """Four identified contracts, one exact-30-day tenor; the two price columns vary independently."""
    with gzip.open(path, 'wt', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(FIELDS)
        for day, (settle, close) in sorted(sessions.items()):
            expiry = day + timedelta(days=30)
            for i, (k, cp, mark) in enumerate(((90, 'P', 1), (100, 'C', 4), (100, 'P', 3), (110, 'C', 1))):
                # With this put at 20 the settlement forward falls below the lowest strike: no legacy VIX.
                settlement = (20 if i == 2 else 1) if settle is None else mark * settle
                code = f'{expiry}/{i}'
                if contract_terms is not None:
                    k, code = contract_terms(day, k, code)
                writer.writerow((day, expiry, k, cp, settlement, code, '' if close is None else mark * close))
    if market == '159915':
        with coverage_path(path).open('w', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(('trade_date', 'expiry', 'listed_standard_contracts'))
            writer.writerows((d, d + timedelta(days=30), 4) for d in sorted(sessions))


def fixture_ho(day, marks, rate):
    return dict(trade_date=day, vix30_pct=marks[0], near_atm_iv30_pct=marks[1], shibor_1m_pct=rate,
                nearest_term_vix_pct=17, nearest_term_atm_iv_pct=16, nearest_dte=29,
                status='interpolated' if marks[0] else 'insufficient_chain')


def install_offline_feed():
    """Installed only in the test subprocess, before the real no-argument script starts."""
    import datetime as clock

    def offline(event, args):
        if event == 'socket.connect':
            raise AssertionError('CLI fixture attempted network access')

    sys.addaudithook(offline)
    feed = json.loads(Path('feed.json').read_text())
    now = datetime.fromisoformat(feed['now'])

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    clock.datetime = Clock

    def select(source, first, last):
        with Path('calls').open('a') as log:
            print(source, first, last, file=log)
        if source in feed['failed']:
            raise OSError(f'{source}: offline source failure')
        return {date.fromisoformat(d): marks for d, marks in feed[source].items() if str(first) <= d <= str(last)}

    def sessions(market, first, last, chain):
        rows = select(market, first, last)
        fixture_chain(chain, market, rows)
        return sorted(rows)

    ho_vix30.rates_by_day = lambda first, last: select('rates', first, last)
    ho_vix30.fetch_days = lambda first, last, rates, cache: (
        fixture_ho(d, marks, rates.get(d)) for d, marks in select('ho', first, last).items())
    etf_vix30.fetch_sessions = sessions


class DailyCLITests(unittest.TestCase):
    thu, fri = '2026-11-26', '2026-11-27'

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in (*updater.SOURCES, Path(__file__).name):
            shutil.copyfile(updater.ROOT / name, self.root / name)
        (self.root / 'sitecustomize.py').write_text(
            'try:\n    from test_update_vix30 import install_offline_feed\n    install_offline_feed()\n'
            'except BaseException:\n    import os, traceback\n    traceback.print_exc()\n    os._exit(2)\n')
        self.feed = dict(now='2026-11-28T08:05:00+08:00', failed=[], rates={}, **{m: {} for m in updater.LISTED})

    def seed(self, market, marks, *, contract_terms=None):
        sessions = {date.fromisoformat(d): pair for d, pair in marks.items()}
        if market == 'ho':
            fields = ho_vix30.FIELDS
            rows = [fixture_ho(d, pair, 1.39) for d, pair in sessions.items()]
        else:
            path = self.root / f'{market}_chain.csv.gz'
            fixture_chain(path, market, sessions, contract_terms=contract_terms)
            fields = etf_vix30.DAILY_FIELDS
            rows = etf_vix30.chain_days(market, path, date.min, date.max, dict.fromkeys(sessions, 1.39), sessions)
        updater.write_ledger(self.root / updater.ledger_name(market), fields,
                             {str(r['trade_date']): updater.text_record(fields, r) for r in rows})

    def supply(self, *days):
        self.feed['rates'].update(dict.fromkeys(days, 1.39))
        for m in updater.LISTED:
            self.feed[m].update(dict.fromkeys(days, (2, 2)))

    def cli(self, *args, code=0):
        (self.root / 'feed.json').write_text(json.dumps(self.feed))
        calls = self.root / 'calls'
        calls.write_text('')
        run = subprocess.run([sys.executable, 'update_vix30.py', *args], cwd=self.root, timeout=10,
                             env=dict(os.environ, PYTHONPATH=str(self.root), XDG_CACHE_HOME=str(self.root / 'cache')),
                             text=True, capture_output=True)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return calls.read_text().splitlines()

    def ledger(self, market):
        return updater.load_ledger(self.root / updater.ledger_name(market))

    def test_contract_conflicts_keep_only_the_affected_dates_and_their_source_rows(self):
        mon, tue, wed = '2026-11-23', '2026-11-24', '2026-11-25'

        def archived_terms(day, strike, code):
            if strike == 110:  # Last contract in the slice: no earlier rows may leak on conflict.
                return {tue: ('110.00', code), wed: (110, 'former-id'), self.thu: (109, code)}.get(
                    day.isoformat(), (strike, code))
            return strike, code

        self.seed('159915', {mon: (1, 1), tue: (1, None), wed: (1, None), self.thu: (1, None)},
                  contract_terms=archived_terms)
        for m in ('510050', '588000', 'ho'):
            self.seed(m, {self.fri: (1, 1)})
        chain = self.root / '159915_chain.csv.gz'
        coverage = coverage_path(chain)
        with coverage.open('a') as f:  # Old-only unused listing: detects accidental coverage replacement.
            print(f'{self.thu},2027-04-28,2', file=f)

        def held_rows(path):
            with updater.open_slice(path) as stream:
                return [r for r in csv.DictReader(stream) if r['trade_date'] in (wed, self.thu)]

        before = self.ledger('159915')
        quotes, listings = held_rows(chain), held_rows(coverage)
        self.supply(tue, wed, self.thu, self.fri)
        self.cli()
        after = self.ledger('159915')
        for d in (wed, self.thu):  # Same slot / different ID; same ID / different slot.
            self.assertEqual(after[d], before[d])
        self.assertEqual((held_rows(chain), held_rows(coverage)), (quotes, listings))
        for d in (tue, self.fri):  # Equivalent strike format, and a new session after both conflicts.
            self.assertTrue(after[d]['qvix_estimate_pct'])
        self.cli('--from-chains')
        self.assertEqual(self.ledger('159915'), after)
        self.cli('--end', wed)  # Explicit correction can replace the entire session with the new IDs.
        self.assertTrue(self.ledger('159915')[wed]['qvix_estimate_pct'])

    def test_missed_whole_sessions_but_not_older_holes_or_weekend(self):
        old, anchor, wed = '2026-11-20', '2026-11-24', '2026-11-25'
        for m in updater.LISTED:
            self.seed(m, {old: (None, None), anchor: (1, 1)})
        self.supply(old, anchor, wed, self.thu, self.fri, '2026-11-28')
        self.assertCountEqual(self.cli(), [f'{m} {wed} {self.fri}' for m in ('rates', *updater.LISTED)])
        for m in updater.LISTED:
            table = self.ledger(m)
            key = 'vix30_pct' if m == 'ho' else 'qvix_estimate_pct'
            self.assertEqual(list(table), [old, anchor, wed, self.thu, self.fri])
            self.assertEqual(table[old][key], '')
            self.assertTrue(all(table[d][key] for d in (wed, self.thu, self.fri)))
        self.assertEqual(self.cli(), [])

    def test_independent_column_tails_pin_complementary_inputs_and_rebuild_offline(self):
        self.seed('ho', {self.fri: (21, 20)})
        self.seed('510050', {self.fri: (1, 1)})
        self.seed('159915', {self.thu: (None, 1), self.fri: (1, None)})
        self.seed('588000', {self.thu: (1, None), self.fri: (None, 1)})
        q, legacy = 'qvix_estimate_pct', 'legacy_vix30_pct'
        kept = {m: self.ledger(m)[self.fri][k] for m, k in [('159915', legacy), ('588000', q)]}
        self.supply(self.thu, self.fri)
        self.feed['rates'][self.fri] = 4.2  # A revised rate must not reprice the pinned side.
        self.feed['588000'][self.fri] = (2, None)
        self.assertCountEqual(self.cli(), [f'{m} {self.fri} {self.fri}' for m in ('rates', '159915', '588000')])
        recovered = {}
        for m, pinned, missing in [('159915', legacy, q), ('588000', q, legacy)]:
            recovered[m] = row = self.ledger(m)[self.fri]
            self.assertEqual((row[pinned], row['shibor_1m_pct']), (kept[m], '1.39'))
            self.assertGreater(float(row[missing]), 0)
        self.assertEqual(self.cli('--from-chains'), [])
        for m in recovered:
            self.assertEqual(self.ledger(m)[self.fri], recovered[m])

    def test_crossed_tails_only_publish_the_series_due_on_thursday(self):
        wed, thu, fri = '2026-11-25', self.thu, self.fri
        q, legacy = 'qvix_estimate_pct', 'legacy_vix30_pct'
        self.seed('159915', {wed: (None, 1), thu: (None, None), fri: (1, None)})  # Only close is due Thu.
        self.seed('588000', {wed: (1, None), fri: (None, 1)})  # Only settlement is due; no Thu chain yet.
        self.seed('ho', {wed: (None, 20), thu: (None, None), fri: (25, None)})  # Only ATM is due.
        self.seed('510050', {fri: (1, 1)})
        before = {m: self.ledger(m) for m in updater.LISTED}
        self.supply(thu)
        self.feed['159915'][thu] = (2, None)
        self.feed['588000'][thu] = (None, 2)
        self.feed['ho'][thu] = (25, None)
        self.cli()
        self.assertEqual(self.ledger('159915')[thu][legacy], '')
        for m in before:
            self.assertEqual(self.ledger(m), before[m])
        self.assertFalse((self.root / updater.BUNDLE).exists())

        self.supply(thu)  # Both readings now computable on the incoming feed.
        self.cli()
        saved = {m: self.ledger(m) for m in before}
        for m, wanted, protected in [('159915', q, legacy), ('588000', legacy, q),
                                     ('ho', 'near_atm_iv30_pct', 'vix30_pct')]:
            self.assertGreater(float(saved[m][thu][wanted]), 0)
            self.assertEqual(saved[m][thu][protected], '')
            self.assertEqual(saved[m][fri], before[m][fri])
        self.assertEqual(saved['ho'][thu]['status'], before['ho'][thu]['status'])
        self.cli('--from-chains')
        for m in saved:
            self.assertEqual(self.ledger(m), saved[m])  # Same blanks, values, tenors and coverage diagnostics.

        self.cli('--end', thu)  # An explicit correction may use the very same quotes for both series.
        for m in ('159915', '588000'):
            self.assertTrue(all(self.ledger(m)[thu][k] for k in (q, legacy)))

    def test_ho_nearest_or_one_fixed_tenor_does_not_hide_other_fixed_tenor(self):
        for m in etf_vix30.LISTING_DATES:
            self.seed(m, {self.fri: (1, 1)})
        self.seed('ho', {self.thu: (22, None), self.fri: (None, 20)})
        self.supply(self.thu, self.fri)
        self.feed['ho'][self.fri] = (24, None)
        self.assertCountEqual(self.cli(), [f'{m} {self.fri} {self.fri}' for m in ('rates', 'ho')])
        row = self.ledger('ho')[self.fri]
        self.assertEqual((row['vix30_pct'], row['near_atm_iv30_pct']), ('24', '20'))

    def test_partial_failure_publishes_healthy_markets_and_retries_only_missing_readings(self):
        for m in updater.LISTED:
            self.seed(m, {self.thu: (1, 1)})
        self.supply(self.fri)
        self.feed['failed'] = ['588000']
        self.feed['159915'][self.fri] = (None, None)
        self.cli(code=1)
        self.assertNotIn(self.fri, self.ledger('588000'))
        bad = self.ledger('159915')[self.fri]
        self.assertEqual((bad['qvix_estimate_pct'], bad['legacy_vix30_pct'], bad['standard_contracts']), ('', '', '4'))
        wide = updater.load_ledger(self.root / 'three_markets_vix30.csv')[self.fri]
        self.assertTrue(wide['510050_qvix_estimate_pct'])
        self.assertEqual(wide['159915_qvix_estimate_pct'], '')
        self.feed['failed'] = []
        self.feed['159915'][self.fri] = (2, 2)
        self.assertCountEqual(self.cli(), [f'{m} {self.fri} {self.fri}' for m in ('rates', '159915', '588000')])
        self.assertTrue(self.ledger('159915')[self.fri]['legacy_vix30_pct'])

    def test_holiday_and_unclosed_day_do_not_become_sessions(self):
        last, holiday, today = '2026-09-30', '2026-10-02', '2026-10-08'
        for m in updater.LISTED:
            self.seed(m, {last: (1, 1)})
        self.supply(today)
        self.feed['rates'][holiday] = 1.39  # Even a bank fixing is not evidence of an option session.
        self.feed['now'] = today + 'T06:59:59+00:00'
        self.cli()
        self.assertEqual(self.cli('--end', today), [])  # Don't redirect a single-day request to yesterday.
        for m in updater.LISTED:
            self.assertEqual(list(self.ledger(m)), [last])
        self.assertFalse((self.root / updater.BUNDLE).exists())
        self.feed['now'] = today + 'T07:00:00+00:00'
        del self.feed['159915'][today]  # Market not published yet, even though China has closed.
        self.cli()
        for m in updater.LISTED:
            self.assertEqual(list(self.ledger(m)), [last] if m == '159915' else [last, today])

    def test_explicit_single_day_and_inclusive_range_can_correct_old_readings(self):
        first, second = '2024-09-27', '2024-09-30'
        for m in updater.LISTED:
            self.seed(m, {first: (1, 1), self.fri: (1, 1)})
        saved = self.ledger('510050')
        self.supply(first, second)
        self.assertCountEqual(self.cli('--end', first), [f'{m} {first} {first}' for m in ('rates', *updater.LISTED)])
        table = self.ledger('510050')
        self.assertNotEqual(table[first]['legacy_vix30_pct'], saved[first]['legacy_vix30_pct'])
        self.assertNotIn(second, table)
        self.assertCountEqual(self.cli('--start', first, '--end', second),
                              [f'{m} {first} {second}' for m in ('rates', *updater.LISTED)])
        self.assertTrue(self.ledger('ho')[second]['vix30_pct'])
        self.assertEqual(self.ledger('510050')[self.fri], saved[self.fri])

    def test_empty_and_abnormally_stale_ledgers_do_not_start_at_listing(self):
        old, outside, floor = '2020-01-02', '2026-10-28', '2026-10-29'
        self.seed('510050', {old: (1, 1)})
        self.supply(outside, floor, self.fri)
        self.assertCountEqual(self.cli(), [f'{m} {floor} {self.fri}' for m in ('rates', *updater.LISTED)])
        self.assertEqual(list(self.ledger('510050')), [old, floor, self.fri])
        self.assertEqual(list(self.ledger('ho')), [floor, self.fri])


if __name__ == '__main__':
    unittest.main()
