"""Small, dated fixtures for the public price, calendar and source interfaces."""
import csv
import gzip
import io
import json
import lzma
import math
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import etf_vix30
import fetch_chinext
import fetch_sse_etf
import ho_vix30
import qvix
from vix30.chains import daily_rows

DAY = date(2024, 3, 4)
BOOK = {90: {'P': 1}, 100: {'C': 4, 'P': 3}, 110: {'C': 1}}


class CalendarTests(unittest.TestCase):
    def test_out_of_range_contract_does_not_split_a_session(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'chain.csv'
            path.write_text('trade_date,expiry,strike,cp,settle,contract_code,close\n'
                            '2024-03-04,2024-04-03,100,C,5,1,4\n'
                            '2024-03-05,2024-04-03,100,P,4,2,3\n'
                            '2024-03-04,2024-04-03,100,P,4,2,3\n')
            for ordered in (True, False):
                row, = daily_rows('510050', path, DAY, DAY, {DAY: 1}, (), ordered=ordered)
                self.assertEqual(row['standard_contracts'], 2)

    def test_exact_second_tenor_and_early_exit_states(self):
        front, second = DAY + timedelta(days=8), DAY + timedelta(days=30)
        asof = datetime.combine(DAY, qvix.CLOSE)
        cases = [({}, None, 'missing_chain'), ({front: BOOK}, None, 'missing_rate'),
                 ({DAY: BOOK}, 0, 'no_eligible_expiry'), ({front: BOOK}, 0, 'no_bracket'),
                 ({front: BOOK, second: {}}, 0, 'insufficient_chain')]
        for books, rate, expected in cases:
            with self.subTest(expected=expected):
                row = qvix.estimate(asof, books, rate)
                self.assertEqual(row['status'], expected)
                self.assertNotIn('qvix_estimate_pct', row)
        actual = qvix.estimate(asof, {front: {}, second: BOOK}, 0)
        self.assertEqual(actual['status'], 'exact_30d')
        self.assertEqual(actual['qvix_estimate_pct'], qvix.estimate(asof, {second: BOOK}, 0)['qvix_estimate_pct'])
        self.assertEqual(actual['short_strikes'], 0)
        with self.assertRaises(ValueError):
            qvix.estimate(asof, {front: BOOK}, math.nan)

    def test_unsorted_chain_keeps_caller_calendar_and_unpriced_listed_month(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'chain.csv'
            earlier = DAY - timedelta(days=3)
            expiry = DAY + timedelta(days=40)
            with path.open('w', newline='') as f:
                out = csv.writer(f)
                out.writerow(fetch_chinext.FIELDS)
                for day in (DAY, earlier):
                    for k, pair in BOOK.items():
                        for cp, mark in pair.items():
                            out.writerow((day, expiry, k, cp, mark, f'{k}{cp}', mark))
            fetch_chinext.coverage_path(path).write_text(
                f'trade_date,expiry,listed_standard_contracts\n{DAY},2024-03-19,4\n{DAY},{expiry},6\n')
            rates = {earlier: 0, DAY: 0, DAY + timedelta(days=1): 0}
            rows = list(etf_vix30.chain_days('159915', path, earlier, max(rates), rates, rates))
        self.assertEqual([r['trade_date'] for r in rows], sorted(rates))
        self.assertEqual([r['status'] for r in rows], ['front_gt_30d', 'insufficient_chain', 'missing_chain'])
        self.assertEqual(rows[1]['missing_in_used_terms'], 6)
        self.assertEqual(rows[2]['standard_contracts'], 0)

    def test_ho_exact_bracket_does_not_fetch_later_expiries(self):
        expiry = DAY + timedelta(days=30)
        books = {'2403': BOOK, '2404': BOOK, '2405': BOOK}
        with patch.object(ho_vix30, 'contract_expiries', side_effect=AssertionError('unexpected fetch')):
            row = ho_vix30.daily(DAY, books, {'2403': DAY, '2404': expiry}, None, 1)
        self.assertEqual(row['status'], 'exact_30d')
        self.assertEqual(row['short_expiry'], row['long_expiry'])
        self.assertEqual(row['vix30_pct'], row['nearest_term_vix_pct'])
        self.assertEqual(row['near_atm_iv30_pct'], row['nearest_term_atm_iv_pct'])

    def test_ho_reports_atm_and_nearest_if_strip_is_incomplete(self):
        books = {'2403': {100: BOOK[100]}, '2404': BOOK}
        expiries = {'2403': DAY + timedelta(days=20), '2404': DAY + timedelta(days=40)}
        row = ho_vix30.daily(DAY, books, expiries, None, 0)
        self.assertEqual(row['status'], 'insufficient_chain')
        self.assertEqual(row['nearest_dte'], 20)
        self.assertNotIn('vix30_pct', row)
        self.assertNotIn('nearest_term_vix_pct', row)
        self.assertGreater(row['near_atm_iv30_pct'], 0)
        self.assertGreater(row['nearest_term_atm_iv_pct'], 0)


class FeedTests(unittest.TestCase):
    def test_shibor_paginates_and_does_not_fill_empty_observations(self):
        def page(day, value):
            data = [{'REPORT_DATE': f'{day} 00:00:00', 'IR_RATE': value}]
            return json.dumps({'success': True, 'code': 0, 'result': {'pages': 2, 'data': data}})

        yesterday = DAY - timedelta(days=1)
        with patch.object(ho_vix30, 'get', side_effect=[page(DAY, '1.8'), page(yesterday, None)]) as get:
            self.assertEqual(ho_vix30.rates_by_day(yesterday, DAY), {DAY: 1.8})
        self.assertIn('pageNumber=2', get.call_args.args[0])
        with patch.object(ho_vix30, 'get', return_value=page(DAY, 'nan')), self.assertRaises(ValueError):
            ho_vix30.rates_by_day(yesterday, DAY)

    def test_cffex_daily_csv_uses_only_valid_ho_settlements(self):
        text = '合约代码,收盘价,今结算\nIH2404,6,9\nHO2404-C-2500,3,7\nHO2404-P-2500,4,--\nHO2404-P-2600,4,0\n'
        self.assertEqual(ho_vix30.chains(io.StringIO(text)), {'2404': {2500: {'C': 7}, 2600: {}}})

    def test_szse_binary_layout_cutoffs_and_coverage(self):
        expiry = date(2024, 3, 27)
        strike = Decimal('2.5000')
        metadata = {'1': (20240304, 20240305, expiry, strike, 'P'),
                    '2': (20240304, 20240304, expiry, strike, 'C')}
        with TemporaryDirectory() as tmp:
            archive = Path(tmp) / 'bars.zip'
            chain = Path(tmp) / 'chain.csv.gz'
            with ZipFile(archive, 'w') as f:
                f.writestr('9#1.day', b''.join(fetch_chinext.BAR.pack(day, 0, 0, 0, close, 0, 0, settle)
                                               for day, close, settle in [(20240301, .4, .4), (20240304, .1, .2),
                                                                          (20240305, 0, 0), (20240306, .4, .4)]))
            rows, days, missing, zeros = fetch_chinext.settlements(archive, metadata)
            self.assertEqual(rows, [(DAY, expiry, strike, 'P', '0.2000', '1', '0.1000')])
            self.assertEqual((days, missing, zeros), ([DAY, DAY + timedelta(days=1)], ['2'], 1))
            fetch_chinext.write_coverage(chain, metadata, days)
            self.assertEqual(etf_vix30.listed_strips(fetch_chinext.coverage_path(chain)),
                             {DAY: {expiry: 2}, days[1]: {expiry: 1}})

    def test_sse_date_requires_eight_digits_and_a_valid_calendar_day(self):
        for value in (20240229, '20240229'):
            self.assertEqual(fetch_sse_etf.as_date(value), date(2024, 2, 29))
        for value in (None, 20240327.5, 20240327.0, '2020327', ' 20240327', '2024_0327', '20240230'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                fetch_sse_etf.as_date(value)

    def test_sse_rejects_mixed_standard_and_adjusted_without_verified_cutoff(self):
        metadata = {DAY: {'1': ('C', '2404', 'M', '02500')},
                    DAY + timedelta(days=1): {'1': ('C', '2404', 'A', '02500')}}
        with self.assertRaisesRegex(ValueError, 'adjusted without a verified date'):
            fetch_sse_etf.chain('510050', None, [], {}, [], metadata, {}, {})

    def test_sse_writer_round_trips_dates_prices_and_blanks(self):
        with TemporaryDirectory() as tmp:
            row = (20240304, 20240327, '2.500', 'P', '0.2000', '1', '')
            for suffix, codec in (('gz', gzip), ('xz', lzma)):
                with self.subTest(suffix=suffix):
                    out = Path(tmp) / f'chain.csv.{suffix}'
                    fetch_sse_etf.write_chain(out, [row])
                    with codec.open(out, 'rt') as f:
                        header, result = list(csv.reader(f))
                    self.assertEqual(tuple(header), fetch_chinext.FIELDS)
                    self.assertEqual(result, ['2024-03-04', '2024-03-27', *row[2:]])

    def test_sse_writer_rejects_wrong_width_before_replacing_history(self):
        row = (20240304, 20240327, '2.500', 'P', '0.2000', '1', '')
        with TemporaryDirectory() as tmp:
            for suffix in ('gz', 'xz'):
                out = Path(tmp) / f'chain.csv.{suffix}'
                for bad in (row[:-1], (*row, 'extra')):
                    with self.subTest(suffix=suffix, columns=len(bad)):
                        out.write_bytes(b'previous')
                        with self.assertRaises(ValueError):
                            fetch_sse_etf.write_chain(out, iter([row, bad]))
                        self.assertEqual(out.read_bytes(), b'previous')
