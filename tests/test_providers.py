"""Portable provider replays. Only the network boundary is replaced by local fixtures."""
import csv
import gzip
import io
import json
import unittest
from contextlib import redirect_stderr
from datetime import date, timedelta
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

import etf_vix30
import fetch_chinext as szse
import fetch_sse_etf as sse
import ho_vix30
from vix30.sources import sse as disclosures, tdx
from vix30.sources.sse import plan_snapshots
from vix30.sources.szse import ADJUSTMENT_FIELDS, LISTING_FIELDS

DAY = date(2024, 3, 4)
NEXT = DAY + timedelta(days=1)
NO_DIVIDENDS = "<td align='center' colspan='5'>暂无分红信息!</td>"
DIVIDEND = '<td>2026年</td><td>2026-12-01</td><td>2026-12-02</td><td>0.52</td><td>2026-12-07</td>'
SPLIT = '<td>2005年</td><td>2005-02-04</td><td>份额折算</td><td>1:1.1838</td>'


def bar(stamp, close=.1, settle=.12):
    return szse.BAR.pack(stamp, 0, 0, 0, close, 0, 0, settle)


def response(data, content_type='application/zip', length=None):
    stream = io.BytesIO(data)
    stream.status = 200
    stream.headers = {'Content-Type': content_type}
    if length is not None:
        stream.headers['Content-Length'] = str(length)
    return stream


def action_page(dividend=DIVIDEND, split=SPLIT):
    html = (f"<table class='w782 comm cfxq'><tbody><tr>{dividend}</tr></tbody></table>"
            f"<table class='w782 comm fhxq'><tbody><tr>{split}</tr></tbody></table>")
    return response(html.encode(), 'text/html')


def xlsx(path, header, *rows):
    """Produce a small XLSX with the shared string references used by SZSE."""
    strings = ET.Element('sst')
    data = ET.Element('sheetData')
    for index, values in enumerate((header, *rows), start=1):
        row = ET.SubElement(data, 'row')
        for column, value in enumerate(values):
            ref = f'{chr(65 + column)}{index}'
            cell = ET.SubElement(row, 'c', r=ref, t='s')
            ET.SubElement(cell, 'v').text = str(len(strings))
            ET.SubElement(ET.SubElement(strings, 'si'), 't').text = str(value)
    with ZipFile(path, 'w') as archive:
        archive.writestr('xl/sharedStrings.xml', ET.tostring(strings))
        archive.writestr('xl/worksheets/sheet1.xml', b'<worksheet>' + ET.tostring(data) + b'</worksheet>')


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / 'chain.csv.gz'

    def test_510050_retries_no_dividend_page_and_uses_only_complete_history(self):
        replies = [action_page(NO_DIVIDENDS), action_page(DIVIDEND.replace('2026-12-02', '2026-11-30'), ''),
                   action_page()]
        errors = io.StringIO()
        with (patch.object(disclosures, 'urlopen', side_effect=replies) as get,
              patch.object(disclosures.time, 'sleep') as sleep, redirect_stderr(errors)):
            self.assertEqual(sse.action_days(20150209, 20261202), [20261202])
        self.assertEqual(get.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        self.assertIn('暂无分红信息', errors.getvalue())
        self.assertIn('fhxq', errors.getvalue())

    def test_510050_valid_history_can_have_no_actions_in_range(self):
        with patch.object(disclosures, 'urlopen', side_effect=[action_page(), action_page()]) as get:
            self.assertEqual(sse.action_days(20261203, 20261218), [])
            self.assertEqual(sse.action_days(20050204, 20261202), [20050204, 20261202])
        self.assertEqual(get.call_count, 2)

    def test_510050_persistent_placeholder_preserves_the_previous_chain(self):
        with ZipFile(self.root / 'shqqday.zip', 'w') as archive:
            archive.writestr('8#10000001.day', bar(20240304))
        self.out.write_bytes(b'previous chain')
        with (patch.object(sse, 'CACHE', self.root),
              patch.object(disclosures, 'urlopen', side_effect=[action_page(NO_DIVIDENDS) for _ in range(3)]) as get,
              patch.object(disclosures.time, 'sleep'), redirect_stderr(io.StringIO()),
              self.assertRaisesRegex(ValueError, r'Eastmoney 510050.*3/3.*暂无分红信息')):
            sse.fetch_chain('510050', DAY, DAY, self.out)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(self.out.read_bytes(), b'previous chain')

    def test_510050_incomplete_transfer_is_retried_and_fails_as_a_market_error(self):
        replies = [response(b'') for _ in range(3)]
        for reply in replies:
            reply.read = Mock(side_effect=IncompleteRead(b'partial', 100))
        with (patch.object(disclosures, 'urlopen', side_effect=replies) as get,
              patch.object(disclosures.time, 'sleep'), redirect_stderr(io.StringIO()),
              self.assertRaisesRegex(ValueError, r'Eastmoney 510050.*3/3.*IncompleteRead')):
            sse.action_days(20150209, 20261218)
        self.assertEqual(get.call_count, 3)
        self.assertTrue(all(reply.closed for reply in replies))

    def test_510050_retries_transient_http_errors_only(self):
        busy = HTTPError(sse.ACTIONS_URL, 503, 'unavailable', {}, None)
        missing = HTTPError(sse.ACTIONS_URL, 404, 'not found', {}, None)
        self.addCleanup(missing.close)
        with (patch.object(disclosures, 'urlopen', side_effect=[busy, missing]) as get,
              patch.object(disclosures.time, 'sleep'), redirect_stderr(io.StringIO()),
              self.assertRaises(HTTPError) as caught):
            sse.action_days(20150209, 20261218)
        self.assertIs(caught.exception, missing)
        self.assertEqual(get.call_count, 2)

    def test_sse_risk_and_expiry_releases_are_cached_only_after_validation(self):
        releases = []
        calls = []
        with ZipFile(self.root / 'shqqday.zip', 'w') as archive:
            for expiry in ('20240327', '20240424', '20240626', '20240925'):
                for cp, strike, close in [('P', 2000, .04), ('C', 2500, .11), ('P', 2500, .1), ('C', 3000, .04)]:
                    code = str(10000000 + len(releases))
                    archive.writestr(f'8#{code}.day', bar(20240304, close, close + .02))
                    releases.append(dict(TRADE_DATE=str(DAY), SECURITY_ID=code, CHANGEFLAG='否',
                                         CONTRACT_ID=f'588000{cp}{expiry[2:6]}M{strike:05d}',
                                         EXPIRE_DATE=expiry, CONTRACT_UNIT='10000'))

        def query(sql_id, **params):
            calls.append((sql_id, params))
            return json.dumps({'result': releases}).encode(), releases

        with patch.object(sse, 'CACHE', self.root), patch.object(sse, 'sse', side_effect=query):
            row, = etf_vix30.fetch_days('588000', DAY, DAY, {DAY: 2}, self.out)
            self.assertEqual(row['standard_contracts'], 16)
            self.assertEqual(row['status'], 'interpolated')
            self.assertNotEqual(row['qvix_estimate_pct'], row['legacy_vix30_pct'])
            self.assertEqual(row['short_expiry'], date(2024, 3, 27))
            repeated, = etf_vix30.fetch_days('588000', DAY, DAY, {DAY: 2}, self.out)
            self.assertEqual(repeated, row)
            self.assertEqual(calls, [(sse.RISK, {'trade_date': '20240304', 'contractSymbol': '科创50'}),
                                     (sse.PREINFO, {'securityId': '588000'})])
            with self.assertRaisesRegex(ValueError, 'misdated'):
                sse.risk_snapshot('588000', NEXT)
            self.assertFalse((self.root / 'risk' / '20240305.json').exists())

    def test_missing_risk_release_preserves_only_the_510050_diagnostic_session(self):
        with ZipFile(self.root / 'shqqday.zip', 'w') as archive:
            archive.writestr('8#10000001.day', bar(20240304))
        with (patch.object(sse, 'CACHE', self.root), patch.object(sse, 'action_days', return_value=[]),
              patch.object(sse, 'sse', side_effect=OSError('unavailable')), redirect_stderr(io.StringIO())):
            row, = etf_vix30.fetch_days('510050', DAY, DAY, {DAY: 1}, self.out)
            self.assertEqual((row['status'], row['standard_contracts']), ('missing_chain', 0))
            self.assertEqual(etf_vix30.fetch_days('588000', DAY, DAY, {DAY: 1}, self.out), [])

    def test_sse_plan_includes_expiry_eve_special_listings_and_action_pair(self):
        calendar = [20240322, 20240325, 20240326, 20240327, 20240328, 20240329]
        plan = plan_snapshots(calendar, calendar, {20240327}, [20240325])
        self.assertEqual(plan.risk, [date(2024, 3, d) for d in (22, 25, 26, 29)])
        self.assertEqual(plan.listings, [date(2024, 3, 27)])
        self.assertEqual(plan.actions, [(date(2024, 3, 22), date(2024, 3, 25))])
        self.assertEqual(plan.fallback, {date(2024, 3, 29): date(2024, 3, 28)})

    def test_szse_uses_first_adjustment_and_latest_complete_pair_of_reports(self):
        expiry = date(2024, 3, 27)
        with ZipFile(self.root / 'szqqday.zip', 'w') as archive:
            for code in ('1', '2'):
                archive.writestr(f'9#{code}.day', bar(20240304) + bar(20240305))
        xlsx(self.root / 'adjustments-2024-03-06.xlsx', ADJUSTMENT_FIELDS,
             ('1', '159915', '2024-03-06'), ('1', '159915', NEXT))
        xlsx(self.root / 'listings-2024-03-06.xlsx', LISTING_FIELDS,
             ('1', '159915C2403M002500', '159915', DAY, expiry, expiry, '2.5000', 10000, '认购', '否'),
             ('2', '159915P2403M002500', '159915', DAY, expiry, expiry, '2.5000', 10000, '认沽', '否'),
             ('3', '159915C2403A002500', '159915', DAY, expiry, expiry, '2.5000', 12000, '认购', '是'))
        # A newer, unpaired listing file must not displace the complete pair.
        (self.root / 'listings-2024-03-07.xlsx').touch()
        with patch.object(szse, 'download_zip', side_effect=AssertionError('unexpected network')):
            result = szse.fetch_chain(DAY, NEXT, self.out, self.root)
            original = self.out.read_bytes()
            szse.fetch_chain(DAY, NEXT, self.out, self.root)
        self.assertEqual(self.out.read_bytes(), original)
        self.assertEqual(result, ([DAY, NEXT], 3, [], 0))
        with gzip.open(self.out, 'rt') as f:
            self.assertEqual([(r['trade_date'], r['contract_code']) for r in csv.DictReader(f)],
                             [(str(DAY), '1'), (str(DAY), '2'), (str(NEXT), '2')])
        self.assertEqual(etf_vix30.listed_strips(szse.coverage_path(self.out)), {DAY: {expiry: 2}, NEXT: {expiry: 1}})

    def test_szse_retries_short_and_non_zip_listings_then_reuses_only_the_good_copy(self):
        xlsx(self.root / f'adjustments-{DAY}.xlsx', ADJUSTMENT_FIELDS)
        expiry = date(2024, 3, 27)
        workbook = io.BytesIO()
        xlsx(workbook, LISTING_FIELDS,
             ('1', '159915C2403M002500', '159915', DAY, expiry, expiry, '2.5000', 10000, '认购', '否'))
        data = workbook.getvalue()
        replies = [response(data[:100], length=len(data)), response(b'<html>busy</html>', 'text/html'), response(data)]
        errors = io.StringIO()
        with (patch.object(tdx, 'urlopen', side_effect=replies) as get, patch.object(tdx.time, 'sleep'),
              redirect_stderr(errors)):
            contracts = szse.contracts(self.root, DAY, DAY)
            self.assertEqual(set(contracts), {'1'})
            self.assertEqual(szse.contracts(self.root, DAY, DAY), contracts)
        self.assertEqual(get.call_count, 3)
        self.assertTrue(all('TABKEY=tab1' in call.args[0] for call in get.call_args_list))
        name = f'listings-{DAY}.xlsx'
        self.assertEqual((self.root / name).read_bytes(), data)
        for detail in (name, 'HTTP 200', '100', str(len(data)), 'text/html'):
            self.assertIn(detail, errors.getvalue())

    def test_bad_member_crc_never_replaces_the_previous_archive(self):
        path = self.root / 'szqqday.zip'
        with ZipFile(path, 'w') as archive:
            archive.writestr('9#1.day', bar(20240304))
        original = path.read_bytes()
        damaged = original.replace(bar(20240304), bar(20240305))
        with (patch.object(tdx, 'urlopen', side_effect=lambda *a, **kw: response(damaged)) as get,
              patch.object(tdx.time, 'sleep'), redirect_stderr(io.StringIO()),
              self.assertRaisesRegex(BadZipFile, r'szqqday\.zip.*9#1\.day')):
            szse.download(szse.TDX, path, refresh=True)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_interrupted_transfer_retries_but_missing_file_does_not(self):
        path = self.root / f'listings-{DAY}.xlsx'
        interrupted = response(b'')
        interrupted.read = Mock(side_effect=IncompleteRead(b'PK', 100))
        missing = HTTPError(szse.SZSE, 404, 'not found', {}, None)
        self.addCleanup(missing.close)
        with (patch.object(tdx, 'urlopen', side_effect=[interrupted, missing]) as get,
              patch.object(tdx.time, 'sleep'), redirect_stderr(io.StringIO()), self.assertRaises(HTTPError)):
            szse.dated_report('tab1', DAY, path)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cffex_falls_back_to_daily_file_and_reuses_dated_parameters(self):
        settlements = ('合约代码,今结算\nHO2404-P-90,1\nHO2404-C-100,4\n'
                       'HO2404-P-100,3\nHO2404-C-110,1\n').encode('gb18030')
        monthly = io.BytesIO()
        with ZipFile(monthly, 'w') as archive:
            archive.writestr('20240304_1.csv', settlements)
            archive.writestr('20240306_1.csv', settlements)
        params = '合约代码,最后交易日\nHO2404-C-100,20240403\n'.encode('gb18030')
        responses = {
            'historysj/202403/zip/202403.zip': monthly.getvalue(),
            'jycs/202403/04/20240304_1.csv': params,
            'hqsj/rtj/202403/05/20240305_1.csv': settlements,
        }

        def request(url):
            return responses.pop(url.removeprefix(ho_vix30.CFFEX + '/'))

        with patch.object(ho_vix30, 'get', side_effect=request):
            for _ in range(2):
                rows = list(ho_vix30.fetch_days(DAY, DAY + timedelta(days=3), {DAY: 1, NEXT: 1}, self.root))
                self.assertEqual([r['status'] for r in rows], ['exact_30d', 'no_bracket', 'missing_rate'])
                self.assertEqual(rows[1]['nearest_dte'], 29)
                self.assertNotIn('vix30_pct', rows[1])
                self.assertEqual(responses, {})
